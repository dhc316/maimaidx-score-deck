"""Offline OCR + spatial table parsing; never authenticates or sends an image."""
import copy
import re
import threading
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from statistics import median

NOTES = ('tap', 'hold', 'slide', 'touch', 'break')
JUDGES = ('critical_perfect', 'perfect', 'great', 'good', 'miss')
LEVELS = ('BASIC', 'ADVANCED', 'EXPERT', 'MASTER', 'Re:MASTER')
_LEVEL_INDEX = {'basic': 0, 'advanced': 1, 'expert': 2, 'exp': 2, 'master': 3, 'remaster': 4,
                '基本': 0, '高级': 1, '专家': 2, '大师': 3, '宗师': 4}
MODEL_NAMES = {'Det': 'PP-OCRv6_det_small.onnx',
               'Cls': 'ch_ppocr_mobile_v2.0_cls_mobile.onnx',
               'Rec': 'PP-OCRv6_rec_small.onnx'}
_LOCK = threading.Lock()
_PERCENT = re.compile(r'(?<![\d.,+−-])(\d{1,3}\.\d{1,4})\s*%')
_COUNT = r'(?:\d{1,3}(?:,\d{3})+|\d+)'
_DX_LABEL = re.compile(r'DX\s*(?:分数|分數|分|SCORE|スコア)', re.I)
_COMBO_LABEL = re.compile(r'max\s*combo|最大连击|最大連擊', re.I)
_CABINET_LABEL = re.compile(r'(?:等[级級]|LV\.?)\s*[\d.+]*|\d{1,2}\+|CLEAR|CLCAR|曲目\s*\d*|标准|標準|DX|STD', re.I)
_SCORE_PAIR = re.compile(
    r'(?P<dx>DX\s*(?:分数|分數|分|SCORE|スコア)?\s*[:：]?\s*)?'
    rf'(?<![\d.,/+−-])({_COUNT})\s*/\s*({_COUNT})(?![\d.,/])', re.I)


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
                 tokens=line, x=min(t['x'] for t in line), y=min(t['y'] for t in line),
                 cy=sum(t['cy'] for t in line) / len(line), h=max(t['h'] for t in line)) for line in lines]


def _result_region(tokens):
    """Estimate row pitch by note index so skipped labels don't stretch the table."""
    anchors = {}
    pitches = []
    previous = None
    end = float('inf')
    for token in tokens:
        name = compact(token['text'])
        match = re.match(r'^(tap|hold|slide|touch|break)(?:[\u4e00-\u9fff]|$)', name)
        if not match:
            continue
        index = NOTES.index(match[1])
        if previous is not None:
            delta = index - previous
            dy = token['cy'] - last_y
            if delta <= 0:
                if dy < token['h'] * .6:
                    continue
                end = token['cy']
                break
            pitch = dy / delta
            if pitches and pitch > median(pitches) * 1.8:
                end = token['cy']
                break
            pitches.append(pitch)
        anchors[match[1]] = token
        previous, last_y = index, token['cy']
    gap = median(pitches) if pitches else 0
    # The same result can span two distant screens. Only a second table ends it.
    if end < float('inf'):
        tokens = [t for t in tokens if t['cy'] < end]
    return tokens, anchors, gap


