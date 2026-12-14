"""Offline OCR + spatial table parsing; never authenticates or sends an image."""
import copy
import re
import threading
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path

NOTES = ('tap', 'hold', 'slide', 'touch', 'break')
JUDGES = ('critical_perfect', 'perfect', 'great', 'good', 'miss')
LEVELS = ('BASIC', 'ADVANCED', 'EXPERT', 'MASTER', 'Re:MASTER')
MODEL_NAMES = {'Det': 'PP-OCRv6_det_small.onnx',
               'Cls': 'ch_ppocr_mobile_v2.0_cls_mobile.onnx',
               'Rec': 'PP-OCRv6_rec_small.onnx'}
_LOCK = threading.Lock()


def normalize(text):
    return unicodedata.normalize('NFKC', str(text)).replace('／', '/').replace('＋', '+').strip()


def compact(text):
    return re.sub(r'[\W_]+', '', normalize(text).casefold())


def read_image(source):
    from PIL import Image, ImageOps
    if isinstance(source, Image.Image):
        image = source.copy()
    else:
        path = Path(source)
        if not path.is_file():
            raise ValueError('请选择本机图片文件')
        with Image.open(path) as opened:
            if opened.width * opened.height > 32_000_000:
                raise ValueError('图片超过3200万像素，请先裁剪到成绩区域')
            image = ImageOps.exif_transpose(opened).copy()
    if image.width * image.height > 32_000_000:
        raise ValueError('图片超过3200万像素，请先裁剪到成绩区域')
    rgba = image.convert('RGBA')
    background = Image.new('RGBA', rgba.size, 'white')
    background.alpha_composite(rgba)
    return background.convert('RGB')


@lru_cache(maxsize=1)
def _engine():
    try:
        import rapidocr
        from rapidocr import RapidOCR
    except ImportError as error:
        raise RuntimeError('缺少本地OCR组件，请使用完整发行包，或安装requirements.txt中的依赖') from error
    models = Path(rapidocr.__file__).resolve().parent / 'models'
    for filename in MODEL_NAMES.values():
        if not (models / filename).is_file():
            raise RuntimeError('缺少离线OCR模型：%s；请重新完整解压软件，不会自动联网下载' % filename)
    params = {'Global.log_level': 'error', 'EngineConfig.onnxruntime.intra_op_num_threads': 2,
              'EngineConfig.onnxruntime.inter_op_num_threads': 1}
    params.update({key + '.model_path': str(models / name) for key, name in MODEL_NAMES.items()})
    # Explicit local model paths plus a download guard: no first-run downloads.
    from unittest.mock import patch
    with patch('rapidocr.utils.download_file.DownloadFile.run', side_effect=RuntimeError('OCR仅使用随包离线模型，禁止下载')):
        return RapidOCR(params=params)


def _tokens(rows):
    result = []
    for row in rows:
        box = row['box']
        xs, ys = [p[0] for p in box], [p[1] for p in box]
        text = normalize(row['text'])
        result.append(dict(text=text, score=float(row.get('score', 1)), x=min(xs), y=min(ys),
                           right=max(xs), bottom=max(ys), cx=sum(xs) / len(xs), cy=sum(ys) / len(ys),
                           h=max(ys) - min(ys)))
    return sorted(result, key=lambda t: (t['cy'], t['x']))


def _lines(tokens):
    lines = []
    for token in tokens:
        same = next((line for line in reversed(lines[-4:])
                     if abs(line[0]['cy'] - token['cy']) <= max(line[0]['h'], token['h']) * .42), None)
        if same is None:
            lines.append([token])
        else:
            same.append(token)
    return [dict(text=' '.join(t['text'] for t in sorted(line, key=lambda t: t['x'])),
                 x=min(t['x'] for t in line), y=min(t['y'] for t in line),
                 cy=sum(t['cy'] for t in line) / len(line), h=max(t['h'] for t in line)) for line in lines]


