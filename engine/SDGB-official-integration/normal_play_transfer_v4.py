"""One explicitly authorized simulated normal play, normal auth and one write.

The screenshot is not relabeled as an actual current local play. Runtime fields
are generated with verified native rules; no old login/cookie/request is replayed.
"""
import copy,json,secrets,subprocess,sys,time,uuid
from dataclasses import dataclass,replace
from pathlib import Path
from official_allnet import ROOT,sha
from official_player_session import OfficialRpc,PlayerSession,QrBudget,ProtocolError
from score_transfer import canonical,index_music,encrypted_write,offline_plan
import standalone_transfer_v3 as legacy
from engine_command import python_command

CORE=ROOT.parent/'SDGB-normal-play-adapter'
sys.path.insert(0,str(CORE))
import normal_play_core as core

MODE='NORMAL_SINGLE_PLAY_V4';API='UpsertUserAllApi'
CASE=ROOT/'private/cases/main-account-normal-play-v4.json'
DIRECTORY=ROOT/'private/normal-play-v4'

def load_case():return json.loads(CASE.read_text(encoding='utf-8'))

def score_case(case):
    # Historical helper's approval flag applies ONLY to its best-score merging
    # substep. The actual V4 scope is explicitly a simulated play, not best-only.
    if case.get('simulated_normal_play',{}).get('authorized_by_user') is not True or case['simulated_normal_play'].get('mode')!=MODE:raise ValueError('缺少完整模拟游玩授权')
    result=copy.deepcopy(case);result['best_score_only_approved']=True
    spec=offline_plan(result);expected=core.spec(case)
    if spec['achievement']!=expected['achievement'] or spec['deluxscoreMax']!=expected['dx']:raise ValueError('成绩字段与谱面规格不一致')
    notes=sum(sum(v) for v in expected['photo'].values())
    if notes!=expected['notes']:raise ValueError('判定合计与物量不一致')
    photo_dx=sum(v[0]*3+v[1]*2+v[2] for v in expected['photo'].values())
    if photo_dx!=expected['dx']:raise ValueError('由判定推算的 DX 与填写值不一致')
    for k in ('max_combo','max_combo_total','fast','late'):
        if type(case.get(k)) is not int or case[k]<0:raise ValueError('缺少有效截图字段：'+k)
    if case['max_combo']>case['max_combo_total']:raise ValueError('最大连击不能超过判定总数')
    if not isinstance(case.get('per_note_type_judges'),dict) or not case['per_note_type_judges']:raise ValueError('缺少分项判定')
    return result

def context_data():
    from player_authorization import protect
    spec=load_case()['simulated_normal_play'];path=CORE/'normal-context.dpapi'
    if sha(path.read_bytes())!=spec['context_sha256']:raise ValueError('已验证的原生上下文哈希变化')
    return core.prepare_context(json.loads(protect(path.read_bytes(),decrypt=True)))

def require_ready():
    case=load_case();spec=offline_plan(score_case(case))
    catalog=case.get('catalog_match') or {}
    if not catalog.get('stale'):
        # Legacy path: the original 11311 case pins its own MA2/Music.xml by hash.
        for k in ('chart','metadata'):
            if sha(Path(catalog[k]).read_bytes())!=catalog[k+'_sha256']:raise ValueError('谱面材料哈希变化')
    else:
        # Custom chart: no pinned local material. The chart identity, note count and
        # notesType are still validated against the recorded native catalog in
        # core.build_normal, so no unverified chart can reach the write path.
        if not catalog.get('chart_notes_verified_by'):raise ValueError('自定义曲目缺少谱面物量核对来源')
    legacy.expected_identity();context_data()
    return dict(mode=MODE,case_fingerprint=spec['case_fingerprint'],chart_material='stale' if catalog.get('stale') else 'pinned')

def read_snapshot(session):
    s=legacy.read_snapshot(session)
    value=session.rpc.call('GetUserCharacterApi',dict(userId=session.user_id),session.user_id,session.budget)
    if type(value.get('userId')) is not int or value['userId']!=session.user_id or not isinstance(value.get('userCharacterList'),list):raise ProtocolError('当前角色资料读取失败；未提交')
    s['characters']=value;return s

def build_payload(case,snapshot,machine,ctx,uid,login_id,login_time,play_time,random_value):
    material=score_case(case);base,_,_=legacy.build_payload(material,snapshot,machine,uid,login_id,login_time,allow_new=True)
    return core.build_normal(base,snapshot,material,machine,ctx,uid,login_id,login_time,play_time,random_value)

