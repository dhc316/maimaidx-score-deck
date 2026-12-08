"""Separate compatibility trial: normal QR login, fresh server-backed nodes only.

No game-version spoof, old-cookie import, fabricated runtime or historical logs.
Not a claim of complete 1.56 protocol support or official partial-save acceptance.
"""
import copy,json,subprocess,sys,time,uuid
from dataclasses import dataclass,replace
from pathlib import Path
from official_allnet import ROOT,sha
from official_player_session import MachineContext,OfficialRpc,PlayerSession,QrBudget,ProtocolError
from score_transfer import canonical,index_music,encrypted_write,offline_plan,MUSIC_FIELDS

MODE='SERVER_SNAPSHOT_PROFILE_PRESERVE_V3'
API='UpsertUserAllApi'
CASE=ROOT/'private/cases/main-account-standalone-v3.json'
META={'dateTime','lastGameId','lastClientId','lastPlaceId','lastPlaceName','lastRegionId','lastRegionName','lastCountryCode'}
NO_CHANGE_PAIRS={'userCharacterList':'isNewCharacterList','userMapList':'isNewMapList',
 'userLoginBonusList':'isNewLoginBonusList','userItemList':'isNewItemList','userCourseList':'isNewCourseList',
 'userFriendSeasonRankingList':'isNewFriendSeasonRankingList','userIntimateList':'isNewUserIntimateList',
 'userFavoritemusicList':'isNewFavoritemusicList','userKaleidxScopeList':'isNewKaleidxScopeList',
 'userFavoriteList':'isNewFavoriteList'}
READS={'extend':('GetUserExtendApi','userExtend'),'option':('GetUserOptionApi','userOption'),
 'rating':('GetUserRatingApi','userRating'),'activity':('GetUserActivityApi','userActivity'),
 'charge':('GetUserChargeApi','userChargeList'),'mission':('GetUserMissionDataApi',None)}

def load_case():return json.loads(CASE.read_text(encoding='utf-8'))
def expected_identity():
    raise ValueError('公开版不提供历史固定账号入口，请使用成绩工作台')

def require_ready():
    case=load_case();spec=offline_plan(case)
    if case['standalone_v3'].get('authorized_by_user') is not True or case['standalone_v3'].get('mode')!=MODE:raise ValueError('独立V3案例未授权')
    for k in ('chart','metadata'):
        if sha(Path(case['catalog_match'][k]).read_bytes())!=case['catalog_match'][k+'_sha256']:raise ValueError('谱面材料哈希变化')
    expected_identity();return spec

def new_music_baseline(music,level,rows):
    # Nine fields are proven by the native first-play capture and installed VO.
    # extNum2 is an observed server extension; never copy another chart's scores.
    value={k:0 for k in MUSIC_FIELDS};value.update(musicId=music,level=level)
    if rows and all(type(r.get('extNum2')) is int for r in rows):value['extNum2']=0
    return value

def merge(case,rows,allow_new=False):
    spec=offline_plan(case);before=index_music(rows).get((spec['musicId'],spec['level']))
    if before is None:
        if not allow_new:raise ValueError('最佳成绩专用旧入口不支持首次记录；请使用正常游玩入口')
        after=new_music_baseline(spec['musicId'],spec['level'],rows)
        after.update(achievement=spec['achievement'],deluxscoreMax=spec['deluxscoreMax'],scoreRank=spec['scoreRank'])
        return None,after
    for k in MUSIC_FIELDS:
        if type(before.get(k)) is not int or not 0<=before[k]<=0xffffffff:raise ValueError('成绩字段缺失或类型异常：'+k)
    if before['achievement']>1010000 or before['deluxscoreMax']>int(case['max_combo_total'])*3 or before['scoreRank']>13:raise ValueError('成绩范围异常')
    after=copy.deepcopy(before) # Keep extNum2 and ALL other returned values, not a nine-field truncation.
    after['achievement']=max(before['achievement'],spec['achievement'])
    after['deluxscoreMax']=max(before['deluxscoreMax'],spec['deluxscoreMax'])
    if after['achievement']>before['achievement']:after['scoreRank']=max(before['scoreRank'],spec['scoreRank'])
    return before,after

