"""Fresh-install acceptance, on disposable copies only; network is disabled."""
import copy,json,socket,sys,tempfile,traceback
from pathlib import Path
from unittest.mock import patch
import runtime as rt

ATTEMPTS=[]
def block_network():
    def reject(*args,**kw):
        ATTEMPTS.append(dict(stack=traceback.format_stack(limit=8)));raise AssertionError('Factory test must remain offline')
    socket.socket.connect=reject;socket.socket.connect_ex=reject;socket.getaddrinfo=reject;socket.socket.listen=reject

def run_smoke(app):
    results={};prefix='frozen' if getattr(sys,'frozen',False) else 'source'
    try:
        s=app.service;r=s.profiles
        assert r.data==dict(machines=[],accounts=[],active_machine=None,active_account=None)
        results['zero_profiles']=True
        assert s.store.history()==[] and s.store.drafts()==[]
        results['zero_history_and_drafts']=True
        assert not s.config['game_package'] and not (rt.HOME/'studio.json').exists()
        results['no_previous_settings_or_path']=True
        assert not list(rt.HOME.rglob('*.dpapi'))
        results['no_encrypted_personal_files']=True
        assert app.page=='settings' and not app.account_name.get() and all(not x.get() for x in app.machine_fields.values())
        results['fresh_setup_ui_blank']=True
        assert all(not v.get() for v in app.fields.values()) and all(not v.get() for v in app.judges.values())
        results['blank_scores_and_judgments']=True
        assert app.help_view._textbox.tag_ranges('h1')
        results['help_rich_text']=True
        assert app.mode_selector.cget('values')==['单首','两首','标准三曲','四首'] and not hasattr(app,'repeat_button')
        assert app.image_import_button.cget('text')=='识别成绩图'
        results['formal_modes_preserved']=True
        from score_image import _engine
        assert _engine().cfg.EngineConfig.onnxruntime.use_cuda is False
        results['bundled_ocr_models_load_offline_on_cpu']=True
        assert len(s.selfcheck())>3
        with patch.object(app,'toast') as toast:app.check_connection();assert toast.called
        assert not s.busy and not ATTEMPTS,ATTEMPTS
        results['unconfigured_checks_do_not_crash_or_connect']=True
        app.update_idletasks();app.update()
        out=rt.HOME/'build';out.mkdir(exist_ok=True)
        def capture(name):
            if '--capture-ui' in sys.argv:
                # Render only this test window; never grab another foreground app.
                import ctypes
                from ctypes import wintypes
                from PIL import Image
                app.update_idletasks();user=ctypes.windll.user32;gdi=ctypes.windll.gdi32
                user.GetParent.restype=wintypes.HWND;user.GetParent.argtypes=[wintypes.HWND]
                user.GetWindowDC.restype=wintypes.HDC;user.GetWindowDC.argtypes=[wintypes.HWND]
                user.GetWindowRect.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.RECT)]
                user.PrintWindow.argtypes=[wintypes.HWND,wintypes.HDC,wintypes.UINT];user.ReleaseDC.argtypes=[wintypes.HWND,wintypes.HDC]
                gdi.CreateCompatibleDC.restype=wintypes.HDC;gdi.CreateCompatibleDC.argtypes=[wintypes.HDC]
                gdi.CreateCompatibleBitmap.restype=wintypes.HBITMAP;gdi.CreateCompatibleBitmap.argtypes=[wintypes.HDC,ctypes.c_int,ctypes.c_int]
                gdi.SelectObject.restype=wintypes.HANDLE;gdi.SelectObject.argtypes=[wintypes.HDC,wintypes.HANDLE]
                gdi.GetDIBits.argtypes=[wintypes.HDC,wintypes.HBITMAP,wintypes.UINT,wintypes.UINT,ctypes.c_void_p,ctypes.c_void_p,wintypes.UINT]
                gdi.DeleteObject.argtypes=[wintypes.HANDLE];gdi.DeleteDC.argtypes=[wintypes.HDC]
                hwnd=user.GetParent(app.winfo_id());rect=wintypes.RECT();user.GetWindowRect(hwnd,ctypes.byref(rect));w=rect.right-rect.left;h=rect.bottom-rect.top
                dc=user.GetWindowDC(hwnd);memory=gdi.CreateCompatibleDC(dc);bitmap=gdi.CreateCompatibleBitmap(dc,w,h);old=gdi.SelectObject(memory,bitmap)
                class Header(ctypes.Structure):_fields_=[('size',wintypes.DWORD),('width',wintypes.LONG),('height',wintypes.LONG),('planes',wintypes.WORD),('bits',wintypes.WORD),('compression',wintypes.DWORD),('imageSize',wintypes.DWORD),('x',wintypes.LONG),('y',wintypes.LONG),('used',wintypes.DWORD),('important',wintypes.DWORD)]
                try:
                    assert user.PrintWindow(hwnd,memory,2),'PrintWindow failed'
                    header=Header(ctypes.sizeof(Header),w,-h,1,32,0,0,0,0,0,0);raw=ctypes.create_string_buffer(w*h*4)
                    assert gdi.GetDIBits(memory,bitmap,0,h,raw,ctypes.byref(header),0)
                    Image.frombuffer('RGB',(w,h),raw,'raw','BGRX',0,1).save(out/(prefix+'-'+name+'.png'))
                finally:gdi.SelectObject(memory,old);gdi.DeleteObject(bitmap);gdi.DeleteDC(memory);user.ReleaseDC(hwnd,dc)
        capture('factory-start')
        from archive_smoke import run_archive_smoke
        results['archive_checks']=run_archive_smoke(app,capture)
        from account_smoke import run_account_smoke,run_account_configured_smoke
        results['account_tool_checks']=run_account_smoke(app,capture)
        # Local fixture is synthetic; no game, login, QR, or captured player input.
        with tempfile.TemporaryDirectory(prefix='factory-fixture-',dir=out) as tmp:
            package=Path(tmp);(package/'Sinmai_Data/Managed').mkdir(parents=True)
            (package/'config_common.json').write_text('{}');(package/'Sinmai_Data/Managed/Assembly-CSharp.dll').write_bytes(b'local-fixture-not-a-game')
            s.save_game_package(str(package));assert s.config['game_package']==str(package.resolve())
            results['resource_path_can_be_saved']=True
            with patch.object(app,'toast'):
                for k,v in dict(name='Local test cabinet',keychip='00000000000',expected_store='',province='').items():app.machine_fields[k].set(v)
                app.save_profile('machine');app.account_name.set('Local test account');app.save_profile('account')
            assert len(r.data['machines'])==len(r.data['accounts'])==1 and r.selected()['expected_user_id'] is None
            results['first_machine_and_account_can_be_added']=True
            results['account_tool_configured_checks']=run_account_configured_smoke(app,capture)
            import official_allnet,official_game_readonly,player_authorization
            alternate=package/'alternate';(alternate/'Sinmai_Data/Managed').mkdir(parents=True)
            (alternate/'config_common.json').write_text('{}');(alternate/'Sinmai_Data/Managed/Assembly-CSharp.dll').write_bytes(b'local-fixture')
            s.save_game_package(str(alternate));assert all(module.PACKAGE==alternate for module in (official_allnet,official_game_readonly,player_authorization))
            s.save_game_package(str(package));assert all(module.PACKAGE==package for module in (official_allnet,official_game_readonly,player_authorization))
            results['resource_changes_update_loaded_frozen_modules']=True
            row=next(x for x in s.catalog if x.get('levels') and int(x['music_id'])<100000 and not x.get('disable'))
            meta=row['levels'][0];notes=meta['maxNotes'];folder=package/'Sinmai_Data/StreamingAssets/A000/music'/row['dir'];folder.mkdir(parents=True)
            (folder/'Music.xml').write_text('<Music><name><id>%d</id></name></Music>'%row['music_id'])
            (folder/('%06d_%02d.ma2'%(row['music_id'],meta['level']))).write_text('T_REC_ALL\t%d\nT_REC_TAP\t%d\n'%(notes,notes))
            from service import NOTES,JUDGES
            p=dict(packet_music_id=row['music_id'],difficulty_index=meta['level'],achievement='101.0000',dx_score=notes*3,max_combo=notes,fast=0,late=0,confirmed=True,per_note_type_judges={n:{j:notes if n=='tap' and j=='critical_perfect' else 0 for j in JUDGES} for n in NOTES})
            explicit,_=s.build_case(p,persist=False)
            for row_values in p['per_note_type_judges'].values():
                for judge,value in row_values.items():
                    if value==0:row_values[judge]=''
            p.update(fast='',late='',max_sync='',total_sync='')
            untouched=copy.deepcopy(p);case,_=s.build_case(p,persist=False)
            assert p==untouched and case['per_note_type_judges']==explicit['per_note_type_judges'] and case['fast']==case['late']==0
            results['blank_counts_serialize_as_numeric_zero']=True
            app.apply_payload(p);app.update_validation()
            assert app.combo_badge_label.cget('text')=='AP+' and not s.validate(app.payload())[0]
            assert sum(v.get()=='' for v in app.judges.values())==24 and app.fields['fast'].get()==app.fields['late'].get()==''
            results['blank_ui_inputs_calculate_without_being_filled']=True
            tracks=[]
            for i in range(4):
                track=copy.deepcopy(p);track['fast']=str(i+1);tracks.append(track)
            app.apply_payload(dict(mode='four',tracks=tracks));assert len(app.slot_selector.cget('values'))==4
            app.switch_slot('第4首');assert app.fields['fast'].get()=='4'
            app.change_mode('单首');assert app.fields['fast'].get()=='1'
            app.change_mode('标准三曲');app.change_mode('四首');app.switch_slot('第4首');assert app.fields['fast'].get()=='4'
            saved=app.round_payload();assert len(saved['tracks'])==4
            app.apply_payload(saved);assert app.round_payload()['tracks']==saved['tracks']
            results['four_slot_switching_and_draft_roundtrip']=True
            from image_import import ScoreImageDialog
            from score_image import import_payload
            recognized=dict(fields=dict(achievement='101.0000',dx_score=notes*3,max_combo=notes,fast=9,late=0),per_note_type_judges=copy.deepcopy(p['per_note_type_judges']))
            chart=dict(title=row['title'],packet_music_id=row['music_id'],difficulty_index=meta['level'])
            before_slots=copy.deepcopy(app.slots);dialog=ScoreImageDialog(app);dialog.result=recognized;dialog.path='synthetic-material.png';dialog.choices={'test':chart};dialog.chart_menu.configure(values=['test']);dialog.chart_menu.set('test');dialog.apply()
            assert app.fields['fast'].get()=='9' and not app.confirm.get()
            assert app.slots[1:]==before_slots[1:]
            results['ocr_dialog_import_replaces_only_current_slot_and_unchecks_confirmation']=True
            app.show_page('help');app.update();helptext=app.help_view._textbox.get('1.0','end')
            assert '第1步：打开软件' in helptext and '第9步：查看结果和保存草稿' in helptext and '留空按0计算' in helptext
            assert not any(word in helptext for word in ('开发','修复','交接','旧版','空白不会自动当成0'))
            capture('user-guide')
            results['usage_steps_rendered_without_development_history']=True
            s.config.update(wait_mode='custom',round_seconds=137)
            for mode,count in [('single',1),('two',2),('three',3),('four',4)]:
                payload=dict(mode=mode,tracks=[copy.deepcopy(p) for _ in range(count)])
                job=s.build_round(payload,persist=False);assert len(job['cases'])==count and sum(job['timing']['track_intervals'])==137
                preview=s.local_round_preview(payload);assert preview['previous_attempts']['count']==0
                for case in job['cases']:
                    assert 'target_suffix' not in case['simulated_normal_play'] and 'screenshot_evidence' not in case
                results[mode+'_fresh_case_and_preview_without_legacy_data']=True
            from round_transfer import context_data
            ctx=context_data(job['cases'])
            assert ctx['clientId']=='' and ctx['machinePlayCount']==0 and not any(k in ctx for k in ('nativeRatingBeforeJson','nativeRatingAfterJson','serverRating','utc'))
            results['static_tables_have_no_player_baseline']=True
            s.save_settings('custom',600);assert s.config['round_seconds']==600
            s.save_settings('adaptive');assert s.config['wait_mode']=='adaptive'
            results['wait_settings_preserved']=True
        assert not ATTEMPTS
        results['zero_network_attempts']=True
        results['all_passed']=all(results.values())
    except Exception:results.update(all_passed=False,error=traceback.format_exc())
    rt.atomic_json(rt.DATA/'logs/factory-smoke.json',results)
    print(json.dumps(results,ensure_ascii=False));app.smoke_failed=not results.get('all_passed');app.destroy()
