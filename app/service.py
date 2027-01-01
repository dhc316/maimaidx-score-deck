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
def _chart_counts(data):
    footer={}
    for line in data.decode('utf-8-sig').splitlines():
        parts=line.split()
        if not parts or not parts[0].startswith('T_REC_'):continue
        key=parts[0]
        if len(parts)!=2:raise ValueError('MA2物量字段格式错误：'+key)
        value=integer(parts[1],key)
        if key in footer and footer[key]!=value:raise ValueError('MA2物量字段冲突：'+key)
        footer[key]=value
    counts=dict(tap=sum(footer.get(k,0) for k in ('T_REC_TAP','T_REC_XTP','T_REC_STR','T_REC_XST')),hold=sum(footer.get(k,0) for k in ('T_REC_HLD','T_REC_XHO','T_REC_THO')),slide=footer.get('T_REC_SLD',0),touch=footer.get('T_REC_TTP',0),**{'break':sum(footer.get(k,0) for k in ('T_REC_BRK','T_REC_BXX','T_REC_BHO','T_REC_BXH','T_REC_BST','T_REC_XBS','T_REC_BSL'))})
    total=footer.get('T_REC_ALL')
    return total,counts if sum(counts.values())==total else None
def note_type_counts(chart):
    return _chart_counts(Path(chart).read_bytes())[1]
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
    if not isinstance(payload,dict):raise ValueError('成绩草稿必须是对象')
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

def _stored_rows(rows, fields):
    for row in rows:
        try:
            payload=json.loads(row[-1])
            if not isinstance(payload,dict):raise ValueError('记录格式错误')
        except (ValueError,TypeError,RecursionError):
            # Do not discard the original row or block unrelated records.
            import logging
            logging.getLogger(__name__).warning('本地记录损坏，已跳过：%s',row[0])
            continue
        yield dict(zip(fields,(*row[:-1],payload)))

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
        encoded=json.dumps(payload,ensure_ascii=False,allow_nan=False)
        with self.db() as db:db.execute('INSERT OR REPLACE INTO drafts VALUES(?,?,?,?)',(draft_id,datetime.now().strftime('%Y-%m-%d %H:%M:%S'),title,encoded))
        return draft_id
    def drafts(self):
        with self.db() as db:return list(_stored_rows(db.execute('SELECT * FROM drafts ORDER BY updated DESC, rowid DESC'),('id','updated','title','payload')))
    def delete_draft(self,draft_id):
        if not draft_id:return False
        with self.db() as db:
            cur=db.execute('DELETE FROM drafts WHERE id=?',(draft_id,))
            return cur.rowcount>0
    def add_history(self,title,achievement,result):
        with self.db() as db:db.execute('INSERT INTO history VALUES(?,?,?,?,?,?)',(uuid.uuid4().hex,datetime.now().strftime('%Y-%m-%d %H:%M:%S'),title,result.get('state','UNKNOWN'),str(achievement),json.dumps(result,ensure_ascii=False)))
    def history(self):
        with self.db() as db:return list(_stored_rows(db.execute('SELECT * FROM history ORDER BY created DESC, rowid DESC'),('id','created','title','state','achievement','result')))

