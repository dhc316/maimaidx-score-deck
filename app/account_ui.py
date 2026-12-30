"""Native front-end for the independent real-account ticket tool."""
import json
import queue
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

import customtkinter as ctk

from account_tool_service import AccountToolController
from ticket_transfer import TICKET_CATALOG, DEFAULT_TICKET_ID, TICKET_KIND_LABELS, ticket_info

BG = '#F3F6FB'; WHITE = '#FFFFFF'; INK = '#172840'; MUTED = '#73839B'
BLUE = '#4565F5'; LINE = '#E4EAF3'; TEAL = '#15977C'; AMBER = '#AD7929'; RED = '#C54B62'


def font(size=12, bold=False):
    return ('Microsoft YaHei UI', size, 'bold' if bold else 'normal')


def text(parent, value='', size=12, bold=False, color=INK, **kw):
    return ctk.CTkLabel(parent, text=value, font=font(size, bold), text_color=color, **kw)


def button(parent, value, command, primary=False, **kw):
    kw.setdefault('height', 38)
    return ctk.CTkButton(parent, text=value, command=command, font=font(12, True),
                         fg_color=BLUE if primary else '#EAF0FA', hover_color='#3856DA' if primary else '#DBE4F3',
                         text_color=WHITE if primary else INK, corner_radius=8, **kw)


def card(parent):
    return ctk.CTkFrame(parent, fg_color=WHITE, corner_radius=12, border_width=1, border_color=LINE)


def grid_table(parent, columns, widths, height=7):
    frame = tk.Frame(parent, bg=WHITE)
    frame.grid_rowconfigure(0, weight=1); frame.grid_columnconfigure(0, weight=1)
    view = ttk.Treeview(frame, columns=list(columns), show='headings', height=height, selectmode='browse', style='AccountTool.Treeview')
    for (key, title), width in zip(columns.items(), widths):
        view.heading(key, text=title)
        view.column(key, width=width, minwidth=55, stretch=True, anchor='w')
    sy = ttk.Scrollbar(frame, orient='vertical', command=view.yview)
    sx = ttk.Scrollbar(frame, orient='horizontal', command=view.xview)
    view.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
    view.grid(row=0, column=0, sticky='nsew'); sy.grid(row=0, column=1, sticky='ns'); sx.grid(row=1, column=0, sticky='ew')
    view.tag_configure('alternate', background='#F7F9FE')
    return frame, view


