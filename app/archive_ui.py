"""Native archive workspace: account-scoped overview, records and local tools."""
import json,queue,threading,time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone,timedelta
from pathlib import Path
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
import customtkinter as ctk
import runtime as rt
from archive_service import ArchiveService,DATASET_LABELS
from local_archive_backend.local_actions import TICKETS
from local_archive_backend.cached_records import ITEM_NAMES

BG='#F3F6FB';WHITE='#FFFFFF';INK='#172840';MUTED='#73839B';BLUE='#4565F5';LINE='#E4EAF3';TEAL='#15977C';AMBER='#AD7929'
LEVELS=('BASIC','ADVANCED','EXPERT','MASTER','Re:MASTER')
COMBO={0:'—',1:'FC',2:'FC+',3:'AP',4:'AP+'};SYNC={0:'—',1:'FS',2:'FS+',3:'FS DX',4:'FS DX+',5:'SYNC'}
ORIGINS={'local':'本地新建','legacy':'旧工具数据库','snapshot':'JSON快照'}
FIELD_NAMES={'username':'玩家名','playerRating':'当前Rating','highestRating':'最高Rating','playCount':'游玩次数','currentPlayCount':'当前游玩次数','classRank':'阶级','courseRank':'段位','musicId':'曲目ID','level':'难度','achievement':'达成率（万分比）','deluxscoreMax':'最高DX分','comboStatus':'连击徽章','syncStatus':'同步徽章','scoreRank':'成绩评级','mapId':'地图ID','distance':'前进距离','isClear':'已完成条件','isComplete':'已全部完成','characterId':'角色ID','awakening':'觉醒次数','point':'点数','useCount':'使用次数','courseId':'段位ID','bestAchievement':'最佳达成率','bestDeluxscore':'最佳DX分','bonusId':'奖励ID','isCurrent':'当前活动','isValid':'有效','itemId':'物品ID','itemKind':'物品类型','stock':'数量','updateTime':'更新时间'}
SORTS={'music':['achievement','musicId','deluxscoreMax','playCount','level'],'maps':['mapId','distance','isComplete','isClear'],'items':['itemId','itemKind','stock','isValid'],'characters':['characterId','level','point','awakening','useCount'],'courses':['courseId','bestAchievement','bestDeluxscore','playCount','lastPlayDate'],'login-bonuses':['bonusId','point','isCurrent','isComplete'],'options':[],'profile':[]}
FIELD_NAMES.update(lastPlayDate='最近游玩时间')
FILTERS={'music':[('diff','谱面难度'),('comboStatus','连击徽章'),('syncStatus','同步徽章'),('scoreRank','成绩评级'),('minAchievement','最低达成率 %')],
         'maps':[('state','地图状态')],
         'items':[('itemKind','物品类型'),('isValid','有效状态'),('owned','是否持有')],
         'characters':[('minLevel','最低角色等级'),('inTeam','是否在队伍中')],
         'courses':[('isLastClear','最近是否通过')],
         'login-bonuses':[('isCurrent','是否当前活动'),('isComplete','是否已完成')],'options':[],'profile':[]}
FILTER_CHOICES={
    'diff':{'不限':'',**{v:str(k) for k,v in enumerate(LEVELS)}},
    'comboStatus':{'不限':'',**{('无' if k==0 else v):str(k) for k,v in COMBO.items()}},
    'syncStatus':{'不限':'',**{('无' if k==0 else v):str(k) for k,v in SYNC.items()}},
    'scoreRank':{'不限':'',**{v:str(k) for k,v in enumerate(('D','C','B','BB','BBB','A','AA','AAA','S','S+','SS','SS+','SSS','SSS+'))}},
    'state':{'不限':'','未解锁':'locked','进行中':'active','已达成通关条件':'clear','已全部完成':'complete'},
    'itemKind':{'不限':'',**{v:str(k) for k,v in ITEM_NAMES.items()}},
    **{k:{'不限':'','是':'1','否':'0'} for k in ('isValid','owned','inTeam','isLastClear','isCurrent','isComplete')},
}