def read_snapshot(session):
    uid=session.user_id;result={'rows':session.download_music()}
    def get(api,extra=None):
        value=session.rpc.call(api,dict(userId=uid,**(extra or {})),uid,session.budget)
        if api!='GetUserActivityApi' and (type(value.get('userId')) is not int or value['userId']!=uid):raise ProtocolError('只读回包身份不匹配：'+api)
        return value
    result['profile']=get('GetUserDataApi')
    if result['profile'].get('banState')!=0 or type(result['profile'].get('banState')) is not int or not isinstance(result['profile'].get('userData'),dict):raise ProtocolError('账号资料不完整或受限')
    for label,(api,_) in READS.items():result[label]=get(api)
    result['favorites']=[{'requestKind':k,'response':get('GetUserFavoriteApi',{'itemKind':k})} for k in (1,2,3,10,11)]
    return result

def profile_for_write(snapshot,context):
    outer=snapshot['profile'];value=copy.deepcopy(outer['userData'])
    if type(outer['banState']) is not int or outer['banState']!=0 or ('banState' in value and (type(value['banState']) is not int or value['banState']!=0)):raise ValueError('不改变账号限制状态')
    if 'banState' not in value:value['banState']=outer['banState'] # Observed outer value, never an invented reset.
    metadata=dict(dateTime=context.auth_time_utc,lastGameId='SDGB',lastClientId=context.client_id,
      lastPlaceId=context.place_id,lastPlaceName=context.place_name,lastRegionId=context.region_id,
      lastRegionName=context.region_name,lastCountryCode=context.country)
    for k in ('lastClientId','lastPlaceName','lastRegionName','lastCountryCode'):
        if not isinstance(metadata[k],str) or not metadata[k]:raise ValueError('机台正常认证元数据不完整')
    if type(context.auth_time_utc) is not int or context.auth_time_utc<=0:raise ValueError('机台AuthTime无效')
    value.update(metadata)
    return value

def build_payload(case,snapshot,context,uid,login_id,login_time,allow_new=False):
    outer=snapshot['profile']
    if type(outer.get('userId')) is not int or outer['userId']!=uid or type(outer.get('banState')) is not int or outer['banState']!=0:raise ValueError('新鲜基线账号或限制状态不符')
    before,after=merge(case,snapshot['rows'],allow_new=allow_new)
    nodes={'userData':[profile_for_write(snapshot,context)],'userMusicDetailList':[after],'isNewMusicDetailList':'1' if before is None else '0'}
    mapping={'extend':('userExtend',True),'option':('userOption',True),'rating':('userRatingList',True),'activity':('userActivityList',True),'charge':('userChargeList',False)}
    for label,(node,wrapped) in mapping.items():
        response=snapshot[label];value=response.get(READS[label][1])
        if label=='charge' and value is None and type(response.get('length')) is int and response['length']==0:value=[]
        if value is None:continue # Unknown/null data is OMITTED, never filled with guessed objects or zeroes.
        if wrapped and not isinstance(value,dict):raise ValueError('资料节点类型异常：'+label)
        if not wrapped and not isinstance(value,list):raise ValueError('列表节点类型异常：'+label)
        nodes[node]=[copy.deepcopy(value)] if wrapped else copy.deepcopy(value)
    for k in ('userMissionDataList','userWeeklyData'):
        value=snapshot['mission'].get(k)
        if value is not None:nodes[k]=copy.deepcopy(value)
    for k,v in NO_CHANGE_PAIRS.items():nodes[k]=[];nodes[v]=''
    nodes['userGetPointList']=[];nodes['userTradeItemList']=[]
    # No userGamePlaylogList/user2pPlaylog/userGhost/userShopItemStockList:
    # these describe a native play session, unavailable to this standalone tool.
    return dict(userId=uid,playlogId=login_id,loginDateTime=login_time,isEventMode=False,
      isFreePlay=False,userPlaylogList=[],upsertUserAll=nodes),before,after

