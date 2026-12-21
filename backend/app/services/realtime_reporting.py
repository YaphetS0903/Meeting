"""Real-time task completion statistics grouped by task due_date.

Complements snapshot-based meeting reports by capturing tasks whose due_date
falls inside the selected period even before the next review meeting is published.
"""

from copy import copy
from datetime import date
from io import BytesIO
from typing import Literal

from fastapi import HTTPException
from openpyxl import Workbook
from sqlalchemy import and_, case, distinct, func, or_, select
from sqlalchemy.orm import aliased

from app.models import Assessment, CompletionRequest, Meeting, Task, TaskOwner, User
from app.services.access import department_subtree_ids
from app.services.business import today
from app.services.exports import style_sheet, text_cell
from app.services.report_access import report_filters
from app.services.senior_meetings import SENIOR_PARTICIPANTS, senior_meeting_ids

STATUSES = ("已完成", "待验证", "到期未验证", "未完成", "未到期", "不统计", "已关闭")
ASSESSED_STATUSES = ("已完成", "待验证", "到期未验证", "未完成")


def _scoped_rows(
    db,
    actor,
    department_id: str | None = None,
    person_id: str | None = None,
    source: Literal["all", "meeting", "direct"] = "all",
):
    access, person_id = report_filters(db, actor, department_id, person_id)
    people = access.people().with_only_columns(User.id)
    if access.mode == "self":
        people = people.where(User.id == actor.id)
    if department_id:
        people = people.where(User.department_id.in_(department_subtree_ids(db, department_id)))
    if person_id:
        people = people.where(User.id == person_id)

    ranked_assessment = (
        select(
            Assessment.task_id.label("task_id"),
            Assessment.user_id.label("user_id"),
            Assessment.status.label("status"),
            func.row_number()
            .over(
                partition_by=(Assessment.task_id, Assessment.user_id),
                order_by=(Meeting.meeting_date.desc(), Assessment.created_at.desc(), Assessment.id.desc()),
            )
            .label("rn"),
        )
        .join(Meeting, Meeting.id == Assessment.meeting_id)
        .where(
            Assessment.task_id.is_not(None),
            Meeting.published_version == Assessment.meeting_version,
        )
        .subquery()
    )
    latest_assessment = (
        select(
            ranked_assessment.c.task_id,
            ranked_assessment.c.user_id,
            ranked_assessment.c.status,
        )
        .where(ranked_assessment.c.rn == 1)
        .subquery()
    )

    current_request = (
        select(CompletionRequest.id)
        .where(
            CompletionRequest.task_id == Task.id,
            CompletionRequest.task_version == Task.version,
        )
        .correlate(Task)
    )
    approved_exists = current_request.where(CompletionRequest.state == "approved").exists()
    pending_exists = current_request.where(
        CompletionRequest.state == "pending",
        Task.closed_at.is_(None),
    ).exists()

    day = today()
    status_expr = case(
        (latest_assessment.c.status == "不统计", "不统计"),
        (latest_assessment.c.status == "关闭", "已关闭"),
        (
            or_(
                latest_assessment.c.status == "已完成",
                approved_exists,
                Task.status == "已完成",
                Task.closed_at.is_not(None),
            ),
            "已完成",
        ),
        (latest_assessment.c.status == "未完成", "未完成"),
        (pending_exists, "待验证"),
        (Task.due_date < day, "到期未验证"),
        else_="未到期",
    )

    query = (
        select(
            Task.id.label("task_id"),
            User.id.label("user_id"),
            User.name.label("user_name"),
            User.active.label("active"),
            User.department_id.label("department_id"),
            Task.due_date.label("due_date"),
            Task.source_meeting_id.label("source_meeting_id"),
            status_expr.label("status"),
        )
        .select_from(Task)
        .join(TaskOwner, TaskOwner.task_id == Task.id)
        .join(User, User.id == TaskOwner.user_id)
        .outerjoin(
            latest_assessment,
            (latest_assessment.c.task_id == Task.id) & (latest_assessment.c.user_id == User.id),
        )
        .where(
            Task.withdrawn_at.is_(None),
            User.id.in_(people),
        )
    )
    allowed_meetings = senior_meeting_ids(db)
    senior_issuers = tuple(SENIOR_PARTICIPANTS)
    if source == "meeting":
        query = query.where(Task.source_meeting_id.in_(allowed_meetings))
    elif source == "direct":
        query = query.where(Task.source_meeting_id.is_(None), Task.issuer_id.in_(senior_issuers))
    else:
        query = query.where(
            or_(
                Task.source_meeting_id.in_(allowed_meetings),
                and_(Task.source_meeting_id.is_(None), Task.issuer_id.in_(senior_issuers)),
            )
        )
    return query


