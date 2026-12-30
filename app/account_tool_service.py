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


class AccountToolController:
    def __init__(self, desk_service):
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

    def notify(self, text):
        text = str(text)
        self.log.append(dict(time=datetime.now().strftime('%H:%M:%S'), message=text))
        if '仅发送一次票券写入' in text:
            self.writing = True; self.emit('phase', 'write')
        elif '回查真实票券' in text:
            self.emit('phase', 'verify')
        elif '验证新鲜登录码' in text or '建立正常玩家会话' in text:
            self.emit('phase', 'login')
        self.emit('progress', text)

    def decode_qr(self, path):
        from player_authorization import decode_login_image
        return decode_login_image(path)

    def _state(self, busy):
        self.busy = busy; self.emit('busy', busy)

    def config_summary(self):
        """Pure local/read-only snapshot. Never starts a network request."""
        registry = self.desk.profiles
        try:
            registry.reload()
        except Exception:
            pass
        machine = copy.deepcopy(registry.active_machine())
        account = copy.deepcopy(registry.active_account())
        binding = None; binding_error = None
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
            files = sorted((rt.ENGINE / 'evidence').glob('*-health-*.json'))
            remaining = max(0, int(1200 - (time.time() - files[-1].stat().st_mtime))) if files else None
            health = dict(ok=True, store_name=getattr(ctx, 'place_name', '') or '', checked=True,
                          remaining_seconds=remaining)
        except Exception as error:
            health_error = str(error)
            health = dict(ok=False, error=health_error, remaining_seconds=0)
        return dict(machine=machine, account=account, binding=binding, binding_error=binding_error,
                    package=package, package_ok=package_ok, health=health,
                    ready=bool(machine and account and package_ok and binding_error is None))

    def _run_preflight(self, mode, ticket=None):
        if self._closed:
            return
        if self.busy:
            self.emit('preflight_error', '已有账号工具任务正在运行，请等待结束。')
            return
        self._state(True); self.cancelled.clear()
        self.emit('progress', '正在做本地检查；只读取配置与通信参数，不发送登录码……')

        def worker():
            try:
                import psutil
                for proc in psutil.process_iter(['name']):
                    try:
                        info = getattr(proc, 'info', None)
                        name = info.get('name') if isinstance(info, dict) else proc.name()
                    except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                        continue
                    if isinstance(name, str) and name.lower() == 'sinmai.exe':
                        raise ValueError('请先正常退出游戏；本次没有发起联网检查或二维码请求')
                from ticket_transfer import local_readiness, ensure_context
                local_readiness()
                if mode == 'qr':
                    selected = self.desk.profiles.selected()
                    ctx = ensure_context(self.notify)
                    info = dict(selected=selected, ticket=dict(ticket or {}),
                                store_name=getattr(ctx, 'place_name', '') or '',
                                region_name=getattr(ctx, 'region_name', '') or '',
                                client_id_suffix=str(ctx.client_id)[-4:])
                    self.emit('ready_for_qr', info)
                else:
                    self.desk.profiles.active_machine()
                    ctx = ensure_context(self.notify)
                    self.emit('connection_ok', dict(store_name=getattr(ctx, 'place_name', '') or '',
                                                    region_name=getattr(ctx, 'region_name', '') or ''))
            except Exception as error:
                self.emit('preflight_error', self.error_text(error))
            finally:
                self._state(False)

        self.pool.submit(worker)

    def prepare_qr_flow(self, ticket_id=None):
        """Local checks + machine health only; the QR dialog opens after these pass."""
        from ticket_transfer import DEFAULT_TICKET_ID, ticket_info
        ticket = ticket_info(DEFAULT_TICKET_ID if ticket_id is None else ticket_id)
        self._run_preflight('qr', ticket)

    def check_connection(self):
        """Explicit read-only machine connectivity refresh; never asks for a QR."""
        self._run_preflight('connection')

    def start_qr(self, qr, consent, ticket_id=None):
        if consent is not True:
            raise ValueError('必须由本人勾选授权；没有发送请求')
        if not isinstance(qr, str) or not qr.startswith('SGWCMAID') or not 20 < len(qr) <= 4096:
            raise ValueError('登录码格式无效；没有发送请求')
        if any(ord(c) <= 32 or ord(c) > 126 for c in qr):
            raise ValueError('登录码包含无效字符；没有发送请求')
        from ticket_transfer import DEFAULT_TICKET_ID, ticket_info
        ticket = ticket_info(DEFAULT_TICKET_ID if ticket_id is None else ticket_id)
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
        self.emit('progress', '正在准备正常验证登录码；尚未登录或写入票券……')

        def review(summary, budget):
            gate = threading.Event(); decision = [False]; self._review = (gate, decision)
            payload = dict(summary)
            payload.update(account_alias=selected['account']['name'], machine_alias=selected['machine']['name'],
                           user_mask=summary.get('user_mask') or selected.get('account_mask', ''))
            self.emit('review', payload)
            try:
                while not gate.wait(0.2):
                    budget.require(60)
                    if self.cancelled.is_set():
                        return False
                if decision[0]:
                    self.committed = True
                return decision[0]
            finally:
                self._review = None

        def bind_link(uid, name):
            self.desk.profiles.bind(account_id, uid, name)
            self.emit('profiles', None)

        def worker():
            result = None
            try:
                from ticket_transfer import run_ticket_grant
                result = run_ticket_grant(qr, True, review, self.notify, self.cancelled.is_set,
                                          bind_link, expected_user_id=expected, directory=None,
                                          ticket_id=ticket['id'])
                result.update(account_alias=selected['account']['name'], machine_alias=selected['machine']['name'])
            except Exception as error:
                result = dict(state='STOPPED_WITH_ERROR', action='grant_ticket', ticket_granted=False,
                              ticket_write_attempted=False, already_owned=False,
                              ticket_id=ticket['id'], ticket_name=ticket['name'], ticket_kind=ticket['kind'],
                              ticket_kind_label=ticket['kind_label'], price=ticket['price'],
                              account_alias=selected['account']['name'], machine_alias=selected['machine']['name'],
                              user_mask=selected.get('account_mask', ''), error_type=type(error).__name__,
                              error=self.error_text(error))
            finally:
                try:
                    self.append_history(result)
                except Exception as error:
                    result['history_error'] = type(error).__name__
                self.writing = False; self.committed = False; self._review = None
                self.emit('result', result)
                self._state(False)

        self.pool.submit(worker)

    def decide_review(self, value):
        if self._review:
            gate, decision = self._review
            decision[0] = bool(value)
            gate.set()

    def cancel(self):
        if self.committed or self.writing:
            raise ValueError('票券写入已开始或已确认，必须等待回执、回读和正常退出；不能强行重试')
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

    def load_history(self):
        if not self.history_path.is_file():
            return []
        try:
            data = json.loads(self.history_path.read_text(encoding='utf-8-sig'))
            rows = data.get('items', data) if isinstance(data, dict) else data
            return [row for row in rows if isinstance(row, dict)][:100]
        except Exception:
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
            ticket_id=result.get('ticket_id'),
            ticket_name=result.get('ticket_name', ''),
            ticket_kind=result.get('ticket_kind', ''),
            price=result.get('price'),
            state=result.get('state', 'UNKNOWN'),
            ticket_granted=bool(result.get('ticket_granted')),
            already_owned=bool(result.get('already_owned')),
            ticket_write_attempted=bool(result.get('ticket_write_attempted')),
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
        items = [entry] + self.load_history()
        rt.atomic_json(self.history_path, dict(format='ScoreDesk.account-tool-history/1', items=items[:100]))

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.cancelled.set(); self.decide_review(False)
        self.pool.shutdown(wait=False, cancel_futures=False)