def font(size=12,bold=False):return ('Microsoft YaHei UI',size,'bold' if bold else 'normal')
def text(parent,value='',size=12,bold=False,color=INK,**kw):return ctk.CTkLabel(parent,text=value,font=font(size,bold),text_color=color,**kw)
def button(parent,value,command,primary=False,**kw):return ctk.CTkButton(parent,text=value,command=command,height=36,font=font(12,True),fg_color=BLUE if primary else '#EAF0FA',hover_color='#3856DA' if primary else '#DBE4F3',text_color=WHITE if primary else INK,corner_radius=8,**kw)
def card(parent):return ctk.CTkFrame(parent,fg_color=WHITE,corner_radius=12,border_width=1,border_color=LINE)
def stamp(value):
    try:return datetime.fromtimestamp(int(value),timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M') if value else '—'
    except (ValueError,TypeError,OverflowError,OSError):return '—'
def display(value):
    if value is None:return '—'
    if isinstance(value,bool):return '是' if value else '否'
    return json.dumps(value,ensure_ascii=False) if isinstance(value,(dict,list)) else str(value)
def grid_table(parent,columns,widths,height=9):
    frame=tk.Frame(parent,bg=WHITE);frame.grid_rowconfigure(0,weight=1);frame.grid_columnconfigure(0,weight=1)
    view=ttk.Treeview(frame,columns=list(columns),show='headings',height=height,selectmode='browse',style='Archive.Treeview')
    for (key,title),width in zip(columns.items(),widths):view.heading(key,text=title);view.column(key,width=width,minwidth=55,stretch=True,anchor='w')
    sy=ttk.Scrollbar(frame,orient='vertical',command=view.yview);sx=ttk.Scrollbar(frame,orient='horizontal',command=view.xview)
    view.configure(yscrollcommand=sy.set,xscrollcommand=sx.set);view.grid(row=0,column=0,sticky='nsew');sy.grid(row=0,column=1,sticky='ns');sx.grid(row=1,column=0,sticky='ew')
    view.tag_configure('alternate',background='#F7F9FE');return frame,view


class ArchivePage(ctk.CTkFrame):
    def __init__(self,parent,owner):
        super().__init__(parent,fg_color='transparent');self.owner=owner;self.profile_id=None;self.profiles=[];self.options={};self.version=0;self.dataset='music';self.page=1;self.pages=1;self.filters={};self.rows={};self._closed=False;self.writing=False;self._debounce=None
        self.core=ArchiveService(rt.DATA/'archive/archive.sqlite3',owner.service.catalog)
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='local-archive');self.mail=queue.Queue();self.write_controls=[]
        self.grid_columnconfigure(0,weight=1);self.grid_rowconfigure(2,weight=1)
        style=ttk.Style(self);style.configure('Archive.Treeview',rowheight=39,font=font(11),borderwidth=0,background=WHITE,fieldbackground=WHITE,foreground=INK);style.configure('Archive.Treeview.Heading',font=font(10,True),padding=(8,9),background='#EFF3FA',foreground=MUTED);style.map('Archive.Treeview',background=[('selected','#E6EDFF')],foreground=[('selected',BLUE)])
        head=card(self);head.grid(row=0,column=0,sticky='ew',pady=(0,12));head.grid_columnconfigure(0,weight=1)
        info=ctk.CTkFrame(head,fg_color='transparent');info.grid(row=0,column=0,sticky='ew',padx=20,pady=(13,6));text(info,'LOCAL ARCHIVE',10,True,BLUE).pack(side='left');text(info,'仅本机数据库 · 不向游戏/官服发票或解锁',10,color=TEAL).pack(side='right')
        tools=ctk.CTkFrame(head,fg_color='transparent');tools.grid(row=1,column=0,sticky='ew',padx=20,pady=5);tools.grid_columnconfigure(0,weight=1)
        self.selector=ctk.CTkOptionMenu(tools,values=['暂无本地存档'],command=self.choose,font=font(13),height=38,width=235,fg_color='#EEF2FD',button_color=BLUE,text_color=INK);self.selector.grid(row=0,column=0,sticky='ew',padx=(0,8));self.write_controls.append(self.selector)
        for col,(name,fn) in enumerate([('新建',self.new_profile),('改名',self.rename_profile),('导入',self.import_dialog),('重同步',self.refresh_source),('导出',self.export)],1):
            b=button(tools,name,fn,width=74);b.grid(row=0,column=col,padx=3);self.write_controls.append(b)
        self.subtitle=text(head,'独立存档空间，不影响成绩工作台和原工具数据库。',10,color=MUTED,anchor='w');self.subtitle.grid(row=2,column=0,sticky='ew',padx=20,pady=(2,12))
        self.tabs=ctk.CTkSegmentedButton(self,values=['存档总览','资料浏览','本地工具'],command=self.change_tab,font=font(12,True),height=36,selected_color=BLUE,unselected_color='#E6ECF5',text_color=INK);self.tabs.grid(row=1,column=0,sticky='ew',pady=(0,12));self.tabs.set('存档总览')
        self.body=ctk.CTkFrame(self,fg_color='transparent');self.body.grid(row=2,column=0,sticky='nsew');self.body.grid_columnconfigure(0,weight=1);self.body.grid_rowconfigure(0,weight=1)
        self.views={};self._overview();self._browse();self._tools();self._empty()
        footer=ctk.CTkFrame(self,fg_color='transparent');footer.grid(row=3,column=0,sticky='ew',pady=(8,0));footer.grid_columnconfigure(0,weight=1)
        self.status=text(footer,'正在读取本地档案……',10,color=MUTED,wraplength=830,justify='left',anchor='w');self.status.grid(row=0,column=0,sticky='w')
        self.progress=ctk.CTkProgressBar(footer,width=110,height=4,progress_color=BLUE);self.progress.grid(row=0,column=1,padx=(8,3));self.progress.set(0)
        self.timer=self.after(60,self._poll);self._reload_profiles()
        self._stacked=None;self.bind('<Configure>',self.layout_cards)

    def _view(self,name,scroll=False):
        p=ctk.CTkScrollableFrame(self.body,fg_color='transparent') if scroll else ctk.CTkFrame(self.body,fg_color='transparent')
        p.grid(row=0,column=0,sticky='nsew');p.grid_columnconfigure(0,weight=1);self.views[name]=p;return p

    def _show_view(self,name):
        # CTkScrollableFrame is an inner frame: tkraise() alone does not raise
        # its enclosing scroll canvas. Map only the selected page instead.
        for view in self.views.values():view.grid_remove()
        self.views[name].grid(row=0,column=0,sticky='nsew');self._current_view=name

    def _empty(self):
        p=self._view('empty');c=card(p);c.grid(row=0,column=0,sticky='ew',pady=(25,0));text(c,'你的本地存档空间',25,True).pack(pady=(45,10));text(c,'把分散的玩家资料、票券与解锁记录，放进一个清晰的工作区。',13,color=MUTED,wraplength=650).pack(padx=25,pady=8)
        text(c,'可以只读导入旧工具数据库，也可以创建一份空白档案。\n不会自动导入演示玩家，也不会改动原库。',12,color=MUTED,justify='center').pack(padx=25,pady=(5,24));button(c,'导入已有存档',self.import_dialog,True,width=190).pack(pady=(0,12));button(c,'新建空白档案',self.new_profile,width=190).pack(pady=(0,45))

    def _overview(self):
        p=self._view('存档总览',True);self.overview_scroll=p
        metrics=ctk.CTkFrame(p,fg_color='transparent');metrics.grid(row=0,column=0,sticky='ew',pady=(0,12));metrics.grid_columnconfigure((0,1,2,3),weight=1);self.metrics={}
        for col,(key,title,color) in enumerate([('rating','Rating',BLUE),('music','谱面记录',INK),('tickets','有效票券',TEAL),('unlocks','本地解锁',AMBER)]):
            c=card(metrics);c.grid(row=0,column=col,sticky='nsew',padx=(0,9) if col<3 else 0);text(c,title,11,color=MUTED).pack(anchor='w',padx=16,pady=(14,2));v=text(c,'—',29,True,color);v.pack(anchor='w',padx=16,pady=(0,15));self.metrics[key]=v
        detail=card(p);detail.grid(row=1,column=0,sticky='ew',pady=(0,12));text(detail,'存档构成',16,True).grid(row=0,column=0,columnspan=4,sticky='w',padx=20,pady=(15,12));self.count_labels={}
        for i,(key,title) in enumerate(DATASET_LABELS.items()):
            r,c=divmod(i,4);detail.grid_columnconfigure(c,weight=1);box=ctk.CTkFrame(detail,fg_color='#F7F9FD',corner_radius=8);box.grid(row=r+1,column=c,sticky='ew',padx=8,pady=6);text(box,title,11,color=MUTED).pack(anchor='w',padx=12,pady=(8,1));v=text(box,'—',18,True);v.pack(anchor='w',padx=12,pady=(0,8));self.count_labels[key]=v
        text(detail,'',4).grid(row=3,column=0)
        bottom=card(p);bottom.grid(row=2,column=0,sticky='ew');text(bottom,'最近本地操作',16,True).pack(anchor='w',padx=20,pady=(17,8));self.activity=text(bottom,'尚无操作记录。',12,color=MUTED,justify='left',wraplength=840,anchor='w');self.activity.pack(fill='x',padx=20,pady=(0,18));self.pending_label=text(bottom,'',11,color=AMBER,anchor='w');self.pending_label.pack(fill='x',padx=20,pady=(0,5));self.retry_button=button(bottom,'重试上次未确认的本地操作',self.retry_pending,width=240);self.retry_button.pack(anchor='w',padx=20,pady=(0,17));self.retry_button.configure(state='disabled');self.write_controls.append(self.retry_button)

    def _browse(self):
        p=self._view('资料浏览');p.grid_rowconfigure(2,weight=1)
        bar=card(p);bar.grid(row=0,column=0,sticky='ew',pady=(0,10));bar.grid_columnconfigure(1,weight=1)
        self.dataset_choice=ctk.CTkOptionMenu(bar,values=list(DATASET_LABELS.values()),command=self.change_dataset,font=font(12),width=130);self.dataset_choice.grid(row=0,column=0,padx=12,pady=12)
        self.search_var=tk.StringVar();self.search_entry=ctk.CTkEntry(bar,textvariable=self.search_var,placeholder_text='搜索名称 / 编号',height=36,font=font(12));self.search_entry.grid(row=0,column=1,sticky='ew',pady=12);self.search_var.trace_add('write',self.search_changed)
        button(bar,'筛选',self.filter_dialog,width=65).grid(row=0,column=2,padx=(8,4));button(bar,'详情',self.record_detail,width=65).grid(row=0,column=3,padx=(0,12))
        order=ctk.CTkFrame(p,fg_color='transparent');order.grid(row=1,column=0,sticky='ew',pady=(0,8));text(order,'排序',10,color=MUTED).pack(side='left',padx=(2,7));self.sort_menu=ctk.CTkOptionMenu(order,values=[FIELD_NAMES.get(k,k) for k in SORTS['music']],command=lambda _:self.reset_page(),font=font(10),height=29,width=145);self.sort_menu.pack(side='left');self.sort_menu.set(FIELD_NAMES['achievement'])
        self.direction=ctk.CTkOptionMenu(order,values=['从高到低','从低到高'],command=lambda _:self.reset_page(),font=font(10),height=29,width=105);self.direction.pack(side='left',padx=6);self.size=ctk.CTkOptionMenu(order,values=['20','50','100'],command=lambda _:self.reset_page(),font=font(10),height=29,width=70);self.size.pack(side='left');self.filter_label=text(order,'无附加筛选',10,color=MUTED);self.filter_label.pack(side='right')
        self.table_box,self.table=grid_table(p,{'name':'名称','detail':'内容'},[300,420],10);self.table_box.grid(row=2,column=0,sticky='nsew');self.table.bind('<Double-1>',lambda _:self.record_detail())
        foot=ctk.CTkFrame(p,fg_color='transparent');foot.grid(row=3,column=0,sticky='ew',pady=8);self.page_label=text(foot,'尚无记录',11,color=MUTED);self.page_label.pack(side='left');self.next_button=button(foot,'下一页',lambda:self.turn(1),width=85);self.next_button.pack(side='right');self.prev_button=button(foot,'上一页',lambda:self.turn(-1),width=85);self.prev_button.pack(side='right',padx=7)

    def _tools(self):
        p=self._view('本地工具',True);self.tools_scroll=p
        forms=ctk.CTkFrame(p,fg_color='transparent');forms.grid(row=0,column=0,sticky='ew',pady=(0,12));forms.grid_columnconfigure((0,1),weight=1);self.tool_forms=forms
        tickets=card(forms);tickets.grid(row=0,column=0,sticky='nsew',padx=(0,10));text(tickets,'发放本地票券',17,True).pack(anchor='w',padx=18,pady=(17,3));text(tickets,'保存批次、有效期和操作回执',10,color=MUTED).pack(anchor='w',padx=18,pady=(0,12))
        self.ticket_map={f'{name} · #{key}':key for key,name in TICKETS.items()};self.ticket_menu=ctk.CTkOptionMenu(tickets,values=list(self.ticket_map),font=font(11),height=35,dynamic_resizing=False,width=260);self.ticket_menu.pack(fill='x',padx=18,pady=5)
        grid=ctk.CTkFrame(tickets,fg_color='transparent');grid.pack(fill='x',padx=18,pady=8);grid.grid_columnconfigure((0,1),weight=1)
        self.quantity=tk.StringVar(value='1');self.days=tk.StringVar(value='90')
        for col,(label_,variable) in enumerate([('数量 · 1～99',self.quantity),('有效天数 · 1～365',self.days)]):
            text(grid,label_,10,color=MUTED).grid(row=0,column=col,sticky='w');ctk.CTkEntry(grid,textvariable=variable,height=35,font=font(13)).grid(row=1,column=col,sticky='ew',padx=(0,7) if col==0 else 0,pady=5)
        b=button(tickets,'确认发放到本机档案',self.grant,True);b.pack(fill='x',padx=18,pady=(12,18));self.write_controls.append(b)
        songs=card(forms);songs.grid(row=0,column=1,sticky='nsew');text(songs,'保存本地解锁',17,True).pack(anchor='w',padx=18,pady=(17,3));text(songs,'不生成谱面、成绩或游戏游玩记录',10,color=MUTED).pack(anchor='w',padx=18,pady=(0,12))
        picker=ctk.CTkFrame(songs,fg_color='transparent');picker.pack(fill='x',padx=18,pady=5);self.unlock_id=tk.StringVar();ctk.CTkEntry(picker,textvariable=self.unlock_id,placeholder_text='歌曲资源ID',height=35,font=font(12)).pack(side='left',fill='x',expand=True);button(picker,'选曲',self.song_picker,width=62).pack(side='right',padx=(7,0))
        self.unlock_title=text(songs,'可从现有曲库选择，也可填写编号',10,color=MUTED,wraplength=330,justify='left');self.unlock_title.pack(anchor='w',padx=18,pady=(2,6));self.unlock_id.trace_add('write',self.update_unlock_title)
        options=ctk.CTkFrame(songs,fg_color='transparent');options.pack(fill='x',padx=18,pady=7);text(options,'含基础权限',11,color=TEAL).pack(side='left');self.unlock_master=tk.BooleanVar(value=True);self.remaster=tk.BooleanVar(value=False)
        for title,var in [('MASTER',self.unlock_master),('Re:MASTER',self.remaster)]:ctk.CTkCheckBox(options,text=title,variable=var,font=font(10),width=94,checkbox_width=17,checkbox_height=17).pack(side='left',padx=(8,0))
        b=button(songs,'确认保存本地解锁',self.unlock,True);b.pack(fill='x',padx=18,pady=(12,18));self.write_controls.append(b)
        self.ticket_card=tickets;self.song_card=songs
        inventory=card(p);inventory.grid(row=1,column=0,sticky='ew');bar=ctk.CTkFrame(inventory,fg_color='transparent');bar.pack(fill='x',padx=16,pady=13)
        self.tool_tabs=ctk.CTkSegmentedButton(bar,values=['票券库存','解锁记录','操作历史'],command=lambda _:self.refresh(),font=font(11),selected_color=BLUE);self.tool_tabs.pack(side='left');self.tool_tabs.set('票券库存');self.include_expired=tk.BooleanVar(value=True);ctk.CTkCheckBox(bar,text='含已过期',variable=self.include_expired,command=self.refresh,font=font(10),checkbox_width=17,checkbox_height=17,width=95).pack(side='right')
        box,self.tools_table=grid_table(inventory,{'name':'名称','stock':'库存','date':'到期/记录时间','state':'状态'},[250,80,170,130],7);box.pack(fill='both',expand=True,padx=16,pady=(0,8));self.tools_table.bind('<Double-1>',lambda _:self.tool_detail());self.inventory_label=text(inventory,'',10,color=MUTED,anchor='w');self.inventory_label.pack(fill='x',padx=18,pady=(0,14));self.tool_rows={}

    def _run(self,label_,fn,done,write=False,generation=None):
        if self._closed:return
        if write and self.writing:return
        if write:self.writing=True;self._controls(False)
        self.status.configure(text=label_,text_color=MUTED);self.progress.start()
        def worker():
            try:self.mail.put((done,fn(),None,write,generation))
            except Exception as error:self.mail.put((done,None,str(error),write,generation))
        self.pool.submit(worker)

    def _poll(self):
        if self._closed:return
        try:
            while True:
                done,value,error,write,generation=self.mail.get_nowait()
                if write:self.writing=False;self._controls(True)
                self.progress.stop();self.progress.set(0)
                if generation is not None and generation!=self.version:continue
                if error:self.status.configure(text=error,text_color='#C54B62')
                else:
                    try:done(value);self.status.configure(text='本地数据已就绪 · 没有发送游戏写入请求',text_color=MUTED)
                    except Exception as exc:self.status.configure(text='显示失败：'+str(exc),text_color='#C54B62')
        except queue.Empty:pass
        self.timer=self.after(60,self._poll)

    def _controls(self,enabled):
        for control in self.write_controls:control.configure(state='normal' if enabled else 'disabled')

    def _reload_profiles(self,select=None):
        def loaded(rows):
            self.profiles=rows;self.options={f'{p["alias"]} · #{p["id"]}':p['id'] for p in rows};self.selector.configure(values=list(self.options) or ['暂无本地存档'])
            if not rows:self.profile_id=None;self.selector.set('暂无本地存档');self._show_view('empty');return
            ids={p['id'] for p in rows};self.profile_id=select if select in ids else self.profile_id if self.profile_id in ids else rows[0]['id']
            self.selector.set(next(name for name,value in self.options.items() if value==self.profile_id));self.refresh()
        self._run('读取档案列表……',self.core.profiles,loaded)

    def choose(self,value):
        if self.writing:return
        self.profile_id=self.options.get(value);self.page=1;self.refresh()

    def change_tab(self,value):self.refresh()
    def change_dataset(self,value):
        self.dataset=next(k for k,v in DATASET_LABELS.items() if v==value);self.page=1;sorts=[FIELD_NAMES.get(k,k) for k in SORTS[self.dataset]];self.sort_menu.configure(values=sorts or ['默认'],state='normal' if sorts else 'disabled');self.sort_menu.set(sorts[0] if sorts else '默认');self.search_var.set('');self.refresh()
    def reset_page(self):self.page=1;self.refresh()
    def search_changed(self,*_):
        if self._debounce:self.after_cancel(self._debounce)
        self._debounce=self.after(250,self.reset_page)
    def turn(self,delta):self.page=max(1,min(self.pages,self.page+delta));self.refresh()

    def refresh(self):
        if self._closed:return
        self.version+=1;version=self.version;uid=self.profile_id
        if uid is None:self._show_view('empty');return
        selected=next((p for p in self.profiles if p['id']==uid),{})
        self.subtitle.configure(text='%s · %s · 最近导入 %s'%(selected.get('alias','本地档案'),ORIGINS.get(selected.get('origin'),'本地数据'),stamp(selected.get('updatedAt'))))
        tab=self.tabs.get();self._show_view(tab)
        if tab=='存档总览':self._run('整理存档总览……',lambda:self.core.overview(uid),self.render_overview,generation=version)
        elif tab=='资料浏览':
            dataset=self.dataset;params=dict(self.filters.get(dataset,{}),q=self.search_var.get(),page=self.page,pageSize=int(self.size.get()))
            if SORTS[dataset]:params.update(sort=next(k for k in SORTS[dataset] if FIELD_NAMES.get(k,k)==self.sort_menu.get()),direction='desc' if self.direction.get()=='从高到低' else 'asc')
            self._run('读取'+DATASET_LABELS[dataset]+'……',lambda:self.core.records(uid,dataset,params),self.render_records,generation=version)
        else:
            include=self.include_expired.get();self._run('读取本地库存和历史……',lambda:(self.core.state(uid,include),self.core.overview(uid)),lambda data:(self.render_tools(data[0]),self.render_overview(data[1])),generation=version)

    def render_overview(self,data):
        for key,value in [('rating',data['rating']),('music',data['counts']['music']),('tickets',data['activeStock']),('unlocks',data['unlockedSongs'])]:self.metrics[key].configure(text=display(value))
        for key,view in self.count_labels.items():view.configure(text=str(data['counts'][key]))
        lines=[]
        for row in data['history']:
            payload=row['payload'];title='发放票券 #%s × %s'%(payload.get('ticketId'),payload.get('quantity')) if row['action']=='grant_ticket' else '保存歌曲 #%s 解锁'%payload.get('musicId')
            lines.append(stamp(row['createdAt'])+'   '+title)
        self.activity.configure(text='\n'.join(lines) or '尚无本地操作记录。导入存档或进行一次本地操作后，会在这里显示。')
        self.pending=data['pending'];self.pending_label.configure(text='有%d笔未确认的本地操作，可沿用原编号重试，避免重复入账。'%len(self.pending) if self.pending else '')
        self.retry_button.configure(state='normal' if self.pending and not self.writing else 'disabled')

    def render_records(self,data):
        dataset=self.dataset;self.table.delete(*self.table.get_children());self.rows={};items=data.get('items',[])
        if 'record' in data:
            columns={'key':'资料项','value':'当前存档值'};widths=[200,600]
            items=[dict(field=k,value=v) for k,v in data['record'].items()];values=lambda row:[FIELD_NAMES.get(row['field'],row['field']),display(row['value'])]
        elif dataset=='music':
            columns={'name':'曲目','level':'谱面','achievement':'达成率','dx':'DX分','combo':'连击','sync':'同步','count':'次数'};widths=[275,120,115,130,75,85,70]
            values=lambda row:[row['catalog'].get('name') or '#'+str(row['musicId']),('DX' if row['musicId']>=10000 else 'STD')+' / '+(LEVELS[row['level']] if 0<=row['level']<5 else str(row['level'])),'%.4f%%'%(row['achievement']/10000),str(row['deluxscoreMax'])+(' / '+str(row['maxDx']) if row.get('maxDx') else ''),COMBO.get(row['comboStatus'],str(row['comboStatus'])),SYNC.get(row['syncStatus'],str(row['syncStatus'])),row['playCount']]
        else:
            keys={'maps':('mapId','distance','isClear','isComplete'),'items':('itemId','kindName','stock','isValid'),'characters':('characterId','level','awakening','useCount'),'courses':('courseId','bestAchievement','bestDeluxscore','playCount'),'login-bonuses':('bonusId','point','isCurrent','isComplete')}[dataset]
            columns={'name':'名称',**{k:FIELD_NAMES.get(k,'类型' if k=='kindName' else k) for k in keys}};widths=[250,110,130,110,110]
            values=lambda row:[row.get('catalog',{}).get('name') or '#'+str(row.get(keys[0],'—')),*[display(row.get(k)) for k in keys]]
        self.table.configure(columns=list(columns))
        for (key,title),width in zip(columns.items(),widths):self.table.heading(key,text=title);self.table.column(key,width=width,minwidth=55,stretch=True)
        for i,row in enumerate(items):
            iid=str(i);self.rows[iid]=row;self.table.insert('','end',iid=iid,values=values(row),tags=('alternate',) if i%2 else ())
        self.page=data.get('page',1);self.pages=data.get('pages',1);self.page_label.configure(text='共 %s 条 · 第 %s / %s 页 · 双击查看详情'%(data['total'],self.page,self.pages));self.prev_button.configure(state='normal' if self.page>1 else 'disabled');self.next_button.configure(state='normal' if self.page<self.pages else 'disabled');self.filter_label.configure(text='%d项附加筛选'%len(self.filters.get(dataset,{})) if self.filters.get(dataset) else '无附加筛选')

    def render_tools(self,data):
        self.tools_table.delete(*self.tools_table.get_children());self.tool_rows={};kind=self.tool_tabs.get()
        if kind=='票券库存':
            rows=data['tickets']['userChargeList'];values=lambda r:[r['name'],r['stock'],stamp(r['expiresAt']),'已过期' if r['expired'] else '有效']
        elif kind=='解锁记录':rows=data['unlocks'];values=lambda r:[r['name'],'#'+str(r['musicId']),' / '.join(r['kinds']),'仅本地']
        else:rows=data['history'];values=lambda r:['发放票券' if r['action']=='grant_ticket' else '本地解锁',r['operationId'][:8],stamp(r['createdAt']),'已记录']
        for i,row in enumerate(rows):self.tools_table.insert('','end',iid=str(i),values=values(row),tags=('alternate',) if i%2 else ());self.tool_rows[str(i)]=row
        self.inventory_label.configure(text='有效库存 %s 张 · 过期 %s 张 · 解锁 %s 首 · 历史 %s 笔（最近20笔）'%(data['tickets']['activeStock'],data['tickets']['expiredStock'],len(data['unlocks']),data['historyTotal']))

    def layout_cards(self,event=None):
        if event is not None and event.widget not in (self,self._canvas):return
        stacked=self.winfo_width()/self._get_widget_scaling()<850
        if self._stacked==stacked:return
        self._stacked=stacked
        self.ticket_card.grid_configure(row=0,column=0,columnspan=2 if stacked else 1,padx=(0,0) if stacked else (0,10),pady=(0,10) if stacked else 0)
        self.song_card.grid_configure(row=1 if stacked else 0,column=0 if stacked else 1,columnspan=2 if stacked else 1)

    def detail(self,title,data):
        win=ctk.CTkToplevel(self);win.title(title);win.geometry('740x590');win.transient(self);win.configure(fg_color=BG);text(win,title,20,True).pack(anchor='w',padx=22,pady=(20,10));box=ctk.CTkTextbox(win,font=font(12),wrap='word',fg_color=WHITE,text_color=INK);box.pack(fill='both',expand=True,padx=22,pady=(0,20));box.insert('1.0',json.dumps(data,ensure_ascii=False,indent=2));box.configure(state='disabled')
    def record_detail(self):
        selected=self.table.selection()
        if selected:self.detail(DATASET_LABELS[self.dataset]+' · 本地详情',self.rows[selected[0]])
    def tool_detail(self):
        selected=self.tools_table.selection()
        if selected:self.detail('本地记录与回执',self.tool_rows[selected[0]])

    def filter_dialog(self):
        fields=FILTERS[self.dataset]
        if not fields:self.status.configure(text='当前资料页不需要附加筛选');return
        dataset=self.dataset;win=ctk.CTkToplevel(self);win.title('筛选'+DATASET_LABELS[dataset]);win.geometry('570x520');win.transient(self);win.grab_set();win.configure(fg_color=BG);text(win,'筛选'+DATASET_LABELS[dataset],21,True).pack(anchor='w',padx=24,pady=20);variables={}
        for key,title in fields:
            text(win,title,11,color=MUTED).pack(anchor='w',padx=24)
            choices=FILTER_CHOICES.get(key);current=str(self.filters.get(dataset,{}).get(key,''))
            var=tk.StringVar(value=next((label for label,value in choices.items() if value==current),'不限') if choices else current);variables[key]=var
            control=ctk.CTkOptionMenu(win,variable=var,values=list(choices),height=35,font=font(12)) if choices else ctk.CTkEntry(win,textvariable=var,height=35,font=font(12),placeholder_text='留空不限')
            control.pack(fill='x',padx=24,pady=(3,10))
        def apply():
            values={k:FILTER_CHOICES[k].get(v.get(),'') if k in FILTER_CHOICES else v.get().strip() for k,v in variables.items()}
            self.filters[dataset]={k:v for k,v in values.items() if v!=''};self.page=1;win.destroy();self.refresh()
        def clear():self.filters[dataset]={};self.page=1;win.destroy();self.refresh()
        actions=ctk.CTkFrame(win,fg_color='transparent');actions.pack(fill='x',padx=24,pady=15);button(actions,'清除筛选',clear,width=110).pack(side='left');button(actions,'应用筛选',apply,True,width=140).pack(side='right')

    def new_profile(self):
        if self.writing:return
        name=ctk.CTkInputDialog(text='存档名称（与游戏/官方账号昵称无关）',title='新建本地空白档案').get_input()
        if name:self._run('创建本地档案……',lambda:self.core.create_profile(name),lambda p:self._reload_profiles(p['id']),True)

    def rename_profile(self):
        if not self.profile_id or self.writing:return
        name=ctk.CTkInputDialog(text='新的本地存档名称（不会修改游戏昵称）',title='重命名档案').get_input()
        if name:
            uid=self.profile_id;self._run('保存存档名称……',lambda:self.core.rename(uid,name),lambda _:self._reload_profiles(uid),True)

    def import_dialog(self):
        if self.writing:return
        path=filedialog.askopenfilename(parent=self,title='导入旧工具SQLite数据库或ScoreDesk快照',filetypes=[('存档文件','*.db *.sqlite *.sqlite3 *.json'),('所有文件','*.*')])
        if not path:return
        if Path(path).suffix.lower()=='.json':
            if messagebox.askyesno('导入本地快照','仅导入到独立本地档案，不会写入游戏或官服。\n继续导入所选JSON快照？',parent=self):self._run('导入本地快照……',lambda:self.core.import_snapshot(path),lambda p:self._reload_profiles(p['id']),True)
            return
        self._run('只读检查原数据库……',lambda:self.core.preview_legacy(path),self.confirm_import)

    def confirm_import(self,preview):
        win=ctk.CTkToplevel(self);win.title('导入旧工具存档');win.geometry('680x520');win.transient(self);win.grab_set();win.configure(fg_color=BG);text(win,'只读导入 · 原数据库不改动',21,True).pack(anchor='w',padx=24,pady=(22,8));text(win,'选择要迁入的玩家，创建独立本地档案；不导入网页会话或卡片凭据。',11,color=MUTED,wraplength=620).pack(anchor='w',padx=24,pady=(0,15));area=ctk.CTkScrollableFrame(win,fg_color=WHITE);area.pack(fill='both',expand=True,padx=24,pady=6);choices=[]
        for p in preview['players']:
            var=tk.BooleanVar(value=True);choices.append((p['sourceId'],var));ctk.CTkCheckBox(area,text='%s · …%s · %s条谱面记录'%(p['name'],str(p['sourceId'])[-4:],p['counts']['music']),variable=var,font=font(12),checkbox_width=19,checkbox_height=19).pack(anchor='w',padx=12,pady=12)
        def proceed():
            selected=[uid for uid,var in choices if var.get()]
            if not selected:return
            win.destroy();self._run('迁入存档与本地操作历史……',lambda:self.core.import_legacy(preview['path'],selected),lambda rows:self._reload_profiles(rows[0]['id'] if rows else None),True)
        button(win,'确认导入为本地档案',proceed,True).pack(anchor='e',padx=24,pady=20)

    def refresh_source(self):
        if not self.profile_id or self.writing:return
        p=next(x for x in self.profiles if x['id']==self.profile_id)
        if not p['canRefresh']:self.status.configure(text='当前是空白本地档案，没有外部同步来源。可先导入旧库或JSON快照。');return
        if messagebox.askyesno('从来源重新同步','重新读取最初导入的本机文件，更新八类缓存。\n保留本工具的本地票券、解锁和操作历史；不连接游戏服务器。',parent=self):
            uid=self.profile_id;self._run('读取来源并事务更新存档……',lambda:self.core.refresh(uid),lambda _:self._reload_profiles(uid),True)

    def export(self):
        if not self.profile_id or self.writing:return
        path=filedialog.asksaveasfilename(parent=self,title='导出本地存档快照（包含个人资料，请勿公开）',defaultextension='.json',initialfile='本地存档快照.json',filetypes=[('JSON','*.json')])
        if path:
            uid=self.profile_id;self._run('导出本地快照……',lambda:self.core.export_snapshot(uid,path),lambda r:self.detail('存档已导出 · 请勿公开分享',r),True)

    def update_unlock_title(self,*_):
        value=self.unlock_id.get().strip();row=self.owner.service.by_id.get(int(value)) if value.isdigit() else None
        self.unlock_title.configure(text=row['title'] if row else '未匹配曲库编号；只会保存本地权限记录')

    def song_picker(self):
        win=ctk.CTkToplevel(self);win.title('选择本地解锁曲目');win.geometry('740x600');win.transient(self);win.grab_set();win.configure(fg_color=BG);q=tk.StringVar();entry=ctk.CTkEntry(win,textvariable=q,placeholder_text='搜索曲名、资源ID、动画ID或艺术家',height=39,font=font(13));entry.pack(fill='x',padx=20,pady=17)
        frame,view=grid_table(win,{'id':'资源ID','kind':'类型','name':'曲名'},[90,75,470],11);frame.pack(fill='both',expand=True,padx=20,pady=(0,12));mapping={}
        def refresh(*_):
            view.delete(*view.get_children());mapping.clear()
            for row in self.owner.service.search(q.get()):
                key=str(row['music_id']);mapping[key]=row;view.insert('','end',iid=key,values=[key,'宴' if row['music_id']>=100000 else 'DX' if row['music_id']>=10000 else 'STD',row['title']])
        def selected(*_):
            values=view.selection()
            if values:self.unlock_id.set(str(mapping[values[0]]['music_id']));win.destroy()
        q.trace_add('write',refresh);view.bind('<Double-1>',selected);button(win,'选择此曲目',selected,True).pack(anchor='e',padx=20,pady=(0,18));refresh();entry.focus_set()

    def grant(self):
        if not self.profile_id or self.writing:return
        try:
            quantity=int(self.quantity.get());days=int(self.days.get());ticket=self.ticket_map[self.ticket_menu.get()]
            if not 1<=quantity<=99 or not 1<=days<=365:raise ValueError('数量需为1～99，有效期需为1～365天')
        except (ValueError,KeyError) as error:self.status.configure(text=str(error),text_color='#C54B62');return
        if messagebox.askyesno('确认本地发放','仅在当前本地档案发放：\n%s\n数量 %s 张，有效期 %s 天\n\n不会发放到实际游戏或官服。'%(self.ticket_menu.get(),quantity,days),parent=self):
            uid=self.profile_id;self._run('保存票券批次与回执……',lambda:self.core.perform(uid,'grant_ticket',dict(ticketId=ticket,quantity=quantity,validDays=days)),lambda _:self.refresh(),True)

    def unlock(self):
        if not self.profile_id or self.writing:return
        try:
            mid=int(self.unlock_id.get())
            if not 1<=mid<=999999:raise ValueError('歌曲编号需为1～999999')
        except ValueError:self.status.configure(text='请填写有效歌曲资源ID或从曲库选择',text_color='#C54B62');return
        kinds=['music']+(['master'] if self.unlock_master.get() else [])+(['remaster'] if self.remaster.get() else [])
        if messagebox.askyesno('确认本地解锁','为当前本地档案保存歌曲 #%s 的 %s 权限。\n不会修改游戏资源、成绩或官方账号。'%(mid,' / '.join(kinds)),parent=self):
            uid=self.profile_id;self._run('保存本地解锁记录……',lambda:self.core.perform(uid,'unlock_song',dict(musicId=mid,kinds=kinds)),lambda _:self.refresh(),True)

    def retry_pending(self):
        if not self.profile_id or self.writing or not getattr(self,'pending',None):return
        pending=self.pending[0];uid=self.profile_id
        if messagebox.askyesno('重试未确认的本地操作','沿用原操作编号重试，不生成第二笔相同业务。\n操作：%s\n参数：%s'%(pending['action'],display(pending['payload'])),parent=self):self._run('沿用原编号核对本地结果……',lambda:self.core.retry(uid,pending['id']),lambda _:self.refresh(),True)

    def destroy(self):
        if self._closed:return
        self._closed=True
        for key in ('timer','_debounce'):
            value=getattr(self,key,None)
            if value:
                try:self.after_cancel(value)
                except tk.TclError:pass
        if hasattr(self,'pool'):self.pool.submit(self.core.close);self.pool.shutdown(wait=False,cancel_futures=False)
        elif hasattr(self,'core'):self.core.close()
        super().destroy()
