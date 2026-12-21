from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from app import models, worker
from app.models import OutboxEvent, PeriodicTaskReport, PeriodicTaskReportBatch, SystemSetting, User
from app.services import integrations
from app.services import periodic_task_reports as reports

MONDAY = datetime(2026, 12, 14, 9, tzinfo=reports.CHINA)


@pytest.fixture
def roster(db, monkeypatch):
    db.add(SystemSetting(key="reminders", value={"periodic_reports_enabled": True}))
    db.add_all([User(id=key, name=key, wecom_id=key, is_admin=key == "a") for key in "abc"])
    db.add_all([User(name="unbound"), User(name="disabled", active=False, wecom_id="disabled")])
    db.commit()
    factory = sessionmaker(db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(worker, "SessionLocal", factory)
    monkeypatch.setattr(worker, "now", lambda: MONDAY)
    monkeypatch.setattr(integrations, "WeCom", Mock(side_effect=AssertionError("no live messages")))
    return factory


def test_release_each_person_before_next_and_dispatch(roster, monkeypatch):
    provider = Mock()
    provider.send.return_value = {"msgid": "simulated"}
    monkeypatch.setattr(integrations, "WeCom", lambda: provider)
    original = reports.generate_user_batch

    def dispatch():
        with monkeypatch.context() as delivery:
            delivery.setattr(worker, "now", models.now)
            return worker.dispatch.run()

    def observe(db, user, *args):
        if user.id == "b":
            assert dispatch() == 1
            provider.send.assert_called_once()
            assert provider.send.call_args.args[0] == ["a"]
        return original(db, user, *args)

    monkeypatch.setattr(reports, "generate_user_batch", observe)
    result = worker.periodic_task_reports.run()
    assert result["enqueued"] == 3 and result["skipped_unbound"] == 1
    assert dispatch() == 2
    assert worker.periodic_task_reports.run()["reused_sent"] == 3
    assert dispatch() == 0
    assert [call.args[0] for call in provider.send.call_args_list] == [["a"], ["b"], ["c"]]


def test_recover_only_person_with_partial_failure(roster, monkeypatch):
    compute = reports.compute_personal_period_report
    calls = []

    def flaky(db, user, window):
        calls.append((user.id, window.report_kind))
        if user.id == "b" and window.report_kind == "month_to_date" and len(calls) == 4:
            raise RuntimeError("simulated")
        return compute(db, user, window)

    monkeypatch.setattr(reports, "compute_personal_period_report", flaky)
    result = worker.periodic_task_reports.apply(throw=False).get()
    assert result["state"] == "ok"
    assert [uid for uid, _ in calls] == list("aabbccbb")
    with roster() as check:
        batches = list(check.scalars(select(PeriodicTaskReportBatch)))
        assert len(batches) == 3
        assert all(b.generation_state == "ready" and b.generation_error is None for b in batches)
        assert check.scalar(select(func.count()).select_from(PeriodicTaskReport)) == 6
        assert check.scalar(select(func.count()).select_from(OutboxEvent)) == 3


def test_retry_limit_and_no_cross_day_delivery(roster, monkeypatch):
    broken = Mock(side_effect=RuntimeError("permanent"))
    monkeypatch.setattr(reports, "compute_personal_period_report", broken)
    result = worker.periodic_task_reports.apply(args=(MONDAY.isoformat(), ["b"]), throw=False).get()
    assert broken.call_count == 4
    assert result["generation_failed"] == 1 and result["state"] == "partial"
    with roster() as check:
        assert check.scalar(select(PeriodicTaskReportBatch)).generation_state == "failed"
        assert check.scalar(select(OutboxEvent)) is None
    monkeypatch.setattr(worker, "now", lambda: MONDAY + timedelta(days=1))
    assert worker.periodic_task_reports.run(MONDAY.isoformat(), ["b"])["state"] == "skipped"


def test_merged_month_and_week_and_switch(roster):
    merged = datetime(2027, 2, 1, 9, tzinfo=reports.CHINA)
    assert reports.enqueue_periodic_task_reports(roster, merged, user_ids=["b"])["enqueued"] == 1
    with roster.begin() as session:
        assert set(session.scalars(select(PeriodicTaskReport.report_kind))) == {
            "prev_week", "month_to_date", "prev_month"
        }
        assert session.scalar(select(func.count()).select_from(OutboxEvent)) == 1
        session.get(SystemSetting, "reminders").value = {"periodic_reports_enabled": False}
    assert worker.periodic_task_reports.run()["state"] == "skipped"


def test_do_not_reset_delivery_states(roster):
    worker.periodic_task_reports.run()
    with roster.begin() as session:
        for event, state in zip(session.scalars(select(OutboxEvent).order_by(OutboxEvent.event_key)),
                                ["sending", "uncertain", "failed"], strict=True):
            event.state = state
    assert worker.periodic_task_reports.run()["enqueued"] == 0
    with roster.begin() as session:
        events = list(session.scalars(select(OutboxEvent).order_by(OutboxEvent.event_key)))
        assert [e.state for e in events] == ["sending", "uncertain", "failed"]
        assert reports.retry_failed_batch(session, events[0].payload["batch_id"])["state"] == "already_queued"
        with pytest.raises(HTTPException) as exc:
            reports.retry_failed_batch(session, events[1].payload["batch_id"])
        assert exc.value.status_code == 409


def test_directory_key_share_and_report_can_coexist(roster):
    if roster.kw["bind"].dialect.name != "postgresql":
        pytest.skip("PostgreSQL row locks required")
    with roster.begin() as sync:
        sync.execute(text("SELECT id FROM users WHERE id='a' FOR KEY SHARE"))
        assert worker.periodic_task_reports.run()["enqueued"] == 3


def test_locked_employee_does_not_block_other_reports(roster):
    if roster.kw["bind"].dialect.name != "postgresql":
        pytest.skip("PostgreSQL row locks required")
    with roster.begin() as sync:
        sync.execute(text("SELECT id FROM users WHERE id='b' FOR UPDATE"))
        first = reports.enqueue_periodic_task_reports(roster, MONDAY)
        assert first["failed_user_ids"] == ["b"] and first["enqueued"] == 2
        assert set(sync.scalars(select(PeriodicTaskReportBatch.user_id))) == {"a", "c"}
    second = reports.enqueue_periodic_task_reports(roster, MONDAY, user_ids=first["failed_user_ids"])
    assert second["enqueued"] == 1 and not second["failed_user_ids"]
    with roster() as check:
        assert check.scalar(select(func.count()).select_from(OutboxEvent)) == 3


def test_concurrent_first_generation_keeps_only_one_event(roster, monkeypatch):
    if roster.kw["bind"].dialect.name != "postgresql":
        pytest.skip("Independent PostgreSQL transactions required")
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2)
    generate = reports.generate_user_batch

    def start_together(*args):
        barrier.wait(timeout=5)
        return generate(*args)

    monkeypatch.setattr(reports, "generate_user_batch", start_together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = [pool.submit(reports.enqueue_periodic_task_reports, roster, MONDAY, user_ids=["a"]) for _ in range(2)]
        results = [run.result(timeout=12) for run in runs]
    assert sum(r["enqueued"] for r in results) == 1
    assert not any(r["generation_failed"] for r in results)
    with roster() as check:
        assert check.scalar(select(PeriodicTaskReportBatch)).generation_state == "ready"
        assert check.scalar(select(func.count()).select_from(OutboxEvent)) == 1
        assert check.scalar(select(func.count()).select_from(PeriodicTaskReport)) == 2


def test_nonempty_report_matches_personal_totals(db, team, monkeypatch):
    from app.services import senior_meetings
    from tests.test_department_people_report import issue
    from tests.test_direct_reports import task

    monday = datetime(2026, 8, 24, 9, tzinfo=reports.CHINA)
    monkeypatch.setitem(senior_meetings.SENIOR_PARTICIPANTS, team["host"].id, "test-host")
    monkeypatch.setattr("app.services.direct_reporting.today", lambda: monday.date())
    monkeypatch.setattr("app.services.performance_reporting.today", lambda: monday.date())
    team["a"].wecom_id = "local-only"
    db.add(SystemSetting(key="reminders", value={"periodic_reports_enabled": True}))
    issue(db, team, owners=[team["a"].id])
    task(db, team, due=monday.date() - timedelta(days=1), request="pending")
    db.commit()
    factory = sessionmaker(db.get_bind(), expire_on_commit=False)
    result = reports.enqueue_periodic_task_reports(factory, monday)
    assert result["enqueued"] == 1
    with factory() as check:
        weekly, monthly = sorted(check.scalars(select(PeriodicTaskReport)), key=lambda r: r.period_start, reverse=True)
        assert weekly.report_kind == "prev_week" and monthly.report_kind == "month_to_date"
        for item in (weekly, monthly):
            assert item.total_count == 2 and item.completed_count == item.incomplete_count == 1
            assert item.completion_rate == 0.5 and len(item.snapshot["details"]) == 2
        assert "50.0%" in check.scalar(select(PeriodicTaskReportBatch.message_content))
