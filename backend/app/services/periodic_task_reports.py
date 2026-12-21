"""Periodic personal task weekly & monthly report generation, snapshots and WeCom push."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from html import escape
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.db import locked_get
from app.models import (
    OutboxEvent,
    PeriodicTaskReport,
    PeriodicTaskReportBatch,
    SystemSetting,
    Task,
    User,
    now,
)

logger = logging.getLogger(__name__)

CHINA = ZoneInfo("Asia/Shanghai")

REPORT_KIND_ORDER = ("prev_week", "month_to_date", "prev_month")
REPORT_KIND_LABELS = {
    "prev_week": "上周",
    "month_to_date": "本月至今",
    "prev_month": "上月月报",
}
REPORT_KIND_TITLES = {
    "prev_week": "个人任务周报 · 上周明细",
    "month_to_date": "个人任务周报 · 本月至今明细",
    "prev_month": "个人任务月报 · 上月明细",
}
REPORT_KIND_LINK_LABELS = {
    "prev_week": "查看上周任务单",
    "month_to_date": "查看本月任务单",
    "prev_month": "查看上月任务单",
}
STATUS_KEYS = ("已完成", "未完成", "未到期", "不统计", "已关闭")


@dataclass(frozen=True)
class ReportWindow:
    report_kind: str
    period_start: date
    period_end: date
    period_start_at: datetime
    period_end_at: datetime
    cutoff_at: datetime
    cutoff_is_actual: bool


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _as_china(value: datetime) -> datetime:
    return _as_utc(value).astimezone(CHINA)


def periodic_reports_enabled(db: Session) -> bool:
    entry = db.get(SystemSetting, "reminders")
    if entry and isinstance(entry.value, dict) and "periodic_reports_enabled" in entry.value:
        return bool(entry.value["periodic_reports_enabled"])
    return bool(get_settings().periodic_task_reports_enabled)


def extra_monthly_dates() -> set[str]:
    raw = getattr(get_settings(), "periodic_task_reports_extra_monthly_dates", "") or ""
    return {item.strip() for item in raw.split(",") if item.strip()}


def batch_kind_for_date(push_date: date) -> str | None:
    is_monday = push_date.weekday() == 0
    include_monthly = push_date.day == 1 or push_date.isoformat() in extra_monthly_dates()
    if is_monday and include_monthly:
        return "merged"
    if is_monday:
        return "weekly"
    if include_monthly:
        return "monthly"
    return None


def resolve_cutoff(push_date: date, current: datetime) -> tuple[datetime, datetime, bool]:
    scheduled_at = datetime(push_date.year, push_date.month, push_date.day, 9, 0, 0, tzinfo=CHINA)
    actual = _as_china(current)
    if actual > scheduled_at + timedelta(minutes=2):
        return scheduled_at, actual, True
    return scheduled_at, scheduled_at, False


def schedule_windows(push_date: date, current: datetime) -> tuple[str | None, datetime, datetime, bool, list[ReportWindow]]:
    kind = batch_kind_for_date(push_date)
    scheduled_at, cutoff_at, cutoff_is_actual = resolve_cutoff(push_date, current)
    if kind is None:
        return None, scheduled_at, cutoff_at, cutoff_is_actual, []

    windows: list[ReportWindow] = []
    if push_date.weekday() == 0:
        prev_week_start = push_date - timedelta(days=7)
        prev_week_end = push_date - timedelta(days=1)
        windows.append(
            ReportWindow(
                report_kind="prev_week",
                period_start=prev_week_start,
                period_end=prev_week_end,
                period_start_at=datetime(prev_week_start.year, prev_week_start.month, prev_week_start.day, 0, 0, 0, tzinfo=CHINA),
                period_end_at=datetime(push_date.year, push_date.month, push_date.day, 0, 0, 0, tzinfo=CHINA),
                cutoff_at=cutoff_at,
                cutoff_is_actual=cutoff_is_actual,
            )
        )
        month_start = push_date.replace(day=1)
        windows.append(
            ReportWindow(
                report_kind="month_to_date",
                period_start=month_start,
                period_end=push_date,
                period_start_at=datetime(month_start.year, month_start.month, month_start.day, 0, 0, 0, tzinfo=CHINA),
                period_end_at=cutoff_at,
                cutoff_at=cutoff_at,
                cutoff_is_actual=cutoff_is_actual,
            )
        )
    if push_date.day == 1 or push_date.isoformat() in extra_monthly_dates():
        first_of_this_month = push_date.replace(day=1)
        prev_month_end = first_of_this_month - timedelta(days=1)
        prev_month_start = prev_month_end.replace(day=1)
        windows.append(
            ReportWindow(
                report_kind="prev_month",
                period_start=prev_month_start,
                period_end=prev_month_end,
                period_start_at=datetime(prev_month_start.year, prev_month_start.month, prev_month_start.day, 0, 0, 0, tzinfo=CHINA),
                period_end_at=datetime(first_of_this_month.year, first_of_this_month.month, first_of_this_month.day, 0, 0, 0, tzinfo=CHINA),
                cutoff_at=cutoff_at,
                cutoff_is_actual=cutoff_is_actual,
            )
        )
    return kind, scheduled_at, cutoff_at, cutoff_is_actual, windows


def format_rate_text(rate: float | None) -> str:
    if rate is None:
        return "暂无考核数据"
    return f"{rate * 100:.1f}%"


def _short_date(value: date, *, include_year: bool = False) -> str:
    if include_year:
        return f"{value.year}/{value.month}/{value.day}"
    return f"{value.month}/{value.day}"


def format_period_label(report: PeriodicTaskReport) -> str:
    start, end = report.period_start, report.period_end
    include_year = start.year != end.year or start.year != report.push_date.year
    if report.report_kind == "prev_week":
        return f"上周 {_short_date(start, include_year=include_year)}–{_short_date(end, include_year=include_year)}"
    if report.report_kind == "month_to_date":
        cutoff_hm = _as_china(report.cutoff_at).strftime("%H:%M")
        return f"本月至今 {_short_date(start)}–{_short_date(end)} 截至 {cutoff_hm}"
    return f"上月月报 {_short_date(start, include_year=include_year)}–{_short_date(end, include_year=include_year)}"


def format_cutoff_text(cutoff_at: datetime, cutoff_is_actual: bool) -> str:
    local = _as_china(cutoff_at)
    suffix = "（按实际生成截点）" if cutoff_is_actual else ""
    return local.strftime("%Y-%m-%d %H:%M") + suffix


def _map_detail_status(raw: str) -> str:
    if raw == "关闭":
        return "已关闭"
    if raw in ("待验证（已交凭证）", "到期未验证"):
        return "未完成"
    return raw


def compute_personal_period_report(
    db: Session,
    user: User,
    window: ReportWindow,
) -> dict:
    """Reuse live performance_report + details directly so numbers match 统计报表 → 绩效统计 100%."""
    from app.services.direct_reporting import direct_report
    from app.services.performance_reporting import performance_regular_details, performance_report

    as_of_date = _as_china(window.cutoff_at).date()
    admin_actor = db.scalar(select(User).where(User.active.is_(True), User.is_admin.is_(True)).order_by(User.id)) or user

    perf = performance_report(db, admin_actor, window.period_start, window.period_end, person_id=user.id)
    group = next((g for g in perf.get("groups", []) if g.get("id") == user.id), None)
    if group:
        tot = group["total"]
        counts = {
            "已完成": tot["completed"],
            "未完成": tot["incomplete"],
            "未到期": tot["not_due"],
            "不统计": tot["excluded"],
            "已关闭": tot["closed"],
        }
    else:
        counts = dict.fromkeys(STATUS_KEYS, 0)

    reg_res = performance_regular_details(
        db, admin_actor, window.period_start, window.period_end,
        person_id=user.id, offset=0, limit=2000,
    )
    dir_res = direct_report(
        db, admin_actor, window.period_start, window.period_end,
        person_id=user.id, details_only=True, all_details=True, performance_details=True,
    )

    all_task_ids = {
        row.get("task_id") for row in reg_res.get("details", []) if row.get("task_id")
    } | {
        row.get("id") for row in dir_res.get("details", []) if row.get("id")
    }
    task_codes = {}
    if all_task_ids:
        for t in db.scalars(select(Task).where(Task.id.in_(all_task_ids))):
            task_codes[t.id] = t.code

    details: list[dict] = []
    for idx, row in enumerate(reg_res.get("details", [])):
        raw_status = row.get("status") or ""
        mapped = _map_detail_status(raw_status)
        tid = row.get("task_id")
        m_title = row.get("meeting_title") or "会议任务"
        m_date = row.get("meeting_date") or ""
        basis = f"{m_date} 会议评定 · {m_title}" if m_date else m_title
        if raw_status in ("待验证（已交凭证）", "到期未验证"):
            basis = f"{basis}（{raw_status}）"
        details.append(
            {
                "record_id": f"reg:{row.get('id') or tid or idx}",
                "source_type": "meeting",
                "source_label": m_title,
                "meeting_id": row.get("meeting_id"),
                "meeting_title": m_title,
                "meeting_date": m_date or None,
                "task_id": tid,
                "task_code": task_codes.get(tid) if tid else "历史记录",
                "content": row.get("content") or "",
                "due_date": row.get("due_date") or None,
                "status": mapped,
                "assessment_basis": basis,
                "notes": row.get("notes") or "",
                "date_history": [],
            }
        )

    for row in dir_res.get("details", []):
        tid = row.get("id")
        details.append(
            {
                "record_id": f"dir:{tid}",
                "source_type": "direct",
                "source_label": "直接派发任务",
                "meeting_id": None,
                "meeting_title": None,
                "meeting_date": None,
                "task_id": tid,
                "task_code": task_codes.get(tid) or "直接派发",
                "content": row.get("content") or "",
                "due_date": row.get("due_date") or None,
                "status": _map_detail_status(row.get("status") or ""),
                "assessment_basis": f"直接派发 · 派发人：{row.get('issuer_name') or '—'}",
                "notes": row.get("requirements") or "",
                "date_history": row.get("date_history") or [],
            }
        )

    assessed = counts["已完成"] + counts["未完成"]
    total = sum(counts.values())
    rate = counts["已完成"] / assessed if assessed > 0 else None

    return {
        "total_count": total,
        "completed_count": counts["已完成"],
        "incomplete_count": counts["未完成"],
        "not_due_count": counts["未到期"],
        "excluded_count": counts["不统计"],
        "closed_count": counts["已关闭"],
        "assessed_count": assessed,
        "completion_rate": rate,
        "snapshot": {
            "details": details,
            "counts": counts,
            "as_of": as_of_date.isoformat(),
            "cutoff_at": _as_china(window.cutoff_at).isoformat(),
            "cutoff_is_actual": window.cutoff_is_actual,
        },
    }


def _report_link_markup(report_id: str, label: str) -> str:
    settings = get_settings()
    path = f"/my-task-reports/{report_id}"
    desktop_url = settings.public_url.strip().rstrip("/") + path
    mobile_base = settings.mobile_public_url.strip().rstrip("/")
    if not mobile_base:
        return f'<a href="{escape(desktop_url, quote=True)}">{escape(label)}</a>'
    mobile_url = mobile_base + path
    return (
        f'<a href="{escape(desktop_url, quote=True)}">{escape(label)}（电脑版）</a>'
        f'｜<a href="{escape(mobile_url, quote=True)}">手机版</a>'
    )


def render_wecom_report_message(
    batch_kind: str,
    push_date: date,
    reports: list[PeriodicTaskReport],
) -> tuple[str, str]:
    if batch_kind == "monthly":
        title = "个人任务月报"
    elif batch_kind == "merged":
        title = "个人任务周报与月报"
    else:
        title = "个人任务周报"

    header = f"【{title}｜{push_date.year} 年 {push_date.month} 月 {push_date.day} 日】"
    ordered = sorted(reports, key=lambda r: REPORT_KIND_ORDER.index(r.report_kind))

    blocks: list[str] = [header]
    for rep in ordered:
        period_text = format_period_label(rep)
        rate_text = format_rate_text(rep.completion_rate)
        line1 = f"{escape(period_text)} · 完成率 {escape(rate_text)}"
        if rep.total_count == 0:
            line2 = "本期间暂无任务"
        else:
            line2 = (
                f"任务总数 {rep.total_count}｜已完成 {rep.completed_count}｜未完成 {rep.incomplete_count}"
                f"｜未到期 {rep.not_due_count}｜不统计 {rep.excluded_count}｜已关闭 {rep.closed_count}"
            )
        link_label = REPORT_KIND_LINK_LABELS[rep.report_kind]
        line3 = _report_link_markup(rep.id, link_label)
        blocks.append(f"{line1}\n{line2}\n{line3}")

    content = "\n\n".join(blocks)
    if len(content.encode("utf-8")) > 2048:
        logger.warning("Periodic task report message exceeded 2048 bytes (%d bytes)", len(content.encode("utf-8")))
    return title, content


def generate_user_batch(
    db: Session,
    user: User,
    push_date: date,
    current: datetime,
) -> PeriodicTaskReportBatch | None:
    kind, scheduled_at, cutoff_at, cutoff_is_actual, windows = schedule_windows(push_date, current)
    if kind is None or not windows:
        return None

    # Serialize regeneration on the report itself. The unique (date, user) key guards first insert.
    existing = db.scalar(
        select(PeriodicTaskReportBatch).where(
            PeriodicTaskReportBatch.push_date == push_date,
            PeriodicTaskReportBatch.user_id == user.id,
        ).with_for_update()
    )
    if existing is not None:
        if existing.generation_state == "ready":
            return existing
        for old_report in db.scalars(
            select(PeriodicTaskReport).where(PeriodicTaskReport.batch_id == existing.id)
        ):
            db.delete(old_report)
        db.flush()
        batch = existing
        batch.generated_at = _as_utc(current)
        batch.cutoff_at = _as_utc(cutoff_at)
        batch.cutoff_is_actual = cutoff_is_actual
        batch.generation_state = "ready"
        batch.generation_error = None
    else:
        batch = PeriodicTaskReportBatch(
            push_date=push_date,
            batch_kind=kind,
            user_id=user.id,
            scheduled_at=_as_utc(scheduled_at),
            generated_at=_as_utc(current),
            cutoff_at=_as_utc(cutoff_at),
            cutoff_is_actual=cutoff_is_actual,
            generation_state="ready",
            notification_state="pending",
        )
        db.add(batch)
        db.flush()

    created_reports: list[PeriodicTaskReport] = []
    for window in windows:
        data = compute_personal_period_report(db, user, window)
        rep = PeriodicTaskReport(
            batch_id=batch.id,
            user_id=user.id,
            user_name=user.name,
            push_date=push_date,
            report_kind=window.report_kind,
            period_start=window.period_start,
            period_end=window.period_end,
            period_start_at=_as_utc(window.period_start_at),
            period_end_at=_as_utc(window.period_end_at),
            cutoff_at=_as_utc(window.cutoff_at),
            cutoff_is_actual=window.cutoff_is_actual,
            total_count=data["total_count"],
            completed_count=data["completed_count"],
            incomplete_count=data["incomplete_count"],
            not_due_count=data["not_due_count"],
            excluded_count=data["excluded_count"],
            closed_count=data["closed_count"],
            assessed_count=data["assessed_count"],
            completion_rate=data["completion_rate"],
            snapshot=data["snapshot"],
        )
        db.add(rep)
        created_reports.append(rep)
    db.flush()

    title, content = render_wecom_report_message(kind, push_date, created_reports)
    batch.message_title = title
    batch.message_content = content
    db.flush()
    return batch


@contextmanager
def _transaction(source: Session | sessionmaker):
    # Keep explicit callers' transactions intact. The scheduler passes the factory,
    # so a complete personal report and its outbox event commit together immediately.
    if isinstance(source, Session):
        with source.begin_nested():
            yield source
    else:
        with source.begin() as session:
            if session.get_bind().dialect.name == "postgresql":
                session.execute(text("SET LOCAL lock_timeout = '2s'"))
            yield session


def _queue_person(db: Session, user_id: str, push_date: date, current: datetime) -> str:
    from app.services.business import enqueue

    if not periodic_reports_enabled(db):
        return "disabled"
    user = db.get(User, user_id)
    if not user or not user.active or not user.wecom_id:
        return "skipped_unbound"
    key = f"periodic-task-report:{push_date.isoformat()}:{user.id}"
    # Only the dispatcher owns delivery attempts, including ambiguous outcomes.
    state = db.scalar(select(OutboxEvent.state).where(OutboxEvent.event_key == key))
    if state is not None:
        return "reused_sent" if state == "sent" else "existing"
    batch = generate_user_batch(db, user, push_date, current)
    if batch is None or batch.notification_state == "sent":
        return "reused_sent"
    enqueue(db, key, "wecom", {
        "periodic_task_report": True,
        "batch_id": batch.id,
        "push_date": push_date.isoformat(),
        "batch_kind": batch.batch_kind,
        "user_ids": [user.id],
        "title": batch.message_title,
    })
    db.flush()
    event = db.scalars(select(OutboxEvent).where(OutboxEvent.event_key == key)).one()
    batch.outbox_event_id = event.id
    batch.notification_state = event.state
    batch.notification_error = event.last_error
    return "enqueued" if event.state == "pending" else "existing"


def _record_generation_failure(db, user_id, push_date, current, kind, error):
    batch = db.scalar(select(PeriodicTaskReportBatch).where(
        PeriodicTaskReportBatch.push_date == push_date, PeriodicTaskReportBatch.user_id == user_id,
    ).with_for_update())
    # A concurrent run or a commit with a lost acknowledgement may have succeeded.
    if batch and (batch.generation_state == "ready" or batch.notification_state == "sent"):
        return False
    if batch is None:
        scheduled, cutoff, actual = resolve_cutoff(push_date, current)
        batch = PeriodicTaskReportBatch(
            push_date=push_date, batch_kind=kind, user_id=user_id,
            scheduled_at=_as_utc(scheduled), generated_at=_as_utc(current),
            cutoff_at=_as_utc(cutoff), cutoff_is_actual=actual,
            generation_state="failed", notification_state="skipped",
        )
        db.add(batch)
    batch.generation_error = f"{type(error).__name__}：生成报表失败，请查看后台日志"
    return True


def enqueue_periodic_task_reports(
    db: Session | sessionmaker,
    current: datetime | None = None,
    *,
    force_push_date: date | None = None,
    ignore_hour_check: bool = False,
    user_ids: list[str] | None = None,
) -> dict:
    current = current or now()
    local = _as_china(current)
    push_date = force_push_date or local.date()
    kind = batch_kind_for_date(push_date)
    if kind is None:
        return {"state": "skipped", "reason": "非周一且非月初1日", "push_date": push_date.isoformat(), "enqueued": 0}
    if not ignore_hour_check and local.hour < 9:
        return {"state": "skipped", "reason": "未到09:00推送时间", "push_date": push_date.isoformat(), "enqueued": 0}
    with _transaction(db) as session:
        if not periodic_reports_enabled(session):
            return {"state": "skipped", "reason": "任务周报与月报推送开关未启用",
                    "push_date": push_date.isoformat(), "enqueued": 0}
        roster = select(User.id).where(User.active.is_(True)).order_by(User.id)
        if user_ids is not None:
            roster = roster.where(User.id.in_(user_ids))
        ids = list(session.scalars(roster))

    counts = dict(enqueued=0, reused_sent=0, skipped_unbound=0, existing=0)
    failed = []
    state = "ok"
    for user_id in ids:
        try:
            with _transaction(db) as session:
                outcome = _queue_person(session, user_id, push_date, current)
        except Exception as exc:
            logger.exception("Periodic report generation failed: push_date=%s user_id=%s", push_date, user_id)
            try:
                with _transaction(db) as session:
                    needs_retry = _record_generation_failure(session, user_id, push_date, current, kind, exc)
            except Exception:
                logger.exception("Failed to persist generation error for user %s", user_id)
                needs_retry = True
            if needs_retry:
                failed.append(user_id)
            else:
                counts["existing"] += 1
            continue
        if outcome == "disabled":
            state = "disabled"
            break
        counts[outcome] += 1

    return {
        "state": "partial" if failed else state,
        "push_date": push_date.isoformat(), "batch_kind": kind,
        **counts, "generation_failed": len(failed), "failed_user_ids": failed,
    }


def send_periodic_task_report(db: Session, event: OutboxEvent) -> dict:
    from app.services.integrations import NotConfigured, WeCom

    p = event.payload
    batch = locked_get(db, PeriodicTaskReportBatch, p.get("batch_id"))
    if batch is None:
        return {"skipped": "任务周报/月报记录不存在"}
    if batch.generation_state != "ready":
        batch.notification_state = "skipped"
        batch.notification_error = "报表生成未完成，跳过发送"
        return {"skipped": batch.notification_error}
    if batch.notification_state == "sent":
        return {"skipped": "该期个人任务报表已成功发送，不再重复发送"}

    user = db.get(User, batch.user_id)
    if not user or not user.active or not user.wecom_id:
        batch.notification_state = "failed"
        batch.notification_error = "收件人未绑定企业微信或已停用"
        raise NotConfigured(batch.notification_error)

    try:
        result = WeCom().send([user.wecom_id], batch.message_content)
    except Exception as exc:
        batch.notification_state = "failed"
        batch.notification_error = f"{type(exc).__name__}：{exc}"
        logger.error(
            "Periodic report send failed: push_date=%s kind=%s user_id=%s error=%s",
            batch.push_date.isoformat(), batch.batch_kind, user.id, batch.notification_error,
        )
        raise

    batch.notification_state = "sent"
    batch.notification_error = None
    batch.sent_at = now()
    logger.info(
        "Periodic report sent: push_date=%s kind=%s user_id=%s msgid=%s",
        batch.push_date.isoformat(), batch.batch_kind, user.id, result.get("msgid"),
    )
    return {
        **result,
        "batch_id": batch.id,
        "push_date": batch.push_date.isoformat(),
        "batch_kind": batch.batch_kind,
    }


def retry_failed_batch(db: Session, batch_id: str) -> dict:
    from app.services.business import enqueue

    batch = locked_get(db, PeriodicTaskReportBatch, batch_id)
    if batch is None:
        raise HTTPException(404, "报表推送记录不存在")
    if batch.notification_state == "sent":
        return {"state": "already_sent", "batch_id": batch.id}
    if batch.generation_state != "ready":
        raise HTTPException(409, "该报表尚未成功生成，请先重新生成后再推送")

    event = db.get(OutboxEvent, batch.outbox_event_id) if batch.outbox_event_id else None
    if event is None:
        event_key = f"periodic-task-report:{batch.push_date.isoformat()}:{batch.user_id}"
        event = db.scalar(select(OutboxEvent).where(OutboxEvent.event_key == event_key))
    if event is None:
        enqueue(
            db,
            f"periodic-task-report:{batch.push_date.isoformat()}:{batch.user_id}",
            "wecom",
            {
                "periodic_task_report": True,
                "batch_id": batch.id,
                "push_date": batch.push_date.isoformat(),
                "batch_kind": batch.batch_kind,
                "user_ids": [batch.user_id],
                "title": batch.message_title,
            },
        )
        db.flush()
        event = db.scalar(
            select(OutboxEvent).where(
                OutboxEvent.event_key == f"periodic-task-report:{batch.push_date.isoformat()}:{batch.user_id}"
            )
        )
        batch.outbox_event_id = event.id if event else None
    else:
        if event.state == "sent":
            batch.notification_state = "sent"
            return {"state": "already_sent", "batch_id": batch.id}
        if event.state in {"pending", "sending"}:
            return {"state": "already_queued", "batch_id": batch.id}
        if event.state == "uncertain":
            raise HTTPException(409, "消息送达状态不确定，请先核实，避免重复推送")
        event.state = "pending"
        event.available_at = now()
        event.last_error = None
    batch.notification_state = "pending"
    batch.notification_error = None
    db.flush()
    return {"state": "requeued", "batch_id": batch.id, "event_id": event.id if event else None}


def serialize_report_detail(db: Session, report: PeriodicTaskReport) -> dict:
    siblings = list(
        db.scalars(select(PeriodicTaskReport).where(PeriodicTaskReport.batch_id == report.batch_id))
    )
    siblings.sort(key=lambda r: REPORT_KIND_ORDER.index(r.report_kind))
    snapshot = report.snapshot or {}
    return {
        "id": report.id,
        "batch_id": report.batch_id,
        "user_id": report.user_id,
        "user_name": report.user_name,
        "push_date": report.push_date.isoformat(),
        "report_kind": report.report_kind,
        "report_kind_label": REPORT_KIND_LABELS.get(report.report_kind, report.report_kind),
        "title": REPORT_KIND_TITLES.get(report.report_kind, "个人任务报表"),
        "period_label": format_period_label(report),
        "period_start": report.period_start.isoformat(),
        "period_end": report.period_end.isoformat(),
        "cutoff_at": _as_china(report.cutoff_at).isoformat(),
        "cutoff_text": format_cutoff_text(report.cutoff_at, report.cutoff_is_actual),
        "cutoff_is_actual": report.cutoff_is_actual,
        "total_count": report.total_count,
        "completed_count": report.completed_count,
        "incomplete_count": report.incomplete_count,
        "not_due_count": report.not_due_count,
        "excluded_count": report.excluded_count,
        "closed_count": report.closed_count,
        "assessed_count": report.assessed_count,
        "completion_rate": report.completion_rate,
        "completion_rate_text": format_rate_text(report.completion_rate),
        "is_low_rate": report.completion_rate is not None and report.completion_rate < 0.8,
        "details": snapshot.get("details", []),
        "siblings": [
            {
                "id": s.id,
                "report_kind": s.report_kind,
                "label": REPORT_KIND_LABELS.get(s.report_kind, s.report_kind),
                "period_label": format_period_label(s),
            }
            for s in siblings
        ],
    }
