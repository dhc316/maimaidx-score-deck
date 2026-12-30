"""Local aliases and cabinet settings; QR/server identity remains authoritative."""
import copy,json,re,uuid
from pathlib import Path
import runtime as rt

def clean_name(value):
    value=str(value).strip()
    if not value or len(value)>40 or any(ord(c)<32 for c in value):raise ValueError('名称需为1～40字，不能含控制字符')
    return value

class ProfileRegistry:
    def __init__(self):
        self.path=rt.DATA/'profiles.json'
        if not self.path.exists():
            rt.atomic_json(self.path,dict(machines=[],accounts=[],active_machine=None,active_account=None))
        self.reload();self.apply_machine()
    def reload(self):self.data=json.loads(self.path.read_text(encoding='utf8'))
    def active_machine(self):return next((x for x in self.data['machines'] if x['id']==self.data['active_machine']),{})
    def active_account(self):return next((x for x in self.data['accounts'] if x['id']==self.data['active_account']),{})
    def apply_machine(self):
        p=self.active_machine()
        if not p:return
        path=rt.ENGINE/'private/config/cabinet_profiles.json';d=dict(profiles=[])
        internal=dict(profile_id='cabinet-2',keychip=p['keychip'],tenpoName=p.get('expected_store',''),tenpoProvince=p.get('province',''),localAlias=p['name'])
        d['profiles']=[x for x in d['profiles'] if x['profile_id']!='cabinet-2']+[internal];rt.atomic_json(path,d)
    def save_machine(self,name,keychip,expected_store='',province='',profile_id=None):
        from official_allnet import client_id
        name=clean_name(name);keychip=str(keychip).strip().upper();client_id(keychip)
        if len(expected_store)>100 or len(province)>40:raise ValueError('门店/省份字段过长')
        profile_id=profile_id or uuid.uuid4().hex
        old=next((x for x in self.data['machines'] if x['id']==profile_id),{})
        row=dict(id=profile_id,name=name,keychip=keychip,expected_store=expected_store.strip(),province=province.strip(),runtime_base_count=old.get('runtime_base_count',0) if old.get('keychip')==keychip else 0)
        self.data['machines']=[x for x in self.data['machines'] if x['id']!=profile_id]+[row];self.data['active_machine']=profile_id;rt.atomic_json(self.path,self.data);self.apply_machine();return row
    def save_account(self,name,profile_id=None):
        name=clean_name(name);profile_id=profile_id or uuid.uuid4().hex
        old=next((x for x in self.data['accounts'] if x['id']==profile_id),{})
        row=dict(old,id=profile_id,name=name)
        self.data['accounts']=[x for x in self.data['accounts'] if x['id']!=profile_id]+[row];self.data['active_account']=profile_id;rt.atomic_json(self.path,self.data);return row
    def activate(self,kind,profile_id):
        if not any(x['id']==profile_id for x in self.data[kind+'s']):raise ValueError('配置不存在')
        self.data['active_'+kind]=profile_id;rt.atomic_json(self.path,self.data)
        if kind=='machine':self.apply_machine()
    def binding(self,account=None):
        account=account or self.active_account();ref=account.get('binding')
        if not ref:return None
        from player_authorization import protect
        path=rt.DATA/'account-bindings'/(account['id']+'.dpapi')
        if not path.is_file():raise ValueError('账号身份绑定文件缺失')
        d=json.loads(protect(path.read_bytes(),decrypt=True));uid=d.get('user_id')
        if type(uid) is not int or uid<=0:raise ValueError('身份绑定格式异常')
        return d
    def increment_machine_count(self,profile_id,delta=1):
        if type(delta) is not int or delta<=0:raise ValueError('计数增量需为正整数')
        for row in self.data['machines']:
            if row['id']==profile_id:
                row['runtime_base_count']=max(0,int(row.get('runtime_base_count',0)))+delta
                rt.atomic_json(self.path,self.data)
                return row['runtime_base_count']
        return None
    def bind(self,account_id,user_id,official_name):
        from player_authorization import protect
        account=next(x for x in self.data['accounts'] if x['id']==account_id);old=self.binding(account)
        if old and old['user_id']!=user_id:raise ValueError('扫码身份与所选账号绑定不一致')
        if type(user_id) is not int or user_id<=0:raise ValueError('服务端玩家ID无效')
        clean_official=str(official_name or '').strip()
        if old:
            if not clean_official or clean_official==str(old.get('official_name') or ''):return
        p=rt.DATA/'account-bindings'/(account_id+'.dpapi');p.parent.mkdir(parents=True,exist_ok=True)
        record=dict(user_id=user_id,official_name=clean_official or (old.get('official_name','') if old else ''),source='Normal UserLogin + UID-verified profile')
        p.write_bytes(protect(json.dumps(record,ensure_ascii=False).encode('utf8')))
        if account.get('binding')!='local':
            account['binding']='local';rt.atomic_json(self.path,self.data)
    def selected(self):
        account=copy.deepcopy(self.active_account());binding=self.binding(account)
        if not account or not self.active_machine():raise ValueError('请先在设备与设置中添加机台和账号备注')
        return dict(machine=copy.deepcopy(self.active_machine()),account=account,expected_user_id=binding['user_id'] if binding else None,account_mask='…'+str(binding['user_id'])[-4:] if binding else '首次扫码绑定')
