"""Native desktop archive service; isolated SQLite, no network/listening socket."""
import copy,hashlib,json,os,sqlite3,tempfile,threading,time,uuid
from contextlib import contextmanager,closing
from pathlib import Path
from flask import Flask
from sqlalchemy import Boolean,Integer,JSON
from local_archive_backend.dbmodels import db,User,UserMusic,UserMap,UserItem,UserCharacter,UserCourse,UserLoginBonus,UserOption,LocalTicket,LocalSongUnlock,LocalOperation
from local_archive_backend import local_actions,cached_records

MODELS={'music':UserMusic,'maps':UserMap,'items':UserItem,'characters':UserCharacter,'courses':UserCourse,'login-bonuses':UserLoginBonus,'options':UserOption,'profile':User}
DATASET_LABELS={'music':'逐曲成绩','maps':'地图进度','items':'收藏物品','characters':'角色伙伴','courses':'段位记录','login-bonuses':'登录奖励','options':'游戏设置','profile':'玩家资料'}
IDENTITIES={'music':('musicId','level'),'maps':('mapId',),'items':('itemKind','itemId'),'characters':('characterId',),'courses':('courseId',),'login-bonuses':('bonusId',)}


class ArchiveProfile(db.Model):
    __tablename__='desktopArchiveProfile'
    id=db.Column(db.Integer,primary_key=True,autoincrement=True)
    uid=db.Column(db.Integer,unique=True)
    alias=db.Column(db.String(80),nullable=False)
    origin=db.Column(db.String(24),nullable=False)
    sourcePath=db.Column(db.Text)
    sourceUser=db.Column(db.Integer)
    fingerprint=db.Column(db.String(128),unique=True)
    createdAt=db.Column(db.BigInteger,nullable=False)
    updatedAt=db.Column(db.BigInteger,nullable=False)


class PendingAction(db.Model):
    __tablename__='desktopArchivePending'
    id=db.Column(db.String(36),primary_key=True)
    profileId=db.Column(db.Integer,nullable=False,index=True)
    action=db.Column(db.String(24),nullable=False)
    payload=db.Column(db.JSON,nullable=False)
    status=db.Column(db.String(16),nullable=False,default='pending')
    createdAt=db.Column(db.BigInteger,nullable=False)
    error=db.Column(db.Text)


def local_file(value):
    raw=str(value)
    if raw.startswith(('\\\\','//')) or '://' in raw:
        raise ValueError('这里只读取本机文件，不支持网络地址')
    p=Path(value).expanduser().resolve()
    if str(p).startswith('\\\\') or not p.is_file():raise ValueError('文件不存在或不是本机文件')
    if p.stat().st_size>1024**3:raise ValueError('存档超过1 GiB，请先导出所需玩家的数据')
    return p


