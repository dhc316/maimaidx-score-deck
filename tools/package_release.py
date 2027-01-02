"""Build a portable clean release from an explicit allowlist, not local state."""
import hashlib,json,shutil,tempfile,zipfile
from pathlib import Path
HOME=Path(__file__).resolve().parents[1]
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    meta=json.loads((HOME/'release.json').read_text(encoding='utf8'))
    version=meta['version'];runtime_name=meta['program_folder']
    if not runtime_name or runtime_name in ('.','..') or any(c in runtime_name for c in '/\\:'):raise ValueError('Invalid build runtime folder')
    runtime=HOME/'程序'/runtime_name
    runtime_items=('maimai-cn-dhcToolkit.exe','SDGBEngine.exe','_internal')
    for name in runtime_items:
        if not (runtime/name).exists():raise FileNotFoundError('Build first: '+name)
    build=HOME/'build';build.mkdir(exist_ok=True);outdir=HOME/'dist';outdir.mkdir(exist_ok=True)
    name='maimai-cn-dhcToolkit-'+version;output=outdir/(name+'-windows-x64.zip')
    if output.exists():raise FileExistsError('Refusing to overwrite release: '+str(output))
    with tempfile.TemporaryDirectory(prefix='public-release-',dir=build) as tmp:
        root=Path(tmp)/name;root.mkdir()
        for rel in ('README.md','SECURITY.md','所需SDGB文件说明.md','release.json','启动软件.cmd','sdgb-deps/请将SDGB依赖文件放到这里.txt','assets/scoredesk.ico','assets/scoredesk.png','docs/详细使用说明.md','docs/客户端兼容性.md','docs/后续计划.md','docs/DEPENDENCIES.json','engine/SDGB-official-integration/music-catalog.json','engine/SDGB-official-integration/PlayerQrBridge.cs','engine/SDGB-normal-play-adapter/native-tables.json','engine/SDGB-normal-play-adapter/user-playlog-schema.json','engine/bridge/PlayerQrBridge.exe','engine/bridge/manifest.json','engine/tools/InspectGameIL.exe','engine/tools/Mono.Cecil.dll'):
            target=root/rel;target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(HOME/rel,target)
        for folder in ('engine/SDGB-official-integration','engine/SDGB-normal-play-adapter'):
            for source in (HOME/folder).glob('*.py'):shutil.copyfile(source,root/folder/source.name)
        shutil.copytree(HOME/'licenses',root/'licenses')
        for item in runtime_items:
            source=runtime/item
            if source.is_dir():shutil.copytree(source,root/source.name)
            else:shutil.copyfile(source,root/source.name)
        meta['program_folder']='.';(root/'release.json').write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf8')
        cmd=root/'启动软件.cmd';cmd.write_bytes(cmd.read_text(encoding='utf8').replace('\r\n','\n').replace('\n','\r\n').encode('utf8'))
        files=sorted(p for p in root.rglob('*') if p.is_file())
        for path in files:
            parts=path.relative_to(root).parts
            if parts[0] in ('data','build','private-backups') or ('_internal' not in parts and any(p in parts for p in ('private','evidence','stage','__pycache__'))):raise ValueError('Private directory in release: '+str(path.relative_to(root)))
            if path.name in ('studio.json','profiles.json') or path.suffix in ('.dpapi','.db','.sqlite3','.reserved','.log'):raise ValueError('Private file in release: '+path.name)
        manifest={p.relative_to(root).as_posix():sha(p) for p in files}
        (root/'SHA256SUMS.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),encoding='utf8')
        files=sorted(p for p in root.rglob('*') if p.is_file());all_hashes={p.relative_to(root).as_posix():sha(p) for p in files}
        temp=output.with_suffix('.zip.tmp')
        with zipfile.ZipFile(temp,'x',zipfile.ZIP_DEFLATED,compresslevel=6) as z:
            for p in files:z.write(p,name+'/'+p.relative_to(root).as_posix())
        with zipfile.ZipFile(temp) as z:
            assert z.testzip() is None and len(z.namelist())==len(files)
            for rel,digest in all_hashes.items():assert hashlib.sha256(z.read(name+'/'+rel)).hexdigest()==digest,rel
        temp.rename(output)
    digest=sha(output)
    result=dict(version=version,archive=str(output),sha256=digest,bytes=output.stat().st_size,files=len(files),all_members_verified=True,configuration_included=False,game_client_included=False,network_requested=False)
    (build/'package-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(result,ensure_ascii=False,indent=2));return 0
if __name__=='__main__':raise SystemExit(main())
