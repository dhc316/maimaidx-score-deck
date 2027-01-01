"""Shared result badge rules. Pure, all-song logic, no network or account access."""
import re
COMBO_LABELS={0:'无',1:'FC',2:'FC+',3:'AP',4:'AP+'}
SYNC_LABELS={0:'无',1:'FS',2:'FS+',3:'FS DX',4:'FS DX+',5:'SYNC'}
SYNC_CHOICES=('无','SYNC','FS','FS+','FS DX','FS DX+')
# DB.PlaySyncflagIDEnum.GetPoint / .cctor, extracted from the installed client.
SYNC_POINTS={0:0,1:2,2:5,3:10,4:12,5:1}
def sync_code(value):
    if type(value) is int and value in SYNC_LABELS:return value
    if isinstance(value,str):
        key=re.sub(r'\s+','',value).upper();names={re.sub(r'\s+','',v).upper():k for k,v in SYNC_LABELS.items()};names.update({'NONE':0,'':0})
        if key in names:return names[key]
        if key.isascii() and key.isdigit() and int(key) in SYNC_LABELS:return int(key)
    raise ValueError('同步徽章请选择无、SYNC、FS、FS+、FS DX或FS DX+')
def _integer(value,title,default):
    if value is None or value=='':value=default
    if isinstance(value,bool) or not re.fullmatch(r'\d+',str(value).strip()):raise ValueError(title+'需为非负整数')
    out=int(value)
    if out>2147483647:raise ValueError(title+'超出范围')
    return out
def sync_details(source):
    status=sync_code(source.get('sync_status',0));players=_integer(source.get('player_num'), '联机人数',2 if status else 1);maximum=_integer(source.get('max_sync'),'最大同步数',0);total=_integer(source.get('total_sync'),'同步总数',0)
    if not 1<=players<=4:raise ValueError('联机人数请选择1～4')
    if maximum>total:raise ValueError('最大同步数不能超过同步总数')
    if status and (players<2 or total<=0):raise ValueError('选择同步徽章后，请填写至少2人及大于0的同步总数')
    if players==1 and (status or maximum or total):raise ValueError('单人局的同步徽章和同步数应为无/0')
    return dict(sync_status=status,player_num=players,max_sync=maximum,total_sync=total)
def best_sync(previous,current):
    previous=sync_code(previous);current=sync_code(current)
    return current if SYNC_POINTS[current]>SYNC_POINTS[previous] else previous
def validate_sync_combo(combo,status):
    # Native GamePlayManager.SetSyncResult: required OWN badge; the partner's
    # badge/difficulty remains user-provided context, never inferred here.
    minimum={1:1,2:1,3:2,4:3}.get(sync_code(status),0)
    if combo is not None and combo<minimum:raise ValueError('%s至少需要本局%s；请核对判定或同步选择'%(SYNC_LABELS[sync_code(status)],COMBO_LABELS[minimum]))
def combo_status(spec):
    totals=[sum(v[i] for v in spec['photo'].values()) for i in range(5)];notes=spec['notes']
    if notes<=0 or totals[4]:return 0
    perfect=totals[0]+totals[1]==notes
    if perfect and (spec['achievement']==1010000 or (not sum(spec['photo']['break']) and spec['achievement']==1000000)):return 4
    if perfect:return 3
    if sum(totals[:3])==notes:return 2
    if sum(totals[:4])==notes:return 1
    return 0