def readonly_database(value):
    path=local_file(value)
    target=sqlite3.connect(':memory:')
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=10)) as source:
            source.execute('PRAGMA query_only=ON')
            deadline=time.monotonic()+10
            def check_busy(status,remaining,total):
                if status in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED) and time.monotonic()>=deadline:
                    raise TimeoutError('来源数据库持续被占用，已停止导入')
            source.backup(target,progress=check_busy)
        target.row_factory=sqlite3.Row
        target.execute('PRAGMA trusted_schema=OFF')
        tables={r[0] for r in target.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'user' not in tables or 'userMusic' not in tables:
            raise ValueError('不是支持的usefultool存档数据库')
        return path,target,tables
    except BaseException:
        target.close()
        raise


def _snapshot(path):
    with path.open('rb') as source:
        raw=source.read(64*1024*1024+1)
    if len(raw)>64*1024*1024:raise ValueError('JSON快照超过64 MiB')
    payload=json.loads(raw.decode('utf-8-sig'))
    if not isinstance(payload,dict) or payload.get('format')!='ScoreDesk.archive-snapshot/1':
        raise ValueError('请选择ScoreDesk.archive-snapshot/1格式的存档快照')
    uid=payload.get('sourceUserId')
    if type(uid) is not int or not -(2**63)<=uid<2**63 or not isinstance(payload.get('datasets'),dict):
        raise ValueError('存档快照缺少数据集或账号标识')
    return payload,hashlib.sha256(raw).hexdigest()+':snapshot'


def model_values(model,source,uid,stamp,source_uid=None):
    if not isinstance(source,dict):raise ValueError('存档记录必须是对象')
    if 'userId' in source and source_uid is not None and (type(source['userId']) is not int or source['userId']!=source_uid):raise ValueError('存档中的账号标识不一致')
    result={}
    if model is User and 'userName' in source:source=dict(source,username=source['userName'])
    for column in model.__table__.columns:
        key=column.name
        if key in ('id','userId','updateTime'):continue
        value=source.get(key)
        if model is User and key in cached_records.PROFILE_EXCLUDED:value=None
        if key in ('extNum1','extNum2') and value is None:value=0
        if value is None and not column.nullable:raise ValueError('%s缺少必填字段%s'%(model.__tablename__,key))
        if value is not None:
            if isinstance(column.type,JSON) and isinstance(value,str):
                try:value=json.loads(value)
                except ValueError as error:raise ValueError('存档JSON字段格式错误：'+key) from error
            elif isinstance(column.type,Boolean):
                if type(value) not in (bool,int) or value not in (0,1):raise ValueError('布尔字段无效：'+key)
                value=bool(value)
            elif isinstance(column.type,Integer):
                if type(value) is not int or not -(2**63)<=value<2**63:raise ValueError('整数字段无效：'+key)
        result[key]=value
    result['userId']=uid
    if 'updateTime' in model.__table__.columns:result['updateTime']=stamp
    return result


def _mile_amount(payload):
    if isinstance(payload, str):
        payload = json.loads(payload)
    value = payload.get('amount') if isinstance(payload, dict) else None
    if type(value) is not int or not 1 <= value <= local_actions.MAX_MILE_STOCK:
        raise ValueError('舞里程发放历史数量无效')
    return value


def _mile_baseline(items, grants):
    # Materialized inventory already includes grants. Replay history only once.
    amount = sum(map(_mile_amount, grants))
    if amount:
        for row in items:
            if row['itemKind'] == local_actions.MILE_ITEM_KIND and row['itemId'] == local_actions.MILE_ITEM_ID:
                row['stock'] = max(0, row['stock'] - amount)


def _atomic_write(path,encoded,*,overwrite=False):
    output=tempfile.NamedTemporaryFile(dir=path.parent,suffix='.tmp',delete=False)
    try:
        with output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        if overwrite:
            os.replace(output.name,path)
        else:
            # Publish only if the destination is still absent.
            try:
                os.link(output.name,path)
            except FileExistsError as error:
                raise ValueError('请选择一个尚不存在的新文件，避免覆盖存档') from error
            except OSError:
                # FAT32/exFAT lack hard links; only clean up files we created.
                try:
                    dst=path.open('xb')
                except FileExistsError as error:
                    raise ValueError('请选择一个尚不存在的新文件，避免覆盖存档') from error
                try:
                    with dst:
                        dst.write(encoded)
                        dst.flush()
                        os.fsync(dst.fileno())
                except BaseException:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass  # Preserve the original write failure.
                    raise
    finally:
        Path(output.name).unlink(missing_ok=True)


class ArchiveService:
    def __init__(self,path,catalog=()):
        self.path=Path(path).resolve();self.path.parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock();self._closed=False;self.catalog={int(r['music_id']):r for r in catalog}
        self.notes={(int(r['music_id']),c['level']):c['maxNotes'] for r in catalog for c in r.get('levels',[])}
        self.app=Flask('scoredesk_archive',instance_path=str(self.path.parent))
        metadata={'music':{str(mid):dict(name=r['title'],artist=r.get('artist','')) for mid,r in self.catalog.items()},'items':{}}
        for mid,row in self.catalog.items():
            for kind,title in ((5,'基础权限'),(6,'MASTER权限'),(7,'Re:MASTER权限')):
                metadata['items'][f'{kind}:{mid}']=dict(name=row['title']+' · '+title)
        for key,title in (local_actions.TICKETS | local_actions.LEGACY_TICKETS).items():metadata['items'][f'12:{key}']=dict(name=title)
        metadata['items']['13:1']=dict(name='舞里程 (maiMILE)')
        metadata_path=self.path.with_name('content-catalog.json');encoded=json.dumps(metadata,ensure_ascii=False,sort_keys=True)
        if not metadata_path.exists() or metadata_path.read_text(encoding='utf8')!=encoded:
            _atomic_write(metadata_path,encoded.encode('utf-8'),overwrite=True)
        self.app.config.update(SQLALCHEMY_DATABASE_URI='sqlite:///'+self.path.as_posix(),SQLALCHEMY_TRACK_MODIFICATIONS=False,
            SQLALCHEMY_ENGINE_OPTIONS={'connect_args':{'timeout':20,'check_same_thread':False}},ARCHIVE_MODE='local',ARCHIVE_CATALOG=str(metadata_path))
        db.init_app(self.app)
        with self.context():
            db.create_all()
            db.session.execute(db.text('PRAGMA journal_mode=WAL'))
            db.session.execute(db.text('PRAGMA user_version=1'));db.session.commit()

    @contextmanager
    def context(self):
        with self.lock,self.app.app_context():
            if self._closed:raise RuntimeError('存档服务已关闭')
            try:yield
            except BaseException:db.session.rollback();raise

    def _profile(self,profile_id):
        if type(profile_id) is not int:raise ValueError('请选择有效存档')
        profile=db.session.get(ArchiveProfile,profile_id)
        if not profile:raise ValueError('存档不存在')
        return profile

    def _label(self,p):
        return dict(id=p.id,alias=p.alias,origin=p.origin,sourceName=Path(p.sourcePath).name if p.sourcePath else '',
                    createdAt=p.createdAt,updatedAt=p.updatedAt,canRefresh=bool(p.sourcePath))

    def profiles(self):
        with self.context():return [self._label(p) for p in ArchiveProfile.query.order_by(ArchiveProfile.id).all()]

    def create_profile(self,alias):
        alias=str(alias).strip()
        if not 1<=len(alias)<=40:raise ValueError('存档名称需为1～40个字符')
        with self.context():
            now=int(time.time());p=ArchiveProfile(alias=alias,origin='local',createdAt=now,updatedAt=now)
            db.session.add(p);db.session.flush();p.uid=-p.id
            db.session.add(User(userId=p.uid,username=alias,updateTime=now));db.session.commit()
            return self._label(p)

    def rename(self,profile_id,alias):
        alias=str(alias).strip()
        if not 1<=len(alias)<=40:raise ValueError('存档名称需为1～40个字符')
        with self.context():
            p=self._profile(profile_id);p.alias=alias;p.updatedAt=int(time.time())
            db.session.commit();return self._label(p)

    def overview(self,profile_id):
        with self.context():
            p=self._profile(profile_id);user=db.session.get(User,p.uid)
            counts={name:model.query.filter_by(userId=p.uid).count() for name,model in MODELS.items()}
            state=local_actions.state(p.uid,{'includeExpired':1})
            rows=UserMusic.query.filter_by(userId=p.uid).all();stars={str(i):0 for i in range(1,6)};unknown=0
            for row in rows:
                notes=self.notes.get((row.musicId,row.level))
                if not notes or not 0<=row.deluxscoreMax<=notes*3:unknown+=1;continue
                star=sum(row.deluxscoreMax*100>=notes*3*t for t in (85,90,93,95,97))
                if star:stars[str(star)]+=1
            return dict(profile=self._label(p),counts=counts,rating=user.playerRating,playerName=user.username,
                        activeStock=state['tickets']['activeStock'],expiredStock=state['tickets']['expiredStock'],
                        mileStock=state['mileStock'],
                        unlockedSongs=len(state['unlocks']),history=state['history'][:6],dxStars=stars,unknownDxCharts=unknown,
                        pending=[dict(id=q.id,action=q.action,payload=q.payload,createdAt=q.createdAt,error=q.error) for q in PendingAction.query.filter_by(profileId=p.id,status='pending').all()])

    def records(self,profile_id,dataset,params=None):
        with self.context():
            p=self._profile(profile_id);result=cached_records.browse_records(p.uid,dataset,params or {})
            result.pop('userId',None)
            for row in result.get('items',[]):
                if dataset=='music':
                    notes=self.notes.get((row['musicId'],row['level']));row['maxDx']=notes*3 if notes else None
                    row['dxStars']=sum(row['deluxscoreMax']*100>=notes*3*t for t in (85,90,93,95,97)) if notes and 0<=row['deluxscoreMax']<=notes*3 else None
            return result

    def state(self,profile_id,include_expired=True,page=1):
        with self.context():
            p=self._profile(profile_id);result=local_actions.state(p.uid,dict(includeExpired=int(include_expired),page=page))
            result['tickets'].pop('userId',None);return result

    def _execute(self,pending_id):
        with self.context():
            q=db.session.get(PendingAction,pending_id)
            if not q:raise ValueError('没有找到待确认操作')
            p=self._profile(q.profileId);action=q.action;params=dict(q.payload,operationId=q.id)
            function={'grant_ticket':local_actions.grant_ticket,'grant_mile':local_actions.grant_mile,'unlock_song':local_actions.unlock_song}.get(action)
            if function is None:raise ValueError('不支持的本地操作')
            try:
                result=function(p.uid,params)
                if not result.get('replayed'):
                    p.updatedAt=int(time.time())
                q=db.session.get(PendingAction,pending_id);q.status='done';q.error=None;db.session.commit()
                return result
            except Exception as error:
                db.session.rollback();q=db.session.get(PendingAction,pending_id)
                if q:
                    q.error=str(error)[:300]
                    if isinstance(error,local_actions.LocalActionError):q.status='failed'
                    db.session.commit()
                raise

    def perform(self,profile_id,action,payload,operation_id=None):
        if action not in ('grant_ticket','grant_mile','unlock_song'):raise ValueError('不支持的本地操作')
        if not isinstance(payload,dict):raise ValueError('操作参数无效')
        operation_id=local_actions.request_id(str(uuid.uuid4()) if operation_id is None else operation_id)
        encoded=json.dumps(payload,sort_keys=True,allow_nan=False)
        with self.context():
            self._profile(profile_id);q=db.session.get(PendingAction,operation_id)
            if q:
                if q.profileId!=profile_id or q.action!=action or json.dumps(q.payload,sort_keys=True)!=encoded:raise ValueError('操作编号已用于其他存档或参数')
            else:
                q=PendingAction(id=operation_id,profileId=profile_id,action=action,payload=copy.deepcopy(payload),status='pending',createdAt=int(time.time()))
                db.session.add(q);db.session.commit()
        return self._execute(operation_id)

    def retry(self,profile_id,operation_id):
        with self.context():
            self._profile(profile_id)
            operation_id=local_actions.request_id(operation_id)
            q=db.session.get(PendingAction,operation_id)
            if not q or q.profileId!=profile_id:raise ValueError('待重试操作不属于当前存档')
        return self._execute(operation_id)

    def preview_legacy(self,value):
        path,source,tables=readonly_database(value)
        try:
            if path==self.path:raise ValueError('不能把当前使用中的存档库作为旧工具来源，请先导出快照')
            players=[]
            for row in source.execute('SELECT * FROM "user" LIMIT 1000'):
                user=dict(row);uid=user['userId'];counts={}
                for key,model in MODELS.items():
                    table=model.__tablename__
                    counts[key]=source.execute('SELECT count(*) FROM "%s" WHERE userId=?'%table,(uid,)).fetchone()[0] if table in tables else 0
                players.append(dict(sourceId=uid,name=user.get('username') or '未命名玩家',counts=counts))
            return dict(path=str(path),fileName=path.name,players=players)
        finally:source.close()

    def _rows_from_legacy(self,source,tables,source_id):
        result={}
        for key,model in MODELS.items():
            table=model.__tablename__
            result[key]=[dict(row) for row in source.execute('SELECT * FROM "%s" WHERE userId=? LIMIT 500001'%table,(source_id,))] if table in tables else []
            if len(result[key])>500000:raise ValueError('单个数据集超过50万条，拒绝一次载入')
        if len(result['profile'])!=1:raise ValueError('原库存档资料缺失或重复')
        if 'localOperation' in tables:
            grants=source.execute("SELECT payload FROM localOperation WHERE userId=? AND action='grant_mile'",(source_id,))
            _mile_baseline(result['items'],(row[0] for row in grants))
        return result

    def _replace(self,p,datasets,source_id,stamp):
        parsed={}
        for key,model in MODELS.items():
            rows=datasets.get(key,[])
            if not isinstance(rows,list):raise ValueError(DATASET_LABELS[key]+'必须是记录列表')
            values=[model_values(model,row,p.uid,stamp,source_id) for row in rows]
            if key in IDENTITIES:
                identities=[tuple(v.get(k) for k in IDENTITIES[key]) for v in values]
                if len(set(identities))!=len(identities):raise ValueError(DATASET_LABELS[key]+'包含重复记录')
            parsed[key]=values
        if len(parsed['profile'])!=1 or len(parsed['options'])>1:raise ValueError('玩家资料必须恰有一份，设置最多一份')
        # Persistent local grants are overlaid, never turned into music scores.
        kinds=(5,6,7,12,local_actions.MILE_ITEM_KIND)
        items=parsed['items'];merged=[r for r in items if r.get('itemKind') not in kinds]
        for kind in kinds:
            baseline=[r for r in items if r.get('itemKind')==kind]
            for row in local_actions.merge_local_items(p.uid,kind,baseline):merged.append(model_values(UserItem,row,p.uid,stamp))
        parsed['items']=merged
        for key,model in MODELS.items():
            if key=='profile':
                db.session.merge(User(**parsed[key][0]));continue
            model.query.filter_by(userId=p.uid).delete(synchronize_session=False)
            db.session.add_all(model(**row) for row in parsed[key])
        p.updatedAt=stamp

    def import_legacy(self,value,source_ids=None):
        path,source,tables=readonly_database(value)
        try:
            if path==self.path:raise ValueError('不能从当前存档库导入自身')
            users=[r[0] for r in source.execute('SELECT userId FROM "user" LIMIT 1000')]
            selected=users if source_ids is None else source_ids
            if not isinstance(selected,list) or not selected or any(type(uid)is not int or uid not in users for uid in selected):raise ValueError('请选择原库中的玩家')
            hasher=hashlib.sha256()
            with path.open('rb') as stream:
                for chunk in iter(lambda:stream.read(1024*1024),b''):
                    hasher.update(chunk)
            digest=hasher.hexdigest();added=[]
            with self.context():
                for source_id in selected:
                    fingerprint=digest+':'+str(source_id)
                    existing=ArchiveProfile.query.filter_by(fingerprint=fingerprint).first()
                    if existing:added.append(dict(self._label(existing),replayed=True));continue
                    datasets=self._rows_from_legacy(source,tables,source_id);now=int(time.time())
                    alias=datasets['profile'][0].get('username') or '旧工具存档'
                    p=ArchiveProfile(alias=alias,origin='legacy',sourcePath=str(path),sourceUser=source_id,fingerprint=fingerprint,createdAt=now,updatedAt=now)
                    db.session.add(p);db.session.flush();p.uid=-p.id
                    local={table:[dict(row) for row in source.execute('SELECT * FROM "%s" WHERE userId=? LIMIT 100001'%table,(source_id,))] for table in ('localTicket','localSongUnlock','localOperation') if table in tables}
                    self._restore_local(p,local,source_id,now)
                    self._replace(p,datasets,source_id,now);db.session.flush();added.append(dict(self._label(p),replayed=False))
                db.session.commit()
            return added
        finally:source.close()

    def _restore_local(self,p,local,source_id,stamp):
        if not isinstance(local,dict):raise ValueError('本地操作存档格式错误')
        batches={}
        for table,model in (('localTicket',LocalTicket),('localSongUnlock',LocalSongUnlock),('localOperation',LocalOperation)):
            rows=local.get(table,[])
            if not isinstance(rows,list) or len(rows)>100000:raise ValueError('本地记录列表格式或数量无效')
            for source_row in rows:
                values=model_values(model,source_row,p.uid,stamp,source_id);original_id=source_row.get('id')
                if model is LocalTicket:
                    if not 0<=values['stock']<=9999:raise ValueError('票券批次数量无效')
                    if not 0<=values['issuedAt']<values['expiresAt']:
                        raise ValueError('票券批次时间无效')
                    try:local_actions._date(values['expiresAt'])
                    except (OverflowError,ValueError,OSError) as error:raise ValueError('票券批次时间无效') from error
                if model is LocalOperation:
                    values['requestId']=local_actions.request_id(values['requestId'])
                    if values['action'] not in ('grant_ticket','grant_mile','unlock_song'):raise ValueError('不支持的本地历史类型')
                    if not isinstance(values['payload'],dict) or not isinstance(values['result'],dict):raise ValueError('本地历史参数或回执无效')
                    if values['action']=='grant_mile':
                        _mile_amount(values['payload'])
                    values['result']=copy.deepcopy(values['result'])
                    if 'batchId' in values['result']:values['result']['batchId']=batches.get(values['result']['batchId'],values['result']['batchId'])
                instance=model(**values);db.session.add(instance);db.session.flush()
                if model is LocalTicket:batches[original_id]=instance.id

    def import_snapshot(self,value,alias=None):
        path=local_file(value)
        payload,fingerprint=_snapshot(path)
        datasets=payload['datasets'];source_id=payload['sourceUserId']
        with self.context():
            now=int(time.time())
            p=ArchiveProfile.query.filter_by(fingerprint=fingerprint).first()
            if p:return self._label(p)
            p=ArchiveProfile(alias=(alias or payload.get('name') or 'JSON存档')[:40],origin='snapshot',sourcePath=str(path),sourceUser=source_id,fingerprint=fingerprint,createdAt=now,updatedAt=now)
            db.session.add(p);db.session.flush();p.uid=-p.id;self._restore_local(p,payload.get('local',{}),source_id,now);self._replace(p,datasets,source_id,now);db.session.commit();return self._label(p)

    def refresh(self,profile_id):
        with self.context():
            p=self._profile(profile_id);path=p.sourcePath;source_id=p.sourceUser;origin=p.origin
        if origin=='legacy':
            _,source,tables=readonly_database(path)
            try:datasets=self._rows_from_legacy(source,tables,source_id)
            finally:source.close()
        elif origin=='snapshot':
            payload,_=_snapshot(local_file(path))
            if payload['sourceUserId']!=source_id:raise ValueError('来源快照的账号或格式发生变化')
            datasets=payload.get('datasets')
        else:raise ValueError('这个本地空白档案没有同步来源，请使用导入功能')
        with self.context():
            p=self._profile(profile_id);self._replace(p,datasets,source_id,int(time.time()));db.session.commit();return self._label(p)

    def export_snapshot(self,profile_id,value):
        path=Path(value).resolve()
        if path==self.path or path.exists():raise ValueError('请选择一个尚不存在的新文件，避免覆盖存档')
        with self.context():
            p=self._profile(profile_id);datasets={}
            private={'accessCode','lastClientId','lastAllNetId','lastPlaceId','lastRegionId','friendCode'}
            for key,model in MODELS.items():
                datasets[key]=[{c.name:getattr(row,c.name) for c in model.__table__.columns if c.name not in {'id'}|private} for row in model.query.filter_by(userId=p.uid).all()]
            local={model.__tablename__:[{c.name:getattr(row,c.name) for c in model.__table__.columns} for row in model.query.filter_by(userId=p.uid).all()] for model in (LocalTicket,LocalSongUnlock,LocalOperation)}
            _mile_baseline(datasets['items'],(op['payload'] for op in local['localOperation'] if op['action']=='grant_mile'))
            payload=dict(format='ScoreDesk.archive-snapshot/1',name=p.alias,sourceUserId=p.uid,datasets=datasets,local=local,localOnly=True)
            encoded=json.dumps(payload,ensure_ascii=False,indent=2).encode('utf-8')
            if len(encoded)>64*1024*1024:
                raise ValueError('导出快照超过 64 MiB 上限，无法重新导入')
            _atomic_write(path,encoded)
            return dict(path=str(path),records=sum(len(v) for v in datasets.values()))

    def close(self):
        with self.lock,self.app.app_context():
            if self._closed:return
            self._closed=True
            db.session.remove();db.engine.dispose()
