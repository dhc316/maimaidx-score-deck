"""Own bridge binary only: prebuilt releases, safe temporary compilation for source."""
import hashlib,json,os,shutil,subprocess,sys,tempfile
from pathlib import Path
from official_allnet import ROOT

def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def bundled_bridge(required=None):
    required=bool(getattr(sys,'frozen',False)) if required is None else required
    folder=ROOT.parent/'bridge';program=folder/'PlayerQrBridge.exe';manifest=folder/'manifest.json'
    if not program.exists() and not manifest.exists():
        if required:raise ValueError('缺少预编译扫码桥接组件，请完整解压新版软件；未发送玩家验证请求')
        return None
    try:
        meta=json.loads(manifest.read_text(encoding='utf8'))
        if not isinstance(meta,dict) or meta.get('source_sha256')!=digest(ROOT/'PlayerQrBridge.cs') or meta.get('executable_sha256')!=digest(program) or meta.get('architecture')!='x64':raise ValueError('组件哈希不匹配')
    except (OSError,ValueError) as error:raise ValueError('扫码桥接组件不完整或与源码不匹配，请重新构建或解压新版软件') from error
    return program

def probe_bridge(program):
    p=subprocess.run([str(program),'--validate-input'],cwd=program.parent,input=json.dumps({'qr':'SGWCMAID'+'0'*40}),capture_output=True,encoding='utf8',errors='replace',timeout=15,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if p.returncode:
        raise ValueError('桥接程序离线启动失败，退出码 0x%08X' % (p.returncode & 0xffffffff))
    try:data=json.loads(p.stdout)
    except ValueError:raise ValueError('桥接程序未返回有效的离线自检结果') from None
    if not isinstance(data,dict) or data.get('ok') is not True or data.get('format_only') is not True or data.get('network_attempted') is not False or data.get('authentication_verified') is not False:raise ValueError('桥接程序离线启动检查未通过')
    return data

def compile_bridge(source,destination):
    """Never ask csc.exe to create its output directly in the installation folder."""
    compiler=Path(os.environ.get('WINDIR',r'C:\Windows'))/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    if not compiler.is_file():raise ValueError('源码运行需要.NET Framework 4.x编译器；发行版请使用完整预编译包')
    with tempfile.TemporaryDirectory(prefix='scoredesk-bridge-') as temp:
        work=Path(temp);output=work/'PlayerQrBridge.exe'
        cmd=[str(compiler),'/nologo','/utf8output','/platform:x64','/r:System.Web.Extensions.dll','/out:'+str(output),str(source)]
        p=subprocess.run(cmd,cwd=work,capture_output=True,encoding='utf8',errors='replace',timeout=45,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if p.returncode or not output.is_file():raise ValueError('桥接组件临时构建失败，未发送玩家验证请求：'+(p.stdout+p.stderr).strip()[:1200])
        probe_bridge(output);destination.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(output,destination)
        return dict(command=cmd,exit_code=p.returncode,stdout=p.stdout,stderr=p.stderr,temporary_output=True,network_requested=False)

def prepare_executable():
    stage=ROOT/'stage';stage.mkdir(parents=True,exist_ok=True);source=ROOT/'PlayerQrBridge.cs';program=stage/'PlayerQrBridge.exe';stamp=stage/'PlayerQrBridge.source-sha256';source_hash=digest(source)
    packaged=bundled_bridge()
    if packaged is not None:
        if program.is_file() and stamp.is_file() and stamp.read_text(encoding='ascii')==source_hash and digest(program)==digest(packaged):return program
        shutil.copy2(packaged,program)
        stamp.write_text(source_hash,encoding='ascii')
        return program

    if program.is_file() and stamp.is_file():
        try:
            meta=json.loads(stamp.read_text(encoding='ascii'))
            if (isinstance(meta,dict) and meta.get('source_sha256')==source_hash
                    and meta.get('exe_sha256')==digest(program)):
                return program
        except (OSError,ValueError,RecursionError):
            pass  # Legacy or unreadable cache entries must be rebuilt.
    compile_bridge(source,program)
    stamp.write_text(json.dumps({'source_sha256':source_hash,'exe_sha256':digest(program)}),encoding='ascii')
    return program
