"""Three-track controlled simulation, repeating only the supplied chart/result.

No claim of three independent screenshot records or physical local gameplay.
The native successful sample uses orderId=0 on all tracks, trackNo=1/2/3,
one game log and lastPlayDate equal to whole-round completion time.
"""
import copy,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'SDGB-official-integration'))
import normal_play_transfer_v4 as single

MODE='NORMAL_THREE_TRACK_REPEAT_V1'
import os
DEFAULT_TRACK_SECONDS=150
TRACK_SECONDS=DEFAULT_TRACK_SECONDS   # legacy default; live value comes from pace()
ROUND_SECONDS=3*TRACK_SECONDS
MIN_TRACK_SECONDS=1
PACE_FILE=single.ROOT/'simulation-pace.json'

def pace(case=None):
    """Return (track_seconds, round_seconds) for the current run.

    Priority: env SDGB_TRACK_SECONDS > integration/simulation-pace.json >
    case['simulation_pace']['track_seconds'] > 150s default.

    The 150s/track default is the ONLY pacing proven against the official
    server so far. Shorter values submit the same 110-field payload with a
    tighter timeline: much faster, but server acceptance is NOT yet verified.
    Case files are never modified here, so completed-case fingerprints and the
    duplicate-upload guard stay intact.
    """
    value=None
    raw=os.environ.get('SDGB_TRACK_SECONDS')
    if raw is not None and str(raw).strip().lstrip('-').isdigit():value=int(str(raw).strip())
    if value is None and PACE_FILE.is_file():
        try:
            data=json.loads(PACE_FILE.read_text(encoding='utf-8'))
            if isinstance(data,dict):value=data.get('track_seconds')
        except Exception:value=None
    if value is None and isinstance(case,dict):
        block=case.get('simulation_pace')
        if isinstance(block,dict):value=block.get('track_seconds')
    if value is None:value=DEFAULT_TRACK_SECONDS
    try:track=int(value)
    except Exception:raise ValueError('模拟节奏必须是整数秒')
    if track<MIN_TRACK_SECONDS:raise ValueError('单轨间隔不得小于%d秒'%MIN_TRACK_SECONDS)
    return track,3*track

def require_scope(case):
    revision=case.get('three_track_revision',{})
    if revision.get('mode')!=MODE or revision.get('authorized_by_user') is not True or revision.get('same_chart_repeated')!=3:raise ValueError('缺少本次同曲三轨模拟授权')
    single.score_case(case)

def build_payload(case,snapshot,machine,ctx,uid,login_id,login_time,finish_time,random_value):
    require_scope(case)
    track_seconds,round_seconds=pace(case)
    if finish_time-login_time<round_seconds:raise ValueError('三轨模拟时间不足，不回填登录时间或压成几秒')
    first_start=finish_time-round_seconds+min(5,track_seconds//2)
    body,summary=single.build_payload(case,snapshot,machine,ctx,uid,login_id,login_time,first_start,random_value)
    template=body['userPlaylogList'][0];logs=[]
    for i in range(3):
        log=copy.deepcopy(template);log['trackNo']=i+1;log['orderId']=0
        log['playDate'],log['userPlayDate']=single.core.dates(first_start+i*track_seconds)
        if i:
            log['beforeRating']=template['afterRating'];log['beforeDeluxRating']=template['afterDeluxRating']
            log['isAchieveNewRecord']=False;log['isDeluxscoreNewRecord']=False
        logs.append(log)
    body['userPlaylogList']=logs;nodes=body['upsertUserAll'];old=next(r for r in snapshot['rows'] if (r['musicId'],r['level'])==single.core.spec(case)['target'])
    if old['playCount']>0xffffffff-3:raise ValueError('单曲次数将溢出')
    nodes['userMusicDetailList'][0]['playCount']=old['playCount']+3
    end=single.core.dates(finish_time)[1]
    nodes['userData'][0]['lastPlayDate']=end
    nodes['userGamePlaylogList'][0].update(playTrack=3,playDate=end)
    summary.update(normal_track_logs=3,gameplay_tracks=3,after_song_count=old['playCount']+3,
      same_chart_repeated=3,round_seconds=round_seconds,track_seconds=track_seconds,generated_track_numbers=[1,2,3],
      data_source='same screenshot result repeated three times in an explicitly generated simulation; fresh server baseline',
      all_log_fields=110,total_log_fields=330)
    return body,summary

class PreparedThreeTrack(single.PreparedNormalPlay):
    def validate_wire(self,api,payload,user_id):
        if self.approved is not True or api!=single.API or type(user_id) is not int or user_id!=self.user_id or single.canonical(payload)!=self.request_bytes:raise ValueError('三轨冻结请求、身份或确认状态不符')
        if any(type(v) is not int or v<=0 for v in (self.user_id,self.login_id,self.login_time)):raise ValueError('缺少真实会话绑定')
        ctx=single.core.prepare_context(json.loads(self.context_bytes))
        expected,_=build_payload(self.case,json.loads(self.snapshot_bytes),self.machine,ctx,self.user_id,self.login_id,self.login_time,self.play_time,self.random_value)
        if single.canonical(expected)!=self.request_bytes:raise ValueError('三轨候选偏离授权范围或当前基线')
