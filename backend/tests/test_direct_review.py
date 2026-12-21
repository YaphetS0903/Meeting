from datetime import date, datetime, timezone
from io import BytesIO

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import func, select

from app.extra_api import PreviewRequest, preview_minutes
from app.main import add_meeting, edit_meeting, get_meeting
from app.models import (
    Assessment,
    CompletionRequest,
    Meeting,
    OutboxEvent,
    Task,
    TaskOwner,
    User,
)
from app.schemas import MeetingDraft, PublishRequest, SaveDraft
from app.services.business import carry_forward, publish, revision
from app.services.exports import xlsx_minutes
from app.services.meeting_direct_tasks import candidate_direct_tasks_for_meeting
from app.services.performance_reporting import performance_report
from app.services.senior_meetings import SENIOR_PARTICIPANTS

from .test_next_direct import assign, meeting, read
from .test_next_direct import db as db


def setup_case(db, **changes):
    actor = db.get(User, "host")
    actor.is_admin = True
    leader = next(iter(SENIOR_PARTICIPANTS))
    db.add(User(id=leader, name="派发人"))
    task = assign(db, when="2026-11-01T00:00:00", due_date=date(2026, 11, 9))
    task.issuer_id = leader
    db.add(TaskOwner(task_id=task.id, user_id=actor.id))
    draft = MeetingDraft(
        title="例会",
        kind="special",
        host_id="host",
        series_id="s",
        meeting_date="2026-11-10",
    )
    result = add_meeting(draft, db, actor)
    m = db.get(Meeting, result["id"])
    (row,) = result["direct_tasks"]
    review = dict(
        task_version=row["task_version"],
        original_status=row["status"],
        notes="说明",
        status="已完成",
    )
    review.update(changes)
    body = SaveDraft(
        expected_version=m.draft_version,
        draft={**m.draft, "direct_task_reviews": {"task": review}},
    )
    edit_meeting(m.id, body, db, actor)
    return actor, m, task


def commit_meeting(db, actor, m):
    publish(db, actor, m.id, PublishRequest(expected_version=m.draft_version, notify=False))
    db.flush()


def test_preview_publish_statistics_and_revision(db):
    actor, m, t = setup_case(db)
    assert get_meeting(m.id, db, actor)["direct_tasks"][0]["id"] == t.id
    assert not carry_forward(db, actor, "s")

    def preview(fmt):
        return preview_minutes(
            m.id,
            PreviewRequest(expected_version=m.draft_version, format=fmt),
            db,
            actor,
        ).body

    assert preview("pdf").startswith(b"%PDF")

    def check_excel(data):
        book = load_workbook(BytesIO(data))
        assert len(book.sheetnames) == 2
        ws = book.worksheets[0]
        assert ws["B5"].value == "领导直派" and ws["F5"].value == "已完成" and "说明" in ws["G5"].value

    check_excel(preview("xlsx"))
    check_excel(preview("tasks"))
    assert not t.closed_at and not t.completion_reviewed
    commit_meeting(db, actor, m)
    commit_meeting(db, actor, m)
    assert m.published_version == 1 and not m.draft["items"]
    assert t.closed_at and t.completion_reviewed and not t.source_meeting_id
    check_excel(xlsx_minutes(m.draft))
    assert db.scalar(select(func.count()).select_from(Task)) == 1
    assert not db.scalar(select(Assessment)) and not db.scalar(select(CompletionRequest))
    assert not db.scalar(select(OutboxEvent).where(OutboxEvent.event_key.like("%:assigned")))
    report = performance_report(db, actor, date(2026, 11, 1), date(2026, 11, 30))["summary"]
    assert report["total"]["completed"] == report["direct"]["completed"] == 1
    assert report["regular"]["completed"] == 0
    assert not read(db, meeting(db, "2026-11-17", "next"))
    revision(db, actor, m.id, "修改纪要")
    commit_meeting(db, actor, m)
    assert m.published_version == 2 and m.draft["direct_tasks"][0]["status"] == "已完成"


def test_postpone_then_next_meeting(db):
    actor, m, t = setup_case(db, status="未完成", postponed_due_date="2026-12-30")
    assert t.due_date == date(2026, 11, 9)
    commit_meeting(db, actor, m)
    assert t.due_date == date(2026, 12, 30) and t.version == 2
    assert m.draft["direct_tasks"][0]["due_date"] == "2026-11-09"
    assert read(db, meeting(db, "2026-11-17", "next"))[0]["due_date"] == "2026-12-30"
    assert not db.scalar(select(Assessment))


