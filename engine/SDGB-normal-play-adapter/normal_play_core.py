"""One user-authorized simulated play. Pure assembly; never logs in or sends HTTP."""
import copy,json,os
from decimal import Decimal, InvalidOperation
from result_badges import combo_status,best_sync,sync_details,validate_sync_combo
from datetime import datetime,timezone
from pathlib import Path

ROOT=Path(os.environ.get('SDGB_CORE') or Path(__file__).resolve().parent)
DEFAULT_PHOTO={name:[0]*5 for name in ('tap','hold','slide','touch','break')}
PHOTO=DEFAULT_PHOTO
JUDGES=('CriticalPerfect','Perfect','Great','Good','Miss')
JUDGE_KEYS=('critical_perfect','perfect','great','good','miss')
RANK_THRESHOLDS=(0,500000,600000,700000,750000,800000,900000,940000,970000,980000,990000,995000,1000000,1005000)
CLEAR_ACHIEVEMENT=800000
DEFAULT_MUSIC=0;DEFAULT_LEVEL=0;DEFAULT_ACHIEVEMENT=0;DEFAULT_DX=0
MUSIC=DEFAULT_MUSIC;LEVEL=DEFAULT_LEVEL;ACHIEVEMENT=DEFAULT_ACHIEVEMENT;DX=DEFAULT_DX

def score_rank_for(achievement):
    return max(i for i,threshold in enumerate(RANK_THRESHOLDS) if achievement>=threshold)

def achievement_decimal(value):
    try:
        amount=Decimal(str(value).strip())
        if amount.is_finite() and 0<=amount<=101 and amount==amount.quantize(Decimal('0.0001')):
            return amount
    except InvalidOperation:
        pass
    raise ValueError('达成率精度或范围无效')

def case_integer(value):
    if type(value) is int:return value
    if isinstance(value,str) and value.strip().isdecimal():return int(value)
    raise ValueError('应为整数')

def spec(case):
    """Chart + result specification for one simulated play, built from the case.

    Every value is data the case already carries; DEFAULT_* above only exist so
    legacy callers/tests that pass the original 11311 case keep working.
    """
    if not isinstance(case,dict):raise ValueError('案例必须是对象')
    photo=DEFAULT_PHOTO
    raw=case.get('per_note_type_judges')
    if isinstance(raw,dict) and raw:
        picked={}
        for note in DEFAULT_PHOTO:
            counts=raw.get(note)
            if not isinstance(counts,dict):raise ValueError('判定行缺失或无效')
            picked[note]=[case_integer(counts.get(k,0)) for k in JUDGE_KEYS]
            if min(picked[note])<0:raise ValueError('判定数不能为负')
        if len(picked)==len(DEFAULT_PHOTO):photo=picked
    try:
        music=case_integer(case.get('packet_music_id',DEFAULT_MUSIC))
        level=case_integer(case.get('difficulty_index',DEFAULT_LEVEL))
        achievement=int(achievement_decimal(case.get('achievement'))*10000)
        dx=case_integer(case.get('dx_score',DEFAULT_DX))
        raw_rank=case.get('score_rank')
        rank=score_rank_for(achievement) if raw_rank is None or raw_rank=='' else case_integer(raw_rank)
    except (TypeError,ValueError) as error:raise ValueError('曲目/难度/成绩字段不合法：'+str(error))
    if not 0<=music<=10**9:raise ValueError('musicId 超范围')
    if not 0<=level<=9:raise ValueError('难度索引超范围')
    if not 0<=achievement<=1010000:raise ValueError('达成率超范围')
    if dx<0:raise ValueError('DX分不能为负')
    if not 0<=rank<=13:raise ValueError('评级超范围')
    notes=case_integer(case.get('max_combo_total',0)) or sum(sum(v) for v in photo.values())
    if notes<=0:raise ValueError('谱面物量未知')
    result=dict(music=music,level=level,achievement=achievement,dx=dx,photo=photo,score_rank=rank,sync=sync_details(case),notes=notes,target=(music,level))
    validate_sync_combo(combo_status(result),result['sync']['sync_status']);return result

def packed_version(value):
    parts=value.split('.')
    if len(parts)!=3 or any(not s.isdigit() for s in parts):raise ValueError('ROM版本格式不明')
    a,b,c=map(int,parts)
    if any(not 0<=x<=255 for x in (a,b,c)):raise ValueError('ROM版本超范围')
    return a*1000000+b*1000+c

