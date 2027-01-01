"""Revision 2: fresh profile projection + one-chart best correction.

This is a second, explicitly reviewed compatibility candidate, NOT a claim to
reproduce native zero-track save. Native also writes other nodes/game telemetry;
we do not fabricate them. Official acceptance of revision 2 remains UNTESTED.
"""
import copy
import json
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from official_allnet import ROOT, sha
from official_player_session import MachineContext, OfficialRpc, PlayerSession, QrBudget, ProtocolError
from score_transfer import (canonical, offline_plan as original_plan, merge_best,
                            index_music, encrypted_write, read_profile, MUSIC_FIELDS)

MODE = 'BEST_SCORE_PROFILE_PRESERVE_V2'
API = 'UpsertUserAllApi'
SCHEMA_PATH = ROOT/'schemas/user_detail_155.json'
SCHEMA_SHA = '911981ec873ddc258f0046d899017b47ddfcf5bae45fb7acf9809309742477e1'
PROFILE_METADATA = {'accessCode','dateTime','lastGameId','lastClientId','lastPlaceId',
                    'lastPlaceName','lastRegionId','lastRegionName','lastCountryCode','banState'}


def schema():
    data=SCHEMA_PATH.read_bytes()
    if sha(data)!=SCHEMA_SHA: raise ValueError('原生写入字段定义已变化，停止')
    result=json.loads(data)['fields']
    if len(result)!=82: raise ValueError('原生资料字段数不符')
    return result


def offline_plan(case):
    plan=original_plan(case)
    schema()
    observed=case.get('reviewed_upload_plan',{}).get('official_partial_request_acceptance','UNTESTED')
    plan.update(mode=MODE, revision=2, official_partial_request_acceptance=observed,
                previous_reduced_request='SERVER_REJECTED_RETURN_CODE_0',
                profile_projection='82 pinned native fields, fresh server baseline',
                profile_changes='Current authenticated session metadata only; explicit preview required',
                no_native_telemetry_fabrication=True)
    return plan


def check_value(name, value, kind):
    if kind=='System.String':
        if not isinstance(value,str): raise ValueError('资料字符串缺失：'+name)
    elif kind=='System.Int32[]':
        if (not isinstance(value,list) or any(type(x) is not int or not -2**31<=x<2**31 for x in value)):
            raise ValueError('资料整数数组无效：'+name)
    else:
        bounds={'System.Int32':(-2**31,2**31-1),'System.Int64':(-2**63,2**63-1),
                'System.UInt64':(0,2**64-1)}
        if kind not in bounds: raise ValueError('未知资料字段类型：'+kind)
        lo,hi=bounds[kind]
        if type(value) is not int or not lo<=value<=hi: raise ValueError('资料整数缺失或越界：'+name)


def project_profile(profile, context, user_id):
    if (type(profile.get('userId')) is not int or profile['userId']!=user_id
            or type(profile.get('banState')) is not int or profile['banState']!=0
            or not isinstance(profile.get('userData'),dict)):
        raise ValueError('资料身份或限制状态不符；不覆盖限制')
    source=profile['userData']; output={}
    required_strings=(context.place_name,context.region_name,context.country,context.client_id)
    if any(not isinstance(v,str) or not v for v in required_strings):
        raise ValueError('缺少正常机台响应中的门店、地区、国家或短序号，不猜测元数据')
    if type(context.auth_time_utc) is not int or context.auth_time_utc<=0:
        raise ValueError('缺少正常机台 AuthTime')
    # These describe the current authorized correction session, NOT the original
    # photo's play location/time/version. Historical play/login dates are preserved.
    current=dict(dateTime=context.auth_time_utc,lastGameId='SDGB',lastClientId=context.client_id,
                 lastPlaceId=context.place_id,lastPlaceName=context.place_name,
                 lastRegionId=context.region_id,lastRegionName=context.region_name,
                 lastCountryCode=context.country)
    for field,kind in schema().items():
        if field in current: value=current[field]
        elif field=='accessCode' and source.get(field) is None:
            # QR workflow has no physical Aime access code; the normal login also uses ''.
            value=''
        elif field=='banState' and field not in source:
            # Native Int32 initializer is 0. Require the fresh OUTER status to be
            # explicitly 0 as an additional check; never reset a nonzero state.
            value=profile['banState']
        elif field in source: value=copy.deepcopy(source[field])
        else: raise ValueError('新鲜资料仍缺少原生写入字段：'+field)
        check_value(field,value,kind)
        output[field]=value
    if output['banState']!=0: raise ValueError('内外限制状态不一致；停止')
    changed={k for k in output if k not in source or output[k]!=source[k]}
    if changed-PROFILE_METADATA: raise ValueError('禁止改变积分、次数、Rating、奖励或其他资料字段')
    return output,sorted(changed)


