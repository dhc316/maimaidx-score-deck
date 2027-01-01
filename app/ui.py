"""ScoreDesk Luminous Soft-Flat Native Windows Interface."""
import copy
import json
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

import runtime as rt
import theme as th
from markdown_view import render_markdown
from round_modes import MAX_TRACKS, mode_from_label, mode_label, round_hint, slot_labels, track_count
from scrolling import ScrollRouter
from service import (
    COMBO_LABELS,
    DIFFICULTIES,
    JUDGES,
    NOTES,
    ROUND_WAIT_SECONDS,
    SYNC_CHOICES,
    SYNC_LABELS,
    DeskService,
    chart_kind,
    normalize_numeric_inputs,
    sync_code,
)

ctk.set_appearance_mode('light')


def music_change_line(c):
    b, a = c['before'], c['after']
    if b is None:
        return (
            f"ID{c['music_id']} {DIFFICULTIES[c['level']]}：【新增谱面】"
            f"达成 {a['achievement'] / 10000:.4f}% · DX {a['deluxscoreMax']} · 首次次数 {a['playCount']} · "
            f"{COMBO_LABELS.get(a.get('comboStatus', 0), '未知')} / {SYNC_LABELS.get(a.get('syncStatus', 0), '未知')}"
        )
    return (
        f"ID{c['music_id']} {DIFFICULTIES[c['level']]}："
        f"达成 {b['achievement'] / 10000:.4f}% → {a['achievement'] / 10000:.4f}% · "
        f"DX {b['deluxscoreMax']} → {a['deluxscoreMax']} · 次数 {b['playCount']} → {a['playCount']} · "
        f"{COMBO_LABELS.get(b.get('comboStatus', 0), '未知')}→{COMBO_LABELS.get(a.get('comboStatus', 0), '未知')} / "
        f"{SYNC_LABELS.get(b.get('syncStatus', 0), '未知')}→{SYNC_LABELS.get(a.get('syncStatus', 0), '未知')}"
    )


