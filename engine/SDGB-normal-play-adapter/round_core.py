"""Pure multi-chart round assembly. No authentication or network side effects."""
import copy,json
from dataclasses import dataclass
import normal_play_transfer_v4 as single
from score_transfer import canonical,index_music

MODE='SCOREDESK_ROUND_V2'

def validate_cases(cases,track_seconds,timing=None):
    if not isinstance(cases,list) or len(cases) not in (1,2,3,4):raise ValueError('每轮支持单首、两首、标准三曲或四首')
    if timing is not None:
        from timing_plans import validate_plan
        validate_plan(timing,len(cases))
    elif type(track_seconds) is not int or not 1<=track_seconds<=600:raise ValueError('每轨时长需为1～600秒')
    for case in cases:single.score_case(case)

def intervals_for(cases,track_seconds,timing=None):
    validate_cases(cases,track_seconds,timing)
    return list(timing['track_intervals']) if timing is not None else [track_seconds]*len(cases)

def build_payload(cases,snapshot,machine,ctx,uid,login_id,login_time,finish_time,random_value,track_seconds=150,timing=None):
    intervals=intervals_for(cases,track_seconds,timing);count=len(cases);duration=sum(intervals)
    if finish_time-login_time<duration:raise ValueError('整轮时间不足，不能提前提交')
    working=copy.deepcopy(snapshot);original=snapshot['profile']['userData'];songs={};logs=[];tracks=[]
    start=finish_time-duration+min(5,intervals[0]//2);offset=0
    for i,case in enumerate(cases):
        # Counters and characters belong to ONE round, while rating and music bests
        # accumulate per track (including repeated charts).
        for key in ('playCount','currentPlayCount'):working['profile']['userData'][key]=original[key]
        body,detail=single.build_payload(case,working,machine,ctx,uid,login_id,login_time,start+offset,random_value)
        nodes=body['upsertUserAll'];row=nodes['userMusicDetailList'][0];key=(row['musicId'],row['level'])
        log=body['userPlaylogList'][0];log.update(trackNo=i+1,orderId=0);logs.append(copy.deepcopy(log));songs[key]=copy.deepcopy(row)
        tracks.append(dict(track=i+1,music_id=key[0],level=key[1],title=case.get('catalog_match',{}).get('title',str(key[0])),achievement=single.core.spec(case)['achievement'],play_dx=case['dx_score'],before_rating=detail['before_rating'],after_rating=detail['after_rating'],planned_interval_seconds=intervals[i],combo_status=log['comboStatus'],sync_status=log['syncStatus'],player_num=log['playerNum'],max_sync=log['maxSync'],total_sync=log['totalSync']));offset+=intervals[i]
        exists=any((r['musicId'],r['level'])==key for r in working['rows'])
        working['rows']=[copy.deepcopy(row) if (r['musicId'],r['level'])==key else r for r in working['rows']]
        if not exists:working['rows'].append(copy.deepcopy(row))
        working['profile']['userData']=copy.deepcopy(nodes['userData'][0]);working['rating']['userRating']=copy.deepcopy(nodes['userRatingList'][0])
    old=index_music(snapshot['rows'])
    nodes['userMusicDetailList']=list(songs.values());nodes['isNewMusicDetailList']=''.join('0' if k in old else '1' for k in songs)
    body['userPlaylogList']=logs;end=single.core.dates(finish_time)[1]
    nodes['userData'][0]['lastPlayDate']=end;nodes['userGamePlaylogList'][0].update(playTrack=count,playDate=end)
    changes=[dict(music_id=k[0],level=k[1],before=old.get(k),after=v,is_new=k not in old) for k,v in songs.items()]
    summary=dict(mode=MODE,experiment=False,tracks=tracks,changes=changes,normal_track_logs=count,gameplay_tracks=count,round_seconds=duration,track_seconds=track_seconds,
        before_account_count=original['playCount'],after_account_count=nodes['userData'][0]['playCount'],before_rating=original['playerRating'],after_rating=nodes['userData'][0]['playerRating'],
        character_use_count_increment=1,simulation=True,official_acceptance='UNTESTED',no_purchases_or_item_awards=True,normal_logout_type=1,
        all_log_fields=110,total_log_fields=110*count,data_source='user-entered generated round; fresh authenticated server baseline; native schema/rating rules')
    summary.update(track_intervals=intervals,timing=copy.deepcopy(timing),score_material_reviews=[dict(track=i+1,title=c['catalog_match'].get('title'),**c['note_type_validation']) for i,c in enumerate(cases) if c.get('note_type_validation',{}).get('matched') is False])
    summary['new_music_records']=sum(c['is_new'] for c in changes)
    return body,summary

@dataclass(frozen=True)
class PreparedRound(single.PreparedNormalPlay):
    track_seconds:int|None=150
    timing:dict|None=None
    def validate_wire(self,api,payload,user_id):
        if self.approved is not True or api!=single.API or type(user_id) is not int or user_id!=self.user_id or canonical(payload)!=self.request_bytes:raise ValueError('整轮冻结请求、身份或确认状态不符')
        if any(type(v) is not int or v<=0 for v in (self.user_id,self.login_id,self.login_time)):raise ValueError('缺少真实会话绑定')
        ctx=single.core.prepare_context(json.loads(self.context_bytes))
        expected,_=build_payload(self.case,json.loads(self.snapshot_bytes),self.machine,ctx,self.user_id,self.login_id,self.login_time,self.play_time,self.random_value,self.track_seconds,self.timing)
        if canonical(expected)!=self.request_bytes:raise ValueError('整轮候选偏离本人确认的曲目、基线或范围')

def assess(before,partial,body,receipt,logout_confirmed):
    after=partial['snapshot'];nodes=body['upsertUserAll'];expected=index_music(nodes['userMusicDetailList']);checks={}
    result=dict(score_readback_available='rows' in after,profile_readback_available='profile' in after,full_readback_verified=False,readback_errors=copy.deepcopy(partial['errors']))
    targets=[]
    if 'rows' in after:
        old=index_music(before['rows']);now=index_music(after['rows'])
        def exact(k,v):
            if k not in now:return False
            want=copy.deepcopy(v);got=now[k]
            # Some server Get DTOs append this zero-valued extension to a native
            # nine-field first-play write. All submitted and other fields remain exact.
            if k not in old and 'extNum2' not in want and got.get('extNum2')==0:want['extNum2']=0
            return canonical(got)==canonical(want)
        targets=[dict(music_id=k[0],level=k[1],exact=exact(k,v)) for k,v in expected.items()]
        checks['all_targets_exact']=bool(targets) and all(r['exact'] for r in targets)
        checks['unrelated_music_unchanged']=set(now)==set(old)|set(expected) and all(canonical(v)==canonical(now[k]) for k,v in old.items() if k not in expected)
    else:checks.update(all_targets_exact=False,unrelated_music_unchanged=None)
    if set(before)<=set(after):
        try:
            # Reuse profile/rating/character checks; substitute only the multi-target
            # comparisons, never treat other target songs as unrelated changes.
            extra=single.verify(before,after,body)
            extra.pop('verified',None);extra.pop('target_exact',None);extra.pop('unrelated_music_unchanged',None)
            checks.update(extra);result['full_readback_verified']=all(v for k,v in checks.items() if k not in ('all_readback_data_unchanged','historical_log_independently_read_back'))
        except Exception as e:result['full_verification_error_type']=type(e).__name__
    accepted=isinstance(receipt,dict) and type(receipt.get('returnCode')) is int and receipt['returnCode']==1
    result.update(targets=targets,target_exact=checks['all_targets_exact'],checks=checks)
    result['score_upload_succeeded']=accepted and logout_confirmed is True and checks['all_targets_exact'] and checks['unrelated_music_unchanged'] is True
    result['state']=('VERIFIED' if result['full_readback_verified'] else 'SCORE_VERIFIED_PARTIAL_READBACK') if result['score_upload_succeeded'] else ('ACCEPTED_TARGET_NOT_MATCHED' if result['score_readback_available'] else 'ACCEPTED_READBACK_UNAVAILABLE') if accepted else 'SAVE_NOT_CONFIRMED'
    return result
