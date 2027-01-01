"""Local aliases and cabinet settings; QR/server identity remains authoritative."""
import copy,json,re,threading,uuid
from functools import wraps
from pathlib import Path
import runtime as rt

_lock = threading.RLock()

def _profile_id(value):
    if not isinstance(value,str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}',value):
        raise ValueError('配置编号无效')
    return value

def _update(fn):
    """Serialize read-modify-write across registry instances in this process."""
    @wraps(fn)
    def update(self,*args,**kwargs):
        with _lock:
            self.reload()
            try:
                return fn(self,*args,**kwargs)
            except Exception:
                self.reload()
                raise
    return update

def clean_name(value):
    if not isinstance(value,str):raise ValueError('名称必须是文本')
    value=value.strip()
    if not value or len(value)>40 or any(ord(c)<32 for c in value):raise ValueError('名称需为1～40字，不能含控制字符')
    return value

class ProfileRegistry:
    def __init__(self):
        self.path=rt.DATA/'profiles.json'
        with _lock:
            if not self.path.exists():
                rt.atomic_json(self.path,dict(machines=[],accounts=[],active_machine=None,active_account=None))
            self.reload();self.apply_machine()
    def reload(self):
        with _lock:
            data=json.loads(self.path.read_text(encoding='utf-8-sig'))
            for kind in ('machine','account'):
                if not isinstance(data,dict) or not isinstance(data.get(kind+'s'),list) or 'active_'+kind not in data:
                    raise ValueError('配置文件结构无效')
                ids=set()
                for row in data[kind+'s']:
                    if not isinstance(row,dict):raise ValueError('配置记录无效')
                    identity=_profile_id(row.get('id'))
                    clean_name(row.get('name'))
                    if identity.casefold() in ids:raise ValueError('配置编号重复')
                    ids.add(identity.casefold())
                    if kind=='account' and 'binding' in row and row['binding']!='local':
                        raise ValueError('账号绑定标记无效')
                    if kind=='machine':
                        from official_allnet import client_id
                        if not isinstance(row.get('keychip'),str):raise ValueError('机台编号无效')
                        client_id(row['keychip'])
                        count=row.get('runtime_base_count',0)
                        if type(count) is not int or count<0:raise ValueError('机台计数无效')
                selected=data['active_'+kind]
                if selected is not None and not any(r['id']==selected for r in data[kind+'s']):
                    raise ValueError('选中的配置不存在')
            self.data=data
    def active_machine(self):
        with _lock:return next((x for x in self.data['machines'] if x['id']==self.data['active_machine']),{})
    def active_account(self):
        with _lock:return next((x for x in self.data['accounts'] if x['id']==self.data['active_account']),{})
    @property
    def _cabinet_path(self):
        return rt.ENGINE/'private/config/cabinet_profiles.json'
    def apply_machine(self):
        with _lock:
            p=self.active_machine()
            if p:self._write_cabinet(p)
    def _write_cabinet(self,p):
        path=self._cabinet_path
        try:
            data=json.loads(path.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            data=dict(profiles=[])
        if not isinstance(data,dict) or not isinstance(data.get('profiles'),list) or not all(isinstance(x,dict) for x in data['profiles']):
            raise ValueError('机台配置文件结构无效')
        data['profiles']=[x for x in data['profiles'] if x.get('profile_id')!='cabinet-2']
        if p is not None:
            data['profiles'].append(dict(profile_id='cabinet-2',keychip=p['keychip'],tenpoName=p.get('expected_store',''),tenpoProvince=p.get('province',''),localAlias=p['name']))
        rt.atomic_json(path,data)
    def _commit_machine(self,profile_id):
        # _update holds the lock and reloads the registry on either failure.
        path=self._cabinet_path
        try:previous=path.read_bytes()
        except FileNotFoundError:previous=None
        self.data['active_machine']=profile_id
        if profile_id is not None:self.apply_machine()
        elif not self.data['machines']:self._write_cabinet(None)
        try:
            rt.atomic_json(self.path,self.data)
        except Exception:
            if previous is None:path.unlink(missing_ok=True)
            else:rt.atomic_bytes(path,previous)
            raise
    @_update
    def save_machine(self,name,keychip,expected_store='',province='',profile_id=None):
        from official_allnet import client_id
        name=clean_name(name);keychip=str(keychip).strip().upper();machine_id=client_id(keychip)
        if len(expected_store)>100 or len(province)>40:raise ValueError('门店/省份字段过长')
        profile_id=_profile_id(uuid.uuid4().hex if profile_id is None else profile_id)
        count=0
        for existing in self.data['machines']:
            same_machine=client_id(existing['keychip'])==machine_id
            if existing['id']==profile_id:
                if existing['keychip'].strip().upper()==keychip:
                    count=existing.get('runtime_base_count',0)
            elif existing['id'].casefold()==profile_id.casefold():
                raise ValueError('配置编号重复')
            elif same_machine:
                raise ValueError('机台编号重复')
        row=dict(id=profile_id,name=name,keychip=keychip,expected_store=expected_store.strip(),province=province.strip(),runtime_base_count=count)
        self.data['machines']=[x for x in self.data['machines'] if x['id']!=profile_id]+[row]
        self._commit_machine(profile_id)
        return row
    def _remove_profile(self,kind,profile_id):
        try:_profile_id(profile_id)
        except ValueError:raise ValueError('配置不存在') from None
        rows=self.data[kind+'s']
        for i,row in enumerate(rows):
            if row['id']==profile_id:
                rows.pop(i)
                if self.data['active_'+kind]==profile_id:
                    self.data['active_'+kind]=rows[0]['id'] if rows else None
                return
        raise ValueError('配置不存在')
    @_update
    def delete_machine(self,profile_id):
        self._remove_profile('machine',profile_id)
        self._commit_machine(self.data['active_machine'])
        return True
    @_update
    def delete_account(self,profile_id):
        self._remove_profile('account',profile_id)
        rt.atomic_json(self.path,self.data)
        (rt.DATA/'account-bindings'/(profile_id+'.dpapi')).unlink(missing_ok=True)
        return True
    @_update
    def save_account(self,name,profile_id=None):
        name=clean_name(name);profile_id=_profile_id(profile_id or uuid.uuid4().hex)
        if any(x['id']!=profile_id and x['id'].casefold()==profile_id.casefold() for x in self.data['accounts']):
            raise ValueError('配置编号重复')
        old=next((x for x in self.data['accounts'] if x['id']==profile_id),{})
        row=dict(old,id=profile_id,name=name)
        self.data['accounts']=[x for x in self.data['accounts'] if x['id']!=profile_id]+[row];self.data['active_account']=profile_id;rt.atomic_json(self.path,self.data);return row
    @_update
    def activate(self,kind,profile_id):
        if kind not in ('machine','account'):raise ValueError('配置类型无效')
        if not any(x['id']==profile_id for x in self.data[kind+'s']):raise ValueError('配置不存在')
        if kind=='machine':return self._commit_machine(profile_id)
        self.data['active_account']=profile_id
        rt.atomic_json(self.path,self.data)
    def binding(self,account=None):
        account=account or self.active_account();ref=account.get('binding')
        if not account:return None
        from player_authorization import protect
        path=rt.DATA/'account-bindings'/(_profile_id(account['id'])+'.dpapi')
        # A crash after the protected write but before the registry update
        # must not permit a second identity to replace the first.
        if not ref and not path.exists():return None
        if not path.is_file():raise ValueError('账号身份绑定文件缺失')
        d=json.loads(protect(path.read_bytes(),decrypt=True));uid=d.get('user_id') if isinstance(d,dict) else None
        if type(uid) is not int or uid<=0:raise ValueError('身份绑定格式异常')
        return d
    @_update
    def increment_machine_count(self,profile_id,delta=1):
        if type(delta) is not int or delta<=0:raise ValueError('计数增量需为正整数')
        for row in self.data['machines']:
            if row['id']==profile_id:
                row['runtime_base_count']=max(0,int(row.get('runtime_base_count',0)))+delta
                rt.atomic_json(self.path,self.data)
                return row['runtime_base_count']
        return None
    @_update
    def bind(self,account_id,user_id,official_name):
        from player_authorization import protect
        account=next((x for x in self.data['accounts'] if x['id']==account_id),None)
        if account is None:raise ValueError('账号配置不存在')
        old=self.binding(account)
        if old and old['user_id']!=user_id:raise ValueError('扫码身份与所选账号绑定不一致')
        if type(user_id) is not int or user_id<=0:raise ValueError('服务端玩家ID无效')
        clean_official=str(official_name or '').strip()
        if old and account.get('binding')=='local':
            if not clean_official or clean_official==str(old.get('official_name') or ''):return
        p=rt.DATA/'account-bindings'/(account_id+'.dpapi');p.parent.mkdir(parents=True,exist_ok=True)
        record=dict(user_id=user_id,official_name=clean_official or (old.get('official_name','') if old else ''),source='Normal UserLogin + UID-verified profile')
        rt.atomic_bytes(p,protect(json.dumps(record,ensure_ascii=False).encode('utf8')))
        if account.get('binding')!='local':
            account['binding']='local';rt.atomic_json(self.path,self.data)
    def selected(self):
        with _lock:
            self.reload()
            account=copy.deepcopy(self.active_account());binding=self.binding(account)
            machine=copy.deepcopy(self.active_machine())
            if not account or not machine:raise ValueError('请先在设备与设置中添加机台和账号备注')
            return dict(machine=machine,account=account,expected_user_id=binding['user_id'] if binding else None,account_mask='…'+str(binding['user_id'])[-4:] if binding else '首次扫码绑定')