def _table(tokens, anchors, gap, *, table_numbers=None):
    matrix = {note: {judge: '' for judge in JUDGES} for note in NOTES}
    warnings = []
    if len(anchors) < 3:
        return matrix, ['未找到完整的TAP/HOLD/SLIDE/TOUCH/BREAK判定表，请裁剪清晰的成绩区域或手动补全']
    ordered = sorted(anchors.values(), key=lambda t: t['cy'])
    if any(b['cy'] <= a['cy'] for a, b in zip(ordered, ordered[1:])):
        return matrix, ['判定表行位置重叠，请手动核对']
    first_y = min(t['cy'] for t in ordered)
    header = [t for t in tokens if first_y - gap * 2.8 < t['cy'] < first_y - gap * .42]
    columns = {}
    perfects = []
    for token in header:
        word = compact(token['text'])
        if 'crit' in word or '非常' in word or word == 'cp':
            columns['critical_perfect'] = token['cx']
        elif 'great' in word or '极好' in word:
            columns['great'] = token['cx']
        elif 'good' in word or '良好' in word:
            columns['good'] = token['cx']
        elif 'miss' in word or '错误' in word:
            columns['miss'] = token['cx']
        elif 'perfect' in word or '完美' in word or word == 'p':
            perfects.append(token['cx'])
    # PERFECT underneath CRITICAL is not evidence of a second column.
    if 'critical_perfect' in columns and 'great' in columns:
        cp = columns['critical_perfect']
        perfects = [x for x in perfects if x - cp > (columns['great'] - cp) * .2]
    if perfects:
        columns['perfect'] = max(perfects)
    if len(columns) != 5 or sorted(columns, key=columns.get) != list(JUDGES):
        return matrix, ['判定表的五列表头未完整识别；没有按剩余数字顺序猜列，请手动补全']
    centers = [columns[j] for j in JUDGES]
    spacing = min(b - a for a, b in zip(centers, centers[1:]))
    if spacing <= 0:
        return matrix, ['判定表列位置重叠，请手动核对']
    if table_numbers is not None:
        # Even an uncertain cell must not double as a timing count or song ID.
        top = first_y - NOTES.index(next(iter(anchors))) * gap
        bottom = ordered[-1]['cy'] + (len(NOTES) - 1 - NOTES.index(next(reversed(anchors)))) * gap
        table_numbers.update((t['cx'], t['cy']) for t in tokens
                             if top - gap * .43 <= t['cy'] <= bottom + gap * .43
                             and centers[0] - spacing * .62 <= t['cx'] <= centers[-1] + spacing * .62
                             and t['text'].isdigit())
    for note, anchor in anchors.items():
        seen = set()
        candidates = [t for t in tokens if abs(t['cy'] - anchor['cy']) < gap * .43
                      and re.fullmatch(r'\d{1,6}', t['text']) and t['x'] > anchor['right']]
        for token in candidates:
            col = min(range(5), key=lambda i: abs(token['cx'] - centers[i]))
            if abs(token['cx'] - centers[col]) > spacing * .62 or not .8 <= token['score'] <= 1:
                continue
            key = JUDGES[col]
            if key in seen:
                matrix[note][key] = ''
                warnings.append('%s/%s出现重复候选，请手动核对' % (note.upper(), key))
            else:
                seen.add(key)
                matrix[note][key] = int(token['text'])
                if token['score'] < .94:
                    warnings.append('%s/%s识别置信度较低，请核对' % (note.upper(), key))
    return matrix, warnings


