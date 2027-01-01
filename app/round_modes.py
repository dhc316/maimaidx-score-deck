"""One source of truth for editor, drafts and supported round sizes."""
ROUND_MODES = {'single': ('单首', 1), 'two': ('两首', 2), 'three': ('标准三曲', 3), 'four': ('四首', 4)}
MAX_TRACKS = 4


def track_count(mode):
    if not isinstance(mode, str) or mode not in ROUND_MODES:
        raise ValueError('请选择单首、两首、标准三曲或四首')
    return ROUND_MODES[mode][1]


def mode_label(mode):
    track_count(mode)
    return ROUND_MODES[mode][0]


def mode_from_label(label):
    for key, value in ROUND_MODES.items():
        if value[0] == label:
            return key
    raise ValueError('请选择单首、两首、标准三曲或四首')


def slot_labels(mode):
    return ['第%d首' % i for i in range(1, track_count(mode) + 1)]


def round_hint(mode):
    count = track_count(mode)
    return ('单首：仅提交第1首，其余编辑内容保留。' if count == 1 else
            '%d首独立录入，按%s顺序结算；切换模式保留各首内容。' %
            (count, '→'.join(str(i) for i in range(1, count + 1))))