def _metrics_from_counts(counts: dict[str, int]):
    completed = counts.get("已完成", 0)
    pending_verify = counts.get("待验证", 0)
    overdue_unverified = counts.get("到期未验证", 0)
    incomplete = counts.get("未完成", 0)
    not_due = counts.get("未到期", 0)
    excluded = counts.get("不统计", 0)
    closed = counts.get("已关闭", 0)
    assessed = completed + pending_verify + overdue_unverified + incomplete
    items = assessed + not_due + excluded + closed
    return {
        "items": items,
        "assessed": assessed,
        "completed": completed,
        "pending_verify": pending_verify,
        "overdue_unverified": overdue_unverified,
        "incomplete": incomplete,
        "not_due": not_due,
        "excluded": excluded,
        "closed": closed,
        "counts": {status: counts.get(status, 0) for status in STATUSES},
        "rate": completed / assessed if assessed else None,
    }


def realtime_report(
    db,
    actor,
    start: date,
    end: date,
    department_id: str | None = None,
    person_id: str | None = None,
    source: Literal["all", "meeting", "direct"] = "all",
    status: str | None = None,
    *,
    details_only: bool = False,
    offset: int = 0,
    limit: int = 20,
):
    if start > end:
        raise HTTPException(422, "开始日期不能晚于结束日期")
    if status and status not in STATUSES:
        raise HTTPException(422, "无效的实时任务状态")

    scoped = _scoped_rows(db, actor, department_id, person_id, source)
    rows = scoped.where(Task.due_date.between(start, end)).subquery()
    day = today()
    result: dict = {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "as_of": day.isoformat(),
        "source": source,
    }

    if not details_only:
        grouped = db.execute(
            select(
                rows.c.user_id,
                rows.c.user_name,
                rows.c.active,
                rows.c.status,
                func.count(distinct(rows.c.task_id)).label("cnt"),
            )
            .group_by(rows.c.user_id, rows.c.user_name, rows.c.active, rows.c.status)
        ).mappings()
        by_user: dict[str, dict] = {}
        summary_counts: dict[str, int] = dict.fromkeys(STATUSES, 0)
        for row in grouped:
            uid = row["user_id"]
            entry = by_user.setdefault(
                uid,
                {
                    "id": uid,
                    "label": row["user_name"],
                    "active": row["active"],
                    "counts": dict.fromkeys(STATUSES, 0),
                },
            )
            entry["counts"][row["status"]] += row["cnt"]
            summary_counts[row["status"]] += row["cnt"]

        ordered = sorted(
            by_user.values(),
            key=lambda r: (
                not r["active"],
                -r["counts"]["到期未验证"],
                -r["counts"]["待验证"],
                r["label"],
                r["id"],
            ),
        )
        undated = scoped.where(Task.due_date.is_(None)).subquery()
        undated_count = db.scalar(select(func.count(distinct(undated.c.task_id)))) or 0
        result.update(
            summary=_metrics_from_counts(summary_counts),
            groups=[
                {
                    "id": entry["id"],
                    "label": entry["label"],
                    "active": entry["active"],
                    **_metrics_from_counts(entry["counts"]),
                }
                for entry in ordered
            ],
            undated_count=undated_count,
        )

    if details_only:
        filtered = select(rows.c.task_id, rows.c.user_id, rows.c.user_name, rows.c.status)
        if status:
            filtered = filtered.where(rows.c.status == status)
        filtered_sq = filtered.subquery()
        result["details_total"] = db.scalar(select(func.count()).select_from(filtered_sq)) or 0

        verifier = aliased(User)
        source_meeting = aliased(Meeting)
        page_rows = db.execute(
            select(
                Task,
                filtered_sq.c.user_name.label("owner_name"),
                filtered_sq.c.status.label("rt_status"),
                verifier.name.label("verifier_name"),
                source_meeting.title.label("meeting_title"),
                source_meeting.meeting_date.label("meeting_date"),
            )
            .join(Task, Task.id == filtered_sq.c.task_id)
            .outerjoin(verifier, verifier.id == Task.verifier_id)
            .outerjoin(source_meeting, source_meeting.id == Task.source_meeting_id)
            .order_by(Task.due_date.asc(), Task.created_at.desc(), Task.id)
            .offset(offset)
            .limit(limit)
        ).all()

        task_ids = {t.id for t, *_ in page_rows}
        pending_reqs = {}
        if task_ids:
            for req in db.scalars(
                select(CompletionRequest)
                .where(
                    CompletionRequest.task_id.in_(task_ids),
                    CompletionRequest.state == "pending",
                )
                .order_by(CompletionRequest.created_at.desc())
            ):
                pending_reqs.setdefault(req.task_id, req)

        details = []
        for task, owner_name, rt_status, verifier_name, meeting_title, meeting_date in page_rows:
            overdue_days = (
                (day - task.due_date).days
                if task.due_date and task.due_date < day and rt_status in ("到期未验证", "待验证", "未完成")
                else 0
            )
            req = pending_reqs.get(task.id)
            details.append(
                {
                    "task_id": task.id,
                    "content": task.content,
                    "owner_name": owner_name,
                    "verifier_name": verifier_name or "",
                    "due_date": task.due_date.isoformat() if task.due_date else None,
                    "overdue_days": overdue_days,
                    "status": rt_status,
                    "source_type": "meeting" if task.source_meeting_id else "direct",
                    "source_label": meeting_title or ("会议任务" if task.source_meeting_id else "直接派发"),
                    "meeting_date": meeting_date.isoformat() if meeting_date else None,
                    "has_pending_evidence": bool(req),
                    "evidence_explanation": req.explanation if req else "",
                }
            )
        result["details"] = details

    return result