@dataclass(frozen=True)
class PreparedServerSnapshotUpdate:
    request_bytes:bytes
    snapshot_bytes:bytes
    context:object
    case:dict
    user_id:int
    login_id:int
    login_time:int
    approved:bool=False
    @property
    def payload(self):return json.loads(self.request_bytes)
    def validate_wire(self,api,payload,user_id):
        if not self.approved:raise ValueError('必须本人确认具体差分')
        if api!=API or user_id!=self.user_id or canonical(payload)!=self.request_bytes:raise ValueError('冻结请求或身份变化')
        for v in (self.user_id,self.login_id,self.login_time):
            if type(v) is not int or v<=0:raise ValueError('缺少真实会话绑定')
        expected,_,_=build_payload(self.case,json.loads(self.snapshot_bytes),self.context,self.user_id,self.login_id,self.login_time)
        if canonical(expected)!=self.request_bytes:raise ValueError('候选偏离新鲜基线或固定范围')

def verify(before,after,expected_row,expected_profile):
    old=index_music(before['rows']);now=index_music(after['rows']);target=(expected_row['musicId'],expected_row['level'])
    target_exact=target in now and canonical(now[target])==canonical(expected_row)
    unrelated=old.keys()==now.keys() and all(canonical(v)==canonical(now[k]) for k,v in old.items() if k!=target)
    p=before['profile']['userData'];got=after['profile']['userData']
    profile_ok=all(k in got and (canonical(got[k])==canonical(v) or (k in META and canonical(got[k])==canonical(expected_profile.get(k)))) for k,v in p.items())
    added=set(got)-set(p)
    profile_ok=profile_ok and not (added-META-{'banState'}) and all(canonical(got[k])==canonical(expected_profile.get(k)) for k in added) and type(after['profile'].get('banState')) is int and after['profile']['banState']==0
    others=all(canonical(before[k])==canonical(after[k]) for k in before if k not in ('rows','profile'))
    return dict(target_exact=target_exact,unrelated_music_unchanged=unrelated,profile_preserved=profile_ok,
      other_readback_nodes_unchanged=others,all_readback_data_unchanged=canonical(before)==canonical(after),
      verified=target_exact and unrelated and profile_ok and others)

def apply_once(session,case,review,notify=lambda text:None,directory=None):
    if not getattr(session,'owns_session',False) or session.state!='LOGGED_IN' or not callable(review):raise ValueError('缺少本工具正常登录会话或具体差分确认')
    session.budget.require(120);notify('读取主账号当前完整资料与成绩；尚未写入……')
    before=read_snapshot(session);body,old,new=build_payload(case,before,session.context,session.user_id,session.login_id,session.login_date_time)
    if canonical(old)==canonical(new):return dict(state='ALREADY_AT_LEAST_REQUESTED',score_upload_attempted=False,target_already_satisfied=True,score_upload_succeeded=False)
    spec=offline_plan(case);key=sha(canonical([MODE,session.user_id,spec['case_fingerprint']]))
    folder=Path(directory or ROOT/'private/server-snapshot-v3');folder.mkdir(parents=True,exist_ok=True);path=folder/(key+'.dpapi');reservation=path.with_suffix('.reserved')
    if path.exists() or reservation.exists():raise ValueError('此账号本修订已有提交登记，不删除登记或重试')
    plan=PreparedServerSnapshotUpdate(canonical(body),canonical(before),session.context,case,session.user_id,session.login_id,session.login_date_time)
    summary=dict(mode=MODE,user_mask='…'+str(session.user_id)[-4:],before=old,after=new,
      retained_extra_music_fields=sorted(set(old)-set(MUSIC_FIELDS)),
      preserved_rom=before['profile']['userData'].get('lastRomVersion'),
      profile_metadata_changed=[k for k in META if body['upsertUserAll']['userData'][0].get(k)!=before['profile']['userData'].get(k)],
      submitted_node_names=sorted(body['upsertUserAll']),missing_runtime_nodes=['userGamePlaylogList','user2pPlaylog','userGhost','userShopItemStockList'],
      plan_sha256=sha(plan.request_bytes),partial_request_acceptance='UNTESTED')
    if review(summary,session.budget) is not True:return dict(state='CANCELLED_BEFORE_WRITE',score_upload_attempted=False,score_upload_succeeded=False)
    session.budget.require(80);notify('再次读取核对；基线变化即停止……')
    check=read_snapshot(session)
    if canonical(check)!=canonical(before):raise ValueError('预览期间基线变化，尚未写入')
    plan=replace(plan,approved=True);plan.validate_wire(API,body,session.user_id)
    with reservation.open('xb'):pass
    record=dict(state='WRITE_RESERVED',mode=MODE,request=body,before=before,summary=summary)
    encrypted_write(path,record,exclusive=True);reply=None
    try:
        notify('仅发送一次V3兼容候选；拒绝或不明不重试……')
        reply=session.rpc.call(API,body,session.user_id,session.budget,score_update=plan);record['receipt']=reply
        record['state']='RECEIPT_ACCEPTED' if type(reply.get('returnCode')) is int and reply['returnCode']==1 else 'SERVER_REJECTED'
    except Exception as e:record.update(state='WRITE_NOT_SENT' if isinstance(e,ValueError) or (isinstance(e,ProtocolError) and not e.request_sent) else 'WRITE_OUTCOME_UNKNOWN',error_type=type(e).__name__)
    encrypted_write(path,record)
    try:
        notify('只读回查目标及其他资料；不会再写入……');after=read_snapshot(session)
        v=verify(before,after,new,body['upsertUserAll']['userData'][0]);record.update(after=after,verification=v)
    except Exception as e:record['readback_error_type']=type(e).__name__;v=None
    success=reply is not None and type(reply.get('returnCode')) is int and reply['returnCode']==1 and v is not None and v['verified']
    if success:record['state']='VERIFIED'
    elif reply is not None and reply.get('returnCode')==1:record['state']='ACCEPTED_READBACK_NOT_VERIFIED'
    encrypted_write(path,record)
    return dict(state=record['state'],score_upload_attempted=True,score_upload_succeeded=success,return_code=reply.get('returnCode') if reply else None,verification=v,protected_record=str(path))