@pytest.mark.parametrize("change", ["version", "withdrawn", "new_evidence", "approved", "reassigned"])
def test_conflict(db, change):
    actor, m, t = setup_case(db)
    if change == "version":
        t.version += 1
    if change == "withdrawn":
        t.withdrawn_at = datetime.now(timezone.utc)
    if change == "approved":
        t.closed_at = datetime.now(timezone.utc)
    if change == "reassigned":
        t.series_id = None
    if change == "new_evidence":
        db.add(
            CompletionRequest(
                task_id=t.id,
                task_version=1,
                applicant_id="host",
                idempotency_key="new",
                explanation="凭证",
            )
        )
    with pytest.raises(HTTPException) as exc:
        commit_meeting(db, actor, m)
    assert exc.value.status_code == 409 and m.published_version == 0
    assert not t.completion_reviewed


def test_forbidden_cross_series(db):
    actor, m, t = setup_case(db)
    actor.is_admin = False
    t.series_id = None
    t.verifier_id = t.issuer_id
    assert not candidate_direct_tasks_for_meeting(db, m, actor)
    body = SaveDraft(expected_version=m.draft_version, draft={**m.draft, "direct_task_ids": [t.id]})
    with pytest.raises(HTTPException) as err:
        edit_meeting(m.id, body, db, actor)
    assert err.value.status_code == 403


def test_assignment_and_continuation_end_to_end(db):
    from app.main import DirectAssignmentCreate, create_direct_assignment
    from app.services.business import continue_meeting, today

    actor = db.get(User, "host")
    actor.is_admin = True
    m = add_meeting(
        MeetingDraft(title="周会", host_id="host", meeting_date=today(), kind="special", series_id="s"),
        db,
        actor,
    )
    commit_meeting(db, actor, db.get(Meeting, m["id"]))
    command = DirectAssignmentCreate(
        idempotency_key="assignment-test",
        content="核对进度",
        owner_ids=["host"],
        due_date=today(),
        verifier_id="host",
        series_id="s",
    )
    create_direct_assignment(command, db, actor)
    create_direct_assignment(command, db, actor)
    assert not get_meeting(m["id"], db, actor)["direct_tasks"]
    followup = continue_meeting(db, actor, m["id"])
    (row,) = get_meeting(followup.id, db, actor)["direct_tasks"]
    assert row["content"] == "核对进度" and row["auto_linked"]
    assert not followup.draft["items"]
    commit_meeting(db, actor, followup)
    assert db.scalar(select(func.count()).select_from(Task)) == 1
    assert len(list(db.scalars(select(OutboxEvent).where(OutboxEvent.event_key.like("%:assigned"))))) == 1


def test_saved_pending_evidence_requires_explicit_confirmation(db):
    actor, m, t = setup_case(db)
    req = CompletionRequest(
        task_id=t.id,
        task_version=1,
        applicant_id="host",
        idempotency_key="confirmed",
        explanation="附件凭证",
        evidence_ids=["attachment"],
    )
    db.add(req)
    db.flush()
    review = {"task_version": 1, "original_status": "待验证", "request_id": req.id, "status": "已完成"}
    edit_meeting(
        m.id,
        SaveDraft(expected_version=m.draft_version, draft={**m.draft, "direct_task_reviews": {t.id: review}}),
        db,
        actor,
    )
    assert req.state == "pending"
    commit_meeting(db, actor, m)
    assert req.state == "approved" and req.evidence_ids == ["attachment"] and t.closed_at


def test_reschedule_and_remove_from_draft(db):
    actor, m, t = setup_case(db)
    later = meeting(db, "2026-11-12", "second")
    assert not read(db, later)
    result = edit_meeting(
        m.id,
        SaveDraft(
            expected_version=m.draft_version,
            draft={**m.draft, "meeting_date": "2026-11-13", "direct_task_reviews": {}},
        ),
        db,
        actor,
    )
    assert not result["direct_tasks"] and read(db, later)[0]["id"] == t.id
    assert not read(db, later, direct_task_excluded_ids=[t.id])
    assert not t.closed_at and t.version == 1
