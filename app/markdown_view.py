"""Small native Tk rich-text renderer; no browser or external Markdown runtime."""
import re
import unicodedata

INLINE=re.compile(r'\*\*(.+?)\*\*|`([^`]+)`|\[([^]]+)\]\(([^)]+)\)')
def inline_parts(value):
    last=0;out=[]
    for m in INLINE.finditer(value):
        if m.start()>last:out.append((value[last:m.start()],None))
        out.append((m.group(1) or m.group(2) or m.group(3),'strong' if m.group(1) else 'code' if m.group(2) else 'link'));last=m.end()
    if last<len(value):out.append((value[last:],None))
    return out
def plain(value):return ''.join(s for s,_ in inline_parts(value))
def display_width(value):return sum(2 if unicodedata.east_asian_width(c) in ('W','F') else 1 for c in value)
def blocks(markdown):
    lines=markdown.splitlines();i=0;out=[]
    while i<len(lines):
        line=lines[i];i+=1
        if line.strip().startswith('```'):
            code=[]
            while i<len(lines) and not lines[i].strip().startswith('```'):code.append(lines[i]);i+=1
            i+=i<len(lines);out.append(('codeblock','\n'.join(code)+'\n'));continue
        if '|' in line and i<len(lines) and all(re.fullmatch(r':?-{3,}:?',c.strip()) for c in lines[i].strip().strip('|').split('|')):
            rows=[[plain(c.strip()) for c in line.strip().strip('|').split('|')]];i+=1
            while i<len(lines) and '|' in lines[i] and lines[i].strip():rows.append([plain(c.strip()) for c in lines[i].strip().strip('|').split('|')]);i+=1
            cols=max(map(len,rows));widths=[max(display_width(r[c]) if c<len(r) else 0 for r in rows) for c in range(cols)]
            for index,row in enumerate(rows):
                cells=[(row[c] if c<len(row) else '')+' '*max(0,widths[c]-display_width(row[c] if c<len(row) else '')) for c in range(cols)]
                out.append(('table_header' if index==0 else 'table',' │ '.join(cells)+'\n'))
            out.append(('paragraph','\n'));continue
        heading=re.match(r'^(#{1,6})\s+(.+)$',line)
        if heading:out.append(('h'+str(min(3,len(heading[1]))),heading[2]+'\n'));continue
        if re.fullmatch(r'\s*[-*_]{3,}\s*',line):out.append(('rule','─'*48+'\n'));continue
        bullet=re.match(r'^\s*[-*+]\s+(.+)$',line)
        out.append(('bullet','• '+bullet[1]+'\n') if bullet else ('paragraph',line+'\n'))
    return out
def render_markdown(box,markdown):
    raw=getattr(box,'_textbox',box);box.configure(state='normal');box.delete('1.0','end')
    raw.tag_configure('paragraph',spacing3=8)
    for tag,size in [('h1',23),('h2',18),('h3',15)]:raw.tag_configure(tag,font=('Microsoft YaHei UI',size,'bold'),foreground='#18263E',spacing1=18,spacing3=10)
    raw.tag_configure('strong',font=('Microsoft YaHei UI',14,'bold'))
    raw.tag_configure('code',font=('Consolas',12),background='#EEF2FA',foreground='#385184')
    raw.tag_configure('codeblock',font=('Consolas',12),background='#F3F6FB',lmargin1=16,lmargin2=16,spacing1=8,spacing3=12)
    raw.tag_configure('link',foreground='#4565F5',underline=True)
    raw.tag_configure('bullet',lmargin1=10,lmargin2=24,spacing3=8)
    raw.tag_configure('table',font=('Consolas',12),spacing3=5,lmargin1=8)
    raw.tag_configure('table_header',font=('Consolas',12,'bold'),foreground='#385184',spacing1=6,spacing3=7,lmargin1=8)
    raw.tag_configure('rule',foreground='#CFD8E9',spacing1=10,spacing3=10)
    rendered=blocks(markdown)
    for kind,value in rendered:
        if kind in ('codeblock','table','table_header','rule'):raw.insert('end',value,(kind,))
        else:
            for text,style in inline_parts(value):raw.insert('end',text,(kind,style) if style else (kind,))
    box.configure(state='disabled');raw.yview_moveto(0)
    return dict(blocks=len(rendered),headings=sum(k.startswith('h') for k,_ in rendered),native_rich_text=True)
