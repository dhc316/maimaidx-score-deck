"""Precompile our own bridge; never bundle the game's communication DLLs."""
import hashlib,json,os,sys
from pathlib import Path
HOME=Path(__file__).resolve().parents[1]
def main():
    root=HOME/'engine/SDGB-official-integration';os.environ['SDGB_ROOT']=str(root);sys.path.insert(0,str(root))
    from bridge_assets import compile_bridge,probe_bridge,digest
    folder=HOME/'engine/bridge';folder.mkdir(parents=True,exist_ok=True);program=folder/'PlayerQrBridge.exe'
    log=compile_bridge(root/'PlayerQrBridge.cs',program);probe_bridge(program)
    manifest=dict(source_sha256=digest(root/'PlayerQrBridge.cs'),executable_sha256=digest(program),architecture='x64')
    (folder/'manifest.json').write_text(json.dumps(manifest,indent=2),encoding='utf8');(HOME/'build').mkdir(exist_ok=True)
    (HOME/'build/bridge-build-result.json').write_text(json.dumps(dict(log,**manifest),ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(dict(bridge_build_passed=True,**manifest)));return 0
if __name__=='__main__':raise SystemExit(main())
