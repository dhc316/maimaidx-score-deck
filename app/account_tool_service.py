"""Independent controller for the real-account ticket tool.

Separate queue, worker, history and logs from the score workbench and the local
archive. Nothing here connects on page open; only explicit user actions do.
"""
import copy
import json
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import runtime as rt

_history_lock = threading.Lock()


class AccountToolController:
    def __init__(self, desk_service):
        self._state_lock = threading.RLock()
        self.desk = desk_service
        self.events = queue.Queue()
        self.busy = False
        self.writing = False
        self.committed = False
        self.cancelled = threading.Event()
        self._review = None
        self._closed = False
        self.log = []
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='account-ticket')
        self.history_path = rt.DATA / 'account-tool' / 'history.json'

    def emit(self, kind, value=None):
        self.events.put((kind, value))

    @rt.synchronized
    def notify(self, text):
        text = str(text)
        self.log.append(dict(time=datetime.now().strftime('%H:%M:%S'), message=text))
        if '仅发送一次' in text:
            if self.cancelled.is_set() or (self._closed and not self.committed):
                raise ValueError('任务已取消，未发送写入请求')
            self.writing = True; self.emit('phase', 'write')
        elif '只读回查' in text or '回查真实' in text:
            self.emit('phase', 'verify')
        elif '验证新鲜登录码' in text or '建立正常玩家会话' in text:
            self.emit('phase', 'login')
        self.emit('progress', text)

    def decode_qr(self, path):
        from player_authorization import decode_login_image
        return decode_login_image(path)

    @rt.synchronized
    def _state(self, busy):
        self.busy = busy; self.emit('busy', busy)

    def _submit(self, worker):
        try:
            self.pool.submit(worker)
        except BaseException:
            self._state(False)
            raise

    def config_summary(self):
        """Pure local/read-only snapshot. Never starts a network request."""
        registry = self.desk.profiles
        binding = None; binding_error = None
        try:
            registry.reload()
            machine = copy.deepcopy(registry.active_machine())
            account = copy.deepcopy(registry.active_account())
        except Exception as error:
            machine, account, binding_error = {}, {}, str(error)
        try:
            if account:
                binding = registry.binding(account)
        except Exception as error:
            binding_error = str(error)
        package = str(self.desk.config.get('game_package') or '')
        package_path = Path(package) if package else None
        package_ok = bool(package_path and (package_path / 'config_common.json').is_file()
                          and (package_path / 'Sinmai_Data/Managed/Assembly-CSharp.dll').is_file())
        health = None; health_error = None
        try:
            import time
            from ticket_transfer import latest_context
            ctx = latest_context()
            latest_mtime = None
            for path in (rt.ENGINE / 'evidence').glob('*-health-*.json'):
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                if latest_mtime is None or mtime > latest_mtime:
                    latest_mtime = mtime
            remaining = max(0, int(1200 - (time.time() - latest_mtime))) if latest_mtime is not None else None
            health = dict(ok=True, store_name=getattr(ctx, 'place_name', '') or '', checked=True,
                          remaining_seconds=remaining)
        except Exception as error:
            health_error = str(error)
            health = dict(ok=False, error=health_error, remaining_seconds=0)
        return dict(machine=machine, account=account, binding=binding, binding_error=binding_error,
                    package=package, package_ok=package_ok, health=health,
                    ready=bool(machine and account and package_ok and binding_error is None))

    @rt.synchronized
    def _run_preflight(self, mode, ticket=None, *, action=None, params=None):
        if self._closed:
            return
        if self.busy:
            self.emit('preflight_error', '已有账号工具任务正在运行，请等待结束。')
            return
        self._state(True); self.cancelled.clear()
        self.emit('progress', '正在做本地检查；只读取配置与通信参数，不发送登录码……')

        def worker():
            try:
                if self.cancelled.is_set():return
                from official_player_session import is_game_running
                if is_game_running():
                    raise ValueError('请先正常退出游戏；本次没有发起联网检查或二维码请求')
                from ticket_transfer import local_readiness, ensure_context
                local_readiness()
                if self.cancelled.is_set():return
                if mode == 'qr':
                    selected = self.desk.profiles.selected()
                    ctx = ensure_context(self.notify)
                    info = dict(selected=selected, ticket=dict(ticket or {}),
                                store_name=getattr(ctx, 'place_name', '') or '',
                                region_name=getattr(ctx, 'region_name', '') or '',
                                client_id_suffix=str(ctx.client_id)[-4:])
                    if action:
                        info.update(action=action, params=params)
                    with self._state_lock:
                        if not self.cancelled.is_set():self.emit('ready_for_qr', info)
                else:
                    self.desk.profiles.active_machine()
                    ctx = ensure_context(self.notify)
                    with self._state_lock:
                        if not self.cancelled.is_set():
                            self.emit('connection_ok', dict(store_name=getattr(ctx, 'place_name', '') or '',
                                                          region_name=getattr(ctx, 'region_name', '') or ''))
            except Exception as error:
                self.emit('preflight_error', self.error_text(error))
            finally:
                self._state(False)

        self._submit(worker)

    def prepare_qr_flow(self, ticket_id=None):
        """Local checks + machine health only; the QR dialog opens after these pass."""
        ticket = self._ticket(ticket_id)
        self._run_preflight('qr', ticket)

    @staticmethod
    def _ticket(ticket_id):
        from ticket_transfer import DEFAULT_TICKET_ID, _issuable_ticket
        return _issuable_ticket(DEFAULT_TICKET_ID if ticket_id is None else ticket_id)

    @staticmethod
    def _inspection_params(action, params):
        if action == 'inspect_item':
            from account_item_transfer import validate_item_params
            return validate_item_params(params)
        if action not in ('inspect_mile', 'inspect_song'):
            raise ValueError('不支持的只读查询')
        from account_item_transfer import validate_mile_params, validate_unlock_params
        return validate_mile_params(params) if action == 'inspect_mile' else validate_unlock_params(params)

    def prepare_inspection_flow(self, action, params):
        validated = self._inspection_params(action, params)
        self._run_preflight('qr', action=action, params=validated)

    def check_connection(self):
        """Explicit read-only machine connectivity refresh; never asks for a QR."""
        self._run_preflight('connection')

    def start_qr(self, qr, consent, ticket_id=None):
        self._start(qr, consent, ticket_id=ticket_id)

    def start_inspection_qr(self, qr, consent, action, params):
        validated = self._inspection_params(action, params)
        self._start(qr, consent, action=action, validated=validated)

    @staticmethod
    def _action_params(action, params):
        if action not in ('grant_mile', 'unlock_song'):
            raise ValueError('不支持的账号写入操作')
        from account_item_transfer import validate_mile_params, validate_unlock_params
        return validate_mile_params(params) if action == 'grant_mile' else validate_unlock_params(params)

    def prepare_action_flow(self, action, params):
        validated = self._action_params(action, params)
        self._run_preflight('qr', action=action, params=validated)

    def start_action_qr(self, qr, consent, action, params):
        validated = self._action_params(action, params)
        self._start(qr, consent, action=action, validated=validated)

    _item_action_params = _action_params
    prepare_item_action_flow = prepare_action_flow
    start_item_action_qr = start_action_qr

    @rt.synchronized
    def _start(self, qr, consent, *, ticket_id=None, action='grant_ticket', validated=None):
        if consent is not True:
            raise ValueError('必须由本人勾选授权；没有发送请求')
        if not isinstance(qr, str) or not qr.startswith('SGWCMAID') or not 20 < len(qr) <= 4096:
            raise ValueError('登录码格式无效；没有发送请求')
        if any(ord(c) <= 32 or ord(c) > 126 for c in qr):
            raise ValueError('登录码包含无效字符；没有发送请求')
        ticket = self._ticket(ticket_id) if action == 'grant_ticket' else None
        if self._closed:
            raise ValueError('账号工具页面已关闭')
        if self.busy:
            raise ValueError('已有账号工具任务正在运行')
        selected = self.desk.profiles.selected()
        account_id = selected['account']['id']
        expected = selected.get('expected_user_id')
        self._state(True); self.writing = False; self.committed = False
        self.cancelled.clear(); self.log = []
        self.emit('phase', 'login')
        item_action = action in ('grant_mile', 'unlock_song')
        self.emit('progress', '正在准备正常验证登录码；尚未登录或写入……' if item_action else
                  '正在准备正常验证登录码；尚未登录或写入票券……' if ticket else
                  '正在准备验证登录码；本次只读查询，不写入账号……')

        def review(summary, budget):
            gate = threading.Event(); decision = [False]
            payload = dict(summary)
            payload.update(account_alias=selected['account']['name'], machine_alias=selected['machine']['name'],
                           user_mask=summary.get('user_mask') or selected.get('account_mask', ''))
            with self._state_lock:
                if self.cancelled.is_set():return False
                self._review = (gate, decision)
                self.emit('review', payload)
            try:
                while not gate.wait(0.2):
                    budget.require(60)
                    if self.cancelled.is_set():
                        return False
                with self._state_lock:
                    self.committed = decision[0] and not self.cancelled.is_set()
                    return self.committed
            finally:
                with self._state_lock:self._review = None

        def bind_link(uid, name):
            self.desk.profiles.bind(account_id, uid, name)
            self.emit('profiles', None)

        def worker():
            result = None
            try:
                if item_action:
                    from account_item_transfer import run_account_item_action
                    result = run_account_item_action(qr, True, action, validated, review, self.notify,
                                                     self.cancelled.is_set, bind_link, expected_user_id=expected)
                    result['action'] = action
                elif action in ('inspect_mile', 'inspect_song', 'inspect_item'):
                    from account_item_transfer import run_account_item_inspection
                    result = run_account_item_inspection(qr, True, action, validated, self.notify,
                                                         self.cancelled.is_set, bind_link, expected_user_id=expected)
                    result['action'] = action
                else:
                    from ticket_transfer import run_ticket_grant
                    result = run_ticket_grant(qr, True, review, self.notify, self.cancelled.is_set,
                                              bind_link, expected_user_id=expected, directory=None,
                                              ticket_id=ticket['id'])
                result.update(account_alias=selected['account']['name'], machine_alias=selected['machine']['name'])
            except Exception as error:
                result = dict(state='WRITE_OUTCOME_UNKNOWN' if self.writing else 'STOPPED_WITH_ERROR', action=action,
                              account_alias=selected['account']['name'], machine_alias=selected['machine']['name'],
                              user_mask=selected.get('account_mask', ''), error_type=type(error).__name__,
                              error=self.error_text(error))
                if item_action:
                    result.update(write_attempted=self.writing, succeeded=False, already_satisfied=False,
                                  read_only=False)
                elif ticket is None:
                    result.update(read_only=True, write_attempted=False)
                else:
                    result.update(ticket_granted=False, ticket_write_attempted=self.writing, already_owned=False,
                                  ticket_id=ticket['id'], ticket_name=ticket['name'], ticket_kind=ticket['kind'],
                                  ticket_kind_label=ticket['kind_label'], price=ticket['price'])
            finally:
                if not isinstance(result, dict):
                    result = dict(state='STOPPED_WITH_ERROR', action=action, write_attempted=self.writing)
                try:
                    self.append_history(result)
                except Exception as error:
                    result['history_error'] = type(error).__name__
                finally:
                    with self._state_lock:
                        self.writing = False; self.committed = False; self._review = None
                        self.emit('result', result)
                        self._state(False)

        self._submit(worker)

    @rt.synchronized
    def decide_review(self, value):
        if self._review:
            gate, decision = self._review
            if not gate.is_set():
                decision[0] = value is True and not self.cancelled.is_set()
                gate.set()

    @rt.synchronized
    def cancel(self):
        if self.committed or self.writing:
            raise ValueError('账号写入已开始或已确认，必须等待回执、回读和正常退出；不能强行重试')
        self.cancelled.set(); self.decide_review(False)

    @staticmethod
    def error_text(error):
        if isinstance(error, dict):
            return str(error.get('error') or error)
        return str(error)

    @staticmethod
    def _held_text(result):
        held = result.get('held_tickets') or []
        parts = []
        for row in held[:6]:
            if isinstance(row, dict):
                parts.append(f"{row.get('name') or ('功能票 #' + str(row.get('chargeId', '')))} ×{row.get('stock', 0)}"
                             + (f"（至 {row.get('validDate')}）" if row.get('validDate') else ''))
        return '；'.join(parts) if parts else '其他功能票'

    @staticmethod
    def result_message(result):
        state = result.get('state'); name = result.get('ticket_name', '目标票券')
        action = result.get('action')
        if action in ('grant_mile', 'unlock_song'):
            label = result.get('target_label') or ('发放舞里程' if action == 'grant_mile' else '解锁歌曲')
            status = str(state or '').removesuffix('_LOGOUT_UNCONFIRMED')
            message = {
                'VERIFIED': '写入成功，回查核验通过',
                'ALREADY_AT_CAP': '舞里程已达上限，未写入',
                'ALREADY_UNLOCKED': '歌曲已解锁，未重复写入',
                'CANCELLED_BEFORE_WRITE': '已在写入前取消，未发送写入请求',
                'CANCELLED': '已取消，未发送写入请求',
                'ACCEPTED_READBACK_NOT_VERIFIED': '服务器已受理，但回查未能确认结果，请勿重复提交',
                'READBACK_MATCHES_RECEIPT_REJECTED': '回查符合预期，但服务器回执显示拒绝，请勿重复提交',
                'READBACK_MATCHES_UNCERTAIN_WRITE': '回查符合预期，但无法确认本次写入是否成功，请勿重复提交',
                'SERVER_REJECTED': '服务器拒绝了写入请求',
                'WRITE_NOT_SENT': '未发送写入请求',
                'WRITE_OUTCOME_UNKNOWN': '写入结果未知，请先只读查询，勿重复提交',
                'STOPPED_WITH_ERROR': '操作因错误停止',
            }.get(status, '操作结果未确认')
            if result.get('error'):
                message += '：' + str(result['error'])
            before = result.get('before_summary')
            after = result.get('after_summary')
            if status != state or result.get('logout_confirmed') is False:
                logout = '正常退出未确认，请勿立即重复扫码'
            elif result.get('logout_confirmed') is True:
                logout = '正常退出已确认'
            else:
                logout = '正常退出状态未知'
            return (f'{label}：{message}。操作前：{before if before not in (None, "") else "无记录"}；'
                    f'操作后：{after if after not in (None, "") else "无记录"}。{logout}。')
        if action in ('inspect_mile', 'inspect_song', 'inspect_item'):
            label = result.get('target_label') or {
                'inspect_mile': '舞里程',
                'inspect_song': '歌曲解锁状态',
                'inspect_item': '账号物品',
            }[action]
            summary = '；'.join(str(result[k]) for k in ('before_summary', 'after_summary') if result.get(k))
            if state in ('READ_OK', 'READ_OK_LOGOUT_UNCONFIRMED'):
                status = '查询成功'
            else:
                status = '查询未完成：' + str(result.get('error') or result.get('error_type') or state or '未知错误')
            message = f'{label}{status}' + ('；' + summary if summary else '') + '。本次只读，未写入账号。'
            if state == 'READ_OK_LOGOUT_UNCONFIRMED' or result.get('logout_confirmed') is False:
                message += '正常退出未确认，请勿立即重复扫码。'
            elif state == 'READ_OK':
                message += '正常退出已确认。'
            return message
        stock = result.get('after_stock')
        expiry = result.get('valid_date') or ''
        logout = '正常退出已确认。' if result.get('logout_confirmed') else '正常退出未确认，请勿立即重复登录或提交。'
        if state == 'VERIFIED':
            return f'{name}已写入真实账号，官服票券列表回读核验通过（库存 {stock} 张，有效期至 {expiry}）。{logout}'
        if state == 'VERIFIED_LOGOUT_UNCONFIRMED':
            return f'{name}已写入且票券列表回读核验通过（库存 {stock} 张），但正常退出未确认。请先不要重复提交。'
        if state == 'ALREADY_HAS_TICKET':
            return f'账号已有 {result.get("baseline_stock")} 张{name}，本次没有重复写入。{logout}'
        if state == 'ALREADY_HAS_TICKET_LOGOUT_UNCONFIRMED':
            return f'账号已有 {result.get("baseline_stock")} 张{name}，本次没有重复写入；正常退出未确认。'
        if state == 'ACCOUNT_HAS_OTHER_TICKET':
            return f'账号当前持有其他功能票：{AccountToolController._held_text(result)}。为避免重复购买或状态矛盾，本次没有写入{name}。{logout}'
        if state == 'ACCOUNT_HAS_OTHER_TICKET_LOGOUT_UNCONFIRMED':
            return f'账号当前持有其他功能票：{AccountToolController._held_text(result)}，本次没有写入{name}；正常退出未确认。'
        if state == 'CANCELLED_BEFORE_WRITE':
            return f'已按本人选择取消，没有发送票券写入。{logout}'
        if state == 'CANCELLED_LOGOUT_UNCONFIRMED':
            return '已取消且没有发送票券写入；正常退出未确认，请勿立即重复扫码。'
        if state == 'ACCEPTED_READBACK_NOT_VERIFIED':
            return '官服回执为成功，但重新读取票券列表未能确认目标库存/日期。请勿重复提交；先核对账号票券并保留回执。'
        if state == 'READBACK_MATCHES_RECEIPT_REJECTED':
            return '保存回执为拒绝，但重新读取已看到目标票券变化。请勿重复提交，先核对账号票券与回执。'
        if state == 'READBACK_MATCHES_UNCERTAIN_WRITE':
            return '写入回执结果未知，但只读回查已看到目标票券。请勿重复提交，先核对账号票券。'
        if state == 'SERVER_REJECTED':
            code = result.get('return_code'); code_text = f'返回码 {code}。' if code is not None else ''
            return f'官服未接受本次票券请求（{code_text}），未确认新增票券。{logout}'
        if state == 'WRITE_NOT_SENT':
            return '票券写入请求未发出；没有新增票券。' + logout
        if state == 'WRITE_OUTCOME_UNKNOWN':
            return '票券写入结果未知，且回读未能确认。请勿立即重复提交；先核对账号票券。'
        if state == 'STOPPED_WITH_ERROR':
            return '本次账号工具未完成：' + str(result.get('error') or result.get('error_type') or '未知错误')
        return '本次账号工具已结束：' + str(state or 'UNKNOWN') + ('；' + str(result.get('error')) if result.get('error') else '')

    def _read_history(self):
        try:
            data = json.loads(self.history_path.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            return []
        rows = data.get('items') if isinstance(data, dict) else data
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError('账号历史文件损坏，未覆盖')
        return rows[:100]

    def load_history(self):
        try:
            return self._read_history()
        except (OSError, ValueError, RecursionError):
            return []

    def append_history(self, result):
        if not isinstance(result, dict):
            return
        evidence = result.get('public_evidence')
        entry = dict(
            time=datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
            account_alias=result.get('account_alias', ''),
            machine_alias=result.get('machine_alias', ''),
            user_mask=result.get('user_mask', ''),
            official_name=result.get('official_name', ''),
            action=result.get('action', 'grant_ticket'),
            target_label=result.get('target_label', ''),
            before_summary=result.get('before_summary', ''),
            after_summary=result.get('after_summary', ''),
            ticket_id=result.get('ticket_id'),
            ticket_name=result.get('ticket_name', ''),
            ticket_kind=result.get('ticket_kind', ''),
            price=result.get('price'),
            state=result.get('state', 'UNKNOWN'),
            ticket_granted=bool(result.get('ticket_granted')),
            already_owned=bool(result.get('already_owned')),
            ticket_write_attempted=bool(result.get('ticket_write_attempted')),
            write_attempted=bool(result.get('ticket_write_attempted') or result.get('write_attempted')),
            baseline_stock=result.get('baseline_stock'),
            after_stock=result.get('after_stock'),
            purchase_date=result.get('purchase_date'),
            valid_date=result.get('valid_date'),
            return_code=result.get('return_code'),
            logout_confirmed=result.get('logout_confirmed'),
            readback_verified=result.get('readback_verified'),
            evidence=Path(evidence).name if isinstance(evidence, str) and evidence else '',
            error=str(result.get('error') or '')[:240],
        )
        with _history_lock:
            items = [entry] + self._read_history()
            rt.atomic_json(self.history_path, dict(format='ScoreDesk.account-tool-history/1', items=items[:100]))

    @rt.synchronized
    def close(self):
        if self._closed:
            return
        self._closed = True
        if not (self.committed or self.writing):
            self.cancelled.set(); self.decide_review(False)
        self.pool.shutdown(wait=False, cancel_futures=False)