@dataclass(frozen=True)
class PreparedProfileUpdate:
    request_bytes: bytes
    baseline_profile_bytes: bytes
    case_fingerprint: str
    approved: bool=False

    @property
    def payload(self): return json.loads(self.request_bytes)

    def validate_wire(self,api,payload,user_id):
        if not self.approved: raise ValueError('修订版必须先由玩家核对具体差分，不自动提交')
        if api!=API or canonical(payload)!=self.request_bytes or payload.get('userId')!=user_id:
            raise ValueError('修订版请求或身份发生变化')
        if set(payload)!={'userId','playlogId','loginDateTime','isEventMode','isFreePlay','userPlaylogList','upsertUserAll'}:
            raise ValueError('修订版顶层结构不符')
        if payload['isEventMode'] is not False or payload['isFreePlay'] is not False or payload['userPlaylogList']!=[]:
            raise ValueError('本操作不启动游玩模式、不创建历史逐曲日志')
        for k in ('userId','playlogId','loginDateTime'):
            if type(payload[k]) is not int or payload[k]<=0: raise ValueError('真实会话绑定无效')
        node=payload['upsertUserAll']
        if (set(node)!={'userData','userMusicDetailList','isNewMusicDetailList'}
                or node['isNewMusicDetailList']!='0' or len(node['userData'])!=1
                or len(node['userMusicDetailList'])!=1): raise ValueError('修订版仅允许资料透传和单曲差分')
        row=node['userMusicDetailList'][0]
        if set(row)!=set(MUSIC_FIELDS) or row['musicId']!=11311 or row['level']!=2:
            raise ValueError('目标谱面不符')
        projected=node['userData'][0]; baseline=json.loads(self.baseline_profile_bytes)
        if set(projected)!=set(schema()): raise ValueError('资料必须是完整82字段投影')
        for field,kind in schema().items():
            check_value(field,projected[field],kind)
            if field not in PROFILE_METADATA and projected[field]!=baseline['userData'].get(field):
                raise ValueError('禁止写入无关资料变化：'+field)
        if projected['banState']!=0 or baseline['banState']!=0: raise ValueError('禁止改写限制')


def prepare_update(session,case,rows,profile):
    if not session.owns_session or session.state!='LOGGED_IN': raise ValueError('缺少正常玩家会话')
    before,after=merge_best(case,rows)
    if before==after: return None,before,after,[]
    projected,changed=project_profile(profile,session.context,session.user_id)
    body=dict(userId=session.user_id,playlogId=session.login_id,loginDateTime=session.login_date_time,
              isEventMode=False,isFreePlay=False,userPlaylogList=[],
              upsertUserAll=dict(userData=[projected],userMusicDetailList=[after],isNewMusicDetailList='0'))
    plan=PreparedProfileUpdate(canonical(body),canonical(profile),offline_plan(case)['case_fingerprint'])
    # Prove structure locally, but keep the actual plan unapproved until UI review.
    replace(plan,approved=True).validate_wire(API,body,session.user_id)
    return plan,before,after,changed


