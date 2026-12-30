"""UI-independent local model, storage and explicitly authorized live workflow."""
import copy,hashlib,json,queue,re,shutil,sqlite3,threading,time,uuid
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal,InvalidOperation
from pathlib import Path
import runtime as rt
from round_modes import track_count
from result_badges import COMBO_LABELS,SYNC_LABELS,SYNC_CHOICES,combo_status,sync_details,sync_code,validate_sync_combo

NOTES=('tap','hold','slide','touch','break');JUDGES=('critical_perfect','perfect','great','good','miss')
DIFFICULTIES=('BASIC','ADVANCED','EXPERT','MASTER','Re:MASTER')
RANKS=('D','C','B','BB','BBB','A','AA','AAA','S','S+','SS','SS+','SSS','SSS+')
ROUND_WAIT_SECONDS=tuple(range(30,601,30))
def chart_kind(row):
    if row.get('chart_kind')=='UTAGE' or row.get('genre')=='宴会場' or int(row.get('music_id',0))>=100000:return '宴'
    return 'DX' if int(row.get('music_id',0))>=10000 else 'STD'
def note_type_counts(chart):
    footer={}
    for line in Path(chart).read_text(encoding='utf-8-sig').splitlines():
        parts=line.split()
        if len(parts)==2 and parts[0].startswith('T_REC_'):footer[parts[0]]=int(parts[1])
    counts=dict(tap=sum(footer.get(k,0) for k in ('T_REC_TAP','T_REC_XTP','T_REC_STR','T_REC_XST')),hold=sum(footer.get(k,0) for k in ('T_REC_HLD','T_REC_XHO','T_REC_THO')),slide=footer.get('T_REC_SLD',0),touch=footer.get('T_REC_TTP',0),**{'break':sum(footer.get(k,0) for k in ('T_REC_BRK','T_REC_BXX','T_REC_BHO','T_REC_BXH','T_REC_BST','T_REC_XBS','T_REC_BSL'))})
    return counts if sum(counts.values())==footer.get('T_REC_ALL') else None
def rank_for(value):
    thresholds=[Decimal(s) for s in ('0','50','60','70','75','80','90','94','97','98','99','99.5','100','100.5')]
    return max(i for i,v in enumerate(thresholds) if value>=v)
def integer(value,label):
    if isinstance(value,bool) or not re.fullmatch(r'\d+',str(value).strip()):raise ValueError(label+'必须是非负整数')
    n=int(value)
    if n>2147483647:raise ValueError(label+'超出范围')
    return n

def normalize_numeric_inputs(payload):
    """Blank count fields mean zero; preserve the user's blank editor/draft text."""
    result=copy.deepcopy(payload)
    def count(value):return 0 if isinstance(value,str) and not value.strip() else value
    for key in ('dx_score','max_combo','fast','late','max_sync','total_sync'):
        result[key]=count(result.get(key,''))
    matrix=result.get('per_note_type_judges',{})
    if isinstance(matrix,dict):
        result['per_note_type_judges']={}
        for note in NOTES:
            row=matrix.get(note,{})
            result['per_note_type_judges'][note]={judge:count(row.get(judge,'')) for judge in JUDGES} if isinstance(row,dict) else row
    return result