def _table(tokens):
    anchors = {}
    for token in tokens:
        name = compact(token['text'])
        if name in NOTES:
            anchors.setdefault(name, token)
    matrix = {note: {judge: '' for judge in JUDGES} for note in NOTES}
    warnings = []
    if len(anchors) < 3:
        return matrix, ['未找到完整的TAP/HOLD/SLIDE/TOUCH/BREAK判定表，请裁剪清晰的成绩区域或手动补全']
    ordered = sorted(anchors.values(), key=lambda t: t['cy'])
    gaps = sorted(b['cy'] - a['cy'] for a, b in zip(ordered, ordered[1:]) if b['cy'] > a['cy'])
    gap = gaps[len(gaps) // 2]
    first_y = min(t['cy'] for t in ordered)
    header = [t for t in tokens if first_y - gap * 2.8 < t['cy'] < first_y - gap * .42]
    columns = {}
    aliases = {'critical': 'critical_perfect', 'criticalperfect': 'critical_perfect', 'cp': 'critical_perfect',
               'great': 'great', 'good': 'good', 'miss': 'miss'}
    for token in header:
        if compact(token['text']) in aliases:
            columns[aliases[compact(token['text'])]] = token['cx']
    perfects = [t for t in header if compact(t['text']) in ('perfect', 'p')]
    if perfects:
        # The word PERFECT underneath CRITICAL belongs to the FIRST column.
        columns['perfect'] = max(t['cx'] for t in perfects)
    if len(columns) != 5 or sorted(columns, key=columns.get) != list(JUDGES):
        return matrix, ['判定表的五列表头未完整识别；没有按剩余数字顺序猜列，请手动补全']
    centers = [columns[j] for j in JUDGES]
    spacing = min(b - a for a, b in zip(centers, centers[1:]))
    for note, anchor in anchors.items():
        candidates = [t for t in tokens if abs(t['cy'] - anchor['cy']) < gap * .43
                      and re.fullmatch(r'\d{1,6}', t['text']) and t['x'] > anchor['right']]
        for token in candidates:
            col = min(range(5), key=lambda i: abs(token['cx'] - centers[i]))
            if abs(token['cx'] - centers[col]) > spacing * .62 or token['score'] < .8:
                continue
            key = JUDGES[col]
            if matrix[note][key] != '':
                matrix[note][key] = ''
                warnings.append('%s/%s出现重复候选，请手动核对' % (note.upper(), key))
            else:
                matrix[note][key] = int(token['text'])
                if token['score'] < .94:
                    warnings.append('%s/%s识别置信度较低，请核对' % (note.upper(), key))
    return matrix, warnings


def _header(tokens, lines, catalog, result_y):
    """Munet header: Japanese suffixes need no space; titles may wrap."""
    header = [line for line in lines if line['cy'] < result_y - line['h'] * .6]
    suffix = None
    for i, line in enumerate(header):
        # OCR often yields オーバーライドDX, or a separate last line マDX.
        match = re.fullmatch(r'(.*?)\s*(STD|DX)\s*', line['text'], re.I)
        if match:
            suffix = (i, line, match)
            break
    title_options, kind = [], None
    title_line = suffix[1] if suffix else None
    if suffix:
        index, line, match = suffix
        kind = match[2].upper()
        prefix = match[1].strip()
        title_options.append(prefix)
        # Join only nearby, same-column title lines, not the artist below it.
        previous_y = line['cy']
        for previous in reversed(header[max(0, index - 4):index]):
            if re.fullmatch(r'(?:ID\s*[:：]?\s*)?\d+', previous['text'], re.I):
                break
            if (previous_y - previous['cy'] > max(line['h'], previous['h']) * 2.1
                    or abs(previous['x'] - line['x']) > line['h'] * 2
                    or previous['h'] < line['h'] * .65):
                break
            prefix = previous['text'] + prefix
            title_options.append(prefix)
            previous_y = previous['cy']
    known_ids = {int(row['music_id']) for row in catalog}
    known_ids.update(int(row['movie_id']) for row in catalog if row.get('movie_id') is not None)
    ids = []
    for token in tokens:
        if token['cy'] >= result_y - token['h']:
            continue
        match = re.fullmatch(r'(?:ID\s*[:：]?\s*)?(\d{1,6})', token['text'], re.I)
        if not match or int(match[1]) not in known_ids:
            continue
        if title_line and (token['cy'] >= title_line['cy'] or abs(token['x'] - title_line['x']) > max(title_line['h'] * 4, 50)):
            continue
        ids.append(int(match[1]))
    display_id = ids[0] if len(set(ids)) == 1 else None
    if not title_options:
        # Keep ID independently even when the STD/DX text itself is unreadable.
        title_options = [line['text'] for line in header
                         if line['h'] >= max((x['h'] for x in header), default=0) * .8
                         and not re.fullmatch(r'\d+', line['text'])]
    pool = [row for row in catalog if not row.get('disable')
            and (not kind or kind == ('DX' if int(row['music_id']) >= 10000 else 'STD'))
            and (display_id is None or display_id in (int(row['music_id']), row.get('movie_id')))]
    def similarity(text):
        key = compact(text)
        return max((SequenceMatcher(None, key, compact(row['title'])).ratio() for row in pool), default=0)
    title = max(title_options, key=similarity, default='')
    return title, kind, display_id


def _matches(catalog, title, display_id, kind, level, notes):
    candidates = []
    title_key = compact(title)
    for row in catalog:
        if row.get('disable') or int(row['music_id']) >= 100000:
            continue
        row_kind = 'DX' if int(row['music_id']) >= 10000 else 'STD'
        if kind and kind != row_kind:
            continue
        exact_title = bool(title_key) and compact(row['title']) == title_key
        exact_id = display_id is not None and display_id in (int(row['music_id']), row.get('movie_id'))
        similarity = SequenceMatcher(None, title_key, compact(row['title'])).ratio() if title_key else 0
        if not (exact_id or exact_title or similarity >= .65):
            continue
        for chart in row.get('levels', []):
            index = chart['level']
            if not 0 <= index < len(LEVELS):
                continue
            notes_match = notes is not None and chart['maxNotes'] == notes
            level_match = level is not None and index == level
            candidates.append(dict(packet_music_id=row['music_id'], difficulty_index=index,
                title=row['title'], chart_type=row_kind, notes=chart['maxNotes'],
                label='%s / %s / %s / ID%s · %s物量' % (row['title'], row_kind, LEVELS[index], row['music_id'], chart['maxNotes']),
                score=round(4 * exact_title + 3 * exact_id + 2 * notes_match + level_match + similarity, 5),
                exact=exact_title or exact_id, notes_match=notes_match, level_match=level_match,
                id_match=exact_id, title_match=exact_title, title_similarity=round(similarity, 5),
                id_title_conflict=bool(title_key and exact_id and not exact_title and similarity < .65)))
    candidates.sort(key=lambda c: c['score'], reverse=True)
    valid = [c for c in candidates
             if (level is None or c['level_match']) and (notes is None or c['notes_match'])
             and (level is not None or notes is not None)]
    by_id = [c for c in valid if c['id_match']]
    by_title = [c for c in valid if c['title_match']]
    chosen, source = None, ''
    identity = lambda c: (c['packet_music_id'], c['difficulty_index'])
    if len(by_id) == 1:
        # A garbled Japanese OCR title must not invalidate an otherwise unique
        # ID/type/notes match. But two positive, conflicting identities need review.
        if not by_title or all(identity(c) == identity(by_id[0]) for c in by_title):
            chosen, source = by_id[0], '曲目ID、谱面类型及物量'
    elif not by_id and len(by_title) == 1:
        chosen, source = by_title[0], '曲名及谱面物量'
    if not chosen and not by_id and not by_title and kind and notes is not None:
        close = sorted((c for c in valid if c['title_similarity'] >= .84), key=lambda c: c['title_similarity'], reverse=True)
        if close and (len(close) == 1 or close[0]['title_similarity'] - close[1]['title_similarity'] >= .12):
            chosen, source = close[0], '曲库近似曲名、类型及物量'
    if chosen:
        chosen = dict(chosen, matched_by=source)
    return candidates[:16], chosen


def parse_tokens(rows, catalog=()):
    tokens = _tokens(rows)
    lines = _lines(tokens)
    fields, info, warnings = {}, {}, []
    percentages = [(t, re.search(r'(?<!\d)(\d{1,3}\.\d{1,4})\s*%', t['text'])) for t in tokens]
    percentages = [(t, m) for t, m in percentages if m and 0 <= float(m[1]) <= 101]
    if percentages:
        # The highest-best footer is NOT the current result: select the large result first.
        token, match = max(percentages, key=lambda item: (item[0]['h'], -item[0]['y']))
        fields['achievement'] = format(float(match[1]), '.4f')
        info['result_y'] = token['cy']
        badges = re.search(r'\b(AP\+?|FC\+?)\b\+?', token['text'], re.I)
        if badges:
            info['combo_badge'] = badges[0].upper()
    result_y = info.get('result_y', float('inf'))
    title, kind, display_id = _header(tokens, lines, catalog, result_y)
    level = None
    for token in tokens:
        word = normalize(token['text']).upper().replace(' ', '')
        if word in ('BASIC', 'ADVANCED', 'EXPERT', 'MASTER', 'RE:MASTER', 'REMASTER', 'EXP'):
            level = {'RE:MASTER': 4, 'REMASTER': 4, 'EXP': 2}.get(word, LEVELS.index(word) if word in LEVELS else None)
            break
    matrix, table_warnings = _table(tokens)
    warnings.extend(table_warnings)
    for line in lines:
        text = line['text']
        for key in ('fast', 'late'):
            match = re.search(r'\b' + key + r'\s*[:：]?\s*(\d+)\b', text, re.I)
            if match:
                fields[key] = int(match[1])
        match = re.search(r'DX\s*(?:分数|分數|分|SCORE|スコア)?\s*[:：]?\s*(\d+)\s*/\s*(\d+)', text, re.I)
        if match:
            fields['dx_score'], info['dx_max'] = int(match[1]), int(match[2])
    for i, line in enumerate(lines):
        if re.search(r'max\s*combo|最大连击|最大連擊', line['text'], re.I):
            for nearby in lines[i:i + 3]:
                pair = re.search(r'(\d+)\s*/\s*(\d+)', nearby['text'])
                if pair and abs(nearby['x'] - line['x']) < line['h'] * 5:
                    fields['max_combo'], info['combo_total'] = int(pair[1]), int(pair[2])
                    break
            break
    missing = [key for key in ('achievement', 'dx_score', 'max_combo', 'fast', 'late') if key not in fields]
    missing.extend('%s/%s' % (n.upper(), j) for n in NOTES for j in JUDGES if matrix[n][j] == '')
    complete = all(matrix[n][j] != '' for n in NOTES for j in JUDGES)
    totals = [sum(matrix[n][j] for n in NOTES) for j in JUDGES] if complete else None
    notes = sum(totals) if totals is not None else info.get('combo_total')
    if info.get('dx_max', 0) and info['dx_max'] % 3 == 0:
        dx_notes = info['dx_max'] // 3
        if notes is not None and dx_notes != notes:
            warnings.append('DX满分、Combo物量或25项判定不一致，请手动核对')
            notes = None
        elif notes is None:
            notes = dx_notes
    if complete:
        dx = totals[0] * 3 + totals[1] * 2 + totals[2]
        info.update(judge_totals=totals, notes=sum(totals), calculated_dx=dx)
        if 'dx_score' in fields and fields['dx_score'] != dx:
            warnings.append('DX分%s与判定推算%s不一致，请核对原图' % (fields['dx_score'], dx))
        if info.get('combo_total') and info['combo_total'] != sum(totals):
            warnings.append('最大连击分母与25项判定合计不一致')
            notes = None
    candidates, match = _matches(catalog, title, display_id, kind, level, notes)
    info.update(title=title, chart_type=kind, display_id=display_id,
                difficulty_source='图中文字' if level is not None else '物量与曲库唯一匹配' if match else '未确定')
    if not match:
        warnings.append('曲目或难度未唯一确定，请在下拉框选择谱面，或填入后手动选曲')
    elif match['title_similarity'] < 1:
        warnings.append('OCR曲名不完整或有错字，已按%s匹配为“%s”，请核对' % (match['matched_by'], match['title']))
    if missing:
        warnings.append('有%d个数值未识别；不会用其他列的数字顶替，请核对并补全' % len(missing))
    return dict(fields=fields, per_note_type_judges=matrix, info=info, warnings=list(dict.fromkeys(warnings)),
                missing_fields=missing, candidates=candidates, match=match,
                recognized_cells=sum(matrix[n][j] != '' for n in NOTES for j in JUDGES))


def recognize(source, catalog=()):
    import cv2
    import numpy as np
    image = read_image(source)
    scale = min(2200 / max(image.size), max(1, 850 / image.width))
    if scale != 1:
        from PIL import Image
        image = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)
    bgr = cv2.cvtColor(np.asarray(image), cv2.COLOR_RGB2BGR)
    with _LOCK:
        output = _engine()(bgr)
    rows = [] if output.boxes is None else [dict(text=text, score=float(score), box=box.tolist())
            for box, text, score in zip(output.boxes, output.txts, output.scores)]
    if not rows:
        raise ValueError('没有识别到文字，请使用清晰、完整的成绩截图')
    result = parse_tokens(rows, catalog)
    result.update(engine='RapidOCR PP-OCRv6 / ONNX Runtime CPU + spatial table parser', network_requested=False)
    return result


