"""Local consent UI for the user-approved single-chart best-score correction.

Raw QR/token remain in memory and in a user-scoped DPAPI protected file only.
No third-party source is executed; the existing original Chime comm library is reused.
"""
import ctypes
import hashlib
from io import BytesIO
import json
import os
import queue
import shutil
import subprocess
import threading
import uuid
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

from official_allnet import ROOT, PACKAGE, PROFILE_FILE, CHINA, sha, client_id

DEPENDENCIES = {
    'ChimeLib.NET.dll': ('Sinmai_Data/Managed/ChimeLib.NET.dll', '12c4bb0515dedc1678d189ffbb47bb6247c0c56b9235b0c6e9da0bd8f79b865d'),
    'chimelib_dll.dll': ('Sinmai_Data/Plugins/chimelib_dll.dll', '48b91e2e794e6c6725fcc011040f703db60727f068bbbbdfaa3f145fc371697e'),
}


class Blob(ctypes.Structure):
    _fields_ = [('size', wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def protect(data, decrypt=False):
    if os.name != 'nt':
        raise OSError('This authorization store requires Windows user-scoped DPAPI')
    array = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source, target = Blob(len(data), array), Blob()
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if decrypt:
        call = crypt.CryptUnprotectData
        call.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    else:
        call = crypt.CryptProtectData
        call.argtypes = [ctypes.POINTER(Blob), wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    call.restype = wintypes.BOOL
    description = None if decrypt else 'SDGB player QR authorization'
    if not call(ctypes.byref(source), description, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(ctypes.cast(target.data, ctypes.c_void_p))


def prepare_bridge():
    stage = ROOT / 'stage'
    stage.mkdir(exist_ok=True)
    for name, (relative, expected) in DEPENDENCIES.items():
        source = PACKAGE / relative
        if sha(source.read_bytes()) != expected:
            raise ValueError('原通信库版本不同，未启动玩家验证')
        target = stage / name
        if not target.exists() or sha(target.read_bytes()) != expected:
            shutil.copy2(source, target)
    from bridge_assets import prepare_executable
    return prepare_executable()


def decode_login_image(path):
    import cv2
    import numpy
    path = Path(path)
    if not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError('登录码图片不存在或大于 10 MiB')
    try:
        from PIL import Image
    except ImportError as exc:
        raise ValueError('缺少 Pillow，无法安全检查二维码图片尺寸') from exc
    with path.open('rb') as source:
        data = source.read(10 * 1024 * 1024 + 1)
    if len(data) > 10 * 1024 * 1024:
        raise ValueError('登录码图片不存在或大于 10 MiB')
    try:
        with Image.open(BytesIO(data)) as opened:
            if opened.width * opened.height > 32_000_000:
                raise ValueError('二维码图片超过 3200 万像素')
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError('二维码图片超过 3200 万像素') from exc
    except OSError as exc:
        raise ValueError('无法读取二维码图片') from exc
    image = cv2.imdecode(numpy.frombuffer(data, dtype=numpy.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError('无法读取二维码图片')
    value, points, _ = cv2.QRCodeDetector().detectAndDecode(image)
    if not value:
        raise ValueError('图片未识别出二维码；没有发送请求')
    if not value.startswith('SGWCMAID') or len(value) <= 20:
        raise ValueError('识别结果不是此游戏的登录码；没有发送请求')
    return value


def exchange(qr, consent, *, preflight_revision=None):
    if consent is not True:
        raise ValueError('必须由玩家明确同意；没有发送请求')
    if not isinstance(qr, str) or not qr.startswith('SGWCMAID') or not 20 < len(qr) <= 4096 or any(ord(c) <= 32 or ord(c) > 126 for c in qr):
        raise ValueError('登录码格式无效；没有发送请求')
    # Do not consume the user's ten-minute code just to discover missing score data.
    if preflight_revision is None:
        from score_case_preflight import require_ready
    elif preflight_revision == 'SERVER_SNAPSHOT_PROFILE_PRESERVE_V3':
        from standalone_transfer_v3 import require_ready
    elif preflight_revision == 'NORMAL_SINGLE_PLAY_V4':
        from normal_play_transfer_v4 import require_ready
    elif preflight_revision == 'SCOREDESK_ROUND_V2':
        from round_transfer import require_ready
    elif preflight_revision in ('ACCOUNT_TICKET_V2', 'ACCOUNT_ITEM_READONLY_V1', 'ACCOUNT_ITEM_V1'):
        from ticket_transfer import require_ready
    else:
        raise ValueError('未知独立程序修订；没有交换登录码')
    require_ready()
    from official_player_session import QrBudget
    budget = QrBudget.from_qr(qr)
    budget.require(60)
    # Require a real successful machine + game service verification first.
    reports = sorted((ROOT / 'evidence').glob('*-health-*.json'))
    if not reports:
        raise ValueError('请先运行官服联网检查')
    health = json.loads(reports[-1].read_text(encoding='utf-8'))
    if not health.get('machine_initialize_ok') or not health.get('game_setting_ok'):
        raise ValueError('最近一次机台联网检查未通过；没有发送玩家验证请求')
    profiles = json.loads(PROFILE_FILE.read_text(encoding='utf-8'))
    profile = next(p for p in profiles['profiles'] if p['profile_id'] == 'cabinet-2')
    auth = json.loads(Path(health['initialization_evidence']['private_transcript']).read_text(encoding='utf-8'))
    if (auth['client_id'] != client_id(profile['keychip'])
            or auth['full_serial'] != profile['keychip']
            or (profile.get('tenpoName') and auth['response_fields'].get('name') != profile['tenpoName'])):
        raise ValueError('机台配置已变动，请重新验证官服联网；没有发送玩家验证请求')
    program = prepare_bridge()
    # Do not put the QR or serial in command-line arguments, logs, or temporary plaintext files.
    result = subprocess.run([str(program), '--exchange'], cwd=program.parent,
                            input=json.dumps(dict(qr=qr, keychip=profile['keychip'])),
                            capture_output=True, encoding='utf-8', timeout=50,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        value = json.loads(result.stdout)
    except ValueError:
        raise ValueError('原通信库没有返回有效结果；请使用新二维码，不自动重试') from None
    if not isinstance(value, dict):
        raise ValueError('扫码桥接返回格式无效')
    if result.returncode or value.get('ok') is not True:
        error = value.get('error_code', value.get('stage', 'unknown'))
        raise ValueError(f'玩家二维码验证未成功，状态 {error}；没有启动游戏会话或执行写入')
    if type(value.get('user_id')) is not int or value['user_id'] <= 0 or not isinstance(value.get('token'), str) or not value['token']:
        raise ValueError('玩家响应缺少真实身份或会话材料；不视为成功')
    session = datetime.now(CHINA).strftime('%Y%m%d-%H%M%S-player-') + uuid.uuid4().hex[:8]
    directory = ROOT / 'private/player-authorization'
    directory.mkdir(parents=True, exist_ok=True)
    # The original QR is deliberately NOT persisted, even in the protected record.
    secret = dict(user_id=value['user_id'], token=value['token'], acquired_at=datetime.now(CHINA).isoformat(),
                  qr_expires_utc=budget.expires_utc,
                  selected_profile='cabinet-2', state='QR_EXCHANGED_NOT_GAME_LOGIN')
    file = directory / (session + '.dpapi')
    blob = protect(json.dumps(secret, ensure_ascii=False).encode('utf-8'))
    created = False
    try:
        with file.open('xb') as output:
            created = True
            output.write(blob)
    except BaseException:
        if created:
            try:
                file.unlink()
            except OSError:
                pass  # Preserve the original write or close error.
        raise
    public = dict(session=session, state='QR_EXCHANGED_NOT_GAME_LOGIN',
                  user_id_mask='…' + str(value['user_id'])[-4:], protected_record=str(file),
                  game_session_started=False, score_uploaded=False,
                  token_reuse_later_not_guaranteed=True)
    try:
        (ROOT / 'evidence').mkdir(parents=True, exist_ok=True)
        (ROOT / 'evidence' / (session + '.json')).write_text(json.dumps(public, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError as error:
        public['evidence_write_error_type'] = type(error).__name__
    return public


def run_gui(smoke_test=False):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox
    root = tk.Tk()
    from score_case_preflight import load_report
    readiness = load_report()
    enabled = readiness['ready_to_request_qr']
    root.title('SDGB 补传修订版 V2 · ' + ('待官服验收' if enabled else '已停用提交 · 查看诊断'))
    root.geometry('880x580')
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=22)
    frame.pack(fill='both', expand=True)
    ttk.Label(frame, text='玩家本人授权 · 仅使用第二台机台', font=('Microsoft YaHei UI', 17, 'bold')).pack(anchor='w')
    intro=('V2待官服验收。先读取差分，提交前必须再次由本人确认。' if enabled else
           'V1、V2均已真实返回0，当前提交已停用，不需要新的二维码。')
    ttk.Label(frame, text=intro+'\n本轮目标：躯樹の墓守 DX EXP，100.0361%，DX1878；已有更高分保留。\n不加次数、不改积分/Rating/奖励，不造历史日志或硬件信息，不自动重试。\n正在核对正常原客户端的完整保存结构；已确认V2回读全部成绩/资料未变。\n扫码原生网关为HTTP，存在传输保密限制。', wraplength=820).pack(anchor='w', pady=14)
    var, consent, status = tk.StringVar(), tk.BooleanVar(), tk.StringVar(value=(
        '等待新鲜二维码；先读取并预览，再由本人确认是否提交。' if enabled else
        'V2已在真实官服返回0；回读确认成绩和资料未变，退出已确认。当前提交停用，不需要新二维码；先获取正常原客户端保存结构作对照。'))
    ttk.Label(frame, text='登录码内容（不是成绩截图；不要发到聊天）').pack(anchor='w')
    entry = ttk.Entry(frame, textvariable=var, show='•', width=90)
    entry.pack(fill='x', pady=8)
    events, busy = queue.Queue(), [False]

    def image_input():
        path = filedialog.askopenfilename(title='选择本机的登录二维码图片', filetypes=[('QR image', '*.png *.jpg *.jpeg *.bmp')])
        if not path:
            return
        try:
            var.set(decode_login_image(path))
            status.set('已在本机读码，尚未发送验证请求；图片未留档。')
        except Exception as error:
            messagebox.showerror('未读码', str(error), parent=root)

    ttk.Button(frame, text='从本机图片读码（不联网）', command=image_input).pack(anchor='w')
    ttk.Checkbutton(frame, text='本人同意V2登录与资料读取，知悉HTTP限制；具体提交还需我核对差分后再次确认。', variable=consent).pack(anchor='w', pady=14)

    def review_request(summary, budget):
        signal = threading.Event()
        decision = [False]
        events.put(('review', (summary, signal, decision)))
        while not signal.wait(0.2):
            budget.require(80)
        budget.require(80)
        return decision[0]

    def submit():
        if busy[0]:
            return
        if not consent.get():
            messagebox.showerror('尚未授权', '请由玩家阅读说明并确认同意。', parent=root)
            return
        try:
            from score_case_preflight import require_ready
            require_ready()
        except ValueError as error:
            status.set(str(error))
            return
        text = var.get()
        var.set('')
        busy[0] = True
        button.configure(state='disabled')
        status.set('正在调用原通信库向官方验证登录码；不自动重试，请稍候……')
        def work():
            try:
                from profile_transfer import run_transfer
                events.put((True, run_transfer(text, True, notify=lambda value: events.put(('progress', value)), review=review_request)))
            except Exception as error:
                # Do not include the sensitive QR or a raw subprocess stdout in errors.
                events.put((False, str(error)))
        threading.Thread(target=work, daemon=True).start()

    button = ttk.Button(frame, text='登录并读取差分预览（真实联网，暂不提交）', command=submit)
    button.pack(anchor='w')
    if not enabled:
        button.configure(state='disabled')
    ttk.Label(frame, textvariable=status, wraplength=750).pack(anchor='w', pady=14)

    def poll():
        try:
            ok, result = events.get_nowait()
            if ok == 'review':
                summary, signal, decision = result
                before, after = summary['before'], summary['after']
                machine = summary['current_machine_metadata']
                prior = summary.get('prior_attempt_comparison', {})
                prior_note = ''
                if prior.get('prior_attempt_present'):
                    prior_note = ('\n与上一拒绝前快照相比：%s 张谱面、%s 个资料字段已变化；不能判定由上次造成，仍使用当前新鲜基线，不回滚旧资料。\n'
                                  % (prior['changed_music_records_since_prior_baseline'],len(prior['changed_profile_fields_since_prior_baseline'])))
                details = ('账号 ' + summary['user_id_mask'] + '\n' + summary['song'] + '\n'
                           + '达成率：%.4f%% → %.4f%%\n' % (before['achievement']/10000, after['achievement']/10000)
                           + 'DX：%s → %s（已有更高分保留）\n' % (before['deluxscoreMax'],after['deluxscoreMax'])
                           + '游玩次数保持 %s；积分、Rating、奖励等保持新鲜基线原值。\n' % before['playCount']
                           + '将保存的当前会话元数据字段：' + ', '.join(summary['profile_metadata_fields_changed'])
                           + '\n当前门店：' + machine['store'] + ' / ' + machine['region']
                           + '\n机台序号后缀：' + machine['client_id_suffix'] + '；正常认证AuthTime(UTC Unix)：' + str(machine['auth_time_utc'])
                           + prior_note
                           + '\n本修订仅支持：isEventMode=false、isFreePlay=false。这两个值不是Auth返回的设置；只有你确认第二机台当前确为普通非活动、非FreePlay模式时才同意，不确定请取消。'
                           + '\n不生成历史游玩或硬件日志。\n官服是否支持此修订版仍未验证，拒绝即停止。\n\n确认此份差分并仅提交一次？')
                try:
                    decision[0] = messagebox.askyesno('V2 实际提交前确认', details, parent=root, default='no')
                finally:
                    signal.set()
                root.after(100, poll)
                return
            if ok == 'progress':
                status.set(result)
                root.after(100, poll)
                return
            busy[0] = False
            button.configure(state='normal')
            if ok:
                if result.get('score_upload_succeeded'):
                    message = '官服回读确认已保存。'
                elif result.get('target_already_satisfied'):
                    message = '官服已有相同或更高成绩，没有发送写入。'
                elif result.get('state') == 'CANCELLED_BEFORE_WRITE':
                    message = '已按本人选择取消，没有发送成绩写入。'
                elif result.get('state') == 'REJECTED_BUT_TARGET_MATCHES_ON_READBACK':
                    message = '回读已符合目标，但保存回执为拒绝；结果需复核，请勿重复提交。'
                else:
                    message = '未确认上传成功：' + result.get('state', 'UNKNOWN') + '。' + result.get('error', '')
                    if result.get('return_code') is not None:
                        message += ' 官服返回码：' + str(result['return_code']) + '。'
                if result.get('logout_confirmed'):
                    message += ' 退出已确认。'
                elif result.get('logout_required_but_unconfirmed'):
                    message += ' 注意：未确认退出，请勿重复登录或写入。'
                else:
                    message += ' 没有需要退出的本工具会话。'
                status.set(message + '\n回执：' + result.get('public_evidence', ''))
            else:
                status.set(result)
        except queue.Empty:
            pass
        root.after(100, poll)

    def close():
        if busy[0]:
            messagebox.showinfo('验证中', '请等待此次验证返回后关闭，避免一次性码结果不明。', parent=root)
        else:
            root.destroy()
    root.protocol('WM_DELETE_WINDOW', close)
    if smoke_test:
        root.update_idletasks()
        result = dict(window_created=True, camera_used=False,
                      authentication_submitted=False, score_upload_attempted=False)
        root.destroy()
        return result
    root.after(100, poll)
    root.mainloop()


if __name__ == '__main__':
    run_gui()
