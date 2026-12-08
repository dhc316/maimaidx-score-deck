"""One pointer-local wheel route for forms, rich help, logs, tables and dialogs."""
import tkinter as tk
from tkinter import ttk
import weakref
import customtkinter as ctk

def wheel_units(delta=0,num=None):
    if num in (4,5):return -6 if num==4 else 6
    if not delta:return 0
    magnitude=min(30,max(1,round(abs(delta)*6/120)))
    return -magnitude if delta>0 else magnitude

class ScrollRouter:
    TAG='ScoreDeskFastWheel'
    def __init__(self,root):
        self.root=root;self.seen=weakref.WeakSet();self.targets=weakref.WeakValueDictionary()
        for sequence in ('<MouseWheel>','<Button-4>','<Button-5>'):root.bind_class(self.TAG,sequence,self.on_wheel)
        root.bind_all('<Map>',self.on_map,add='+');self.enroll(root)
    def enroll(self,widget):
        if widget in self.seen:return
        self.seen.add(widget)
        try:
            widget.bindtags((self.TAG,*widget.bindtags()))
            if isinstance(widget,ctk.CTkScrollableFrame):
                self.targets[str(widget)]=widget._parent_canvas;self.targets[str(widget._parent_frame)]=widget._parent_canvas
            for child in widget.winfo_children():self.enroll(child)
        except tk.TclError:pass
    def on_map(self,event):self.enroll(event.widget)
    def candidates(self,widget):
        emitted=set()
        while widget is not None:
            target=widget if isinstance(widget,(tk.Text,ttk.Treeview,tk.Canvas)) else self.targets.get(str(widget))
            if target is not None and str(target) not in emitted:emitted.add(str(target));yield target
            widget=getattr(widget,'master',None)
    def scroll(self,widget,delta=0,num=None,horizontal=False):
        units=wheel_units(delta,num)
        if not units:return False
        axis='x' if horizontal else 'y'
        for target in self.candidates(widget):
            try:
                view=getattr(target,axis+'view');before=view()
                if len(before)!=2 or before[1]-before[0]>=.999999:continue
                if (units<0 and before[0]<=0) or (units>0 and before[1]>=1):continue
                if isinstance(target,tk.Canvas):
                    bounds=target.bbox('all')
                    if not bounds:continue
                    span=max(1,bounds[2 if horizontal else 3]-bounds[0 if horizontal else 1]);view('moveto',max(0,min(1,before[0]+units*32/span)))
                else:getattr(target,axis+'view_scroll')(units,'units')
                if view()!=before:return True
            except (tk.TclError,AttributeError):continue
        return False
    def on_wheel(self,event):
        widget=event.widget
        try:widget=self.root.winfo_containing(event.x_root,event.y_root) or widget
        except (tk.TclError,AttributeError):pass
        self.scroll(widget,getattr(event,'delta',0),getattr(event,'num',None),bool(getattr(event,'state',0)&1))
        # Consume before CTk's bind_all handlers so two panes never both scroll.
        return 'break'
