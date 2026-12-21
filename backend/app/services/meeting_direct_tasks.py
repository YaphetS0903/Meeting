from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from types import SimpleNamespace
from fastapi import HTTPException
from sqlalchemy import select
from app.models import CompletionRequest, Meeting, MeetingSeries, MeetingVersion, Task, TaskOwner, User, DirectAssignmentRequest
from app.services.business import today, audit, confirm_in_minutes, postpone_review_task
from app.services.access import can_confirm_meeting_results,can_manage_direct_task


def manual(db,actor,t):
    return actor.active and (actor.id==t.verifier_id or can_manage_direct_task(db,actor,t))


def serialize(db,tasks):
    if not tasks: return {}
    ids=[t.id for t in tasks]
    owners={k:[] for k in ids}
    for k,uid,name in db.execute(select(TaskOwner.task_id,User.id,User.name).join(User,User.id==TaskOwner.user_id).where(TaskOwner.task_id.in_(ids)).order_by(User.name,User.id)):
        owners[k].append((uid,name))
    issuers=dict(db.execute(select(User.id,User.name).where(User.id.in_({t.issuer_id for t in tasks}))).all())
    series=dict(db.execute(select(MeetingSeries.id,MeetingSeries.name).where(MeetingSeries.id.in_({t.series_id for t in tasks}))).all())
    reqs=dict(db.execute(select(CompletionRequest.task_id,CompletionRequest).join(Task,Task.id==CompletionRequest.task_id).where(Task.id.in_(ids),CompletionRequest.task_version==Task.version,CompletionRequest.state.in_(['pending','approved'])).order_by(CompletionRequest.state.desc(),CompletionRequest.created_at).execution_options(populate_existing=True)).all())
    out={}; day=today()
    for t in tasks:
        req=reqs.get(t.id)
        status=('已完成' if t.closed_at or t.status=='已完成' or (req and req.state=='approved') else '待验证' if req else '未完成' if t.due_date and t.due_date<=day else '未到期')
        out[t.id]=dict(id=t.id,task_id=t.id,task_version=t.version,code=t.code,content=t.content,requirements=t.requirements or '',deliverable=t.deliverable or '',issuer_id=t.issuer_id,issuer_name=issuers.get(t.issuer_id,''),owner_ids=[o[0] for o in owners[t.id]],owner_names=[o[1] for o in owners[t.id]],due_date=t.due_date.isoformat() if t.due_date else '',status=status,request_id=req.id if req else None,series_id=t.series_id,series_name=series.get(t.series_id,''),auto_linked=False,auto_matched=False,linked_meetings=[])
    return out


def automatic(db,m,sid,day):
    if not sid: return []
    def cutoff(day):
        return datetime.combine(day+timedelta(days=1),time.min,ZoneInfo('Asia/Shanghai')).astimezone(timezone.utc)
    def utc(ts): return ts.astimezone(timezone.utc) if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
    earlier=db.execute(select(Meeting.meeting_date,Meeting.created_at,Meeting.id).where(Meeting.series_id==sid,Meeting.published_version==0,Meeting.has_draft.is_(True),Meeting.historical.is_(False),Meeting.id!=m.id,Meeting.meeting_date<=day))
    prev=max((d for d,ts,mid in earlier if (d,utc(ts),mid)<(day,utc(m.created_at),m.id)),default=None)
    q=select(Task.id).where(Task.source_meeting_id.is_(None),Task.withdrawn_at.is_(None),Task.series_id==sid,Task.created_at<cutoff(day))
    if prev: q=q.where(Task.created_at>=cutoff(prev))
    return list(db.scalars(q.order_by(Task.due_date.asc().nulls_last(),Task.created_at.desc(),Task.id)))


def published(db,m):
    if not m.published_version: return {}
    return db.scalar(select(MeetingVersion.snapshot).where(MeetingVersion.meeting_id==m.id,MeetingVersion.number==m.published_version)) or {}


def resolve(db,m,data,actor,lock=False):
    if m.published_version: return published(db,m).get('direct_tasks') or [],{}
    if not data or m.historical or data.get('history_backfill'): return [],{}
    explicit=set(data.get('direct_task_ids') or []); excluded=set(data.get('direct_task_excluded_ids') or [])
    sid=data.get('series_id',m.series_id); day=data.get('meeting_date') or m.meeting_date
    if isinstance(day,str): day=date.fromisoformat(day)
    auto=automatic(db,m,sid,day)
    ids=[i for i in dict.fromkeys([*(data.get('direct_task_ids') or []),*auto]) if i not in excluded]
    if not ids: return [],{}
    q=select(Task).where(Task.id.in_(ids),Task.source_meeting_id.is_(None),Task.withdrawn_at.is_(None)).order_by(Task.id)
    if lock: q=q.with_for_update().execution_options(populate_existing=True)
    tasks={t.id:t for t in db.scalars(q)}
    rows=serialize(db,list(tasks.values())); shown=set()
    if any(r['status']=='已完成' for r in rows.values()):
        for entries in db.scalars(select(MeetingVersion.snapshot['direct_tasks']).join(Meeting,Meeting.id==MeetingVersion.meeting_id).where(Meeting.series_id==sid,MeetingVersion.number==Meeting.published_version,Meeting.historical.is_(False))):
            shown.update(r.get('id') or r.get('task_id') for r in entries or [] if r.get('status')=='已完成')
    result=[]
    for k in ids:
        if k not in rows: continue
        r=rows[k]
        if k in explicit:
            if actor and not manual(db,actor,tasks[k]):
                if lock: raise HTTPException(403,'没有关联该直派任务的权限')
                continue
        else:
            if r['series_id']!=sid or (r['status']=='已完成' and k in shown): continue
            r['auto_linked']=r['auto_matched']=True
        result.append(r)
    return result,tasks


