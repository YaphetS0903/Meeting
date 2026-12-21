"""Per-person assessment combining the two existing, authorized report sources.

Also supplements meeting-sourced tasks whose due_date falls inside the period
but have never been reviewed in any published meeting (Option A + Rule 1:
overdue unverified / pending-verification tasks count as incomplete until
verified, so tasks from meetings without a follow-up session never disappear).
"""

from copy import copy
from datetime import date
from io import BytesIO

from fastapi import HTTPException
from openpyxl import Workbook
from sqlalchemy import case, distinct, func, or_, select

from app.models import Assessment, CompletionRequest, Meeting, Task, TaskOwner, User
from app.services.access import department_subtree_ids
from app.services.business import today
from app.services.direct_reporting import direct_report
from app.services.exports import style_sheet, text_cell
from app.services.report_access import report_filters
from app.services.reporting import report
from app.services.senior_meetings import senior_meeting_ids


STATUS_FIELDS = ("completed", "incomplete", "not_due", "excluded", "closed")


def metrics(completed=0, incomplete=0, not_due=0, excluded=0, closed=0):
    assessed = completed + incomplete
    return dict(
        items=assessed + not_due + excluded + closed,
        assessed=assessed,
        completed=completed,
        incomplete=incomplete,
        not_due=not_due,
        excluded=excluded,
        closed=closed,
        rate=completed / assessed if assessed else None,
    )


def combine_metrics(values):
    totals = dict.fromkeys(STATUS_FIELDS, 0)
    for value in values:
        for key in STATUS_FIELDS:
            totals[key] += value[key]
    return metrics(**totals)


def _unassessed_meeting_base_query(db, actor, start: date, end: date, department_id=None, person_id=None):
    access, person_id = report_filters(db, actor, department_id, person_id)
    people = access.people().with_only_columns(User.id)
    if access.mode == "self":
        people = people.where(User.id == actor.id)
    if department_id:
        people = people.where(User.department_id.in_(department_subtree_ids(db, department_id)))
    if person_id:
        people = people.where(User.id == person_id)

    has_published_assessment = (
        select(Assessment.id)
        .join(Meeting, Meeting.id == Assessment.meeting_id)
        .where(
            Assessment.task_id == Task.id,
            Assessment.user_id == User.id,
            Meeting.published_version == Assessment.meeting_version,
        )
        .correlate(Task, User)
        .exists()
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
    bucket_expr = case(
        (or_(approved_exists, Task.closed_at.is_not(None), Task.status == "已完成"), "completed"),
        (Task.due_date <= day, "incomplete"),
        else_="not_due",
    )
    detail_status_expr = case(
        (or_(approved_exists, Task.closed_at.is_not(None), Task.status == "已完成"), "已完成"),
        (pending_exists, "待验证（已交凭证）"),
        (Task.due_date <= day, "到期未验证"),
        else_="未到期",
    )

    return (
        select(
            Task.id.label("task_id"),
            Task.content.label("content"),
            Task.due_date.label("due_date"),
            User.id.label("user_id"),
            User.name.label("user_name"),
            User.active.label("active"),
            Meeting.title.label("meeting_title"),
            Meeting.meeting_date.label("meeting_date"),
            bucket_expr.label("bucket"),
            detail_status_expr.label("detail_status"),
        )
        .select_from(Task)
        .join(TaskOwner, TaskOwner.task_id == Task.id)
        .join(User, User.id == TaskOwner.user_id)
        .join(Meeting, Meeting.id == Task.source_meeting_id)
        .where(
            Task.source_meeting_id.in_(senior_meeting_ids(db)),
            Task.withdrawn_at.is_(None),
            Task.due_date.between(start, end),
            User.id.in_(people),
            ~has_published_assessment,
        )
    )


def performance_meeting_report(db, actor, start, end, department_id, person_id, **options):
    if start > end:
        raise HTTPException(422, "开始日期不能晚于结束日期")
    return report(
        db,
        actor,
        start,
        end,
        "department_people",
        department_id=department_id,
        person_id=person_id,
        include_details=False,
        meeting_ids=senior_meeting_ids(db),
        by_due_date=True,
        **options,
    )


def performance_regular_details(
    db,
    actor,
    start: date,
    end: date,
    department_id=None,
    person_id=None,
    status=None,
    offset: int = 0,
    limit: int = 20,
):
    if start > end:
        raise HTTPException(422, "开始日期不能晚于结束日期")
    mapped_status = "关闭" if status == "已关闭" else status
    assessed_res = report(
        db,
        actor,
        start,
        end,
        "department_people",
        department_id=department_id,
        person_id=person_id,
        status=mapped_status,
        include_details=False,
        details_only=True,
        offset=0,
        limit=1000,
        meeting_ids=senior_meeting_ids(db),
        by_due_date=True,
    )
    rows = list(assessed_res.get("details", []))

    bucket_filter = {"已完成": "completed", "未完成": "incomplete", "未到期": "not_due"}.get(status)
    if status is None or bucket_filter is not None:
        base_sq = _unassessed_meeting_base_query(db, actor, start, end, department_id, person_id).subquery()
        q = select(base_sq)
        if bucket_filter is not None:
            q = q.where(base_sq.c.bucket == bucket_filter)
        for item in db.execute(q.order_by(base_sq.c.due_date.asc(), base_sq.c.task_id)).mappings():
            rows.append(
                {
                    "task_id": item["task_id"],
                    "meeting_title": item["meeting_title"],
                    "meeting_date": item["meeting_date"].isoformat() if item["meeting_date"] else "",
                    "content": item["content"],
                    "due_date": item["due_date"].isoformat() if item["due_date"] else "",
                    "status": item["detail_status"],
                    "user_name": item["user_name"],
                }
            )

    rows.sort(key=lambda r: (r.get("meeting_date") or "", r.get("due_date") or ""), reverse=True)
    total = len(rows)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "details_total": total,
        "details": rows[offset : offset + limit],
    }