def preview_summary(plan,before,after,profile_changes,user_id):
    projected=plan.payload['upsertUserAll']['userData'][0]
    metadata=dict(store=projected['lastPlaceName'],region=projected['lastRegionName'],
                  country=projected['lastCountryCode'],auth_time_utc=projected['dateTime'],
                  client_id_suffix='…'+projected['lastClientId'][-4:],game_id=projected['lastGameId'])
    return dict(revision=2,mode=MODE,user_id_mask='…'+str(user_id)[-4:],
                song='躯樹の墓守 DX EXPERT',before=before,after=after,
                profile_metadata_fields_changed=profile_changes,plan_sha256=sha(plan.request_bytes),
                profile_values_exposed=False,current_machine_metadata=metadata,
                proposed_flags=dict(isEventMode=False,isFreePlay=False,
                                    source='REQUIRES_USER_CONFIRMATION_NOT_DERIVED_FROM_AUTH'),
                warning='仅候选兼容修订，官服尚未验收。需本人确认第二机台当前确为非活动、非FreePlay模式；未知则取消。会透传新鲜资料并保存当前会话元数据，不增加次数、不改积分/Rating/奖励、不造历史或硬件记录。')


def guard_previous_attempt(user_id,fingerprint):
    path=ROOT/'private/score-transfers'/(sha(canonical([user_id,fingerprint]))+'.dpapi')
    if not path.exists(): return
    from player_authorization import protect
    old=json.loads(protect(path.read_bytes(),decrypt=True))
    code=old.get('receipt',{}).get('returnCode')
    if (old.get('state')!='SERVER_REJECTED' or type(code) is not int or code!=0
            or old.get('request',{}).get('userId')!=user_id):
        raise ValueError('旧版提交仍有未解决结果，不能通过换版本绕过登记；先只读核对')


def previous_baseline_summary(user_id,fingerprint,rows,profile):
    path=ROOT/'private/score-transfers'/(sha(canonical([user_id,fingerprint]))+'.dpapi')
    if not path.exists(): return dict(prior_attempt_present=False)
    from player_authorization import protect
    old=json.loads(protect(path.read_bytes(),decrypt=True))
    old_rows=index_music(old.get('before_rows',[])); current=index_music(rows)
    different=sum(old_rows.get(key)!=current.get(key) for key in set(old_rows)|set(current))
    old_data=old.get('before_profile',{}).get('userData',{}); data=profile['userData']
    changed=sorted(k for k in set(old_data)|set(data) if old_data.get(k)!=data.get(k) or (k in old_data)!=(k in data))
    return dict(prior_attempt_present=True,prior_receipt_code=old.get('receipt',{}).get('returnCode'),
                changed_music_records_since_prior_baseline=different,
                changed_profile_fields_since_prior_baseline=changed,
                causal_attribution='UNKNOWN: changes could be prior partial effects or later legitimate activity; never automatically restore old data')


def verify(before_rows,after_rows,before_profile,after_profile,expected_row,expected_profile):
    old,new=index_music(before_rows),index_music(after_rows); target=(expected_row['musicId'],expected_row['level']); problems=[]
    if set(old)!=set(new): problems.append('成绩主键集合变化')
    for key in set(old)&set(new):
        if key!=target and canonical(old[key])!=canonical(new[key]): problems.append('非目标谱面变化')
    row=new.get(target)
    target_ok=isinstance(row,dict) and all(k in row and canonical(row[k])==canonical(v) for k,v in expected_row.items())
    if row is not None and target in old:
        old_extra={k:v for k,v in old[target].items() if k not in MUSIC_FIELDS}
        new_extra={k:v for k,v in row.items() if k not in MUSIC_FIELDS}
        if canonical(old_extra)!=canonical(new_extra):
            problems.append('目标记录额外字段变化')
    if (canonical(after_profile.get('userId'))!=canonical(before_profile.get('userId'))
            or canonical(after_profile.get('banState'))!=canonical(0)
            or not isinstance(after_profile.get('userData'),dict)):
        problems.append('用户资料身份或限制状态变化')
    else:
        b,a=before_profile['userData'],after_profile['userData']
        for field in set(b)|set(a):
            if field in PROFILE_METADATA:
                # Some Get-side fields intentionally remain null/write-only. A
                # returned value must be either unchanged or exactly the reviewed value.
                if canonical(a.get(field)) not in (canonical(b.get(field)), canonical(expected_profile.get(field))):
                    problems.append('未审核的会话元数据变化：'+field)
            elif canonical(a.get(field))!=canonical(b.get(field)) or (field in a)!=(field in b):
                problems.append('无关用户资料变化：'+field)
    return dict(target_exact=target_ok,unexpected_changes=sorted(set(problems)),
                score_verified=target_ok and not problems)


