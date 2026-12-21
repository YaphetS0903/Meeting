from datetime import date
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.core.db import get_db
from app.core.security import current_user
from app.models import User
from app.services.direct_reporting import direct_report, export_direct_report
from app.services.performance_reporting import export_performance_report, performance_regular_details, performance_report
from app.services.realtime_reporting import export_realtime_report, realtime_report
from app.services.report_access import report_export_access

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/direct")
def statistics(
    start: date, end: date, department_id: str | None = None, person_id: str | None = None,
    status: str | None = None, issuer_scope: Literal["senior", "department"] = "senior",
    include_details: bool = False, details_only: bool = False,
    offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    return direct_report(
        db, user, start, end, department_id, person_id, status,
        include_details=include_details, details_only=details_only, offset=offset, limit=limit,
        issuer_scope=issuer_scope,
    )


@router.get("/direct/export")
def export(
    start: date, end: date, department_id: str | None = None, person_id: str | None = None,
    issuer_scope: Literal["senior", "department"] = "senior",
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    report_export_access(db, user, department_id, person_id)
    data = direct_report(db, user, start, end, department_id, person_id, all_details=True, issuer_scope=issuer_scope)
    filename = "部门领导直接派发任务统计.xlsx" if issuer_scope == "department" else "总经理执行总经理直接派发任务统计.xlsx"
    return Response(
        export_direct_report(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename)},
    )


@router.get("/performance")
def performance_statistics(
    start: date, end: date, department_id: str | None = None, person_id: str | None = None,
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    return performance_report(db, user, start, end, department_id, person_id)


@router.get("/performance/details")
def performance_details(
    start: date, end: date, person_id: str, department_id: str | None = None,
    source: Literal["regular", "direct"] = "regular",
    status: Literal["已完成", "未完成", "未到期", "不统计", "已关闭"] | None = None,
    offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    if source == "direct":
        return direct_report(
            db, user, start, end, department_id, person_id, status,
            details_only=True, offset=offset, limit=limit, performance_details=True,
        )
    return performance_regular_details(
        db, user, start, end, department_id, person_id,
        status=status, offset=offset, limit=limit,
    )


@router.get("/performance/export")
def performance_export(
    start: date, end: date, department_id: str | None = None, person_id: str | None = None,
    db: Session = Depends(get_db), user: User = Depends(current_user),
):
    report_export_access(db, user, department_id, person_id)
    data = performance_report(db, user, start, end, department_id, person_id)
    return Response(
        export_performance_report(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote("绩效统计.xlsx")},
    )


@router.get("/realtime")
def realtime_statistics(
    start: date,
    end: date,
    department_id: str | None = None,
    person_id: str | None = None,
    source: Literal["all", "meeting", "direct"] = "all",
    status: str | None = None,
    details_only: bool = False,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    return realtime_report(
        db,
        user,
        start,
        end,
        department_id=department_id,
        person_id=person_id,
        source=source,
        status=status,
        details_only=details_only,
        offset=offset,
        limit=limit,
    )


@router.get("/realtime/export")
def realtime_export(
    start: date,
    end: date,
    department_id: str | None = None,
    person_id: str | None = None,
    source: Literal["all", "meeting", "direct"] = "all",
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    report_export_access(db, user, department_id, person_id)
    data = realtime_report(db, user, start, end, department_id=department_id, person_id=person_id, source=source)
    return Response(
        export_realtime_report(data),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote("实时任务单统计.xlsx")},
    )
