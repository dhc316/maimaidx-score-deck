"""Modern streamlined local archive workspace: overview, data browser & local tools."""
import json
import queue
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

import runtime as rt
import theme as th
from archive_service import ArchiveService, DATASET_LABELS
from local_archive_backend.cached_records import ITEM_NAMES
from local_archive_backend.local_actions import TICKETS

LEVELS = ('BASIC', 'ADVANCED', 'EXPERT', 'MASTER', 'Re:MASTER')
COMBO = {0: '—', 1: 'FC', 2: 'FC+', 3: 'AP', 4: 'AP+'}
SYNC = {0: '—', 1: 'FS', 2: 'FS+', 3: 'FS DX', 4: 'FS DX+', 5: 'SYNC'}
ORIGINS = {'local': '本地新建', 'legacy': '旧工具数据库', 'snapshot': 'JSON快照'}
FIELD_NAMES = {
    'username': '玩家名', 'playerRating': '当前Rating', 'highestRating': '最高Rating',
    'playCount': '游玩次数', 'currentPlayCount': '当前游玩次数', 'classRank': '阶级',
    'courseRank': '段位', 'musicId': '曲目ID', 'level': '难度', 'achievement': '达成率（万分比）',
    'deluxscoreMax': '最高DX分', 'comboStatus': '连击徽章', 'syncStatus': '同步徽章',
    'scoreRank': '成绩评级', 'mapId': '地图ID', 'distance': '前进距离', 'isClear': '已完成条件',
    'isComplete': '已全部完成', 'characterId': '角色ID', 'awakening': '觉醒次数', 'point': '点数',
    'useCount': '使用次数', 'courseId': '段位ID', 'bestAchievement': '最佳达成率',
    'bestDeluxscore': '最佳DX分', 'bonusId': '奖励ID', 'isCurrent': '当前活动', 'isValid': '有效',
    'itemId': '物品ID', 'itemKind': '物品类型', 'stock': '数量', 'updateTime': '更新时间',
    'lastPlayDate': '最近游玩时间',
}
SORTS = {
    'music': ['achievement', 'musicId', 'deluxscoreMax', 'playCount', 'level'],
    'maps': ['mapId', 'distance', 'isComplete', 'isClear'],
    'items': ['itemId', 'itemKind', 'stock', 'isValid'],
    'characters': ['characterId', 'level', 'point', 'awakening', 'useCount'],
    'courses': ['courseId', 'bestAchievement', 'bestDeluxscore', 'playCount', 'lastPlayDate'],
    'login-bonuses': ['bonusId', 'point', 'isCurrent', 'isComplete'],
    'options': [],
    'profile': [],
}
FILTERS = {
    'music': [('diff', '谱面难度'), ('comboStatus', '连击徽章'), ('syncStatus', '同步徽章'), ('scoreRank', '成绩评级'), ('minAchievement', '最低达成率 %')],
    'maps': [('state', '地图状态')],
    'items': [('itemKind', '物品类型'), ('isValid', '有效状态'), ('owned', '是否持有')],
    'characters': [('minLevel', '最低角色等级'), ('inTeam', '是否在队伍中')],
    'courses': [('isLastClear', '最近是否通过')],
    'login-bonuses': [('isCurrent', '是否当前活动'), ('isComplete', '是否已完成')],
    'options': [],
    'profile': [],
}
FILTER_CHOICES = {
    'diff': {'不限': '', **{v: str(k) for k, v in enumerate(LEVELS)}},
    'comboStatus': {'不限': '', **{('无' if k == 0 else v): str(k) for k, v in COMBO.items()}},
    'syncStatus': {'不限': '', **{('无' if k == 0 else v): str(k) for k, v in SYNC.items()}},
    'scoreRank': {'不限': '', **{v: str(k) for k, v in enumerate(('D', 'C', 'B', 'BB', 'BBB', 'A', 'AA', 'AAA', 'S', 'S+', 'SS', 'SS+', 'SSS', 'SSS+'))}},
    'state': {'不限': '', '未解锁': 'locked', '进行中': 'active', '已达成通关条件': 'clear', '已全部完成': 'complete'},
    'itemKind': {'不限': '', **{v: str(k) for k, v in ITEM_NAMES.items()}},
    **{k: {'不限': '', '是': '1', '否': '0'} for k in ('isValid', 'owned', 'inTeam', 'isLastClear', 'isCurrent', 'isComplete')},
}


def stamp(value):
    try:
        return datetime.fromtimestamp(int(value), timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M') if value else '—'
    except (ValueError, TypeError, OverflowError, OSError):
        return '—'


def display(value):
    if value is None:
        return '—'
    if isinstance(value, bool):
        return '是' if value else '否'
    return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)