def resolve_meeting_direct_tasks(db,meeting,data,*,actor=None):
    return resolve(db,meeting,data,actor)[0]


def validate_direct_changes(db,actor,meeting,data,before):
    if not any((data.get(k) or default)!=(before.get(k) or default) for k,default in [('direct_task_ids',[]),('direct_task_excluded_ids',[]),('direct_task_reviews',{})]): return
    if meeting.historical or meeting.published_version or data.get('history_backfill'): raise HTTPException(422,'历史或已发布会议不能重新评定直派任务')
    if not can_confirm_meeting_results(db,actor,meeting): raise HTTPException(403,'没有评定直派任务的权限')
    ids=set(data.get('direct_task_ids') or [])
    if ids:
        ts=list(db.scalars(select(Task).where(Task.id.in_(ids),Task.source_meeting_id.is_(None),Task.withdrawn_at.is_(None))))
        if len(ts)!=len(ids) or any(not manual(db,actor,t) for t in ts): raise HTTPException(403,'直派任务不可用或无权关联')


def review_snapshot(db,actor,meeting,data,*,publish_number=None):
    rows,tasks=resolve(db,meeting,data,actor,bool(publish_number))
    if meeting.published_version:
        validate_direct_changes(db,actor,meeting,data,published(db,meeting))
        return rows
    decisions=data.get('direct_task_reviews') or {};expected=set(decisions)|set(data.get('direct_task_ids') or [])
    if expected-{r['id'] for r in rows}: raise HTTPException(409,'直派任务已撤回或不再属于本次会议，请核对后移除失效关联')
    if expected and not can_confirm_meeting_results(db,actor,meeting): raise HTTPException(403,'没有评定直派任务的权限')
    actions=[]
    for r in rows:
        review=decisions.get(r['id'])
        if not review: continue
        t=tasks[r['id']]
        if review['task_version']!=t.version or review['original_status']!=r['status'] or review.get('request_id')!=r['request_id']:
            raise HTTPException(409,f'直派任务 {t.code} 的版本或验证状态已变化，请刷新后重新核对')
        status=review.get('status') or r['status']; due=review.get('postponed_due_date')
        if r['status']=='已完成' and (status!='已完成' or due): raise HTTPException(409,'已完成的直派任务不能重新打开或延期')
        if r['status']=='待验证' and (due or status not in ('待验证','已完成')): raise HTTPException(409,'直派任务已有待验证凭证，请先处理验证或在会议中确认完成')
        if due and (status=='已完成' or due<=max(r['due_date'],data['meeting_date'])): raise HTTPException(422,'延期日期必须晚于原计划和会议日期，已完成任务不能延期')
        if status=='未到期' and review.get('status') and (due or r['due_date'])<=data['meeting_date']: raise HTTPException(422,'请选择晚于会议日期的新计划日期，或将完成结果改为未完成')
        r.update(status=status,postponed_due_date=due,notes=review.get('notes',''))
        actions.append((t,r,review))
    if publish_number:
        for t,r,review in actions:
            if review.get('status')=='已完成' and review['original_status']!='已完成':
                confirm_in_minutes(db,actor,meeting,t,SimpleNamespace(id=t.id),publish_number)
                t.completion_reviewed=True
            elif r.get('postponed_due_date'):
                postpone_review_task(db,actor,t,date.fromisoformat(r['postponed_due_date']),meeting,False,False)
                r['task_version']=t.version
            elif review.get('status') and review['original_status']!='已完成': t.status=r['status']
            audit(db,actor,'task.direct_meeting_review',t,after={**review,'meeting_id':meeting.id,'meeting_version':publish_number},reason='会议跟进直派任务')
    return rows


def candidate_direct_tasks_for_meeting(db,meeting,actor):
    if meeting.historical or meeting.published_version or not can_confirm_meeting_results(db,actor,meeting): return []
    q=select(Task).where(Task.source_meeting_id.is_(None),Task.withdrawn_at.is_(None))
    if not actor.is_admin:
        q=q.where((Task.issuer_id==actor.id)|(Task.verifier_id==actor.id)|Task.id.in_(select(DirectAssignmentRequest.task_id).where(DirectAssignmentRequest.actor_id==actor.id)))
    ts=[t for t in db.scalars(q.order_by(Task.closed_at.is_not(None),Task.created_at.desc()).limit(300)) if manual(db,actor,t)]
    choices=serialize(db,ts)
    data={**meeting.draft,'direct_task_excluded_ids':[]}
    for row in resolve_meeting_direct_tasks(db,meeting,data,actor=actor): choices[row['id']]=row
    return list(choices.values())
