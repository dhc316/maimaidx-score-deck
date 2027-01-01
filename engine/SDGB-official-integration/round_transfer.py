"""ScoreDesk configurable 1/3-track workflow; normal auth, explicit review, one write."""
import copy,json,secrets,subprocess,threading,time,uuid
from pathlib import Path
from dataclasses import replace
import normal_play_three_transfer as legacy
from official_allnet import ROOT,sha
from official_player_session import OfficialRpc,QrBudget,ProtocolError,DeadlineExceeded
from engine_command import python_command
from score_transfer import canonical,index_music,offline_plan,encrypted_write
from final_readback import read_after_write,result_message,completed_result
from response_diagnostics import safe_response
import round_core as core

MODE=core.MODE;API=legacy.API;DIRECTORY=ROOT/'private/scoredesk-round-v2'
CURRENT_JOB=None
_JOB_LOCK=threading.Lock()

def context_data(cases):
    import native_context
    if any(c['simulated_normal_play']['context_sha256']!=native_context.digest() for c in cases):raise ValueError('原生静态数据表哈希已变化')
    return legacy.base.core.prepare_context(native_context.context())

def require_ready(job=None):
    legacy.base.core.load_playlog_schema()
    from bridge_assets import bundled_bridge
    bundled_bridge()
    job=job or CURRENT_JOB
    if not job:raise ValueError('先在工作台校验并选择本轮曲目')
    cases=job['cases'];core.validate_cases(cases,job['track_seconds'],job.get('timing'));ctx=context_data(cases)
    if (job.get('timing') or {}).get('mode')=='adaptive':
        from music_timing import adaptive_from_cases
        from official_allnet import PACKAGE
        if canonical(adaptive_from_cases(PACKAGE,cases))!=canonical(job['timing']):raise ValueError('音频资源与本次自适应时间计划不一致')
    for case in cases:
        catalog=case['catalog_match']
        for key in ('chart','metadata'):
            if sha(Path(catalog[key]).read_bytes())!=catalog[key+'_sha256']:raise ValueError('谱面材料哈希变化')
        spec=legacy.base.core.spec(case);meta=ctx['catalog'].get(spec['target'])
        if not meta or meta['maxNotes']!=spec['notes']:raise ValueError('曲目/难度或物量不在已验证本地曲库中')
    return dict(mode=MODE,tracks=len(cases),experiment=False)