class Store:
    def __init__(self):
        self.path=rt.DATA/'history.sqlite3'
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS drafts(id TEXT PRIMARY KEY, updated TEXT, title TEXT, payload TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS history(id TEXT PRIMARY KEY, created TEXT, title TEXT, state TEXT, achievement TEXT, result TEXT)')
    @contextmanager
    def db(self):
        connection=sqlite3.connect(self.path,timeout=10)
        try:
            with connection:yield connection
        finally:connection.close()
    def import_success(self):
        pass  # Factory edition never imports embedded personal history.
    def save_draft(self,payload,draft_id=None):
        draft_id=draft_id or uuid.uuid4().hex;title=payload.get('title') or '未完成草稿'
        with self.db() as db:db.execute('INSERT OR REPLACE INTO drafts VALUES(?,?,?,?)',(draft_id,datetime.now().strftime('%Y-%m-%d %H:%M:%S'),title,json.dumps(payload,ensure_ascii=False)))
        return draft_id
    def drafts(self):
        with self.db() as db:return [dict(id=r[0],updated=r[1],title=r[2],payload=json.loads(r[3])) for r in db.execute('SELECT * FROM drafts ORDER BY updated DESC')]
    def delete_draft(self,draft_id):
        if not draft_id:return False
        with self.db() as db:
            cur=db.execute('DELETE FROM drafts WHERE id=?',(draft_id,))
            return cur.rowcount>0
    def add_history(self,title,achievement,result):
        with self.db() as db:db.execute('INSERT INTO history VALUES(?,?,?,?,?,?)',(uuid.uuid4().hex,datetime.now().strftime('%Y-%m-%d %H:%M:%S'),title,result.get('state','UNKNOWN'),str(achievement),json.dumps(result,ensure_ascii=False)))
    def history(self):
        with self.db() as db:return [dict(id=r[0],created=r[1],title=r[2],state=r[3],achievement=r[4],result=json.loads(r[5])) for r in db.execute('SELECT * FROM history ORDER BY created DESC')]

class DeskService:
    def __init__(self):
        self.config=dict(rt.CONFIG);self.store=Store();self.events=queue.Queue();self.busy=False;self.writing=False;self.cancelled=threading.Event();self._review=None
        from profiles import ProfileRegistry
        self.profiles=ProfileRegistry()
        self.catalog=json.loads((rt.ENGINE/'music-catalog.json').read_text(encoding='utf8'))
        self.by_id={int(r['music_id']):r for r in self.catalog}
        self._rating_table_cache=None
        self.log=[]
    def rating_table(self):
        if getattr(self,'_rating_table_cache',None) is None:
            import native_context
            self._rating_table_cache=json.loads(native_context.context()['ratingTableJson'])
        return self._rating_table_cache
    def chart_constant(self,meta):
        if not isinstance(meta,dict):return None
        rate=meta.get('scoreRate')
        if type(rate) is not int or rate<=0:return None
        return rate/10.0
    def single_rating(self,meta,achievement_decimal):
        if not isinstance(meta,dict) or achievement_decimal is None:return None
        rate=meta.get('scoreRate')
        if type(rate) is not int or rate<=0:return None
        table=self.rating_table()
        if not table:return None
        ach_int=min(int(achievement_decimal*10000),max(r['achievement'] for r in table))
        offset=next((r['offset'] for r in reversed(table) if ach_int>=r['achievement']),0)
        return rate*ach_int*offset//100000000
    def connectivity_status(self,now=None):
        """Pure offline inspection of latest read-only machine connectivity TTL."""
        current=time.time() if now is None else float(now)
        try:
            self.profiles.selected()
        except Exception:
            return dict(ok=False,remaining_seconds=0,store_name='',reason='尚未配置机台/账号')
        files=sorted((rt.ENGINE/'evidence').glob('*-health-*.json'))
        if not files:
            return dict(ok=False,remaining_seconds=0,store_name='',reason='尚未检查机台联网')
        latest=files[-1]
        remaining=int(1200-(current-latest.stat().st_mtime))
        if remaining<=0:
            return dict(ok=False,remaining_seconds=0,store_name='',reason='机台联网检查已过期')
        try:
            from official_player_session import MachineContext
            ctx=MachineContext.from_health(json.loads(latest.read_text(encoding='utf-8')))
            return dict(ok=True,remaining_seconds=remaining,store_name=str(getattr(ctx,'place_name','') or ''),reason='')
        except Exception as error:
            return dict(ok=False,remaining_seconds=0,store_name='',reason=str(error))
    def backend(self):
        import normal_play_three_transfer as t
        return t
    def round_backend(self):
        import round_transfer
        return round_transfer
    def track_seconds_for(self,count):
        if self.config.get('wait_mode')=='adaptive':raise ValueError('自适应时长需要先选择本轮曲目')
        from timing_plans import custom_plan
        intervals=custom_plan(int(self.config['round_seconds']),count)['track_intervals']
        if len(set(intervals))!=1:raise ValueError('非均分自定义时间请使用完整计时计划')
        return intervals[0]
    def timing_for(self,tracks):
        count=len(tracks)
        if self.config.get('wait_mode')=='adaptive':
            import music_timing
            if any(not p.get('packet_music_id') for p in tracks):raise ValueError('自适应：请先选完本轮曲目')
            timing=music_timing.adaptive_plan([music_timing.duration_for_music(self.config['game_package'],int(p['packet_music_id'])) for p in tracks])
            return dict(track_seconds=None,round_seconds=timing['round_seconds'],timing=timing)
        from timing_plans import custom_plan
        timing=custom_plan(int(self.config['round_seconds']),count)
        return dict(track_seconds=None,round_seconds=timing['round_seconds'],timing=timing)
    def build_round(self,payload,persist=True):
        if not isinstance(payload,dict):raise ValueError('整轮草稿格式不正确')
        mode=payload.get('mode');count=track_count(mode)
        tracks=payload.get('tracks')
        if not isinstance(tracks,list) or len(tracks)!=count:raise ValueError('请完整录入所选模式的%d首曲目'%count)
        cases=[];paths=[];adaptive=self.config.get('wait_mode')=='adaptive'
        for i,p in enumerate(tracks,1):
            try:case,path=self.build_case(p,persist=False,track_seconds=150)
            except Exception as e:raise ValueError('第%d首：%s'%(i,e)) from e
            cases.append(case);paths.append(path)
        if adaptive:
            import music_timing
            timing=music_timing.adaptive_from_cases(self.config['game_package'],cases);seconds=None;intervals=timing['track_intervals']
        else:
            from timing_plans import custom_plan
            timing=custom_plan(int(self.config['round_seconds']),count);seconds=None;intervals=timing['track_intervals']
        for case,path,interval in zip(cases,paths,intervals):
            case['simulation_pace']=dict(track_seconds=interval)
            if persist:rt.atomic_json(path,case)
        selected=self.profiles.selected()
        job=dict(cases=cases,track_seconds=seconds,timing=timing,wait_mode=self.config.get('wait_mode','track'),**selected)
        self.round_backend().require_ready(job)
        return job
    def local_round_preview(self,payload):
        job=self.build_round(payload);count=len(job['cases'])
        selected=self.profiles.selected();previous=self.round_backend().previous_record(job,selected['expected_user_id']) if selected['expected_user_id'] else dict(count=0,recent=[],historical_confirmed_success=False)
        warnings=['按顺序生成%d轨，账号整轮次数+1；角色使用次数整轮+1'%count,'每张谱面次数按本轮出现次数增加；已有更高最佳保留','不是实际游戏采集；不改官方昵称，不生成物品奖励','仅一次结算；逐首核对回读，不因返回码1就宣称成功']
        if count==1:warnings.insert(0,'单首模式：本次仅提交当前一首，结果以实际官服回读为准')
        if job.get('timing'):
            t=job['timing']
            if t['mode']=='adaptive':warnings.append('自适应：游戏音频时长合计%.3f秒＋60秒，向上取整为%d秒'%(t['music_seconds'],t['round_seconds']))
            else:warnings.append('自定义：整轮等待%d秒；从登录成功起算，资料读取和确认时间计入总时长'%t['round_seconds'])
        for i,c in enumerate(job['cases'],1):
            if c.get('sync_status'):
                warnings.append('第%d首同步 %s：%d人，最大同步%d / 总数%d；手动输入，未生成其他玩家身份，官服收录未验证'%(i,SYNC_LABELS[c['sync_status']],c['player_num'],c['max_sync'],c['total_sync']))
            check=c.get('note_type_validation',{})
            if check.get('matched') is False:warnings.append('第%d首分项合计与谱面不符（未自动改分）：%s'%(i,'；'.join('%s 填写%d/谱面%d'%(n.upper(),check['entered'][n],check['expected'][n]) for n in NOTES if check['entered'][n]!=check['expected'][n])))
        return dict(job=job,previous_attempts=previous,track_seconds=job['track_seconds'],round_seconds=job['timing']['round_seconds'] if job.get('timing') else job['track_seconds']*count,warnings=warnings,timing=job.get('timing'))
    def search(self,query,limit=None):
        q=str(query).strip().casefold()
        rows=[r for r in self.catalog if not r.get('disable') and (not q or q in str(r['music_id']) or q in str(r.get('movie_id','')) or q in r.get('title','').casefold() or q in r.get('artist','').casefold())]
        rows.sort(key=lambda r:(0 if q in [str(r['music_id']),str(r.get('movie_id'))] else 1,r['music_id']))
        return rows if limit is None else rows[:limit]
    def chart(self,music,level):
        row=self.by_id.get(int(music or 0));meta=next((x for x in row.get('levels',[]) if x['level']==int(level)),None) if row else None
        return row,meta
    def validate(self,payload):
        payload=normalize_numeric_inputs(payload)
        errors=[];metrics=dict(notes=0,dx=0,expected_notes=0,rank='—',achievement=None,constant=None,rating=None,judges=[0]*5,combo_status=None,sync_status=0,sync=None)
        row=meta=None
        try:
            row,meta=self.chart(payload.get('packet_music_id'),payload.get('difficulty_index',2))
            if not row or not meta:errors.append('请从曲库选择有效曲目和难度')
            else:
                is_utage=chart_kind(row)=='宴'
                metrics.update(expected_notes=int(meta['maxNotes']),title=row['title'],music_id=row['music_id'],difficulty=DIFFICULTIES[meta['level']],constant=None if is_utage else self.chart_constant(meta))
            if row and chart_kind(row)=='宴':errors.append('宴谱已收录供浏览；当前普通游玩上传流程尚未适配宴谱结构')
            ach=Decimal(str(payload.get('achievement','')).strip())
            if not ach.is_finite() or not 0<=ach<=101 or ach*10000!=(ach*10000).to_integral_value():raise ValueError('达成率需为0～101%，最多四位小数')
            metrics.update(achievement=ach,rank=RANKS[rank_for(ach)])
            if row and meta and chart_kind(row)!='宴':
                try:metrics['rating']=self.single_rating(meta,ach)
                except Exception:metrics['rating']=None
        except (InvalidOperation,ValueError,TypeError):errors.append('请填写有效达成率：0～101%，最多四位小数')
        try:
            photo={n:[integer(payload.get('per_note_type_judges',{}).get(n,{}).get(k,''),n.upper()+' '+k) for k in JUDGES] for n in NOTES}
            if any(sum(x)>100000 for x in photo.values()):raise ValueError('判定数量异常')
            metrics['notes']=sum(sum(v) for v in photo.values());metrics['dx']=sum(v[0]*3+v[1]*2+v[2] for v in photo.values());metrics['judges']=[sum(v[i] for v in photo.values()) for i in range(5)]
            if meta and metrics['notes']!=meta['maxNotes']:errors.append('判定合计%d，与谱面物量%d不一致'%(metrics['notes'],meta['maxNotes']))
            dx=integer(payload.get('dx_score',''),'DX分')
            if dx!=metrics['dx']:errors.append('DX分%d，与判定推算%d不一致'%(dx,metrics['dx']))
            combo=integer(payload.get('max_combo',''),'最大连击');fast=integer(payload.get('fast',''),'FAST');late=integer(payload.get('late',''),'LATE')
            if combo>metrics['notes']:errors.append('最大连击不能超过判定总数')
            if fast+late>metrics['notes']:errors.append('FAST + LATE不能超过判定总数')
            if metrics['notes'] and metrics['notes']==metrics['expected_notes'] and metrics['achievement'] is not None:metrics['combo_status']=combo_status(dict(photo=photo,notes=metrics['notes'],achievement=int(metrics['achievement']*10000)))
        except (ValueError,TypeError,KeyError) as e:errors.append(str(e))
        try:metrics['sync_status']=sync_code(payload.get('sync_status',0));metrics['sync']=sync_details(payload);validate_sync_combo(metrics['combo_status'],metrics['sync_status'])
        except ValueError as e:errors.append(str(e))
        if not payload.get('confirmed'):errors.append('请确认已核对曲名、难度和成绩材料')
        return errors,metrics
    def resource_paths(self,row,level):
        if not self.config.get('game_package'):raise ValueError('请先在设备与设置中选择自己的游戏Package目录')
        package=Path(self.config['game_package']);roots=[]
        option=package/'option'
        if option.is_dir():roots += [p for p in sorted(option.iterdir(),reverse=True) if p.is_dir()]
        roots.append(package/'Sinmai_Data/StreamingAssets/A000')
        for root in roots:
            folder=root/'music'/row['dir'];chart=folder/('%06d_%02d.ma2'%(row['music_id'],level));xml=folder/'Music.xml'
            if chart.is_file() and xml.is_file():return chart,xml
        raise ValueError('没有找到这张谱面的本地MA2/XML，不能使用其他谱面的材料代替')
    def build_case(self,payload,persist=True,track_seconds=None):
        payload=normalize_numeric_inputs(payload)
        errors,metrics=self.validate(payload)
        if errors:raise ValueError('\n'.join(errors))
        row,meta=self.chart(payload['packet_music_id'],payload['difficulty_index']);chart,xml=self.resource_paths(row,meta['level'])
        import xml.etree.ElementTree as ET
        actual_id=int(ET.parse(xml).getroot().findtext('./name/id','-1'))
        if actual_id!=row['music_id']:raise ValueError('本地Music.xml的ID不匹配')
        declared=next((int(l.split()[1]) for l in chart.read_text(encoding='utf-8-sig').splitlines() if l.startswith('T_REC_ALL\t')),None)
        if declared!=meta['maxNotes']:raise ValueError('MA2物量与原生目录不匹配，停止而非猜测')
        import native_context
        case=dict(best_score_only_approved=False,simulated_normal_play=dict(mode='NORMAL_SINGLE_PLAY_V4',authorized_by_user=True,context_sha256=native_context.digest()),three_track_revision=dict(mode='NORMAL_THREE_TRACK_REPEAT_V1',authorized_by_user=True,same_chart_repeated=3))
        case.update(case_id='desk-'+uuid.uuid4().hex,source_kind='user_entered_generated_round',music_id=row.get('movie_id') or row['music_id'],packet_music_id=row['music_id'],packet_music_id_mapping_verified=True,difficulty_index=meta['level'],difficulty=DIFFICULTIES[meta['level']],chart_type='DX' if row['music_id']>=10000 else 'STD',achievement=format(metrics['achievement'],'.4f'),score_rank=RANKS.index(metrics['rank']),max_combo_total=meta['maxNotes'],judge_totals=dict(zip(JUDGES,metrics['judges'])))
        for key in ('screenshot_evidence','previous_best_achievement_display','achievement_improvement_display','rating_after_display','played_at','played_at_source','source_environment','source_compatibility_review','native_plan','target_account_selection'):
            case.pop(key,None)
        case['score_material']=dict(kind='user_entered_result',local_image=payload.get('material') or None,original_play_timestamp_verified=False)
        for key in ('dx_score','fast','late','max_combo'):case[key]=integer(payload[key],key)
        case['per_note_type_judges']={n:{k:integer(payload['per_note_type_judges'][n][k],k) for k in JUDGES} for n in NOTES}
        case.update(metrics['sync']);case['badge_source']=dict(combo='all-song native rule derived from judgments and achievement',sync='user-entered result, not multiplayer capture; no other player identity generated')
        expected=note_type_counts(chart);entered={n:sum(case['per_note_type_judges'][n].values()) for n in NOTES}
        case['note_type_validation']=dict(expected=expected,entered=entered,matched=expected==entered) if expected else dict(expected=None,entered=entered,matched=None)
        case['catalog_match']=dict(title=row['title'],chart=str(chart),metadata=str(xml),chart_sha256=hashlib.sha256(chart.read_bytes()).hexdigest(),metadata_sha256=hashlib.sha256(xml.read_bytes()).hexdigest(),chart_notes=meta['maxNotes'],stale=False,chart_notes_verified_by='本机MA2 footer + 原生metadata + Music.xml ID')
        case['simulated_normal_play'].update(authorization_source='ScoreDesk: user consent + explicit fresh-baseline final review')
        case['three_track_revision'].update(authorization_source='ScoreDesk: explicit same-chart three-track confirmation')
        case['simulation_pace']=dict(track_seconds=int(self.config['track_seconds']) if track_seconds is None else track_seconds)
        self.backend().three.require_scope(case)
        path=rt.ENGINE/'private/custom-cases'/(case['case_id']+'.json')
        if persist:rt.atomic_json(path,case)
        return case,path
    def emit(self,kind,value):self.events.put((kind,value))
    def notify(self,text):
        text=str(text)
        if '仅发送一次结算请求' in text:self.writing=True;self.emit('phase','upload')
        elif '正在模拟' in text:self.emit('phase','wait')
        elif '回查' in text or 'Logout' in text:self.emit('phase','verify')
        self.log.append(dict(time=datetime.now().strftime('%H:%M:%S'),message=text));self.emit('progress',text)
    def decide_review(self,value):
        if self._review:
            gate,decision=self._review;decision[0]=bool(value);gate.set()
    def start_round(self,payload,qr,consent):
        if self.busy:raise ValueError('已有任务正在运行')
        if consent is not True:raise ValueError('必须由本人授权')
        job=self.build_round(payload);self.busy=True;self.writing=False;self.cancelled.clear();self.log=[]
        def worker():
            result=None
            try:
                def review(summary,budget):
                    gate=threading.Event();decision=[False];self._review=(gate,decision);self.emit('review',summary)
                    while not gate.wait(.2):
                        budget.require(80)
                        if self.cancelled.is_set():return False
                    self._review=None;return decision[0]
                def bind(uid,name):
                    self.profiles.bind(job['account']['id'],uid,name);self.emit('profiles',None)
                self.emit('phase','login')
                result=self.round_backend().run_transfer(job,qr,True,review,self.notify,self.cancelled.is_set,bind)
            except Exception as e:result=dict(state='CANCELLED' if self.cancelled.is_set() and not self.writing else 'STOPPED_WITH_ERROR',score_upload_succeeded=False,score_upload_attempted=self.writing,error_type=type(e).__name__,error=str(e),experiment=False,track_count=len(job['cases']))
            finally:
                self._review=None
                if result is None:result=dict(state='UNKNOWN',score_upload_succeeded=False)
                result.update(account_alias=job['account']['name'],machine_alias=job['machine']['name'])
                if result.get('score_upload_succeeded'):
                    try:
                        self.profiles.increment_machine_count(job['machine']['id'])
                        self.emit('profiles',None)
                    except Exception:pass
                result['requested_badges']=[dict(track=i+1,combo=COMBO_LABELS[self.round_backend().legacy.base.core.combo_status(self.round_backend().legacy.base.core.spec(c))],sync=SYNC_LABELS[c.get('sync_status',0)],**sync_details(c)) for i,c in enumerate(job['cases'])]
                try:
                    title=' / '.join(c['catalog_match']['title'] for c in job['cases']);achievement=' / '.join(c['achievement'] for c in job['cases'])
                    self.store.add_history(title,achievement,result)
                    rt.atomic_json(rt.DATA/'logs'/('round-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'.json'),dict(result=result,log=self.log,case_ids=[c['case_id'] for c in job['cases']]))
                except Exception as e:result['local_log_error_type']=type(e).__name__
                self.busy=False;self.writing=False;self.emit('result',result)
        threading.Thread(target=worker,daemon=False).start()
    def cancel(self):
        if self.writing:raise ValueError('写入已开始，必须等待回执和正常退出，不能强行重试')
        self.cancelled.set();self.decide_review(False)
    def decode_qr(self,path):
        from player_authorization import decode_login_image
        return decode_login_image(path)
    def selfcheck(self):
        result=[]
        for label,path in [('原生曲库',rt.ENGINE/'music-catalog.json'),('原生静态数据表',rt.CORE/'native-tables.json'),('成绩字段结构',rt.CORE/'user-playlog-schema.json'),('预编译扫码组件',rt.ENGINE.parent/'bridge/manifest.json'),('机台配置',rt.ENGINE/'private/config/cabinet_profiles.json')]:result.append(dict(name=label,ok=path.is_file(),path=str(path)))
        result.append(dict(name='游戏资源',ok=bool(self.config.get('game_package')) and (Path(self.config['game_package'])/'config_common.json').is_file(),path=self.config.get('game_package') or '尚未配置：请选择自己的游戏Package目录'))
        try:
            if not self.config.get('game_package'):raise ValueError('尚未配置游戏资源目录；公开包不附带游戏或通信参数')
            from official_game_readonly import local_parameters
            local_parameters();result.append(dict(name='本地通信参数组件与DPAPI缓存',ok=True,path='提取/解密通过；没有发送网络请求，不显示参数原文'))
        except Exception as e:result.append(dict(name='本地通信参数组件与DPAPI缓存',ok=False,path=str(e)))
        try:self.profiles.selected();result.append(dict(name='所选机台与账号配置',ok=True,path=str(self.profiles.path)))
        except Exception as e:result.append(dict(name='所选机台与账号配置',ok=False,path=str(e)))
        return result
    def save_game_package(self,value):
        if self.busy:raise ValueError('任务期间不能修改游戏资源目录')
        path=Path(value).resolve()
        if not (path/'config_common.json').is_file() or not (path/'Sinmai_Data/Managed/Assembly-CSharp.dll').is_file():raise ValueError('请选择包含config_common.json和Sinmai_Data的游戏Package目录')
        import os,sys
        self.config['game_package']=str(path);rt.CONFIG['game_package']=str(path);os.environ['SDGB_GAME_PACKAGE']=str(path)
        engine_names={p.stem for p in rt.ENGINE.glob('*.py')}
        for module in list(sys.modules.values()):
            if getattr(module,'__name__',None) in engine_names and hasattr(module,'PACKAGE'):module.PACKAGE=path
        rt.atomic_json(rt.HOME/'studio.json',self.config)
        return str(path)
    def save_settings(self,track_seconds,round_seconds=None):
        if self.busy:raise ValueError('任务运行期间不能修改节奏')
        if track_seconds=='adaptive':self.config['wait_mode']='adaptive'
        elif track_seconds=='custom':
            from timing_plans import custom_plan
            custom_plan(round_seconds,1);self.config.update(wait_mode='custom',round_seconds=round_seconds)
        else:raise ValueError('请选择自适应或自定义')
        rt.atomic_json(rt.HOME/'studio.json',self.config)
    def exported_report(self,history):
        r=history['result'];return dict(title=history['title'],created=history['created'],achievement=history['achievement'],state=r.get('state'),account_alias=r.get('account_alias'),machine_alias=r.get('machine_alias'),experiment=r.get('experiment',False),track_count=r.get('track_count'),requested_badges=r.get('requested_badges'),score_upload_succeeded=r.get('score_upload_succeeded',False),full_readback_verified=r.get('full_readback_verified',False),logout_confirmed=r.get('logout_confirmed'),return_code=r.get('return_code'),save_response=r.get('save_response'),normal_logout_response=r.get('normal_logout_response'),verification=r.get('verification'),public_evidence=r.get('public_evidence'),note='脱敏摘要；徽章为本次请求值，是否保存以回读核验为准；不包含QR、token、Cookie或完整玩家资料')

