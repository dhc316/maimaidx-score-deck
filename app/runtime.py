import json,os,sys
from pathlib import Path

def find_home():
    anchor=Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parents[1]
    for p in [anchor,*list(anchor.parents)[:4]]:
        if ((p/'studio.json').is_file() or (p/'release.json').is_file()) and (p/'engine').is_dir():return p
    raise RuntimeError('未找到发行目录，请保留软件完整目录，不要只移动exe。')

HOME=find_home();ENGINE=HOME/'engine/SDGB-official-integration';CORE=HOME/'engine/SDGB-normal-play-adapter';DATA=HOME/'data'
def configure():
    release=json.loads((HOME/'release.json').read_text(encoding='utf-8'))
    defaults=dict(product=release['product'],version=release['version'],program_folder=release['program_folder'],game_package='',track_seconds=150,network_on_start=False,wait_mode='adaptive',round_seconds=300)
    config=dict(defaults)
    path=HOME/'studio.json'
    if path.is_file():config.update(json.loads(path.read_text(encoding='utf-8')))
    os.environ['SDGB_ROOT']=str(ENGINE);os.environ['SDGB_CORE']=str(CORE);os.environ['SDGB_GAME_PACKAGE']=config['game_package']
    os.environ.pop('SDGB_TRACK_SECONDS',None)
    sys.path[:0]=[str(ENGINE),str(CORE)];sys.dont_write_bytecode=True
    DATA.mkdir(exist_ok=True)
    for folder in ('private','private/config','private/custom-cases','evidence','stage'):(ENGINE/folder).mkdir(parents=True,exist_ok=True)
    return config

CONFIG=configure()
def atomic_json(path,value):
    import uuid
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);temp=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');temp.replace(path)

