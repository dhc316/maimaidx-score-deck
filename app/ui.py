"""ScoreDesk native Windows interface. No browser, web server or CLR wrapper."""
import copy,json,os,queue,threading,time
from pathlib import Path
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
import customtkinter as ctk
import runtime as rt
from service import DeskService,NOTES,JUDGES,DIFFICULTIES,RANKS,chart_kind,ROUND_WAIT_SECONDS,COMBO_LABELS,SYNC_LABELS,SYNC_CHOICES,sync_code,normalize_numeric_inputs
from scrolling import ScrollRouter
from markdown_view import render_markdown
from round_modes import ROUND_MODES,MAX_TRACKS,track_count,mode_label,mode_from_label,slot_labels,round_hint

ctk.set_appearance_mode('light')
BG='#F3F6FB';WHITE='#FFFFFF';INK='#18263E';MUTED='#7A879B';LINE='#E4EAF3';BLUE='#4565F5';NAV='#15243E';GREEN='#169979';RED='#D8536B';AMBER='#B37B27'
def font(size=14,bold=False):return ('Microsoft YaHei UI',size,'bold' if bold else 'normal')
def label(parent,text='',size=14,bold=False,color=INK,**kw):return ctk.CTkLabel(parent,text=text,font=font(size,bold),text_color=color,**kw)
def button(parent,text,command,primary=False,**kw):
    return ctk.CTkButton(parent,text=text,command=command,font=font(13,True),height=39,corner_radius=8,fg_color=BLUE if primary else '#ECF0FA',hover_color='#3654DB' if primary else '#DFE6F5',text_color=WHITE if primary else INK,**kw)
def card(parent,**kw):return ctk.CTkFrame(parent,fg_color=WHITE,corner_radius=12,border_width=1,border_color=LINE,**kw)
def music_change_line(c):
    b,a=c['before'],c['after']
    if b is None:return 'ID%s %s：【新增谱面，原无记录】达成 %.4f%%；DX %s；首次记录次数 %s；%s / %s'%(c['music_id'],DIFFICULTIES[c['level']],a['achievement']/10000,a['deluxscoreMax'],a['playCount'],COMBO_LABELS.get(a.get('comboStatus',0),'未知'),SYNC_LABELS.get(a.get('syncStatus',0),'未知'))
    return 'ID%s %s：达成 %.4f%% → %.4f%%；DX %s → %s；次数 %s → %s；连击 %s→%s / 同步 %s→%s'%(c['music_id'],DIFFICULTIES[c['level']],b['achievement']/10000,a['achievement']/10000,b['deluxscoreMax'],a['deluxscoreMax'],b['playCount'],a['playCount'],COMBO_LABELS.get(b.get('comboStatus',0),'未知'),COMBO_LABELS.get(a.get('comboStatus',0),'未知'),SYNC_LABELS.get(b.get('syncStatus',0),'未知'),SYNC_LABELS.get(a.get('syncStatus',0),'未知'))
def tree(parent,columns,widths):
    box=tk.Frame(parent,bg=WHITE);t=ttk.Treeview(box,columns=list(columns),show='headings',selectmode='browse',height=10)
    for (key,title),w in zip(columns.items(),widths):t.heading(key,text=title);t.column(key,width=w,minwidth=45,anchor='w')
    scroll=ttk.Scrollbar(box,orient='vertical',command=t.yview);t.configure(yscrollcommand=scroll.set);t.pack(side='left',fill='both',expand=True);scroll.pack(side='right',fill='y')
    return box,t