def apply_once(session,case,review,notify=lambda value:None,directory=None):
    if not callable(review): raise ValueError('必须启用具体差分预览确认')
    session.budget.require(120)
    notify('读取新鲜官服成绩与资料，尚未写入……')
    before_rows=session.download_music(); before_profile=read_profile(session)
    plan,before,after,changed=prepare_update(session,case,before_rows,before_profile)
    if plan is None:
        return dict(state='ALREADY_AT_LEAST_REQUESTED',score_upload_attempted=False,
                    score_upload_succeeded=False,target_already_satisfied=True)
    guard_previous_attempt(session.user_id,plan.case_fingerprint)
    folder=Path(directory or ROOT/'private/profile-score-transfers-v2'); folder.mkdir(parents=True,exist_ok=True)
    path=folder/(sha(canonical([session.user_id,plan.case_fingerprint,MODE]))+'.dpapi')
    if path.exists(): raise ValueError('本账号此局的修订版已有提交登记；不删除记录、不重复发送')
    session.budget.require(95)
    summary=preview_summary(plan,before,after,changed,session.user_id)
    summary['prior_attempt_comparison']=previous_baseline_summary(session.user_id,plan.case_fingerprint,before_rows,before_profile)
    if review(summary,session.budget) is not True:
        return dict(state='CANCELLED_BEFORE_WRITE',score_upload_attempted=False,score_upload_succeeded=False)
    session.budget.require(80)
    notify('提交前再次只读核对基线；如资料已变则停止……')
    check_rows=session.download_music(); check_profile=read_profile(session)
    if index_music(check_rows)!=index_music(before_rows) or check_profile!=before_profile:
        raise ValueError('预览期间官服基线发生变化；没有写入，请重新读取并核对')
    plan=replace(plan,approved=True)
    expected_profile=plan.payload['upsertUserAll']['userData'][0]
    record=dict(state='WRITE_RESERVED',revision=2,request=plan.payload,before_rows=before_rows,
                before_profile=before_profile,expected_row=after,expected_profile=expected_profile,
                approved_plan_sha256=sha(plan.request_bytes),approved_review_summary=summary,reserved_utc=time.time())
    encrypted_write(path,record,exclusive=True)
    notify('发送一次已确认的修订版请求；不会自动换格式重试……')
    reply=None; write_error=None
    try:
        reply=session.rpc.call(API,plan.payload,session.user_id,session.budget,score_update=plan)
        record['receipt']=reply
        record['state']='RECEIPT_ACCEPTED' if type(reply.get('returnCode')) is int and reply['returnCode']==1 else 'SERVER_REJECTED'
    except Exception as error:
        write_error=error
        record.update(state='WRITE_OUTCOME_UNKNOWN',error_type=type(error).__name__)
        if isinstance(error,ProtocolError) and not error.request_sent: record['state']='WRITE_NOT_SENT'
    encrypted_write(path,record)
    # A rejection can still have partial effects: try reads before logout, never a second write.
    readback=None
    if record['state']!='WRITE_NOT_SENT':
        try:
            session.budget.require(5)
            notify('无论回执成功或拒绝，都重新只读核对是否发生变化……')
            after_rows=session.download_music(); after_profile=read_profile(session)
            readback=verify(before_rows,after_rows,before_profile,after_profile,after,expected_profile)
            record.update(after_rows=after_rows,after_profile=after_profile,verification=readback)
        except Exception as error:
            record.update(readback_error_type=type(error).__name__)
    accepted=reply is not None and type(reply.get('returnCode')) is int and reply['returnCode']==1
    succeeded=accepted and readback is not None and readback['score_verified']
    if succeeded: record['state']='VERIFIED'
    elif accepted: record['state']='RECEIPT_ACCEPTED_READBACK_NOT_VERIFIED'
    elif reply is not None and readback is not None and readback['target_exact']:
        record['state']='REJECTED_BUT_TARGET_MATCHES_ON_READBACK'
    encrypted_write(path,record)
    return dict(state=record['state'],score_upload_attempted=record['state']!='WRITE_NOT_SENT',
                score_upload_succeeded=succeeded,target_already_satisfied=False,readback=readback,
                return_code=reply.get('returnCode') if isinstance(reply,dict) else None,
                transport_error_type=type(write_error).__name__ if write_error else None,
                protected_record=str(path))