def export_realtime_report(data: dict) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "实时任务单统计"
    labels = [
        "姓名",
        "任务总数",
        "应完成数",
        "已完成",
        "待验证（已交凭证）",
        "到期未验证",
        "未完成",
        "未到期",
        "不统计",
        "已关闭",
        "实时完成率",
    ]
    source_map = {"all": "全部任务", "meeting": "仅会议任务", "direct": "仅直接派发"}
    values = [
        [
            "计划完成周期",
            data["start"],
            data["end"],
            "统计截至",
            data["as_of"],
            "任务来源",
            source_map.get(data.get("source", "all"), "全部任务"),
        ],
        labels,
    ]
    rows = list(data["groups"])
    if len(rows) > 1:
        rows.append({"label": "合计（按人）", **data["summary"]})
    for row in rows:
        name = row["label"] + ("（已停用）" if row.get("active") is False else "")
        values.append(
            [
                name,
                row["items"],
                row["assessed"],
                row["completed"],
                row["pending_verify"],
                row["overdue_unverified"],
                row["incomplete"],
                row["not_due"],
                row["excluded"],
                row["closed"],
                "—" if row["rate"] is None else row["rate"],
            ]
        )
    values += [
        ["统计归属口径", "严格按任务单计划完成日期（due_date）归属所选周期，不受会议召开时间差影响。"],
        ["实时完成率公式", "已完成 ÷（已完成＋待验证＋到期未验证＋未完成）；未到期与不统计不计入分母。"],
        ["未设计划完成日期（未计入）", data.get("undated_count", 0)],
    ]
    for n, row in enumerate(values, 1):
        for column, value in enumerate(row, 1):
            text_cell(sheet.cell(n, column), value)
    style_sheet(sheet, [20, 12, 12, 12, 18, 14, 12, 12, 12, 12, 14])
    for index, row in enumerate(rows, 3):
        value = row["rate"]
        if value is None:
            continue
        cell = sheet.cell(index, len(labels))
        cell.number_format = "0.0%"
        if value < 0.8:
            font = copy(cell.font)
            font.color = "B91C1C"
            cell.font = font
    sheet.freeze_panes = "B3"
    output = BytesIO()
    book.save(output)
    return output.getvalue()