class DeskService:
    def __init__(self):
        self._state_lock=threading.RLock()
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
            machine=self.profiles.selected()['machine']
        except Exception:
            return dict(ok=False,remaining_seconds=0,store_name='',reason='尚未配置机台/账号')
        latest=None;latest_mtime=None
        try:
            for path in (rt.ENGINE/'evidence').glob('*-health-*.json'):
                try:mtime=path.stat().st_mtime
                except OSError:continue
                if latest is None or mtime>latest_mtime:
                    latest,latest_mtime=path,mtime
        except OSError as error:
            return dict(ok=False,remaining_seconds=0,store_name='',reason=str(error))
        if latest is None:
            return dict(ok=False,remaining_seconds=0,store_name='',reason='尚未检查机台联网')
        age=current-latest_mtime
        if not 0<=age<1200:
            return dict(ok=False,remaining_seconds=0,store_name='',reason='机台联网检查已过期')
        remaining=max(1,int(1200-age))
        try:
            from official_allnet import client_id
            from official_player_session import MachineContext
            ctx=MachineContext.from_health(json.loads(latest.read_text(encoding='utf-8')))
            if 'keychip' in machine and getattr(ctx,'client_id',None)!=client_id(machine['keychip']):
                return dict(ok=False,remaining_seconds=0,store_name='',reason='联网检查与当前机台不匹配')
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
        for case,interval in zip(cases,intervals):
            case['simulation_pace']=dict(track_seconds=interval)
        selected=self.profiles.selected()
        job=dict(cases=cases,track_seconds=seconds,timing=timing,wait_mode=self.config.get('wait_mode','track'),**selected)
        self.round_backend().require_ready(job)
        if persist:
            written=[]
            try:
                for path,case in zip(paths,cases):
                    rt.atomic_json(path,case)
                    written.append(path)
            except Exception as error:
                for path in written:
                    try:path.unlink(missing_ok=True)
                    except OSError as cleanup_error:
                        error.add_note(f'未能清理本轮文件 {path}: {cleanup_error}')
                raise
        return job
    def local_round_preview(self,payload):
        job=self.build_round(payload,persist=False);count=len(job['cases'])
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
        errors=[];metrics=dict(notes=0,dx=0,expected_notes=0,rank='—',achievement=None,constant=None,rating=None,judges=[0]*5,combo_status=None,sync_status=0,sync=None)
        if not isinstance(payload,dict):return ['成绩草稿必须是对象'],metrics
        payload=normalize_numeric_inputs(payload)
        row=meta=None
        try:
            row,meta=self.chart(integer(payload.get('packet_music_id'),'曲目ID'),integer(payload.get('difficulty_index'),'难度'))
        except (ValueError,TypeError):pass
        if not row or row.get('disable') or not meta:errors.append('请从曲库选择有效曲目和难度')
        else:
            is_utage=chart_kind(row)=='宴'
            metrics.update(expected_notes=int(meta['maxNotes']),title=row['title'],music_id=row['music_id'],difficulty=DIFFICULTIES[meta['level']],constant=None if is_utage else self.chart_constant(meta))
        if row and chart_kind(row)=='宴':errors.append('宴谱已收录供浏览；当前普通游玩上传流程尚未适配宴谱结构')
        try:
            from normal_play_core import achievement_decimal
            ach=achievement_decimal(payload.get('achievement'))
            metrics.update(achievement=ach,rank=RANKS[rank_for(ach)])
            if row and meta and chart_kind(row)!='宴':
                try:metrics['rating']=self.single_rating(meta,ach)
                except Exception:metrics['rating']=None
        except (InvalidOperation,ValueError,TypeError):errors.append('请填写有效达成率：0～101%，最多四位小数')
        try:
            matrix=payload['per_note_type_judges']
            if not isinstance(matrix,dict) or any(not isinstance(matrix[n],dict) for n in NOTES):
                raise ValueError('判定表或判定行格式无效')
            photo={n:[integer(matrix[n][k],n.upper()+' '+k) for k in JUDGES] for n in NOTES}
            if any(sum(x)>100000 for x in photo.values()):raise ValueError('判定数量异常')
            metrics['notes']=sum(sum(v) for v in photo.values());metrics['dx']=sum(v[0]*3+v[1]*2+v[2] for v in photo.values());metrics['judges']=[sum(v[i] for v in photo.values()) for i in range(5)]
            if meta and metrics['notes']!=meta['maxNotes']:errors.append('判定合计%d，与谱面物量%d不一致'%(metrics['notes'],meta['maxNotes']))
            dx=integer(payload.get('dx_score',''),'DX分')
            if dx!=metrics['dx']:errors.append('DX分%d，与判定推算%d不一致'%(dx,metrics['dx']))
            combo=integer(payload.get('max_combo',''),'最大连击');fast=integer(payload.get('fast',''),'FAST');late=integer(payload.get('late',''),'LATE')
            if combo>metrics['notes']-metrics['judges'][-1]:errors.append('最大连击不能超过非MISS判定总数')
            if fast+late>metrics['notes']:errors.append('FAST + LATE不能超过判定总数')
            if metrics['notes'] and metrics['notes']==metrics['expected_notes'] and metrics['achievement'] is not None:metrics['combo_status']=combo_status(dict(photo=photo,notes=metrics['notes'],achievement=int(metrics['achievement']*10000)))
        except (ValueError,TypeError,KeyError) as e:errors.append(str(e))
        try:metrics['sync_status']=sync_code(payload.get('sync_status',0));metrics['sync']=sync_details(payload);validate_sync_combo(metrics['combo_status'],metrics['sync_status'])
        except ValueError as e:errors.append(str(e))
        if payload.get('confirmed') is not True:errors.append('请确认已核对曲名、难度和成绩材料')
        return errors,metrics
    def resource_paths(self,row,level):
        if not self.config.get('game_package'):raise ValueError('请先将依赖文件放入根目录 sdgb-deps，或在设备与设置中选择外部游戏 Package 目录')
        package=Path(self.config['game_package']);roots=[]
        option=package/'option'
        if option.is_dir():roots += [p for p in sorted(option.iterdir(),reverse=True) if p.is_dir()]
        streaming=package/'Sinmai_Data/StreamingAssets'
        if streaming.is_dir():
            roots += sorted((p for p in streaming.iterdir() if p.name!='A000' and p.is_dir()),key=lambda p:p.name,reverse=True)
            roots.append(streaming/'A000')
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
        chart_data=chart.read_bytes()
        declared,expected=_chart_counts(chart_data)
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
        entered={n:sum(case['per_note_type_judges'][n].values()) for n in NOTES}
        case['note_type_validation']=dict(expected=expected,entered=entered,matched=expected==entered) if expected else dict(expected=None,entered=entered,matched=None)
        case['catalog_match']=dict(title=row['title'],chart=str(chart),metadata=str(xml),chart_sha256=hashlib.sha256(chart_data).hexdigest(),metadata_sha256=hashlib.sha256(xml.read_bytes()).hexdigest(),chart_notes=meta['maxNotes'],stale=False,chart_notes_verified_by='本机MA2 footer + 原生metadata + Music.xml ID')
        case['simulated_normal_play'].update(authorization_source='ScoreDesk: user consent + explicit fresh-baseline final review')
        case['three_track_revision'].update(authorization_source='ScoreDesk: explicit same-chart three-track confirmation')
        case['simulation_pace']=dict(track_seconds=int(self.config['track_seconds']) if track_seconds is None else track_seconds)
        self.backend().three.require_scope(case)
        path=rt.ENGINE/'private/custom-cases'/(case['case_id']+'.json')
        if persist:rt.atomic_json(path,case)
        return case,path
    def emit(self,kind,value):self.events.put((kind,value))
    @rt.synchronized
    def notify(self,text):
        text=str(text)
        if '仅发送一次结算请求' in text:
            if self.cancelled.is_set():raise ValueError('已取消准备，尚未上传')
            self.writing=True;self.emit('phase','upload')
        elif '正在模拟' in text:self.emit('phase','wait')
        elif '回查' in text or 'Logout' in text:self.emit('phase','verify')
        self.log.append(dict(time=datetime.now().strftime('%H:%M:%S'),message=text));self.emit('progress',text)
    @rt.synchronized
    def decide_review(self,value):
        if self._review:
            gate,decision=self._review
            if not gate.is_set():
                decision[0]=value is True and not self.cancelled.is_set()
                gate.set()
    @rt.synchronized
    def start_round(self,payload,qr,consent):
        if self.busy:raise ValueError('已有任务正在运行')
        if consent is not True:raise ValueError('必须由本人授权')
        job=self.build_round(payload);self.busy=True;self.writing=False;self.cancelled.clear();self.log=[]
        def worker():
            result=None
            try:
                def review(summary,budget):
                    gate=threading.Event();decision=[False]
                    with self._state_lock:
                        if self.cancelled.is_set():return False
                        self._review=(gate,decision);self.emit('review',summary)
                    try:
                        while not gate.wait(.2):
                            budget.require(80)
                            if self.cancelled.is_set():return False
                        return decision[0] and not self.cancelled.is_set()
                    finally:
                        with self._state_lock:self._review=None
                def bind(uid,name):
                    self.profiles.bind(job['account']['id'],uid,name);self.emit('profiles',None)
                self.emit('phase','login')
                result=self.round_backend().run_transfer(job,qr,True,review,self.notify,self.cancelled.is_set,bind)
            except Exception as e:result=dict(state='CANCELLED' if self.cancelled.is_set() and not self.writing else 'STOPPED_WITH_ERROR',score_upload_succeeded=False,score_upload_attempted=self.writing,error_type=type(e).__name__,error=str(e),experiment=False,track_count=len(job['cases']))
            finally:
                try:
                    if not isinstance(result,dict):result=dict(state='UNKNOWN',score_upload_succeeded=False)
                    try:result.update(account_alias=job['account']['name'],machine_alias=job['machine']['name'])
                    except Exception:pass
                    try:
                        if result.get('score_upload_succeeded'):
                            self.profiles.increment_machine_count(job['machine']['id'])
                            self.emit('profiles',None)
                    except Exception:pass
                    try:
                        core=self.round_backend().legacy.base.core
                        result['requested_badges']=[dict(track=i+1,combo=COMBO_LABELS[core.combo_status(core.spec(c))],sync=SYNC_LABELS[c.get('sync_status',0)],**sync_details(c)) for i,c in enumerate(job['cases'])]
                    except Exception as e:result['badge_error_type']=type(e).__name__
                    try:
                        title=' / '.join(c['catalog_match']['title'] for c in job['cases']);achievement=' / '.join(c['achievement'] for c in job['cases'])
                        result['case_ids']=[c['case_id'] for c in job['cases']]
                        result['submitted_payload']=self._unconfirmed_copy(payload)
                        self.store.add_history(title,achievement,result)
                    except Exception as e:result['local_log_error_type']=type(e).__name__
                    try:
                        rt.atomic_json(rt.DATA/'logs'/('round-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:8]+'.json'),dict(result=result,log=self.log,case_ids=[c['case_id'] for c in job['cases']]))
                    except Exception as e:result['local_log_error_type']=type(e).__name__
                finally:
                    with self._state_lock:
                        self._review=None;self.busy=False;self.writing=False;self.emit('result',result)
        try:threading.Thread(target=worker,daemon=False).start()
        except BaseException:
            self.busy=False
            raise
    @staticmethod
    def _unconfirmed_copy(payload):
        saved=copy.deepcopy(payload)
        if isinstance(saved,dict) and isinstance(saved.get('tracks'),list):
            for track in saved['tracks']:track['confirmed']=False
        else:
            saved['confirmed']=False
        return saved

    def history_payload(self,history_row):
        try:
            result=history_row.get('result') or {}
            saved=result.get('submitted_payload')
            if isinstance(saved,dict) and saved:
                tracks=saved.get('tracks')
                if 'tracks' not in saved or (isinstance(tracks,list) and 1<=len(tracks)<=4
                                             and all(isinstance(t,dict) for t in tracks)):
                    return self._unconfirmed_copy(saved)

            case_ids=result.get('case_ids')
            if not case_ids:
                stamp=datetime.strptime(history_row['created'],'%Y-%m-%d %H:%M:%S').strftime('%Y%m%d-%H%M%S')
                for path in sorted((rt.DATA/'logs').glob('round-'+stamp+'*.json')):
                    try:
                        log=json.loads(path.read_text(encoding='utf-8-sig'))
                    except (OSError,ValueError,RecursionError):
                        continue
                    if isinstance(log,dict) and log.get('case_ids'):
                        case_ids=log['case_ids']
                        break
            if not isinstance(case_ids,list) or not 1<=len(case_ids)<=4:return None

            tracks=[]
            for cid in case_ids:
                if type(cid) not in (str,int) or not re.fullmatch(r'[\w.-]+',str(cid)):return None
                path=rt.ENGINE/'private/custom-cases'/(str(cid)+'.json')
                case=json.loads(path.read_text(encoding='utf-8-sig'))
                if not isinstance(case,dict) or not case:return None
                judges=case.get('per_note_type_judges') or {}
                tracks.append(dict(
                    title=(case.get('catalog_match') or {}).get('title') or '',
                    packet_music_id=case.get('packet_music_id',0),
                    difficulty_index=case.get('difficulty_index',2),
                    achievement=str(case.get('achievement','')),
                    dx_score=str(case.get('dx_score','')),
                    max_combo=str(case.get('max_combo','')),
                    fast=str(case.get('fast','')),
                    late=str(case.get('late','')),
                    per_note_type_judges={
                        n:{k:str(judges.get(n,{}).get(k,'')) for k in JUDGES}
                        for n in NOTES
                    },
                    sync_status=case.get('sync_status',0),
                    player_num=case.get('player_num',1),
                    max_sync=str(case.get('max_sync','')) if case.get('sync_status') else '',
                    total_sync=str(case.get('total_sync','')) if case.get('sync_status') else '',
                    material=(case.get('score_material') or {}).get('local_image') or '',
                    confirmed=False,
                ))
            mode={1:'single',2:'two',3:'three',4:'four'}[len(tracks)]
            return dict(format='SDGBScoreDesk.round/2',mode=mode,
                        title=' / '.join(t['title'] or '未填写' for t in tracks),tracks=tracks)
        except (OSError,ValueError,TypeError,AttributeError,KeyError,RecursionError,OverflowError):
            return None

    @rt.synchronized
    def cancel(self):
        if self.writing:raise ValueError('写入已开始，必须等待回执和正常退出，不能强行重试')
        self.cancelled.set();self.decide_review(False)
    def decode_qr(self,path):
        from player_authorization import decode_login_image
        return decode_login_image(path)
    def selfcheck(self):
        result=[]
        for label,path in [('原生曲库',rt.ENGINE/'music-catalog.json'),('原生静态数据表',rt.CORE/'native-tables.json'),('成绩字段结构',rt.CORE/'user-playlog-schema.json'),('预编译扫码组件',rt.ENGINE.parent/'bridge/manifest.json'),('机台配置',rt.ENGINE/'private/config/cabinet_profiles.json')]:result.append(dict(name=label,ok=path.is_file(),path=str(path)))
        result.append(dict(name='游戏资源',ok=bool(self.config.get('game_package')) and (Path(self.config['game_package'])/'config_common.json').is_file(),path=self.config.get('game_package') or '尚未配置：请放入根目录 sdgb-deps 或选择外部游戏 Package 目录'))
        try:
            if not self.config.get('game_package'):raise ValueError('尚未配置游戏资源目录；公开包不附带游戏或通信参数')
            from official_game_readonly import local_parameters
            local_parameters();result.append(dict(name='本地通信参数组件与DPAPI缓存',ok=True,path='提取/解密通过；没有发送网络请求，不显示参数原文'))
        except Exception as e:result.append(dict(name='本地通信参数组件与DPAPI缓存',ok=False,path=str(e)))
        try:self.profiles.selected();result.append(dict(name='所选机台与账号配置',ok=True,path=str(self.profiles.path)))
        except Exception as e:result.append(dict(name='所选机台与账号配置',ok=False,path=str(e)))
        return result
    @rt.synchronized
    def save_game_package(self,value):
        if self.busy:raise ValueError('任务期间不能修改游戏资源目录')
        path=Path(value).resolve()
        if not rt.is_valid_package(path):raise ValueError('请选择包含 config_common.json 和 Sinmai_Data/Managed/Assembly-CSharp.dll 的目录（或将其放入根目录 sdgb-deps）')
        import os,sys
        config=dict(self.config,game_package=str(path))
        rt.atomic_json(rt.HOME/'studio.json',config)
        self.config['game_package']=str(path);rt.CONFIG['game_package']=str(path);os.environ['SDGB_GAME_PACKAGE']=str(path)
        engine_names={p.stem for p in rt.ENGINE.glob('*.py')}
        for module in list(sys.modules.values()):
            if getattr(module,'__name__',None) in engine_names and hasattr(module,'PACKAGE'):module.PACKAGE=path
        return str(path)
    @rt.synchronized
    def use_bundled_deps(self):
        if not rt.is_valid_package(rt.BUNDLED_DEPS):
            raise ValueError('根目录 sdgb-deps 中未检测到完整的依赖文件（至少需要 config_common.json 与 Sinmai_Data/Managed/Assembly-CSharp.dll），请先按「所需SDGB文件说明.md」放入文件。')
        return self.save_game_package(rt.BUNDLED_DEPS)
    @rt.synchronized
    def save_settings(self,track_seconds,round_seconds=None):
        if self.busy:raise ValueError('任务运行期间不能修改节奏')
        config=self.config.copy()
        if track_seconds=='adaptive':config['wait_mode']='adaptive'
        elif track_seconds=='custom':
            from timing_plans import custom_plan
            custom_plan(round_seconds,1);config.update(wait_mode='custom',round_seconds=round_seconds)
        else:raise ValueError('请选择自适应或自定义')
        rt.atomic_json(rt.HOME/'studio.json',config)
        self.config.update(config)
    def exported_report(self,history):
        r=history['result'];return dict(title=history['title'],created=history['created'],achievement=history['achievement'],state=r.get('state'),account_alias=r.get('account_alias'),machine_alias=r.get('machine_alias'),experiment=r.get('experiment',False),track_count=r.get('track_count'),requested_badges=r.get('requested_badges'),score_upload_succeeded=r.get('score_upload_succeeded',False),full_readback_verified=r.get('full_readback_verified',False),logout_confirmed=r.get('logout_confirmed'),return_code=r.get('return_code'),save_response=r.get('save_response'),normal_logout_response=r.get('normal_logout_response'),verification=r.get('verification'),public_evidence=r.get('public_evidence'),note='脱敏摘要；徽章为本次请求值，是否保存以回读核验为准；不包含QR、token、Cookie或完整玩家资料')