def prepare_context(raw):
    if raw.get('state')!='STATIC_NATIVE_TABLES':raise ValueError('原生静态数据表格式不匹配')
    result=copy.deepcopy(raw)
    result['catalog']={(r['musicId'],r['level']):r for r in json.loads(raw['musicMetadataJson'])}
    result['table']=json.loads(raw['ratingTableJson'])
    result['critical']={r['value']:r['critical'] for r in json.loads(raw['criticalDisplayJson'])}
    return result

def single_rate(row,ctx):
    meta=ctx['catalog'].get((row['musicId'],row['level']))
    if meta is None:raise ValueError('本机资源没有该Rating谱面，不能猜定数')
    achievement=min(row['achievement'],max(r['achievement'] for r in ctx['table']))
    offset=next(r['offset'] for r in reversed(ctx['table']) if achievement>=r['achievement'])
    return meta['scoreRate']*achievement*offset//100000000

def _b15_cutoff(profile, before):
    rom=profile.get('lastRomVersion')
    if not isinstance(rom,str):return 25500
    try:
        minor=packed_version(rom)//1000%1000
    except ValueError:
        return 25500
    return 20000+minor*100

def rating_update(source,profile,ctx,music=None,level=None,achievement=None):
    music=DEFAULT_MUSIC if music is None else music
    level=DEFAULT_LEVEL if level is None else level
    achievement=DEFAULT_ACHIEVEMENT if achievement is None else achievement
    before=copy.deepcopy(source);after=copy.deepcopy(source)
    def chart_owners(lists):
        owners={}
        for name in ('ratingList','newRatingList'):
            for row in lists[name]:
                if not isinstance(row,dict) or any(type(row.get(k)) is not int for k in ('musicId','level','achievement')):
                    raise ValueError('Rating谱面字段无效')
                identity=(row['musicId'],row['level'])
                if identity in owners:raise ValueError('Rating谱面重复')
                owners[identity]=name
        return owners
    owners=chart_owners(before)
    def total(rows):return sum(single_rate(r,ctx) for r in rows)
    old=total(before['ratingList']);new=total(before['newRatingList'])
    if (old,new,old+new)!=(profile['playerOldRating'],profile['playerNewRating'],profile['musicRating']):raise ValueError('当前官服Rating无法由本机资源复现，停止而非硬加差值')
    if profile.get('gradeRating')!=0 or profile['playerRating']!=old+new:raise ValueError('此账号存在未适配的段位Rating联动')
    meta=ctx['catalog'].get((music,level))
    if meta is None:raise ValueError('本机资源没有该谱面，不能计算Rating')
    version=meta['romVersion']
    cutoff=_b15_cutoff(profile,before)
    # 已上榜谱面沿用原榜归属，仅对未上榜谱面按版本分榜。
    key=owners.get((music,level),'ratingList' if version<cutoff else 'newRatingList')
    limit=35 if key=='ratingList' else 15
    rows=after[key];existing=next((r for r in rows if (r['musicId'],r['level'])==(music,level)),None)
    proposed=copy.deepcopy(existing) if existing else {'musicId':music,'level':level,'romVersion':version,'achievement':0}
    proposed.update(achievement=achievement,romVersion=version)
    rank=lambda r:(single_rate(r,ctx),r['achievement'])
    if existing is None:rows.append(proposed)
    elif rank(existing)<rank(proposed):rows[rows.index(existing)]=proposed
    rows.sort(key=rank,reverse=True);del rows[limit:]
    totals={'playerOldRating':total(after['ratingList']),'playerNewRating':total(after['newRatingList'])}
    totals['musicRating']=totals['playerOldRating']+totals['playerNewRating'];totals['playerRating']=totals['musicRating']
    totals['highestRating']=max(profile['highestRating'],totals['playerRating']);totals['gradeRating']=0
    chart_owners(after)
    return after,totals

def special_value(flags,random_value):
    if type(random_value) is not int or not 1<=random_value<1037933:raise ValueError('原生随机填充值范围错误')
    if type(flags) is not int or not 0<=flags<2069:raise ValueError('未验证的原生运行标志')
    value=random_value*2069+flags;out=0
    for _ in range(32):out=(out<<1)|(value&1);value>>=1
    return out-2**32 if out>=2**31 else out