class ArchivePage(ctk.CTkFrame):
    def __init__(self, parent, owner):
        super().__init__(parent, fg_color='transparent')
        self.owner = owner
        self.profile_id = None
        self.profiles = []
        self.options = {}
        self.version = 0
        self.dataset = 'music'
        self.page = 1
        self.pages = 1
        self.filters = {}
        self.rows = {}
        self._closed = False
        self.writing = False
        self._in_flight = 0
        self._previewing_import = False
        self._debounce = None
        self._stacked = None
        self.pending = []
        self.core = ArchiveService(rt.DATA / 'archive/archive.sqlite3', owner.service.catalog)
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='local-archive')
        self.mail = queue.Queue()
        self.write_controls = []

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        th.configure_treeview(self, 'Archive.Treeview', rowheight=38)

        # Soft-Flat Top Control Bar
        head = th.card(self, radius=22)
        head.grid(row=0, column=0, sticky='ew', pady=(0, 12))
        head.grid_columnconfigure(0, weight=1)

        tools = ctk.CTkFrame(head, fg_color='transparent')
        tools.grid(row=0, column=0, sticky='ew', padx=18, pady=(14, 6))
        tools.grid_columnconfigure(0, weight=1)
        self.selector = th.option_menu(tools, values=['暂无本地存档'], command=self.choose, height=38, width=235)
        self.selector.grid(row=0, column=0, sticky='ew', padx=(0, 10))
        self.write_controls.append(self.selector)
        for col, (name, fn, var) in enumerate([
            ('导入', self.import_dialog, 'primary'),
            ('新建', self.new_profile, 'soft'),
            ('改名', self.rename_profile, 'subtle'),
            ('重同步', self.refresh_source, 'subtle'),
            ('导出', self.export, 'subtle'),
        ], 1):
            b = th.button(tools, name, fn, variant=var, width=72, height=38)
            b.grid(row=0, column=col, padx=3)
            self.write_controls.append(b)

        meta = ctk.CTkFrame(head, fg_color='transparent')
        meta.grid(row=1, column=0, sticky='ew', padx=18, pady=(2, 12))
        self.subtitle = th.label(meta, '独立本地存档空间 · 不连接游戏服务器', 11, color=th.MUTED, anchor='w')
        self.subtitle.pack(side='left')
        th.pill(meta, '仅本机数据库', th.SUCCESS, th.SUCCESS_SOFT, size=10, height=24).pack(side='right')

        # Full-Pill Segmented Tabs
        self.tabs = ctk.CTkSegmentedButton(
            self,
            values=['存档总览', '资料浏览', '本地工具'],
            command=self.change_tab,
            font=th.font(12, True),
            height=40,
            corner_radius=20,
            fg_color=th.SURFACE,
            selected_color=th.ACCENT,
            selected_hover_color=th.ACCENT_HOVER,
            unselected_color=th.SURFACE,
            unselected_hover_color=th.ACCENT_TINT,
            text_color=th.INK,
        )
        self.tabs.grid(row=1, column=0, sticky='ew', pady=(0, 12))
        self.tabs.set('存档总览')
        th.refresh_segmented_contrast(self.tabs)

        self.body = ctk.CTkFrame(self, fg_color='transparent')
        self.body.grid(row=2, column=0, sticky='nsew')
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(0, weight=1)
        self.views = {}
        self._overview()
        self._browse()
        self._tools()
        self._empty()

        # Subtle Footer
        footer = ctk.CTkFrame(self, fg_color='transparent')
        footer.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        footer.grid_columnconfigure(0, weight=1)
        self.status = th.label(footer, '正在读取本地档案……', 11, color=th.MUTED, wraplength=820, justify='left', anchor='w')
        self.status.grid(row=0, column=0, sticky='w')
        self.progress = ctk.CTkProgressBar(footer, width=110, height=4, progress_color=th.ACCENT, fg_color=th.BORDER)
        self.progress.grid(row=0, column=1, padx=(8, 3))
        self.progress.set(0)

        self.timer = self.after(60, self._poll)
        self._reload_profiles()
        self.bind('<Configure>', self.layout_cards)

    def _view(self, name, scroll=False):
        p = th.scroll_frame(self.body) if scroll else ctk.CTkFrame(self.body, fg_color='transparent')
        p.grid(row=0, column=0, sticky='nsew')
        p.grid_columnconfigure(0, weight=1)
        self.views[name] = p
        return p

    def _show_view(self, name):
        for view in self.views.values():
            view.grid_remove()
        self.views[name].grid(row=0, column=0, sticky='nsew')
        self._current_view = name

    def _empty(self):
        p = self._view('empty')
        c = th.card(p, radius=24)
        c.grid(row=0, column=0, sticky='ew', pady=(18, 0))
        badge = th.soft_panel(c, radius=24, fg=th.ACCENT_TINT, width=72, height=72)
        badge.pack(pady=(40, 14))
        badge.pack_propagate(False)
        ctk.CTkLabel(badge, text='', image=th.icon('archive', th.ACCENT, 34), fg_color='transparent').pack(expand=True)
        th.label(c, '本地存档中心', 24, True).pack(pady=(0, 8))
        th.label(c, '集中浏览玩家曲目成绩、地图、收藏、票券与解锁记录，完全离线独立存储。', 12, color=th.MUTED, wraplength=600).pack(padx=24, pady=(0, 26))
        row = ctk.CTkFrame(c, fg_color='transparent')
        row.pack(pady=(0, 42))
        th.button(row, '导入已有存档', self.import_dialog, variant='primary', width=164, height=42, icon_name='arrow').pack(side='left', padx=6)
        th.button(row, '新建空白档案', self.new_profile, variant='soft', width=164, height=42).pack(side='left', padx=6)

    def _overview(self):
        p = self._view('存档总览', True)
        self.overview_scroll = p
        metrics = ctk.CTkFrame(p, fg_color='transparent')
        metrics.grid(row=0, column=0, sticky='ew', pady=(0, 14))
        metrics.grid_columnconfigure((0, 1, 2, 3, 4), weight=1)
        self.metrics = {}
        for col, (key, title, color, wash) in enumerate([
            ('rating', 'Rating', th.ACCENT, th.ACCENT_TINT),
            ('music', '谱面记录', th.INK, th.SURFACE),
            ('tickets', '有效票券', th.SUCCESS, th.SUCCESS_SOFT),
            ('mile', '舞里程', '#7A4EE0', '#F3EDFE'),
            ('unlocks', '本地解锁', th.WARNING, th.WARNING_SOFT),
        ]):
            c = th.card(metrics, radius=22, fg=wash, border=(wash == th.SURFACE))
            c.grid(row=0, column=col, sticky='nsew', padx=(0, 10) if col < 4 else 0)
            th.label(c, title, 11, True, th.MUTED).pack(anchor='w', padx=16, pady=(14, 4))
            v = th.label(c, '—', 28, True, color)
            v.pack(anchor='w', padx=16, pady=(0, 14))
            self.metrics[key] = v

        detail = th.card(p, radius=22)
        detail.grid(row=1, column=0, sticky='ew', pady=(0, 14))
        th.label(detail, '数据构成', 16, True).grid(row=0, column=0, columnspan=4, sticky='w', padx=20, pady=(16, 12))
        self.count_labels = {}
        for i, (key, title) in enumerate(DATASET_LABELS.items()):
            r, c = divmod(i, 4)
            detail.grid_columnconfigure(c, weight=1)
            box = th.soft_panel(detail, radius=16, fg=th.SURFACE_TINT)
            box.grid(row=r + 1, column=c, sticky='ew', padx=8, pady=6)
            th.label(box, title, 11, color=th.MUTED).pack(anchor='w', padx=14, pady=(10, 2))
            v = th.label(box, '—', 18, True, th.INK)
            v.pack(anchor='w', padx=14, pady=(0, 10))
            self.count_labels[key] = v
        ctk.CTkFrame(detail, height=10, fg_color='transparent').grid(row=3, column=0)

        bottom = th.card(p, radius=22)
        bottom.grid(row=2, column=0, sticky='ew')
        th.label(bottom, '最近本地操作', 16, True).pack(anchor='w', padx=20, pady=(16, 6))
        self.activity = th.label(bottom, '尚无操作记录。', 12, color=th.MUTED, justify='left', wraplength=820, anchor='w')
        self.activity.pack(fill='x', padx=20, pady=(0, 10))
        self.pending_label = th.label(bottom, '', 11, color=th.WARNING, anchor='w')
        self.pending_label.pack(fill='x', padx=20, pady=(0, 4))
        self.retry_button = th.button(bottom, '重试上次未确认的本地操作', self.retry_pending, variant='soft', width=228)
        self.retry_button.pack(anchor='w', padx=20, pady=(0, 16))
        self.retry_button.configure(state='disabled')
        self.write_controls.append(self.retry_button)

    def _browse(self):
        p = self._view('资料浏览')
        p.grid_rowconfigure(2, weight=1)
        bar = th.card(p, radius=20)
        bar.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        bar.grid_columnconfigure(1, weight=1)
        self.dataset_choice = th.option_menu(bar, values=list(DATASET_LABELS.values()), command=self.change_dataset, width=136, height=38)
        self.dataset_choice.grid(row=0, column=0, padx=14, pady=12)
        self.search_var = tk.StringVar()
        self.search_entry = th.entry(bar, placeholder='搜索名称或编号……', height=38, size=12, radius=19)
        self.search_entry.grid(row=0, column=1, sticky='ew', pady=12)
        self.search_entry.bind('<KeyRelease>', self._on_search_key)
        th.button(bar, '筛选', self.filter_dialog, variant='subtle', width=70, height=38).grid(row=0, column=2, padx=(10, 6))
        th.button(bar, '详情', self.record_detail, variant='soft', width=70, height=38).grid(row=0, column=3, padx=(0, 14))

        order = ctk.CTkFrame(p, fg_color='transparent')
        order.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        th.label(order, '排序', 11, color=th.MUTED).pack(side='left', padx=(2, 8))
        self.sort_menu = th.option_menu(order, values=[FIELD_NAMES.get(k, k) for k in SORTS['music']], command=lambda _: self.reset_page(), height=30, size=11, width=148)
        self.sort_menu.pack(side='left')
        self.sort_menu.set(FIELD_NAMES['achievement'])
        self.direction = th.option_menu(order, values=['从高到低', '从低到高'], command=lambda _: self.reset_page(), height=30, size=11, width=102)
        self.direction.pack(side='left', padx=6)
        self.size = th.option_menu(order, values=['20', '50', '100'], command=lambda _: self.reset_page(), height=30, size=11, width=72)
        self.size.pack(side='left')
        self.filter_label = th.label(order, '无附加筛选', 11, color=th.MUTED)
        self.filter_label.pack(side='right')

        self.table_box, self.table = th.styled_table(p, {'name': '名称', 'detail': '内容'}, [300, 420], height=10, style_name='Archive.Treeview', hscroll=True)
        self.table_box.grid(row=2, column=0, sticky='nsew')
        self.table.bind('<Double-1>', lambda _: self.record_detail())

        foot = ctk.CTkFrame(p, fg_color='transparent')
        foot.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        self.page_label = th.label(foot, '尚无记录', 11, color=th.MUTED)
        self.page_label.pack(side='left')
        self.next_button = th.button(foot, '下一页', lambda: self.turn(1), variant='secondary', width=82, height=32)
        self.next_button.pack(side='right')
        self.prev_button = th.button(foot, '上一页', lambda: self.turn(-1), variant='secondary', width=82, height=32)
        self.prev_button.pack(side='right', padx=(0, 6))

    def _tools(self):
        p = self._view('本地工具', True)
        self.tools_scroll = p
        forms = ctk.CTkFrame(p, fg_color='transparent')
        forms.grid(row=0, column=0, sticky='ew', pady=(0, 12))
        forms.grid_columnconfigure((0, 1), weight=1)
        self.tool_forms = forms

        tickets = th.card(forms, radius=22)
        tickets.grid(row=0, column=0, sticky='nsew', padx=(0, 12))
        th.label(tickets, '发放本地票券', 16, True).pack(anchor='w', padx=20, pady=(18, 2))
        th.label(tickets, '仅写入本机存档数据库', 11, color=th.MUTED).pack(anchor='w', padx=20, pady=(0, 10))
        self.ticket_map = {f'{name} · #{key}': key for key, name in TICKETS.items()}
        self.ticket_menu = th.option_menu(tickets, values=list(self.ticket_map), height=38, size=11, dynamic_resizing=False, width=260)
        self.ticket_menu.pack(fill='x', padx=20, pady=4)
        grid = ctk.CTkFrame(tickets, fg_color='transparent')
        grid.pack(fill='x', padx=20, pady=8)
        grid.grid_columnconfigure((0, 1), weight=1)
        self.quantity = tk.StringVar(value='1')
        self.days = tk.StringVar(value='90')
        for col, (lbl, var) in enumerate([('数量（1～99）', self.quantity), ('有效天数（1～365）', self.days)]):
            th.label(grid, lbl, 10, color=th.MUTED).grid(row=0, column=col, sticky='w')
            th.entry(grid, textvariable=var, height=38).grid(row=1, column=col, sticky='ew', padx=(0, 8) if col == 0 else 0, pady=4)
        b = th.button(tickets, '确认发放到本机档案', self.grant, variant='primary', height=40)
        b.pack(fill='x', padx=20, pady=(10, 18))
        self.write_controls.append(b)

        songs = th.card(forms, radius=22)
        songs.grid(row=0, column=1, sticky='nsew')
        th.label(songs, '保存本地解锁', 16, True).pack(anchor='w', padx=20, pady=(18, 2))
        th.label(songs, '不生成谱面成绩或游玩记录', 11, color=th.MUTED).pack(anchor='w', padx=20, pady=(0, 10))
        picker = ctk.CTkFrame(songs, fg_color='transparent')
        picker.pack(fill='x', padx=20, pady=4)
        self.unlock_id = tk.StringVar()
        th.entry(picker, textvariable=self.unlock_id, placeholder='歌曲资源 ID', height=38).pack(side='left', fill='x', expand=True)
        th.button(picker, '选曲', self.song_picker, variant='soft', width=68, height=38).pack(side='right', padx=(8, 0))
        self.unlock_title = th.label(songs, '从曲库选择或填写编号', 10, color=th.MUTED, wraplength=330, justify='left')
        self.unlock_title.pack(anchor='w', padx=20, pady=(4, 6))
        self.unlock_id.trace_add('write', self.update_unlock_title)
        options = ctk.CTkFrame(songs, fg_color='transparent')
        options.pack(fill='x', padx=20, pady=6)
        th.pill(options, '含基础权限', th.SUCCESS, th.SUCCESS_SOFT, size=10, height=24).pack(side='left')
        self.unlock_master = tk.BooleanVar(value=True)
        self.remaster = tk.BooleanVar(value=False)
        for title, var in [('MASTER', self.unlock_master), ('Re:MASTER', self.remaster)]:
            ctk.CTkCheckBox(options, text=title, variable=var, font=th.font(11), width=92, checkbox_width=17, checkbox_height=17, fg_color=th.ACCENT).pack(side='left', padx=(10, 0))
        b = th.button(songs, '确认保存本地解锁', self.unlock, variant='primary', height=40)
        b.pack(fill='x', padx=20, pady=(10, 18))
        self.write_controls.append(b)
        self.ticket_card = tickets
        self.song_card = songs

        # Local maiMILE Grant Card
        mile_card = th.card(p, radius=22)
        mile_card.grid(row=1, column=0, sticky='ew', pady=(0, 12))
        mile_card.grid_columnconfigure(1, weight=1)
        mhead = ctk.CTkFrame(mile_card, fg_color='transparent')
        mhead.grid(row=0, column=0, columnspan=3, sticky='ew', padx=20, pady=(16, 8))
        th.label(mhead, '发放本地舞里程（maiMILE）', 16, True).pack(side='left')
        self.mile_stock_pill = th.pill(mhead, '当前库存 0 / 99999', '#7A4EE0', '#F3EDFE', size=10, height=24)
        self.mile_stock_pill.pack(side='right')
        self.mile_amount = tk.StringVar(value='5000')
        th.entry(mile_card, textvariable=self.mile_amount, placeholder='数量 1～99999', height=38, width=160).grid(row=1, column=0, padx=(20, 10), pady=(0, 16), sticky='w')
        mpresets = ctk.CTkFrame(mile_card, fg_color='transparent')
        mpresets.grid(row=1, column=1, sticky='w', pady=(0, 16))
        for amt in (1000, 5000, 10000, 50000):
            th.button(mpresets, f'+{amt}', lambda v=amt: self.mile_amount.set(str(v)), variant='soft', width=72, height=32, size=11).pack(side='left', padx=(0, 6))
        mb = th.button(mile_card, '确认发放到本机档案', self.grant_mile, variant='primary', width=180, height=38)
        mb.grid(row=1, column=2, padx=(10, 20), pady=(0, 16), sticky='e')
        self.write_controls.append(mb)

        inventory = th.card(p, radius=22)
        inventory.grid(row=2, column=0, sticky='ew')
        bar = ctk.CTkFrame(inventory, fg_color='transparent')
        bar.pack(fill='x', padx=18, pady=14)
        self.tool_tabs = ctk.CTkSegmentedButton(
            bar,
            values=['票券库存', '解锁记录', '操作历史'],
            command=lambda _: self.refresh(),
            font=th.font(11, True),
            height=34,
            corner_radius=17,
            fg_color=th.INPUT_BG,
            selected_color=th.ACCENT,
            selected_hover_color=th.ACCENT_HOVER,
            unselected_color=th.INPUT_BG,
            unselected_hover_color='#E2E7FA',
            text_color=th.INK,
        )
        self.tool_tabs.pack(side='left')
        self.tool_tabs.set('票券库存')
        th.refresh_segmented_contrast(self.tool_tabs)
        self.include_expired = tk.BooleanVar(value=True)
        ctk.CTkCheckBox(bar, text='含已过期', variable=self.include_expired, command=self.refresh, font=th.font(11), checkbox_width=17, checkbox_height=17, width=92, fg_color=th.ACCENT).pack(side='right')
        box, self.tools_table = th.styled_table(inventory, {'name': '名称', 'stock': '库存', 'date': '到期/记录时间', 'state': '状态'}, [250, 80, 170, 130], height=7, style_name='Archive.Treeview', hscroll=True)
        box.pack(fill='both', expand=True, padx=18, pady=(0, 8))
        self.tools_table.bind('<Double-1>', lambda _: self.tool_detail())
        self.inventory_label = th.label(inventory, '', 11, color=th.MUTED, anchor='w')
        self.inventory_label.pack(fill='x', padx=20, pady=(0, 16))
        self.tool_rows = {}

    def _run(self, label_, fn, done, write=False, generation=None):
        if self._closed:
            return
        if write and self.writing:
            return
        if write:
            self.writing = True
            self._controls(False)
        self._in_flight += 1
        self.status.configure(text=label_, text_color=th.MUTED)
        self.progress.start()

        def worker():
            try:
                self.mail.put((done, fn(), None, write, generation))
            except Exception as error:
                self.mail.put((done, None, str(error), write, generation))

        self.pool.submit(worker)

    def _poll(self):
        if self._closed:
            return
        try:
            while True:
                done, value, error, write, generation = self.mail.get_nowait()
                self._in_flight = max(0, self._in_flight - 1)
                if write:
                    self.writing = False
                    self._controls(True)
                if self._in_flight == 0:
                    self.progress.stop()
                    self.progress.set(0)
                if generation is not None and generation != self.version:
                    continue
                if error:
                    self.status.configure(text=error, text_color=th.DANGER)
                else:
                    try:
                        done(value)
                        if self._in_flight == 0:
                            self.status.configure(text='本地数据已就绪 · 离线模式', text_color=th.MUTED)
                    except Exception as exc:
                        self.status.configure(text='显示失败：' + str(exc), text_color=th.DANGER)
        except queue.Empty:
            pass
        self.timer = self.after(60, self._poll)

    def _controls(self, enabled):
        for control in self.write_controls:
            if control is getattr(self, 'retry_button', None):
                control.configure(state='normal' if (enabled and self.pending) else 'disabled')
            else:
                control.configure(state='normal' if enabled else 'disabled')

    def _reload_profiles(self, select=None):
        def loaded(rows):
            self.profiles = rows
            self.options = {f'{p["alias"]} · #{p["id"]}': p['id'] for p in rows}
            self.selector.configure(values=list(self.options) or ['暂无本地存档'])
            if not rows:
                self.profile_id = None
                self.selector.set('暂无本地存档')
                self._show_view('empty')
                return
            ids = {p['id'] for p in rows}
            self.profile_id = select if select in ids else self.profile_id if self.profile_id in ids else rows[0]['id']
            self.selector.set(next(name for name, value in self.options.items() if value == self.profile_id))
            self.refresh()

        self._run('读取档案列表……', self.core.profiles, loaded)

    def choose(self, value):
        if self.writing:
            return
        self.profile_id = self.options.get(value)
        self.page = 1
        self.refresh()

    def change_tab(self, value):
        th.refresh_segmented_contrast(self.tabs)
        self.refresh()

    def change_dataset(self, value):
        self.dataset = next(k for k, v in DATASET_LABELS.items() if v == value)
        self.page = 1
        sorts = [FIELD_NAMES.get(k, k) for k in SORTS[self.dataset]]
        self.sort_menu.configure(values=sorts or ['默认'], state='normal' if sorts else 'disabled')
        self.sort_menu.set(sorts[0] if sorts else '默认')
        self.search_var.set('')
        try:
            self.search_entry.delete(0, 'end')
        except Exception:
            pass
        self.refresh()

    def _on_search_key(self, *_):
        self.search_var.set(self.search_entry.get())
        self.search_changed()

    def reset_page(self):
        self.page = 1
        self.refresh()

    def search_changed(self, *_):
        if self._debounce:
            self.after_cancel(self._debounce)
        self._debounce = self.after(220, self.reset_page)

    def turn(self, delta):
        self.page = max(1, min(self.pages, self.page + delta))
        self.refresh()

    def refresh(self):
        if self._closed:
            return
        self.version += 1
        version = self.version
        uid = self.profile_id
        if uid is None:
            self._show_view('empty')
            return
        selected = next((p for p in self.profiles if p['id'] == uid), {})
        self.subtitle.configure(text=f"{selected.get('alias', '本地档案')} · {ORIGINS.get(selected.get('origin'), '本地数据')} · 更新于 {stamp(selected.get('updatedAt'))}")
        tab = self.tabs.get()
        self._show_view(tab)
        if tab == '存档总览':
            self._run('整理存档总览……', lambda: self.core.overview(uid), self.render_overview, generation=version)
        elif tab == '资料浏览':
            dataset = self.dataset
            params = dict(self.filters.get(dataset, {}), q=self.search_var.get(), page=self.page, pageSize=int(self.size.get()))
            if SORTS[dataset]:
                params.update(sort=next(k for k in SORTS[dataset] if FIELD_NAMES.get(k, k) == self.sort_menu.get()), direction='desc' if self.direction.get() == '从高到低' else 'asc')
            self._run('读取' + DATASET_LABELS[dataset] + '……', lambda: self.core.records(uid, dataset, params), self.render_records, generation=version)
        else:
            th.refresh_segmented_contrast(self.tool_tabs)
            include = self.include_expired.get()
            self._run('读取本地库存和历史……', lambda: (self.core.state(uid, include), self.core.overview(uid)), lambda data: (self.render_tools(data[0]), self.render_overview(data[1])), generation=version)

    def render_overview(self, data):
        for key, value in [
            ('rating', data['rating']),
            ('music', data['counts']['music']),
            ('tickets', data['activeStock']),
            ('mile', data.get('mileStock', 0)),
            ('unlocks', data['unlockedSongs']),
        ]:
            self.metrics[key].configure(text=display(value))
        for key, view in self.count_labels.items():
            view.configure(text=str(data['counts'][key]))
        lines = []
        for row in data['history']:
            payload = row['payload']
            if row['action'] == 'grant_ticket':
                title = f"发放票券 #{payload.get('ticketId')} × {payload.get('quantity')}"
            elif row['action'] == 'grant_mile':
                title = f"发放舞里程 +{payload.get('amount')}"
            else:
                title = f"保存歌曲 #{payload.get('musicId')} 解锁"
            lines.append(stamp(row['createdAt']) + '   ' + title)
        self.activity.configure(text='\n'.join(lines) or '尚无本地操作记录。')
        self.pending = data['pending']
        self.pending_label.configure(text=f'有 {len(self.pending)} 笔未确认操作，可沿用原编号重试。' if self.pending else '')
        self.retry_button.configure(state='normal' if self.pending and not self.writing else 'disabled')

    def render_records(self, data):
        dataset = self.dataset
        self.table.delete(*self.table.get_children())
        self.rows = {}
        items = data.get('items', [])
        if 'record' in data:
            columns = {'key': '资料项', 'value': '当前存档值'}
            widths = [200, 600]
            items = [dict(field=k, value=v) for k, v in data['record'].items()]
            values = lambda row: [FIELD_NAMES.get(row['field'], row['field']), display(row['value'])]
        elif dataset == 'music':
            columns = {'name': '曲目', 'level': '谱面', 'achievement': '达成率', 'dx': 'DX分', 'combo': '连击', 'sync': '同步', 'count': '次数'}
            widths = [275, 120, 115, 130, 75, 85, 70]
            values = lambda row: [
                row['catalog'].get('name') or '#' + str(row['musicId']),
                ('宴' if row['musicId'] >= 100000 else 'DX' if row['musicId'] >= 10000 else 'STD') + ' / ' + (LEVELS[row['level']] if 0 <= row['level'] < 5 else str(row['level'])),
                '%.4f%%' % (row['achievement'] / 10000),
                str(row['deluxscoreMax']) + (' / ' + str(row['maxDx']) if row.get('maxDx') else ''),
                COMBO.get(row['comboStatus'], str(row['comboStatus'])),
                SYNC.get(row['syncStatus'], str(row['syncStatus'])),
                row['playCount'],
            ]
        else:
            keys = {
                'maps': ('mapId', 'distance', 'isClear', 'isComplete'),
                'items': ('itemId', 'kindName', 'stock', 'isValid'),
                'characters': ('characterId', 'level', 'awakening', 'useCount'),
                'courses': ('courseId', 'bestAchievement', 'bestDeluxscore', 'playCount'),
                'login-bonuses': ('bonusId', 'point', 'isCurrent', 'isComplete'),
            }[dataset]
            columns = {'name': '名称', **{k: FIELD_NAMES.get(k, '类型' if k == 'kindName' else k) for k in keys}}
            widths = [250, 110, 130, 110, 110]
            values = lambda row: [row.get('catalog', {}).get('name') or '#' + str(row.get(keys[0], '—')), *[display(row.get(k)) for k in keys]]
        self.table.configure(columns=list(columns))
        for (key, title), width in zip(columns.items(), widths):
            self.table.heading(key, text=title)
            self.table.column(key, width=width, minwidth=55, stretch=True)
        for i, row in enumerate(items):
            iid = str(i)
            self.rows[iid] = row
            self.table.insert('', 'end', iid=iid, values=values(row), tags=('alternate',) if i % 2 else ())
        self.page = data.get('page', 1)
        self.pages = data.get('pages', 1)
        self.page_label.configure(text=f"共 {data['total']} 条 · 第 {self.page} / {self.pages} 页 · 双击查看详情")
        self.prev_button.configure(state='normal' if self.page > 1 else 'disabled')
        self.next_button.configure(state='normal' if self.page < self.pages else 'disabled')
        self.filter_label.configure(text=f"{len(self.filters.get(dataset, {}))} 项筛选生效" if self.filters.get(dataset) else '无附加筛选')

    def render_tools(self, data):
        self.tools_table.delete(*self.tools_table.get_children())
        self.tool_rows = {}
        kind = self.tool_tabs.get()
        if kind == '票券库存':
            rows = data['tickets']['userChargeList']
            values = lambda r: [r['name'], r['stock'], stamp(r['expiresAt']), '已过期' if r['expired'] else '有效']
        elif kind == '解锁记录':
            rows = data['unlocks']
            values = lambda r: [r['name'], '#' + str(r['musicId']), ' / '.join(r['kinds']), '仅本地']
        else:
            rows = data['history']
            labels = {'grant_ticket': '发放票券', 'grant_mile': '发放舞里程', 'unlock_song': '本地解锁'}
            values = lambda r: [labels.get(r['action'], r['action']), r['operationId'][:8], stamp(r['createdAt']), '已记录']
        for i, row in enumerate(rows):
            self.tools_table.insert('', 'end', iid=str(i), values=values(row), tags=('alternate',) if i % 2 else ())
            self.tool_rows[str(i)] = row
        mile_stock = data.get('mileStock', 0)
        if hasattr(self, 'mile_stock_pill'):
            self.mile_stock_pill.configure(text=f'  当前库存 {mile_stock} / 99999  ')
        self.inventory_label.configure(
            text=f"有效库存 {data['tickets']['activeStock']} 张 · 过期 {data['tickets']['expiredStock']} 张 · 舞里程 {mile_stock} · 解锁 {len(data['unlocks'])} 首 · 历史 {data['historyTotal']} 笔"
        )

    def layout_cards(self, event=None):
        if event is not None and event.widget not in (self, getattr(self, '_canvas', None)):
            return
        try:
            stacked = self.winfo_width() / max(self._get_widget_scaling(), 0.1) < 850
        except Exception:
            stacked = False
        if self._stacked == stacked:
            return
        self._stacked = stacked
        self.ticket_card.grid_configure(row=0, column=0, columnspan=2 if stacked else 1, padx=(0, 0) if stacked else (0, 10), pady=(0, 10) if stacked else 0)
        self.song_card.grid_configure(row=1 if stacked else 0, column=0 if stacked else 1, columnspan=2 if stacked else 1)

    def detail(self, title, data):
        win = ctk.CTkToplevel(self)
        win.title(title)
        win.geometry('720x560')
        win.transient(self)
        win.configure(fg_color=th.BG)
        th.label(win, title, 19, True).pack(anchor='w', padx=22, pady=(18, 10))
        box = ctk.CTkTextbox(win, font=th.font(11, mono=True), wrap='word', fg_color=th.SURFACE, text_color=th.INK, border_width=1, border_color=th.BORDER, corner_radius=16)
        box.pack(fill='both', expand=True, padx=22, pady=(0, 18))
        box.insert('1.0', json.dumps(data, ensure_ascii=False, indent=2))
        box.configure(state='disabled')

    def record_detail(self):
        selected = self.table.selection()
        if selected:
            self.detail(DATASET_LABELS[self.dataset] + ' · 本地详情', self.rows[selected[0]])

    def tool_detail(self):
        selected = self.tools_table.selection()
        if selected:
            self.detail('本地记录与回执', self.tool_rows[selected[0]])

    def filter_dialog(self):
        fields = FILTERS[self.dataset]
        if not fields:
            self.status.configure(text='当前资料页不需要附加筛选')
            return
        dataset = self.dataset
        win = ctk.CTkToplevel(self)
        win.title('筛选' + DATASET_LABELS[dataset])
        win.geometry('520x480')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)
        th.label(win, '筛选' + DATASET_LABELS[dataset], 19, True).pack(anchor='w', padx=24, pady=(20, 14))
        variables = {}
        for key, title in fields:
            th.label(win, title, 11, color=th.MUTED).pack(anchor='w', padx=24)
            choices = FILTER_CHOICES.get(key)
            current = str(self.filters.get(dataset, {}).get(key, ''))
            var = tk.StringVar(value=next((lbl for lbl, val in choices.items() if val == current), '不限') if choices else current)
            variables[key] = var
            control = th.option_menu(win, values=list(choices), variable=var, height=35) if choices else th.entry(win, textvariable=var, height=35, placeholder='留空不限')
            control.pack(fill='x', padx=24, pady=(3, 10))

        def apply():
            values = {k: FILTER_CHOICES[k].get(v.get(), '') if k in FILTER_CHOICES else v.get().strip() for k, v in variables.items()}
            self.filters[dataset] = {k: v for k, v in values.items() if v != ''}
            self.page = 1
            win.destroy()
            self.refresh()

        def clear():
            self.filters[dataset] = {}
            self.page = 1
            win.destroy()
            self.refresh()

        actions = ctk.CTkFrame(win, fg_color='transparent')
        actions.pack(fill='x', padx=24, pady=14)
        th.button(actions, '清除筛选', clear, variant='secondary', width=108).pack(side='left')
        th.button(actions, '应用筛选', apply, variant='primary', width=136).pack(side='right')

    def new_profile(self):
        if self.writing:
            return
        name = ctk.CTkInputDialog(text='存档名称（与游戏/官方账号昵称无关）', title='新建本地空白档案').get_input()
        if name:
            self._run('创建本地档案……', lambda: self.core.create_profile(name), lambda p: self._reload_profiles(p['id']), True)

    def rename_profile(self):
        if not self.profile_id or self.writing:
            return
        name = ctk.CTkInputDialog(text='新的本地存档名称（不会修改游戏昵称）', title='重命名档案').get_input()
        if name:
            uid = self.profile_id
            self._run('保存存档名称……', lambda: self.core.rename(uid, name), lambda _: self._reload_profiles(uid), True)

    def import_dialog(self):
        if self.writing or self._previewing_import:
            return
        path = filedialog.askopenfilename(parent=self, title='导入旧工具SQLite数据库或ScoreDesk快照', filetypes=[('存档文件', '*.db *.sqlite *.sqlite3 *.json'), ('所有文件', '*.*')])
        if not path:
            return
        if Path(path).suffix.lower() == '.json':
            if messagebox.askyesno('导入本地快照', '仅导入到独立本地档案，不会写入游戏或官服。\n继续导入所选JSON快照？', parent=self):
                self._run('导入本地快照……', lambda: self.core.import_snapshot(path), lambda p: self._reload_profiles(p['id']), True)
            return
        self._previewing_import = True
        def _finish_preview(fn_path):
            try:
                return self.core.preview_legacy(fn_path)
            finally:
                self._previewing_import = False
        self._run('只读检查原数据库……', lambda: _finish_preview(path), self.confirm_import)

    def confirm_import(self, preview):
        win = ctk.CTkToplevel(self)
        win.title('导入旧工具存档')
        win.geometry('640x480')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)
        th.label(win, '只读导入 · 原数据库不改动', 19, True).pack(anchor='w', padx=24, pady=(20, 6))
        th.label(win, '选择要迁入的玩家，不导入网页会话或卡片凭据。', 11, color=th.MUTED).pack(anchor='w', padx=24, pady=(0, 12))
        area = ctk.CTkScrollableFrame(win, fg_color=th.SURFACE, corner_radius=10, border_width=1, border_color=th.BORDER)
        area.pack(fill='both', expand=True, padx=24, pady=6)
        choices = []
        for p in preview['players']:
            var = tk.BooleanVar(value=True)
            choices.append((p['sourceId'], var))
            ctk.CTkCheckBox(area, text=f"{p['name']} · …{str(p['sourceId'])[-4:]} · {p['counts']['music']} 条谱面", variable=var, font=th.font(12), checkbox_width=18, checkbox_height=18, fg_color=th.ACCENT).pack(anchor='w', padx=12, pady=10)

        def proceed():
            selected = [uid for uid, var in choices if var.get()]
            if not selected:
                return
            win.destroy()
            self._run('迁入存档与本地操作历史……', lambda: self.core.import_legacy(preview['path'], selected), lambda rows: self._reload_profiles(rows[0]['id'] if rows else None), True)

        th.button(win, '确认导入为本地档案', proceed, variant='primary', width=180).pack(anchor='e', padx=24, pady=16)

    def refresh_source(self):
        if not self.profile_id or self.writing:
            return
        p = next(x for x in self.profiles if x['id'] == self.profile_id)
        if not p['canRefresh']:
            self.status.configure(text='当前为空白本地档案，无外部同步来源。')
            return
        if messagebox.askyesno('从来源重新同步', '重新读取原文件并更新八类缓存（保留本地票券、解锁与历史，不联网）。', parent=self):
            uid = self.profile_id
            self._run('读取来源并事务更新存档……', lambda: self.core.refresh(uid), lambda _: self._reload_profiles(uid), True)

    def export(self):
        if not self.profile_id or self.writing:
            return
        path = filedialog.asksaveasfilename(parent=self, title='导出本地存档快照（含个人资料，请勿公开）', defaultextension='.json', initialfile='本地存档快照.json', filetypes=[('JSON', '*.json')])
        if path:
            uid = self.profile_id
            self._run('导出本地快照……', lambda: self.core.export_snapshot(uid, path), lambda r: self.detail('存档已导出 · 请勿公开分享', r), True)

    def update_unlock_title(self, *_):
        value = self.unlock_id.get().strip()
        row = self.owner.service.by_id.get(int(value)) if (value.isascii() and value.isdigit()) else None
        self.unlock_title.configure(text=row['title'] if row else '未匹配曲库编号；仅保存本地权限记录')

    def song_picker(self):
        win = ctk.CTkToplevel(self)
        win.title('选择本地解锁曲目')
        win.geometry('720x560')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)
        q = tk.StringVar()
        entry = th.entry(win, textvariable=q, placeholder='搜索曲名、资源 ID、动画 ID 或艺术家', height=38)
        entry.pack(fill='x', padx=20, pady=(16, 10))
        frame, view = th.styled_table(win, {'id': '资源ID', 'kind': '类型', 'name': '曲名'}, [90, 75, 470], height=11, style_name='Archive.Treeview')
        frame.pack(fill='both', expand=True, padx=20, pady=(0, 12))
        mapping = {}

        def refresh(*_):
            view.delete(*view.get_children())
            mapping.clear()
            for i, row in enumerate(self.owner.service.search(q.get())):
                key = str(row['music_id'])
                mapping[key] = row
                view.insert('', 'end', iid=key, values=[key, '宴' if row['music_id'] >= 100000 else 'DX' if row['music_id'] >= 10000 else 'STD', row['title']], tags=('alternate',) if i % 2 else ())

        def selected(*_):
            values = view.selection()
            if values:
                self.unlock_id.set(str(mapping[values[0]]['music_id']))
                win.destroy()

        q.trace_add('write', refresh)
        view.bind('<Double-1>', selected)
        view.bind('<Return>', selected)
        th.button(win, '选择此曲目', selected, variant='primary', width=128).pack(anchor='e', padx=20, pady=(0, 16))
        refresh()
        entry.focus_set()

    def grant(self):
        if not self.profile_id or self.writing:
            return
        try:
            q_raw, d_raw = self.quantity.get().strip(), self.days.get().strip()
            if not (q_raw.isascii() and q_raw.isdigit() and d_raw.isascii() and d_raw.isdigit()):
                raise ValueError('数量需为 1～99，有效期需为 1～365 天')
            quantity = int(q_raw)
            days = int(d_raw)
            ticket = self.ticket_map[self.ticket_menu.get()]
            if not 1 <= quantity <= 99 or not 1 <= days <= 365:
                raise ValueError('数量需为 1～99，有效期需为 1～365 天')
        except (ValueError, KeyError) as error:
            self.status.configure(text=str(error), text_color=th.DANGER)
            return
        if messagebox.askyesno('确认本地发放', f'仅在当前本地档案发放：\n{self.ticket_menu.get()}\n数量 {quantity} 张，有效期 {days} 天\n\n不会发放到实际游戏或官服。', parent=self):
            uid = self.profile_id
            self._run('保存票券批次与回执……', lambda: self.core.perform(uid, 'grant_ticket', dict(ticketId=ticket, quantity=quantity, validDays=days)), lambda _: self.refresh(), True)

    def grant_mile(self):
        if not self.profile_id or self.writing:
            return
        try:
            raw = self.mile_amount.get().strip()
            if not (raw.isascii() and raw.isdigit()):
                raise ValueError('舞里程数量需为 1～99999')
            amount = int(raw)
            if not 1 <= amount <= 99999:
                raise ValueError('舞里程数量需为 1～99999')
        except ValueError as error:
            self.status.configure(text=str(error), text_color=th.DANGER)
            return
        if messagebox.askyesno('确认本地发放舞里程', f'仅在当前本地档案发放舞里程 +{amount}（总上限 99999）。\n\n不会发放到实际游戏或官服。', parent=self):
            uid = self.profile_id
            self._run('保存本地舞里程记录……', lambda: self.core.perform(uid, 'grant_mile', dict(amount=amount)), lambda _: self.refresh(), True)

    def unlock(self):
        if not self.profile_id or self.writing:
            return
        try:
            raw = self.unlock_id.get().strip()
            if not (raw.isascii() and raw.isdigit()):
                raise ValueError('歌曲编号需为 1～999999')
            mid = int(raw)
            if not 1 <= mid <= 999999:
                raise ValueError('歌曲编号需为 1～999999')
        except ValueError:
            self.status.configure(text='请填写有效歌曲资源 ID 或从曲库选择', text_color=th.DANGER)
            return
        kinds = ['music'] + (['master'] if self.unlock_master.get() else []) + (['remaster'] if self.remaster.get() else [])
        if messagebox.askyesno('确认本地解锁', f"为当前本地档案保存歌曲 #{mid} 的 {' / '.join(kinds)} 权限。\n不会修改游戏资源或官方账号。", parent=self):
            uid = self.profile_id
            self._run('保存本地解锁记录……', lambda: self.core.perform(uid, 'unlock_song', dict(musicId=mid, kinds=kinds)), lambda _: self.refresh(), True)

    def retry_pending(self):
        if not self.profile_id or self.writing or not getattr(self, 'pending', None):
            return
        pending = self.pending[0]
        uid = self.profile_id
        if messagebox.askyesno('重试未确认的本地操作', f"沿用原操作编号重试：\n操作：{pending['action']}\n参数：{display(pending['payload'])}", parent=self):
            self._run('沿用原编号核对本地结果……', lambda: self.core.retry(uid, pending['id']), lambda _: self.refresh(), True)

    def destroy(self):
        if self._closed:
            return
        self._closed = True
        for key in ('timer', '_debounce'):
            value = getattr(self, key, None)
            if value:
                try:
                    self.after_cancel(value)
                except tk.TclError:
                    pass
        if hasattr(self, 'pool'):
            self.pool.submit(self.core.close)
            self.pool.shutdown(wait=False, cancel_futures=False)
        elif hasattr(self, 'core'):
            self.core.close()
        super().destroy()
