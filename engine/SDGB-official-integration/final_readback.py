"""Independent score verification: missing profile must not erase score evidence."""
import copy,json
from pathlib import Path
import normal_play_transfer_v4 as base
from official_player_session import ProtocolError
from score_transfer import canonical,index_music,offline_plan
ROOT=base.ROOT
COMPLETION=ROOT/'evidence/three-track-success-confirmed.json'

def read_after_write(session):
    snapshot={};errors={};uid=session.user_id
    def capture(label,fn):
        try:snapshot[label]=fn()
        except Exception as e:errors[label]=dict(error_type=type(e).__name__,reason=getattr(e,'reason_code',None))
    def get(api,extra=None):
        value=session.rpc.call(api,dict(userId=uid,**(extra or {})),uid,session.budget)
        if not isinstance(value,dict):raise ProtocolError('Readback is not an object',reason_code='NON_OBJECT_RESPONSE')
        if api!='GetUserActivityApi' and (type(value.get('userId')) is not int or value['userId']!=uid):raise ProtocolError('Readback identity mismatch',reason_code='UID_MISMATCH_OR_NULL')
        return value
    capture('rows',session.download_music)
    def profile():
        value=get('GetUserDataApi')
        if type(value.get('banState')) is not int or value['banState']!=0 or not isinstance(value.get('userData'),dict):raise ProtocolError('Profile incomplete',reason_code='PROFILE_INCOMPLETE')
        return value
    capture('profile',profile)
    for label,(api,_) in base.legacy.READS.items():capture(label,lambda api=api:get(api))
    capture('favorites',lambda:[{'requestKind':k,'response':get('GetUserFavoriteApi',dict(itemKind=k))} for k in (1,2,3,10,11)])
    capture('characters',lambda:get('GetUserCharacterApi'))
    return dict(snapshot=snapshot,errors=errors)

def assess(before,partial,body,receipt,normal_logout_confirmed):
    after=partial['snapshot'];expected=body['upsertUserAll']['userMusicDetailList'][0];target=(expected['musicId'],expected['level'])
    result=dict(score_readback_available='rows' in after,target_exact=False,unrelated_music_unchanged=None,
      profile_readback_available='profile' in after,full_readback_verified=False,readback_errors=copy.deepcopy(partial['errors']))
    if 'rows' in after:
        old=index_music(before['rows']);now=index_music(after['rows'])
        result['target_exact']=target in now and canonical(now[target])==canonical(expected)
        result['unrelated_music_unchanged']=set(now)==set(old)|{target} and all(canonical(v)==canonical(now[k]) for k,v in old.items() if k!=target)
    if set(before)<=set(after):
        try:result['full_verification']=base.verify(before,after,body);result['full_readback_verified']=result['full_verification']['verified']
        except Exception as e:result['full_verification_error_type']=type(e).__name__
    accepted=isinstance(receipt,dict) and type(receipt.get('returnCode')) is int and receipt['returnCode']==1
    result['score_upload_succeeded']=accepted and normal_logout_confirmed is True and result['target_exact'] and result['unrelated_music_unchanged'] is True
    if result['score_upload_succeeded']:
        result['state']='VERIFIED' if result['full_readback_verified'] else ('SCORE_VERIFIED_PROFILE_UNAVAILABLE' if 'profile' not in after else 'SCORE_VERIFIED_PARTIAL_READBACK')
    elif accepted:result['state']='ACCEPTED_TARGET_NOT_MATCHED' if result['score_readback_available'] else 'ACCEPTED_READBACK_UNAVAILABLE'
    else:result['state']='SAVE_NOT_CONFIRMED'
    return result

def completed_result(case):
    if not COMPLETION.is_file():return None
    value=json.loads(COMPLETION.read_text(encoding='utf-8'))
    if value.get('score_upload_succeeded') is not True or value.get('target_exact') is not True or value.get('user_official_page_confirmation') is not True:return None
    if value.get('case_fingerprint')!=offline_plan(base.score_case(case))['case_fingerprint']:return None
    source=(ROOT/'private/normal-play-three'/Path(value['source_ledger']).name).resolve()
    if not source.is_relative_to((ROOT/'private/normal-play-three').resolve()) or base.sha(source.read_bytes())!=value['source_ledger_sha256']:raise ValueError('Completed score evidence changed; stop, never re-upload blindly')
    return dict(state='ALREADY_COMPLETED_AND_CONFIRMED',score_upload_succeeded=True,score_upload_attempted=False,target_already_satisfied=True,
      full_readback_verified=False,official_page_confirmed=True,normal_logout_confirmed=True,logout_confirmed=True,public_evidence=str(COMPLETION))

def result_message(result):
    if result.get('official_page_confirmed'):return '成绩上传成功：官服成绩回读与本人官网确认一致。账号总次数/Rating未完整回读。此成绩已完成，请勿重复补传。'
    if result.get('score_upload_succeeded'):
        if result.get('full_readback_verified'):return '成绩上传成功，成绩及完整资料回读核验通过。'
        return '成绩已保存并回读核对通过；账号资料/Rating未完整核验，不代表成绩上传失败。请勿重复补传。'
    if result.get('target_already_satisfied'):return '目标成绩已达到，没有再上传或增加次数。'
    if result.get('session_state')=='BLOCKED_BY_SERVER_STATE':return '官服预览报告账号占用或限制；本次没有登录、没有上传，也没有注销其他会话。'
    if result.get('state')=='ACCEPTED_TARGET_NOT_MATCHED':
        text='保存接口返回1，但目标成绩/次数回读未匹配，本次未确认保存。完整服务端回执见历史记录。'
        if not (result.get('verification') or {}).get('profile_readback_available',True):text+=' 个人资料回读为null/不可用是另一项问题，并非官服返回了具体拒绝原因。'
        return text
    return '尚未确认成绩保存：'+str(result.get('state') or 'UNKNOWN')+'；返回码 '+str(result.get('return_code'))+'。'+str(result.get('error') or '')
