"""三曲版: same V4 score payload, corrected normal settlement/logout lifecycle.

Native StateULUserLogout.RequestUserLogout passes Logout=1. V4 incorrectly
used Quit=5 and read back before finishing. Old V4 files and ledgers are kept.
This fixes an observed client mismatch, not a claim of server-side causality.
"""
import copy,json,secrets,sys,time,uuid
from dataclasses import replace
from pathlib import Path
from official_allnet import ROOT,sha
from official_player_session import OfficialRpc,PlayerSession,QrBudget,ProtocolError
from score_transfer import canonical,index_music,encrypted_write,offline_plan
import normal_play_transfer_v4 as base
sys.path.insert(0,str(base.CORE))
import three_track_core as three
from final_readback import read_after_write,assess,completed_result as _completed_result,result_message

MODE=three.MODE;API=base.API
CANCEL_CHECK=lambda:False
CASE=ROOT/'private/cases/main-account-three-track-v1.json'
DIRECTORY=ROOT/'private/normal-play-three'
ready_context=base.ready_context

def load_case():return json.loads(CASE.read_text(encoding='utf-8'))
def completed_result():return _completed_result(load_case())
def require_ready():
    base.require_ready();case=load_case();three.require_scope(case)
    track_seconds,round_seconds=three.pace(case)
    return dict(mode=MODE,tracks=3,same_chart_repeated=True,normal_logout_type=1,round_seconds=round_seconds,track_seconds=track_seconds)
def attempt_key(case,uid):return sha(canonical([MODE,uid,offline_plan(base.score_case(case))['case_fingerprint']]))

class NormalFinishSession(PlayerSession):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs);self.normal_finish_started=False;self.normal_logout_confirmed=False
    def finish_normal_play(self,save_receipt):
        if self.normal_finish_started or not self.owns_session or self.state!='LOGGED_IN':raise ValueError('只能结束本工具当前正常登录会话一次')
        if type(save_receipt.get('returnCode')) is not int or save_receipt['returnCode']!=1:raise ValueError('未取得保存回执1，不能当作正常完成')
        self.normal_finish_started=True
        request=dict(userId=self.user_id,accessCode='',regionId=self.context.region_id,placeId=self.context.place_id,
          clientId=self.context.client_id,loginDateTime=self.login_date_time,type=1)
        try:
            reply=self.rpc.call('UserLogoutApi',request,self.user_id,self.budget,cleanup=True)
            if type(reply.get('returnCode')) is not int or reply['returnCode']!=1:raise ProtocolError('正常结算退出未确认，不重试退出或上传')
        except Exception:
            self.state='NORMAL_LOGOUT_UNCONFIRMED';raise
        self.normal_logout_confirmed=True;self.owns_session=False;self.state='CLOSED'
        return dict(logout_type=1,request=request,receipt=reply)
    def close(self):
        if self.normal_finish_started:
            if not self.normal_logout_confirmed:raise ProtocolError('正常退出结果不明，不再发送Quit覆盖或重复退出')
            return dict(logout_attempted=False,logout_confirmed=True)
        return super().close() # Unsubmitted/rejected sessions still use cleanup Quit=5.
    def download_music(self):
        if self.owns_session:return super().download_music()
        if not self.normal_logout_confirmed or self.state!='CLOSED':raise ValueError('没有本次已确认的正常结算退出')
        # Read-only access using the SAME normal-auth HTTP cookie jar after logout.
        # No old-cookie import, fabricated player state or second login is used.
        index=0;seen=set();rows=[]
        for _ in range(64):
            self.budget.require(5)
            if index in seen:raise ProtocolError('分页游标循环')
            seen.add(index);page=self.rpc.call('GetUserMusicApi',dict(userId=self.user_id,nextIndex=index,maxCount=self.context.max_music_count),self.user_id,self.budget)
            if type(page.get('userId')) is not int or page['userId']!=self.user_id or type(page.get('nextIndex')) is not int or page['nextIndex']<0:raise ProtocolError('成绩分页身份或游标异常')
            music=page.get('userMusicList')
            if music is None:music=[]
            if not isinstance(music,list):raise ProtocolError('成绩列表类型异常')
            for item in music:
                if not isinstance(item,dict) or not isinstance(item.get('userMusicDetailList'),list):raise ProtocolError('成绩行类型异常')
                rows.extend(item['userMusicDetailList'])
            index=page['nextIndex']
            if index==0:return rows
        raise ProtocolError('分页超出上限')

