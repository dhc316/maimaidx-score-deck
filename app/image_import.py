"""Non-blocking native preview for an explicitly selected local score image."""
import queue
import threading
import uuid
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk
from PIL import Image, ImageGrab

import runtime as rt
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
        self.processing = False
        self.mailbox = queue.Queue()
        self.title('成绩图识别 · 本地离线')
        scale = getattr(self, '_get_window_scaling', lambda: 1)()
        width = min(940, int((self.winfo_screenwidth() - 70) / scale))
        height = min(740, int((self.winfo_screenheight() - 100) / scale))
        self.geometry('%dx%d' % (width, height))
        self.minsize(min(760, width), min(620, height))
        self.transient(parent)
        self.grab_set()
        self.configure(fg_color='#F3F6FB')
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(self, text='识别成绩图', font=('Microsoft YaHei UI', 23, 'bold'), text_color='#18263E').grid(row=0, column=0, sticky='w', padx=24, pady=(20, 2))
        ctk.CTkLabel(self, text='优先支持这种个人成绩页截图；本地OCR＋表格定位，不调用云端或大模型。',
                     font=('Microsoft YaHei UI', 12), text_color='#7A879B').grid(row=1, column=0, sticky='w', padx=24, pady=(0, 10))
        body = ctk.CTkFrame(self, fg_color='transparent')
        body.grid(row=2, column=0, sticky='nsew', padx=24)
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(0, weight=1)
        self.picture = ctk.CTkLabel(body, text='请选择一张完整、清晰的成绩图\n或从剪贴板粘贴截图', width=290,
                                    fg_color='#FFFFFF', corner_radius=10, text_color='#7A879B')
        self.picture.grid(row=0, column=0, sticky='ns', padx=(0, 15))
        self.output = ctk.CTkTextbox(body, fg_color='white', text_color='#18263E', corner_radius=10,
                                    font=('Microsoft YaHei UI', 12), wrap='word')
        self.output.grid(row=0, column=1, sticky='nsew')
        self.chart_menu = ctk.CTkOptionMenu(self, values=['识别后在这里核对谱面'], font=('Microsoft YaHei UI', 12), state='disabled')
        self.chart_menu.grid(row=3, column=0, sticky='ew', padx=24, pady=(12, 0))
        self.status = ctk.CTkLabel(self, text='选择图片后自动识别。填入将替换第%d首内容；不会直接提交。' % (self.slot + 1),
                                  text_color='#7A879B', font=('Microsoft YaHei UI', 12), wraplength=850, justify='left')
        self.status.grid(row=4, column=0, sticky='w', padx=24, pady=9)
        actions = ctk.CTkFrame(self, fg_color='transparent')
        actions.grid(row=5, column=0, sticky='ew', padx=24, pady=(0, 22))
        self.open_button = ctk.CTkButton(actions, text='选择图片', command=self.choose, width=105)
        self.open_button.pack(side='left', padx=(0, 8))
        self.batch_button = ctk.CTkButton(actions, text='批量选多张（连填）', command=self.choose_batch, width=148)
        self.batch_button.pack(side='left', padx=(0, 8))
        self.paste_button = ctk.CTkButton(actions, text='从剪贴板读取', command=self.paste, width=118)
        self.paste_button.pack(side='left', padx=(0, 8))
        self.skip_button = ctk.CTkButton(actions, text='跳过此张', command=self.skip_current, width=88, state='disabled')
        self.skip_button.pack(side='left')
        self.apply_button = ctk.CTkButton(actions, text='填入第%d首（不提交）' % (self.slot + 1), command=self.apply, state='disabled')
        self.apply_button.pack(side='right')
        self.bind('<Control-v>', lambda event: self.paste())
        self.poll_id = self.after(80, self.poll)

    def _max_batch_slots(self):
        try:
            total = track_count(self.owner.round_mode.get())
        except Exception:
            total = 1
        return max(1, total - self.slot)

    def _update_apply_label(self):
        if self.batch_queue:
            self.apply_button.configure(text='填入第%d首并继续（余%d张）' % (self.slot + 1, len(self.batch_queue)))
        else:
            self.apply_button.configure(text='填入第%d首（不提交）' % (self.slot + 1))

    def choose(self):
        if self.processing:
            return
        path = filedialog.askopenfilename(parent=self, title='选择成绩截图（不是登录二维码）',
                                          filetypes=[('图片', '*.png *.jpg *.jpeg *.webp *.bmp')])
        if path:
            self.batch_queue = []; self.batch_total = 0; self.batch_index = 0
            self.skip_button.configure(state='disabled')
            self._update_apply_label()
            self.load(path, path)

    def choose_batch(self):
        if self.processing:
            return
        paths = filedialog.askopenfilenames(parent=self, title='按顺序选择多张成绩截图（从当前首依次填入）',
                                            filetypes=[('图片', '*.png *.jpg *.jpeg *.webp *.bmp')])
        if not paths:
            return
        limit = self._max_batch_slots()
        picked = list(paths)[:limit]
        truncated = len(paths) > limit
        self.batch_total = len(picked)
        self.batch_index = 1
        self.batch_queue = picked[1:]
        self._update_apply_label()
        self.load(picked[0], picked[0])
        if truncated:
            self.status.configure(text='当前模式从第%d首起最多连续填入%d张，已按顺序载入前%d张；正在识别第1/%d张……' % (self.slot + 1, limit, limit, self.batch_total))

    def skip_current(self):
        if self.processing or not self.batch_queue:
            return
        nxt = self.batch_queue.pop(0)
        self.batch_index += 1
        self._update_apply_label()
        self.load(nxt, nxt)

    def paste(self):
        if self.processing:
            return
        try:
            content = ImageGrab.grabclipboard()
            if isinstance(content, Image.Image):
                self.batch_queue = []; self.batch_total = 0; self.batch_index = 0
                self.skip_button.configure(state='disabled')
                self._update_apply_label()
                self.load(content)
            elif isinstance(content, list) and content:
                limit = self._max_batch_slots()
                picked = [str(x) for x in content[:limit]]
                self.batch_total = len(picked) if len(picked) > 1 else 0
                self.batch_index = 1 if len(picked) > 1 else 0
                self.batch_queue = picked[1:]
                self._update_apply_label()
                self.load(picked[0], picked[0])
            else:
                self.status.configure(text='剪贴板里没有图片；请复制截图，或点击“选择图片”。')
        except Exception as error:
            self.status.configure(text='无法读取剪贴板：' + str(error))

    def load(self, source, path=''):
        try:
            image = read_image(source)
        except Exception as error:
            self.status.configure(text='图片打开失败：' + str(error))
            return
        self.image, self.path, self.result = image, path, None
        preview = image.copy()
        preview.thumbnail((285, max(160, int(self.winfo_height() / self._get_window_scaling()) - 245)), Image.Resampling.LANCZOS)
        self.preview_image = ctk.CTkImage(light_image=preview, size=preview.size)
        self.picture.configure(image=self.preview_image, text='')
        self.processing = True
        batch_prefix = ('批量第%d/%d张（将填入第%d首）：' % (self.batch_index, self.batch_total, self.slot + 1)) if self.batch_total > 1 else ''
        self.status.configure(text=batch_prefix + '正在本机识别文字和25项判定，首次加载模型稍需片刻……')
        for control in (self.open_button, self.batch_button, self.paste_button, self.skip_button, self.apply_button, self.chart_menu):
            control.configure(state='disabled')
        self.output.configure(state='normal')
        self.output.delete('1.0', 'end')
        self.output.insert('1.0', '正在识别……')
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
            self.open_button.configure(state='normal')
            self.batch_button.configure(state='normal')
            self.paste_button.configure(state='normal')
            self.skip_button.configure(state='normal' if self.batch_queue else 'disabled')
            self.output.configure(state='normal')
            self.output.delete('1.0', 'end')
            if kind == 'error':
                self.status.configure(text='识别失败；可以换图、跳过或重试，不影响已有录入。')
                self.output.insert('1.0', value)
            else:
                self.result = value
                self.output.insert('1.0', describe(value))
                self.choices = {'未选择（填入后手动选曲）': None}
                self.choices.update({c['label']: c for c in value['candidates']})
                self.chart_menu.configure(values=list(self.choices), state='normal')
                self.chart_menu.set(value['match']['label'] if value['match'] else next(iter(self.choices)))
                self._update_apply_label()
                self.apply_button.configure(state='normal')
                batch_prefix = ('批量第%d/%d张（第%d首）' % (self.batch_index, self.batch_total, self.slot + 1)) if self.batch_total > 1 else ''
                self.status.configure(text=batch_prefix + '识别完成：判定%d/25。请核对右侧数值和下方谱面，填入后仍需勾选材料确认。' % value['recognized_cells'])
            self.output.configure(state='disabled')
        self.poll_id = self.after(80, self.poll)

    def destroy(self):
        if getattr(self, 'poll_id', None):
            self.after_cancel(self.poll_id)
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
                self.owner.switch_slot('第%d首' % (next_slot + 1))
                self.slot = self.owner.active_slot
                nxt = self.batch_queue.pop(0)
                self.batch_index += 1
                self._update_apply_label()
                self.load(nxt, nxt)
                return
            self.destroy()
        except Exception as error:
            self.status.configure(text='填入失败：' + str(error))