def import_payload(result, chart=None, material=''):
    """Replace one editor slot, not merge with unrelated existing judgments."""
    payload = dict(copy.deepcopy(result['fields']), per_note_type_judges=copy.deepcopy(result['per_note_type_judges']),
                   confirmed=False, material=material, sync_status=0, player_num=1)
    if chart:
        payload.update(title=chart['title'], packet_music_id=chart['packet_music_id'], difficulty_index=chart['difficulty_index'])
    return payload


def describe(result):
    fields, info, match = result['fields'], result['info'], result.get('match')
    lines = ['本地识别 · 不联网、不提交', '',
             '谱面：' + (match['label'] if match else (info.get('title') or '未确定')),
             '难度来源：' + info['difficulty_source'],
             '匹配依据：' + (match.get('matched_by', '本地曲库') if match else '等待核对'), '',
             '达成率：%s%%    DX：%s / %s' % (fields.get('achievement', '未识别'), fields.get('dx_score', '未识别'), info.get('dx_max', '—')),
             'FAST：%s    LATE：%s    Max Combo：%s' % (fields.get('fast', '未识别'), fields.get('late', '未识别'), fields.get('max_combo', '未识别')),
             '', '判定表（CP / PERFECT / GREAT / GOOD / MISS）']
    for note in NOTES:
        lines.append('%-5s  %s' % (note.upper(), ' / '.join(str(result['per_note_type_judges'][note][j]) if result['per_note_type_judges'][note][j] != '' else '?' for j in JUDGES)))
    lines.extend(['', '已识别判定：%d / 25' % result['recognized_cells']])
    if 'calculated_dx' in info:
        lines.append('判定合计：%s物量；DX推算：%s' % (info['notes'], info['calculated_dx']))
    lines.extend(['', *['注意：' + warning for warning in result['warnings']], '',
                  '填入后仍需核对并勾选确认；评级与FC/AP由原有校验自动计算。',
                  '图片中的历史最佳、Rating、游玩时间和次数不会作为新成绩字段导入。'])
    return '\n'.join(lines)
