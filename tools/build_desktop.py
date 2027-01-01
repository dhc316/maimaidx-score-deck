"""Build a real native onedir Windows executable, with explicit dynamic imports."""
import json,os,subprocess,sys
from pathlib import Path
HOME=Path(__file__).resolve().parents[1]
def main():
    (HOME/'build').mkdir(parents=True,exist_ok=True)
    subprocess.run([sys.executable,'-B','-X','utf8',str(HOME/'tools/build_bridge.py')],cwd=HOME,check=True)
    from PIL import Image,ImageDraw,ImageFont
    folder=json.loads((HOME/'release.json').read_text(encoding='utf8')).get('program_folder','maimai-cn-dhcToolkit-runtime')
    if not folder or folder in ('.','..') or any(c in folder for c in '/\\:'):raise ValueError('无效的成品目录名')
    asset=HOME/'assets';asset.mkdir(exist_ok=True);im=Image.new('RGBA',(256,256),'#15243E');d=ImageDraw.Draw(im);d.rounded_rectangle((25,25,231,231),radius=48,fill='#4565F5');d.arc((55,55,201,201),35,325,fill='white',width=13);d.ellipse((116,116,140,140),fill='white');d.rounded_rectangle((170,161,188,206),radius=7,fill='#9FE1D2');im.save(asset/'scoredesk.ico',sizes=[(16,16),(32,32),(48,48),(64,64),(128,128),(256,256)]);im.save(asset/'scoredesk.png')
    hidden=['cv2','numpy','Crypto.Cipher.AES','Crypto.Util.Padding','psutil','xml.etree.ElementTree','normal_play_three_transfer','normal_play_transfer_v4','normal_play_transfer_v41','standalone_transfer_v3','official_player_session','player_authorization','official_allnet','official_game_readonly','profile_transfer','score_transfer','score_case_preflight','final_readback','normal_play_core','three_track_core','round_core','round_transfer','profiles','music_timing','response_diagnostics','engine_command']
    spec=HOME/'build/ScoreDesk.spec'
    hidden.extend(['atomic_storage','theme','result_badges','timing_plans','markdown_view','scrolling','factory_smoke','native_context','bridge_assets','round_modes','score_image','image_import','rapidocr','onnxruntime'])
    hidden.extend(['ticket_transfer','account_item_transfer','account_tool_service','account_ui','account_smoke','archive_service','archive_ui','archive_smoke','local_archive_backend.dbmodels','local_archive_backend.cached_records','local_archive_backend.local_actions','sqlalchemy.dialects.sqlite','sqlalchemy.sql.default_comparator'])
    spec.write_text("from PyInstaller.utils.hooks import collect_all,collect_data_files,copy_metadata\ndatas,binaries,hidden=collect_all('customtkinter')\ndatas+=collect_data_files('rapidocr')+copy_metadata('rapidocr')+copy_metadata('onnxruntime')+copy_metadata('omegaconf')\na=Analysis(["+repr(str(HOME/'app/main.py'))+"],pathex="+repr([str(HOME/'app'),str(HOME/'engine/SDGB-official-integration'),str(HOME/'engine/SDGB-normal-play-adapter')])+",binaries=binaries,datas=datas,hiddenimports=hidden+"+repr(hidden)+",excludes=['matplotlib','scipy','pandas','torch','paddle','tensorflow','openvino','tensorrt','PySide6','PyQt5','PyQt6','webview','pythonnet','clr'],noarchive=False)\npyz=PYZ(a.pure)\ngui=EXE(pyz,a.scripts,[],exclude_binaries=True,name='maimai-cn-dhcToolkit',debug=False,strip=False,upx=False,console=False,icon="+repr(str(asset/'scoredesk.ico'))+")\ncli=EXE(pyz,a.scripts,[],exclude_binaries=True,name='SDGBEngine',debug=False,strip=False,upx=False,console=True,icon="+repr(str(asset/'scoredesk.ico'))+")\ncoll=COLLECT(gui,cli,a.binaries,a.datas,strip=False,upx=False,name="+repr(folder)+")\n",encoding='utf8')
    cmd=[sys.executable,'-m','PyInstaller','--noconfirm','--clean','--distpath',str(HOME/'程序'),'--workpath',str(HOME/'build/pyinstaller'),str(spec)]
    env=dict(os.environ,PYINSTALLER_CONFIG_DIR=str(HOME/'build/cache'),PYTHONIOENCODING='utf-8',PYTHONDONTWRITEBYTECODE='1')
    p=subprocess.run(cmd,cwd=HOME,env=env,capture_output=True,encoding='utf-8',errors='replace',timeout=600)
    result=dict(command=cmd,exit_code=p.returncode,stdout=p.stdout,stderr=p.stderr,game_started=False,network_requested=False)
    (HOME/'build/build-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(dict(exit_code=p.returncode,exe=str(HOME/'程序'/folder/'maimai-cn-dhcToolkit.exe'),evidence=str(HOME/'build/build-result.json')),ensure_ascii=False,indent=2));return p.returncode
if __name__=='__main__':raise SystemExit(main())