def _header(tokens, lines, catalog, result_y, level_token=None):
    """Read a wrapped Munet title or the cabinet's difficulty-to-result band."""
    header = [line for line in lines if line['cy'] < result_y - line['h'] * .6]
    level_y = level_token['cy'] if level_token and level_token['cy'] < result_y < float('inf') else None
    suffix = None
    for i, line in enumerate(header):
        # OCR often yields オーバーライドDX, or a separate last line マDX.
        match = re.fullmatch(r'(.*?)\s*(STD|DX)\s*', line['text'], re.I)
        if match and level_y is not None and (
                not match[1].strip() or _CABINET_LABEL.fullmatch(match[1].strip())
                or abs(line['cy'] - level_y) <= max(line['h'], level_token['h']) * .42):
            # A standalone DX badge can share the difficulty line.
            continue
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
    else:
        badges = {'标准': 'STD', '標準': 'STD', 'STD': 'STD', 'DX': 'DX'}
        nearby = [t for t in tokens if t['text'].upper() in badges
                  and (t['cy'] < result_y or (level_token and
                       abs(t['cy'] - level_token['cy']) <= max(t['h'], level_token['h']) * 2))]
        if nearby:
            badge = min(nearby, key=lambda t: abs(t['cy'] - level_token['cy'])) if level_token else nearby[0]
            kind = badges[badge['text'].upper()]
        if level_y is not None:
            end_y = min((t['cy'] for t in tokens if level_y < t['cy'] < result_y
                         and re.search(r'达成率|達成率|我的最佳', compact(t['text']))), default=result_y)
            # Remove separate badges before grouping: CLEAR can sit beside the title.
            band = [t for t in tokens if level_y + level_token['h'] * .42 < t['cy'] < end_y
                    and not _CABINET_LABEL.fullmatch(t['text'])]
            title_options = [line['text'] for line in _lines(band)
                             if not re.fullmatch(r'[\s\d.+]+', line['text'])]
    cabinet = level_y is not None and not suffix and (
        re.search(r'[\u4e00-\u9fff]', level_token['text'])
        or any(t['text'] in ('标准', '標準', '快', '慢', '我的最佳', '达成率') for t in tokens))
    known_ids = {int(row['music_id']) for row in catalog}
    known_ids.update(int(row['movie_id']) for row in catalog if row.get('movie_id') is not None)
    ids = set()
    for token in tokens:
        if token['cy'] >= result_y - token['h']:
            continue
        match = re.fullmatch(r'(?:(ID)\s*[:：]?\s*)?(\d{1,6})', token['text'], re.I)
        if match and not match[1] and cabinet:
            # Track numbers, levels and upper-screen counts are not Munet IDs.
            continue
        # Only bare numbers need catalog confirmation. An explicit unknown ID
        # must still prevent a title-only match.
        if not match or (not match[1] and int(match[2]) not in known_ids):
            continue
        if title_line and (token['cy'] >= title_line['cy'] or abs(token['x'] - title_line['x']) > max(title_line['h'] * 4, 50)):
            continue
        ids.add(int(match[2]))
    display_id = next(iter(ids)) if len(ids) == 1 else None
    if not title_options and not cabinet:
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
    return title, kind, display_id, len(ids) > 1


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
        if (not any(c['title_match'] for c in candidates) or
                by_title and all(identity(c) == identity(by_id[0]) for c in by_title)):
            chosen, source = by_id[0], '曲目ID、谱面类型及物量'
    elif display_id is None and len(by_title) == 1:
        chosen, source = by_title[0], '曲名及谱面物量'
    if not chosen and display_id is None and not by_title and kind and notes is not None:
        close = sorted((c for c in valid if c['title_similarity'] >= .84), key=lambda c: c['title_similarity'], reverse=True)
        if close and (len(close) == 1 or close[0]['title_similarity'] - close[1]['title_similarity'] >= .12):
            chosen, source = close[0], '曲库近似曲名、类型及物量'
    if chosen:
        chosen = dict(chosen, matched_by=source)
    return candidates[:16], chosen


def _timing_counts(tokens, fields, warnings):
    choices = {'fast': [], 'late': []}
    for line in _lines(tokens):
        # Keep the number's identity even for English labels split by OCR.
        ordered = sorted(line['tokens'], key=lambda t: t['x'])
        for match in re.finditer(r'\b(fast|late)\s*[:：]?\s*(\d+)\b', line['text'], re.I):
            key = match[1].lower()
            offset = match.start(2)
            for token in ordered:
                if offset < len(token['text']):
                    if token['text'].isdigit():
                        choices[key].append((0, token))
                    else:
                        fields[key] = int(match[2])
                    break
                offset -= len(token['text']) + 1
    for label in tokens:
        key = {'快': 'fast', '慢': 'late'}.get(label['text'])
        if not key or key in fields or choices[key]:
            continue
        h = label['h']
        candidates = (t for t in tokens if t['x'] >= label['x']
                      and 0 <= t['cx'] - label['cx'] <= h * 6
                      and -h * .8 <= t['cy'] - label['cy'] <= h * 2.2
                      and re.fullmatch(r'\d{1,5}', t['text']))
        choices[key] = [((t['cx'] - label['cx']) ** 2 + (t['cy'] - label['cy']) ** 2, t)
                        for t in candidates]
    fast, late = choices['fast'], choices['late']
    if fast and late:
        pair = min(((fd + ld, f, l) for fd, f in fast for ld, l in late if f is not l),
                   key=lambda p: p[0], default=None)
        if pair is None:
            warnings.append('FAST/LATE（快/慢）仅识别到同一个数字，归属不明，请手动核对')
            return
        fields['fast'], fields['late'] = int(pair[1]['text']), int(pair[2]['text'])
    else:
        for key, options in choices.items():
            if options:
                fields[key] = int(min(options, key=lambda p: p[0])[1]['text'])