def dates(unix):
    value=datetime.fromtimestamp(unix,timezone.utc)
    return value.strftime('%Y-%m-%d'),value.strftime('%Y-%m-%d %H:%M:%S')+'.0'

def load_playlog_schema():
    try:schema=json.loads((ROOT/'user-playlog-schema.json').read_text(encoding='utf8'))
    except (OSError,ValueError) as error:raise ValueError('缺少或无法读取成绩结构文件user-playlog-schema.json，请完整解压新版软件；未提交成绩') from error
    if not isinstance(schema,dict) or len(schema)!=110 or not {'userId','musicId','level','trackNo','achievement','comboStatus'}<=set(schema) or any(kind not in ('int','str','bool') for kind in schema.values()):raise ValueError('成绩结构文件不完整或类型不受支持；未提交成绩')
    return schema

def build_normal(base, snapshot, case, machine, ctx, uid, login_id, login_time, play_time, random_value):
    """base is the fresh V3 server-backed body; no old request is replayed."""
    s=spec(case);music,level,achievement,dx,photo,notes=s['music'],s['level'],s['achievement'],s['dx'],s['photo'],s['notes']
    if play_time<login_time:raise ValueError('本次模拟时间早于正常登录')
    if machine.client_id!=ctx['clientId']:raise ValueError('机台与真实运行采集不匹配')
    if ctx['isFreePlay'] or ctx['isEventMode']:raise ValueError('本候选只适配已采集的普通非FreePlay模式')
    profile=snapshot['profile']['userData'];old=next((x for x in snapshot['rows'] if (x['musicId'],x['level'])==(music,level)),None)
    if old is None:old=dict(achievement=0,deluxscoreMax=0,playCount=0,comboStatus=0)
    try:
        valid_data=isinstance(profile.get('lastDataVersion'),str) and packed_version(profile['lastDataVersion'])>=1000000
    except ValueError:
        valid_data=False
    if not valid_data:raise ValueError('资料DATA版本格式无效')
    new_rating,totals=rating_update(snapshot['rating']['userRating'],profile,ctx,music,level,achievement)
    body=copy.deepcopy(base);nodes=body['upsertUserAll'];song=nodes['userMusicDetailList'][0]
    song['playCount']=old['playCount']+1
    current_combo=combo_status(s);song['comboStatus']=max(old['comboStatus'],current_combo)
    sync=s['sync'];song['syncStatus']=best_sync(song.get('syncStatus',0),sync['sync_status'])
    p=nodes['userData'][0]
    for name in ('playCount','currentPlayCount'):
        if type(profile.get(name)) is not int or not 0<=profile[name]<2147483647:raise ValueError('账号计数异常：'+name)
        p[name]=profile[name]+1
    p.update(totals);p['lastLoginDate']=dates(login_time)[1];p['lastPlayDate']=dates(play_time)[1]
    nodes['userRatingList']=[new_rating]
    schema=load_playlog_schema()
    log={}
    # Explicit solo/no-VS/no-special-mode choices, NOT copied from another user's log.
    for k in ('vsMode','vsStatus','vsUserRating','vsUserAchievement','vsUserGradeRank','vsRank','maxSync','totalSync','extNum1','extNum2','extNum4'):log[k]=0
    for k in ('vsUserName',):log[k]=''
    for n in (1,2,3):
        log['playedUserId'+str(n)]=0;log['playedUserName'+str(n)]='';log['playedMusicLevel'+str(n)]=0
    for k in ('isPlayTutorial','isEventMode','isFreedomMode','isNewFree','extBool1','extBool2','extBool3'):log[k]=False
    slots=profile.get('charaSlot');chars=snapshot.get('characters',{}).get('userCharacterList')
    if not isinstance(slots,list) or len(slots)>5 or not isinstance(chars,list):raise ValueError('需要本次正常读取的角色列表，不用旧数据补零')
    byid={r['characterId']:r for r in chars};changed=[]
    for i in range(5):
        cid=slots[i] if i<len(slots) else 0
        if cid:
            if cid not in byid:raise ValueError('选中角色缺少当前资料')
            char=byid[cid]
            for k in ('level','awakening','useCount'):
                if type(char.get(k)) is not int or char[k]<0:raise ValueError('角色字段未验证：'+k)
            log['characterId'+str(i+1)]=cid;log['characterLevel'+str(i+1)]=char['level'];log['characterAwakening'+str(i+1)]=char['awakening']
            if cid not in {r['characterId'] for r in changed}:
                item=copy.deepcopy(char);item['useCount']+=1;changed.append(item)
        else:
            for name in ('characterId','characterLevel','characterAwakening'):log[name+str(i+1)]=0
    nodes['userCharacterList']=changed;nodes['isNewCharacterList']='0'*len(changed)
    for note,counts in photo.items():
        for name,count in zip(JUDGES,counts):log[note+name]=count
        log['is'+note.capitalize()]=sum(counts)>0
    disp=snapshot['option']['userOption']['dispJudge']
    if type(disp) is not int or disp not in ctx['critical']:raise ValueError('未知判定显示选项')
    day,full=dates(play_time)
    log.update(userId=uid,orderId=0,playlogId=login_id,version=packed_version(profile['lastRomVersion']),placeId=machine.place_id,placeName=machine.place_name,
      loginDate=login_time-machine.timezone_offset,playDate=day,userPlayDate=full,type=ctx['catalog'][(music,level)]['notesType'],musicId=music,level=level,trackNo=1,playerNum=sync['player_num'],maxSync=sync['max_sync'],totalSync=sync['total_sync'],
      achievement=achievement,deluxscore=dx,scoreRank=s['score_rank'],maxCombo=case['max_combo'],totalCombo=case['max_combo_total'],
      isCriticalDisp=ctx['critical'][disp],isFastLateDisp=True,fastCount=case['fast'],lateCount=case['late'],
      isAchieveNewRecord=achievement>old['achievement'],isDeluxscoreNewRecord=dx>old['deluxscoreMax'],comboStatus=current_combo,syncStatus=sync['sync_status'],isClear=achievement>=CLEAR_ACHIEVEMENT,
      beforeRating=profile['musicRating'],afterRating=totals['musicRating'],beforeGrade=0,afterGrade=0,afterGradeRank=snapshot['rating']['userRating']['udemae']['classValue'],
      beforeDeluxRating=profile['playerRating'],afterDeluxRating=totals['playerRating'],playMode=0,trialPlayAchievement=-1)
    if set(log)!=set(schema):raise ValueError('逐曲字段不完整：missing='+str(sorted(set(schema)-set(log)))+' extra='+str(sorted(set(log)-set(schema))))
    for k,kind in schema.items():
        expected={'int':int,'str':str,'bool':bool}[kind]
        if type(log[k]) is not expected:raise ValueError('逐曲字段类型不符：'+k)
    body['userPlaylogList']=[log]
    nodes['userGamePlaylogList']=[dict(playlogId=login_id,version=profile['lastRomVersion'],playDate=full,playMode=0,useTicketId=ctx['useTicketId'],
      playCredit=ctx['gameCost']+ctx['ticketCost'],playTrack=1,clientId=machine.client_id,isPlayTutorial=False,isEventMode=False,isNewFree=False,
      playCount=ctx['machinePlayCount']+1,playSpecial=special_value(ctx['specialFlags'],random_value),playOtherUserId=0)]
    nodes['user2pPlaylog']=dict(userId1=0,userId2=0,userName1='',userName2='',regionId=0,placeId=0,user2pPlaylogDetailList=[])
    nodes['userGhost']=[];nodes['userShopItemStockList']=[]
    if sum(sum(x) for x in photo.values())!=notes or sum(v[0]*3+v[1]*2+v[2] for v in photo.values())!=dx:raise ValueError('截图判定与DX不一致')
    summary={'simulation':True,'normal_track_logs':1,'gameplay_tracks':1,'before_song_count':old['playCount'],'after_song_count':song['playCount'],
      'before_account_count':profile['playCount'],'after_account_count':p['playCount'],'before_rating':profile['playerRating'],'after_rating':p['playerRating'],
      'achievement':achievement,'play_dx':dx,'stored_best_dx':song['deluxscoreMax'],'data_source':'screenshot + fresh server data + recorded native runtime; generated one-play context',
      'no_purchases_or_item_awards':True,'all_log_fields':len(log),'all_upsert_nodes':len(nodes)}
    return body,summary
