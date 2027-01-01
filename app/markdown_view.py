"""Clean native Tk rich-text Markdown renderer aligned with ScoreDesk theme."""
import re
import unicodedata

import theme as th

INLINE = re.compile(r'\*\*(.+?)\*\*|`([^`]+)`|\[([^]]+)\]\(([^)]+)\)')


def inline_parts(value):
    last = 0
    out = []
    for m in INLINE.finditer(value):
        if m.start() > last:
            out.append((value[last:m.start()], None))
        out.append((m.group(1) or m.group(2) or m.group(3), 'strong' if m.group(1) else 'code' if m.group(2) else 'link'))
        last = m.end()
    if last < len(value):
        out.append((value[last:], None))
    return out


def plain(value):
    return ''.join(s for s, _ in inline_parts(value))


def display_width(value):
    return sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in value)


def blocks(markdown):
    lines = markdown.splitlines()
    i = 0
    out = []
    while i < len(lines):
        line = lines[i]
        i += 1
        if line.strip().startswith('```'):
            code = []
            while i < len(lines) and not lines[i].strip().startswith('```'):
                code.append(lines[i])
                i += 1
            i += i < len(lines)
            out.append(('codeblock', '\n'.join(code) + '\n'))
            continue
        if '|' in line and i < len(lines) and all(re.fullmatch(r':?-{3,}:?', c.strip()) for c in lines[i].strip().strip('|').split('|')):
            rows = [[plain(c.strip()) for c in line.strip().strip('|').split('|')]]
            i += 1
            while i < len(lines) and '|' in lines[i] and lines[i].strip():
                rows.append([plain(c.strip()) for c in lines[i].strip().strip('|').split('|')])
                i += 1
            cols = max(map(len, rows))
            widths = [max(display_width(r[c]) if c < len(r) else 0 for r in rows) for c in range(cols)]
            for index, row in enumerate(rows):
                cells = [(row[c] if c < len(row) else '') + ' ' * max(0, widths[c] - display_width(row[c] if c < len(row) else '')) for c in range(cols)]
                out.append(('table_header' if index == 0 else 'table', ' │ '.join(cells) + '\n'))
            out.append(('paragraph', '\n'))
            continue
        heading = re.match(r'^(#{1,6})\s+(.+)$', line)
        if heading:
            out.append(('h' + str(min(3, len(heading[1]))), heading[2] + '\n'))
            continue
        if re.fullmatch(r'\s*[-*_]{3,}\s*', line):
            out.append(('rule', '─' * 52 + '\n'))
            continue
        bullet = re.match(r'^\s*[-*+]\s+(.+)$', line)
        out.append(('bullet', '• ' + bullet[1] + '\n') if bullet else ('paragraph', line + '\n'))
    return out


def render_markdown(box, markdown):
    raw = getattr(box, '_textbox', box)
    box.configure(state='normal')
    box.delete('1.0', 'end')
    raw.tag_configure('paragraph', spacing3=7, foreground=th.INK_SOFT)
    for tag, size in [('h1', 22), ('h2', 17), ('h3', 14)]:
        raw.tag_configure(tag, font=th.font(size, True), foreground=th.INK, spacing1=16, spacing3=8)
    raw.tag_configure('strong', font=th.font(13, True), foreground=th.INK)
    raw.tag_configure('code', font=th.font(11, mono=True), background=th.ACCENT_SOFT, foreground=th.ACCENT)
    raw.tag_configure('codeblock', font=th.font(11, mono=True), background=th.SURFACE_TINT, foreground=th.INK, lmargin1=14, lmargin2=14, spacing1=6, spacing3=10)
    raw.tag_configure('link', foreground=th.ACCENT, underline=True)
    raw.tag_configure('bullet', lmargin1=10, lmargin2=24, spacing3=6, foreground=th.INK_SOFT)
    raw.tag_configure('table', font=th.font(11, mono=True), spacing3=4, lmargin1=8, foreground=th.INK_SOFT)
    raw.tag_configure('table_header', font=th.font(11, True, mono=True), foreground=th.ACCENT, spacing1=6, spacing3=6, lmargin1=8)
    raw.tag_configure('rule', foreground=th.BORDER_STRONG, spacing1=10, spacing3=10)
    rendered = blocks(markdown)
    for kind, value in rendered:
        if kind in ('codeblock', 'table', 'table_header', 'rule'):
            raw.insert('end', value, (kind,))
        else:
            for txt, style in inline_parts(value):
                raw.insert('end', txt, (kind, style) if style else (kind,))
    box.configure(state='disabled')
    raw.yview_moveto(0)
    return dict(blocks=len(rendered), headings=sum(k.startswith('h') for k, _ in rendered), native_rich_text=True)