def latest_context():
    files=sorted((ROOT/'evidence').glob('*-health-*.json'))
    if not files or time.time()-files[-1].stat().st_mtime>1200:raise ValueError('机台联网检查已过期；先刷新，不消耗登录码')
    return MachineContext.from_health(json.loads(files[-1].read_text(encoding='utf-8')))

def run_transfer(qr,consent,review,notify=lambda text:None):
    from player_authorization import exchange,protect
    import psutil
    if consent is not True or not callable(review):raise ValueError('需要本人授权及差分确认')
    require_ready();context=latest_context()
    key=sha(canonical([MODE,expected_identity(),offline_plan(load_case())['case_fingerprint']]))
    if any((ROOT/'private/server-snapshot-v3'/(key+suffix)).exists() for suffix in ('.dpapi','.reserved')):raise ValueError('本修订已有提交登记；先核对结果，不消耗新二维码')
    if any(p.name().lower()=='sinmai.exe' for p in psutil.process_iter()):raise ValueError('请先正常关闭旧游戏，再在本窗口使用新鲜二维码；本次未交换登录码')
    budget=QrBudget.from_qr(qr);budget.require(120)
    notify('使用原通信库正常验证本轮新二维码，不启动旧游戏……')
    auth=exchange(qr,True,preflight_revision=MODE);secret_path=Path(auth['protected_record']);secret=json.loads(protect(secret_path.read_bytes(),decrypt=True))
    with secret_path.with_suffix('.used').open('x',encoding='utf-8') as f:f.write('Consumed once by standalone V3 main-account trial.\n')
    if secret.get('selected_profile')!='cabinet-2' or secret.get('user_id')!=expected_identity():raise ValueError('二维码不是已选择的主账号；未启动玩家会话或上传')
    session=PlayerSession(OfficialRpc(context),context,budget,secret['user_id'],secret['token']);report=dict(mode=MODE,user_mask='…'+str(secret['user_id'])[-4:],score_upload_succeeded=False,score_upload_attempted=False)
    try:
        with session:
            session.start(True);report.update(apply_once(session,load_case(),review,notify))
    except Exception as e:report.update(state='STOPPED_WITH_ERROR',error_type=type(e).__name__,error=str(e))
    finally:
        report.update(logout_confirmed=session.state=='CLOSED',session_state=session.state,rpc_events=session.rpc.events)
        report['score_upload_attempted']=any(e['api']==API and e['request_sent'] for e in session.rpc.events)
        path=ROOT/'evidence'/('standalone-v3-'+uuid.uuid4().hex+'.json');path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8');report['public_evidence']=str(path)
    return report