def wait_until_round_finish(session,finish_time,notify=lambda text:None,sleep=None,round_seconds=None,track_seconds=None):
    # Both real wall time and monotonic elapsed time must reach the planned end.
    # No changed timestamps, accelerated clocks, or saved-login reuse in live code.
    # Pacing is configurable (see three.pace); the default 3x150s is the only
    # timeline proven against the official server.
    sleep=time.sleep if sleep is None else sleep
    round_seconds=three.ROUND_SECONDS if round_seconds is None else round_seconds
    track_seconds=three.TRACK_SECONDS if track_seconds is None else track_seconds
    step=max(1,int(round_seconds)//30)
    remaining=max(0,finish_time-session.budget.clock()-session.context.timezone_offset)
    mono_end=session.budget.monotonic_clock()+remaining;last_bucket=None
    while True:
        left=max(finish_time-session.budget.clock()-session.context.timezone_offset,mono_end-session.budget.monotonic_clock())
        if left<=0:return
        session.budget.require(left+65)
        bucket=int(left)//step
        if bucket!=last_bucket:
            track=min(3,max(1,int((round_seconds-left)//track_seconds)+1))
            notify('正在模拟第%d/3轨，整轮还需约%d秒；尚未提交，不要关闭窗口。'%(track,int(left+0.999)))
            last_bucket=bucket
        if CANCEL_CHECK():raise ValueError('已取消准备，尚未上传')
        sleep(min(1,left))

def apply_once(session,case,review,notify=lambda text:None,directory=None,ctx=None):
    if not isinstance(session,NormalFinishSession) or not session.owns_session or session.state!='LOGGED_IN' or not callable(review):raise ValueError('需要本修订正常登录及本人确认')
    ctx=base.context_data() if ctx is None else ctx;session.budget.require(120)
    notify('读取本次账号基线，准备完整单曲结算……');before=base.read_snapshot(session)
    target=index_music(before['rows']).get(base.core.spec(case)['target'])
    if target and target['achievement']>=base.core.spec(case)['achievement'] and target['deluxscoreMax']>=base.core.spec(case)['dx']:return dict(state='ALREADY_AT_LEAST_REQUESTED',score_upload_attempted=False,score_upload_succeeded=False,target_already_satisfied=True)
    track_seconds,round_seconds=three.pace(case)
    play_time=max(int(session.budget.clock())+session.context.timezone_offset,session.login_date_time+round_seconds);random_value=secrets.randbelow(1037932)+1
    session.budget.require(max(0,play_time-session.budget.clock()-session.context.timezone_offset)+80)
    body,summary=three.build_payload(case,before,session.context,ctx,session.user_id,session.login_id,session.login_date_time,play_time,random_value)
    folder=Path(directory or DIRECTORY);folder.mkdir(parents=True,exist_ok=True);path=folder/(attempt_key(case,session.user_id)+'.dpapi');reservation=path.with_suffix('.reserved')
    if path.exists() or reservation.exists():raise ValueError('三曲版本次修订已有提交登记，不重复上传')
    plan=three.PreparedThreeTrack(canonical(body),canonical(before),base.serial_context(ctx),session.context,case,session.user_id,session.login_id,session.login_date_time,play_time,random_value)
    summary.update(mode=MODE,user_mask='…'+str(session.user_id)[-4:],plan_sha256=sha(plan.request_bytes),simulation=True,
      before=target,after=body['upsertUserAll']['userMusicDetailList'][0],normal_logout_type=1,readback_after_normal_logout=True,
      character_use_count_increment=1,native_runtime_flags_preserved=ctx['specialFlags'],official_acceptance='UNTESTED')
    if review(summary,session.budget) is not True:return dict(state='CANCELLED_BEFORE_WRITE',score_upload_attempted=False,score_upload_succeeded=False)
    wait_until_round_finish(session,play_time,notify,round_seconds=round_seconds,track_seconds=track_seconds)
    session.budget.require(80)
    if session.budget.clock()+session.context.timezone_offset<play_time:raise ValueError("尚未到三曲结束时间，禁止提前提交")
    check=base.read_snapshot(session)
    if canonical(check)!=canonical(before):raise ValueError('预览期间账号变化，未写入')
    plan=replace(plan,approved=True);plan.validate_wire(API,body,session.user_id)
    if CANCEL_CHECK():raise ValueError('已取消准备，尚未上传')
    with reservation.open('xb'):pass
    record=dict(state='WRITE_RESERVED',mode=MODE,request=body,before=before,summary=summary);encrypted_write(path,record,exclusive=True);reply=None;verification=None
    try:
        notify('仅发送一次结算请求……');reply=session.rpc.call(API,body,session.user_id,session.budget,score_update=plan);record['receipt']=reply
        record['state']='RECEIPT_ACCEPTED' if type(reply.get('returnCode')) is int and reply['returnCode']==1 else 'SERVER_REJECTED'
    except Exception as e:record.update(state='WRITE_NOT_SENT' if isinstance(e,ValueError) or (isinstance(e,ProtocolError) and not e.request_sent) else 'WRITE_OUTCOME_UNKNOWN',error_type=type(e).__name__)
    accepted=reply is not None and type(reply.get('returnCode')) is int and reply['returnCode']==1
    if accepted:
        encrypted_write(path,record)
        try:
            notify('保存回执1，按原客户端发送正常Logout(1)……');record['normal_logout']=session.finish_normal_play(reply);record['state']='NORMAL_LOGOUT_CONFIRMED'
        except Exception as e:record.update(state='NORMAL_LOGOUT_UNCONFIRMED',normal_logout_error_type=type(e).__name__)
    encrypted_write(path,record)
    if not accepted or session.normal_logout_confirmed:
        try:
            notify('正常退出后只读回查；不再提交或登录……' if accepted else '保存未接受，只读核对后退出……')
            partial=read_after_write(session);verification=assess(before,partial,body,reply,session.normal_logout_confirmed)
            record.update(after=partial['snapshot'],readback_errors=partial['errors'],verification=verification)
        except Exception as e:record['readback_error_type']=type(e).__name__
    success=verification is not None and verification['score_upload_succeeded']
    if verification is not None and accepted and session.normal_logout_confirmed:record['state']=verification['state']
    elif accepted and session.normal_logout_confirmed:record['state']='NORMAL_LOGOUT_DONE_READBACK_NOT_VERIFIED'
    encrypted_write(path,record)
    return dict(state=record['state'],score_upload_attempted=True,score_upload_succeeded=success,full_readback_verified=bool(verification and verification['full_readback_verified']),return_code=reply.get('returnCode') if reply else None,verification=verification,protected_record=str(path),simulation=True,normal_logout_confirmed=session.normal_logout_confirmed)

def run_transfer(qr,consent,review,notify=lambda text:None):
    from player_authorization import exchange,protect
    import psutil
    done=completed_result()
    if done is not None:return done # Offline guard: do not consume another QR.
    if consent is not True or not callable(review):raise ValueError('需要本人授权及预览确认')
    require_ready();case=load_case();key=attempt_key(case,base.legacy.expected_identity())
    if any((DIRECTORY/(key+s)).exists() for s in ('.dpapi','.reserved')):raise ValueError('三曲版已有提交登记，不消耗二维码')
    if any(p.name().lower()=='sinmai.exe' for p in psutil.process_iter()):raise ValueError('请先正常退出游戏；未交换二维码')
    context=ready_context(notify);budget=QrBudget.from_qr(qr);budget.require(min(540,three.pace(case)[1]+240))
    auth=exchange(qr,True,preflight_revision=base.MODE);path=Path(auth['protected_record']);secret=json.loads(protect(path.read_bytes(),decrypt=True))
    with path.with_suffix('.used').open('x',encoding='utf-8') as f:f.write('Consumed once by three-track controlled simulation.\n')
    if secret.get('selected_profile')!='cabinet-2' or secret.get('user_id')!=base.legacy.expected_identity():raise ValueError('不是选定主账号，未登录或上传')
    session=NormalFinishSession(OfficialRpc(context),context,budget,secret['user_id'],secret['token']);report=dict(mode=MODE,simulation=True,user_mask='…'+str(secret['user_id'])[-4:],score_upload_succeeded=False,score_upload_attempted=False)
    try:
        with session:
            session.start(True);report.update(apply_once(session,case,review,notify))
    except Exception as e:report.update(state='STOPPED_WITH_ERROR',error_type=type(e).__name__,error=str(e))
    finally:
        report.update(logout_confirmed=session.state=='CLOSED',normal_logout_confirmed=session.normal_logout_confirmed,session_state=session.state,rpc_events=session.rpc.events)
        report['score_upload_attempted']=any(e['api']==API and e['request_sent'] for e in session.rpc.events)
        out=ROOT/'evidence'/('normal-play-three-'+uuid.uuid4().hex+'.json');out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');report['public_evidence']=str(out)
    return report