@dataclass(frozen=True)
class PreparedNormalPlay:
    request_bytes:bytes
    snapshot_bytes:bytes
    context_bytes:bytes
    machine:object
    case:dict
    user_id:int
    login_id:int
    login_time:int
    play_time:int
    random_value:int
    approved:bool=False
    @property
    def payload(self):return json.loads(self.request_bytes)
    def validate_wire(self,api,payload,user_id):
        if self.approved is not True or api!=API or user_id!=self.user_id or canonical(payload)!=self.request_bytes:raise ValueError('缺少具体差分确认，或冻结请求/身份变化')
        if any(type(v) is not int or v<=0 for v in (self.user_id,self.login_id,self.login_time)):raise ValueError('缺少正常登录绑定')
        ctx=core.prepare_context(json.loads(self.context_bytes))
        expected,_=build_payload(self.case,json.loads(self.snapshot_bytes),self.machine,ctx,self.user_id,self.login_id,self.login_time,self.play_time,self.random_value)
        if canonical(expected)!=self.request_bytes:raise ValueError('请求偏离本次资料或模拟范围')

def serial_context(ctx):
    return canonical({k:v for k,v in ctx.items() if k not in ('catalog','critical','table')})

def normalize_rating(value):
    value=copy.deepcopy(value)
    for key in ('ratingList','newRatingList','nextRatingList','nextNewRatingList'):
        if isinstance(value.get(key),list):value[key].sort(key=canonical)
    return canonical(value)

def verify(before,after,body):
    nodes=body['upsertUserAll'];old=index_music(before['rows']);now=index_music(after['rows']);_row=nodes['userMusicDetailList'][0];target=(_row['musicId'],_row['level'])
    checks=dict(target_exact=target in now and canonical(now[target])==canonical(nodes['userMusicDetailList'][0]),
        unrelated_music_unchanged=old.keys()==now.keys() and all(canonical(v)==canonical(now[k]) for k,v in old.items() if k!=target))
    expected=nodes['userData'][0];got=after['profile']['userData']
    original=before['profile']['userData']
    # The server may omit write-only metadata and report banState only on the outer profile.
    required=original.keys() | (expected.keys() - legacy.META - {'banState'})
    checks['profile_counts_rating_and_data_verified']=(
        required <= got.keys() <= expected.keys()
        and all(canonical(v)==canonical(expected[k]) or
                (k in legacy.META and k in original and canonical(v)==canonical(original[k]))
                for k,v in got.items())
        and type(after['profile'].get('banState')) is int and after['profile']['banState']==0)
    checks['rating_verified']=normalize_rating(after['rating']['userRating'])==normalize_rating(nodes['userRatingList'][0])
    chars={r['characterId']:copy.deepcopy(r) for r in before['characters']['userCharacterList']}
    chars.update({r['characterId']:r for r in nodes['userCharacterList']})
    checks['character_use_counts_verified']=canonical(sorted(chars.values(),key=lambda r:r['characterId']))==canonical(sorted(after['characters']['userCharacterList'],key=lambda r:r['characterId']))
    checks['other_readback_nodes_unchanged']=all(canonical(before[k])==canonical(after[k]) for k in before if k not in ('rows','profile','rating','characters'))
    checks['all_readback_data_unchanged']=canonical(before)==canonical(after)
    checks['verified']=all(v for k,v in checks.items() if k!='all_readback_data_unchanged')
    checks['historical_log_independently_read_back']=False
    return checks

def attempt_key(case,uid):return sha(canonical([MODE,uid,offline_plan(score_case(case))['case_fingerprint']]))