class DeskApp(ctk.CTk):
    def __init__(self, demo=False):
        super().__init__()
        self.demo = demo
        self.service = DeskService()
        self.current = None
        self.current_level = 2
        self.draft_id = None
        self.pending_payload = None
        self.review_window = None
        self.fields = {}
        self.judges = {}
        self._judge_entries = []
        self._ring_cache_key = None
        self._bar_cache_key = None
        self.page = 'work'
        self._refresh_pending = None
        self._toast_timer = None
        self._poll_timer = None
        self._conn_timer = None
        self._closed = False
        self.slots = [{} for _ in range(MAX_TRACKS)]
        self.active_slot = 0
        self.round_mode = tk.StringVar(value='three')

        self.title(f"maimai-cn-dhcToolkit v{self.service.config['version']}")
        scale = getattr(self, '_get_window_scaling', lambda: 1)()
        width = min(1440, int((self.winfo_screenwidth() - 70) / scale))
        height = min(920, int((self.winfo_screenheight() - 105) / scale))
        self.geometry(f'{width}x{height}')
        self.minsize(min(1000, width), min(640, height))
        self.configure(fg_color=th.BG)

        th.configure_treeview(self, 'ScoreDesk.Treeview', rowheight=40)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._sidebar()
        self.shell = ctk.CTkFrame(self, fg_color=th.BG, corner_radius=0)
        self.shell.grid(row=0, column=1, sticky='nsew')
        self.shell.grid_columnconfigure(0, weight=1)
        self.shell.grid_rowconfigure(2, weight=1)

        self._header()
        self._toast_bar()

        self.content = ctk.CTkFrame(self.shell, fg_color='transparent')
        self.content.grid(row=2, column=0, sticky='nsew', padx=22, pady=(0, 18))
        self.content.grid_rowconfigure(0, weight=1)
        self.content.grid_columnconfigure(0, weight=1)

        self.pages = {}
        self._work()
        self._library()
        self._account()
        self._unlock()
        self._archive()
        self._history()
        self._settings()
        self._help()

        initial = 'work' if (
            self.service.profiles.active_machine()
            and self.service.profiles.active_account()
            and self.service.config.get('game_package')
        ) else 'settings'
        self.show_page(initial)

        self.scroll_router = ScrollRouter(self)
        self._bind_shortcuts()
        self.protocol('WM_DELETE_WINDOW', self.close)
        self._poll_timer = self.after(100, self.poll)
        self.after(150, self.update_validation)
        self.refresh_connectivity()
        self._conn_timer = self.after(15000, self._connectivity_tick)

    def _bind_shortcuts(self):
        self.bind('<Control-k>', lambda _e: self.song_dialog() if self.page == 'work' else None)
        self.bind('<Control-K>', lambda _e: self.song_dialog() if self.page == 'work' else None)
        self.bind('<Control-i>', lambda _e: self.recognize_image() if self.page == 'work' else None)
        self.bind('<Control-I>', lambda _e: self.recognize_image() if self.page == 'work' else None)
        self.bind('<Control-s>', lambda _e: self.save_draft() if self.page == 'work' else None)
        self.bind('<Control-S>', lambda _e: self.save_draft() if self.page == 'work' else None)
        self.bind('<Control-Return>', lambda _e: self.preview() if self.page == 'work' and self.preview_button.cget('state') == 'normal' else None)
        for idx in range(1, MAX_TRACKS + 1):
            self.bind(f'<Control-Key-{idx}>', lambda _e, n=idx: self._shortcut_slot(n))

    def _shortcut_slot(self, n):
        if self.page != 'work':
            return
        if n <= track_count(self.round_mode.get()):
            self.switch_slot(f'第{n}首')

    def _sidebar(self):
        side = ctk.CTkFrame(self, width=224, corner_radius=0, fg_color=th.RAIL, border_width=0)
        side.grid(row=0, column=0, sticky='ns')
        side.grid_propagate(False)

        # Subtle vertical hairline divider on right edge of rail
        sep = ctk.CTkFrame(side, width=1, fg_color=th.BORDER)
        sep.place(relx=1.0, rely=0, relheight=1.0, anchor='ne')

        # Layered Brand Header
        brand = ctk.CTkFrame(side, fg_color='transparent')
        brand.pack(fill='x', padx=20, pady=(22, 20))
        self._logo_img = th.brand_logo(40)
        ctk.CTkLabel(brand, image=self._logo_img, text='').pack(side='left')
        btxt = ctk.CTkFrame(brand, fg_color='transparent')
        btxt.pack(side='left', padx=(11, 0))
        th.label(btxt, 'maimai-cn-dhcToolkit', 12, True, th.INK).pack(anchor='w')
        th.label(btxt, f"v{self.service.config['version']} · 舞萌DX2027", 10, False, th.MUTED).pack(anchor='w')

        # Light Capsule Navigation Items with crisp vector icons
        self.nav = {}
        self._nav_icons = {}
        nav_items = [
            ('work', '成绩工作台'),
            ('library', '本地曲目库'),
            ('account', '物品发放'),
            ('unlock', '歌曲解锁'),
            ('archive', '存档中心'),
            ('history', '历史与草稿'),
            ('settings', '设备与设置'),
            ('help', '使用说明'),
        ]
        for key, txt in nav_items:
            ic_idle = th.icon(key, th.INK_SOFT, size=18)
            ic_active = th.icon(key, th.ACCENT, size=18)
            self._nav_icons[key] = (ic_idle, ic_active)
            b = ctk.CTkButton(
                side,
                text='  ' + txt,
                image=ic_idle,
                compound='left',
                command=lambda k=key: self.show_page(k),
                anchor='w',
                height=44,
                corner_radius=22,
                font=th.font(13, True),
                fg_color='transparent',
                hover_color='#EBF0FE',
                text_color=th.INK_SOFT,
            )
            b.pack(fill='x', padx=14, pady=3)
            self.nav[key] = b

        # Floating Bottom Shortcut & Local Storage Pill Card
        bottom = th.card(side, radius=18, border=True, fg=th.SURFACE)
        bottom.pack(side='bottom', fill='x', padx=14, pady=16)
        hdr = ctk.CTkFrame(bottom, fg_color='transparent')
        hdr.pack(fill='x', padx=13, pady=(11, 5))
        dot = ctk.CTkFrame(hdr, width=8, height=8, corner_radius=4, fg_color=th.SUCCESS)
        dot.pack(side='left', padx=(0, 6))
        th.label(hdr, '本机离线工作区', 11, True, th.INK).pack(side='left')
        th.label(
            bottom,
            'Ctrl+K 搜曲 · Ctrl+I 识图\nCtrl+S 草稿 · Ctrl+1~4 切首',
            10,
            color=th.MUTED,
            justify='left',
        ).pack(anchor='w', padx=13, pady=(0, 11))

    def _header(self):
        # Seamless pastel aurora gradient ribbon with true alpha-blended typography
        header = ctk.CTkFrame(self.shell, fg_color=th.BG, height=76, corner_radius=0)
        header.grid(row=0, column=0, sticky='ew')
        header.grid_propagate(False)

        self._hdr_bg_img = th.header_banner_image('成绩工作台', '曲目选择 · 分项录入 · 本地预览与差分确认', 1600, 76)
        self._hdr_banner_lbl = ctk.CTkLabel(header, image=self._hdr_bg_img, text='', anchor='w', width=1600, height=76)
        self._hdr_banner_lbl.place(x=0, y=0)

        # Unmapped logical labels kept in sync for smoke tests & external inspection
        self.heading = th.label(header, '成绩工作台', 22, True, th.INK)
        self.subheading = th.label(header, '曲目选择 · 分项录入 · 本地预览与差分确认', 11, color=th.MUTED)

        # Right floating white status capsules
        right_col = ctk.CTkFrame(header, fg_color='#E6EEFC', corner_radius=18)
        right_col.place(relx=1.0, y=20, x=-24, anchor='ne')

        self.mode_chip = th.pill(
            right_col,
            '演示模式 · 禁止联网' if self.demo else '本地模式 · 尚未联网',
            th.ACCENT,
            th.SURFACE,
            size=11,
            height=32,
        )
        self.mode_chip.pack(side='left', padx=(0, 8))

        id_pill = th.card(right_col, radius=16, border=True, fg=th.SURFACE)
        id_pill.pack(side='left')
        self.identity_label = th.label(id_pill, '', 11, True, th.INK_SOFT, justify='right')
        self.identity_label.pack(padx=14, pady=6)
        self.refresh_identity()

    def _toast_bar(self):
        self.toast_frame = th.card(self.shell, radius=16, border=True, fg=th.SURFACE)
        self.toast_frame.grid(row=1, column=0, sticky='ew', padx=22, pady=(0, 8))
        self.toast_frame.grid_columnconfigure(0, weight=1)
        self.toast_label = th.label(self.toast_frame, '', 12, True, th.INK, justify='left', anchor='w', wraplength=900)
        self.toast_label.grid(row=0, column=0, sticky='w', padx=(16, 10), pady=9)
        self.toast_close = th.button(self.toast_frame, '知道了', self._hide_toast, variant='subtle', width=68, height=28, size=11)
        self.toast_close.grid(row=0, column=1, padx=(0, 10), pady=6)
        self.toast_frame.grid_remove()

    def _hide_toast(self):
        if self._toast_timer:
            try:
                self.after_cancel(self._toast_timer)
            except Exception:
                pass
            self._toast_timer = None
        self.toast_frame.grid_remove()

    def toast(self, message, error=False):
        if self._toast_timer:
            try:
                self.after_cancel(self._toast_timer)
            except Exception:
                pass
            self._toast_timer = None
        bg = th.DANGER_SOFT if error else th.SURFACE
        border = '#F6BAC7' if error else '#C7D3FA'
        fg = th.DANGER if error else th.ACCENT
        prefix = '需要处理：' if error else '✓  '
        self.toast_frame.configure(fg_color=bg, border_color=border)
        self.toast_label.configure(text=prefix + str(message), text_color=fg)
        self.toast_frame.grid(row=1, column=0, sticky='ew', padx=22, pady=(0, 8))
        self._toast_timer = self.after(9000 if error else 4500, self._hide_toast)

    def _new_page(self, key):
        page = ctk.CTkFrame(self.content, fg_color='transparent')
        page.grid(row=0, column=0, sticky='nsew')
        self.pages[key] = page
        return page

    def show_page(self, key):
        if key not in self.pages:
            return
        for k, p in self.pages.items():
            if k == key:
                p.grid(row=0, column=0, sticky='nsew')
                p.tkraise()
            else:
                p.grid_remove()
        self.page = key
        titles = {
            'work': ('成绩工作台', '曲目选择 · 分项录入 · 本地预览与差分确认'),
            'library': ('本地曲目库', '只读本机资源目录 · 支持曲名 / ID / 动画 ID / 艺术家检索'),
            'account': ('物品发放', '独立于成绩上传与存档中心 · 功能票办理 / 发放舞里程 / 通用物品只读核查'),
            'unlock': ('歌曲解锁', '独立于成绩上传与物品发放 · 仅补写缺失难度权限，绝不改动成绩与游玩次数'),
            'archive': ('存档中心', '独立本地档案 · 资料浏览、筛选与离线快照管理'),
            'history': ('历史与草稿', '回执核对 · 脱敏导出 · 本地草稿管理'),
            'settings': ('设备与设置', '机台 / 账号 / 等待节奏 / 游戏资源 · 默认纯离线'),
            'help': ('使用说明', '完整流程、兼容性要求与常见问题'),
        }
        self.heading.configure(text=titles[key][0])
        self.subheading.configure(text=titles[key][1])
        self._hdr_bg_img = th.header_banner_image(titles[key][0], titles[key][1], 1600, 76)
        self._hdr_banner_lbl.configure(image=self._hdr_bg_img)
        for k, b in self.nav.items():
            active = k == key
            ic_idle, ic_active = self._nav_icons[k]
            b.configure(
                fg_color=th.ACCENT_SOFT if active else 'transparent',
                hover_color='#DCE3FF' if active else '#EBF0FE',
                text_color=th.ACCENT if active else th.INK_SOFT,
                image=ic_active if active else ic_idle,
            )
        if key == 'history':
            self.refresh_history()
        if key == 'account' and getattr(self, 'account_page', None) is not None:
            self.account_page.refresh()
        if key == 'unlock' and getattr(self, 'unlock_page', None) is not None:
            self.unlock_page.refresh()

    def _account(self):
        from account_ui import AccountToolPage
        page = self._new_page('account')
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)
        try:
            self.account_page = AccountToolPage(page, self, page_mode='items')
            self.account_page.grid(row=0, column=0, sticky='nsew')
        except Exception as error:
            for child in page.winfo_children():
                child.destroy()
            self.account_page = None
            th.label(page, '物品发放页面暂时无法打开', 20, True, th.DANGER).pack(anchor='w', padx=20, pady=(24, 8))
            th.label(page, '不影响成绩工作台与本地存档。\n\n' + str(error), 12, color=th.MUTED, wraplength=780, justify='left').pack(anchor='w', padx=20)

    def _unlock(self):
        from account_ui import AccountToolPage
        page = self._new_page('unlock')
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)
        try:
            self.unlock_page = AccountToolPage(page, self, page_mode='unlock')
            self.unlock_page.grid(row=0, column=0, sticky='nsew')
        except Exception as error:
            for child in page.winfo_children():
                child.destroy()
            self.unlock_page = None
            th.label(page, '歌曲解锁页面暂时无法打开', 20, True, th.DANGER).pack(anchor='w', padx=20, pady=(24, 8))
            th.label(page, '不影响成绩工作台与本地存档。\n\n' + str(error), 12, color=th.MUTED, wraplength=780, justify='left').pack(anchor='w', padx=20)

    def _archive(self):
        from archive_ui import ArchivePage
        page = self._new_page('archive')
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)
        try:
            self.archive_page = ArchivePage(page, self)
            self.archive_page.grid(row=0, column=0, sticky='nsew')
        except Exception as error:
            for child in page.winfo_children():
                child.destroy()
            self.archive_page = None
            th.label(page, '存档中心暂时无法打开', 20, True, th.DANGER).pack(anchor='w', padx=20, pady=(24, 8))
            th.label(page, '不影响其他页面。\n\n' + str(error), 12, color=th.MUTED, wraplength=780, justify='left').pack(anchor='w', padx=20)

    def _compact_field(self, parent, key, title, row, col, placeholder=''):
        box = ctk.CTkFrame(parent, fg_color='transparent')
        box.grid(row=row, column=col, sticky='ew', padx=5, pady=4)
        parent.grid_columnconfigure(col, weight=1)
        th.label(box, title, 10, True, th.MUTED).pack(anchor='w', padx=4, pady=(0, 4))
        v = tk.StringVar()
        self.fields[key] = v
        e = th.entry(box, textvariable=v, placeholder=placeholder, height=38, size=13)
        e.pack(fill='x')
        v.trace_add('write', self.schedule_validation)
        return e

    def _work(self):
        page = self._new_page('work')
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(0, weight=1)

        form = th.scroll_frame(page, corner_radius=0)
        form.grid(row=0, column=0, sticky='nsew', padx=(0, 14))
        form.grid_columnconfigure(0, weight=1)
        self.work_scroll = form

        # 1. Floating Pill Deck Switcher + Quick Actions
        roundbar = th.card(form, radius=20)
        roundbar.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        roundbar.grid_columnconfigure(0, weight=1)

        top_row = ctk.CTkFrame(roundbar, fg_color='transparent')
        top_row.grid(row=0, column=0, sticky='ew', padx=16, pady=(10, 6))
        self.mode_selector = ctk.CTkSegmentedButton(
            top_row,
            values=['单首', '两首', '标准三曲', '四首'],
            command=self.change_mode,
            font=th.font(12, True),
            height=36,
            corner_radius=18,
            fg_color=th.INPUT_BG,
            selected_color=th.ACCENT,
            selected_hover_color=th.ACCENT_HOVER,
            unselected_color=th.INPUT_BG,
            unselected_hover_color='#E2E7F8',
            text_color=th.INK_SOFT,
        )
        self.mode_selector.pack(side='left')
        self.mode_selector.set('标准三曲')
        th.refresh_segmented_contrast(self.mode_selector)

        self.image_import_button = th.button(top_row, '识别成绩图', self.recognize_image, variant='primary', width=128, height=36, icon_name='camera')
        self.image_import_button.pack(side='right')
        th.button(top_row, '搜索曲目', self.song_dialog, variant='soft', width=116, height=36, icon_name='search').pack(side='right', padx=(0, 8))

        slot_row = ctk.CTkFrame(roundbar, fg_color='transparent')
        slot_row.grid(row=1, column=0, sticky='ew', padx=18, pady=(2, 8))
        slot_row.grid_columnconfigure(0, weight=1)
        self.slot_selector = ctk.CTkSegmentedButton(
            slot_row,
            values=['第1首', '第2首', '第3首'],
            command=self.switch_slot,
            font=th.font(12, True),
            height=34,
            corner_radius=17,
            fg_color=th.INPUT_BG,
            selected_color=th.ACCENT,
            selected_hover_color=th.ACCENT_HOVER,
            unselected_color=th.INPUT_BG,
            unselected_hover_color='#E2E7F8',
            text_color=th.INK_SOFT,
        )
        self.slot_selector.grid(row=0, column=0, sticky='ew')
        self.slot_selector.set('第1首')
        th.refresh_segmented_contrast(self.slot_selector)

        self.round_hint = th.label(roundbar, round_hint('three'), 10, color=th.MUTED, anchor='w')
        self.round_hint.grid(row=2, column=0, sticky='w', padx=18, pady=(0, 8))

        # 2. Pastel-Washed Song & Difficulty Hero Card
        song = th.card(form, radius=20)
        song.grid(row=1, column=0, sticky='ew', pady=(0, 10))
        song.grid_columnconfigure(0, weight=1)
        self.song_card = song

        # Pastel wash inner banner that shifts tint with difficulty!
        self.song_wash = th.soft_panel(song, radius=15, fg=th.ACCENT_TINT)
        self.song_wash.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 8))
        self.song_wash.grid_columnconfigure(1, weight=1)

        self.chart_kind_pill = th.pill(self.song_wash, '未选曲', th.MUTED, th.SURFACE, size=10, height=24)
        self.chart_kind_pill.grid(row=0, column=0, padx=(12, 10), pady=(10, 2), sticky='w')
        self.song_title = th.label(self.song_wash, '点击「搜索曲目」或按 Ctrl+K 选择谱面', 17, True, th.INK, anchor='w')
        self.song_title.grid(row=0, column=1, sticky='w', padx=(0, 12), pady=(10, 2))
        self.song_info = th.label(self.song_wash, '支持曲名 / 官服 ID / 动画 ID / 艺术家检索', 11, color=th.MUTED, anchor='w')
        self.song_info.grid(row=1, column=0, columnspan=2, sticky='w', padx=14, pady=(0, 9))

        self.difficulty = ctk.CTkSegmentedButton(
            song,
            values=list(DIFFICULTIES),
            command=self.select_difficulty,
            font=th.font(11, True),
            height=34,
            corner_radius=17,
            fg_color=th.INPUT_BG,
            selected_color=th.DIFF_COLORS['EXPERT'][0],
            selected_hover_color=th.DIFF_COLORS['EXPERT'][1],
            unselected_color=th.INPUT_BG,
            unselected_hover_color='#E2E7F8',
            text_color=th.INK_SOFT,
            text_color_disabled=th.MUTED,
        )
        self.difficulty.grid(row=1, column=0, sticky='ew', padx=14, pady=(0, 10))
        self.difficulty.set('EXPERT')
        th.refresh_segmented_contrast(self.difficulty)

        # 3. Streamlined Score Inputs + Live Distribution Bar + 25-Cell Matrix
        score_card = th.card(form, radius=20)
        score_card.grid(row=2, column=0, sticky='ew', pady=(0, 10))
        score_card.grid_columnconfigure(0, weight=1)

        top_inputs = ctk.CTkFrame(score_card, fg_color='transparent')
        top_inputs.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
        self._compact_field(top_inputs, 'achievement', '达成率 %', 0, 0, '100.5000')
        self._compact_field(top_inputs, 'dx_score', 'DX 分', 0, 1, '1878')
        self._compact_field(top_inputs, 'max_combo', '最大连击', 0, 2, 'Combo')
        self._compact_field(top_inputs, 'fast', 'FAST', 0, 3, '0')
        self._compact_field(top_inputs, 'late', 'LATE', 0, 4, '0')

        # Soft capsule strip for Rank / Combo / Sync
        badge_row = th.soft_panel(score_card, radius=16, fg=th.SURFACE_TINT)
        badge_row.grid(row=1, column=0, sticky='ew', padx=16, pady=(4, 8))
        badge_row.grid_columnconfigure((0, 1, 2), weight=1)

        rbox = ctk.CTkFrame(badge_row, fg_color='transparent')
        rbox.grid(row=0, column=0, sticky='w', padx=14, pady=8)
        th.label(rbox, '评级', 10, True, th.MUTED).pack(side='left', padx=(0, 8))
        self.rank_label = th.label(rbox, '—', 16, True, th.ACCENT)
        self.rank_label.pack(side='left')

        cbox = ctk.CTkFrame(badge_row, fg_color='transparent')
        cbox.grid(row=0, column=1, sticky='w', padx=14, pady=8)
        th.label(cbox, '连击徽章', 10, True, th.MUTED).pack(side='left', padx=(0, 8))
        self.combo_badge_label = th.label(cbox, '待录完判定', 14, True, th.ACCENT)
        self.combo_badge_label.pack(side='left')

        sbox = ctk.CTkFrame(badge_row, fg_color='transparent')
        sbox.grid(row=0, column=2, sticky='e', padx=12, pady=6)
        th.label(sbox, '同步', 10, True, th.MUTED).pack(side='left', padx=(0, 6))
        self.sync_choice = tk.StringVar(value='无')
        self.sync_menu = th.option_menu(sbox, values=list(SYNC_CHOICES), variable=self.sync_choice, command=self.sync_changed, height=30, size=11, width=108)
        self.sync_menu.pack(side='left')

        # Collapsible Sync Detail Drawer
        self.sync_detail_frame = th.soft_panel(score_card, radius=16, fg=th.SURFACE_TINT)
        self.sync_detail_frame.grid(row=2, column=0, sticky='ew', padx=16, pady=(0, 8))
        self.sync_detail_frame.grid_columnconfigure((0, 1, 2), weight=1)
        pbox = ctk.CTkFrame(self.sync_detail_frame, fg_color='transparent')
        pbox.grid(row=0, column=0, sticky='ew', padx=8, pady=6)
        th.label(pbox, '联机人数', 10, True, th.MUTED).pack(anchor='w', padx=2, pady=(0, 3))
        self.player_count = tk.StringVar(value='1')
        th.option_menu(pbox, values=['1', '2', '3', '4'], variable=self.player_count, command=self.schedule_validation, height=36).pack(fill='x')
        self._compact_field(self.sync_detail_frame, 'max_sync', '最大同步数', 0, 1)
        self._compact_field(self.sync_detail_frame, 'total_sync', '同步总数', 0, 2)
        self.sync_detail_frame.grid_remove()

        # Visual Judgment Distribution Bar + Header
        mhead = ctk.CTkFrame(score_card, fg_color='transparent')
        mhead.grid(row=3, column=0, sticky='ew', padx=18, pady=(6, 4))
        th.label(mhead, '分项判定分布', 13, True, th.INK).pack(side='left')
        th.label(mhead, '留空按 0 · Enter / 方向键快速跳格', 10, color=th.MUTED).pack(side='right')

        self._bar_img = th.judge_bar_image([0, 0, 0, 0, 0], width=580, height=9)
        self.judge_bar_label = ctk.CTkLabel(score_card, image=self._bar_img, text='')
        self.judge_bar_label.grid(row=4, column=0, sticky='ew', padx=18, pady=(0, 8))

        matrix = ctk.CTkFrame(score_card, fg_color='transparent')
        matrix.grid(row=5, column=0, sticky='ew', padx=14, pady=(0, 14))
        headers = [
            ('类型', th.MUTED),
            ('CP', th.JUDGE_COLORS['CP']),
            ('PERFECT', th.JUDGE_COLORS['PERFECT']),
            ('GREAT', th.JUDGE_COLORS['GREAT']),
            ('GOOD', th.JUDGE_COLORS['GOOD']),
            ('MISS', th.JUDGE_COLORS['MISS']),
        ]
        for col, (title, color) in enumerate(headers):
            matrix.grid_columnconfigure(col, weight=0 if col == 0 else 1)
            th.label(matrix, title, 10, True, color).grid(row=0, column=col, padx=4, pady=(0, 5))

        self._judge_entries = []
        for r_idx, note in enumerate(NOTES, 1):
            th.label(matrix, note.upper(), 11, True, th.MUTED, width=56).grid(row=r_idx, column=0, padx=(4, 4), pady=3)
            row_widgets = []
            for c_idx, j in enumerate(JUDGES, 1):
                v = tk.StringVar(value='')
                self.judges[(note, j)] = v
                v.trace_add('write', self.schedule_validation)
                e = th.entry(matrix, textvariable=v, height=34, size=12, width=66, radius=11, justify='center')
                e.grid(row=r_idx, column=c_idx, sticky='ew', padx=4, pady=3)
                e.bind('<Return>', lambda _ev, rr=r_idx - 1, cc=c_idx - 1: self._focus_judge_cell(rr, cc + 1))
                e.bind('<Down>', lambda _ev, rr=r_idx - 1, cc=c_idx - 1: self._focus_judge_cell(rr + 1, cc))
                e.bind('<Up>', lambda _ev, rr=r_idx - 1, cc=c_idx - 1: self._focus_judge_cell(rr - 1, cc))
                row_widgets.append(e)
            self._judge_entries.append(row_widgets)

        self.sum_labels = []
        th.label(matrix, '合计', 11, True, th.INK).grid(row=6, column=0, pady=(7, 2))
        for col in range(1, 6):
            l = th.label(matrix, '0', 12, True, th.ACCENT)
            l.grid(row=6, column=col, pady=(7, 2))
            self.sum_labels.append(l)

        # 4. Bottom Floating Confirm + Draft Pill Card
        foot_card = th.card(form, radius=22)
        foot_card.grid(row=3, column=0, sticky='ew', pady=(0, 8))
        foot_card.grid_columnconfigure(0, weight=1)

        crow = ctk.CTkFrame(foot_card, fg_color='transparent')
        crow.grid(row=0, column=0, sticky='ew', padx=18, pady=(14, 8))
        self.confirm = tk.BooleanVar(value=False)
        self.confirm.trace_add('write', self.schedule_validation)
        ctk.CTkCheckBox(
            crow,
            text='已核对曲名、难度与成绩材料（本人提供）',
            variable=self.confirm,
            font=th.font(12, True),
            text_color=th.INK,
            fg_color=th.ACCENT,
            hover_color=th.ACCENT_HOVER,
            corner_radius=6,
            checkbox_width=20,
            checkbox_height=20,
        ).pack(side='left')
        self.material = ''
        self.material_label = th.label(crow, '未附截图', 10, color=th.MUTED)
        self.material_label.pack(side='right', padx=(8, 0))
        th.button(crow, '附截图', self.attach_material, variant='subtle', width=76, height=30, size=11).pack(side='right')

        th.divider(foot_card).grid(row=1, column=0, sticky='ew', padx=18)

        brow = ctk.CTkFrame(foot_card, fg_color='transparent')
        brow.grid(row=2, column=0, sticky='ew', padx=18, pady=12)
        th.button(brow, '保存草稿', self.save_draft, variant='soft', width=114, height=34, size=11, icon_name='save').pack(side='left', padx=(0, 8))
        th.button(brow, '复制到空槽', self.copy_track_to_empty_slots, variant='soft', width=98, height=34, size=11).pack(side='left', padx=(0, 6))
        th.button(brow, '导入 JSON', self.import_draft, variant='subtle', width=86, height=34, size=11).pack(side='left', padx=3)
        th.button(brow, '导出 JSON', self.export_draft, variant='subtle', width=86, height=34, size=11).pack(side='left', padx=3)
        th.button(brow, '清空本首', self.clear, variant='danger', width=92, height=34, size=11, icon_name='trash').pack(side='right')

        # Right Floating Arcade Ring Inspector (312px)
        right = th.scroll_frame(page, width=312, corner_radius=0)
        right.grid(row=0, column=1, sticky='ns')
        self.summary_scroll = right

        hero = th.card(right, radius=24)
        hero.pack(fill='x')

        # Maimai-inspired Circular Score Ring Gauge!
        self._ring_img = th.score_ring_image(None, '—', '', 'EXPERT', size=186)
        self.ring_label = ctk.CTkLabel(hero, image=self._ring_img, text='')
        self.ring_label.pack(pady=(16, 6))

        self.summary_song = th.label(hero, '尚未选择曲目', 15, True, th.INK, wraplength=266, justify='center')
        self.summary_song.pack(padx=16)
        self.summary_diff = th.label(hero, '点击左侧搜索或按 Ctrl+K', 11, color=th.MUTED)
        self.summary_diff.pack(padx=16, pady=(2, 8))

        self.metric_rating = th.pill(hero, '定数 — · 单曲 Rating —', th.ACCENT, th.ACCENT_SOFT, size=11, height=28)
        self.metric_rating.pack(pady=(0, 10))

        # Dual Compact Metric Tiles (Notes + DX)
        tiles = ctk.CTkFrame(hero, fg_color='transparent')
        tiles.pack(fill='x', padx=14, pady=(0, 10))
        tiles.grid_columnconfigure((0, 1), weight=1)

        t1 = th.soft_panel(tiles, radius=14, fg=th.SURFACE_TINT)
        t1.grid(row=0, column=0, sticky='ew', padx=(0, 5))
        th.label(t1, '物量核对', 9, True, th.MUTED).pack(anchor='w', padx=10, pady=(7, 1))
        self.metric_notes = th.label(t1, '0 / —', 12, True, th.INK)
        self.metric_notes.pack(anchor='w', padx=10, pady=(0, 8))

        t2 = th.soft_panel(tiles, radius=14, fg=th.SURFACE_TINT)
        t2.grid(row=0, column=1, sticky='ew', padx=(5, 0))
        th.label(t2, 'DX 推算', 9, True, th.MUTED).pack(anchor='w', padx=10, pady=(7, 1))
        self.metric_dx = th.label(t2, '0', 12, True, th.INK)
        self.metric_dx.pack(anchor='w', padx=10, pady=(0, 8))

        self.summary_badges = th.label(hero, '连击：待录完 · 同步：无', 10, True, th.MUTED)
        self.summary_badges.pack(pady=(0, 10))

        th.divider(hero).pack(fill='x', padx=16)

        # Compact Round Queue inside Hero
        qbox = ctk.CTkFrame(hero, fg_color='transparent')
        qbox.pack(fill='x', padx=16, pady=(10, 14))
        qhdr = ctk.CTkFrame(qbox, fg_color='transparent')
        qhdr.pack(fill='x')
        th.label(qhdr, '整轮队列', 10, True, th.MUTED).pack(side='left')
        self.pace_label = th.label(qhdr, '自适应 · 待选曲', 10, True, th.ACCENT)
        self.pace_label.pack(side='right')
        self.queue_status = th.label(qbox, '', 10, color=th.INK_SOFT, justify='left', wraplength=264, anchor='w')
        self.queue_status.pack(anchor='w', pady=(6, 0))

        # Validation + Primary Full-Pill CTA
        validation = th.card(right, radius=20)
        validation.pack(fill='x', pady=10)
        self.valid_title = th.label(validation, '●  等待录入', 12, True, th.WARNING)
        self.valid_title.pack(anchor='w', padx=16, pady=(12, 4))
        self.errors = th.label(validation, '请先从曲库选择谱面。', 11, color=th.MUTED, wraplength=264, justify='left')
        self.errors.pack(anchor='w', padx=16, pady=(0, 12))

        self.preview_button = th.button(right, '生成本地预览', self.preview, variant='primary', height=44, size=13, icon_name='arrow')
        self.preview_button.pack(fill='x', pady=(0, 10))

        # Task Progress Card
        task_card = th.card(right, radius=20)
        task_card.pack(fill='x')
        self.phase_label = th.label(task_card, '状态：本地编辑', 11, True, th.ACCENT, wraplength=264, justify='left')
        self.phase_label.pack(anchor='w', padx=16, pady=(12, 5))
        self.progress = ctk.CTkProgressBar(task_card, height=6, corner_radius=3, fg_color=th.INPUT_BG, progress_color=th.ACCENT)
        self.progress.pack(fill='x', padx=16, pady=4)
        self.progress.set(0)
        self.task_status = th.label(task_card, '当前无运行中任务。', 10, color=th.MUTED, wraplength=264, justify='left')
        self.task_status.pack(anchor='w', padx=16, pady=(2, 8))
        self.cancel_button = th.button(task_card, '取消准备（写入前）', self.cancel, variant='danger', height=32, size=11)
        self.cancel_button.pack(fill='x', padx=16, pady=(0, 12))
        self.cancel_button.configure(state='disabled')

    def _focus_judge_cell(self, r, c):
        if c >= len(JUDGES):
            r += 1
            c = 0
        if 0 <= r < len(self._judge_entries) and 0 <= c < len(JUDGES):
            w = self._judge_entries[r][c]
            w.focus_set()
            w.select_range(0, 'end')

    def schedule_validation(self, *_):
        if self._refresh_pending:
            self.after_cancel(self._refresh_pending)
        self._refresh_pending = self.after(100, self.update_validation)

    def payload(self):
        return dict(
            title=self.current.get('title', '') if self.current else '',
            packet_music_id=self.current['music_id'] if self.current else 0,
            difficulty_index=self.current_level,
            **{k: v.get().strip() for k, v in self.fields.items()},
            per_note_type_judges={n: {k: self.judges[(n, k)].get().strip() for k in JUDGES} for n in NOTES},
            sync_status=sync_code(self.sync_choice.get()),
            player_num=int(self.player_count.get()),
            confirmed=self.confirm.get(),
            material=self.material,
        )

    def sync_changed(self, value, reset=True):
        code = sync_code(value)
        if code:
            self.sync_detail_frame.grid()
            if reset and self.player_count.get() == '1':
                self.player_count.set('2')
        else:
            self.sync_detail_frame.grid_remove()
            if reset:
                self.player_count.set('1')
                self.fields['max_sync'].set('')
                self.fields['total_sync'].set('')
        self.schedule_validation()

    def round_payload(self):
        self.slots[self.active_slot] = copy.deepcopy(self.payload())
        count = track_count(self.round_mode.get())
        return dict(
            format='SDGBScoreDesk.round/2',
            mode=self.round_mode.get(),
            title=' / '.join(p.get('title') or '未填写' for p in self.slots[:count]),
            tracks=copy.deepcopy(self.slots[:count]),
        )

    def switch_slot(self, name):
        target = int(name[1]) - 1
        if target == self.active_slot:
            th.refresh_segmented_contrast(self.slot_selector)
            return
        self.slots[self.active_slot] = copy.deepcopy(self.payload())
        self.active_slot = target
        self._apply_track(self.slots[target])
        self.slot_selector.set(name)
        th.refresh_segmented_contrast(self.slot_selector)

    def change_mode(self, name):
        self.slots[self.active_slot] = copy.deepcopy(self.payload())
        self.round_mode.set(mode_from_label(name))
        if self.active_slot >= track_count(self.round_mode.get()):
            self.active_slot = 0
            self._apply_track(self.slots[0])
        self.slot_selector.configure(values=slot_labels(self.round_mode.get()))
        self.slot_selector.set(f'第{self.active_slot + 1}首')
        th.refresh_segmented_contrast(self.mode_selector)
        th.refresh_segmented_contrast(self.slot_selector)
        self.round_hint.configure(text=round_hint(self.round_mode.get()))
        self.schedule_validation()

    def update_validation(self):
        self._refresh_pending = None
        errors, m = self.service.validate(self.payload())
        self.rank_label.configure(text=m['rank'])
        self.summary_song.configure(text=self.current['title'] if self.current else '尚未选择曲目')
        diff_name = DIFFICULTIES[self.current_level] if 0 <= self.current_level < len(DIFFICULTIES) else 'EXPERT'
        if self.current and chart_kind(self.current) == '宴':
            self.summary_diff.configure(text=f"宴谱（仅浏览） · ID {self.current['music_id']}")
        elif self.current:
            self.summary_diff.configure(text=f"{diff_name} · ID {self.current['music_id']}")
        else:
            self.summary_diff.configure(text='点击左侧搜索或按 Ctrl+K')

        combo_text = COMBO_LABELS.get(m['combo_status'], '待录完判定')
        self.combo_badge_label.configure(text=combo_text)
        self.summary_badges.configure(text=f"连击：{combo_text} · 同步：{SYNC_LABELS.get(m['sync_status'], '待核对')}")

        # Update Circular Score Ring Gauge only when displayed values change
        ring_key = (str(m['achievement']) if m['achievement'] is not None else None, m['rank'], combo_text, diff_name)
        if ring_key != self._ring_cache_key:
            self._ring_cache_key = ring_key
            self._ring_img = th.score_ring_image(m['achievement'], m['rank'], combo_text, diff_name, size=186)
            self.ring_label.configure(image=self._ring_img)

        # Update Judgment Stacked Distribution Bar only when counts change
        bar_key = tuple(m['judges'])
        if bar_key != self._bar_cache_key:
            self._bar_cache_key = bar_key
            self._bar_img = th.judge_bar_image(m['judges'], width=580, height=9)
            self.judge_bar_label.configure(image=self._bar_img)

        notes_ok = bool(m['notes'] and m['notes'] == m['expected_notes'])
        self.metric_notes.configure(
            text=f"{m['notes']} / {m['expected_notes'] or '—'}" + (' ✓' if notes_ok else ''),
            text_color=th.SUCCESS if notes_ok else th.INK,
        )
        entered_dx = self.fields['dx_score'].get().strip()
        dx_match = entered_dx.isascii() and entered_dx.isdigit() and int(entered_dx) == m['dx'] and m['notes'] > 0
        self.metric_dx.configure(
            text=f"{m['dx']}" + (' ✓' if dx_match else ''),
            text_color=th.SUCCESS if dx_match else th.INK,
        )

        const_text = f"{m['constant']:.1f}" if m.get('constant') is not None else '—'
        rate_text = str(m['rating']) if m.get('rating') is not None else '—'
        has_rating = m.get('rating') is not None
        self.metric_rating.configure(
            text=f'  定数 {const_text} · 单曲 Rating {rate_text}  ',
            text_color=th.ACCENT if has_rating else th.MUTED,
            fg_color=th.ACCENT_SOFT if has_rating else th.INPUT_BG,
        )

        for lbl, val in zip(self.sum_labels, m['judges']):
            lbl.configure(text=str(val))

        p = self.round_payload()
        statuses = []
        round_errors = []
        for i, track in enumerate(p['tracks'], 1):
            track = normalize_numeric_inputs(track)
            issues, metrics = self.service.validate(track)
            mark = '✓' if not issues else '○'
            statuses.append(f"{mark} 第{i}首  {track.get('title') or '未选曲'} · {COMBO_LABELS.get(metrics['combo_status'], '—')}")
            if issues:
                round_errors.append(f'第{i}首：{issues[0]}')
        try:
            timing = self.service.timing_for(p['tracks'])
            if timing['timing']['mode'] == 'adaptive':
                self.pace_label.configure(text=f"自适应 · {timing['round_seconds']}s")
            else:
                self.pace_label.configure(text=f"自定义 · {timing['round_seconds']}s")
        except (ValueError, OSError) as e:
            self.pace_label.configure(text='自适应 · 待选曲')
            round_errors.append(str(e))

        self.queue_status.configure(text='\n'.join(statuses))
        ready = not round_errors
        self.valid_title.configure(
            text='●  整轮校验通过' if ready else '●  仍有待核对项',
            text_color=th.SUCCESS if ready else th.WARNING,
        )
        self.errors.configure(
            text='\n'.join('· ' + x for x in (errors[:2] + round_errors[:3])) if round_errors else '全部曲目校验通过，可进入本地预览与扫码核对。'
        )
        self.preview_button.configure(state='normal' if ready and not self.service.busy else 'disabled')

    def select_song(self, row, level=None):
        self.current = row
        valid_charts = [x for x in row.get('levels', []) if 0 <= x.get('level', -1) < len(DIFFICULTIES)]
        if not valid_charts:
            valid_charts = list(row.get('levels', []))
        if not valid_charts:
            return
        levels = [DIFFICULTIES[x['level']] for x in valid_charts if 0 <= x['level'] < len(DIFFICULTIES)]
        if levels:
            self.difficulty.configure(values=levels)
        available_ids = {x['level'] for x in valid_charts}
        if level is not None and level in available_ids:
            picked = level
        else:
            picked = 2 if 2 in available_ids else valid_charts[0]['level']
        self.current_level = picked
        diff_name = DIFFICULTIES[picked] if 0 <= picked < len(DIFFICULTIES) else 'EXPERT'
        if diff_name in levels:
            self.difficulty.set(diff_name)
        c_sel, c_hov, c_wash, c_deep = th.DIFF_PALETTE.get(diff_name, (th.ACCENT, th.ACCENT_HOVER, th.ACCENT_TINT, th.ACCENT))
        self.difficulty.configure(selected_color=c_sel, selected_hover_color=c_hov)
        th.refresh_segmented_contrast(self.difficulty)

        kind = chart_kind(row)
        self.song_title.configure(text=row['title'])
        meta = next(x for x in valid_charts if x['level'] == picked)
        if kind == '宴':
            self.song_wash.configure(fg_color=th.WARNING_SOFT)
            self.chart_kind_pill.configure(text='  宴谱  ', text_color=th.WARNING, fg_color=th.SURFACE)
            self.difficulty.configure(values=['宴谱（仅浏览）'])
            self.difficulty.set('宴谱（仅浏览）')
            th.refresh_segmented_contrast(self.difficulty)
            self.song_info.configure(text=f"宴谱 · ID {row['music_id']} · 物量 {meta['maxNotes']}（仅浏览，暂未适配上传）")
        else:
            self.song_wash.configure(fg_color=c_wash)
            self.chart_kind_pill.configure(text=f'  {kind}  ', text_color=c_deep, fg_color=th.SURFACE)
            const = self.service.chart_constant(meta)
            const_seg = f' · 定数 {const:.1f}' if const is not None else ''
            self.song_info.configure(text=f"官服 ID {row['music_id']} · 动画 ID {row.get('movie_id', '—')}{const_seg} · 物量 {meta['maxNotes']}")
        self.schedule_validation()

    def select_difficulty(self, name):
        if self.current and chart_kind(self.current) != '宴':
            self.select_song(self.current, DIFFICULTIES.index(name))
            self.confirm.set(False)

    def song_dialog(self):
        win = ctk.CTkToplevel(self)
        win.title('搜索曲目 · 本地曲库')
        win.geometry('860x560')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)
        win.grid_columnconfigure(0, weight=1)
        win.grid_rowconfigure(2, weight=1)

        head = ctk.CTkFrame(win, fg_color='transparent')
        head.grid(row=0, column=0, sticky='ew', padx=22, pady=(18, 8))
        th.label(head, '快速选曲', 20, True).pack(side='left')
        count_lbl = th.label(head, '', 11, color=th.MUTED)
        count_lbl.pack(side='right')

        entry = th.entry(win, height=42, size=13, radius=16, placeholder='输入曲名、官服 ID、动画 ID 或艺术家（回车选中第一项）')
        entry.grid(row=1, column=0, sticky='ew', padx=22, pady=(0, 12))

        box, t = th.styled_table(win, {'id': '官服 ID', 'kind': '类型', 'title': '曲名', 'artist': '艺术家'}, [85, 65, 360, 260], height=12)
        box.grid(row=2, column=0, sticky='nsew', padx=22, pady=(0, 12))
        self.song_picker_tree = t

        def refresh(*_):
            t.delete(*t.get_children())
            rows = self.service.search(entry.get(), limit=200)
            count_lbl.configure(text=f'显示 {len(rows)} 首')
            for i, row in enumerate(rows):
                t.insert('', 'end', iid=str(row['music_id']), values=(row['music_id'], chart_kind(row), row['title'], row.get('artist', '')), tags=('alternate',) if i % 2 else ())
            kids = t.get_children()
            if kids:
                t.selection_set(kids[0])

        def pick(*_):
            sel = t.selection()
            if sel:
                self.select_song(self.service.by_id[int(sel[0])])
                win.destroy()

        entry.bind('<KeyRelease>', refresh)
        entry.bind('<Return>', pick)
        t.bind('<Double-1>', pick)
        t.bind('<Return>', pick)
        win.bind('<Escape>', lambda _e: win.destroy())
        th.button(win, '选择曲目', pick, variant='primary', width=128).grid(row=3, column=0, sticky='e', padx=22, pady=(0, 18))
        refresh()
        entry.focus_set()

    def _library(self):
        page = self._new_page('library')
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)

        bar = th.card(page, radius=20)
        bar.grid(row=0, column=0, sticky='ew', pady=(0, 12))
        bar.grid_columnconfigure(0, weight=1)
        search_entry = th.entry(bar, height=40, size=13, radius=16, placeholder=f'搜索 {len(self.service.catalog)} 首本地曲目（曲名 / ID / 动画 ID / 艺术家）……')
        search_entry.grid(row=0, column=0, sticky='ew', padx=(14, 10), pady=12)
        kind_filter = tk.StringVar(value='全部')
        seg = ctk.CTkSegmentedButton(
            bar,
            values=['全部', 'DX', 'STD', '宴'],
            variable=kind_filter,
            font=th.font(11, True),
            height=36,
            corner_radius=18,
            fg_color=th.INPUT_BG,
            selected_color=th.ACCENT,
            selected_hover_color=th.ACCENT_HOVER,
            unselected_color=th.INPUT_BG,
            text_color=th.INK_SOFT,
        )
        seg.grid(row=0, column=1, padx=(0, 10), pady=12)
        th.refresh_segmented_contrast(seg)
        lib_count = th.label(bar, '', 11, True, th.MUTED, width=82)
        lib_count.grid(row=0, column=2, padx=(0, 14), pady=12)

        table_card = th.card(page, radius=20)
        table_card.grid(row=1, column=0, sticky='nsew')
        table_card.grid_rowconfigure(0, weight=1)
        table_card.grid_columnconfigure(0, weight=1)
        box, t = th.styled_table(table_card, {'id': '官服 ID', 'kind': '谱面', 'title': '曲名', 'artist': '艺术家'}, [90, 85, 430, 300], height=14)
        box.grid(row=0, column=0, sticky='nsew', padx=12, pady=12)
        self.library_tree = t

        def refresh(*_):
            th.refresh_segmented_contrast(seg)
            t.delete(*t.get_children())
            want = kind_filter.get()
            rows = [r for r in self.service.search(search_entry.get()) if want == '全部' or chart_kind(r) == want]
            lib_count.configure(text=f'共 {len(rows)} 首')
            for i, row in enumerate(rows):
                k = chart_kind(row)
                t.insert('', 'end', iid=str(row['music_id']), values=(row['music_id'], k + ('（仅浏览）' if k == '宴' else ''), row['title'], row.get('artist', '')), tags=('alternate',) if i % 2 else ())

        def pick(*_):
            if t.selection():
                self.select_song(self.service.by_id[int(t.selection()[0])])
                self.show_page('work')

        search_entry.bind('<KeyRelease>', refresh)
        kind_filter.trace_add('write', refresh)
        t.bind('<Double-1>', pick)
        t.bind('<Return>', pick)
        th.button(page, '选中曲目 → 去成绩工作台', pick, variant='primary', width=204, icon_name='arrow').grid(row=2, column=0, sticky='e', pady=(12, 0))
        refresh()

    def _history(self):
        page = self._new_page('history')
        page.grid_columnconfigure(0, weight=1)
        page.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(page, fg_color='transparent')
        bar.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        th.button(bar, '刷新', self.refresh_history, variant='secondary', width=82, height=34).pack(side='left')
        th.button(bar, '导出脱敏回执', self.export_report, variant='secondary', width=124, height=34).pack(side='right')
        th.button(bar, '删除选中草稿', self.delete_selected_draft, variant='danger', width=120, height=34, icon_name='trash').pack(side='right', padx=(0, 8))
        th.button(bar, '回填到工作台', self.load_selected_entry, variant='primary', width=126, height=34).pack(side='right', padx=(0, 8))

        self.history_tabs = ctk.CTkTabview(
            page,
            fg_color=th.SURFACE,
            corner_radius=20,
            border_width=1,
            border_color=th.BORDER,
            segmented_button_fg_color=th.INPUT_BG,
            segmented_button_selected_color=th.ACCENT,
            segmented_button_selected_hover_color=th.ACCENT_HOVER,
            segmented_button_unselected_color=th.INPUT_BG,
            segmented_button_unselected_hover_color='#E2E7FA',
            text_color=th.INK_SOFT,
            command=lambda: th.refresh_segmented_contrast(self.history_tabs._segmented_button),
        )
        self.history_tabs.grid(row=1, column=0, sticky='nsew')
        h = self.history_tabs.add('提交记录')
        d = self.history_tabs.add('本地草稿')
        th.refresh_segmented_contrast(self.history_tabs._segmented_button)
        box, self.history_tree = th.styled_table(h, {'time': '时间', 'title': '曲目', 'ach': '达成率', 'state': '结果'}, [180, 350, 120, 240], height=9)
        box.pack(fill='both', expand=True, padx=8, pady=8)
        self.history_tree.bind('<<TreeviewSelect>>', self.history_detail)
        self.history_tree.bind('<Double-1>', lambda _: self.load_selected_history())

        box, self.draft_tree = th.styled_table(d, {'time': '保存时间', 'title': '曲目 / 草稿名'}, [210, 620], height=9)
        box.pack(fill='both', expand=True, padx=8, pady=8)
        self.draft_tree.bind('<Double-1>', lambda _: self.load_selected_draft())

        self.detail = ctk.CTkTextbox(page, height=168, corner_radius=18, fg_color=th.SURFACE, text_color=th.INK_SOFT, border_width=1, border_color=th.BORDER, font=th.font(11, mono=True))
        self.detail.grid(row=2, column=0, sticky='ew', pady=(10, 0))
        self.detail.insert('1.0', '选择一条提交记录查看脱敏回执。')
        self.detail.configure(state='disabled')
        self.history_rows = {}
        self.draft_rows = {}

    def refresh_history(self):
        if not hasattr(self, 'history_tree'):
            return
        self.history_tree.delete(*self.history_tree.get_children())
        self.history_rows = {}
        for i, row in enumerate(self.service.store.history()):
            self.history_rows[row['id']] = row
            r = row['result']
            state = '成绩已成功 / 资料未知' if r.get('score_upload_succeeded') and not r.get('full_readback_verified') else ('完整核验通过' if r.get('score_upload_succeeded') else row['state'])
            self.history_tree.insert('', 'end', iid=row['id'], values=(row['created'], row['title'], row['achievement'] + '%', state), tags=('alternate',) if i % 2 else ())
        self.draft_tree.delete(*self.draft_tree.get_children())
        self.draft_rows = {}
        for i, row in enumerate(self.service.store.drafts()):
            self.draft_rows[row['id']] = row
            self.draft_tree.insert('', 'end', iid=row['id'], values=(row['updated'], row['title']), tags=('alternate',) if i % 2 else ())

    def history_detail(self, *_):
        ids = self.history_tree.selection()
        if not ids:
            return
        report = self.service.exported_report(self.history_rows[ids[0]])
        self.detail.configure(state='normal')
        self.detail.delete('1.0', 'end')
        self.detail.insert('1.0', json.dumps(report, ensure_ascii=False, indent=2))
        self.detail.configure(state='disabled')

    def export_report(self):
        ids = self.history_tree.selection()
        if not ids:
            self.toast('请先选择一条提交记录。')
            return
        path = filedialog.asksaveasfilename(parent=self, title='导出脱敏回执', defaultextension='.json', initialfile='SDGB-脱敏回执.json', filetypes=[('JSON', '*.json')])
        if path:
            rt.atomic_json(path, self.service.exported_report(self.history_rows[ids[0]]))
            self.toast('已导出脱敏回执（不包含登录凭据）。')

    def load_selected_entry(self):
        if self.history_tabs.get() == '本地草稿':
            self.load_selected_draft()
        else:
            self.load_selected_history()

    def load_selected_history(self):
        if self.service.busy:
            self.toast('任务进行中，请先等待或取消准备。')
            return
        ids = self.history_tree.selection()
        if not ids:
            self.toast('请先在「提交记录」中选择一条记录。')
            return
        row = self.history_rows.get(ids[0])
        payload = self.service.history_payload(row) if row else None
        if not payload:
            self.toast('该条历史记录缺少原始录入数据，无法自动回填到工作台。', error=True)
            return
        try:
            self.apply_payload(payload)
            self.draft_id = None
            self.show_page('work')
            self.toast('已将历史提交记录回填到成绩工作台，请核对后重新勾选确认。')
        except Exception as e:
            self.toast('回填失败：' + str(e), error=True)

    def load_selected_draft(self):
        if self.service.busy:
            self.toast('任务进行中，请先等待或取消准备。')
            return
        ids = self.draft_tree.selection()
        if not ids:
            self.toast('请先在「本地草稿」页签选择一条草稿。')
            return
        self.apply_payload(self.draft_rows[ids[0]]['payload'])
        self.draft_id = ids[0]
        self.show_page('work')
        self.toast('已加载选中草稿到成绩工作台。')

    def delete_selected_draft(self):
        ids = self.draft_tree.selection()
        if not ids:
            self.toast('请先在「本地草稿」页签选择一条草稿。')
            return
        row = self.draft_rows[ids[0]]
        if not messagebox.askyesno('删除草稿', f"确定删除本地草稿「{row['title']}」？\n不会影响已提交的历史记录。", parent=self, default='no'):
            return
        if self.service.store.delete_draft(ids[0]):
            if self.draft_id == ids[0]:
                self.draft_id = None
            self.refresh_history()
            self.toast('已删除选中的本地草稿。')

    def _settings(self):
        page = self._new_page('settings')
        scroll = th.scroll_frame(page)
        scroll.pack(fill='both', expand=True)
        self.settings_scroll = scroll
        scroll.grid_columnconfigure((0, 1), weight=1)

        # Row 0: Two-Column Machine + Account Floating Cards
        device = th.card(scroll, radius=22)
        device.grid(row=0, column=0, sticky='nsew', padx=(0, 8), pady=(0, 12))
        th.label(device, 'DIY 机台配置', 16, True).pack(anchor='w', padx=20, pady=(18, 2))
        th.label(device, 'Keychip 仍走正常官服认证，本地机台名仅作备注。', 10, color=th.MUTED).pack(anchor='w', padx=20, pady=(0, 10))
        self.machine_select = th.option_menu(device, values=[''], command=lambda v: self.choose_profile('machine', v), height=36)
        self.machine_select.pack(fill='x', padx=20, pady=(0, 8))
        self.machine_fields = {}
        for key, title in [('name', '本地机台名'), ('keychip', '机台序号 / Keychip'), ('expected_store', '预期官服店名（选填）'), ('province', '省份备注')]:
            th.label(device, title, 10, True, th.MUTED).pack(anchor='w', padx=22, pady=(5, 2))
            v = tk.StringVar()
            self.machine_fields[key] = v
            th.entry(device, textvariable=v, height=36, size=12).pack(fill='x', padx=20, pady=(0, 2))
        d_act = ctk.CTkFrame(device, fg_color='transparent')
        d_act.pack(fill='x', padx=20, pady=(12, 18))
        th.button(d_act, '保存机台', lambda: self.save_profile('machine'), variant='primary', width=104, height=36).pack(side='left')
        th.button(d_act, '另存为新机台', lambda: self.save_profile('machine', True), variant='soft', width=116, height=36).pack(side='left', padx=8)
        th.button(d_act, '删除机台', lambda: self.delete_profile('machine'), variant='danger', width=92, height=36).pack(side='right')

        account = th.card(scroll, radius=22)
        account.grid(row=0, column=1, sticky='nsew', padx=(8, 0), pady=(0, 12))
        th.label(account, '账号备注与扫码绑定', 16, True).pack(anchor='w', padx=20, pady=(18, 2))
        th.label(account, '首次扫码登录自动绑定真实身份，不修改官方昵称。', 10, color=th.MUTED).pack(anchor='w', padx=20, pady=(0, 10))
        self.account_select = th.option_menu(account, values=[''], command=lambda v: self.choose_profile('account', v), height=36)
        self.account_select.pack(fill='x', padx=20, pady=(0, 8))
        th.label(account, '账号本地备注', 10, True, th.MUTED).pack(anchor='w', padx=22, pady=(5, 2))
        self.account_name = tk.StringVar()
        th.entry(account, textvariable=self.account_name, height=38, size=13).pack(fill='x', padx=20, pady=(0, 10))
        bind_box = th.soft_panel(account, radius=14, fg=th.SURFACE_TINT)
        bind_box.pack(fill='x', padx=20, pady=(2, 12))
        self.binding_label = th.label(bind_box, '', 11, color=th.INK_SOFT, wraplength=400, justify='left')
        self.binding_label.pack(anchor='w', padx=14, pady=10)
        a_act = ctk.CTkFrame(account, fg_color='transparent')
        a_act.pack(fill='x', padx=20, pady=(6, 18))
        th.button(a_act, '保存备注', lambda: self.save_profile('account'), variant='primary', width=104, height=36).pack(side='left')
        th.button(a_act, '添加为新账号', lambda: self.save_profile('account', True), variant='soft', width=116, height=36).pack(side='left', padx=8)
        th.button(a_act, '删除账号', lambda: self.delete_profile('account'), variant='danger', width=92, height=36).pack(side='right')

        # Row 1: Wait Time + Game Resource Cards
        pace = th.card(scroll, radius=22)
        pace.grid(row=1, column=0, sticky='nsew', padx=(0, 8), pady=(0, 12))
        self.pace_card = pace
        th.label(pace, '整轮等待时间', 16, True).pack(anchor='w', padx=20, pady=(18, 8))
        self.pace = tk.StringVar(value=self.service.config.get('wait_mode', 'adaptive'))
        self.adaptive_wait_radio = ctk.CTkRadioButton(pace, text='自适应（音频总时长 ＋ 60 秒）', variable=self.pace, value='adaptive', font=th.font(12), text_color=th.INK, fg_color=th.ACCENT)
        self.adaptive_wait_radio.pack(anchor='w', padx=20, pady=6)
        self.custom_wait_radio = ctk.CTkRadioButton(pace, text='自定义（1～600 整数秒，从登录起算）', variable=self.pace, value='custom', font=th.font(12), text_color=th.INK, fg_color=th.ACCENT)
        self.custom_wait_radio.pack(anchor='w', padx=20, pady=6)
        custom = ctk.CTkFrame(pace, fg_color='transparent')
        custom.pack(fill='x', padx=44, pady=(4, 6))
        self.custom_wait = tk.StringVar(value=str(self.service.config.get('round_seconds', 300)))
        self.custom_wait_entry = th.entry(custom, textvariable=self.custom_wait, width=96, height=36, placeholder='秒')
        self.custom_wait_entry.pack(side='left')
        th.label(custom, '秒', 11, color=th.MUTED).pack(side='left', padx=(6, 8))
        self.custom_wait_menu = th.option_menu(custom, values=[f'{s}秒' for s in ROUND_WAIT_SECONDS], command=lambda v: self.custom_wait.set(v.removesuffix('秒')), height=36, size=11, width=148)
        self.custom_wait_menu.set('快捷档位')
        self.custom_wait_menu.pack(side='left')
        self.custom_wait.trace_add('write', lambda *_: self.pace.set('custom'))
        wait_note = th.soft_panel(pace, radius=12, fg=th.WARNING_SOFT)
        wait_note.pack(fill='x', padx=20, pady=(8, 4))
        th.label(wait_note, '备注：开发者实测登录后等待时长小于歌曲长度会上传失败', 11, True, th.WARNING, anchor='w', justify='left', wraplength=410).pack(anchor='w', padx=12, pady=8)
        th.button(pace, '保存等待设置', self.save_settings, variant='primary', width=134, height=36).pack(anchor='w', padx=20, pady=(8, 18))

        paths = th.card(scroll, radius=22)
        paths.grid(row=1, column=1, sticky='nsew', padx=(8, 0), pady=(0, 12))
        th.label(paths, '游戏客户端资源（双模式）', 16, True).pack(anchor='w', padx=20, pady=(18, 2))
        th.label(paths, '支持直接放入根目录 sdgb-deps，或手动选择外部 Package 目录。', 10, color=th.MUTED).pack(anchor='w', padx=20, pady=(0, 6))
        pbox = th.soft_panel(paths, radius=14, fg=th.SURFACE_TINT)
        pbox.pack(fill='x', padx=20, pady=(2, 10))
        self.game_path_label = th.label(pbox, self.service.config['game_package'] or '未配置：请将依赖放入根目录 sdgb-deps 或选择外部 Package 目录', 11, color=th.INK_SOFT, justify='left', wraplength=420)
        self.game_path_label.pack(anchor='w', padx=12, pady=10)
        pkg_row = ctk.CTkFrame(paths, fg_color='transparent')
        pkg_row.pack(fill='x', padx=20, pady=(0, 8))
        th.button(pkg_row, '选择外部 Package 目录', self.choose_game_package, variant='primary', width=186, height=36).pack(side='left')
        th.button(pkg_row, '使用内置 sdgb-deps', self.use_bundled_deps, variant='soft', width=152, height=36).pack(side='left', padx=(8, 0))
        th.button(pkg_row, '打开 sdgb-deps', self.open_bundled_deps, variant='subtle', width=116, height=36).pack(side='left', padx=(8, 0))
        th.label(paths, f'本软件数据目录：{rt.DATA}', 10, color=th.MUTED, justify='left', wraplength=440).pack(anchor='w', padx=20, pady=(2, 10))
        action = ctk.CTkFrame(paths, fg_color='transparent')
        action.pack(fill='x', padx=20, pady=(0, 18))
        th.button(action, '本地自检', self.selfcheck, variant='soft', width=98, height=34).pack(side='left')
        th.button(action, '检查官服联网', self.check_connection, variant='soft', width=122, height=34).pack(side='left', padx=8)
        th.button(action, '打开数据目录', lambda: os.startfile(rt.DATA), variant='subtle', width=110, height=34).pack(side='left')

        # Row 2: Selfcheck Output Panel
        check_card = th.card(scroll, radius=22)
        check_card.grid(row=2, column=0, columnspan=2, sticky='ew')
        th.label(check_card, '自检与连通诊断', 13, True, th.INK).pack(anchor='w', padx=20, pady=(14, 6))
        self.check_text = ctk.CTkTextbox(check_card, height=144, fg_color=th.INPUT_BG, text_color=th.INK_SOFT, font=th.font(11, mono=True), corner_radius=14, border_width=0)
        self.check_text.pack(fill='x', padx=20, pady=(0, 16))
        self.check_text.insert('1.0', '点击「本地自检」核对文件与本地通信参数（纯离线）；点击「检查官服联网」验证机台只读连通。')
        self.check_text.configure(state='disabled')
        self.refresh_profiles()

    def refresh_connectivity(self):
        if self.demo:
            self.mode_chip.configure(text='  ● 演示模式 · 禁止联网  ', text_color=th.ACCENT, fg_color=th.SURFACE)
            return
        if self.service.busy:
            self.mode_chip.configure(text='  ● 任务进行中  ', text_color=th.WARNING, fg_color=th.WARNING_SOFT)
            return
        status = self.service.connectivity_status()
        if status['ok']:
            mins = max(1, (status['remaining_seconds'] + 59) // 60)
            store = status['store_name'][:10] if status['store_name'] else ''
            suffix = (' · ' + store) if store else ''
            self.mode_chip.configure(text=f'  ● 机台已连通 · 剩 {mins} 分钟{suffix}  ', text_color=th.SUCCESS, fg_color=th.SUCCESS_SOFT)
        else:
            self.mode_chip.configure(text='  ● 本地模式 · 尚未联网  ', text_color=th.ACCENT, fg_color=th.SURFACE)

    def _connectivity_tick(self):
        if self._closed:
            return
        try:
            self.refresh_connectivity()
        except Exception:
            pass
        self._conn_timer = self.after(15000, self._connectivity_tick)

    def refresh_identity(self):
        try:
            s = self.service.profiles.selected()
            self.identity_label.configure(text=f"{s['account']['name']} {s['account_mask']}  ·  {s['machine']['name']}")
        except Exception:
            self.identity_label.configure(text='未配置机台 / 账号')
        self.refresh_connectivity()

    def refresh_profiles(self):
        r = self.service.profiles
        r.reload()
        self.profile_maps = {}
        for kind, widget in [('machine', self.machine_select), ('account', self.account_select)]:
            mapping = {f"{x['name']}  [{x['id'][:8]}]": x['id'] for x in r.data[kind + 's']}
            self.profile_maps[kind] = mapping
            widget.configure(values=list(mapping) or ['尚未添加'])
            widget.set(next((k for k, v in mapping.items() if v == r.data['active_' + kind]), '尚未添加'))
        for key, var in self.machine_fields.items():
            var.set(r.active_machine().get(key, ''))
        self.account_name.set(r.active_account().get('name', ''))
        binding = r.binding()
        mask = '…' + str(binding['user_id'])[-4:] if binding else '未绑定'
        self.binding_label.configure(
            text='身份：' + mask + (' · 官方昵称：' + str(binding.get('official_name', '未记录')) if binding else '（首次扫码正常登录后自动绑定）')
        )
        self.refresh_identity()

    def choose_profile(self, kind, value):
        try:
            if self.service.busy:
                raise ValueError('任务期间不能切换机台或账号')
            self.service.profiles.activate(kind, self.profile_maps[kind][value])
            self.refresh_profiles()
        except Exception as e:
            self.refresh_profiles()
            self.toast(str(e), error=True)

    def save_profile(self, kind, new=False):
        try:
            if self.service.busy:
                raise ValueError('任务期间不能修改配置')
            r = self.service.profiles
            if kind == 'machine':
                r.save_machine(**{k: v.get().strip() for k, v in self.machine_fields.items()}, profile_id=None if new else r.active_machine().get('id'))
            else:
                r.save_account(self.account_name.get(), None if new else r.active_account().get('id'))
            self.refresh_profiles()
            self.toast('本地配置已保存。')
        except Exception as e:
            self.toast(str(e), error=True)

    def delete_profile(self, kind):
        try:
            if self.service.busy:
                raise ValueError('任务期间不能删除配置')
            r = self.service.profiles
            current = r.active_machine() if kind == 'machine' else r.active_account()
            if not current:
                raise ValueError('当前没有可删除的' + ('机台配置' if kind == 'machine' else '账号配置'))
            label = '机台' if kind == 'machine' else '账号'
            extra = '\n同时会移除该账号对应的本地身份绑定记录。' if kind == 'account' else ''
            if not messagebox.askyesno(f'删除{label}', f"确定删除当前{label}「{current['name']}」？{extra}", parent=self, default='no'):
                return
            if kind == 'machine':
                r.delete_machine(current['id'])
            else:
                r.delete_account(current['id'])
            self.refresh_profiles()
            if getattr(self, 'account_page', None) is not None:
                self.account_page.refresh()
            if getattr(self, 'unlock_page', None) is not None:
                self.unlock_page.refresh()
            self.toast(f'已删除{label}配置。')
        except Exception as e:
            self.toast(str(e), error=True)

    def save_settings(self):
        try:
            mode = self.pace.get()
            value = self.custom_wait.get().strip()
            if mode == 'custom' and not (value.isascii() and value.isdigit()):
                raise ValueError('自定义等待请输入 1～600 的整数秒')
            self.service.save_settings(mode, round_seconds=int(value) if mode == 'custom' else None)
            self.update_validation()
            self.toast('等待时间设置已保存。')
        except Exception as e:
            self.toast(str(e), error=True)

    def selfcheck(self):
        rows = self.service.selfcheck()
        text = '\n'.join(('[PASS] ' if r['ok'] else '[MISS] ') + r['name'] + '  —  ' + r['path'] for r in rows)
        self.check_text.configure(state='normal')
        self.check_text.delete('1.0', 'end')
        self.check_text.insert('1.0', text)
        self.check_text.configure(state='disabled')

    def check_connection(self):
        if self.demo:
            self.toast('演示模式禁止联网。')
            return
        if self.service.busy:
            self.toast('请先等待当前任务结束。')
            return
        try:
            self.service.profiles.selected()
            if not self.service.config.get('game_package'):
                raise ValueError('请先选择自己的游戏 Package 目录')
        except Exception as e:
            self.toast(str(e), error=True)
            return
        with self.service._state_lock:
            if self.service.busy:
                self.toast('请先等待当前任务结束。')
                return
            self.service.busy = True
        self.refresh_connectivity()

        def work():
            try:
                c = self.service.round_backend().ready_context(self.service.notify)
                self.service.emit('connection', f'机台只读联网通过：{c.place_name}（未登录玩家）')
            except Exception as e:
                self.service.emit('connection', '联网检查失败：' + str(e))
            finally:
                with self.service._state_lock:
                    self.service.busy = False

        try:
            threading.Thread(target=work, daemon=False).start()
        except BaseException:
            with self.service._state_lock:
                self.service.busy = False
            raise
        self.toast('正在执行只读机台联网检查（不使用登录码）……')

    def _help(self):
        page = self._new_page('help')
        self.help_view = ctk.CTkTextbox(page, fg_color=th.SURFACE, corner_radius=20, border_width=1, border_color=th.BORDER, font=th.font(13), text_color=th.INK, wrap='word')
        self.help_view.pack(fill='both', expand=True)
        self.help_render_info = render_markdown(self.help_view, (rt.HOME / 'docs/详细使用说明.md').read_text(encoding='utf8'))

    def attach_material(self):
        path = filedialog.askopenfilename(parent=self, title='选择成绩结算截图（不是登录码）', filetypes=[('图片', '*.png *.jpg *.jpeg *.webp')])
        if path:
            self.material = path
            self.material_label.configure(text='截图：' + Path(path).name)

    def recognize_image(self):
        if self.service.busy:
            self.toast('任务进行中，请先等待或取消准备。')
            return
        from image_import import ScoreImageDialog
        ScoreImageDialog(self)

    def apply_payload(self, p):
        if isinstance(p, dict) and isinstance(p.get('tracks'), list):
            if len(p['tracks']) != track_count(p.get('mode')):
                raise ValueError('整轮草稿的模式/首数不匹配')
            self.slots = copy.deepcopy(p['tracks']) + [{} for _ in range(MAX_TRACKS - len(p['tracks']))]
            self.active_slot = 0
            self.round_mode.set(p['mode'])
            self.mode_selector.set(mode_label(p['mode']))
            self.slot_selector.configure(values=slot_labels(p['mode']))
            self.slot_selector.set('第1首')
            th.refresh_segmented_contrast(self.mode_selector)
            th.refresh_segmented_contrast(self.slot_selector)
            self._apply_track(self.slots[0])
            self.round_hint.configure(text=round_hint(p['mode']))
        else:
            self._apply_track(p)

    def _apply_track(self, p):
        row = self.service.by_id.get(int(p.get('packet_music_id') or 0))
        if row:
            self.select_song(row, int(p.get('difficulty_index', 2)))
        else:
            self.current = None
            self.current_level = 2
            self.song_wash.configure(fg_color=th.ACCENT_TINT)
            self.chart_kind_pill.configure(text='  未选曲  ', text_color=th.MUTED, fg_color=th.SURFACE)
            self.song_title.configure(text='点击「搜索曲目」或按 Ctrl+K 选择谱面')
            self.song_info.configure(text='支持曲名 / 官服 ID / 动画 ID / 艺术家检索')
            self.difficulty.configure(values=list(DIFFICULTIES), selected_color=th.DIFF_COLORS['EXPERT'][0], selected_hover_color=th.DIFF_COLORS['EXPERT'][1])
            self.difficulty.set('EXPERT')
            th.refresh_segmented_contrast(self.difficulty)
        for k, v in self.fields.items():
            v.set(str(p.get(k, '')))
        for (n, k), v in self.judges.items():
            v.set(str(p.get('per_note_type_judges', {}).get(n, {}).get(k, '')))
        code = sync_code(p.get('sync_status', 0))
        self.sync_choice.set(SYNC_LABELS[code])
        self.player_count.set(str(p.get('player_num', 2 if code else 1)))
        self.sync_changed(self.sync_choice.get(), reset=False)
        self.confirm.set(bool(p.get('confirmed', False)))
        self.material = p.get('material', '')
        self.material_label.configure(text=('截图：' + Path(self.material).name) if self.material else '未附截图')
        self.schedule_validation()

    def load_example(self):
        self.toast('公开包不附带任何玩家历史样例。')

    def choose_game_package(self):
        if self.service.busy:
            self.toast('任务期间不能修改游戏资源目录。')
            return
        path = filedialog.askdirectory(parent=self, title='选择自己的游戏 Package 目录')
        if not path:
            return
        try:
            self.game_path_label.configure(text=self.service.save_game_package(path))
            self.update_validation()
            self.refresh_connectivity()
            self.toast('游戏资源路径已保存（仅本地读取，不启动游戏）。')
        except Exception as e:
            self.toast(str(e), error=True)

    def use_bundled_deps(self):
        if self.service.busy:
            self.toast('任务期间不能修改游戏资源目录。')
            return
        try:
            self.game_path_label.configure(text=self.service.use_bundled_deps())
            self.update_validation()
            self.refresh_connectivity()
            self.toast('已切换至内置 sdgb-deps 目录（仅本地读取，不启动游戏）。')
        except Exception as e:
            self.toast(str(e), error=True)

    def open_bundled_deps(self):
        rt.BUNDLED_DEPS.mkdir(exist_ok=True)
        os.startfile(rt.BUNDLED_DEPS)

    def copy_track_to_empty_slots(self):
        if self.service.busy:
            self.toast('任务进行中，请先等待或取消准备。')
            return
        total = track_count(self.round_mode.get())
        if total <= 1:
            self.toast('当前为单首模式，切换至标准三曲或四首后可一键复制到其余空槽。')
            return
        current_payload = copy.deepcopy(self.payload())
        if not current_payload.get('packet_music_id'):
            self.toast('请先在当前槽位选择曲目并录入成绩。', error=True)
            return
        self.slots[self.active_slot] = current_payload
        filled = 0
        for idx in range(total):
            if idx == self.active_slot:
                continue
            existing = self.slots[idx] if isinstance(self.slots[idx], dict) else {}
            if not existing.get('packet_music_id'):
                self.slots[idx] = copy.deepcopy(current_payload)
                filled += 1
        if filled:
            self.schedule_validation()
            self.toast(f'已将第 {self.active_slot + 1} 首内容复制到其余 {filled} 个空槽（未覆盖已有曲目）。')
        else:
            self.toast('本轮所有槽位均已选曲，未覆盖已有内容。')

    def clear(self):
        if self.service.busy:
            self.toast('任务进行中，请先等待或取消准备。')
            return
        self.current = None
        self.current_level = 2
        self.draft_id = None
        self.apply_payload({})

    def save_draft(self):
        self.draft_id = self.service.store.save_draft(self.round_payload(), self.draft_id)
        self.toast('整轮草稿已保存。')

    def import_draft(self):
        path = filedialog.askopenfilename(parent=self, title='导入成绩草稿', filetypes=[('JSON', '*.json')])
        if path:
            try:
                data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
                self.apply_payload(data.get('payload', data))
                self.toast('草稿已导入，请核对后继续。')
            except Exception as e:
                self.toast('导入失败：' + str(e), error=True)

    def export_draft(self):
        path = filedialog.asksaveasfilename(parent=self, title='导出成绩草稿', defaultextension='.json', initialfile='成绩草稿.json', filetypes=[('JSON', '*.json')])
        if path:
            rt.atomic_json(path, dict(format='SDGBScoreDesk.draft/2', payload=self.round_payload()))
            self.toast('整轮草稿已导出（不含登录凭据）。')

    def preview(self):
        if self.service.busy:
            return
        try:
            p = self.round_payload()
            summary = self.service.local_round_preview(p)
        except Exception as e:
            self.toast(str(e), error=True)
            return
        self.pending_payload = p
        win = ctk.CTkToplevel(self)
        win.title('本地整轮预览 · 尚未联网')
        win.geometry('740x620')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)

        c = th.card(win, radius=24)
        c.pack(fill='both', expand=True, padx=20, pady=20)
        th.label(c, f"{mode_label(p['mode'])}本地预览", 21, True).pack(anchor='w', padx=22, pady=(18, 6))
        j = summary['job']
        lines = [f"机台：{j['machine']['name']}   ·   账号：{j['account']['name']} {j['account_mask']}", '']
        for i, track in enumerate(p['tracks'], 1):
            _, m = self.service.validate(track)
            rate_seg = f" · Rating {m['rating']}" if m.get('rating') is not None else ''
            lines.append(
                f"{i}. {track['title']} / {DIFFICULTIES[track['difficulty_index']]} / ID{track['packet_music_id']}\n"
                f"   {track['achievement']}% · DX {track['dx_score']}{rate_seg} · {COMBO_LABELS.get(m['combo_status'], '无')} / {SYNC_LABELS[m['sync_status']]}"
            )
        if (summary.get('timing') or {}).get('mode') == 'adaptive':
            lines += ['', '自适应音频时长：', *[f"  {d['title']}：{d['seconds']:.3f}s" for d in summary['timing']['durations']], f"合计 {summary['timing']['music_seconds']:.3f}s ＋ 60s → 整轮 {summary['round_seconds']} 秒"]
        else:
            lines += ['', f"自定义整轮等待：{summary['round_seconds']} 秒（从登录起算）"]
        lines += ['材料已核对本地 Music.xml、MA2 物量及 SHA-256。', '', *summary['warnings']]
        box = ctk.CTkTextbox(c, height=340, fg_color=th.SURFACE_TINT, text_color=th.INK, border_width=0, corner_radius=14, font=th.font(12), wrap='word')
        box.pack(fill='both', expand=True, padx=22, pady=10)
        box.insert('1.0', '\n'.join(lines))
        box.configure(state='disabled')
        previous = summary['previous_attempts']
        if previous['count'] or previous['historical_confirmed_success']:
            th.label(c, '提示：此前存在同条件提交记录，最终确认时会列出详情；重复生效会继续增加游玩次数。', 11, True, th.WARNING, wraplength=640, justify='left').pack(anchor='w', padx=22, pady=(2, 4))
        act = ctk.CTkFrame(c, fg_color='transparent')
        act.pack(fill='x', padx=22, pady=(8, 18))
        th.button(act, '返回修改', win.destroy, variant='subtle', width=110).pack(side='left')
        th.button(act, '下一步：扫码核对官服差分', lambda: (win.destroy(), self.login_dialog(p)), variant='primary', width=240, icon_name='arrow').pack(side='right')

    def login_dialog(self, payload):
        if self.demo:
            self.toast('演示模式禁止联网和登录。')
            return
        win = ctk.CTkToplevel(self)
        win.title('玩家本人授权 · 扫码核对差分')
        win.geometry('660x470')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)

        card_w = th.card(win, radius=24)
        card_w.pack(fill='both', expand=True, padx=20, pady=20)
        selected = self.service.profiles.selected()
        th.label(card_w, '准备新鲜登录二维码', 21, True).pack(anchor='w', padx=24, pady=(20, 6))
        th.label(card_w, f"所选账号：{selected['account']['name']} {selected['account_mask']} · 先读取真实基线并弹出最终确认，不踢其他会话。", 11, color=th.MUTED, justify='left').pack(anchor='w', padx=24, pady=(0, 12))
        qr = tk.StringVar()
        entry = th.entry(card_w, textvariable=qr, show='•', height=42, placeholder='粘贴 SGWCMAID 开头登录码，或从图片读取')
        entry.pack(fill='x', padx=24)

        def image():
            path = filedialog.askopenfilename(parent=win, title='选择新鲜登录二维码图片', filetypes=[('图片', '*.png *.jpg *.jpeg *.bmp')])
            if path:
                try:
                    qr.set(self.service.decode_qr(path))
                except Exception as e:
                    messagebox.showerror('未读码', str(e), parent=win)

        th.button(card_w, '从二维码图片读取', image, variant='soft', width=176, icon_name='camera').pack(anchor='w', padx=24, pady=12)
        th.label(card_w, '二维码 10 分钟有效；原扫码网关为 HTTP，成绩接口验证 TLS。', 11, color=th.WARNING, justify='left').pack(anchor='w', padx=24, pady=(2, 8))
        consent = tk.BooleanVar()
        ctk.CTkCheckBox(card_w, text='本人授权本次登录、基线读取及再次确认后的本轮提交。', variable=consent, font=th.font(11), text_color=th.INK, fg_color=th.ACCENT).pack(anchor='w', padx=24, pady=8)

        def start():
            if not consent.get():
                messagebox.showwarning('需要本人授权', '请本人勾选授权。', parent=win)
                return
            secret = qr.get().strip()
            qr.set('')
            try:
                self.service.start_round(payload, secret, True)
                win.destroy()
                self.cancel_button.configure(state='normal')
                self.refresh_connectivity()
                self.update_validation()
            except Exception as e:
                messagebox.showerror('未启动', str(e), parent=win)

        act = ctk.CTkFrame(card_w, fg_color='transparent')
        act.pack(fill='x', padx=24, pady=(14, 18))
        th.button(act, '取消', win.destroy, variant='subtle', width=96).pack(side='left')
        th.button(act, '正常登录，读取差分（暂不提交）', start, variant='primary', width=260).pack(side='right')
        entry.focus_set()

    def review(self, s):
        win = ctk.CTkToplevel(self)
        self.review_window = win
        win.title('最终差分确认 · 仅提交一次')
        win.geometry('760x630')
        win.transient(self)
        win.grab_set()
        win.configure(fg_color=th.BG)

        card_w = th.card(win, radius=24)
        card_w.pack(fill='both', expand=True, padx=20, pady=20)
        th.label(card_w, '核对整轮官服差分', 21, True).pack(anchor='w', padx=24, pady=(18, 4))
        th.label(card_w, f"{s['account_alias']} {s['user_mask']} · 官方昵称：{s.get('official_name', '')}", 12, color=th.MUTED).pack(anchor='w', padx=24, pady=(0, 10))
        mode_name = {1: '单首', 2: '两首', 3: '标准三曲', 4: '四首'}[len(s['tracks'])]
        lines = [f"机台：{s['machine_alias']} / 官服门店：{s['official_store']} · 模式：{mode_name}", '']
        previous = s.get('previous_attempts', {})
        if previous.get('count') or previous.get('historical_confirmed_success'):
            lines += [f"【手动重试确认】此前有 {previous.get('count', 0)} 条同条件记录。", *[f"  {r['state']} · {r.get('track_seconds', '未知')}秒/轨" for r in previous.get('recent', [])], '']
        for track in s['tracks']:
            lines.append(f"第{track['track']}首：{track['title']} / {DIFFICULTIES[track['level']]} / {track['achievement'] / 10000:.4f}% / DX {track['play_dx']} / {COMBO_LABELS.get(track.get('combo_status', 0), '未知')} · {SYNC_LABELS.get(track.get('sync_status', 0), '未知')}")
            if track.get('sync_status'):
                lines.append(f"  同步：{track['player_num']}人，最大 {track['max_sync']} / 总数 {track['total_sync']}")
        lines.append('\n谱面变化（旧值 → 新值）：')
        for c in s['changes']:
            lines.append('  ' + music_change_line(c))
        for material in s.get('score_material_reviews', []):
            lines += [f"【分项提示】第{material['track']}首 {material['title']}：" + '；'.join(f"{n.upper()} 填{material['entered'][n]}/谱{material['expected'][n]}" for n in NOTES if material['entered'][n] != material['expected'][n])]
        pace_text = f"自适应：{s['timing']['music_seconds']:.3f}s＋60s，整轮 {s['round_seconds']}s" if (s.get('timing') or {}).get('mode') == 'adaptive' else f"自定义：整轮 {s['round_seconds']}s（{s['track_intervals']}）"
        lines += ['', f"账号次数：{s['before_account_count']} → {s['after_account_count']}   ·   Rating：{s['before_rating']} → {s['after_rating']}", f"角色使用 +1 · 机台计数：{s['simulated_machine_meter']} · {pace_text}", '仅提交一次，逐首回读；未核验不冒充成功。']

        box = ctk.CTkTextbox(card_w, height=340, fg_color=th.SURFACE_TINT, text_color=th.INK, border_width=0, corner_radius=14, font=th.font(12), wrap='word')
        box.pack(fill='both', expand=True, padx=24, pady=8)
        box.insert('1.0', '\n'.join(lines))
        box.configure(state='disabled')
        th.label(card_w, '写入前可取消；写入开始后请等待回执与正常退出。', 11, color=th.WARNING).pack(anchor='w', padx=24, pady=(4, 8))

        def decision(value):
            self.service.decide_review(value)
            self.review_window = None
            win.destroy()

        buttons = ctk.CTkFrame(card_w, fg_color='transparent')
        buttons.pack(fill='x', padx=24, pady=(0, 18))
        th.button(buttons, '取消，不提交', lambda: decision(False), variant='subtle', width=140).pack(side='left')
        th.button(buttons, '确认，仅提交这一次', lambda: decision(True), variant='primary', width=210).pack(side='right')
        win.protocol('WM_DELETE_WINDOW', lambda: decision(False))

    def cancel(self):
        try:
            self.service.cancel()
            self.task_status.configure(text='已请求取消，等待本工具正常退出……')
        except Exception as e:
            self.toast(str(e), error=True)

    def poll(self):
        if self._closed:
            return
        try:
            while True:
                kind, value = self.service.events.get_nowait()
                if kind == 'progress':
                    self.task_status.configure(text=value)
                elif kind == 'phase':
                    mapping = {'login': ('认证 / 读取基线', 0.12), 'wait': ('本轮计时准备', 0.5), 'upload': ('正在写入 · 请勿关闭', 0.8), 'verify': ('正常退出 / 逐首回查', 0.92)}
                    title, number = mapping.get(value, ('等待最终确认', 0.3))
                    self.phase_label.configure(text='状态：' + title)
                    self.progress.set(number)
                    if value == 'upload':
                        self.cancel_button.configure(state='disabled')
                elif kind == 'review':
                    self.review(value)
                    self.phase_label.configure(text='状态：等待本人确认差分')
                    self.progress.set(0.3)
                elif kind == 'connection':
                    self.toast(value, error='失败' in str(value))
                    self.refresh_connectivity()
                elif kind == 'profiles':
                    self.refresh_profiles()
                elif kind == 'result':
                    if self.review_window:
                        try:
                            self.review_window.destroy()
                        except tk.TclError:
                            pass
                        self.review_window = None
                    msg = self.service.backend().result_message(value)
                    self.task_status.configure(text=msg)
                    self.phase_label.configure(text='状态：' + ('成绩已成功' if value.get('score_upload_succeeded') else '任务已结束'))
                    self.progress.set(1)
                    self.cancel_button.configure(state='disabled')
                    self.refresh_connectivity()
                    self.refresh_history()
                    self.update_validation()
                    self.toast(msg, error=not value.get('score_upload_succeeded') and not value.get('target_already_satisfied'))
        except queue.Empty:
            pass
        if not self._closed:
            self._poll_timer = self.after(100, self.poll)

    def destroy(self):
        if not self._closed:
            self._closed = True
            for attr in ('_poll_timer', '_conn_timer', '_refresh_pending', '_toast_timer'):
                tid = getattr(self, attr, None)
                if tid:
                    try:
                        self.after_cancel(tid)
                    except Exception:
                        pass
                    setattr(self, attr, None)
        super().destroy()

    def close(self):
        account_busy = bool(getattr(getattr(self, 'account_page', None), 'controller', None) and self.account_page.controller.busy)
        unlock_busy = bool(getattr(getattr(self, 'unlock_page', None), 'controller', None) and self.unlock_page.controller.busy)
        if self.service.busy or account_busy or unlock_busy:
            account_writing = account_busy and (self.account_page.controller.writing or self.account_page.controller.committed)
            unlock_writing = unlock_busy and (self.unlock_page.controller.writing or self.unlock_page.controller.committed)
            if self.service.writing or account_writing or unlock_writing:
                messagebox.showinfo('等待回执', '写入已开始，请等待回执、回读与正常退出，不要强行关闭。', parent=self)
            elif messagebox.askyesno('任务进行中', '请求取消当前准备并正常退出？\n请等待任务结束后再关闭。', parent=self, default='no'):
                if self.service.busy:
                    self.cancel()
                for sub_busy, sub_page in ((account_busy, getattr(self, 'account_page', None)), (unlock_busy, getattr(self, 'unlock_page', None))):
                    if sub_busy and sub_page is not None:
                        try:
                            sub_page.controller.cancel()
                        except Exception as e:
                            messagebox.showinfo('请稍候', str(e), parent=self)
        else:
            self.destroy()
