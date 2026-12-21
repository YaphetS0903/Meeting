from datetime import date, datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.core.db import Base
from app.models import Meeting, MeetingSeries, MeetingVersion, Task, User
from app.services.meeting_direct_tasks import resolve_meeting_direct_tasks


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add_all([User(id="host", name="测试人员"), MeetingSeries(id="s", name="周会")])
        session.flush()
        yield session
    engine.dispose()


def meeting(db, day, key="meeting", **kw):
    m = Meeting(
        id=key,
        title=key,
        meeting_date=date.fromisoformat(day),
        host_id="host",
        series_id="s",
        draft={"series_id": "s", "meeting_date": day},
        **kw,
    )
    db.add(m)
    db.flush()
    return m


def assign(db, key="task", when="2026-12-23T02:00:00", **kw):
    t = Task(
        id=key,
        code=key,
        content=key,
        issuer_id="host",
        verifier_id="host",
        series_id="s",
        source_item_id=key,
        created_at=datetime.fromisoformat(when).replace(tzinfo=timezone.utc),
        **kw,
    )
    db.add(t)
    db.flush()
    return t


def read(db, m, **extra):
    return resolve_meeting_direct_tasks(db, m, {**m.draft, **extra})


def publish(db, m):
    snap = {**m.draft, "direct_tasks": read(db, m)}
    m.published_version += 1
    m.has_draft = False
    db.add(MeetingVersion(meeting_id=m.id, number=m.published_version, snapshot=snap, publisher_id="host"))
    db.flush()
    return snap["direct_tasks"]


def test_next_draft_then_carry_until_completion(db):
    old = meeting(db, "2026-12-21", "old")
    publish(db, old)
    later = meeting(db, "2027-01-04", "later")
    first = meeting(db, "2026-12-28", "first")
    t = assign(db)
    assert read(db, old) == read(db, later) == []
    assert [r["id"] for r in read(db, first)] == [t.id]
    original = publish(db, first)
    assert [r["id"] for r in read(db, later)] == [t.id]
    t.closed_at = datetime(2026, 12, 30, tzinfo=timezone.utc)
    db.flush()
    assert read(db, first) == original
    assert read(db, later)[0]["status"] == "已完成"
    assert publish(db, later)[0]["status"] == "已完成"
    assert read(db, meeting(db, "2027-01-11", "last")) == []


def test_same_day_published_or_reopened_is_not_target(db):
    old = meeting(db, "2026-12-23", "published")
    publish(db, old)
    assign(db)
    old.has_draft = True
    assert read(db, old) == []
    assert read(db, meeting(db, "2026-12-23", "second"))[0]["auto_linked"]


def test_china_midnight_and_multiple_drafts(db):
    a = meeting(db, "2026-12-22", "a")
    b = meeting(db, "2026-12-23", "b")
    assign(db, "before", "2026-12-22T15:59:59")
    assign(db, "after", "2026-12-22T16:00:00")
    assert [r["id"] for r in read(db, a)] == ["before"]
    assert [r["id"] for r in read(db, b)] == ["after"]


def test_historical_exclusions_and_explicit_links(db):
    history = meeting(db, "2026-12-25", "h", historical=True)
    m = meeting(db, "2026-12-28")
    assign(db, "active")
    assign(db, "gone", withdrawn_at=datetime.now(timezone.utc))
    assign(db, "meeting-task", source_meeting_id=history.id)
    assert not read(db, history)
    assert not read(db, m, direct_task_excluded_ids=["active"])
    assert not read(db, m, meeting_date="2026-12-20")
    rows = read(db, m, direct_task_ids=["active", "active", "gone", "meeting-task"])
    assert [(r["id"], r["auto_linked"]) for r in rows] == [("active", False)]


def test_completed_before_first_meeting_shown_once_even_if_over_seven_days(db):
    assign(db, due_date=date(2026, 12, 24), closed_at=datetime(2026, 12, 24, tzinfo=timezone.utc))
    m = meeting(db, "2027-01-15")
    assert publish(db, m)[0]["status"] == "已完成"
    assert not read(db, meeting(db, "2027-02-15", "next"))