def ready_context(notify=lambda text:None):
    # Does not depend on legacy fixed-account/case preflight.
    try:return legacy.base.legacy.latest_context()
    except ValueError:
        notify('刷新所选机台正常联网状态；不登录玩家、不写成绩……')
        cmd=python_command([str(ROOT/'live_healthcheck.py'),'--live'])
        p=subprocess.run(cmd,cwd=ROOT,capture_output=True,encoding='utf8',errors='replace',timeout=190,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        log=dict(command=cmd,exit_code=p.returncode,stdout=p.stdout,stderr=p.stderr)
        (ROOT/'evidence'/('scoredesk-connectivity-'+uuid.uuid4().hex+'.json')).write_text(json.dumps(log,ensure_ascii=False,indent=2),encoding='utf8')
        if p.returncode:raise ValueError('机台联网检查失败；详见engine/evidence/scoredesk-connectivity记录；未交换登录码')
        return legacy.base.legacy.latest_context()

class OperationBudget(QrBudget):
    """Finite deadline for an ALREADY accepted game session; not QR validity."""
    def require(self,reserve=0):
        left=min(self.expires_utc-self.clock(),self.expires_monotonic-self.monotonic_clock())
        if left<=reserve:raise DeadlineExceeded('本次已登录操作超时，停止并清理本工具会话；不会复用登录码')
        return left

def attempt_key(job,uid):
    fingerprints=[offline_plan(legacy.base.score_case(c))['case_fingerprint'] for c in job['cases']]
    return sha(canonical([MODE,uid,len(fingerprints),fingerprints]))

def previous_record(job,uid,directory=None):
    """History is advisory, not a permanent lock. Final review authorizes a retry."""
    from player_authorization import protect
    key=attempt_key(job,uid);folder=Path(directory or DIRECTORY);stems={}
    for p in folder.glob(key+'*'):
        if p.suffix not in ('.dpapi','.reserved') or not (p.stem==key or p.stem.startswith(key+'-')):continue
        try:mtime=p.stat().st_mtime
        except OSError:continue
        stems[p.stem]=max(mtime,stems.get(p.stem,mtime))
    recent=[]
    for stem in sorted(stems,key=stems.get)[-5:]:
        path=folder/(stem+'.dpapi');item=dict(record=stem,state='RESERVED_OR_UNKNOWN',score_upload_succeeded=None)
        try:has_record=path.is_file()
        except OSError:continue
        if has_record:
            try:
                record=json.loads(protect(path.read_bytes(),decrypt=True));verification=record.get('verification') or {}
                item.update(state=record.get('state','UNKNOWN'),score_upload_succeeded=verification.get('score_upload_succeeded'),track_seconds=record.get('summary',{}).get('track_seconds'))
            except Exception:item['state']='RECORD_UNREADABLE'
        recent.append(item)
    historical=False  # Factory package never imports a different user's history.
    return dict(count=len(stems),recent=recent,historical_confirmed_success=historical,confirmation='EXISTING_FINAL_REVIEW')

def new_attempt_path(job,uid,directory=None):
    # Every user-confirmed attempt has independent .reserved/.dpapi evidence.
    return Path(directory or DIRECTORY)/(attempt_key(job,uid)+'-'+uuid.uuid4().hex+'.dpapi')

def wait_finish(session,finish,seconds,count,cancel,notify,track_intervals=None):
    intervals=track_intervals or [seconds]*count;total=sum(intervals);boundaries=[];n=0
    for value in intervals:n+=value;boundaries.append(n)
    left=max(0,finish-session.budget.clock()-session.context.timezone_offset);mono_end=session.budget.monotonic_clock()+left;last=None
    while True:
        left=max(finish-session.budget.clock()-session.context.timezone_offset,mono_end-session.budget.monotonic_clock())
        if left<=0:return
        if cancel():raise ValueError('已取消准备，尚未上传')
        session.budget.require(left+80);bucket=int(left)//max(1,total//30)
        if bucket!=last:
            elapsed=max(0,total-left);track=next((i+1 for i,b in enumerate(boundaries) if elapsed<b),count);notify('正在模拟第%d/%d轨，整轮还需约%d秒；尚未提交。'%(track,count,int(left+.999)));last=bucket
        time.sleep(min(1,left))

def apply_once(session,job,review,notify,cancel,bind,directory=None):
    session.budget.require(150);notify('读取本次账号基线及各首成绩；尚未写入……');before=legacy.base.read_snapshot(session)
    profile=before['profile']['userData'];uid=session.user_id
    bind(uid,profile.get('userName',''))
    previous=previous_record(job,uid,directory)
    ctx=context_data(job['cases']);ctx['clientId']=session.context.client_id;ctx['machinePlayCount']=job['machine'].get('runtime_base_count',0)
    seconds=job['track_seconds'];count=len(job['cases']);timing=job.get('timing');intervals=core.intervals_for(job['cases'],seconds,timing);finish=max(int(session.budget.clock())+session.context.timezone_offset,session.login_date_time+sum(intervals))
    random_value=secrets.randbelow(1037932)+1
    body,summary=core.build_payload(job['cases'],before,session.context,ctx,uid,session.login_id,session.login_date_time,finish,random_value,seconds,timing)
    plan=core.PreparedRound(canonical(body),canonical(before),legacy.base.serial_context(ctx),session.context,copy.deepcopy(job['cases']),uid,session.login_id,session.login_date_time,finish,random_value,track_seconds=seconds,timing=copy.deepcopy(timing))
    summary.update(user_mask='…'+str(uid)[-4:],official_name=profile.get('userName',''),account_alias=job['account']['name'],machine_alias=job['machine']['name'],official_store=session.context.place_name,
        plan_sha256=sha(plan.request_bytes),runtime_machine_fields_generated=True,simulated_machine_meter=ctx['machinePlayCount']+1,previous_attempts=previous)
    if review(summary,session.budget) is not True:return dict(state='CANCELLED_BEFORE_WRITE',score_upload_attempted=False,score_upload_succeeded=False)
    wait_finish(session,finish,seconds,count,cancel,notify,track_intervals=intervals)
    session.budget.require(80);notify('提交前再次核对账号基线……')
    if canonical(legacy.base.read_snapshot(session))!=canonical(before):raise ValueError('预览期间账号变化，未写入')
    plan=replace(plan,approved=True);plan.validate_wire(API,body,uid)
    if cancel():raise ValueError('已取消准备，尚未上传')
    path=new_attempt_path(job,uid,directory);path.parent.mkdir(parents=True,exist_ok=True)
    with path.with_suffix('.reserved').open('xb'):pass
    record=dict(state='WRITE_RESERVED',mode=MODE,experiment=False,request=body,before=before,summary=summary);encrypted_write(path,record,exclusive=True);reply=None;verification=None
    try:
        notify('仅发送一次结算请求……');reply=session.rpc.call(API,body,uid,session.budget,score_update=plan);record['receipt']=reply
        record['state']='RECEIPT_ACCEPTED' if type(reply.get('returnCode')) is int and reply['returnCode']==1 else 'SERVER_REJECTED'
    except Exception as e:
        last_event=next((event for event in reversed(getattr(session.rpc,'events',[])) if isinstance(event,dict) and event.get('api')=='UpsertUserAllApi'),None)
        if last_event and last_event.get('request_sent') is True:
            state='WRITE_OUTCOME_UNKNOWN'
        else:
            state='WRITE_NOT_SENT' if isinstance(e,ValueError) or (isinstance(e,ProtocolError) and not e.request_sent) else 'WRITE_OUTCOME_UNKNOWN'
        record.update(state=state,error_type=type(e).__name__)
    accepted=record['state']=='RECEIPT_ACCEPTED'
    def save_record():
        try:encrypted_write(path,record)
        except Exception as save_error:
            record['record_save_error_type']=type(save_error).__name__
    save_record()
    if accepted:
        try:notify('保存回执1，正常Logout(1)……');record['normal_logout']=session.finish_normal_play(reply)
        except Exception as e:record.update(state='NORMAL_LOGOUT_UNCONFIRMED',normal_logout_error_type=type(e).__name__)
    if not accepted or session.normal_logout_confirmed:
        try:
            notify('只读回查本轮全部目标成绩；不再提交或登录……');partial=read_after_write(session);verification=core.assess(before,partial,body,reply,session.normal_logout_confirmed)
            record.update(after=partial['snapshot'],readback_errors=partial['errors'],verification=verification)
            if accepted and session.normal_logout_confirmed:record['state']=verification['state']
        except Exception as e:record['readback_error_type']=type(e).__name__
    save_record()
    result=dict(state=record['state'],score_upload_succeeded=bool(verification and verification['score_upload_succeeded']),full_readback_verified=bool(verification and verification['full_readback_verified']),score_upload_attempted=True,return_code=reply.get('returnCode') if reply else None,save_response=safe_response(reply),normal_logout_response=safe_response(record.get('normal_logout',{}).get('receipt')),verification=verification,protected_record=str(path),experiment=False,track_count=count,previous_attempt_count=previous['count'],manual_retry=bool(previous['count'] or previous['historical_confirmed_success']))
    if 'record_save_error_type' in record:result['record_save_error_type']=record['record_save_error_type']
    return result

def _is_game_running():
    import psutil
    for proc in psutil.process_iter(['name']):
        try:
            info=getattr(proc,'info',None)
            name=info.get('name') if isinstance(info,dict) else proc.name()
        except (psutil.NoSuchProcess,psutil.AccessDenied,psutil.ZombieProcess):continue
        if isinstance(name,str) and name.lower()=='sinmai.exe':return True
    return False

def run_transfer(job,qr,consent,review,notify=lambda text:None,cancel=lambda:False,bind=lambda uid,name:None):
    global CURRENT_JOB
    from player_authorization import exchange,protect
    if consent is not True or not callable(review):raise ValueError('需要本人授权及最终差分确认')
    if not _JOB_LOCK.acquire(blocking=False):
        raise ValueError('已有一轮任务正在执行')
    try:
        frozen_job=copy.deepcopy(job)
        CURRENT_JOB=frozen_job
        require_ready(frozen_job)
        expected=frozen_job.get('expected_user_id')
        if _is_game_running():raise ValueError('请先正常退出游戏；未消耗登录码')
        context=ready_context(notify);budget=QrBudget.from_qr(qr);budget.require(90)
        if cancel():raise ValueError('已取消，未交换登录码')
        notify('使用新鲜登录码进行正常认证；尚未写入……')
        auth=exchange(qr,True,preflight_revision=MODE);path=Path(auth['protected_record']);secret=json.loads(protect(path.read_bytes(),decrypt=True))
        with path.with_suffix('.used').open('x',encoding='utf8') as f:f.write('Consumed once by ScoreDesk configurable round.\n')
        if secret.get('selected_profile')!='cabinet-2' or (expected and secret.get('user_id')!=expected):raise ValueError('扫码身份与所选账号绑定不一致；未登录或上传')
        session=legacy.NormalFinishSession(OfficialRpc(context),context,budget,secret['user_id'],secret['token']);report=dict(mode=MODE,experiment=False,track_count=len(frozen_job['cases']),user_mask='…'+str(secret['user_id'])[-4:],score_upload_succeeded=False,score_upload_attempted=False)
        try:
            with session:
                session.start(True)
                # The code's original ten-minute authentication window is unchanged.
                # Only after UserLogin=1: a finite operation deadline for the active game.
                duration=sum(core.intervals_for(frozen_job['cases'],frozen_job['track_seconds'],frozen_job.get('timing')))
                session.budget=OperationBudget(time.time()+max(900,duration+360))
                report['qr_expiry_unchanged']=budget.expires_utc
                report.update(apply_once(session,frozen_job,review,notify,cancel,bind))
        except Exception as e:report.update(state='STOPPED_WITH_ERROR',error_type=type(e).__name__,error=str(e))
        finally:
            report.update(logout_confirmed=session.state=='CLOSED',normal_logout_confirmed=session.normal_logout_confirmed,session_state=session.state,rpc_events=session.rpc.events)
            report['score_upload_attempted']=any(e['api']==API and e['request_sent'] for e in session.rpc.events)
            out=ROOT/'evidence'/('scoredesk-round-'+uuid.uuid4().hex+'.json')
            public_report=report.copy()
            public_report.pop('protected_record',None)
            try:out.write_text(json.dumps(public_report,ensure_ascii=False,indent=2),encoding='utf8')
            except OSError as error:report['evidence_write_error_type']=type(error).__name__
            else:report['public_evidence']=str(out)
        return report
    finally:
        CURRENT_JOB=None
        _JOB_LOCK.release()