def run_transfer(qr,consent,notify=lambda value:None,review=None):
    from score_case_preflight import require_ready,CASE
    from player_authorization import exchange,protect
    if consent is not True or not callable(review): raise ValueError('修订版需要本人授权及具体差分预览')
    require_ready(); case=json.loads(CASE.read_text(encoding='utf-8'))
    if case['reviewed_upload_plan']['mode']!=MODE: raise ValueError('当前案例未选择修订版')
    budget=QrBudget.from_qr(qr)
    health_path=sorted((ROOT/'evidence').glob('*-health-*.json'))[-1]
    if time.time()-health_path.stat().st_mtime>1200:
        notify('刷新第二机台只读联网检查，尚未交换登录码……')
        done=subprocess.run([sys.executable,'-X','utf8',str(ROOT/'live_healthcheck.py'),'--live'],cwd=ROOT,
                            capture_output=True,encoding='utf-8',timeout=180)
        if done.returncode: raise ValueError('机台检查失败，未交换登录码')
        health_path=Path(json.loads(done.stdout)['evidence'])
    context=MachineContext.from_health(json.loads(health_path.read_text(encoding='utf-8')))
    notify('验证此次新鲜二维码，不复用旧码……')
    auth=exchange(qr,True); private=Path(auth['protected_record'])
    secret=json.loads(protect(private.read_bytes(),decrypt=True))
    if secret.get('selected_profile')!='cabinet-2': raise ValueError('认证机台不一致')
    with private.with_suffix('.used').open('x',encoding='utf-8') as file: file.write('Consumed by reviewed profile-preserving revision 2.\n')
    rpc=OfficialRpc(context); session=PlayerSession(rpc,context,budget,secret['user_id'],secret['token'])
    report=dict(mode=MODE,revision=2,user_id_mask='…'+str(secret['user_id'])[-4:],
                player_login_started=False,score_upload_attempted=False,score_upload_succeeded=False)
    try:
        with session:
            session.start(True)
            report.update(apply_once(session,case,review,notify))
    except Exception as error: report.update(state='STOPPED_WITH_ERROR',error_type=type(error).__name__,error=str(error))
    finally:
        report.update(logout_confirmed=session.state=='CLOSED',session_final_state=session.state,
                      logout_required_but_unconfirmed=bool(session.owns_session or session.state in ('LOGIN_OUTCOME_UNKNOWN','LOGOUT_UNCONFIRMED')),
                      rpc_events=rpc.events)
        report['player_login_started']=any(e['api']=='UserLoginApi' and e['request_sent'] for e in rpc.events)
        report['score_upload_attempted']=any(e['api']==API and e['request_sent'] for e in rpc.events)
        target=ROOT/'evidence'/('best-score-transfer-v2-'+uuid.uuid4().hex+'.json')
        target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8'); report['public_evidence']=str(target)
    return report
