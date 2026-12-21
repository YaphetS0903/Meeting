"""API routes for personal periodic task weekly & monthly reports."""

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import admin_user, current_user
from app.models import PeriodicTaskReport, User
from app.services.periodic_task_reports import (
    REPORT_KIND_LABELS,
    format_cutoff_text,
    format_period_label,
    format_rate_text,
    retry_failed_batch,
    serialize_report_detail,
)

router = APIRouter(prefix="/api/periodic-task-reports", tags=["periodic-task-reports"])


@router.get("")
def list_my_periodic_reports(
    limit: int = Query(30, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    rows = list(
        db.scalars(
            select(PeriodicTaskReport)
            .where(PeriodicTaskReport.user_id == user.id)
            .order_by(PeriodicTaskReport.push_date.desc(), PeriodicTaskReport.created_at.desc())
            .limit(limit)
        )
    )
    return [
        {
            "id": r.id,
            "push_date": r.push_date.isoformat(),
            "report_kind": r.report_kind,
            "report_kind_label": REPORT_KIND_LABELS.get(r.report_kind, r.report_kind),
            "period_label": format_period_label(r),
            "cutoff_text": format_cutoff_text(r.cutoff_at, r.cutoff_is_actual),
            "total_count": r.total_count,
            "completed_count": r.completed_count,
            "incomplete_count": r.incomplete_count,
            "not_due_count": r.not_due_count,
            "excluded_count": r.excluded_count,
            "closed_count": r.closed_count,
            "completion_rate": r.completion_rate,
            "completion_rate_text": format_rate_text(r.completion_rate),
            "is_low_rate": r.completion_rate is not None and r.completion_rate < 0.8,
        }
        for r in rows
    ]


@router.get("/{report_id}")
def get_periodic_report_detail(
    report_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    report = db.get(PeriodicTaskReport, report_id)
    if report is None:
        raise HTTPException(404, "报表记录不存在")
    if report.user_id != user.id:
        raise HTTPException(403, "只能查看本人的任务报表")
    return serialize_report_detail(db, report)


@router.post("/batches/{batch_id}/retry")
def retry_periodic_report_batch(
    batch_id: str,
    db: Session = Depends(get_db),
    _admin: User = Depends(admin_user),
):
    result = retry_failed_batch(db, batch_id)
    db.commit()
    return result
