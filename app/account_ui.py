"""Modern streamlined UI for the independent real-account ticket tool."""
import json
import queue
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

import theme as th
from account_item_transfer import GENERAL_ITEM_KINDS
from account_tool_service import AccountToolController
from ticket_transfer import DEFAULT_TICKET_ID, ISSUABLE_TICKET_IDS, TICKET_CATALOG, ticket_info


class AccountToolPage(ctk.CTkFrame):
    def __init__(self, parent, owner, page_mode='items'):
        super().__init__(parent, fg_color='transparent')
        self.owner = owner
        self.page_mode = page_mode if page_mode in ('items', 'unlock') else 'items'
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
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        th.configure_treeview(self, 'AccountTool.Treeview', rowheight=36)
        self._build_header()
        self._build_body()
        self.timer = self.after(80, self.poll)
        self.bind('<Configure>', self._layout)
        self.refresh()

    def _build_header(self):
        head = th.card(self, radius=22)
        head.grid(row=0, column=0, sticky='ew', pady=(0, 14))
        head.grid_columnconfigure(0, weight=1)

        top = ctk.CTkFrame(head, fg_color='transparent')
        top.grid(row=0, column=0, sticky='ew', padx=20, pady=(16, 12))
        top.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            top,
            text='',
            image=th.icon('unlock', th.ACCENT, 40) if self.page_mode == 'unlock' else th.ticket_hero_icon(46),
            fg_color='transparent',
        ).grid(row=0, column=0, padx=(0, 14), sticky='w')

        title_box = ctk.CTkFrame(top, fg_color='transparent')
        title_box.grid(row=0, column=1, sticky='w')
        row1 = ctk.CTkFrame(title_box, fg_color='transparent')
        row1.pack(anchor='w')
        page_title = '歌曲解锁' if self.page_mode == 'unlock' else '物品发放'
        pill_text = '实验 · 解锁未实机跑通' if self.page_mode == 'unlock' else '实验 · 票券/里程未实机跑通'
        sub_text = (
            '独立于成绩上传与物品发放 · 仅补写缺失难度权限，绝不改动成绩与游玩次数'
            if self.page_mode == 'unlock' else
            '独立于成绩上传与存档中心 · 功能票办理 / 发放舞里程 / 通用物品只读核查'
        )
        th.label(row1, page_title, 20, True).pack(side='left')
        th.pill(row1, pill_text, th.WARNING, th.WARNING_SOFT, size=10, height=24).pack(side='left', padx=(10, 0))
        th.label(title_box, sub_text, 11, color=th.MUTED).pack(anchor='w', pady=(3, 0))

        actions = ctk.CTkFrame(top, fg_color='transparent')
        actions.grid(row=0, column=2, sticky='e')
        self.refresh_button = th.button(actions, '刷新', self.refresh, variant='subtle', width=76, height=36)
        self.refresh_button.pack(side='left', padx=(0, 8))
        self.check_button = th.button(actions, '仅检查联网', self.check_connection, variant='soft', width=122, height=36)
        self.check_button.pack(side='left')

        # Soft-Flat 3-Tile Status Strip (账号随扫码自动识别，无需提前配置)
        summary = th.soft_panel(head, radius=16, fg=th.SURFACE_TINT)
        summary.grid(row=1, column=0, sticky='ew', padx=20, pady=(0, 16))
        summary.grid_columnconfigure((0, 1, 2), weight=1)
        self.summary_labels = {}
        for col, (key, caption) in enumerate([('machine', '当前机台'), ('resource', '游戏资源'), ('health', '机台联网')]):
            box = ctk.CTkFrame(summary, fg_color='transparent')
            box.grid(row=0, column=col, sticky='nsew', padx=14, pady=10)
            th.label(box, caption, 10, True, th.MUTED).pack(anchor='w')
            value = th.label(box, '—', 11, True, th.INK, anchor='w', justify='left', wraplength=280)
            value.pack(anchor='w', pady=(3, 0))
            self.summary_labels[key] = value

    def _build_body(self):
        self.body = th.scroll_frame(self)
        self.body.grid(row=1, column=0, sticky='nsew')
        self.body.grid_columnconfigure(0, weight=1)

        self.main = ctk.CTkFrame(self.body, fg_color='transparent')
        self.main.grid(row=0, column=0, sticky='ew', pady=(0, 14))
        self.main.grid_columnconfigure((0, 1), weight=1)

        # Left: Primary Action Card (Items mode OR standalone Song Unlock mode)
        self.ticket_card = th.card(self.main, radius=22)
        self.ticket_card.grid(row=0, column=0, sticky='nsew', padx=(0, 12))

        if self.page_mode == 'items':
            self.mode_tabs = ctk.CTkSegmentedButton(
                self.ticket_card,
                values=['功能票办理', '发放舞里程', '通用物品查询'],
                command=self._switch_mode,
                font=th.font(11, True),
                height=36,
                corner_radius=18,
                fg_color=th.INPUT_BG,
                selected_color=th.ACCENT,
                selected_hover_color=th.ACCENT_HOVER,
                unselected_color=th.INPUT_BG,
                unselected_hover_color='#E2E7FA',
                text_color=th.INK_SOFT,
            )
            self.mode_tabs.pack(fill='x', padx=20, pady=(18, 12))
            self.mode_tabs.set('功能票办理')
            th.refresh_segmented_contrast(self.mode_tabs)
        else:
            self.mode_tabs = None
            th.label(self.ticket_card, '歌曲权限解锁与状态核查', 16, True).pack(anchor='w', padx=20, pady=(18, 8))

        self.mode_container = ctk.CTkFrame(self.ticket_card, fg_color='transparent')
        self.mode_container.pack(fill='x')

        # ── Mode 1: Ticket Issuance ──
        self.ticket_panel = ctk.CTkFrame(self.mode_container, fg_color='transparent')
        th.label(self.ticket_panel, f'选择功能票种（{len(TICKET_CATALOG)} 种）', 11, True, th.MUTED).pack(anchor='w', padx=20, pady=(2, 8))
        self.ticket_map = {f"{info['name']}（#{tid}）": tid for tid, info in TICKET_CATALOG.items()}
        default_label = next(lbl for lbl, tid in self.ticket_map.items() if tid == DEFAULT_TICKET_ID)
        self.ticket_menu = th.option_menu(
            self.ticket_panel,
            values=list(self.ticket_map),
            command=self.change_ticket,
            height=40,
            dynamic_resizing=False,
            width=440,
        )
        self.ticket_menu.pack(fill='x', padx=20, pady=(0, 12))
        self.ticket_menu.set(default_label)

        preview = th.soft_panel(self.ticket_panel, radius=18, fg=th.ACCENT_TINT)
        preview.pack(fill='x', padx=20, pady=(0, 14))
        self.ticket_name_label = th.label(preview, '', 19, True, th.INK, anchor='w', justify='left', wraplength=450)
        self.ticket_name_label.pack(anchor='w', padx=16, pady=(14, 4))
        self.ticket_meta_label = th.label(preview, '', 11, True, th.ACCENT, anchor='w', justify='left', wraplength=450)
        self.ticket_meta_label.pack(anchor='w', padx=16, pady=(0, 14))

        self.begin_button = th.button(
            self.ticket_panel,
            '开始办理所选票种（先检查连通再扫码）',
            self.begin,
            variant='primary',
            height=44,
            size=13,
            icon_name='arrow',
        )
        self.begin_button.pack(fill='x', padx=20, pady=(0, 10))

        # ── Mode 2: Real-Account maiMILE Grant & Read-Only Query ──
        self.mile_panel = ctk.CTkFrame(self.mode_container, fg_color='transparent')
        th.label(self.mile_panel, '发放舞里程数量（1～99999，自动按 99999 封顶）', 11, True, th.MUTED).pack(anchor='w', padx=20, pady=(2, 8))
        self.mile_amount = tk.StringVar(value='5000')
        self.mile_entry = th.entry(self.mile_panel, textvariable=self.mile_amount, placeholder='输入发放数量，例如 5000', height=40, size=13)
        self.mile_entry.pack(fill='x', padx=20, pady=(0, 10))
        presets = ctk.CTkFrame(self.mile_panel, fg_color='transparent')
        presets.pack(fill='x', padx=20, pady=(0, 12))
        for amt in (1000, 5000, 10000, 50000):
            th.button(presets, f'+{amt}', lambda v=amt: self.mile_amount.set(str(v)), variant='soft', width=76, height=30, size=11).pack(side='left', padx=(0, 6))
        mile_tip = th.soft_panel(self.mile_panel, radius=16, fg=th.ACCENT_TINT)
        mile_tip.pack(fill='x', padx=20, pady=(0, 12))
        th.label(
            mile_tip,
            '舞里程（maiMILE · itemKind 13）\n扫码先读取当前余额，弹出人工确认后经 UpsertUserAllApi 单次写入并回读，绝不改动成绩与次数。',
            11,
            color=th.INK_SOFT,
            anchor='w',
            justify='left',
            wraplength=430,
        ).pack(anchor='w', padx=14, pady=10)
        m_actions = ctk.CTkFrame(self.mile_panel, fg_color='transparent')
        m_actions.pack(fill='x', padx=20, pady=(0, 10))
        m_actions.grid_columnconfigure(0, weight=1)
        self.mile_grant_button = th.button(
            m_actions,
            '开始发放舞里程（先检查连通再扫码）',
            self.begin_mile_grant,
            variant='primary',
            height=42,
            size=13,
            icon_name='arrow',
        )
        self.mile_grant_button.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.mile_query_button = th.button(
            m_actions,
            '仅查余额',
            self.begin_mile_query,
            variant='subtle',
            width=96,
            height=42,
            size=12,
        )
        self.mile_query_button.grid(row=0, column=1)

        # ── Mode 3 (Items Page): General Item Read-Only Query ──
        self.item_panel = ctk.CTkFrame(self.mode_container, fg_color='transparent')
        th.label(self.item_panel, '选择物品类型与编号（仅只读核查当前库存与预览增量）', 11, True, th.MUTED).pack(anchor='w', padx=20, pady=(2, 8))
        self.item_kind_map = {f'{label}（itemKind {kind}）': kind for kind, label in GENERAL_ITEM_KINDS.items()}
        self.item_kind_menu = th.option_menu(
            self.item_panel,
            values=list(self.item_kind_map),
            height=38,
            dynamic_resizing=False,
            width=440,
        )
        self.item_kind_menu.pack(fill='x', padx=20, pady=(0, 10))
        self.item_kind_menu.set(next(iter(self.item_kind_map)))
        item_inputs = ctk.CTkFrame(self.item_panel, fg_color='transparent')
        item_inputs.pack(fill='x', padx=20, pady=(0, 10))
        item_inputs.grid_columnconfigure((0, 1), weight=1)
        self.general_item_id = tk.StringVar()
        self.general_item_stock = tk.StringVar(value='1')
        id_box = ctk.CTkFrame(item_inputs, fg_color='transparent')
        id_box.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        th.label(id_box, '物品 ID（1～9999999）', 10, True, th.MUTED).pack(anchor='w', pady=(0, 4))
        th.entry(id_box, textvariable=self.general_item_id, placeholder='例如 1001', height=38, size=12).pack(fill='x')
        st_box = ctk.CTkFrame(item_inputs, fg_color='transparent')
        st_box.grid(row=0, column=1, sticky='ew')
        th.label(st_box, '预览数量（1～99999）', 10, True, th.MUTED).pack(anchor='w', pady=(0, 4))
        th.entry(st_box, textvariable=self.general_item_stock, placeholder='1', height=38, size=12).pack(fill='x')
        item_tip = th.soft_panel(self.item_panel, radius=14, fg=th.ACCENT_TINT)
        item_tip.pack(fill='x', padx=20, pady=(0, 12))
        th.label(
            item_tip,
            '支持姓名框/称号/头像/礼物/旅行伙伴/搭档/背景/亲密度道具/钥匙的实时只读核查（不发送写入请求）。',
            10,
            color=th.INK_SOFT,
            anchor='w',
            justify='left',
            wraplength=430,
        ).pack(anchor='w', padx=14, pady=9)
        self.item_query_button = th.button(
            self.item_panel,
            '扫码只读核查该物品持有状态',
            self.begin_item_query,
            variant='primary',
            height=42,
            size=13,
            icon_name='arrow',
        )
        self.item_query_button.pack(fill='x', padx=20, pady=(0, 10))

        # ── Mode 4 (Standalone Unlock Page): Real-Account Song Unlock & Read-Only Query ──
        self.unlock_panel = ctk.CTkFrame(self.mode_container, fg_color='transparent')
        th.label(self.unlock_panel, '选择要解锁的曲目（仅写入缺失难度，已解锁不重复写）', 11, True, th.MUTED).pack(anchor='w', padx=20, pady=(2, 8))
        pick_row = ctk.CTkFrame(self.unlock_panel, fg_color='transparent')
        pick_row.pack(fill='x', padx=20, pady=(0, 6))
        self.unlock_music_id = tk.StringVar()
        self.unlock_id_entry = th.entry(pick_row, textvariable=self.unlock_music_id, placeholder='输入歌曲资源 ID 或点击右侧选曲', height=40, size=13)
        self.unlock_id_entry.pack(side='left', fill='x', expand=True)
        self.unlock_pick_button = th.button(pick_row, '选曲', self._open_song_picker, variant='soft', width=76, height=40)
        self.unlock_pick_button.pack(side='right', padx=(8, 0))
        self.unlock_song_title = th.label(self.unlock_panel, '未匹配曲库编号；可从曲库选择或手填 ID', 11, color=th.MUTED, anchor='w', justify='left', wraplength=440)
        self.unlock_song_title.pack(anchor='w', padx=22, pady=(2, 8))
        self.unlock_music_id.trace_add('write', self._update_unlock_song_title)
        diff_row = ctk.CTkFrame(self.unlock_panel, fg_color='transparent')
        diff_row.pack(fill='x', padx=20, pady=(0, 12))
        th.pill(diff_row, '含乐曲本体 (itemKind 5)', th.SUCCESS, th.SUCCESS_SOFT, size=10, height=26).pack(side='left')
        self.unlock_master = tk.BooleanVar(value=True)
        self.unlock_remaster = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(diff_row, text='MASTER', variable=self.unlock_master, font=th.font(11, True), text_color=th.INK, fg_color=th.ACCENT, checkbox_width=18, checkbox_height=18, width=90).pack(side='left', padx=(12, 0))
        ctk.CTkCheckBox(diff_row, text='Re:MASTER', variable=self.unlock_remaster, font=th.font(11, True), text_color=th.INK, fg_color=th.ACCENT, checkbox_width=18, checkbox_height=18, width=106).pack(side='left', padx=(8, 0))
        u_actions = ctk.CTkFrame(self.unlock_panel, fg_color='transparent')
        u_actions.pack(fill='x', padx=20, pady=(0, 10))
        u_actions.grid_columnconfigure(0, weight=1)
        self.song_unlock_button = th.button(
            u_actions,
            '开始解锁所选歌曲（先检查连通再扫码）',
            self.begin_song_unlock,
            variant='primary',
            height=42,
            size=13,
            icon_name='arrow',
        )
        self.song_unlock_button.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.song_query_button = th.button(
            u_actions,
            '仅查状态',
            self.begin_song_query,
            variant='subtle',
            width=96,
            height=42,
            size=12,
        )
        self.song_query_button.grid(row=0, column=1)

        # Shared status & progress footer
        self.status = th.label(
            self.ticket_card,
            '就绪 · 点击后先做本地与只读联网检查，不会提前请求二维码。',
            11,
            color=th.MUTED,
            anchor='w',
            justify='left',
            wraplength=470,
        )
        self.status.pack(fill='x', padx=20, pady=(2, 8))
        self.progress = ctk.CTkProgressBar(self.ticket_card, height=5, corner_radius=3, progress_color=th.ACCENT, fg_color=th.INPUT_BG)
        self.progress.pack(fill='x', padx=20, pady=(0, 18))
        self.progress.set(0)
        if self.page_mode == 'unlock':
            self.unlock_panel.pack(fill='x')
        else:
            self.ticket_panel.pack(fill='x')
        self.change_ticket(default_label)

        # Right: Clean 4-Step Flow & Safety Guard Card (dynamically reflects selected mode)
        self.guide_card = th.card(self.main, radius=22)
        self.guide_card.grid(row=0, column=1, sticky='nsew')
        th.label(self.guide_card, '执行流程与安全边界', 16, True).pack(anchor='w', padx=20, pady=(18, 10))

        self._guide_step_labels = []
        for num in ('01', '02', '03', '04'):
            row = th.soft_panel(self.guide_card, radius=14, fg=th.SURFACE_TINT)
            row.pack(fill='x', padx=20, pady=4)
            inner = ctk.CTkFrame(row, fg_color='transparent')
            inner.pack(fill='x', padx=12, pady=8)
            th.pill(inner, num, th.ACCENT, th.ACCENT_SOFT, size=10, height=24).pack(side='left', anchor='n', pady=(1, 0))
            txt = ctk.CTkFrame(inner, fg_color='transparent')
            txt.pack(side='left', fill='x', expand=True, padx=(10, 0))
            t_lbl = th.label(txt, '', 12, True, th.INK)
            t_lbl.pack(anchor='w')
            d_lbl = th.label(txt, '', 10, color=th.MUTED, anchor='w', justify='left', wraplength=375)
            d_lbl.pack(anchor='w')
            self._guide_step_labels.append((t_lbl, d_lbl))
        self._update_guide_steps('歌曲解锁' if self.page_mode == 'unlock' else '功能票办理')

        notice = th.soft_panel(self.guide_card, radius=14, fg=th.WARNING_SOFT)
        notice.pack(fill='x', padx=20, pady=(10, 18))
        th.label(
            notice,
            '提示：票券办理、舞里程发放与歌曲解锁均为实验功能，尚未经官服端到端实机跑通；不自动重试、不伪造库存，使用风险自负。',
            10,
            color=th.WARNING,
            anchor='w',
            justify='left',
            wraplength=420,
        ).pack(anchor='w', padx=14, pady=10)

        # Bottom: History Table Card
        self.history_card = th.card(self.body, radius=22)
        self.history_card.grid(row=1, column=0, sticky='ew')
        hbar = ctk.CTkFrame(self.history_card, fg_color='transparent')
        hbar.pack(fill='x', padx=20, pady=(16, 10))
        th.label(hbar, '解锁记录' if self.page_mode == 'unlock' else '发放记录', 16, True).pack(side='left')
        if self.page_mode == 'items':
            self.history_filter = ctk.CTkSegmentedButton(
                hbar,
                values=['全部', '功能票', '舞里程', '通用物品'],
                command=self._change_history_filter,
                font=th.font(10, True),
                height=30,
                corner_radius=15,
                fg_color=th.INPUT_BG,
                selected_color=th.ACCENT,
                selected_hover_color=th.ACCENT_HOVER,
                unselected_color=th.INPUT_BG,
                unselected_hover_color='#E2E7FA',
                text_color=th.INK_SOFT,
            )
            self.history_filter.pack(side='left', padx=(14, 0))
            self.history_filter.set('全部')
            th.refresh_segmented_contrast(self.history_filter)
        else:
            self.history_filter = None
        th.button(hbar, '查看详情', self.history_detail, variant='soft', width=86, height=32, size=11).pack(side='right')
        th.button(hbar, '打开回执', self.open_history_evidence, variant='subtle', width=86, height=32, size=11).pack(side='right', padx=(0, 6))
        th.button(hbar, '刷新', self.refresh_history, variant='ghost', width=62, height=32, size=11).pack(side='right', padx=(0, 6))

        box, self.history_tree = th.styled_table(
            self.history_card,
            {'time': '时间', 'account': '账号', 'official': '官方昵称', 'ticket': '操作 / 目标', 'result': '结果', 'stock': '内容 / 库存', 'logout': '退出'},
            [135, 125, 110, 190, 180, 110, 65],
            height=6,
            style_name='AccountTool.Treeview',
            hscroll=True,
        )
        box.pack(fill='both', expand=True, padx=20, pady=(0, 8))
        self.history_tree.bind('<Double-1>', lambda _: self.history_detail())
        self.history_empty = th.label(self.history_card, '暂无办理记录。', 11, color=th.MUTED, anchor='w')
        self.history_empty.pack(fill='x', padx=20, pady=(0, 16))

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
        self.ticket_card.grid_configure(
            row=0, column=0, columnspan=2 if stacked else 1,
            padx=(0, 0) if stacked else (0, 10), pady=(0, 10) if stacked else 0,
        )
        self.guide_card.grid_configure(
            row=1 if stacked else 0, column=0 if stacked else 1, columnspan=2 if stacked else 1,
        )

    def refresh(self):
        if self._closed:
            return
        summary = self.controller.config_summary()
        machine = summary.get('machine') or {}
        if machine:
            keychip = str(machine.get('keychip') or '')
            suffix = (' · …' + keychip[-4:]) if keychip else ''
            self.summary_labels['machine'].configure(text=str(machine.get('name') or '未命名') + suffix, text_color=th.INK)
        else:
            self.summary_labels['machine'].configure(text='未配置', text_color=th.WARNING)
        package = summary.get('package') or ''
        if package:
            ok_pkg = summary.get('package_ok')
            self.summary_labels['resource'].configure(
                text=Path(package).name + (' · 正常' if ok_pkg else ' · 不完整'),
                text_color=th.SUCCESS if ok_pkg else th.DANGER,
            )
        else:
            self.summary_labels['resource'].configure(text='未配置 Package 目录', text_color=th.WARNING)
        health = summary.get('health') or {}
        if health.get('ok'):
            rem = health.get('remaining_seconds')
            ttl = f' · 剩 {max(1, (rem + 59) // 60)} 分钟' if isinstance(rem, int) and rem > 0 else ''
            store = (' · ' + health['store_name']) if health.get('store_name') else ''
            self.summary_labels['health'].configure(text='已连通' + ttl + store, text_color=th.SUCCESS)
        else:
            self.summary_labels['health'].configure(text='需刷新 · ' + str(health.get('error') or '未检查')[:22], text_color=th.MUTED)
        self.refresh_history()
        self._update_controls()
        self.after(30, self._layout)

    def _change_history_filter(self, _value=None):
        th.refresh_segmented_contrast(self.history_filter)
        self.refresh_history()

    def refresh_history(self):
        if self._closed:
            return
        all_rows = self.controller.load_history()
        if self.page_mode == 'unlock':
            rows = [r for r in all_rows if r.get('action') in ('unlock_song', 'inspect_song')]
        else:
            want = self.history_filter.get() if self.history_filter is not None else '全部'
            if want == '功能票':
                rows = [r for r in all_rows if r.get('action', 'grant_ticket') == 'grant_ticket']
            elif want == '舞里程':
                rows = [r for r in all_rows if r.get('action') in ('grant_mile', 'inspect_mile')]
            elif want == '通用物品':
                rows = [r for r in all_rows if r.get('action') in ('grant_item', 'inspect_item')]
            else:
                rows = [r for r in all_rows if r.get('action') not in ('unlock_song', 'inspect_song')]
        self.history_tree.delete(*self.history_tree.get_children())
        self.history_rows = {}
        state_text = {
            'VERIFIED': '已写入并回读通过', 'VERIFIED_LOGOUT_UNCONFIRMED': '回读通过/退出未确认',
            'READ_OK': '只读查询成功', 'READ_OK_LOGOUT_UNCONFIRMED': '只读查询成功/退出未确认',
            'ALREADY_HAS_TICKET': '已有本票/未写入', 'ALREADY_HAS_TICKET_LOGOUT_UNCONFIRMED': '已有本票/退出未确认',
            'ALREADY_AT_CAP': '已达上限/未写入', 'ALREADY_AT_CAP_LOGOUT_UNCONFIRMED': '已达上限/退出未确认',
            'ALREADY_UNLOCKED': '均已解锁/未写入', 'ALREADY_UNLOCKED_LOGOUT_UNCONFIRMED': '均已解锁/退出未确认',
            'ACCOUNT_HAS_OTHER_TICKET': '持有其他票/未写入', 'ACCOUNT_HAS_OTHER_TICKET_LOGOUT_UNCONFIRMED': '持有其他票/退出未确认',
            'CANCELLED_BEFORE_WRITE': '已取消/未写入', 'CANCELLED_LOGOUT_UNCONFIRMED': '已取消/退出未确认',
            'ACCEPTED_READBACK_NOT_VERIFIED': '回执成功/回读未确认', 'READBACK_MATCHES_RECEIPT_REJECTED': '回执拒绝/回读有变化',
            'READBACK_MATCHES_UNCERTAIN_WRITE': '回执未知/回读有变化', 'SERVER_REJECTED': '官服拒绝',
            'WRITE_NOT_SENT': '写入未发出', 'WRITE_OUTCOME_UNKNOWN': '写入结果未知', 'STOPPED_WITH_ERROR': '未完成/已停止',
        }
        for i, row in enumerate(rows):
            iid = str(i)
            self.history_rows[iid] = row
            if row.get('action') in ('inspect_mile', 'inspect_song', 'inspect_item', 'grant_mile', 'unlock_song', 'grant_item'):
                stock = row.get('after_summary') or row.get('before_summary') or '—'
                ticket_label = row.get('target_label') or row.get('action')
            else:
                stock = '—' if row.get('baseline_stock') is None and row.get('after_stock') is None else f'{row.get("baseline_stock", "—")} → {row.get("after_stock", "—")}'
                ticket_label = (row.get('ticket_name') or '—') + (f"（#{row.get('ticket_id')}）" if row.get('ticket_id') is not None else '')
            self.history_tree.insert('', 'end', iid=iid, values=(
                row.get('time', ''),
                row.get('user_mask') or row.get('account_alias') or '—',
                row.get('official_name') or '—',
                ticket_label,
                state_text.get(row.get('state'), row.get('state') or 'UNKNOWN'),
                stock,
                '是' if row.get('logout_confirmed') else ('否' if row.get('logout_confirmed') is False else '—'),
            ), tags=('alternate',) if i % 2 else ())
        if rows:
            self.history_empty.pack_forget()
        elif not self.history_empty.winfo_manager():
            self.history_empty.pack(fill='x', padx=20, pady=(0, 16))

    def _update_guide_steps(self, mode):
        presets = {
            '发放舞里程': [
                ('连通检查', '先校验本地通信参数与只读机台状态，不通过不扫码。'),
                ('扫码读余额', '正常登录后仅查询现有舞里程余额（itemKind 13）；已达 99999 即停。'),
                ('人工确认', '核对真实昵称、当前余额与封顶后的目标值，取消则安全退出。'),
                ('单次写入回读', '冷却后经 UpsertUserAllApi 仅写 userItemList 并回读核验，不改成绩。'),
            ],
            '歌曲解锁': [
                ('连通检查', '先校验本地通信参数与只读机台状态，不通过不扫码。'),
                ('扫码读解锁态', '正常登录后查询目标曲目现有权限（itemKind 5/6/7）；均已解锁即停。'),
                ('人工确认', '核对曲目编号、缺失难度列表与真实昵称，取消则安全退出。'),
                ('单次写入回读', '冷却后仅补写缺失权限项并回读核验，绝不修改成绩或游玩次数。'),
            ],
            '通用物品查询': [
                ('连通检查', '先校验本地通信参数与只读机台状态，不通过不扫码。'),
                ('扫码读库存', '正常登录后仅查询目标分类物品库存（GetUserItemApi），不写入。'),
                ('本地预览', '核对当前持有状态与目标数量预览，绝不向服务器发送修改请求。'),
                ('安全退出', '读取完成后自动正常退出玩家会话并保存脱敏只读回执。'),
            ],
            '功能票办理': [
                ('连通检查', '先校验本地通信参数与只读机台状态，不通过不扫码。'),
                ('扫码读基线', '正常登录后仅读取账号与现有票券；已持有任意票即停。'),
                ('人工确认', '核对真实昵称、票种、creditNum 与有效期，取消则退出。'),
                ('单次写入回读', '45 秒冷却后仅发一次请求，以票券列表回读为准并正常退出。'),
            ],
        }
        items = presets.get(mode, presets['功能票办理'])
        for (t_lbl, d_lbl), (title, desc) in zip(getattr(self, '_guide_step_labels', ()), items):
            t_lbl.configure(text=title)
            d_lbl.configure(text=desc)

    def _switch_mode(self, value):
        if self.mode_tabs is not None:
            th.refresh_segmented_contrast(self.mode_tabs)
        for p in (self.ticket_panel, self.mile_panel, self.item_panel, self.unlock_panel):
            p.pack_forget()
        if value in ('发放舞里程', '舞里程查询'):
            self.mile_panel.pack(fill='x')
            self._update_guide_steps('发放舞里程')
        elif value in ('通用物品查询', '物品查询'):
            self.item_panel.pack(fill='x')
            self._update_guide_steps('通用物品查询')
        elif value in ('歌曲解锁', '歌曲解锁查询'):
            self.unlock_panel.pack(fill='x')
            self._update_guide_steps('歌曲解锁')
        else:
            self.ticket_panel.pack(fill='x')
            self._update_guide_steps('功能票办理')

    def _update_unlock_song_title(self, *_):
        raw = self.unlock_music_id.get().strip()
        row = self.owner.service.by_id.get(int(raw)) if (raw.isascii() and raw.isdigit()) else None
        self.unlock_song_title.configure(
            text=f"已匹配曲目：{row['title']}（ID {row['music_id']}）" if row else '未匹配曲库编号；可从曲库选择或手填 ID',
            text_color=th.ACCENT if row else th.MUTED,
        )

    def _open_song_picker(self):
        win = ctk.CTkToplevel(self)
        win.title('选择曲目')
        win.geometry('720x560')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)
        entry = th.entry(win, placeholder='搜索曲名、资源 ID、动画 ID 或艺术家', height=38, radius=19)
        entry.pack(fill='x', padx=20, pady=(16, 10))
        frame, view = th.styled_table(win, {'id': '资源ID', 'kind': '类型', 'name': '曲名'}, [90, 75, 470], height=11, style_name='AccountTool.Treeview')
        frame.pack(fill='both', expand=True, padx=20, pady=(0, 12))
        mapping = {}

        def refresh(*_):
            view.delete(*view.get_children())
            mapping.clear()
            for i, row in enumerate(self.owner.service.search(entry.get())):
                key = str(row['music_id'])
                mapping[key] = row
                view.insert('', 'end', iid=key, values=[key, '宴' if row['music_id'] >= 100000 else 'DX' if row['music_id'] >= 10000 else 'STD', row['title']], tags=('alternate',) if i % 2 else ())

        def selected(*_):
            values = view.selection()
            if values:
                self.unlock_music_id.set(str(mapping[values[0]]['music_id']))
                win.destroy()

        entry.bind('<KeyRelease>', refresh)
        view.bind('<Double-1>', selected)
        view.bind('<Return>', selected)
        th.button(win, '选择此曲目', selected, variant='primary', width=128).pack(anchor='e', padx=20, pady=(0, 16))
        refresh()
        entry.focus_set()

    def change_ticket(self, value):
        ticket_id = self.ticket_map.get(value, DEFAULT_TICKET_ID)
        info = ticket_info(ticket_id)
        self.current_ticket_id = info['id']
        self.ticket_name_label.configure(text=info['name'])
        issuable = info['id'] in ISSUABLE_TICKET_IDS
        suffix = '' if issuable else ' · 仅查询（暂不开放实机发放）'
        self.ticket_meta_label.configure(
            text=f"chargeId {info['id']} · {info['kind_label']} · 1 张 · 90 天 · creditNum {info['price']}{suffix}",
            text_color=th.ACCENT if issuable else th.WARNING,
        )
        self._update_controls()

    def _update_controls(self):
        enabled = (not self._controller_busy) and (not self._qr_open) and (not self._review_open)
        state = 'normal' if enabled else 'disabled'
        for widget in (self.begin_button, self.mile_grant_button, self.mile_query_button, self.item_query_button, self.song_unlock_button, self.song_query_button, self.check_button, self.refresh_button, self.ticket_menu, self.item_kind_menu, self.mode_tabs):
            if widget is None:
                continue
            try:
                widget.configure(state=state)
            except Exception:
                pass

    def _set_busy(self, busy, label_text=None):
        self._controller_busy = bool(busy)
        if label_text:
            self.status.configure(text=label_text, text_color=th.MUTED)
        if busy:
            self.progress.set(0)
            self.progress.start()
        else:
            self.progress.stop()
        self._update_controls()

    def begin(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        if getattr(self.owner, 'demo', False) and '--factory-test' not in __import__('sys').argv:
            self.owner.toast('演示模式禁止联网和办理。')
            return
        try:
            ticket_id = self.current_ticket_id
            info = ticket_info(ticket_id)
            self._set_busy(True, f'正在为「{info["name"]}」做本地与联网检查……')
            self.controller.prepare_qr_flow(ticket_id)
        except Exception as error:
            self._set_busy(False, '未开始办理：' + str(error))
            self.status.configure(text_color=th.DANGER)
            messagebox.showerror('无法开始办理', str(error) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)

    def begin_mile_grant(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        if getattr(self.owner, 'demo', False):
            self.owner.toast('演示模式禁止联网和发放。')
            return
        try:
            raw = self.mile_amount.get().strip()
            if not (raw.isascii() and raw.isdigit()):
                raise ValueError('舞里程发放数量必须是 1 至 99999 的正整数')
            amount = int(raw)
            self._set_busy(True, f'正在为发放舞里程（+{amount}）做本地与联网检查……')
            self.controller.prepare_action_flow('grant_mile', {'amount': amount})
        except Exception as error:
            self._set_busy(False, '未开始发放：' + str(error))
            self.status.configure(text_color=th.DANGER)
            messagebox.showerror('无法开始发放', str(error) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)

    def begin_mile_query(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        if getattr(self.owner, 'demo', False):
            self.owner.toast('演示模式禁止联网查询。')
            return
        try:
            raw = self.mile_amount.get().strip()
            if not (raw.isascii() and raw.isdigit()):
                raise ValueError('舞里程预览增量必须是 1 至 99999 的正整数')
            amount = int(raw)
            self._set_busy(True, f'正在为舞里程查询（+{amount} 预览）做本地与联网检查……')
            self.controller.prepare_inspection_flow('inspect_mile', {'amount': amount})
        except Exception as error:
            self._set_busy(False, '未开始查询：' + str(error))
            self.status.configure(text_color=th.DANGER)
            messagebox.showerror('无法开始查询', str(error) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)

    def begin_item_query(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        if getattr(self.owner, 'demo', False):
            self.owner.toast('演示模式禁止联网查询。')
            return
        try:
            item_kind = self.item_kind_map[self.item_kind_menu.get()]
            raw_id = self.general_item_id.get().strip()
            raw_stock = self.general_item_stock.get().strip()
            if not (raw_id.isascii() and raw_id.isdigit()):
                raise ValueError('物品 ID 必须是 1 至 9999999 的正整数')
            if not (raw_stock.isascii() and raw_stock.isdigit()):
                raise ValueError('预览数量必须是 1 至 99999 的正整数')
            item_id = int(raw_id)
            stock = int(raw_stock)
            kind_name = GENERAL_ITEM_KINDS[item_kind]
            self._set_busy(True, f'正在为{kind_name} #{item_id} 只读查询做本地与联网检查……')
            self.controller.prepare_inspection_flow('inspect_item', {'item_kind': item_kind, 'item_id': item_id, 'stock': stock, 'item_name': f'{kind_name} #{item_id}'})
        except Exception as error:
            self._set_busy(False, '未开始查询：' + str(error))
            self.status.configure(text_color=th.DANGER)
            messagebox.showerror('无法开始查询', str(error) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)

    def begin_song_unlock(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        if getattr(self.owner, 'demo', False):
            self.owner.toast('演示模式禁止联网和解锁。')
            return
        try:
            raw = self.unlock_music_id.get().strip()
            if not (raw.isascii() and raw.isdigit()):
                raise ValueError('请填写有效歌曲资源 ID 或从曲库选曲')
            mid = int(raw)
            kinds = ['music'] + (['master'] if self.unlock_master.get() else []) + (['remaster'] if self.unlock_remaster.get() else [])
            row = self.owner.service.by_id.get(mid)
            title = row['title'] if row else ''
            self._set_busy(True, f'正在为歌曲 #{mid} 解锁做本地与联网检查……')
            self.controller.prepare_action_flow('unlock_song', {'music_id': mid, 'kinds': kinds, 'music_title': title})
        except Exception as error:
            self._set_busy(False, '未开始解锁：' + str(error))
            self.status.configure(text_color=th.DANGER)
            messagebox.showerror('无法开始解锁', str(error) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)

    def begin_song_query(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        if getattr(self.owner, 'demo', False):
            self.owner.toast('演示模式禁止联网查询。')
            return
        try:
            raw = self.unlock_music_id.get().strip()
            if not (raw.isascii() and raw.isdigit()):
                raise ValueError('请填写有效歌曲资源 ID 或从曲库选曲')
            mid = int(raw)
            kinds = ['music'] + (['master'] if self.unlock_master.get() else []) + (['remaster'] if self.unlock_remaster.get() else [])
            row = self.owner.service.by_id.get(mid)
            title = row['title'] if row else ''
            self._set_busy(True, f'正在为歌曲 #{mid} 解锁状态核查做本地与联网检查……')
            self.controller.prepare_inspection_flow('inspect_song', {'music_id': mid, 'kinds': kinds, 'music_title': title})
        except Exception as error:
            self._set_busy(False, '未开始查询：' + str(error))
            self.status.configure(text_color=th.DANGER)
            messagebox.showerror('无法开始查询', str(error) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)

    def check_connection(self):
        if self.controller.busy or self._qr_open or self._review_open:
            return
        if getattr(self.owner, 'demo', False):
            self.owner.toast('演示模式禁止联网检查。')
            return
        self._set_busy(True, '正在执行只读机台联网检查（不登录玩家、不请求二维码）……')
        self.controller.check_connection()

    def poll(self):
        if self._closed:
            return
        try:
            while True:
                kind, value = self.controller.events.get_nowait()
                if kind == 'busy':
                    self._controller_busy = bool(value)
                    if value:
                        self.progress.start()
                    else:
                        self.progress.stop()
                    self._update_controls()
                elif kind == 'progress':
                    self.status.configure(text=str(value), text_color=th.MUTED)
                elif kind == 'phase':
                    mapping = {'login': ('认证 / 读取基线', 0.25), 'write': ('正在写入 · 请勿关闭', 0.75), 'verify': ('回读 / 正常退出', 0.9)}
                    title, number = mapping.get(value, ('办理中', 0.4))
                    self.progress.stop()
                    self.progress.set(number)
                    self.status.configure(text='当前阶段：' + title, text_color=th.MUTED)
                    if value == 'write':
                        self.begin_button.configure(state='disabled')
                elif kind == 'ready_for_qr':
                    self._set_busy(False, '检查通过，请准备该账号的新鲜二维码。')
                    self.progress.set(0)
                    self.open_qr_dialog(value)
                elif kind == 'connection_ok':
                    store = (value or {}).get('store_name') or ''
                    self._set_busy(False, '只读机台联网通过' + ('：' + store if store else '') + '。')
                    self.status.configure(text_color=th.SUCCESS)
                    self.progress.set(0)
                    self.refresh()
                    if hasattr(self.owner, 'refresh_connectivity'):
                        self.owner.refresh_connectivity()
                elif kind == 'preflight_error':
                    self._set_busy(False, '尚未进入扫码：' + str(value))
                    self.progress.set(0)
                    self.status.configure(text_color=th.DANGER)
                    messagebox.showerror('暂时不能进入扫码', str(value) + '\n\n本次没有请求二维码，也没有登录或写入。', parent=self)
                elif kind == 'review':
                    self.progress.stop()
                    self.progress.set(0.45)
                    self.status.configure(text='已读取真实基线，等待本人最终确认（尚未写入）。', text_color=th.WARNING)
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
                    self._controller_busy = False
                    self._qr_open = False
                    self.progress.stop()
                    self.progress.set(1)
                    ok = value.get('state') in ('VERIFIED', 'READ_OK', 'ALREADY_HAS_TICKET', 'ALREADY_AT_CAP', 'ALREADY_UNLOCKED', 'CANCELLED_BEFORE_WRITE') and value.get('logout_confirmed')
                    bad = value.get('state') in ('STOPPED_WITH_ERROR', 'ACCEPTED_READBACK_NOT_VERIFIED', 'READBACK_MATCHES_RECEIPT_REJECTED', 'SERVER_REJECTED')
                    self.status.configure(text=message, text_color=th.SUCCESS if ok else (th.DANGER if bad else th.WARNING))
                    self.refresh()
                    self.open_result_dialog(value, message)
        except queue.Empty:
            pass
        self.timer = self.after(80, self.poll)

    def _close_review_window(self, decide=None, from_result=False):
        if decide is not None and not from_result:
            self.controller.decide_review(decide)
        win = self._review_window
        self._review_window = None
        self._review_open = False
        self._review_decided = True
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass
        self._update_controls()

    def open_qr_dialog(self, info):
        if self._closed or self._qr_window is not None:
            return
        selected = info['selected']
        machine = selected['machine']
        action = info.get('action') or 'grant_ticket'
        params = info.get('params') or {}
        is_inspect = action in ('inspect_mile', 'inspect_song', 'inspect_item')
        is_item_write = action in ('grant_mile', 'unlock_song', 'grant_item')
        ticket = info.get('ticket') or (ticket_info(self.current_ticket_id) if action == 'grant_ticket' else {})
        win = ctk.CTkToplevel(self)
        self._qr_window = win
        self._qr_open = True
        self._update_controls()
        win.title('本人授权 · 只读扫码查询' if is_inspect else ('本人授权 · 扫码读取物品基线' if is_item_write else '本人授权 · 扫码读取票券基线'))
        win.geometry('680x530')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)

        card_w = th.card(win, radius=24)
        card_w.pack(fill='both', expand=True, padx=20, pady=20)

        th.label(card_w, '扫描或粘贴新鲜登录码', 21, True).pack(anchor='w', padx=24, pady=(20, 6))
        store = info.get('store_name') or machine.get('expected_store') or '官服门店待响应'
        meta = th.soft_panel(card_w, radius=16, fg=th.SURFACE_TINT)
        meta.pack(fill='x', padx=24, pady=(0, 14))
        if action == 'inspect_mile':
            target_desc = f"目标：只读查询舞里程余额（预览增量 +{params.get('amount', 0)}，不写入）"
        elif action == 'grant_mile':
            target_desc = f"目标：发放舞里程 +{params.get('amount', 0)}（itemKind 13 · 上限 99999，需下一步最终确认）"
        elif action == 'inspect_item':
            kind_lbl = GENERAL_ITEM_KINDS.get(params.get('item_kind'), f"分类 {params.get('item_kind')}")
            target_desc = f"目标：只读核查 {kind_lbl} #{params.get('item_id')} 当前库存（预览 +{params.get('stock', 1)}，不写入）"
        elif action == 'inspect_song':
            title_part = f" {params.get('music_title')}" if params.get('music_title') else ''
            target_desc = f"目标：只读核查歌曲 #{params.get('music_id')}{title_part} 解锁状态（{' / '.join(params.get('kinds', []))}，不写入）"
        elif action == 'unlock_song':
            title_part = f" {params.get('music_title')}" if params.get('music_title') else ''
            target_desc = f"目标：解锁歌曲 #{params.get('music_id')}{title_part}（{' / '.join(params.get('kinds', []))}，需下一步最终确认）"
        else:
            target_desc = f"目标：{ticket['name']}（chargeId {ticket['id']}，{ticket['kind_label']}，creditNum {ticket['price']}）"
        th.label(
            meta,
            f"机台：{machine['name']} / {store}（账号随本次二维码自动识别）\n{target_desc}",
            11,
            color=th.INK_SOFT,
            justify='left',
            wraplength=560,
        ).pack(anchor='w', padx=14, pady=10)

        th.label(card_w, '登录码内容（直接 Ctrl+V 粘贴 SGWCMAID 开头文本，或点击下方按钮读取）', 11, True, th.INK_SOFT).pack(anchor='w', padx=24, pady=(0, 6))
        entry = th.entry(
            card_w,
            height=44,
            size=12,
            radius=14,
            fg_color='#F8FAFF',
            border_color=th.BORDER_STRONG,
            border_width=1.5,
            placeholder='在此粘贴 SGWCMAID 开头登录码（Ctrl+V），或点击下方按钮读取',
        )
        entry.pack(fill='x', padx=24)

        def paste_clip():
            try:
                text = win.clipboard_get().strip()
            except tk.TclError:
                messagebox.showwarning('剪贴板为空', '未读取到剪贴板文本，请先复制 SGWCMAID 登录码。', parent=win)
                return
            entry.delete(0, 'end')
            entry.insert(0, text)
            entry.focus_set()

        def image():
            path = filedialog.askopenfilename(parent=win, title='选择新鲜登录二维码图片', filetypes=[('图片', '*.png *.jpg *.jpeg *.bmp')])
            if path:
                try:
                    decoded = self.controller.decode_qr(path)
                    entry.delete(0, 'end')
                    entry.insert(0, decoded)
                except Exception as error:
                    messagebox.showerror('未读码', str(error), parent=win)

        qr_btns = ctk.CTkFrame(card_w, fg_color='transparent')
        qr_btns.pack(fill='x', padx=24, pady=10)
        th.button(qr_btns, '从剪贴板粘贴', paste_clip, variant='soft', width=136, height=36).pack(side='left')
        th.button(qr_btns, '从二维码图片读取', image, variant='secondary', width=176, height=36).pack(side='left', padx=(8, 0))
        th.button(qr_btns, '清空', lambda: entry.delete(0, 'end'), variant='subtle', width=76, height=36).pack(side='left', padx=(8, 0))
        th.label(
            card_w,
            '登录码 10 分钟有效；本次只读查询账号物品库存并正常退出，绝不向服务器发送任何写入请求。'
            if is_inspect else
            '登录码 10 分钟有效；原扫码网关为 HTTP，账号接口走 TLS。\n本步仅登录读取当前库存基线，下一步仍需本人确认才会写入。'
            if is_item_write else
            '登录码 10 分钟有效；原扫码网关为 HTTP，票券接口走 TLS。\n本步仅登录读取基线，下一步仍需本人确认才会写入。',
            11,
            color=th.WARNING,
            justify='left',
        ).pack(anchor='w', padx=24, pady=(2, 8))

        consent = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(
            card_w,
            text='本人授权：正常登录并只读查询账号物品库存（绝不写入）'
            if is_inspect else
            '本人授权：正常登录并读取账号资料与物品库存基线（暂不写入）'
            if is_item_write else
            '本人授权：正常登录并读取账号资料与票券基线（暂不写入）',
            variable=consent,
            font=th.font(11),
            text_color=th.INK,
            fg_color=th.ACCENT,
            checkbox_width=18,
            checkbox_height=18,
        ).pack(anchor='w', padx=24, pady=8)

        actions = ctk.CTkFrame(card_w, fg_color='transparent')
        actions.pack(fill='x', padx=24, pady=(10, 16))

        def close():
            if win is self._qr_window:
                self._qr_window = None
                self._qr_open = False
                self._update_controls()
            try:
                win.destroy()
            except tk.TclError:
                pass

        def start():
            if not consent.get():
                messagebox.showwarning('需要本人授权', '请本人勾选授权后再继续。', parent=win)
                return
            secret = entry.get().strip()
            entry.delete(0, 'end')
            if not secret:
                messagebox.showwarning('需要新鲜登录码', '请粘贴登录码或从图片读取。', parent=win)
                return
            try:
                if is_inspect:
                    self.controller.start_inspection_qr(secret, True, action, params)
                elif is_item_write:
                    self.controller.start_action_qr(secret, True, action, params)
                else:
                    self.controller.start_qr(secret, True, ticket['id'])
            except Exception as error:
                messagebox.showerror('未开始登录', str(error), parent=win)
                return
            close()
            self._set_busy(True, '正在验证登录码并只读查询账号库存……' if is_inspect else '正在验证登录码并读取账号基线（暂不写入）……')

        th.button(actions, '取消', close, variant='secondary', width=96).pack(side='left')
        th.button(actions, '只读登录并查询' if is_inspect else '正常登录并读取基线', start, variant='primary', width=220).pack(side='right')
        win.protocol('WM_DELETE_WINDOW', close)
        entry.focus_set()

    def open_review_dialog(self, summary):
        if self._closed or self._review_window is not None:
            return
        win = ctk.CTkToplevel(self)
        self._review_window = win
        self._review_open = True
        self._review_decided = False
        self._update_controls()
        action = summary.get('action') or 'grant_ticket'
        is_item_write = action in ('grant_mile', 'unlock_song')
        win.title('最终确认 · 单次舞里程发放' if action == 'grant_mile' else ('最终确认 · 单次歌曲解锁' if action == 'unlock_song' else '最终确认 · 单次票券写入'))
        win.geometry('710x590')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)

        heading_txt = '确认发放舞里程' if action == 'grant_mile' else ('确认解锁指定歌曲' if action == 'unlock_song' else '确认票券写入')
        th.label(win, heading_txt, 21, True).pack(anchor='w', padx=24, pady=(20, 4))
        th.label(
            win,
            f"官方昵称：{summary.get('official_name', '') or '未返回'}（{summary.get('user_mask', '')}）",
            12,
            color=th.MUTED,
        ).pack(anchor='w', padx=24, pady=(0, 12))

        info = th.card(win, radius=18)
        info.pack(fill='x', padx=24, pady=4)
        info.grid_columnconfigure(1, weight=1)
        if is_item_write:
            rows = [
                ('机台 / 门店', f"{summary.get('machine_alias', '')} / {summary.get('store_name') or '未返回'}（…{summary.get('client_id_suffix', '')}）"),
                ('操作目标', str(summary.get('target_label') or action)),
                ('当前基线', str(summary.get('before_summary') or '—')),
                ('写入变化', str(summary.get('after_summary') or '—')),
                ('写入接口', 'UpsertUserAllApi（仅修改 userItemList，不改成绩与游玩次数）'),
            ]
        else:
            rows = [
                ('机台 / 门店', f"{summary.get('machine_alias', '')} / {summary.get('store_name') or '未返回'}（…{summary.get('client_id_suffix', '')}）"),
                ('目标票券', f"{summary.get('ticket_name', '')}（chargeId {summary.get('ticket_id', '')}）"),
                ('类型 / 记价', f"{summary.get('ticket_kind_label', '')} · creditNum {summary.get('price', '')}"),
                ('库存变化', f"{summary.get('baseline_stock', 0)} 张 → {summary.get('expected_stock', 1)} 张"),
                ('购买时间', str(summary.get('purchase_date', ''))),
                ('有效期至', str(summary.get('valid_date', ''))),
            ]
        for i, (key, value) in enumerate(rows):
            th.label(info, key, 11, True, th.MUTED, anchor='w').grid(row=i, column=0, sticky='nw', padx=(16, 12), pady=7)
            th.label(info, value, 12, False, th.INK, anchor='w', justify='left', wraplength=490).grid(row=i, column=1, sticky='w', padx=(0, 14), pady=7)

        warn = ctk.CTkFrame(win, fg_color=th.WARNING_SOFT, corner_radius=10)
        warn.pack(fill='x', padx=24, pady=12)
        api_name = 'UpsertUserAllApi' if is_item_write else 'UpsertUserChargelogApi'
        th.label(
            warn,
            f'确认后若登录不足约 45 秒会先等待冷却，随后仅发一次 {api_name} 并回读核验后正常退出；写入开始后无法取消或重试。',
            11,
            color=th.WARNING,
            justify='left',
            wraplength=630,
        ).pack(anchor='w', padx=14, pady=10)

        actions = ctk.CTkFrame(win, fg_color='transparent')
        actions.pack(fill='x', padx=24, pady=(8, 16))

        def decide(value):
            if self._review_decided:
                return
            self._close_review_window(decide=value)
            if value:
                action_label = '舞里程写入' if action == 'grant_mile' else ('歌曲解锁写入' if action == 'unlock_song' else '票券写入')
                self.status.configure(text=f'已确认：正在发送单次{action_label}并回读……', text_color=th.WARNING)
                self.progress.stop()
                self.progress.set(0.72)
            else:
                self.status.configure(text='已取消写入，正在正常退出会话……', text_color=th.MUTED)

        th.button(actions, '取消，不写入', lambda: decide(False), variant='secondary', width=140).pack(side='left')
        th.button(actions, '确认，仅提交这一次', lambda: decide(True), variant='primary', width=210).pack(side='right')
        win.protocol('WM_DELETE_WINDOW', lambda: decide(False))

    def open_result_dialog(self, result, message):
        if self._closed:
            return
        win = ctk.CTkToplevel(self)
        self._result_window = win
        state = result.get('state', 'UNKNOWN')
        action = result.get('action')
        is_inspect = action in ('inspect_mile', 'inspect_song', 'inspect_item')
        is_item_write = action in ('grant_mile', 'unlock_song', 'grant_item')
        win.title(
            '只读查询结果' if is_inspect else
            '舞里程发放结果' if action == 'grant_mile' else
            '歌曲解锁结果' if action == 'unlock_song' else
            '票券办理结果'
        )
        win.geometry('720x540')
        win.transient(self)
        win.configure(fg_color=th.BG)
        good = state in ('VERIFIED', 'READ_OK', 'ALREADY_HAS_TICKET', 'ALREADY_AT_CAP', 'ALREADY_UNLOCKED', 'CANCELLED_BEFORE_WRITE') and result.get('logout_confirmed')
        th.label(win, '只读查询结果' if is_inspect else '办理结果', 21, True, th.SUCCESS if good else th.ACCENT).pack(anchor='w', padx=24, pady=(20, 6))
        th.label(win, message, 12, True, th.INK, wraplength=660, justify='left').pack(anchor='w', padx=24, pady=(0, 12))
        if is_inspect:
            lines = [
                f'状态码：{state}',
                f"账号：{result.get('account_alias', '')} {result.get('user_mask', '')} / 官方昵称：{result.get('official_name', '') or '未返回'}",
                f"查询目标：{result.get('target_label') or action}",
                f"当前状态：{result.get('before_summary') or '—'}",
                f"本地预览：{result.get('after_summary') or '—'}",
                '写入已发出：否（仅只读查询）',
                f"正常退出：{'已确认' if result.get('logout_confirmed') else ('未确认' if result.get('logout_confirmed') is False else '未建立会话')}",
                f"脱敏回执：{result.get('public_evidence') or '—'}",
            ]
        elif is_item_write:
            readback = ('通过' if result.get('readback_verified') else '未确认') if result.get('write_attempted') else '未写入，仅读取基线'
            lines = [
                f'状态码：{state}',
                f"账号：{result.get('account_alias', '')} {result.get('user_mask', '')} / 官方昵称：{result.get('official_name', '') or '未返回'}",
                f"操作目标：{result.get('target_label') or action}",
                f"写入前：{result.get('before_summary') or '—'}",
                f"计划/结果：{result.get('after_summary') or '—'}",
                f"写入已发出：{'是' if result.get('write_attempted') else '否'}",
                f"返回码：{result.get('return_code') if result.get('return_code') is not None else '—'}",
                f'回读核验：{readback}',
                f"正常退出：{'已确认' if result.get('logout_confirmed') else ('未确认' if result.get('logout_confirmed') is False else '未建立会话')}",
                f"脱敏回执：{result.get('public_evidence') or '—'}",
            ]
        else:
            readback = ('通过' if result.get('readback_verified') else '未确认') if result.get('ticket_write_attempted') else '未写入，仅读取基线'
            lines = [
                f'状态码：{state}',
                f"账号：{result.get('account_alias', '')} {result.get('user_mask', '')} / 官方昵称：{result.get('official_name', '') or '未返回'}",
                f"票券：{result.get('ticket_name', '功能票')}（chargeId {result.get('ticket_id', '—')}）",
                f"票种 / creditNum：{result.get('ticket_kind_label') or '—'} / {result.get('price') if result.get('price') is not None else '—'}",
                f"库存：{result.get('baseline_stock', '—')} → {result.get('after_stock', '—')} 张",
                f"购买时间：{result.get('purchase_date') or '—'}",
                f"有效期至：{result.get('valid_date') or '—'}",
                f"写入已发出：{'是' if result.get('ticket_write_attempted') else '否'}",
                f"返回码：{result.get('return_code') if result.get('return_code') is not None else '—'}",
                f'回读核验：{readback}',
                f"正常退出：{'已确认' if result.get('logout_confirmed') else ('未确认' if result.get('logout_confirmed') is False else '未建立会话')}",
                f"脱敏回执：{result.get('public_evidence') or '—'}",
            ]
            if result.get('held_tickets'):
                lines.insert(5, '当前持有：' + '；'.join(f"{h.get('name', '功能票')} ×{h.get('stock', 0)}" for h in result['held_tickets']))
        if result.get('error'):
            lines.append('错误：' + str(result.get('error')))
        box = ctk.CTkTextbox(win, font=th.font(11, mono=True), wrap='word', fg_color=th.SURFACE, text_color=th.INK, border_width=1, border_color=th.BORDER, corner_radius=16)
        box.pack(fill='both', expand=True, padx=24, pady=6)
        box.insert('1.0', '\n'.join(lines))
        box.configure(state='disabled')
        th.button(win, '知道了', win.destroy, variant='primary', width=110).pack(anchor='e', padx=24, pady=(10, 18))

    def open_history_evidence(self):
        selection = self.history_tree.selection()
        if not selection:
            messagebox.showinfo('选择记录', '请先在列表中选中一条记录。', parent=self)
            return
        row = self.history_rows.get(selection[0]) or {}
        name = str(row.get('evidence') or '').strip()
        if not name:
            messagebox.showinfo('暂无回执文件', '该条记录没有关联的公开脱敏回执文件。', parent=self)
            return
        import os
        import runtime as rt
        path = rt.ENGINE / 'evidence' / Path(name).name
        if not path.is_file():
            messagebox.showwarning('文件不存在', f'未找到回执文件：{path.name}', parent=self)
            return
        try:
            os.startfile(path)
        except Exception as error:
            messagebox.showerror('无法打开回执', str(error), parent=self)

    def history_detail(self):
        selection = self.history_tree.selection()
        if not selection:
            messagebox.showinfo('选择记录', '请先在列表中选中一条记录。', parent=self)
            return
        row = self.history_rows.get(selection[0])
        if not row:
            return
        win = ctk.CTkToplevel(self)
        win.title('账号工具记录详情')
        win.geometry('700x520')
        win.transient(self)
        win.configure(fg_color=th.BG)
        th.label(win, '记录详情', 19, True).pack(anchor='w', padx=22, pady=(18, 8))
        box = ctk.CTkTextbox(win, font=th.font(11, mono=True), wrap='word', fg_color=th.SURFACE, text_color=th.INK, border_width=1, border_color=th.BORDER, corner_radius=16)
        box.pack(fill='both', expand=True, padx=22, pady=(0, 18))
        box.insert('1.0', json.dumps(row, ensure_ascii=False, indent=2))
        box.configure(state='disabled')

    def destroy(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.after_cancel(self.timer)
        except Exception:
            pass
        for attr in ('_qr_window', '_review_window', '_result_window'):
            win = getattr(self, attr, None)
            setattr(self, attr, None)
            if win is not None:
                try:
                    win.destroy()
                except Exception:
                    pass
        self.controller.close()
        super().destroy()