def apply_once(session,case,review,notify=lambda text:None,directory=None,ctx=None):
    if not getattr(session,'owns_session',False) or session.state!='LOGGED_IN' or not callable(review):raise ValueError('需要本工具正常登录和本人具体确认')
    ctx=context_data() if ctx is None else ctx;session.budget.require(120)
    notify('读取账号当前成绩、资料、角色和Rating；尚未写入……');before=read_snapshot(session)
    play_time=int(session.budget.clock())+session.context.timezone_offset;random_value=secrets.randbelow(1037932)+1
    body,summary=build_payload(case,before,session.context,ctx,session.user_id,session.login_id,session.login_date_time,play_time,random_value)
    folder=Path(directory or DIRECTORY);folder.mkdir(parents=True,exist_ok=True);path=folder/(attempt_key(case,session.user_id)+'.dpapi');reservation=path.with_suffix('.reserved')
    if path.exists() or reservation.exists():raise ValueError('本修订此账号已有提交登记，不重复写入')
    plan=PreparedNormalPlay(canonical(body),canonical(before),serial_context(ctx),session.context,case,session.user_id,session.login_id,session.login_date_time,play_time,random_value)
    summary.update(mode=MODE,user_mask='…'+str(session.user_id)[-4:],plan_sha256=sha(plan.request_bytes),simulation=True,
      before=next(r for r in before['rows'] if (r['musicId'],r['level'])==core.spec(case)['target']),after=body['upsertUserAll']['userMusicDetailList'][0],
      character_use_count_increment=1,simulated_machine_meter=ctx['machinePlayCount']+1,native_runtime_flags_preserved=ctx['specialFlags'],official_acceptance='UNTESTED')
    if review(summary,session.budget) is not True:return dict(state='CANCELLED_BEFORE_WRITE',score_upload_attempted=False,score_upload_succeeded=False)
    session.budget.require(80);notify('核对预览期间账号没有变化……');check=read_snapshot(session)
    if canonical(check)!=canonical(before):raise ValueError('预览期间资料变化；没有写入，请先检查账号是否在别处使用')
    plan=replace(plan,approved=True);plan.validate_wire(API,body,session.user_id)
    with reservation.open('xb'):pass
    record=dict(state='WRITE_RESERVED',mode=MODE,request=body,before=before,summary=summary);encrypted_write(path,record,exclusive=True);reply=None
    try:
        notify('发送一次完整单曲模拟结算；不会自动重试……');reply=session.rpc.call(API,body,session.user_id,session.budget,score_update=plan);record['receipt']=reply
        record['state']='RECEIPT_ACCEPTED' if type(reply.get('returnCode')) is int and reply['returnCode']==1 else 'SERVER_REJECTED'
    except Exception as e:record.update(state='WRITE_NOT_SENT' if isinstance(e,ValueError) or (isinstance(e,ProtocolError) and not e.request_sent) else 'WRITE_OUTCOME_UNKNOWN',error_type=type(e).__name__)
    encrypted_write(path,record);verification=None
    try:
        notify('只读回查成绩、次数和Rating，再正常退出……');after=read_snapshot(session);verification=verify(before,after,body);record.update(after=after,verification=verification)
    except Exception as e:record['readback_error_type']=type(e).__name__
    success=reply is not None and type(reply.get('returnCode')) is int and reply['returnCode']==1 and verification is not None and verification['verified']
    if success:record['state']='VERIFIED'
    elif reply is not None and type(reply.get('returnCode')) is int and reply['returnCode']==1:record['state']='ACCEPTED_READBACK_NOT_VERIFIED'
    encrypted_write(path,record)
    return dict(state=record['state'],score_upload_attempted=True,score_upload_succeeded=success,return_code=reply.get('returnCode') if reply else None,verification=verification,protected_record=str(path),simulation=True)

def ready_context(notify=lambda text:None):
    require_ready()
    try:return legacy.latest_context()
    except ValueError:
        notify('刷新第二台机台正常联网状态；不登录玩家、不写成绩……')
        proc=subprocess.run(python_command([str(ROOT/'live_healthcheck.py'),'--live']),cwd=ROOT,capture_output=True,encoding='utf-8',errors='replace',timeout=190,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        log=dict(command=python_command([str(ROOT/'live_healthcheck.py'),'--live']),exit_code=proc.returncode,stdout=proc.stdout,stderr=proc.stderr)
        (ROOT/'evidence'/('normal-v4-connectivity-refresh-'+uuid.uuid4().hex+'.json')).write_text(json.dumps(log,ensure_ascii=False,indent=2),encoding='utf-8')
        if proc.returncode:raise ValueError('机台联网检查失败，没有交换玩家登录码')
        return legacy.latest_context()

def run_transfer(qr,consent,review,notify=lambda text:None):
    from player_authorization import exchange,protect
    from official_player_session import is_game_running
    if consent is not True or not callable(review):raise ValueError('需要本人授权及具体差分确认')
    require_ready();case=load_case();key=attempt_key(case,legacy.expected_identity())
    if any((DIRECTORY/(key+s)).exists() for s in ('.dpapi','.reserved')):raise ValueError('V4已有提交登记，不消耗新的二维码')
    if is_game_running():raise ValueError('请先正常退出旧游戏；本次没有交换登录码')
    context=ready_context(notify);budget=QrBudget.from_qr(qr);budget.require(120)
    notify('正常验证本轮登录码；不启动游戏、不使用旧登录材料……')
    auth=exchange(qr,True,preflight_revision=MODE);secret_path=Path(auth['protected_record']);secret=json.loads(protect(secret_path.read_bytes(),decrypt=True))
    with secret_path.with_suffix('.used').open('x',encoding='utf-8') as f:f.write('Consumed once by normal single-play V4.\n')
    if secret.get('selected_profile')!='cabinet-2' or secret.get('user_id')!=legacy.expected_identity():raise ValueError('不是选择的主账号，未登录或上传')
    session=PlayerSession(OfficialRpc(context),context,budget,secret['user_id'],secret['token']);report=dict(mode=MODE,simulation=True,user_mask='…'+str(secret['user_id'])[-4:],score_upload_succeeded=False,score_upload_attempted=False)
    try:
        with session:
            session.start(True);report.update(apply_once(session,case,review,notify))
    except Exception as e:report.update(state='STOPPED_WITH_ERROR',error_type=type(e).__name__,error=str(e))
    finally:
        report.update(logout_confirmed=session.state=='CLOSED',session_state=session.state,rpc_events=session.rpc.events)
        report['score_upload_attempted']=any(e['api']==API and e['request_sent'] for e in session.rpc.events)
        path=ROOT/'evidence'/('normal-play-v4-'+uuid.uuid4().hex+'.json');path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');report['public_evidence']=str(path)
    return report