def performance_report(db, actor, start: date, end: date, department_id=None, person_id=None):
    regular = performance_meeting_report(db, actor, start, end, department_id, person_id)
    direct = direct_report(db, actor, start, end, department_id, person_id)
    groups = {}
    for source, rows in [("regular", regular["groups"]), ("direct", direct["groups"])]:
        for row in rows:
            group = groups.setdefault(
                row["id"],
                dict(
                    id=row["id"],
                    label=row["label"],
                    active=row["active"],
                    regular=metrics(),
                    direct=metrics(),
                    meetings=[],
                ),
            )
            if source == "regular":
                counts = row["counts"]
                group[source] = metrics(
                    completed=counts["已完成"],
                    incomplete=counts["未完成"],
                    not_due=counts["未到期"],
                    excluded=counts["不统计"],
                    closed=counts["关闭"],
                )
                group["meetings"] = row.get("meetings", [])
            else:
                group[source] = metrics(
                    completed=row["due_completed"],
                    incomplete=row["due_items"] - row["due_completed"],
                    not_due=row["items"] - row["due_items"],
                )

    unassessed_sq = _unassessed_meeting_base_query(db, actor, start, end, department_id, person_id).subquery()
    extra_rows = db.execute(
        select(
            unassessed_sq.c.user_id,
            unassessed_sq.c.user_name,
            unassessed_sq.c.active,
            unassessed_sq.c.bucket,
            func.count(distinct(unassessed_sq.c.task_id)).label("cnt"),
        ).group_by(
            unassessed_sq.c.user_id,
            unassessed_sq.c.user_name,
            unassessed_sq.c.active,
            unassessed_sq.c.bucket,
        )
    ).mappings()
    for er in extra_rows:
        group = groups.setdefault(
            er["user_id"],
            dict(
                id=er["user_id"],
                label=er["user_name"],
                active=er["active"],
                regular=metrics(),
                direct=metrics(),
                meetings=[],
            ),
        )
        cur = group["regular"]
        add = {er["bucket"]: er["cnt"]}
        group["regular"] = metrics(
            completed=cur["completed"] + add.get("completed", 0),
            incomplete=cur["incomplete"] + add.get("incomplete", 0),
            not_due=cur["not_due"] + add.get("not_due", 0),
            excluded=cur["excluded"],
            closed=cur["closed"],
        )

    ordered = sorted(groups.values(), key=lambda row: (not row["active"], row["label"], row["id"]))
    for row in ordered:
        row["total"] = combine_metrics((row["regular"], row["direct"]))
    summary = {
        source: combine_metrics(row[source] for row in ordered)
        for source in ("regular", "direct", "total")
    }
    return dict(
        start=start.isoformat(),
        end=end.isoformat(),
        as_of=today().isoformat(),
        groups=ordered,
        summary=summary,
        undated_count=direct["undated_count"],
    )


def export_performance_report(data):
    book = Workbook()
    sheet = book.active
    sheet.title = "绩效统计"
    labels = ["姓名", "任务总数", "已完成", "未完成", "未到期", "不统计", "已关闭", "绩效达成率"]
    values = [["统计周期", data["start"], data["end"], "统计截至", data["as_of"]], labels]
    rows = list(data["groups"])
    if len(rows) > 1:
        rows.append(dict(label="合计（按人）", **data["summary"]))
    for row in rows:
        name = row["label"] + ("（已停用）" if row.get("active") is False else "")
        total = row["total"]
        values.append(
            [
                name,
                total["items"],
                *(total[key] for key in STATUS_FIELDS),
                "—" if total["rate"] is None else total["rate"],
            ]
        )
    values += [
        [
            "会议纪要口径",
            "已评定任务按会议评定统计；周期内到期但尚未开会评定的会议任务按截止日自动补入（已到期未验证/待验证暂计未完成，验证通过后转已完成）。",
        ],
        ["派发口径", "按最新计划完成日期；已到期任务计入考核，仅验证通过算完成，待验证不算完成。"],
        ["合计口径", "已完成 ÷（已完成＋未完成）。共同负责的任务按每人计数。"],
        ["未设计划完成日期（未计入）", data["undated_count"]],
    ]
    for n, row in enumerate(values, 1):
        for column, value in enumerate(row, 1):
            text_cell(sheet.cell(n, column), value)
    style_sheet(sheet, [24] + [14] * (len(labels) - 1))
    for index, row in enumerate(rows, 3):
        value = row["total"]["rate"]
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