class AccountToolPage(ctk.CTkFrame):
    def __init__(self, parent, owner):
        super().__init__(parent, fg_color='transparent')
        self.owner = owner
        self.controller = AccountToolController(owner.service)
        self._closed = False
        self._stacked = None
        self._controller_busy = False
        self._qr_open = False
        self._review_open = False
        self._qr_window = None
        self._review_window = None
        self._review_decided = False
        self._result_window = None
        self.history_rows = {}
        self.ticket_map = {}
        self.current_ticket_id = DEFAULT_TICKET_ID
        self.grid_columnconfigure(0, weight=1); self.grid_rowconfigure(1, weight=1)

        style = ttk.Style(self)
        style.configure('AccountTool.Treeview', rowheight=36, font=font(11), borderwidth=0,
                        background=WHITE, fieldbackground=WHITE, foreground=INK)
        style.configure('AccountTool.Treeview.Heading', font=font(10, True), padding=(8, 8),
                        background='#EFF3FA', foreground=MUTED)
        style.map('AccountTool.Treeview', background=[('selected', '#E6EDFF')], foreground=[('selected', BLUE)])

        self._build_header()
        self._build_body()
        self.timer = self.after(80, self.poll)
        self.bind('<Configure>', self._layout)
        self.refresh()

    def _build_header(self):
        head = card(self); head.grid(row=0, column=0, sticky='ew', pady=(0, 12)); head.grid_columnconfigure(0, weight=1)
        info = ctk.CTkFrame(head, fg_color='transparent'); info.grid(row=0, column=0, sticky='ew', padx=20, pady=(13, 4))
        text(info, 'REAL ACCOUNT TOOL', 10, True, BLUE).pack(side='left')
        text(info, '独立于成绩上传 · 只办理票券', 10, color=TEAL).pack(side='right')

        title = ctk.CTkFrame(head, fg_color='transparent'); title.grid(row=1, column=0, sticky='ew', padx=20, pady=(2, 10)); title.grid_columnconfigure(0, weight=1)
        box = ctk.CTkFrame(title, fg_color='transparent'); box.grid(row=0, column=0, sticky='w')
        text(box, '实际账号票券直连', 21, True).pack(anchor='w')
        text(box, '使用正常二维码登录和官服票券接口；只读基线后由本人确认，再单次写入并回读。', 11, color=MUTED).pack(anchor='w', pady=(3, 0))
        actions = ctk.CTkFrame(title, fg_color='transparent'); actions.grid(row=0, column=1, sticky='e')
        self.refresh_button = button(actions, '刷新配置', self.refresh, width=88)
        self.refresh_button.pack(side='left', padx=(0, 6))
        self.check_button = button(actions, '仅检查联网（不扫码）', self.check_connection, width=170)
        self.check_button.pack(side='left')

        summary = ctk.CTkFrame(head, fg_color='#F7F9FD', corner_radius=9); summary.grid(row=2, column=0, sticky='ew', padx=20, pady=(0, 14))
        summary.grid_columnconfigure((0, 1, 2, 3), weight=1)
        self.summary_labels = {}
        for col, (key, caption) in enumerate([('machine', '当前机台'), ('account', '当前账号'), ('resource', '游戏资源'), ('health', '机台联网')]):
            box = ctk.CTkFrame(summary, fg_color='transparent'); box.grid(row=0, column=col, sticky='nsew', padx=12, pady=9)
            text(box, caption, 9, True, MUTED).pack(anchor='w')
            value = text(box, '—', 11, True, INK, anchor='w', justify='left', wraplength=250)
            value.pack(anchor='w', pady=(3, 0))
            self.summary_labels[key] = value

    def _build_body(self):
        self.body = ctk.CTkScrollableFrame(self, fg_color='transparent')
        self.body.grid(row=1, column=0, sticky='nsew')
        self.body.grid_columnconfigure(0, weight=1)

        self.main = ctk.CTkFrame(self.body, fg_color='transparent')
        self.main.grid(row=0, column=0, sticky='ew', pady=(0, 12))
        self.main.grid_columnconfigure((0, 1), weight=1)

        self.ticket_card = card(self.main)
        self.ticket_card.grid(row=0, column=0, sticky='nsew', padx=(0, 10))
        text(self.ticket_card, '选择票种 · 当前客户端全部功能票', 11, True, MUTED).pack(anchor='w', padx=20, pady=(18, 4))
        self.ticket_map = {f"{info['name']}（#{tid}）": tid for tid, info in TICKET_CATALOG.items()}
        default_label = next(label for label, tid in self.ticket_map.items() if tid == DEFAULT_TICKET_ID)
        self.ticket_menu = ctk.CTkOptionMenu(self.ticket_card, values=list(self.ticket_map), command=self.change_ticket,
                                             font=font(12), height=38, dynamic_resizing=False, width=460,
                                             fg_color='#EEF2FD', button_color=BLUE, text_color=INK)
        self.ticket_menu.pack(fill='x', padx=20, pady=(0, 10)); self.ticket_menu.set(default_label)
        self.ticket_name_label = text(self.ticket_card, '', 22, True, anchor='w', justify='left', wraplength=475)
        self.ticket_name_label.pack(anchor='w', padx=20)
        self.ticket_meta_label = text(self.ticket_card, '', 11, color=BLUE, anchor='w', justify='left', wraplength=475)
        self.ticket_meta_label.pack(anchor='w', padx=20, pady=(5, 12))
        spec = ctk.CTkFrame(self.ticket_card, fg_color='#F7F9FD', corner_radius=9)
        spec.pack(fill='x', padx=20, pady=(0, 10))
        for line in [
            '① 先做本地检查与只读机台联网检查，全部通过后才打开扫码窗口。',
            '② 正常扫码登录：先读取账号资料和现有票券列表，此阶段不写入。',
            '③ 弹出最终确认后，才发送一次 UpsertUserChargelogApi 票券写入。',
            '④ 写入后重新读取真实票券列表；成功后使用正常 Logout(type=1) 退出。',
        ]:
            text(spec, line, 11, color=INK, anchor='w', justify='left', wraplength=475).pack(anchor='w', padx=14, pady=5)
        text(self.ticket_card, '账号当前持有任意功能票时不会再次写入；不生成假库存，不改本地存档数据库。', 10, color=AMBER, anchor='w', justify='left', wraplength=475).pack(anchor='w', padx=20, pady=(0, 12))
        self.begin_button = button(self.ticket_card, '开始办理所选票种（检查连通后再准备二维码）', self.begin, True, height=44)
        self.begin_button.pack(fill='x', padx=20, pady=(0, 10))
        self.status = text(self.ticket_card, '尚未开始。点击按钮后才会检查联网；当前没有请求二维码或登录。', 10, color=MUTED, anchor='w', justify='left', wraplength=490)
        self.status.pack(fill='x', padx=20, pady=(0, 6))
        self.progress = ctk.CTkProgressBar(self.ticket_card, height=5, progress_color=BLUE)
        self.progress.pack(fill='x', padx=20, pady=(0, 16)); self.progress.set(0)
        self.change_ticket(default_label)

        self.guide_card = card(self.main)
        self.guide_card.grid(row=0, column=1, sticky='nsew')
        text(self.guide_card, '办理规则', 17, True).pack(anchor='w', padx=20, pady=(18, 8))
        for line in [
            '• 支持当前客户端全部功能票：2～6 倍付费票、活动票、免费票、联动票、每周票与旅行伙伴票。',
            '• 每次办理 1 张；账号当前持有任意功能票时不写入，避免重复购买或状态矛盾。',
            '• 首次未绑定账号时，正常登录成功后绑定；已绑定账号不一致会停止。',
            '• 不自动登录、不自动提交、不自动重试；无效输入不会触发登录或写入。',
            '• 最终确认会列出票种、creditNum、真实昵称、门店、库存变化、购买时间与有效日期。',
            '• 写入只发送一次；成功后回读 GetUserChargeApi，核验库存与日期。',
            '• 每次办理写入独立的账号工具历史；不影响成绩工作台与存档中心。',
        ]:
            text(self.guide_card, line, 11, color=INK, anchor='w', justify='left', wraplength=460).pack(anchor='w', padx=20, pady=4)
        line = ctk.CTkFrame(self.guide_card, height=1, fg_color=LINE); line.pack(fill='x', padx=20, pady=10)
        text(self.guide_card, '本次不包含', 13, True, AMBER).pack(anchor='w', padx=20)
        text(self.guide_card, '歌曲解锁暂缓；不修改成绩、Rating、物品或游玩次数。票券写入失败或回读不一致时，不会伪报成功。', 11, color=MUTED, anchor='w', justify='left', wraplength=460).pack(anchor='w', padx=20, pady=(5, 16))

        self.history_card = card(self.body)
        self.history_card.grid(row=1, column=0, sticky='ew')
        hbar = ctk.CTkFrame(self.history_card, fg_color='transparent'); hbar.pack(fill='x', padx=18, pady=(15, 8))
        text(hbar, '账号工具记录（独立保存）', 16, True).pack(side='left')
        button(hbar, '查看详情', self.history_detail, width=90).pack(side='right')
        button(hbar, '刷新记录', self.refresh_history, width=90).pack(side='right', padx=7)
        box, self.history_tree = grid_table(self.history_card, {
            'time': '时间', 'account': '账号', 'official': '官方昵称', 'ticket': '票种', 'result': '结果',
            'stock': '库存变化', 'logout': '正常退出'}, [135, 125, 110, 185, 185, 85, 75], 6)
        box.pack(fill='both', expand=True, padx=16, pady=(0, 8))
        self.history_tree.bind('<Double-1>', lambda _: self.history_detail())
        self.history_empty = text(self.history_card, '尚无账号工具办理记录；本页不导入其他玩家的历史。', 10, color=MUTED, anchor='w')
        self.history_empty.pack(fill='x', padx=20, pady=(0, 14))

    def _layout(self, event=None):
        if event is not None and event.widget not in (self, getattr(self, '_canvas', None)):
            return
        try:
            width = self.winfo_width() / max(self._get_widget_scaling(), 0.1)
        except Exception:
            width = 1000
        if width <= 2:
            return
        stacked = width < 900
        if self._stacked == stacked:
            return
        self._stacked = stacked
        self.ticket_card.grid_configure(row=0, column=0, columnspan=2 if stacked else 1,
                                        padx=(0, 0) if stacked else (0, 10), pady=(0, 10) if stacked else 0)
        self.guide_card.grid_configure(row=1 if stacked else 0, column=0 if stacked else 1, columnspan=2 if stacked else 1)

    def refresh(self):
        if self._closed:
            return
        summary = self.controller.config_summary()
        machine, account, binding = summary.get('machine') or {}, summary.get('account') or {}, summary.get('binding')
        if machine:
            keychip = str(machine.get('keychip') or '')
            suffix = (' · 序号…' + keychip[-4:]) if keychip else ''
            self.summary_labels['machine'].configure(text=str(machine.get('name') or '未命名') + suffix)
        else:
            self.summary_labels['machine'].configure(text='未配置 · 去设备与设置添加')
        if account:
            mask = (' · …' + str(binding['user_id'])[-4:]) if binding else ' · 尚未绑定'
            self.summary_labels['account'].configure(text=str(account.get('name') or '未命名') + mask)
            if summary.get('binding_error'):
                self.summary_labels['account'].configure(text=str(account.get('name') or '未命名') + ' · 绑定文件需处理')
        else:
            self.summary_labels['account'].configure(text='未配置 · 去设备与设置添加')
        package = summary.get('package') or ''
        self.summary_labels['resource'].configure(text=(Path(package).name + (' · 已配置' if summary.get('package_ok') else ' · 文件不完整')) if package else '未配置 Package 目录')
        health = summary.get('health') or {}
        if health.get('ok'):
            rem = health.get('remaining_seconds')
            ttl = f' · 剩 {max(1, (rem + 59) // 60)} 分钟' if isinstance(rem, int) and rem > 0 else ''
            self.summary_labels['health'].configure(text='正常联网检查有效' + ttl + (' · ' + health['store_name'] if health.get('store_name') else ''))
        else:
            self.summary_labels['health'].configure(text='需刷新：' + str(health.get('error') or '尚未检查')[:26])
        self.refresh_history()
        self._update_controls()
        self.after(30, self._layout)

    def refresh_history(self):
        if self._closed:
            return
        rows = self.controller.load_history()
        self.history_tree.delete(*self.history_tree.get_children()); self.history_rows = {}
        state_text = {'VERIFIED': '已写入并回读通过', 'VERIFIED_LOGOUT_UNCONFIRMED': '回读通过/退出未确认',
                      'ALREADY_HAS_TICKET': '已有本票/未写入', 'ALREADY_HAS_TICKET_LOGOUT_UNCONFIRMED': '已有本票/退出未确认',
                      'ACCOUNT_HAS_OTHER_TICKET': '持有其他票/未写入', 'ACCOUNT_HAS_OTHER_TICKET_LOGOUT_UNCONFIRMED': '持有其他票/退出未确认',
                      'CANCELLED_BEFORE_WRITE': '已取消/未写入', 'CANCELLED_LOGOUT_UNCONFIRMED': '已取消/退出未确认',
                      'ACCEPTED_READBACK_NOT_VERIFIED': '回执成功/回读未确认', 'READBACK_MATCHES_RECEIPT_REJECTED': '回执拒绝/回读有变化',
                      'READBACK_MATCHES_UNCERTAIN_WRITE': '回执未知/回读有变化', 'SERVER_REJECTED': '官服拒绝',
                      'WRITE_NOT_SENT': '写入未发出', 'WRITE_OUTCOME_UNKNOWN': '写入结果未知', 'STOPPED_WITH_ERROR': '未完成/已停止'}
        for i, row in enumerate(rows):
            iid = str(i); self.history_rows[iid] = row
            stock = '—' if row.get('baseline_stock') is None and row.get('after_stock') is None else f'{row.get("baseline_stock", "—")} → {row.get("after_stock", "—")}'
            ticket_label = (row.get('ticket_name') or '—') + (f"（#{row.get('ticket_id')}）" if row.get('ticket_id') is not None else '')
            self.history_tree.insert('', 'end', iid=iid, values=(
                row.get('time', ''), (row.get('account_alias') or '') + ' ' + (row.get('user_mask') or ''),
                row.get('official_name') or '—', ticket_label, state_text.get(row.get('state'), row.get('state') or 'UNKNOWN'),
                stock, '是' if row.get('logout_confirmed') else ('否' if row.get('logout_confirmed') is False else '—')
            ), tags=('alternate',) if i % 2 else ())
        if rows:
            self.history_empty.pack_forget()
        else:
            if not self.history_empty.winfo_manager():
                self.history_empty.pack(fill='x', padx=20, pady=(0, 14))

    def change_ticket(self, value):
        ticket_id = self.ticket_map.get(value, DEFAULT_TICKET_ID)
        info = ticket_info(ticket_id)
        self.current_ticket_id = info['id']
        self.ticket_name_label.configure(text=info['name'])
        self.ticket_meta_label.configure(text=f"票券编号 chargeId {info['id']} · {info['kind_label']} · 数量 1 张 · 有效期 90 天 · creditNum {info['price']}")
        self._update_controls()

    def _update_controls(self):
        enabled = (not self._controller_busy) and (not self._qr_open) and (not self._review_open)
        state = 'normal' if enabled else 'disabled'
        for widget in (self.begin_button, self.check_button, self.refresh_button, self.ticket_menu):
            try:
                widget.configure(state=state)
            except Exception:
                pass

    def _set_busy(self, busy, label=None):
        self._controller_busy = bool(busy)
        if label:
            self.status.configure(text=label, text_color=MUTED)
        if busy:
            self.progress.set(0)
            self.progress.start()
        else:
            self.progress.stop()
        self._update_controls()

    def begin(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        try:
            ticket_id = self.current_ticket_id
            info = ticket_info(ticket_id)
            self._set_busy(True, f'正在为“{info["name"]}”做本地检查与机台联网检查；全部通过后才打开扫码窗口……')
            self.controller.prepare_qr_flow(ticket_id)
        except Exception as error:
            self._set_busy(False, '未开始办理：' + str(error))
            self.status.configure(text_color=RED)
            messagebox.showerror('无法开始办理', str(error) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)

    def check_connection(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        self._set_busy(True, '正在执行只读机台联网检查；不登录玩家，也不请求二维码……')
        self.controller.check_connection()

    def poll(self):
        if self._closed:
            return
        try:
            while True:
                kind, value = self.controller.events.get_nowait()
                if kind == 'busy':
                    # The detailed handlers below own the UI busy state; only keep controller state in sync.
                    self._controller_busy = bool(value)
                    if value:
                        self.progress.start()
                elif kind == 'progress':
                    self.status.configure(text=str(value), text_color=MUTED)
                elif kind == 'phase':
                    mapping = {'login': ('正在认证 / 读取基线', 0.25), 'write': ('正在写入 · 请勿关闭', 0.75),
                               'verify': ('回读 / 正常退出', 0.9)}
                    title, number = mapping.get(value, ('办理中', 0.4))
                    self.progress.stop(); self.progress.set(number)
                    self.status.configure(text='当前阶段：' + title, text_color=MUTED)
                    if value == 'write':
                        self.begin_button.configure(state='disabled')
                elif kind == 'ready_for_qr':
                    self._set_busy(False, '本地检查与机台联网检查通过。现在才需要准备该账号的新鲜二维码。')
                    self.progress.set(0)
                    self.open_qr_dialog(value)
                elif kind == 'connection_ok':
                    store = (value or {}).get('store_name') or ''
                    self._set_busy(False, '只读机台联网检查通过' + ('：' + store if store else '') + '。没有登录玩家、没有请求二维码。')
                    self.progress.set(0)
                    self.refresh()
                elif kind == 'preflight_error':
                    self._set_busy(False, '尚未进入扫码：' + str(value))
                    self.progress.set(0)
                    self.status.configure(text_color=RED)
                    messagebox.showerror('暂时不能进入扫码', str(value) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)
                elif kind == 'review':
                    self.progress.stop(); self.progress.set(0.45)
                    self.status.configure(text='已读取真实账号基线与现有票券；等待本人最终确认，尚未写入。', text_color=AMBER)
                    self.open_review_dialog(value)
                elif kind == 'profiles':
                    try:
                        if hasattr(self.owner, 'refresh_profiles'):
                            self.owner.refresh_profiles()
                    except Exception:
                        pass
                    self.refresh()
                elif kind == 'result':
                    self._close_review_window(decide=False, from_result=True)
                    message = self.controller.result_message(value)
                    self._controller_busy = False; self._qr_open = False
                    self.progress.stop(); self.progress.set(1)
                    ok = value.get('state') in ('VERIFIED', 'ALREADY_HAS_TICKET', 'CANCELLED_BEFORE_WRITE') and value.get('logout_confirmed')
                    self.status.configure(text=message, text_color=TEAL if ok else (RED if value.get('state') in ('STOPPED_WITH_ERROR', 'ACCEPTED_READBACK_NOT_VERIFIED', 'READBACK_MATCHES_RECEIPT_REJECTED', 'SERVER_REJECTED') else AMBER))
                    self.refresh()
                    self.open_result_dialog(value, message)
        except queue.Empty:
            pass
        self.timer = self.after(80, self.poll)

    def _close_review_window(self, decide=None, from_result=False):
        if decide is not None and not from_result:
            self.controller.decide_review(decide)
        win = self._review_window
        self._review_window = None; self._review_open = False; self._review_decided = True
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass
        self._update_controls()

    def open_qr_dialog(self, info):
        if self._closed or self._qr_window is not None:
            return
        selected = info['selected']; account = selected['account']; machine = selected['machine']
        ticket = info.get('ticket') or ticket_info(self.current_ticket_id)
        win = ctk.CTkToplevel(self); self._qr_window = win; self._qr_open = True; self._update_controls()
        win.title('本人授权 · 新鲜登录码仅在本机使用'); win.geometry('700x555'); win.transient(self); win.grab_set(); win.configure(fg_color=BG)
        text(win, '现在才需要新鲜二维码', 23, True).pack(anchor='w', padx=27, pady=(24, 8))
        store = info.get('store_name') or machine.get('expected_store') or '官服门店待响应'
        text(win, '账号：' + account['name'] + ' ' + selected.get('account_mask', '') + '\n机台：' + machine['name'] + ' / ' + store + f"\n目标：{ticket['name']}（chargeId {ticket['id']}，{ticket['kind_label']}，creditNum {ticket['price']}，1 张）", 12, color=MUTED, justify='left').pack(anchor='w', padx=27, pady=(0, 12))
        qr = tk.StringVar()
        entry = ctk.CTkEntry(win, textvariable=qr, show='•', height=44, font=font(13), placeholder_text='粘贴 SGWCMAID 开头的登录码，或从本机图片读取')
        entry.pack(fill='x', padx=27)
        def image():
            path = filedialog.askopenfilename(parent=win, title='选择新鲜登录二维码图片', filetypes=[('图片', '*.png *.jpg *.jpeg *.bmp')])
            if path:
                try:
                    qr.set(self.controller.decode_qr(path))
                except Exception as error:
                    messagebox.showerror('未读码', str(error), parent=win)
        button(win, '从本机二维码图片读取', image, width=220).pack(anchor='w', padx=27, pady=10)
        text(win, '登录码有效期约 10 分钟，不延长、不改写时间戳。\n原扫码网关为 HTTP，存在传输保密限制；票券 API 使用 TLS 验证。\n本步骤只登录并读取基线，尚未写入；下一步仍会单独请求最终确认。', 11, color=AMBER, justify='left').pack(anchor='w', padx=27, pady=8)
        consent = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(win, text='本人授权：正常登录并读取账号资料与现有票券基线（写入前还需再次确认）', variable=consent, font=font(11), text_color=INK, checkbox_width=19, checkbox_height=19).pack(anchor='w', padx=27, pady=10)
        actions = ctk.CTkFrame(win, fg_color='transparent'); actions.pack(fill='x', padx=27, pady=(10, 16))
        def close():
            if win is self._qr_window:
                self._qr_window = None; self._qr_open = False; self._update_controls()
            try:
                win.destroy()
            except tk.TclError:
                pass
        def start():
            if not consent.get():
                messagebox.showwarning('需要本人授权', '请本人勾选授权后再开始正常登录。', parent=win)
                return
            secret = qr.get().strip(); qr.set('')
            if not secret:
                messagebox.showwarning('需要新鲜登录码', '请粘贴登录码或从本机二维码图片读取。', parent=win)
                return
            try:
                self.controller.start_qr(secret, True, ticket['id'])
            except Exception as error:
                messagebox.showerror('未开始登录', str(error), parent=win)
                return
            close()
            self._set_busy(True, '已提交正常登录请求，正在验证登录码并读取基线；尚未写入票券……')
        button(actions, '取消', close, width=100).pack(side='left')
        button(actions, '正常登录并读取票券基线（暂不写入）', start, True, width=300).pack(side='right')
        win.protocol('WM_DELETE_WINDOW', close)
        entry.focus_set()

    def open_review_dialog(self, summary):
        if self._closed or self._review_window is not None:
            return
        win = ctk.CTkToplevel(self); self._review_window = win; self._review_open = True; self._review_decided = False; self._update_controls()
        win.title('最终确认 · 仅提交一次票券写入'); win.geometry('735x630'); win.transient(self); win.grab_set(); win.configure(fg_color=BG)
        text(win, '请核对本次真实账号票券写入', 22, True).pack(anchor='w', padx=27, pady=(24, 5))
        text(win, str(summary.get('account_alias', '')) + ' / ' + str(summary.get('user_mask', '')) + ' / 官方昵称：' + str(summary.get('official_name', '') or '未返回'), 13, color=MUTED).pack(anchor='w', padx=27, pady=(0, 12))
        info = ctk.CTkFrame(win, fg_color=WHITE, corner_radius=10, border_width=1, border_color=LINE); info.pack(fill='x', padx=27, pady=5)
        info.grid_columnconfigure(1, weight=1)
        rows = [
            ('机台 / 门店', str(summary.get('machine_alias', '')) + ' / ' + (str(summary.get('store_name', '')) or '官服门店未返回') + '（序号尾号 ' + str(summary.get('client_id_suffix', '')) + '）'),
            ('目标票券', str(summary.get('ticket_name', '')) + '（chargeId ' + str(summary.get('ticket_id', '')) + '）'),
            ('票种 / 记价', str(summary.get('ticket_kind_label', '')) + ' / creditNum ' + str(summary.get('price', '')) + '（写入流水 price 字段）'),
            ('库存变化', str(summary.get('baseline_stock', 0)) + ' 张 → ' + str(summary.get('expected_stock', 1)) + ' 张'),
            ('购买时间', str(summary.get('purchase_date', ''))),
            ('有效期至', str(summary.get('valid_date', ''))),
            ('写入次数', '仅提交 1 次；已有同类库存时不会写入'),
        ]
        for i, (key, value) in enumerate(rows):
            text(info, key, 11, True, MUTED, anchor='w').grid(row=i, column=0, sticky='nw', padx=(16, 12), pady=8)
            text(info, value, 12, False, INK, anchor='w', justify='left', wraplength=510).grid(row=i, column=1, sticky='w', padx=(0, 14), pady=8)
        warn = ctk.CTkFrame(win, fg_color='#FFF8E8', corner_radius=9); warn.pack(fill='x', padx=27, pady=12)
        text(warn, '确认后：若登录距写入不足约45秒，会先等待冷却；随后只发送一次 UpsertUserChargelogApi 写入，再重新读取 GetUserChargeApi 核对库存和日期并正常退出。\n写入开始后不能取消或重试；若确认期间账号资料/票券列表发生变化，会停止且不写入。', 11, color=AMBER, justify='left', wraplength=640).pack(anchor='w', padx=14, pady=12)
        text(win, '未核对清楚请点“取消，不写入”。', 11, color=MUTED).pack(anchor='w', padx=27, pady=(0, 5))
        actions = ctk.CTkFrame(win, fg_color='transparent'); actions.pack(fill='x', padx=27, pady=(10, 10))
        def decide(value):
            if self._review_decided:
                return
            self._close_review_window(decide=value)
            if value:
                self.status.configure(text='已本人确认：正在发送一次票券写入并回读；请等待正常退出……', text_color=AMBER)
                self.progress.stop(); self.progress.set(0.72)
            else:
                self.status.configure(text='已按本人选择取消写入，正在正常退出本工具会话……', text_color=MUTED)
        button(actions, '取消，不写入', lambda: decide(False), width=150).pack(side='left')
        button(actions, '确认，仅提交这一次', lambda: decide(True), True, width=230).pack(side='right')
        win.protocol('WM_DELETE_WINDOW', lambda: decide(False))

    def open_result_dialog(self, result, message):
        if self._closed:
            return
        win = ctk.CTkToplevel(self); self._result_window = win
        win.title('账号工具结果'); win.geometry('760x590'); win.transient(self); win.configure(fg_color=BG)
        state = result.get('state', 'UNKNOWN')
        good = state in ('VERIFIED', 'ALREADY_HAS_TICKET', 'CANCELLED_BEFORE_WRITE') and result.get('logout_confirmed')
        text(win, '办理结果', 22, True, TEAL if good else BLUE).pack(anchor='w', padx=27, pady=(24, 8))
        text(win, message, 13, True, INK, wraplength=700, justify='left').pack(anchor='w', padx=27, pady=(0, 12))
        readback = ('通过' if result.get('readback_verified') else '未确认') if result.get('ticket_write_attempted') else '未写入，仅读取基线'
        lines = [
            '状态码：' + str(state),
            '账号：' + str(result.get('account_alias', '')) + ' ' + str(result.get('user_mask', '')) + ' / 官方昵称：' + str(result.get('official_name', '') or '未返回'),
            '票券：' + str(result.get('ticket_name', '功能票')) + '（chargeId ' + str(result.get('ticket_id', '—')) + '）',
            '票种 / creditNum：' + str(result.get('ticket_kind_label') or '—') + ' / ' + str(result.get('price') if result.get('price') is not None else '—'),
            '库存：' + str(result.get('baseline_stock', '—')) + ' → ' + str(result.get('after_stock', '—')) + ' 张',
            '购买时间：' + str(result.get('purchase_date') or '—'),
            '有效期至：' + str(result.get('valid_date') or '—'),
            '写入请求是否发出：' + ('是' if result.get('ticket_write_attempted') else '否'),
            '官服回执返回码：' + str(result.get('return_code') if result.get('return_code') is not None else '—'),
            '票券列表回读：' + readback,
            '正常退出：' + ('已确认' if result.get('logout_confirmed') else ('未确认' if result.get('logout_confirmed') is False else '未建立会话')),
            '脱敏回执：' + str(result.get('public_evidence') or '—'),
        ]
        if result.get('held_tickets'):
            held = result['held_tickets']
            lines.insert(5, '当前持有：' + '；'.join(f"{h.get('name', '功能票')} ×{h.get('stock', 0)}" for h in held))
        if result.get('error'):
            lines.append('错误：' + str(result.get('error')))
        box = ctk.CTkTextbox(win, font=font(11), wrap='word', fg_color=WHITE, text_color=INK, border_width=1, border_color=LINE)
        box.pack(fill='both', expand=True, padx=27, pady=8)
        box.insert('1.0', '\n'.join(lines)); box.configure(state='disabled')
        button(win, '知道了', win.destroy, True, width=110).pack(anchor='e', padx=27, pady=(8, 18))

    def history_detail(self):
        selection = self.history_tree.selection()
        if not selection:
            messagebox.showinfo('选择记录', '请先在列表中选中一条账号工具记录。', parent=self)
            return
        row = self.history_rows.get(selection[0])
        if not row:
            return
        win = ctk.CTkToplevel(self); win.title('账号工具记录详情'); win.geometry('720x540'); win.transient(self); win.configure(fg_color=BG)
        text(win, '账号工具记录详情', 20, True).pack(anchor='w', padx=22, pady=(20, 8))
        box = ctk.CTkTextbox(win, font=font(11), wrap='word', fg_color=WHITE, text_color=INK)
        box.pack(fill='both', expand=True, padx=22, pady=(0, 18))
        box.insert('1.0', json.dumps(row, ensure_ascii=False, indent=2)); box.configure(state='disabled')

    def destroy(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.after_cancel(self.timer)
        except Exception:
            pass
        self.controller.close()
        super().destroy()
