"""Modern non-blocking OCR import dialog supporting single & batch multi-track review."""
import queue
import threading
import uuid
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image, ImageGrab

import runtime as rt
import theme as th
from round_modes import track_count
from score_image import describe, import_payload, read_image, recognize


class ScoreImageDialog(ctk.CTkToplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.owner = parent
        self.slot = parent.active_slot
        self.batch_queue = []
        self.batch_total = 0
        self.batch_index = 0
        self.image = None
        self.path = ''
        self.result = None
        self.choices = {}
        self.processing = False
        self.mailbox = queue.Queue()

        self.title('成绩图识别 · 本地离线 OCR')
        scale = getattr(self, '_get_window_scaling', lambda: 1)()
        width = min(980, int((self.winfo_screenwidth() - 70) / scale))
        height = min(740, int((self.winfo_screenheight() - 100) / scale))
        self.geometry(f'{width}x{height}')
        self.minsize(min(760, width), min(600, height))
        self.transient(parent)
        self.grab_set()
        self.configure(fg_color=th.BG)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # Header Strip
        header = ctk.CTkFrame(self, fg_color='transparent')
        header.grid(row=0, column=0, sticky='ew', padx=24, pady=(20, 12))
        header.grid_columnconfigure(0, weight=1)
        title_box = ctk.CTkFrame(header, fg_color='transparent')
        title_box.grid(row=0, column=0, sticky='w')
        th.label(title_box, '识别成绩图', 22, True).pack(anchor='w')
        th.label(title_box, '纯本地 RapidOCR 解析，不上传图片；支持 Ctrl+V 粘贴或一次连选多张依次核对。', 11, color=th.MUTED).pack(anchor='w', pady=(2, 0))
        th.label(
            title_box,
            '支持图型：① 查分器 / 舞萌 DX 网页端结算出分截图  ② 国服机台实拍双屏结算出分照片（需拍全上屏 25 项判定表 + 下屏圆屏信息）',
            10,
            True,
            th.ACCENT,
        ).pack(anchor='w', pady=(3, 0))
        self.slot_pill = th.pill(header, f'当前目标：第 {self.slot + 1} 首', th.ACCENT, th.ACCENT_SOFT, size=11)
        self.slot_pill.grid(row=0, column=1, sticky='e')

        # Main Two-Pane Card
        body = ctk.CTkFrame(self, fg_color='transparent')
        body.grid(row=1, column=0, sticky='nsew', padx=24)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)

        pic_card = th.card(body, radius=20)
        pic_card.grid(row=0, column=0, sticky='ns', padx=(0, 14))
        self.picture = ctk.CTkLabel(
            pic_card,
            text='\n选择完整成绩截图\n或直接按 Ctrl+V 粘贴',
            image=th.icon('camera', th.ACCENT, 34),
            compound='top',
            width=300,
            fg_color='transparent',
            text_color=th.MUTED,
            font=th.font(12),
        )
        self.picture.pack(fill='both', expand=True, padx=14, pady=14)

        right = th.card(body, radius=20)
        right.grid(row=0, column=1, sticky='nsew')
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)
        th.label(right, '识别结果核对', 12, True, th.MUTED).grid(row=0, column=0, sticky='w', padx=18, pady=(14, 4))
        self.output = ctk.CTkTextbox(
            right,
            fg_color=th.SURFACE_TINT,
            text_color=th.INK,
            corner_radius=14,
            font=th.font(12),
            wrap='word',
            border_width=0,
        )
        self.output.grid(row=1, column=0, sticky='nsew', padx=14, pady=(0, 14))
        self.output.insert(
            '1.0',
            '等待导入截图……\n\n'
            '当前支持的成绩图类型：\n'
            '• 查分器 / 舞萌 DX 网页端结算出分截图（如 Munet / 水鱼等含 25 项判定表的截图）\n'
            '• 国服机台实拍双屏结算出分照片（需同时拍清晰上屏 25 项判定表、快/慢与下屏圆屏信息）\n\n'
            '小提示：\n'
            '• 单张识别：点击「选择图片」或按 Ctrl+V 粘贴。\n'
            '• 两首/三曲/四首连填：点击「批量选多张」，逐张核对后自动切到下一首。',
        )
        self.output.configure(state='disabled')

        # Chart Matcher Bar
        match_bar = th.card(self, radius=20)
        match_bar.grid(row=2, column=0, sticky='ew', padx=24, pady=(14, 0))
        match_bar.grid_columnconfigure(1, weight=1)
        th.label(match_bar, '匹配谱面', 12, True, th.INK_SOFT).grid(row=0, column=0, padx=(18, 12), pady=12)
        self.chart_menu = th.option_menu(match_bar, values=['识别后在此核对曲目与难度'], state='disabled', height=38)
        self.chart_menu.grid(row=0, column=1, sticky='ew', padx=(0, 16), pady=12)

        # Status & Progress
        status_row = ctk.CTkFrame(self, fg_color='transparent')
        status_row.grid(row=3, column=0, sticky='ew', padx=24, pady=(10, 6))
        status_row.grid_columnconfigure(0, weight=1)
        self.status = th.label(
            status_row,
            f'选择图片后自动识别。填入仅替换第 {self.slot + 1} 首内容，不会自动提交。',
            11,
            color=th.MUTED,
            wraplength=760,
            justify='left',
            anchor='w',
        )
        self.status.grid(row=0, column=0, sticky='w')
        self.progress = ctk.CTkProgressBar(status_row, width=120, height=5, corner_radius=3, progress_color=th.ACCENT, fg_color=th.INPUT_BG)
        self.progress.grid(row=0, column=1, sticky='e', padx=(10, 0))
        self.progress.set(0)

        # Action Bar
        actions = ctk.CTkFrame(self, fg_color='transparent')
        actions.grid(row=4, column=0, sticky='ew', padx=24, pady=(6, 20))
        self.open_button = th.button(actions, '选择图片', self.choose, variant='soft', width=116, icon_name='camera')
        self.open_button.pack(side='left', padx=(0, 8))
        self.batch_button = th.button(actions, '批量选多张（连填）', self.choose_batch, variant='subtle', width=152)
        self.batch_button.pack(side='left', padx=(0, 8))
        self.paste_button = th.button(actions, '粘贴剪贴板 (Ctrl+V)', self.paste, variant='subtle', width=154)
        self.paste_button.pack(side='left', padx=(0, 8))
        self.skip_button = th.button(actions, '跳过此张', self.skip_current, variant='ghost', width=86, state='disabled')
        self.skip_button.pack(side='left')
        self.apply_button = th.button(actions, f'填入第{self.slot + 1}首（不提交）', self.apply, variant='primary', width=220, icon_name='arrow', state='disabled')
        self.apply_button.pack(side='right')

        self.bind('<Control-v>', lambda _event: self.paste())
        self.bind('<Escape>', lambda _event: self.destroy() if not self.processing else None)
        self.poll_id = self.after(80, self.poll)

    def _max_batch_slots(self):
        try:
            total = track_count(self.owner.round_mode.get())
        except Exception:
            total = 1
        return max(1, total - self.slot)

    def _update_slot_indicators(self):
        if self.batch_total > 1:
            self.slot_pill.configure(text=f'  批量 {self.batch_index}/{self.batch_total} · 第 {self.slot + 1} 首  ')
        else:
            self.slot_pill.configure(text=f'  当前目标：第 {self.slot + 1} 首  ')
        if self.batch_queue:
            self.apply_button.configure(text=f'填入第{self.slot + 1}首并继续（余{len(self.batch_queue)}张）')
        else:
            self.apply_button.configure(text=f'填入第{self.slot + 1}首（不提交）')

    def choose(self):
        if self.processing:
            return
        path = filedialog.askopenfilename(
            parent=self,
            title='选择成绩截图（不是登录二维码）',
            filetypes=[('图片', '*.png *.jpg *.jpeg *.webp *.bmp')],
        )
        if path:
            self.batch_queue = []
            self.batch_total = 0
            self.batch_index = 0
            self.skip_button.configure(state='disabled')
            self._update_slot_indicators()
            self.load(path, path)

    def choose_batch(self):
        if self.processing:
            return
        paths = filedialog.askopenfilenames(
            parent=self,
            title='按顺序选择多张成绩截图（从当前首依次填入）',
            filetypes=[('图片', '*.png *.jpg *.jpeg *.webp *.bmp')],
        )
        if not paths:
            return
        limit = self._max_batch_slots()
        picked = list(paths)[:limit]
        truncated = len(paths) > limit
        self.batch_total = len(picked)
        self.batch_index = 1
        self.batch_queue = picked[1:]
        self._update_slot_indicators()
        self.load(picked[0], picked[0])
        if truncated:
            self.status.configure(
                text=f'当前模式从第{self.slot + 1}首起最多连续填入{limit}张，已载入前{limit}张；正在识别第1/{self.batch_total}张……'
            )

    def skip_current(self):
        if self.processing or not self.batch_queue:
            return
        nxt = self.batch_queue.pop(0)
        self.batch_index += 1
        self._update_slot_indicators()
        self.load(nxt, nxt)

    def paste(self):
        if self.processing:
            return
        try:
            content = ImageGrab.grabclipboard()
            if isinstance(content, Image.Image):
                self.batch_queue = []
                self.batch_total = 0
                self.batch_index = 0
                self.skip_button.configure(state='disabled')
                self._update_slot_indicators()
                self.load(content)
            elif isinstance(content, list) and content:
                limit = self._max_batch_slots()
                picked = [str(x) for x in content[:limit]]
                self.batch_total = len(picked) if len(picked) > 1 else 0
                self.batch_index = 1 if len(picked) > 1 else 0
                self.batch_queue = picked[1:]
                self._update_slot_indicators()
                self.load(picked[0], picked[0])
            else:
                self.status.configure(text='剪贴板里没有图片；请复制截图，或点击「选择图片」。')
        except Exception as error:
            self.status.configure(text='无法读取剪贴板：' + str(error))

    def load(self, source, path=''):
        try:
            image = read_image(source)
        except Exception as error:
            self.status.configure(text='图片打开失败：' + str(error), text_color=th.DANGER)
            return
        self.image, self.path, self.result = image, path, None
        preview = image.copy()
        try:
            max_h = max(180, int(self.winfo_height() / self._get_window_scaling()) - 250)
        except Exception:
            max_h = 360
        preview.thumbnail((285, max_h), Image.Resampling.LANCZOS)
        self.preview_image = ctk.CTkImage(light_image=preview, size=preview.size)
        self.picture.configure(image=self.preview_image, text='')
        self.processing = True
        self.progress.start()
        prefix = f'批量第{self.batch_index}/{self.batch_total}张（第{self.slot + 1}首）：' if self.batch_total > 1 else ''
        self.status.configure(text=prefix + '正在本机识别文字与 25 项判定，首次加载模型稍需片刻……', text_color=th.MUTED)
        for control in (self.open_button, self.batch_button, self.paste_button, self.skip_button, self.apply_button, self.chart_menu):
            control.configure(state='disabled')
        self.output.configure(state='normal')
        self.output.delete('1.0', 'end')
        self.output.insert('1.0', '正在本机离线识别……')
        self.output.configure(state='disabled')

        def worker():
            try:
                self.mailbox.put(('result', recognize(image, self.owner.service.catalog)))
            except Exception as error:
                self.mailbox.put(('error', str(error)))

        threading.Thread(target=worker, daemon=True, name='score-image-ocr').start()

    def poll(self):
        try:
            kind, value = self.mailbox.get_nowait()
        except queue.Empty:
            pass
        else:
            self.processing = False
            self.progress.stop()
            self.progress.set(1 if kind == 'result' else 0)
            self.open_button.configure(state='normal')
            self.batch_button.configure(state='normal')
            self.paste_button.configure(state='normal')
            self.skip_button.configure(state='normal' if self.batch_queue else 'disabled')
            self.output.configure(state='normal')
            self.output.delete('1.0', 'end')
            if kind == 'error':
                self.status.configure(text='识别失败；可以换图、跳过或重试，不影响已有录入。', text_color=th.DANGER)
                self.output.insert('1.0', value)
            else:
                self.result = value
                self.output.insert('1.0', describe(value))
                self.choices = {'未选择（填入后手动选曲）': None}
                self.choices.update({c['label']: c for c in value['candidates']})
                self.chart_menu.configure(values=list(self.choices), state='normal')
                self.chart_menu.set(value['match']['label'] if value['match'] else next(iter(self.choices)))
                self._update_slot_indicators()
                self.apply_button.configure(state='normal')
                prefix = f'批量第{self.batch_index}/{self.batch_total}张（第{self.slot + 1}首）' if self.batch_total > 1 else ''
                self.status.configure(
                    text=f'{prefix}识别完成：判定 {value["recognized_cells"]}/25。请核对数值与谱面，填入后仍需勾选材料确认。',
                    text_color=th.SUCCESS if value['recognized_cells'] == 25 else th.WARNING,
                )
            self.output.configure(state='disabled')
        self.poll_id = self.after(80, self.poll)

    def destroy(self):
        if getattr(self, 'poll_id', None):
            try:
                self.after_cancel(self.poll_id)
            except Exception:
                pass
            self.poll_id = None
        super().destroy()

    def apply(self):
        if not self.result or self.processing or self.owner.service.busy:
            return
        try:
            material = self.path
            if not material:
                target = rt.DATA / 'score-images' / (uuid.uuid4().hex + '.png')
                target.parent.mkdir(parents=True, exist_ok=True)
                self.image.save(target)
                material = str(target)
            chart = self.choices[self.chart_menu.get()]
            payload = import_payload(self.result, chart, material)
            self.owner._apply_track(payload)
            self.owner.slots[self.slot] = payload
            if self.batch_queue:
                next_slot = self.slot + 1
                self.owner.switch_slot(f'第{next_slot + 1}首')
                self.slot = self.owner.active_slot
                nxt = self.batch_queue.pop(0)
                self.batch_index += 1
                self._update_slot_indicators()
                self.load(nxt, nxt)
                return
            self.destroy()
        except Exception as error:
            self.status.configure(text='填入失败：' + str(error), text_color=th.DANGER)