class DeskApp(ctk.CTk):
    def __init__(self,demo=False):
        super().__init__();self.demo=demo;self.service=DeskService();self.current=None;self.current_level=2;self.draft_id=None;self.pending_payload=None;self.review_window=None;self.fields={};self.judges={};self.page='work';self._refresh_pending=None
        self.slots=[{} for _ in range(MAX_TRACKS)];self.active_slot=0;self.round_mode=tk.StringVar(value='three')
        self.title('舞萌成绩管理台 · ScoreDesk '+self.service.config['version'])
        scale=getattr(self,'_get_window_scaling',lambda:1)();width=min(1440,int((self.winfo_screenwidth()-70)/scale));height=min(940,int((self.winfo_screenheight()-115)/scale))
        self.geometry('%dx%d'%(width,height));self.minsize(min(1000,width),min(640,height));self.configure(fg_color=BG)
        self._style();self.grid_columnconfigure(1,weight=1);self.grid_rowconfigure(0,weight=1)
        self._sidebar();self.shell=ctk.CTkFrame(self,fg_color=BG,corner_radius=0);self.shell.grid(row=0,column=1,sticky='nsew');self.shell.grid_columnconfigure(0,weight=1);self.shell.grid_rowconfigure(1,weight=1)
        self._header();self.content=ctk.CTkFrame(self.shell,fg_color='transparent');self.content.grid(row=1,column=0,sticky='nsew',padx=26,pady=(0,20));self.content.grid_rowconfigure(0,weight=1);self.content.grid_columnconfigure(0,weight=1)
        self.pages={};self._work();self._library();self._account();self._archive();self._history();self._settings();self._help();self.show_page('work' if self.service.profiles.active_machine() and self.service.profiles.active_account() and self.service.config.get('game_package') else 'settings')
        self.scroll_router=ScrollRouter(self)
        self.protocol('WM_DELETE_WINDOW',self.close);self.after(100,self.poll);self.after(150,self.update_validation);self.refresh_connectivity();self.after(15000,self._connectivity_tick)
    def _style(self):
        s=ttk.Style(self);s.theme_use('clam');s.configure('Treeview',background=WHITE,fieldbackground=WHITE,foreground=INK,rowheight=43,borderwidth=0,font=font(12));s.configure('Treeview.Heading',background='#F5F7FC',foreground=MUTED,font=font(11,True),padding=(10,10));s.map('Treeview',background=[('selected','#EAF0FF')],foreground=[('selected',BLUE)])
    def _sidebar(self):
        side=ctk.CTkFrame(self,width=208,corner_radius=0,fg_color=NAV);side.grid(row=0,column=0,sticky='ns');side.grid_propagate(False)
        label(side,'SD',30,True,WHITE).pack(anchor='w',padx=27,pady=(28,0));label(side,'SCORE DESK',12,True,'#8FA4CB').pack(anchor='w',padx=28);label(side,'舞萌成绩管理台',15,True,'#E5ECFA').pack(anchor='w',padx=27,pady=(4,32))
        self.nav={}
        for key,text in [('work','＋   成绩工作台'),('library','▦   本地曲目库'),('account','◈   实际账号工具'),('archive','▤   存档中心'),('history','◷   历史与草稿'),('settings','⚙   设备与设置'),('help','?   使用说明')]:
            b=ctk.CTkButton(side,text=text,command=lambda k=key:self.show_page(k),anchor='w',height=47,corner_radius=8,font=font(14),fg_color='transparent',hover_color='#253956',text_color='#9FB0CC');b.pack(fill='x',padx=16,pady=4);self.nav[key]=b
        bottom=ctk.CTkFrame(side,fg_color='#1D304F',corner_radius=10);bottom.pack(side='bottom',fill='x',padx=18,pady=23)
        label(bottom,'●  本机数据存储',12,True,'#B9C8E2').pack(anchor='w',padx=14,pady=(13,2));label(bottom,'v'+self.service.config['version']+'  ·  非官方工具',10,color='#8498B9').pack(anchor='w',padx=14,pady=(0,13))
    def _header(self):
        header=ctk.CTkFrame(self.shell,fg_color='transparent',height=91);header.grid(row=0,column=0,sticky='ew',padx=28,pady=(15,12));header.grid_columnconfigure(0,weight=1)
        self.heading=label(header,'成绩工作台',25,True);self.heading.grid(row=0,column=0,sticky='w')
        self.subheading=label(header,'先校验，再预览。每次官服写入都需要明确确认。',12,color=MUTED);self.subheading.grid(row=1,column=0,sticky='w',pady=(3,0))
        self.mode_chip=label(header,'  演示模式 · 禁止联网  ' if self.demo else '  本地模式 · 尚未联网  ',11,True,BLUE,fg_color='#E8EDFF',corner_radius=7,height=30);self.mode_chip.grid(row=0,column=1,rowspan=2,padx=8)
        self.identity_label=label(header,'',11,True,color=MUTED);self.identity_label.grid(row=0,column=2,rowspan=2,padx=(12,0));self.refresh_identity()
    def _new_page(self,key):
        page=ctk.CTkFrame(self.content,fg_color='transparent');page.grid(row=0,column=0,sticky='nsew');self.pages[key]=page;return page
    def show_page(self,key):
        if key not in self.pages:return
        self.pages[key].tkraise();self.page=key
        titles={'work':('成绩工作台','曲目选择 / 判定录入 / 差分确认'),'library':('本地曲目库','本机资源目录 · 曲名、曲目ID、动画ID、艺术家均可搜索'),'account':('实际账号工具','独立于成绩上传 / 正常扫码、确认后单次写入票券并回读'),'archive':('存档中心','独立本地档案 / 资料浏览 / 票券与解锁管理'),'history':('历史与草稿','区分成绩成功、资料未知与未实际提交；保留审计记录'),'settings':('设备与设置','本地自检不联网。连接测试只在你明确点击后执行。'),'help':('使用说明','功能边界、完整操作流程与失败处理')}
        self.heading.configure(text=titles[key][0]);self.subheading.configure(text=titles[key][1])
        for k,b in self.nav.items():b.configure(fg_color=BLUE if k==key else 'transparent',text_color=WHITE if k==key else '#9FB0CC')
        if key=='history':self.refresh_history()
        if key=='account' and getattr(self,'account_page',None) is not None:self.account_page.refresh()
    def _account(self):
        from account_ui import AccountToolPage
        page=self._new_page('account');page.grid_columnconfigure(0,weight=1);page.grid_rowconfigure(0,weight=1)
        try:self.account_page=AccountToolPage(page,self);self.account_page.grid(row=0,column=0,sticky='nsew')
        except Exception as error:
            for child in page.winfo_children():child.destroy()
            self.account_page=None
            label(page,'实际账号工具暂时无法打开',23,True,RED).pack(anchor='w',padx=24,pady=(30,12))
            label(page,'账号工具初始化失败，不影响成绩工作台和本地存档。\n请保留 data/account-tool 文件夹并重启软件。\n\n'+str(error),12,wraplength=800,justify='left').pack(anchor='w',padx=24)
    def _archive(self):
        from archive_ui import ArchivePage
        page=self._new_page('archive');page.grid_columnconfigure(0,weight=1);page.grid_rowconfigure(0,weight=1)
        try:self.archive_page=ArchivePage(page,self);self.archive_page.grid(row=0,column=0,sticky='nsew')
        except Exception as error:
            for child in page.winfo_children():child.destroy()
            self.archive_page=None
            label(page,'存档中心暂时无法打开',23,True,RED).pack(anchor='w',padx=24,pady=(30,12))
            label(page,'本地存档初始化失败，不影响其他功能。\n请保留 data/archive 文件夹并重启软件。\n\n'+str(error),12,wraplength=800,justify='left').pack(anchor='w',padx=24)
    def _field(self,parent,key,title,row,col,placeholder=''):
        box=ctk.CTkFrame(parent,fg_color='transparent');box.grid(row=row,column=col,sticky='ew',padx=8,pady=9);parent.grid_columnconfigure(col,weight=1)
        label(box,title,11,color=MUTED).pack(anchor='w',pady=(0,6));v=tk.StringVar();self.fields[key]=v
        e=ctk.CTkEntry(box,textvariable=v,height=40,corner_radius=7,fg_color='#FBFCFF',border_color=LINE,font=font(15),placeholder_text=placeholder);e.pack(fill='x');v.trace_add('write',self.schedule_validation);return e
    def _work(self):
        page=self._new_page('work');page.grid_columnconfigure(0,weight=1);page.grid_rowconfigure(0,weight=1)
        form=ctk.CTkScrollableFrame(page,fg_color='transparent',corner_radius=0);form.grid(row=0,column=0,sticky='nsew',padx=(0,17));form.grid_columnconfigure(0,weight=1);self.work_scroll=form
        roundbar=card(form);roundbar.grid(row=0,column=0,sticky='ew',pady=(0,14))
        toolbar=ctk.CTkFrame(roundbar,fg_color='transparent');toolbar.pack(fill='x',padx=20,pady=(16,8))
        label(toolbar,'本轮曲目 · 每首独立录入',16,True).pack(side='left');self.image_import_button=button(toolbar,'识别成绩图',self.recognize_image,primary=True,width=125);self.image_import_button.pack(side='right')
        self.mode_selector=ctk.CTkSegmentedButton(roundbar,values=['标准三曲','四首','单首'],command=self.change_mode,font=font(12),selected_color=BLUE);self.mode_selector.pack(fill='x',padx=20,pady=5);self.mode_selector.set('标准三曲')
        self.slot_selector=ctk.CTkSegmentedButton(roundbar,values=['第1首','第2首','第3首'],command=self.switch_slot,font=font(12),selected_color=BLUE);self.slot_selector.pack(fill='x',padx=20,pady=8);self.slot_selector.set('第1首')
        self.round_hint=label(roundbar,round_hint('three'),11,color=MUTED,justify='left',wraplength=660);self.round_hint.pack(anchor='w',padx=20,pady=(0,14))
        song=card(form);song.grid(row=1,column=0,sticky='ew',pady=(0,14));song.grid_columnconfigure(0,weight=1)
        label(song,'01  选择谱面',15,True).grid(row=0,column=0,sticky='w',padx=20,pady=(18,10));button(song,'搜索曲目',self.song_dialog,primary=True,width=120).grid(row=0,column=1,padx=20,pady=(18,10))
        self.song_title=label(song,'选择需要补录的曲目',21,True);self.song_title.grid(row=1,column=0,columnspan=2,sticky='w',padx=20,pady=3)
        self.song_info=label(song,'支持曲名 / 曲目ID / 动画ID搜索；不手填猜测服务器ID。',11,color=MUTED);self.song_info.grid(row=2,column=0,columnspan=2,sticky='w',padx=20,pady=(0,15))
        self.difficulty=ctk.CTkSegmentedButton(song,values=list(DIFFICULTIES),command=self.select_difficulty,font=font(11,True),height=34,selected_color=RED,selected_hover_color='#BC4058',unselected_color='#EEF1F8',unselected_hover_color='#DFE6F3',text_color=INK,text_color_disabled=MUTED);self.difficulty.grid(row=3,column=0,columnspan=2,sticky='ew',padx=20,pady=(0,20));self.difficulty.set('EXPERT')
        result=card(form);result.grid(row=2,column=0,sticky='ew',pady=(0,14));label(result,'02  结算数据',15,True).grid(row=0,column=0,columnspan=3,sticky='w',padx=20,pady=(17,4))
        grid=ctk.CTkFrame(result,fg_color='transparent');grid.grid(row=1,column=0,columnspan=3,sticky='ew',padx=12,pady=(0,10));result.grid_columnconfigure(0,weight=1)
        self._field(grid,'achievement','达成率 %',0,0,'例如 100.0361');self._field(grid,'dx_score','本局 DX 分',0,1,'例如 1878');self._field(grid,'max_combo','最大连击',0,2,'最大 Combo')
        self._field(grid,'fast','FAST',1,0);self._field(grid,'late','LATE',1,1)
        rankbox=ctk.CTkFrame(grid,fg_color='transparent');rankbox.grid(row=1,column=2,sticky='ew',padx=8,pady=9);label(rankbox,'成绩评级 · 自动计算',11,color=MUTED).pack(anchor='w',pady=(0,6));self.rank_label=label(rankbox,'—',21,True,BLUE,height=40,fg_color='#EDF1FE',corner_radius=7);self.rank_label.pack(fill='x')
        badges=ctk.CTkFrame(result,fg_color='transparent');badges.grid(row=2,column=0,columnspan=3,sticky='ew',padx=20,pady=(0,12));badges.grid_columnconfigure((0,1),weight=1)
        label(badges,'连击徽章 · 全曲目自动计算',11,color=MUTED).grid(row=0,column=0,sticky='w',pady=(0,5));self.combo_badge_label=label(badges,'待录完判定',20,True,BLUE);self.combo_badge_label.grid(row=1,column=0,sticky='w')
        label(badges,'同步徽章 · 手动选择',11,color=MUTED).grid(row=0,column=1,sticky='w',pady=(0,5));self.sync_choice=tk.StringVar(value='无');self.sync_menu=ctk.CTkOptionMenu(badges,values=list(SYNC_CHOICES),variable=self.sync_choice,command=self.sync_changed,font=font(13),height=36,fg_color=BLUE);self.sync_menu.grid(row=1,column=1,sticky='ew')
        label(badges,'FC / FC+ / AP / AP+ 根据判定与达成率自动变化；同步状态不能由单人判定推算。',10,color=MUTED,wraplength=630,justify='left').grid(row=2,column=0,columnspan=2,sticky='w',pady=(8,0))
        self.sync_detail_frame=ctk.CTkFrame(result,fg_color='#F7F9FD');self.sync_detail_frame.grid(row=3,column=0,columnspan=3,sticky='ew',padx=20,pady=(0,14));self.sync_detail_frame.grid_columnconfigure((0,1,2),weight=1)
        playerbox=ctk.CTkFrame(self.sync_detail_frame,fg_color='transparent');playerbox.grid(row=0,column=0,sticky='ew',padx=8,pady=9);label(playerbox,'联机人数',11,color=MUTED).pack(anchor='w',pady=(0,6));self.player_count=tk.StringVar(value='1');ctk.CTkOptionMenu(playerbox,values=['1','2','3','4'],variable=self.player_count,command=self.schedule_validation,font=font(13),height=40).pack(fill='x')
        self._field(self.sync_detail_frame,'max_sync','最大同步数',0,1);self._field(self.sync_detail_frame,'total_sync','同步总数',0,2)
        label(self.sync_detail_frame,'按结算材料填写；这里只记录本局同步信息，不生成其他玩家身份。',10,color=MUTED,wraplength=630,justify='left').grid(row=1,column=0,columnspan=3,sticky='w',padx=10,pady=(0,10));self.sync_detail_frame.grid_remove()
        judgement=card(form);judgement.grid(row=3,column=0,sticky='ew',pady=(0,14));label(judgement,'03  分项判定',15,True).grid(row=0,column=0,columnspan=6,sticky='w',padx=20,pady=(17,4));label(judgement,'只填有数值的判定，留空按0计算。程序会核对物量与 DX 分。',11,color=MUTED).grid(row=1,column=0,columnspan=6,sticky='w',padx=20,pady=(0,12))
        titles=['类型','CP','PERFECT','GREAT','GOOD','MISS'];colors=[MUTED,'#AB7C25','#AB7C25','#C0658A','#3E907C',MUTED]
        for col,(title,color) in enumerate(zip(titles,colors)):
            judgement.grid_columnconfigure(col,weight=0 if col==0 else 1);label(judgement,title,10,True,color).grid(row=2,column=col,padx=5,pady=6)
        for row,note in enumerate(NOTES,3):
            label(judgement,note.upper(),12,True,color=MUTED,width=65).grid(row=row,column=0,padx=(14,4),pady=5)
            for col,j in enumerate(JUDGES,1):
                v=tk.StringVar(value='');self.judges[(note,j)]=v;v.trace_add('write',self.schedule_validation)
                e=ctk.CTkEntry(judgement,textvariable=v,width=70,height=34,justify='center',font=font(13),border_color=LINE,fg_color='#FBFCFF',corner_radius=6);e.grid(row=row,column=col,sticky='ew',padx=5,pady=5)
        self.sum_labels=[]
        label(judgement,'总计',11,True).grid(row=8,column=0,pady=(10,18))
        for col in range(1,6):
            l=label(judgement,'0',13,True,BLUE);l.grid(row=8,column=col,pady=(10,18));self.sum_labels.append(l)
        extra=card(form);extra.grid(row=4,column=0,sticky='ew',pady=(0,14));self.material_label=label(extra,'结算截图：未附加（可选，本地留存，不上传图片）',11,color=MUTED);self.material_label.pack(anchor='w',padx=20,pady=(17,8));button(extra,'附上结算截图',self.attach_material,width=145).pack(anchor='w',padx=20,pady=(0,12));self.material=''
        self.confirm=tk.BooleanVar(value=False);self.confirm.trace_add('write',self.schedule_validation);ctk.CTkCheckBox(extra,text='我已核对曲名、难度及成绩材料；本次数据由本人提供。',variable=self.confirm,font=font(11),text_color=INK,checkbox_width=19,checkbox_height=19,fg_color=BLUE).pack(anchor='w',padx=20,pady=(0,20))
        buttons=ctk.CTkFrame(form,fg_color='transparent');buttons.grid(row=5,column=0,sticky='ew',pady=(0,14));button(buttons,'保存整轮草稿',self.save_draft,width=125).pack(side='left',padx=(0,8));button(buttons,'导入 JSON',self.import_draft,width=105).pack(side='left',padx=4);button(buttons,'导出 JSON',self.export_draft,width=105).pack(side='left',padx=4);button(buttons,'清空本首',self.clear,width=90).pack(side='right')
        right=ctk.CTkScrollableFrame(page,width=283,fg_color='transparent',corner_radius=0);right.grid(row=0,column=1,sticky='ns');self.summary_scroll=right
        summary=card(right);summary.pack(fill='x');label(summary,'待补录成绩',12,True,color=MUTED).pack(anchor='w',padx=20,pady=(20,8));self.summary_song=label(summary,'尚未选择曲目',17,True,wraplength=266,justify='left');self.summary_song.pack(anchor='w',padx=20)
        self.summary_diff=label(summary,'—',11,color=MUTED);self.summary_diff.pack(anchor='w',padx=20,pady=(5,13));self.summary_ach=label(summary,'— %',34,True,BLUE);self.summary_ach.pack(anchor='w',padx=20,pady=(0,15))
        self.summary_badges=label(summary,'连击：待录完 · 同步：无',12,True,BLUE,wraplength=266,justify='left');self.summary_badges.pack(anchor='w',padx=20,pady=(0,10))
        self.metric_rating=label(summary,'定数 — · 单曲 Rating —',12,True,BLUE);self.metric_rating.pack(anchor='w',padx=20,pady=4)
        self.metric_notes=label(summary,'物量   0 / —',12);self.metric_notes.pack(anchor='w',padx=20,pady=4);self.metric_dx=label(summary,'DX 校验   —',12);self.metric_dx.pack(anchor='w',padx=20,pady=4)
        label(summary,'整轮结构',11,True,color=MUTED).pack(anchor='w',padx=20,pady=(18,5));self.pace_label=label(summary,'3 轨 · 450 秒',12,True);self.pace_label.pack(anchor='w',padx=20);self.queue_status=label(summary,'',10,color=MUTED,justify='left',wraplength=265);self.queue_status.pack(anchor='w',padx=20,pady=(6,20))
        validation=card(right);validation.pack(fill='x',pady=14);self.valid_title=label(validation,'●  等待录入',13,True,color=AMBER);self.valid_title.pack(anchor='w',padx=18,pady=(16,6));self.errors=label(validation,'请先从曲库选择谱面。',11,color=MUTED,wraplength=265,justify='left');self.errors.pack(anchor='w',padx=18,pady=(0,17))
        self.preview_button=button(right,'生成本地预览  →',self.preview,primary=True);self.preview_button.pack(fill='x',pady=(0,8));label(right,'预览不联网、不消耗登录码。\n到扫码步骤才请求真实登录。',10,color=MUTED,justify='left').pack(anchor='w',pady=12)
        self.phase_label=label(right,'当前：本地编辑',12,True,color=BLUE,wraplength=280,justify='left');self.phase_label.pack(anchor='w',pady=(14,4));self.progress=ctk.CTkProgressBar(right,height=5,fg_color=LINE,progress_color=BLUE);self.progress.pack(fill='x',pady=8);self.progress.set(0)
        self.task_status=label(right,'没有正在运行的任务。',11,color=MUTED,wraplength=280,justify='left');self.task_status.pack(anchor='w');self.cancel_button=button(right,'取消准备（写入前）',self.cancel);self.cancel_button.pack(fill='x',pady=14);self.cancel_button.configure(state='disabled')
    def schedule_validation(self,*_):
        if self._refresh_pending:self.after_cancel(self._refresh_pending)
        self._refresh_pending=self.after(120,self.update_validation)
    def payload(self):
        return dict(title=self.current.get('title','') if self.current else '',packet_music_id=self.current['music_id'] if self.current else 0,difficulty_index=self.current_level,**{k:v.get().strip() for k,v in self.fields.items()},per_note_type_judges={n:{k:self.judges[(n,k)].get().strip() for k in JUDGES} for n in NOTES},sync_status=sync_code(self.sync_choice.get()),player_num=int(self.player_count.get()),confirmed=self.confirm.get(),material=self.material)
    def sync_changed(self,value,reset=True):
        code=sync_code(value)
        if code:
            self.sync_detail_frame.grid()
            if reset and self.player_count.get()=='1':self.player_count.set('2')
        else:
            self.sync_detail_frame.grid_remove()
            if reset:
                self.player_count.set('1');self.fields['max_sync'].set('');self.fields['total_sync'].set('')
        self.schedule_validation()
    def round_payload(self):
        self.slots[self.active_slot]=copy.deepcopy(self.payload());count=track_count(self.round_mode.get())
        return dict(format='SDGBScoreDesk.round/2',mode=self.round_mode.get(),title=' / '.join(p.get('title') or '未填写' for p in self.slots[:count]),tracks=copy.deepcopy(self.slots[:count]))
    def switch_slot(self,name):
        target=int(name[1])-1
        if target==self.active_slot:return
        self.slots[self.active_slot]=copy.deepcopy(self.payload());self.active_slot=target;self._apply_track(self.slots[target]);self.slot_selector.set(name)
    def change_mode(self,name):
        self.slots[self.active_slot]=copy.deepcopy(self.payload());self.round_mode.set(mode_from_label(name))
        if self.active_slot>=track_count(self.round_mode.get()):self.active_slot=0;self._apply_track(self.slots[0])
        self.slot_selector.configure(values=slot_labels(self.round_mode.get()));self.slot_selector.set('第%d首'%(self.active_slot+1))
        self.round_hint.configure(text=round_hint(self.round_mode.get()));self.schedule_validation()
    def update_validation(self):
        self._refresh_pending=None;errors,m=self.service.validate(self.payload());self.rank_label.configure(text=m['rank']);self.summary_song.configure(text=self.current['title'] if self.current else '尚未选择曲目');self.summary_diff.configure(text='%s  ·  ID %s'%(DIFFICULTIES[self.current_level],self.current['music_id']) if self.current else '请选择谱面')
        if self.current and chart_kind(self.current)=='宴':self.summary_diff.configure(text='宴谱（仅浏览） · ID '+str(self.current['music_id']))
        self.summary_ach.configure(text=(format(m['achievement'],'.4f')+' %') if m['achievement'] is not None else '— %');self.metric_notes.configure(text='物量   %s / %s'%(m['notes'],m['expected_notes'] or '—'),text_color=GREEN if m['notes'] and m['notes']==m['expected_notes'] else INK);self.metric_dx.configure(text='DX 判定推算   %s'%m['dx'])
        const_text=('%.1f'%m['constant']) if m.get('constant') is not None else '—'
        rate_text=str(m['rating']) if m.get('rating') is not None else '—'
        self.metric_rating.configure(text='定数 %s · 单曲 Rating %s'%(const_text,rate_text),text_color=BLUE if m.get('rating') is not None else MUTED)
        combo_text=COMBO_LABELS.get(m['combo_status'],'待录完判定');self.combo_badge_label.configure(text=combo_text);self.summary_badges.configure(text='连击：%s · 同步：%s'%(combo_text,SYNC_LABELS.get(m['sync_status'],'待核对')))
        for l,v in zip(self.sum_labels,m['judges']):l.configure(text=str(v))
        p=self.round_payload();statuses=[];round_errors=[]
        for i,track in enumerate(p['tracks'],1):
            track=normalize_numeric_inputs(track)
            issues,metrics=self.service.validate(track);statuses.append('%d  %s · %s · %s/%s'%(i,track.get('title') or '未选曲','待核对' if issues else '已校验',COMBO_LABELS.get(metrics['combo_status'],'—'),SYNC_LABELS.get(metrics['sync_status'],'—')))
            if issues:round_errors.append('第%d首：%s'%(i,issues[0]))
        count=len(p['tracks'])
        try:
            timing=self.service.timing_for(p['tracks'])
            self.pace_label.configure(text=('自适应 · %d 秒（音频总和＋60）' if timing['timing']['mode']=='adaptive' else '自定义 · %d 秒（整轮）')%timing['round_seconds'])
        except (ValueError,OSError) as e:self.pace_label.configure(text='自适应 · 待选完曲目');round_errors.append(str(e))
        self.queue_status.configure(text='\n'.join(statuses)+'\n\n账号整轮次数 +1；保留更高最佳')
        self.valid_title.configure(text='●  整轮可以预览' if not round_errors else '●  整轮还有待核对',text_color=GREEN if not round_errors else AMBER);self.errors.configure(text='\n'.join('· '+x for x in (errors[:2]+round_errors[:3])) if round_errors else '所有曲目物量、判定与DX通过。\n扫码后再次核对真实官服差分。');self.preview_button.configure(state='normal' if not round_errors and not self.service.busy else 'disabled')
    def select_song(self,row,level=None):
        self.current=row;levels=[DIFFICULTIES[x['level']] for x in row.get('levels',[]) if 0<=x['level']<5];self.difficulty.configure(values=levels)
        picked=level if level is not None else (2 if any(x['level']==2 for x in row['levels']) else row['levels'][0]['level']);self.current_level=picked;self.difficulty.set(DIFFICULTIES[picked]);self.song_title.configure(text=row['title']);meta=next(x for x in row['levels'] if x['level']==picked)
        const=self.service.chart_constant(meta);const_seg=('  ·  定数 %.1f'%const) if const is not None else ''
        self.song_info.configure(text='%s谱  ·  官服 ID %s  ·  动画 ID %s%s  ·  物量 %s'%('DX' if row['music_id']>=10000 else 'STD',row['music_id'],row.get('movie_id','—'),const_seg,meta['maxNotes']));self.schedule_validation()
        if chart_kind(row)=='宴':self.difficulty.configure(values=['宴谱（仅浏览）']);self.difficulty.set('宴谱（仅浏览）');self.song_info.configure(text='宴谱 · ID %s · 物量 %s；已收录浏览，尚未适配其成绩上传结构'%(row['music_id'],meta['maxNotes']))
    def select_difficulty(self,name):
        if self.current and chart_kind(self.current)!='宴':self.select_song(self.current,DIFFICULTIES.index(name));self.confirm.set(False)
    def song_dialog(self):
        win=ctk.CTkToplevel(self);win.title('选择曲目 · 本地曲库');win.geometry('880x580');win.transient(self);win.grab_set();win.configure(fg_color=BG);win.grid_columnconfigure(0,weight=1);win.grid_rowconfigure(2,weight=1)
        label(win,'搜索曲目',23,True).grid(row=0,column=0,sticky='w',padx=24,pady=(24,10));query=tk.StringVar();entry=ctk.CTkEntry(win,textvariable=query,height=43,font=font(14),placeholder_text='曲名、曲目 ID、动画 ID 或艺术家');entry.grid(row=1,column=0,sticky='ew',padx=24,pady=8)
        box,t=tree(win,{'id':'官服 ID','title':'曲名','artist':'艺术家'},[90,350,260]);box.grid(row=2,column=0,sticky='nsew',padx=24,pady=12)
        self.song_picker_tree=t
        def refresh(*_):
            t.delete(*t.get_children())
            for row in self.service.search(query.get()):t.insert('', 'end',iid=str(row['music_id']),values=(row['music_id'],row['title'],row.get('artist','')))
        def pick(*_):
            if t.selection():self.select_song(self.service.by_id[int(t.selection()[0])]);win.destroy()
        query.trace_add('write',refresh);t.bind('<Double-1>',pick);t.bind('<Return>',pick);button(win,'选择这首曲目',pick,primary=True).grid(row=3,column=0,sticky='e',padx=24,pady=(0,22));refresh();entry.focus_set()
    def _library(self):
        page=self._new_page('library');page.grid_columnconfigure(0,weight=1);page.grid_rowconfigure(2,weight=1)
        top=card(page);top.grid(row=0,column=0,sticky='ew',pady=(0,15));label(top,'%s 首本地曲目'%len(self.service.catalog),23,True).pack(anchor='w',padx=22,pady=(20,4));label(top,'只读本机目录，不从互联网抓取或猜测谱面 ID。',12,color=MUTED).pack(anchor='w',padx=22,pady=(0,20))
        query=tk.StringVar();ctk.CTkEntry(page,textvariable=query,height=43,font=font(14),placeholder_text='搜索曲名 / ID / 艺术家').grid(row=1,column=0,sticky='ew',pady=(0,15));box,t=tree(page,{'id':'官服 ID','title':'曲名','artist':'艺术家','type':'谱面'},[95,420,310,130]);box.grid(row=2,column=0,sticky='nsew')
        self.library_tree=t
        def refresh(*_):
            t.delete(*t.get_children())
            for row in self.service.search(query.get()):t.insert('','end',iid=str(row['music_id']),values=(row['music_id'],row['title'],row.get('artist',''),chart_kind(row)+('（仅浏览）' if chart_kind(row)=='宴' else '')))
        def pick(*_):
            if t.selection():self.select_song(self.service.by_id[int(t.selection()[0])]);self.show_page('work')
        query.trace_add('write',refresh);t.bind('<Double-1>',pick);button(page,'选中曲目 → 去成绩工作台',pick,primary=True).grid(row=3,column=0,sticky='e',pady=16);refresh()
    def _history(self):
        page=self._new_page('history');page.grid_columnconfigure(0,weight=1);page.grid_rowconfigure(1,weight=1)
        bar=ctk.CTkFrame(page,fg_color='transparent');bar.grid(row=0,column=0,sticky='ew',pady=(0,15));button(bar,'刷新记录',self.refresh_history,width=110).pack(side='left');button(bar,'导出脱敏回执',self.export_report,width=140).pack(side='right');button(bar,'删除选中草稿',self.delete_selected_draft,width=130).pack(side='right',padx=(10,0));button(bar,'加载选中草稿',self.load_selected_draft,width=140).pack(side='right',padx=10)
        self.history_tabs=ctk.CTkTabview(page,fg_color=WHITE,corner_radius=12,segmented_button_selected_color=BLUE);self.history_tabs.grid(row=1,column=0,sticky='nsew');h=self.history_tabs.add('提交记录');d=self.history_tabs.add('本地草稿')
        box,self.history_tree=tree(h,{'time':'时间','title':'曲目','ach':'达成率','state':'结果'},[190,340,120,250]);box.pack(fill='both',expand=True);self.history_tree.bind('<<TreeviewSelect>>',self.history_detail)
        box,self.draft_tree=tree(d,{'time':'保存时间','title':'曲目 / 草稿名'},[220,600]);box.pack(fill='both',expand=True);self.draft_tree.bind('<Double-1>',lambda _:self.load_selected_draft())
        self.detail=ctk.CTkTextbox(page,height=190,corner_radius=10,fg_color=WHITE,text_color=MUTED,font=('Consolas',11));self.detail.grid(row=2,column=0,sticky='ew',pady=(16,0));self.detail.insert('1.0','选择一条记录查看脱敏回执。资料未完整核验不会再被混写成成绩失败。');self.detail.configure(state='disabled');self.history_rows={};self.draft_rows={}
    def refresh_history(self):
        if not hasattr(self,'history_tree'):return
        self.history_tree.delete(*self.history_tree.get_children());self.history_rows={}
        for row in self.service.store.history():
            self.history_rows[row['id']]=row;r=row['result'];state='成绩已成功 / 资料未知' if r.get('score_upload_succeeded') and not r.get('full_readback_verified') else ('完整核验通过' if r.get('score_upload_succeeded') else row['state']);self.history_tree.insert('','end',iid=row['id'],values=(row['created'],row['title'],row['achievement']+'%',state))
        self.draft_tree.delete(*self.draft_tree.get_children());self.draft_rows={}
        for row in self.service.store.drafts():self.draft_rows[row['id']]=row;self.draft_tree.insert('','end',iid=row['id'],values=(row['updated'],row['title']))
    def history_detail(self,*_):
        ids=self.history_tree.selection()
        if not ids:return
        report=self.service.exported_report(self.history_rows[ids[0]]);self.detail.configure(state='normal');self.detail.delete('1.0','end');self.detail.insert('1.0',json.dumps(report,ensure_ascii=False,indent=2));self.detail.configure(state='disabled')
    def export_report(self):
        ids=self.history_tree.selection()
        if not ids:self.toast('请先选择一条提交记录。');return
        path=filedialog.asksaveasfilename(parent=self,title='导出脱敏回执',defaultextension='.json',initialfile='SDGB-脱敏回执.json',filetypes=[('JSON','*.json')])
        if path:rt.atomic_json(path,self.service.exported_report(self.history_rows[ids[0]]));self.toast('已导出脱敏回执；未包含登录凭据。')
    def load_selected_draft(self):
        ids=self.draft_tree.selection()
        if ids:self.apply_payload(self.draft_rows[ids[0]]['payload']);self.draft_id=ids[0];self.show_page('work')
    def delete_selected_draft(self):
        ids=self.draft_tree.selection()
        if not ids:self.toast('请先在“本地草稿”页签选择一条草稿。');return
        row=self.draft_rows[ids[0]]
        if not messagebox.askyesno('删除草稿','确定删除本地草稿“%s”？\n不会影响已提交的历史记录。'%row['title'],parent=self,default='no'):return
        if self.service.store.delete_draft(ids[0]):
            if self.draft_id==ids[0]:self.draft_id=None
            self.refresh_history();self.toast('已删除选中的本地草稿。')
    def _settings(self):
        page=self._new_page('settings');scroll=ctk.CTkScrollableFrame(page,fg_color='transparent');scroll.pack(fill='both',expand=True);self.settings_scroll=scroll
        device=card(scroll);device.pack(fill='x',pady=(0,15));label(device,'DIY 机台配置',18,True).pack(anchor='w',padx=24,pady=(20,8));label(device,'本地机台名可自定义。Keychip仍需正常官服认证，不会绕过联网限制。',11,color=MUTED).pack(anchor='w',padx=24,pady=(0,10))
        self.machine_select=ctk.CTkOptionMenu(device,values=[''],command=lambda value:self.choose_profile('machine',value),font=font(12),fg_color=BLUE);self.machine_select.pack(fill='x',padx=24,pady=6)
        self.machine_fields={}
        for key,title in [('name','本地机台名'),('keychip','机台序号 / Keychip'),('expected_store','预期官服店名（可留空，不等于本地名）'),('province','省份备注')]:
            label(device,title,11,color=MUTED).pack(anchor='w',padx=24,pady=(6,3));v=tk.StringVar();self.machine_fields[key]=v;ctk.CTkEntry(device,textvariable=v,height=36,font=font(12)).pack(fill='x',padx=24,pady=(0,4))
        actions=ctk.CTkFrame(device,fg_color='transparent');actions.pack(fill='x',padx=24,pady=(10,20));button(actions,'保存当前机台',lambda:self.save_profile('machine'),primary=True,width=140).pack(side='left');button(actions,'另存为新机台',lambda:self.save_profile('machine',True),width=145).pack(side='left',padx=10)
        account=card(scroll);account.pack(fill='x',pady=(0,15));label(account,'账号名称与扫码绑定',18,True).pack(anchor='w',padx=24,pady=(20,8));label(account,'账号名是本地备注，不修改官方昵称。新账号首次正常登录后绑定身份，之后扫码不匹配就停止。',11,color=MUTED,wraplength=760,justify='left').pack(anchor='w',padx=24,pady=(0,10))
        self.account_select=ctk.CTkOptionMenu(account,values=[''],command=lambda value:self.choose_profile('account',value),font=font(12),fg_color=BLUE);self.account_select.pack(fill='x',padx=24,pady=6);self.account_name=tk.StringVar();ctk.CTkEntry(account,textvariable=self.account_name,height=38,font=font(13)).pack(fill='x',padx=24,pady=7)
        self.binding_label=label(account,'',12,color=MUTED);self.binding_label.pack(anchor='w',padx=24,pady=6)
        actions=ctk.CTkFrame(account,fg_color='transparent');actions.pack(fill='x',padx=24,pady=(8,20));button(actions,'保存账号备注',lambda:self.save_profile('account'),primary=True,width=140).pack(side='left');button(actions,'添加为新账号',lambda:self.save_profile('account',True),width=145).pack(side='left',padx=10)
        pace=card(scroll);pace.pack(fill='x',pady=(0,15));self.pace_card=pace;label(pace,'等待时间',18,True).pack(anchor='w',padx=24,pady=(20,10));self.pace=tk.StringVar(value=self.service.config.get('wait_mode','adaptive'))
        self.adaptive_wait_radio=ctk.CTkRadioButton(pace,text='自适应：本轮各曲目音频时长总和＋60秒',variable=self.pace,value='adaptive',font=font(12),text_color=INK,fg_color=BLUE);self.adaptive_wait_radio.pack(anchor='w',padx=24,pady=8)
        self.custom_wait_radio=ctk.CTkRadioButton(pace,text='自定义：本轮总等待时间（1～600秒）',variable=self.pace,value='custom',font=font(12),text_color=INK,fg_color=BLUE);self.custom_wait_radio.pack(anchor='w',padx=24,pady=8)
        custom=ctk.CTkFrame(pace,fg_color='transparent');custom.pack(fill='x',padx=55,pady=(0,8));self.custom_wait=tk.StringVar(value=str(self.service.config.get('round_seconds',300)))
        self.custom_wait_entry=ctk.CTkEntry(custom,textvariable=self.custom_wait,width=140,height=38,font=font(14),placeholder_text='整数秒');self.custom_wait_entry.pack(side='left');label(custom,'秒',12,color=MUTED).pack(side='left',padx=10)
        self.custom_wait_menu=ctk.CTkOptionMenu(custom,values=['%d秒'%s for s in ROUND_WAIT_SECONDS],command=lambda v:self.custom_wait.set(v.removesuffix('秒')),font=font(13),fg_color=BLUE,height=38,width=180);self.custom_wait_menu.set('快捷选择（30秒一档）');self.custom_wait_menu.pack(side='left',padx=8)
        self.custom_wait.trace_add('write',lambda *_:self.pace.set('custom'))
        label(pace,'支持手动输入1～600整数秒；快捷档位30～600秒。\n从登录成功起算，读取资料和确认时间也计入；整轮总时长不会因取整缩短。',11,color=MUTED,justify='left',wraplength=760).pack(anchor='w',padx=55,pady=(0,8))
        button(pace,'保存等待设置',self.save_settings,width=150).pack(anchor='w',padx=24,pady=(10,20))
        paths=card(scroll);paths.pack(fill='x',pady=(0,15));label(paths,'游戏资源（首次使用必须配置）',18,True).pack(anchor='w',padx=24,pady=(20,8))
        self.game_path_label=label(paths,self.service.config['game_package'] or '未配置：公开包不包含游戏资源或本机路径',12,color=MUTED,justify='left',wraplength=720);self.game_path_label.pack(anchor='w',padx=24,pady=10)
        button(paths,'选择自己的游戏Package目录',self.choose_game_package,width=260,primary=True).pack(anchor='w',padx=24,pady=(0,10))
        label(paths,'本软件数据\n'+str(rt.DATA),12,color=MUTED,justify='left',wraplength=720).pack(anchor='w',padx=24,pady=10)
        action=ctk.CTkFrame(paths,fg_color='transparent');action.pack(fill='x',padx=24,pady=(0,18));button(action,'本地自检（不联网）',self.selfcheck,width=180).pack(side='left');button(action,'打开数据目录',lambda:os.startfile(rt.DATA),width=150).pack(side='left',padx=10);button(action,'检查官服联网',self.check_connection,width=145).pack(side='left')
        self.check_text=ctk.CTkTextbox(scroll,height=190,fg_color=WHITE,font=font(12),corner_radius=10);self.check_text.pack(fill='x');self.check_text.insert('1.0','点击本地自检，只检查文件和配置，不请求官服。');self.check_text.configure(state='disabled')
        self.refresh_profiles()
    def refresh_connectivity(self):
        if self.demo:
            self.mode_chip.configure(text='  演示模式 · 禁止联网  ',text_color=BLUE,fg_color='#E8EDFF');return
        if self.service.busy:
            self.mode_chip.configure(text='  任务进行中  ',text_color=AMBER,fg_color='#FDF3E3');return
        status=self.service.connectivity_status()
        if status['ok']:
            mins=max(1,(status['remaining_seconds']+59)//60)
            store=status['store_name'][:10] if status['store_name'] else ''
            suffix=(' · '+store) if store else ''
            self.mode_chip.configure(text='  机台已连通 · 剩 %d 分钟%s  '%(mins,suffix),text_color=GREEN,fg_color='#E7F7F2')
        else:
            self.mode_chip.configure(text='  本地模式 · 尚未联网  ',text_color=BLUE,fg_color='#E8EDFF')
    def _connectivity_tick(self):
        try:self.refresh_connectivity()
        except Exception:pass
        self.after(15000,self._connectivity_tick)
    def refresh_identity(self):
        try:
            s=self.service.profiles.selected();self.identity_label.configure(text=s['account']['name']+'  '+s['account_mask']+'\n'+s['machine']['name'])
        except Exception:self.identity_label.configure(text='全新安装\n未配置机台 / 账号')
        self.refresh_connectivity()
    def refresh_profiles(self):
        r=self.service.profiles;r.reload();self.profile_maps={}
        for kind,widget in [('machine',self.machine_select),('account',self.account_select)]:
            mapping={x['name']+'  ['+x['id'][:8]+']':x['id'] for x in r.data[kind+'s']};self.profile_maps[kind]=mapping;widget.configure(values=list(mapping) or ['尚未添加']);widget.set(next((k for k,v in mapping.items() if v==r.data['active_'+kind]),'尚未添加'))
        for key,var in self.machine_fields.items():var.set(r.active_machine().get(key,''))
        self.account_name.set(r.active_account().get('name',''));binding=r.binding();mask='…'+str(binding['user_id'])[-4:] if binding else '未绑定';self.binding_label.configure(text='身份：'+mask+(' / 官方昵称：'+str(binding.get('official_name','未记录')) if binding else '；添加账号备注后，首次扫码正常登录时绑定'))
        self.refresh_identity()
    def choose_profile(self,kind,value):
        try:
            if self.service.busy:raise ValueError('任务期间不能切换机台或账号')
            self.service.profiles.activate(kind,self.profile_maps[kind][value]);self.refresh_profiles()
        except Exception as e:self.refresh_profiles();self.toast(str(e),error=True)
    def save_profile(self,kind,new=False):
        try:
            if self.service.busy:raise ValueError('任务期间不能修改配置')
            r=self.service.profiles
            if kind=='machine':r.save_machine(**{k:v.get().strip() for k,v in self.machine_fields.items()},profile_id=None if new else r.active_machine().get('id'))
            else:r.save_account(self.account_name.get(),None if new else r.active_account().get('id'))
            self.refresh_profiles();self.toast('已保存本地配置。机台变更后会重新核对联网；账号备注不修改官方昵称。')
        except Exception as e:self.toast(str(e),error=True)
    def save_settings(self):
        try:
            mode=self.pace.get();value=self.custom_wait.get().strip()
            if mode=='custom' and not value.isdigit():raise ValueError('自定义等待请输入1～600的整数秒')
            self.service.save_settings(mode,round_seconds=int(value) if mode=='custom' else None);self.update_validation();self.toast('等待设置已保存，仅影响之后的新任务。')
        except Exception as e:self.toast(str(e),error=True)
    def selfcheck(self):
        rows=self.service.selfcheck();text='\n\n'.join(('通过  ' if r['ok'] else '缺失  ')+r['name']+'\n'+r['path'] for r in rows);self.check_text.configure(state='normal');self.check_text.delete('1.0','end');self.check_text.insert('1.0',text);self.check_text.configure(state='disabled')
    def check_connection(self):
        if self.demo:self.toast('演示模式不会联网。');return
        if self.service.busy:self.toast('请先等待当前任务结束。');return
        try:
            self.service.profiles.selected()
            if not self.service.config.get('game_package'):raise ValueError('请先选择自己的游戏Package目录')
        except Exception as e:self.toast(str(e),error=True);return
        self.service.busy=True
        def work():
            try:
                c=self.service.round_backend().ready_context(self.service.notify);self.service.emit('connection','所选机台正常联网通过：'+str(c.place_name)+'；没有登录玩家或上传成绩。')
            except Exception as e:self.service.emit('connection','联网检查失败：'+str(e))
            finally:self.service.busy=False
        threading.Thread(target=work,daemon=False).start();self.toast('正在执行机台与GameSetting检查，不使用登录码。')
    def _help(self):
        page=self._new_page('help');self.help_view=ctk.CTkTextbox(page,fg_color=WHITE,corner_radius=12,font=font(14),text_color=INK,wrap='word');self.help_view.pack(fill='both',expand=True)
        self.help_render_info=render_markdown(self.help_view,(rt.HOME/'docs/详细使用说明.md').read_text(encoding='utf8'))
    def attach_material(self):
        path=filedialog.askopenfilename(parent=self,title='选择成绩结算截图（不是登录码）',filetypes=[('图片','*.png *.jpg *.jpeg *.webp')])
        if path:self.material=path;self.material_label.configure(text='结算截图：'+Path(path).name)
    def recognize_image(self):
        if self.service.busy:self.toast('任务进行中，请先等待或取消准备。');return
        from image_import import ScoreImageDialog
        ScoreImageDialog(self)
    def apply_payload(self,p):
        if isinstance(p,dict) and isinstance(p.get('tracks'),list):
            if len(p['tracks'])!=track_count(p.get('mode')):raise ValueError('整轮草稿的模式/首数不匹配')
            self.slots=copy.deepcopy(p['tracks'])+[{} for _ in range(MAX_TRACKS-len(p['tracks']))];self.active_slot=0;self.round_mode.set(p['mode']);self.mode_selector.set(mode_label(p['mode']));self.slot_selector.configure(values=slot_labels(p['mode']));self.slot_selector.set('第1首');self._apply_track(self.slots[0]);self.round_hint.configure(text=round_hint(p['mode']))
        else:self._apply_track(p)
    def _apply_track(self,p):
        row=self.service.by_id.get(int(p.get('packet_music_id') or 0))
        if row:self.select_song(row,int(p.get('difficulty_index',2)))
        else:self.current=None;self.current_level=2;self.song_title.configure(text='选择需要补录的曲目');self.song_info.configure(text='支持曲名 / 曲目ID / 动画ID搜索。');self.difficulty.configure(values=list(DIFFICULTIES));self.difficulty.set('EXPERT')
        for k,v in self.fields.items():v.set(str(p.get(k,'')))
        for (n,k),v in self.judges.items():v.set(str(p.get('per_note_type_judges',{}).get(n,{}).get(k,'')))
        code=sync_code(p.get('sync_status',0));self.sync_choice.set(SYNC_LABELS[code]);self.player_count.set(str(p.get('player_num',2 if code else 1)));self.sync_changed(self.sync_choice.get(),reset=False)
        self.confirm.set(bool(p.get('confirmed',False)));self.material=p.get('material','');self.material_label.configure(text='结算截图：'+(Path(self.material).name if self.material else '未附加（可选，本地留存）'));self.schedule_validation()
    def load_example(self):
        self.toast('公开包不附带任何玩家的历史样例。')
    def choose_game_package(self):
        if self.service.busy:self.toast('任务期间不能修改游戏资源目录。');return
        path=filedialog.askdirectory(parent=self,title='选择自己的游戏Package目录')
        if not path:return
        try:
            self.game_path_label.configure(text=self.service.save_game_package(path));self.update_validation();self.toast('资源路径已保存。仅读取你选择的目录，不会启动游戏或自动联网。')
        except Exception as e:self.toast(str(e),error=True)
    def clear(self):
        if self.service.busy:self.toast('任务进行中，请先等待或取消准备。');return
        self.current=None;self.current_level=2;self.draft_id=None;self.song_title.configure(text='选择需要补录的曲目');self.song_info.configure(text='支持曲名 / 曲目ID / 动画ID搜索。');self.apply_payload({})
    def save_draft(self):self.draft_id=self.service.store.save_draft(self.round_payload(),self.draft_id);self.toast('整轮草稿已保存，包含每首独立数据和单首/三曲/四首模式。')
    def import_draft(self):
        path=filedialog.askopenfilename(parent=self,title='导入成绩草稿',filetypes=[('JSON','*.json')])
        if path:
            try:
                data=json.loads(Path(path).read_text(encoding='utf-8-sig'));self.apply_payload(data.get('payload',data));self.toast('已导入。提交前仍会完整校验。')
            except Exception as e:self.toast('导入失败：'+str(e),error=True)
    def export_draft(self):
        path=filedialog.asksaveasfilename(parent=self,title='导出成绩草稿',defaultextension='.json',initialfile='成绩草稿.json',filetypes=[('JSON','*.json')])
        if path:rt.atomic_json(path,dict(format='SDGBScoreDesk.draft/2',payload=self.round_payload()));self.toast('整轮草稿已导出，不包含登录凭据。')
    def preview(self):
        if self.service.busy:return
        try:p=self.round_payload();summary=self.service.local_round_preview(p)
        except Exception as e:self.toast(str(e),error=True);return
        self.pending_payload=p;win=ctk.CTkToplevel(self);win.title('本地整轮预览 · 尚未联网');win.geometry('740x650');win.transient(self);win.grab_set();win.configure(fg_color=BG)
        c=card(win);c.pack(fill='both',expand=True,padx=22,pady=22);label(c,mode_label(p['mode'])+'整轮预览',24,True).pack(anchor='w',padx=25,pady=(22,8))
        j=summary['job'];lines=['机台：'+j['machine']['name'],'账号：'+j['account']['name']+' '+j['account_mask'],'']
        for i,track in enumerate(p['tracks'],1):
            _,m=self.service.validate(track);rate_seg=(' · Rating %s'%m['rating']) if m.get('rating') is not None else ''
            lines.append('%d. %s / %s / ID%s\n    %s%% · DX%s%s · %s / %s'%(i,track['title'],DIFFICULTIES[track['difficulty_index']],track['packet_music_id'],track['achievement'],track['dx_score'],rate_seg,COMBO_LABELS.get(m['combo_status'],'无'),SYNC_LABELS[m['sync_status']]))
        if (summary.get('timing') or {}).get('mode')=='adaptive':
            lines+=['','自适应音频时长：',*['  %s：%.3f秒'%(d['title'],d['seconds']) for d in summary['timing']['durations']],'合计 %.3f 秒＋60秒，向上取整为%d秒'%(summary['timing']['music_seconds'],summary['round_seconds'])]
        else:lines+=['','自定义整轮等待%d秒（从登录成功起算）'%summary['round_seconds']]
        lines+=['材料已核对本地Music.xml、MA2物量及SHA256。','',*summary['warnings']]
        text=ctk.CTkTextbox(c,height=365,fg_color='#F7F9FD',font=font(12),wrap='word');text.pack(fill='both',expand=True,padx=25,pady=12);text.insert('1.0','\n'.join(lines));text.configure(state='disabled')
        previous=summary['previous_attempts']
        if previous['count'] or previous['historical_confirmed_success']:
            label(c,'此前有提交记录，仍可继续；本次按最新官服基线重新预览。\n若之前已生效，再提交会继续增加次数；最终确认时会再次列明。',11,True,AMBER,wraplength=630,justify='left').pack(anchor='w',padx=25,pady=6)
        button(c,'下一步：扫码并核对官服差分',lambda:(win.destroy(),self.login_dialog(p)),primary=True,width=300).pack(anchor='w',padx=25,pady=18)
    def login_dialog(self,payload):
        if self.demo:self.toast('演示模式禁止联网和登录。');return
        win=ctk.CTkToplevel(self);win.title('玩家本人授权 · 登录码仅在本机使用');win.geometry('690x485');win.transient(self);win.grab_set();win.configure(fg_color=BG)
        selected=self.service.profiles.selected();label(win,'现在再准备新鲜二维码',23,True).pack(anchor='w',padx=27,pady=(25,8));label(win,'所选账号：'+selected['account']['name']+' '+selected['account_mask']+'\n先读取真实身份与基线，再弹出一次最终确认；不踢其他会话。',12,color=MUTED,justify='left').pack(anchor='w',padx=27,pady=(0,15));qr=tk.StringVar();entry=ctk.CTkEntry(win,textvariable=qr,show='•',height=44,font=font(13));entry.pack(fill='x',padx=27)
        def image():
            path=filedialog.askopenfilename(parent=win,title='选择新鲜登录二维码图片',filetypes=[('图片','*.png *.jpg *.jpeg *.bmp')])
            if path:
                try:qr.set(self.service.decode_qr(path))
                except Exception as e:messagebox.showerror('未读码',str(e),parent=win)
        button(win,'从本机二维码图片读取',image,width=210).pack(anchor='w',padx=27,pady=10)
        label(win,'二维码10分钟有效，不延长或改写时间戳。\n原扫码网关为HTTP，存在传输保密限制；成绩API验证TLS。',12,color=AMBER,justify='left').pack(anchor='w',padx=27,pady=10)
        consent=tk.BooleanVar();ctk.CTkCheckBox(win,text='本人授权本次登录、资料读取及再次确认后的本轮生成补录。',variable=consent,font=font(11),text_color=INK).pack(anchor='w',padx=27,pady=10)
        def start():
            if not consent.get():messagebox.showwarning('需要本人授权','请本人勾选授权。',parent=win);return
            secret=qr.get().strip();qr.set('')
            try:self.service.start_round(payload,secret,True);win.destroy();self.cancel_button.configure(state='normal');self.mode_chip.configure(text='  任务进行中  ');self.update_validation()
            except Exception as e:messagebox.showerror('未启动',str(e),parent=win)
        button(win,'正常登录，读取差分（暂不提交）',start,primary=True,width=310).pack(anchor='w',padx=27,pady=15);entry.focus_set()
    def review(self,s):
        win=ctk.CTkToplevel(self);self.review_window=win;win.title('最终差分确认 · 确认后仅提交一次');win.geometry('760x650');win.transient(self);win.grab_set();win.configure(fg_color=BG)
        label(win,'请核对整轮官服差分',23,True).pack(anchor='w',padx=27,pady=(25,6));label(win,s['account_alias']+' '+s['user_mask']+' / 官方昵称：'+str(s.get('official_name','')),13,color=MUTED).pack(anchor='w',padx=27,pady=(0,10))
        lines=['机台：'+s['machine_alias']+' / 官服门店：'+str(s['official_store']),'模式：'+{1:'单首',3:'标准三曲',4:'四首'}[len(s['tracks'])],'']
        previous=s.get('previous_attempts',{})
        if previous.get('count') or previous.get('historical_confirmed_success'):
            lines+=['【手动重试确认】此前同账号/同成绩/同模式有%d条提交记录。'%previous.get('count',0),*['  %s · %s秒/轨'%(r['state'],r.get('track_seconds','未知')) for r in previous.get('recent',[])]]
            if previous.get('historical_confirmed_success'):lines.append('历史中包含已确认成功的成绩。')
            lines+=['本次是新一次提交；若此前已生效，会继续增加次数。','点下方“确认”即同意本次重试，不额外弹重复确认框。','']
        for track in s['tracks']:
            lines.append('第%d首：%s / %s / ID%s / %.4f%% / DX%s / %s · %s'%(track['track'],track['title'],DIFFICULTIES[track['level']],track['music_id'],track['achievement']/10000,track['play_dx'],COMBO_LABELS.get(track.get('combo_status',0),'未知'),SYNC_LABELS.get(track.get('sync_status',0),'未知')))
            if track.get('sync_status'):lines.append('  同步信息：%s人，最大同步%s / 总数%s；手动输入，非联机采集。'%(track['player_num'],track['max_sync'],track['total_sync']))
        lines.append('\n以下为合并后的每张谱面旧值 → 新值：')
        for c in s['changes']:
            lines.append(music_change_line(c))
        for material in s.get('score_material_reviews',[]):
            lines+=['【分项提示】第%d首 %s：未自动重分；请核对材料。'%(material['track'],material['title']),'；'.join('%s 填写%d/谱面%d'%(n.upper(),material['entered'][n],material['expected'][n]) for n in NOTES if material['entered'][n]!=material['expected'][n])]
        pace_text=('自适应：音频总和%.3f秒＋60秒，整轮%d秒。'%(s['timing']['music_seconds'],s['round_seconds'])) if (s.get('timing') or {}).get('mode')=='adaptive' else '自定义：整轮%d秒；逐轨间隔%s。'%(s['round_seconds'],s['track_intervals'])
        lines+=['','账号整轮次数 %s → %s；Rating %s → %s'%(s['before_account_count'],s['after_account_count'],s['before_rating'],s['after_rating']),'角色使用次数整轮+1；不增加物品/积分奖励。','机台运行字段为生成值，非物理机台实测计数：'+str(s['simulated_machine_meter']),pace_text,'','这是一轮生成记录，不是本机实际重打。只提交一次，逐首回读；未核验字段不冒充成功。']
        text=ctk.CTkTextbox(win,height=355,fg_color=WHITE,font=font(12),wrap='word');text.pack(fill='both',expand=True,padx=27,pady=10);text.insert('1.0','\n'.join(lines));text.configure(state='disabled')
        label(win,'写入前可取消；写入开始后请等待回执与正常退出。',12,color=AMBER).pack(anchor='w',padx=27,pady=10)
        def decision(value):self.service.decide_review(value);self.review_window=None;win.destroy()
        buttons=ctk.CTkFrame(win,fg_color='transparent');buttons.pack(fill='x',padx=27,pady=8);button(buttons,'取消，不提交',lambda:decision(False),width=150).pack(side='left');button(buttons,'确认，仅提交这一次',lambda:decision(True),primary=True,width=220).pack(side='right');win.protocol('WM_DELETE_WINDOW',lambda:decision(False))
    def cancel(self):
        try:self.service.cancel();self.task_status.configure(text='已请求取消，等待本工具正常退出……')
        except Exception as e:self.toast(str(e),error=True)
    def poll(self):
        try:
            while True:
                kind,value=self.service.events.get_nowait()
                if kind=='progress':self.task_status.configure(text=value)
                elif kind=='phase':
                    mapping={'login':('正常认证 / 读取基线',.12),'wait':('本轮计时准备',.5),'upload':('正在写入 · 请勿关闭',.8),'verify':('正常退出 / 逐首回查',.92)};title,number=mapping.get(value,('等待最终确认',.3));self.phase_label.configure(text='当前：'+title);self.progress.set(number)
                    if value=='upload':self.cancel_button.configure(state='disabled')
                elif kind=='review':self.review(value);self.phase_label.configure(text='当前：等待你确认差分');self.progress.set(.3)
                elif kind=='connection':self.toast(value);self.refresh_connectivity()
                elif kind=='profiles':self.refresh_profiles()
                elif kind=='result':
                    if self.review_window:
                        try:self.review_window.destroy()
                        except tk.TclError:pass
                        self.review_window=None
                    msg=self.service.backend().result_message(value);self.task_status.configure(text=msg);self.phase_label.configure(text='当前：'+('成绩已成功' if value.get('score_upload_succeeded') else '任务已结束'));self.progress.set(1);self.cancel_button.configure(state='disabled');self.refresh_connectivity();self.refresh_history();self.update_validation();self.toast(msg,error=not value.get('score_upload_succeeded') and not value.get('target_already_satisfied'))
        except queue.Empty:pass
        self.after(100,self.poll)
    def toast(self,message,error=False):
        win=ctk.CTkToplevel(self);win.title('提示' if not error else '需要处理');win.geometry('620x230');win.transient(self);win.configure(fg_color=BG);label(win,'需要核对' if error else '提示',20,True,RED if error else BLUE).pack(anchor='w',padx=25,pady=(20,8));label(win,str(message),12,color=INK,wraplength=565,justify='left').pack(anchor='w',padx=25,pady=(0,10));button(win,'知道了',win.destroy,primary=True,width=100).pack(anchor='e',padx=25,pady=8)
    def close(self):
        account_busy=bool(getattr(getattr(self,'account_page',None),'controller',None) and self.account_page.controller.busy)
        if self.service.busy or account_busy:
            if self.service.writing or (account_busy and (self.account_page.controller.writing or self.account_page.controller.committed)):
                messagebox.showinfo('等待回执','写入已开始，请等待回执、回读、正常退出和结果返回；不要强行关闭。',parent=self)
            elif messagebox.askyesno('任务进行中','请求取消当前准备并正常退出？\n请等待任务结束后再关闭。',parent=self,default='no'):
                if self.service.busy:self.cancel()
                if account_busy:
                    try:self.account_page.controller.cancel()
                    except Exception as e:messagebox.showinfo('请稍候',str(e),parent=self)
        else:self.destroy()

