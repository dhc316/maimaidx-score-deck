import json,os,sys
from functools import wraps
from pathlib import Path

def find_home():
    anchor=Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parents[1]
    for p in [anchor,*list(anchor.parents)[:4]]:
        if ((p/'studio.json').is_file() or (p/'release.json').is_file()) and (p/'engine').is_dir():return p
    raise RuntimeError('未找到发行目录，请保留软件完整目录，不要只移动exe。')

HOME=find_home();ENGINE=HOME/'engine/SDGB-official-integration';CORE=HOME/'engine/SDGB-normal-play-adapter';DATA=HOME/'data';BUNDLED_DEPS=HOME/'sdgb-deps'
def is_valid_package(path):
    if not path:return False
    p=Path(path)
    return (p/'config_common.json').is_file() and (p/'Sinmai_Data/Managed/Assembly-CSharp.dll').is_file()

def configure():
    release=json.loads((HOME/'release.json').read_text(encoding='utf-8-sig'))
    defaults=dict(product=release['product'],version=release['version'],program_folder=release['program_folder'],game_package='',track_seconds=150,network_on_start=False,wait_mode='adaptive',round_seconds=300)
    config=dict(defaults)
    path=HOME/'studio.json'
    if path.is_file():config.update(json.loads(path.read_text(encoding='utf-8-sig')))
    if not config.get('game_package') and is_valid_package(BUNDLED_DEPS):
        config['game_package']=str(BUNDLED_DEPS.resolve())
    os.environ['SDGB_ROOT']=str(ENGINE);os.environ['SDGB_CORE']=str(CORE);os.environ['SDGB_GAME_PACKAGE']=config['game_package']
    os.environ.pop('SDGB_TRACK_SECONDS',None)
    roots=[str(ENGINE),str(CORE)]
    sys.path[:]=roots+[entry for entry in sys.path if entry not in roots]
    sys.dont_write_bytecode=True
    DATA.mkdir(exist_ok=True)
    for folder in ('private','private/config','private/custom-cases','evidence','stage'):(ENGINE/folder).mkdir(parents=True,exist_ok=True)
    return config

CONFIG=configure()
from atomic_storage import atomic_bytes

def atomic_json(path,value):
    atomic_bytes(path,json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False).encode('utf-8'))

def synchronized(method):
    @wraps(method)
    def guarded(self,*args,**kwargs):
        with self._state_lock:
            return method(self,*args,**kwargs)
    return guarded