def parse_tokens(rows, catalog=()):
    tokens = _tokens(rows)
    lines = _lines(tokens)
    footer = next((line['cy'] for line in lines if re.search(
        r'最高成[绩績]|历史最佳|歷史最佳|自己ベスト|personal\s*best', line['text'], re.I)), None)
    if footer is not None:
        tokens = [t for t in tokens if t['cy'] < footer]
    tokens, anchors, gap = _result_region(tokens)
    lines = _lines(tokens)
    fields, info, warnings = {}, {}, []
    marks = [t for t in tokens if t['text'].startswith('%')]
    percentages = []
    for token in tokens:
        text = token['text']
        # Some OCR engines separate the percent sign from the result number.
        if text[-1:].isdigit() and any(
                0 <= mark['x'] - token['right'] <= token['h']
                and abs(mark['cy'] - token['cy']) <= token['h'] * .42 for mark in marks):
            text += '%'
        match = _PERCENT.search(text)
        if match and 0 <= float(match[1]) <= 101:
            percentages.append((token, match))
    # Cabinet best scores can precede the table. Exclude the local value, not the rest of the screen.
    for line in lines:
        if '我的最佳' not in compact(line['text']):
            continue
        label = next((t for t in line['tokens'] if '我的最佳' in compact(t['text'])), line)
        same = [t for t, _ in percentages if t in line['tokens']]
        nearby = same or [t for t, _ in percentages
                          if abs(t['cy'] - label['cy']) <= label['h'] * 2.2
                          and label['x'] - label['h'] * 6 <= t['x'] <= label.get('right', label['x']) + label['h'] * 6
                          and not any(t in row['tokens'] and re.search(r'达成率|達成率', row['text'])
                                      for row in lines)]
        if nearby:
            best = label if label in nearby else min(
                nearby, key=lambda t: (t['cy'] - label['cy']) ** 2 + (t['x'] - label.get('right', label['x'])) ** 2)
            percentages = [(t, m) for t, m in percentages if t is not best]
    if percentages:
        # The highest-best footer is NOT the current result: select the large result first.
        token, match = max(percentages, key=lambda item: (item[0]['h'], -item[0]['y']))
        fields['achievement'] = format(float(match[1]), '.4f')
        info['result_y'] = token['cy']
        badges = re.search(r'\b(AP\+?|FC\+?)\b\+?', token['text'], re.I)
        if badges:
            info['combo_badge'] = badges[0].upper()
    result_y = info.get('result_y', float('inf'))
    level = level_token = None
    for token in tokens:
        word = compact(token['text'])
        bilingual = re.fullmatch(r'([a-z]+)[\u4e00-\u9fff]+', word)
        level = _LEVEL_INDEX.get(bilingual[1] if bilingual else word)
        if level is not None:
            level_token = token
            break
    table_numbers = set()
    matrix, table_warnings = _table(tokens, anchors, gap, table_numbers=table_numbers)
    warnings.extend(table_warnings)
    outside = [t for t in tokens if (t['cx'], t['cy']) not in table_numbers]
    title, kind, display_id, conflicting_ids = _header(outside, lines, catalog, result_y, level_token)
    for line in lines:
        text = line['text']
        for pair in _SCORE_PAIR.finditer(text):
            values = int(pair[2].replace(',', '')), int(pair[3].replace(',', ''))
            if pair['dx']:
                fields['dx_score'], info['dx_max'] = values
            else:
                line.setdefault('combo_pairs', []).append(values)
    _timing_counts(outside, fields, warnings)
    # Resolve split DX scores before Max Combo, even when both pairs share a row.
    if 'dx_score' not in fields:
        # Judgment counts on the left can shift the start of either OCR line.
        nearest = None
        for dx_tok in tokens:
            if not _DX_LABEL.search(dx_tok['text']) or re.search(r'评分|評分', dx_tok['text']):
                continue
            for pair_tok in tokens:
                pair = _SCORE_PAIR.search(pair_tok['text'])
                if not pair or _COMBO_LABEL.search(pair_tok['text']):
                    continue
                h = max(dx_tok['h'], pair_tok['h'])
                dy = pair_tok['cy'] - dx_tok['cy']
                dx = pair_tok['cx'] - dx_tok['cx']
                if 0 <= dy <= h * 3.5 and abs(dx) <= h * 6:
                    distance = dx ** 2 + dy ** 2
                    if nearest is None or distance < nearest[0]:
                        nearest = distance, pair_tok, pair
        if nearest is not None:
            _, pair_tok, pair = nearest
            values = int(pair[2].replace(',', '')), int(pair[3].replace(',', ''))
            fields['dx_score'], info['dx_max'] = values
            for line in lines:
                pairs = line.get('combo_pairs', [])
                if values in pairs and any(t is pair_tok for t in line['tokens']):
                    pairs.remove(values)
                    break
    if 'dx_score' not in fields:
        for i, line in enumerate(lines):
            if not _DX_LABEL.search(line['text']) or re.search(r'评分|評分', line['text']):
                continue
            for nearby in lines[i + 1:i + 3]:
                if _COMBO_LABEL.search(nearby['text']):
                    break
                pairs = nearby.get('combo_pairs')
                if pairs and abs(nearby['x'] - line['x']) < max(line['h'], nearby['h']) * 5:
                    fields['dx_score'], info['dx_max'] = pairs.pop(0)
                    break
            if 'dx_score' in fields:
                break
    for i, line in enumerate(lines):
        if _COMBO_LABEL.search(line['text']):
            for nearby in lines[i:i + 3]:
                pairs = nearby.get('combo_pairs')
                if pairs and abs(nearby['x'] - line['x']) < line['h'] * 5:
                    fields['max_combo'], info['combo_total'] = pairs[0]
                    break
            break
    missing = [key for key in ('achievement', 'dx_score', 'max_combo', 'fast', 'late') if key not in fields]
    missing.extend('%s/%s' % (n.upper(), j) for n in NOTES for j in JUDGES if matrix[n][j] == '')
    complete = all(matrix[n][j] != '' for n in NOTES for j in JUDGES)
    totals = [sum(matrix[n][j] for n in NOTES) for j in JUDGES] if complete else None
    notes = sum(totals) if totals is not None else info.get('combo_total')
    conflicting_totals = False
    if 'dx_max' in info and (not info['dx_max'] or info['dx_max'] % 3):
        warnings.append('DX满分不是有效物量的三倍，请手动核对')
        conflicting_totals = True
    elif 'dx_max' in info:
        dx_notes = info['dx_max'] // 3
        if notes is not None and dx_notes != notes:
            warnings.append('DX满分、Combo物量或25项判定不一致，请手动核对')
            conflicting_totals = True
            notes = None
        elif notes is None:
            notes = dx_notes
    if complete:
        dx = totals[0] * 3 + totals[1] * 2 + totals[2]
        info.update(judge_totals=totals, notes=sum(totals), calculated_dx=dx)
        if 'dx_score' in fields and fields['dx_score'] != dx:
            warnings.append('DX分%s与判定推算%s不一致，请核对原图' % (fields['dx_score'], dx))
        if 'combo_total' in info and info['combo_total'] != sum(totals):
            warnings.append('最大连击分母与25项判定合计不一致')
            conflicting_totals = True
            notes = None
    candidates, match = _matches(catalog, title, display_id, kind, level, notes)
    if conflicting_ids or conflicting_totals:
        match = None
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
