import os,sys,traceback
from pathlib import Path
sys.dont_write_bytecode=True
sys.path.insert(0,str(Path(__file__).resolve().parent))
import runtime as rt
IS_ENGINE_CLI='--engine-cli' in sys.argv or '--recognize-score' in sys.argv

def main():
    if '--recognize-score' in sys.argv:
        import json
        from score_image import recognize
        source=sys.argv[sys.argv.index('--recognize-score')+1]
        catalog=json.loads((rt.ENGINE/'music-catalog.json').read_text(encoding='utf8'))
        result=recognize(source,catalog)
        if '--output' in sys.argv:
            rt.atomic_json(Path(sys.argv[sys.argv.index('--output')+1]),result)
        else:print(json.dumps(result,ensure_ascii=False))
        return
    if '--factory-test' in sys.argv:
        from factory_smoke import block_network
        block_network()
    if '--engine-cli' in sys.argv:
        import runpy
        args=sys.argv[sys.argv.index('--engine-cli')+1:]
        if not args:raise ValueError('Missing engine command')
        script=Path(args[0]);script=script if script.is_absolute() else rt.ENGINE/script
        if script.resolve().parent!=rt.ENGINE.resolve() or script.name not in ['live_healthcheck.py','official_allnet.py','official_game_readonly.py','engine_localcheck.py']:raise ValueError('Engine CLI not allowed')
        sys.argv=[str(script),*args[1:]];runpy.run_path(str(script),run_name='__main__');return
    if Path(sys.executable).stem=='SDGBEngine' and '--factory-test' not in sys.argv:print('Internal engine helper. Open maimai-cn-dhcToolkit.exe instead.');return
    from ui import DeskApp
    if '--smoke-test' not in sys.argv and '--factory-test' not in sys.argv:
        import ctypes,hashlib
        kernel=ctypes.WinDLL('kernel32',use_last_error=True);kernel.CreateMutexW.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_wchar_p];kernel.CreateMutexW.restype=ctypes.c_void_p
        handle=kernel.CreateMutexW(None,False,'Local\\SDGBScoreDesk-'+hashlib.sha256(str(rt.HOME).encode()).hexdigest()[:16])
        if ctypes.get_last_error()==183:
            ctypes.windll.user32.MessageBoxW(0,'软件已经运行，请切换到已有的 maimai-cn-dhcToolkit 窗口。','maimai-cn-dhcToolkit',64);return
    app=DeskApp(demo='--demo' in sys.argv or '--factory-test' in sys.argv)
    if '--factory-test' in sys.argv and '--capture-ui' not in sys.argv:app.withdraw()
    try:app.iconbitmap(str(rt.HOME/'assets/scoredesk.ico'))
    except Exception:pass
    if '--smoke-test' in sys.argv or '--factory-test' in sys.argv:
        from factory_smoke import run_smoke
        app.after(600,lambda:run_smoke(app))
    app.mainloop()
    if getattr(app,'smoke_failed',False):raise SystemExit(1)

if __name__=='__main__':
    try:main()
    except Exception:
        if IS_ENGINE_CLI or '--smoke-test' in sys.argv or '--factory-test' in sys.argv:
            import json
            text=traceback.format_exc();path=rt.DATA/'logs/engine-error.log';path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text,encoding='utf-8')
            if sys.stderr is not None:
                if hasattr(sys.stderr,'reconfigure'):sys.stderr.reconfigure(encoding='utf-8')
                print(text,file=sys.stderr)
            if sys.stdout is not None:
                if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
                print(json.dumps(dict(ok=False,error='引擎检查失败，详见engine-error.log',log=str(path)),ensure_ascii=False))
            raise SystemExit(2)
        path=rt.DATA/'logs/startup-error.log';path.parent.mkdir(parents=True,exist_ok=True);path.write_text(traceback.format_exc(),encoding='utf-8')
        if not getattr(sys,'frozen',False):raise
        import ctypes
        ctypes.windll.user32.MessageBoxW(0,'启动失败，请查看：\n'+str(path),'maimai-cn-dhcToolkit',16)
