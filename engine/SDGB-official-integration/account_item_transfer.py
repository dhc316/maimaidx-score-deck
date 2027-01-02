"""Read-only inventory queries, local previews and controlled single writes.

Previews never authorize writes. Each write requires explicit approval and
a fresh baseline check, then uses one RPC attempt followed by readback.
"""
import copy
import json
import time
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from official_allnet import ROOT
from official_player_session import OfficialRpc, PlayerSession, ProtocolError, QrBudget
from score_transfer import canonical
from standalone_transfer_v3 import META, NO_CHANGE_PAIRS, READS, profile_for_write
from ticket_transfer import (OperationBudget, _fail_state, _is_game_running, encrypted_write,
                             ensure_context, read_profile, wait_for_write_window)


MODE = 'ACCOUNT_ITEM_READONLY_V1'
EVIDENCE = ROOT / 'evidence'
ITEM_KIND_MUSIC = 5
ITEM_KIND_MASTER = 6
ITEM_KIND_REMASTER = 7
ITEM_KIND_MILE = 13
GENERAL_ITEM_KINDS = {
    1: '姓名框',
    2: '称号',
    3: '头像',
    4: '礼物',
    9: '旅行伙伴',
    10: '搭档',
    11: '背景',
    14: '亲密度道具',
    15: '钥匙',
}
MAX_ITEM_STOCK = 99999
MILE_ITEM_ID = 1
MAX_MILE_STOCK = 99999
MIN_MILE_AMOUNT = 1
UNLOCK_KIND_MAP = {'music': ITEM_KIND_MUSIC, 'master': ITEM_KIND_MASTER,
                   'remaster': ITEM_KIND_REMASTER}
ITEM_PAGE_STRIDE = 10_000_000_000
PAGE_SIZE = 100
MAX_PAGE_ROWS = 10000
PAGE_LIMIT = 64
ALLOWED_ITEM_KINDS = frozenset((*GENERAL_ITEM_KINDS, *UNLOCK_KIND_MAP.values(), ITEM_KIND_MILE))
SUPPORTED_KINDS = ALLOWED_ITEM_KINDS
WRITE_MODE = 'ACCOUNT_ITEM_V1'
API = 'UpsertUserAllApi'
DIRECTORY = ROOT / 'private/account-items'
_PUBLIC_EVIDENCE_FIELDS = (
    'mode', 'action', 'state', 'succeeded', 'already_satisfied', 'read_only',
    'write_attempted', 'return_code', 'readback_verified', 'logout_confirmed',
    'user_mask', 'before_summary', 'after_summary', 'baseline_stock', 'after_stock',
    'written_kinds', 'error_type', 'logout_error_type', 'readback_error_type',
    'record_save_error_type', 'rpc_events', 'verification',
)


def validate_mile_params(params):
    amount = params.get('amount') if isinstance(params, dict) else None
    if type(amount) is not int or not MIN_MILE_AMOUNT <= amount <= MAX_MILE_STOCK:
        raise ValueError('舞里程数量必须是 1 至 99999 的整数')
    return dict(amount=amount)


def validate_unlock_params(params):
    music_id = params.get('music_id') if isinstance(params, dict) else None
    if type(music_id) is not int or not 1 <= music_id <= 999999:
        raise ValueError('歌曲编号必须是 1 至 999999 的整数')
    kinds = params.get('kinds')
    if (not isinstance(kinds, (list, tuple)) or not kinds or
            any(not isinstance(k, str) or k not in UNLOCK_KIND_MAP for k in kinds)):
        raise ValueError('请选择 music、master、remaster 中的至少一项')
    title = params.get('music_title', '')
    if not isinstance(title, str):
        raise ValueError('歌曲名称必须是字符串')
    ordered = [k for k in UNLOCK_KIND_MAP if k == 'music' or k in kinds]
    return dict(music_id=music_id, kinds=ordered, music_title=title)


def validate_item_params(params):
    if not isinstance(params, dict):
        raise ValueError('物品参数必须是字典')
    item_kind = params.get('item_kind')
    item_id = params.get('item_id')
    stock = params.get('stock')
    item_name = params.get('item_name', '')
    if type(item_kind) is not int or item_kind not in GENERAL_ITEM_KINDS:
        raise ValueError('请选择支持的通用物品分类')
    if type(item_id) is not int or not 1 <= item_id <= 9999999:
        raise ValueError('物品编号必须是 1 至 9999999 的整数')
    if type(stock) is not int or not 1 <= stock <= MAX_ITEM_STOCK:
        raise ValueError(f'物品数量必须是 1 至 {MAX_ITEM_STOCK} 的整数')
    if not isinstance(item_name, str) or len(item_name) > 120:
        raise ValueError('物品名称必须是长度不超过 120 的字符串')
    return dict(item_kind=item_kind, item_id=item_id, stock=stock, item_name=item_name.strip())


def _kinds(item_kinds):
    try:
        kinds = tuple(item_kinds)
    except TypeError:
        raise ValueError('请提供要读取的物品分类列表') from None
    if not kinds or any(type(k) is not int or k not in ALLOWED_ITEM_KINDS for k in kinds):
        allowed = '、'.join(map(str, sorted(ALLOWED_ITEM_KINDS)))
        raise ValueError(f'物品分类必须是 {allowed} 中的至少一项')
    return sorted(set(kinds))


def _require_session(session):
    if (getattr(session, 'owns_session', False) is not True or
            getattr(session, 'state', None) != 'LOGGED_IN' or
            type(session.user_id) is not int or session.user_id <= 0):
        raise ValueError('物品查询需要当前正常登录的玩家会话')
    session.budget.require(5)


def _read(session, api, **fields):
    if api not in ('GetUserExtendApi', 'GetUserOptionApi', 'GetUserRatingApi',
                   'GetUserActivityApi', 'GetUserChargeApi', 'GetUserMissionDataApi',
                   'GetUserItemApi'):
        raise ValueError('非库存只读接口，已停止')
    _require_session(session)
    uid = session.user_id
    response = session.rpc.call(api, dict(userId=uid, **fields), uid, session.budget)
    if not isinstance(response, dict):
        raise ProtocolError('只读回包不是对象：' + api, reason_code='NON_OBJECT_RESPONSE')
    if api != 'GetUserActivityApi' or 'userId' in response:
        if type(response.get('userId')) is not int or response['userId'] != uid:
            raise ProtocolError('只读回包身份不匹配：' + api, reason_code='UID_MISMATCH_OR_NULL')
    return response


def _normalize_item(row):
    if (not isinstance(row, dict) or
            type(row.get('itemKind')) is not int or row['itemKind'] <= 0 or
            type(row.get('itemId')) is not int or row['itemId'] < 0 or
            type(row.get('stock')) is not int or row['stock'] < 0 or
            type(row.get('isValid')) is not bool):
        raise ProtocolError('物品记录字段无效', reason_code='ITEM_ROW_INVALID')
    return {k: row[k] for k in ('itemKind', 'itemId', 'stock', 'isValid')}


def _index_items(rows):
    index = {}
    for row in map(_normalize_item, rows):
        key = (row['itemKind'], row['itemId'])
        if key in index:
            raise ProtocolError('同一物品存在重复记录', reason_code='ITEM_DUPLICATE')
        index[key] = row
    return index


def _pages(session, kind):
    cursor = kind * ITEM_PAGE_STRIDE
    seen = set()
    for _ in range(PAGE_LIMIT):
        if cursor in seen:
            raise ProtocolError('物品列表分页游标重复', reason_code='ITEM_PAGE_CYCLE')
        seen.add(cursor)
        page = _read(session, 'GetUserItemApi', nextIndex=cursor, maxCount=PAGE_SIZE)
        cursor = page.get('nextIndex')
        if type(cursor) is not int or cursor < 0:
            raise ProtocolError('物品列表分页游标无效', reason_code='ITEM_CURSOR_INVALID')
        rows, length = page.get('userItemList'), page.get('length')
        if 'userItemList' in page and rows is None:
            if 'length' in page and (type(length) is not int or length != 0):
                raise ProtocolError('物品列表类型或数量异常', reason_code='ITEM_LIST_INVALID')
            rows = []
        if (not isinstance(rows, list) or len(rows) > MAX_PAGE_ROWS or
                ('length' in page and (type(length) is not int or length != len(rows)))):
            raise ProtocolError('物品列表类型或数量异常', reason_code='ITEM_LIST_INVALID')
        yield from rows
        if cursor == 0 or cursor // ITEM_PAGE_STRIDE != kind:
            return
    raise ProtocolError('单类物品超过 64 页', reason_code='ITEM_PAGE_LIMIT')


def read_user_items(session, item_kinds):
    """Read complete categories; never return a partial snapshot on error."""
    items = []
    for kind in _kinds(item_kinds):
        # Only count rows from their own cursor segment, not page spillover.
        index = _index_items(_pages(session, kind))
        items.extend(row for row in index.values() if row['itemKind'] == kind)
    return items


def read_item_baseline(session, item_kinds):
    kinds = _kinds(item_kinds)
    _require_session(session)
    profile = read_profile(session)
    ban = profile['userData'].get('banState', 0)
    if type(ban) is not int or ban != 0:
        raise ProtocolError('账号限制状态不一致', reason_code='PROFILE_INCOMPLETE')
    baseline = dict(profile=profile, item_kinds=kinds)
    for label, (api, _) in READS.items():
        baseline[label] = _read(session, api)
    baseline['items'] = read_user_items(session, kinds)
    return baseline


def _preview_index(baseline, required):
    # Absence is meaningful only for categories that were actually read.
    if 'item_kinds' in baseline and not set(required).issubset(baseline['item_kinds']):
        raise ValueError('当前快照未查询所需的全部物品分类')
    return _index_items(baseline['items'])


def preview_mile(baseline, amount):
    """Compute cap and delta locally, without modifying the baseline."""
    amount = validate_mile_params(dict(amount=amount))['amount']
    row = _preview_index(baseline, [ITEM_KIND_MILE]).get((ITEM_KIND_MILE, MILE_ITEM_ID))
    stock = row['stock'] if row else 0
    added = min(amount, max(0, MAX_MILE_STOCK - stock))
    return dict(action='grant_mile', amount=amount, baseline_stock=stock,
                target_stock=stock + added, actual_added=added, already_satisfied=added == 0,
                state_hint='ALREADY_AT_CAP' if added == 0 else 'PREVIEW_ONLY')


def preview_song(baseline, music_id, kinds, music_title=''):
    """List the requested difficulties not yet present in a valid inventory."""
    params = validate_unlock_params(dict(music_id=music_id, kinds=kinds, music_title=music_title))
    index = _preview_index(baseline, [UNLOCK_KIND_MAP[k] for k in params['kinds']])
    missing = []
    for kind in params['kinds']:
        row = index.get((UNLOCK_KIND_MAP[kind], music_id))
        if not row or not row['isValid'] or not row['stock']:
            missing.append(kind)
    return dict(action='unlock_song', **params, missing_kinds=missing, already_satisfied=not missing,
                state_hint='PREVIEW_ONLY' if missing else 'ALREADY_UNLOCKED')


def preview_item(baseline, item_kind, item_id, stock):
    """Preview a quantity increase for consumables or a minimum stock for collectibles."""
    validate_item_params(dict(item_kind=item_kind, item_id=item_id, stock=stock))
    row = _preview_index(baseline, [item_kind]).get((item_kind, item_id))
    valid = row is not None and row['isValid'] is True
    baseline_stock = row['stock'] if valid else 0
    if item_kind in (4, 14, 15):
        target_stock = min(MAX_ITEM_STOCK, baseline_stock + stock)
    else:
        target_stock = min(MAX_ITEM_STOCK, max(baseline_stock, stock))
    actual_added = max(0, target_stock - baseline_stock)
    already_satisfied = actual_added == 0 and valid and baseline_stock >= target_stock
    return dict(item_kind=item_kind, kind_label=GENERAL_ITEM_KINDS[item_kind], item_id=item_id,
                baseline_stock=baseline_stock, requested_stock=stock, target_stock=target_stock,
                actual_added=actual_added, already_satisfied=already_satisfied,
                state_hint='ALREADY_OWNED' if already_satisfied else 'PREVIEW_ONLY')


def verify_items(before_items, after_items, expected_items):
    """Compare normalized inventory snapshots independent of page or row order."""
    before = _index_items(before_items)
    after = _index_items(after_items)
    expected = _index_items(expected_items)
    exact = bool(expected) and all(row['isValid'] and after.get(key) == row
                                   for key, row in expected.items())
    unrelated = all(before.get(key) == after.get(key)
                    for key in (before.keys() | after.keys()) - expected.keys())
    return dict(target_exact=exact, unrelated_items_unchanged=unrelated, verified=exact and unrelated)


def _validate_inspection(action, params, expected_user_id):
    if expected_user_id is not None and (type(expected_user_id) is not int or expected_user_id <= 0):
        raise ValueError('所选账号的玩家 ID 必须是正整数')
    if action == 'inspect_mile':
        return validate_mile_params(params)
    if action == 'inspect_song':
        return validate_unlock_params(params)
    if action == 'inspect_item':
        return validate_item_params(params)
    raise ValueError('仅支持 inspect_mile、inspect_song 或 inspect_item')


def inspect_once(session, action, params, notify=lambda text: None, bind=None, expected_user_id=None):
    validated = _validate_inspection(action, params, expected_user_id)
    _require_session(session)
    if expected_user_id is not None and session.user_id != expected_user_id:
        raise ValueError('当前玩家身份与所选账号绑定不一致')
    if action == 'inspect_mile':
        kinds = [ITEM_KIND_MILE]
    elif action == 'inspect_item':
        kinds = [validated['item_kind']]
    else:
        kinds = [UNLOCK_KIND_MAP[k] for k in validated['kinds']]
    notify('正在只读查询真实账号资料与物品库存；不会写入服务器……')
    baseline = read_item_baseline(session, kinds)
    name = str(baseline['profile']['userData'].get('userName') or '')
    if callable(bind):
        bind(session.user_id, name)
    if action == 'inspect_mile':
        preview = preview_mile(baseline, validated['amount'])
        target = '舞里程'
        before = f"当前余额 {preview['baseline_stock']}"
        after = (f"预览增加 +{preview['actual_added']} 后为 {preview['target_stock']}"
                 '（仅只读预览，未写入）')
    elif action == 'inspect_item':
        preview = preview_item(baseline, validated['item_kind'], validated['item_id'],
                               validated['stock'])
        target = f"{preview['kind_label']} #{preview['item_id']}"
        if validated['item_name']:
            target += ' ' + validated['item_name']
        before = f"当前有效库存 {preview['baseline_stock']}"
        after = (f"预览库存 {preview['target_stock']}（增加 +{preview['actual_added']}，"
                 '仅只读预览，未写入）')
    else:
        preview = preview_song(baseline, validated['music_id'], validated['kinds'],
                               validated['music_title'])
        target = validated['music_title'] or f"歌曲 #{validated['music_id']}"
        missing = preview['missing_kinds']
        unlocked = [k for k in validated['kinds'] if k not in missing]
        before = '当前已解：' + ('、'.join(unlocked) or '无')
        after = '缺失：' + ('、'.join(missing) or '无') + '（仅只读查询，未写入）'
    return dict(mode=MODE, action=action, state='READ_OK', write_attempted=False, read_only=True,
                official_name=name, user_mask='…' + str(session.user_id)[-4:], preview=preview,
                target_label=target, before_summary=before, after_summary=after)


def _save_public_evidence(report, evidence_dir, prefix):
    public = {k: report[k] for k in _PUBLIC_EVIDENCE_FIELDS if k in report}
    verification = public.get('verification')
    if isinstance(verification, dict):
        fields = ('target_exact', 'unrelated_items_unchanged', 'verified')
        public['verification'] = {k: verification[k] for k in fields if k in verification}
    target = Path(evidence_dir or EVIDENCE)
    try:
        target.mkdir(parents=True, exist_ok=True)
        output = target / (prefix + uuid.uuid4().hex + '.json')
        output.write_text(json.dumps(public, ensure_ascii=False, indent=2), encoding='utf-8')
    except OSError as error:
        report['evidence_write_error_type'] = type(error).__name__
    else:
        report['public_evidence'] = str(output)


def run_account_item_inspection(qr, consent, action, params, notify=lambda text: None,
                                cancel=lambda: False, bind=lambda uid, name: None,
                                expected_user_id=None, evidence_dir=None):
    if consent is not True:
        raise ValueError('需要本人授权；未发送请求')
    validated = _validate_inspection(action, params, expected_user_id)
    if _is_game_running():
        raise ValueError('请先正常退出游戏；未消耗登录码')
    context = ensure_context(notify)
    budget = QrBudget.from_qr(qr)
    budget.require(90)
    if callable(cancel) and cancel():
        raise ValueError('已取消，未交换登录码')

    from player_authorization import exchange, protect
    auth = exchange(qr, True, preflight_revision=MODE)
    path = Path(auth['protected_record'])
    secret = json.loads(protect(path.read_bytes(), decrypt=True))
    with path.with_suffix('.used').open('x', encoding='utf-8') as marker:
        marker.write('Consumed once by ScoreDesk read-only account inspection.\n')
    uid = secret.get('user_id')
    if secret.get('selected_profile') != 'cabinet-2' or type(uid) is not int or uid <= 0:
        raise ValueError('二维码认证结果缺少真实玩家身份；未登录')
    if expected_user_id is not None and uid != expected_user_id:
        raise ValueError('扫码身份与所选账号绑定不一致；未登录')

    rpc = OfficialRpc(context)
    session = PlayerSession(rpc, context, budget, uid, secret['token'], logout_type=1)
    report = dict(mode=MODE, action=action, state='STOPPED_WITH_ERROR', read_only=True,
                  write_attempted=False, user_mask='…' + str(uid)[-4:])
    try:
        with session:
            session.start(True)
            session.budget = OperationBudget(time.time() + 300)
            report.update(inspect_once(session, action, validated, notify, bind, expected_user_id))
    except Exception as error:
        if report['state'] == 'READ_OK':
            report.update(state='READ_OK_LOGOUT_UNCONFIRMED', logout_error_type=type(error).__name__)
        else:
            report['error_type'] = type(error).__name__
            report['error'] = str(error)[:300]
    finally:
        report['logout_confirmed'] = session.state == 'CLOSED'
        if report['state'] == 'READ_OK' and not report['logout_confirmed']:
            report['state'] = 'READ_OK_LOGOUT_UNCONFIRMED'
        fields = ('api', 'request_sent', 'accepted_http_response', 'http_status', 'elapsed_ms')
        report['rpc_events'] = [{k: e[k] for k in fields if k in e} for e in rpc.events]
        if any(e.get('api', '').startswith('Upsert') for e in rpc.events):
            raise AssertionError('只读会话出现 Upsert 调用')
        _save_public_evidence(report, evidence_dir, 'account-item-read-')
    return report


def _session_context(session):
    rpc = getattr(session, 'rpc', None)
    for owner in (rpc, session):
        if owner is None:
            continue
        for name in ('context', '_context', 'ctx', '_ctx'):
            value = getattr(owner, name, None)
            if value is not None:
                return value
    return None


def build_item_upsert_payload(baseline, context, uid, login_id, login_time,
                              items_to_write, is_new_flags):
    if type(uid) is not int or uid <= 0:
        raise ValueError('uid 必须是正整数')
    if type(login_id) is not int or login_id <= 0:
        raise ValueError('login_id 必须是正整数')
    if type(login_time) is not int or login_time <= 0:
        raise ValueError('login_time 必须是正整数')
    if not isinstance(baseline, dict):
        raise ValueError('物品基线必须是对象')
    profile = baseline.get('profile')
    if (not isinstance(profile, dict) or
            type(profile.get('userId')) is not int or profile.get('userId') != uid or
            type(profile.get('banState')) is not int or profile.get('banState') != 0):
        raise ValueError('账号资料身份或限制状态不符合写入条件')
    profile_data = profile.get('userData')
    if not isinstance(profile_data, dict):
        raise ValueError('账号资料结构无效')
    if ('banState' in profile_data and
            (type(profile_data['banState']) is not int or profile_data['banState'] != 0)):
        raise ValueError('账号限制状态不符合写入条件')
    if not isinstance(items_to_write, list) or not items_to_write:
        raise ValueError('写入物品列表必须是非空列表')
    normalized_items = [_normalize_item(row) for row in items_to_write]
    if (not isinstance(is_new_flags, str) or
            len(is_new_flags) != len(normalized_items) or
            any(ch not in ('0', '1') for ch in is_new_flags)):
        raise ValueError('新物品标记与写入物品数量不匹配')

    nodes = {
        'userData': [profile_for_write(baseline, context)],
        'userMusicDetailList': [],
        'isNewMusicDetailList': '',
    }
    for label, (node_name, wrapped) in (
            ('extend', ('userExtend', True)),
            ('option', ('userOption', True)),
            ('rating', ('userRatingList', True)),
            ('activity', ('userActivityList', True)),
            ('charge', ('userChargeList', False))):
        source = baseline.get(label)
        if not isinstance(source, dict):
            raise ValueError(f'基线节点 {label} 缺失或结构无效')
        value = source.get(READS[label][1])
        if label == 'charge' and value is None and type(source.get('length')) is int and source.get('length') == 0:
            value = []
        if value is None:
            continue
        if wrapped:
            if not isinstance(value, dict):
                raise ValueError(f'基线节点 {label} 必须是对象')
            nodes[node_name] = [copy.deepcopy(value)]
        else:
            if not isinstance(value, list):
                raise ValueError(f'基线节点 {label} 必须是列表')
            nodes[node_name] = copy.deepcopy(value)

    mission = baseline.get('mission')
    if not isinstance(mission, dict):
        raise ValueError('基线任务节点缺失或结构无效')
    for node_name in ('userMissionDataList', 'userWeeklyData'):
        value = mission.get(node_name)
        if value is not None:
            nodes[node_name] = copy.deepcopy(value)

    for list_name, flags_name in NO_CHANGE_PAIRS.items():
        nodes[list_name] = []
        nodes[flags_name] = ''
    nodes['userGetPointList'] = []
    nodes['userTradeItemList'] = []
    nodes['userItemList'] = normalized_items
    nodes['isNewItemList'] = is_new_flags
    return dict(userId=uid, playlogId=login_id, loginDateTime=login_time,
                isEventMode=False, isFreePlay=False, userPlaylogList=[],
                upsertUserAll=nodes)


@dataclass(frozen=True)
class PreparedAccountItemUpdate:
    request_bytes: bytes
    baseline_profile_bytes: bytes
    user_id: int
    login_id: int
    login_date_time: int
    action: str
    expected_items_bytes: bytes
    approved: bool = False

    @property
    def payload(self):
        return json.loads(self.request_bytes)

    def validate_wire(self, api, payload, user_id):
        if self.approved is not True:
            raise ValueError('账号物品写入计划尚未批准')
        if api != API:
            raise ValueError('账号物品写入接口不在允许范围内')
        if (type(user_id) is not int or user_id <= 0 or user_id != self.user_id or
                type(self.user_id) is not int):
            raise ValueError('写入计划的玩家身份无效')
        if not isinstance(payload, dict) or payload.get('userId') != user_id:
            raise ValueError('写入计划载荷的玩家身份不一致')
        if canonical(payload) != self.request_bytes:
            raise ValueError('写入请求与已批准计划的规范字节不一致')
        if set(payload) != {'userId', 'playlogId', 'loginDateTime', 'isEventMode',
                            'isFreePlay', 'userPlaylogList', 'upsertUserAll'}:
            raise ValueError('写入请求顶层字段集合不符合计划')
        if (type(self.login_id) is not int or self.login_id <= 0 or
                type(self.login_date_time) is not int or self.login_date_time <= 0 or
                type(payload.get('playlogId')) is not int or payload['playlogId'] != self.login_id or
                type(payload.get('loginDateTime')) is not int or
                payload['loginDateTime'] != self.login_date_time):
            raise ValueError('写入计划的登录流水或时间无效')
        if (payload['isEventMode'] is not False or payload['isFreePlay'] is not False or
                payload['userPlaylogList'] != []):
            raise ValueError('写入请求的游戏模式或成绩日志字段不符合计划')

        nodes = payload['upsertUserAll']
        if not isinstance(nodes, dict):
            raise ValueError('写入请求缺少账号节点对象')
        if (nodes.get('userMusicDetailList') != [] or
                nodes.get('isNewMusicDetailList') != ''):
            raise ValueError('账号物品写入不得夹带成绩明细')
        items = nodes.get('userItemList')
        if not isinstance(items, list) or not items:
            raise ValueError('写入请求缺少目标物品列表')
        if canonical(items) != self.expected_items_bytes:
            raise ValueError('写入物品与已批准计划的预期物品不一致')
        is_new = nodes.get('isNewItemList')
        if (not isinstance(is_new, str) or len(is_new) != len(items) or
                any(ch not in ('0', '1') for ch in is_new)):
            raise ValueError('写入请求的新物品标记无效')

        projected_list = nodes.get('userData')
        if not isinstance(projected_list, list) or len(projected_list) != 1:
            raise ValueError('写入请求必须且只能包含一个账号资料对象')
        projected = projected_list[0]
        if not isinstance(projected, dict):
            raise ValueError('写入请求的账号资料对象无效')
        try:
            baseline_profile = json.loads(self.baseline_profile_bytes)
        except (TypeError, ValueError) as error:
            raise ValueError('写入计划的账号资料基线不是有效 JSON') from error
        if not isinstance(baseline_profile, dict):
            raise ValueError('写入计划的账号资料基线必须是对象')
        if (type(projected.get('banState')) is not int or projected.get('banState') != 0 or
                type(baseline_profile.get('banState')) is not int or
                baseline_profile.get('banState') != 0):
            raise ValueError('写入计划的账号限制状态无效')
        baseline_data = baseline_profile.get('userData')
        if not isinstance(baseline_data, dict):
            raise ValueError('写入计划的账号资料基线缺少 userData')
        for key, value in baseline_data.items():
            if key in META:
                continue
            if key not in projected or canonical(projected[key]) != canonical(value):
                raise ValueError('写入计划改动了受保护的账号资料字段：' + str(key))


def _require_write_session(session):
    _require_session(session)
    if (type(getattr(session, 'login_id', None)) is not int or session.login_id <= 0 or
            type(getattr(session, 'login_date_time', None)) is not int or
            session.login_date_time <= 0):
        raise ValueError('账号物品写入需要有效的登录流水与登录时间')


def prepare_mile_grant(session, baseline, amount):
    _require_write_session(session)
    preview = preview_mile(baseline, amount)
    index = _preview_index(baseline, [ITEM_KIND_MILE])
    if preview['already_satisfied']:
        return dict(already_satisfied=True, state_hint='ALREADY_AT_CAP',
                    preview=preview, plan=None, payload=None, expected_items=[])
    existed = (ITEM_KIND_MILE, MILE_ITEM_ID) in index
    items = [dict(itemKind=ITEM_KIND_MILE, itemId=MILE_ITEM_ID,
                  stock=preview['target_stock'], isValid=True)]
    is_new = '0' if existed else '1'
    payload = build_item_upsert_payload(
        baseline, _session_context(session), session.user_id, session.login_id,
        session.login_date_time, items, is_new)
    plan = PreparedAccountItemUpdate(
        canonical(payload), canonical(baseline['profile']), session.user_id,
        session.login_id, session.login_date_time, 'grant_mile',
        canonical(items), approved=False)
    replace(plan, approved=True).validate_wire(API, payload, session.user_id)
    return dict(already_satisfied=False, state_hint='READY', preview=preview,
                plan=plan, payload=payload, expected_items=items)


def prepare_song_unlock(session, baseline, music_id, kinds, music_title=''):
    _require_write_session(session)
    preview = preview_song(baseline, music_id, kinds, music_title)
    index = _preview_index(baseline, [UNLOCK_KIND_MAP[k] for k in preview['kinds']])
    if preview['already_satisfied']:
        return dict(already_satisfied=True, state_hint='ALREADY_UNLOCKED',
                    preview=preview, plan=None, payload=None, expected_items=[])
    items = [dict(itemKind=UNLOCK_KIND_MAP[k], itemId=preview['music_id'],
                  stock=1, isValid=True) for k in preview['missing_kinds']]
    is_new = ''.join(
        '0' if (UNLOCK_KIND_MAP[k], preview['music_id']) in index else '1'
        for k in preview['missing_kinds'])
    payload = build_item_upsert_payload(
        baseline, _session_context(session), session.user_id, session.login_id,
        session.login_date_time, items, is_new)
    plan = PreparedAccountItemUpdate(
        canonical(payload), canonical(baseline['profile']), session.user_id,
        session.login_id, session.login_date_time, 'unlock_song',
        canonical(items), approved=False)
    replace(plan, approved=True).validate_wire(API, payload, session.user_id)
    return dict(already_satisfied=False, state_hint='READY', preview=preview,
                plan=plan, payload=payload, expected_items=items)


def _validate_write_action(action, params, expected_user_id):
    if action not in ('grant_mile', 'unlock_song'):
        raise ValueError('仅支持 grant_mile 或 unlock_song')
    if expected_user_id is not None and (type(expected_user_id) is not int or expected_user_id <= 0):
        raise ValueError('所选账号的玩家 ID 必须是正整数')
    if action == 'grant_mile':
        return validate_mile_params(params)
    return validate_unlock_params(params)


def _write_summary_identity(session):
    rpc = getattr(session, 'rpc', None)
    sources = []
    for owner in (session, rpc):
        if owner is None:
            continue
        sources.append(owner)
        for name in ('context', '_context', 'auth'):
            value = getattr(owner, name, None)
            if value is not None:
                sources.append(value)
    aliases = {
        'store_name': ('store_name', 'storeName', 'place_name'),
        'region_name': ('region_name', 'regionName'),
        'client_id_suffix': ('client_id_suffix', 'clientIdSuffix', 'client_suffix'),
    }
    identity = {}
    for key, names in aliases.items():
        value = None
        for source in sources:
            for name in names:
                if isinstance(source, dict):
                    candidate = source.get(name)
                else:
                    candidate = getattr(source, name, None)
                if candidate is not None:
                    value = candidate
                    break
            if value is not None:
                break
        identity[key] = '' if value is None else value
    if not identity['client_id_suffix']:
        for source in sources:
            for name in ('client_id', 'clientId'):
                cid = source.get(name) if isinstance(source, dict) else getattr(source, name, None)
                if cid:
                    identity['client_id_suffix'] = str(cid)[-4:]
                    break
            if identity['client_id_suffix']:
                break
    return identity


def _last_rpc_event(rpc):
    events = getattr(rpc, 'events', None)
    if not isinstance(events, (list, tuple)):
        return {}
    for event in reversed(events):
        if isinstance(event, dict) and event.get('api') == API:
            return event
    return {}


def _write_outcome_flag(error, event, names):
    for name in names:
        if isinstance(event, dict) and event.get(name) is not None:
            return event[name]
    for name in names:
        value = getattr(error, name, None)
        if value is not None:
            return value
    return None


def _write_return_code(response=None, event=None, error=None):
    if isinstance(response, dict):
        for name in ('returnCode', 'return_code'):
            if response.get(name) is not None:
                return response[name]
    if isinstance(event, dict):
        for name in ('return_code', 'returnCode'):
            if event.get(name) is not None:
                return event[name]
    if error is not None:
        for name in ('return_code', 'returnCode'):
            value = getattr(error, name, None)
            if value is not None:
                return value
    return None


def _classify_write_error(error, rpc):
    event = _last_rpc_event(rpc)
    allowed = ('WRITE_NOT_SENT', 'WRITE_OUTCOME_UNKNOWN',
               'RECEIPT_ACCEPTED_NOT_YET_VERIFIED')
    for name in ('state_before', 'write_state', 'state'):
        explicit = getattr(error, name, None)
        if explicit in allowed:
            return explicit, explicit == 'RECEIPT_ACCEPTED_NOT_YET_VERIFIED'
    sent = _write_outcome_flag(error, event, ('request_sent',))
    receipt_accepted = _write_outcome_flag(
        error, event, ('receipt_accepted', 'write_accepted'))
    code = _write_return_code(event=event, error=error)
    if sent is False:
        return 'WRITE_NOT_SENT', False
    if receipt_accepted is True:
        return 'RECEIPT_ACCEPTED_NOT_YET_VERIFIED', True
    if type(code) is int and code != 1:
        return 'SERVER_REJECTED', False
    return 'WRITE_OUTCOME_UNKNOWN', False


def apply_item_once(session, action, params, review, notify=lambda text: None,
                    directory=None, bind=None, expected_user_id=None):
    if action not in ('grant_mile', 'unlock_song'):
        raise ValueError('仅支持 grant_mile 或 unlock_song')
    if not callable(review):
        raise ValueError('账号物品写入需要可调用的确认回调')
    _require_session(session)
    if expected_user_id is not None:
        if type(expected_user_id) is not int or expected_user_id <= 0:
            raise ValueError('所选账号的玩家 ID 必须是正整数')
        if session.user_id != expected_user_id:
            raise ValueError('当前玩家身份与所选账号绑定不一致')
    if action == 'grant_mile':
        validated = validate_mile_params(params)
        item_kinds = [ITEM_KIND_MILE]
    else:
        validated = validate_unlock_params(params)
        item_kinds = [UNLOCK_KIND_MAP[k] for k in validated['kinds']]

    session.budget.require(120)
    notify('正在读取真实账号资料与物品库存；尚未写入……')
    baseline = read_item_baseline(session, item_kinds)
    official_name = str(baseline['profile']['userData'].get('userName') or '')
    if callable(bind):
        bind(session.user_id, official_name)
    if action == 'grant_mile':
        prep = prepare_mile_grant(session, baseline, validated['amount'])
    else:
        prep = prepare_song_unlock(
            session, baseline, validated['music_id'], validated['kinds'],
            validated['music_title'])
    preview = prep['preview']
    if action == 'grant_mile':
        target_label = '舞里程'
        before_summary = f"当前余额 {preview['baseline_stock']}"
        after_summary = (f"写入后目标库存 {preview['target_stock']}"
                         f"（本次增加 +{preview['actual_added']}）")
    else:
        target_label = validated['music_title'] or f"歌曲 #{validated['music_id']}"
        missing = preview['missing_kinds']
        unlocked = [k for k in validated['kinds'] if k not in missing]
        before_summary = '当前已解：' + ('、'.join(unlocked) or '无')
        after_summary = '计划写入解锁：' + ('、'.join(missing) or '无')
    common = dict(
        action=action, official_name=official_name,
        user_mask='…' + str(session.user_id)[-4:], target_label=target_label,
        before_summary=before_summary, after_summary=after_summary, preview=preview)
    if action == 'grant_mile':
        common.update(amount=preview['amount'], baseline_stock=preview['baseline_stock'],
                      target_stock=preview['target_stock'])
    else:
        common.update(music_id=preview['music_id'], music_title=preview['music_title'],
                      kinds=preview['kinds'], missing_kinds=preview['missing_kinds'])

    if prep['already_satisfied']:
        return {**common, 'state': prep['state_hint'], 'succeeded': False,
                'already_satisfied': True, 'write_attempted': False,
                'readback_verified': None}

    identity = _write_summary_identity(session)
    summary = dict(mode=WRITE_MODE, **common, store_name=identity['store_name'],
                   region_name=identity['region_name'],
                   client_id_suffix=identity['client_id_suffix'], write_count=1)
    session.budget.require(80)
    if review(summary, session.budget) is not True:
        return {**common, 'state': 'CANCELLED_BEFORE_WRITE', 'succeeded': False,
                'already_satisfied': False, 'write_attempted': False,
                'readback_verified': None}

    wait_for_write_window(session, notify)
    session.budget.require(160)
    notify('确认期间重新核对账号资料与物品库存；尚未写入……')
    fresh = read_item_baseline(session, item_kinds)
    if canonical(fresh) != canonical(baseline):
        raise ValueError('预览期间账号资料或物品库存发生变化；未写入，请重新读取')

    payload = prep['payload']
    plan = replace(prep['plan'], approved=True)
    plan.validate_wire(API, payload, session.user_id)
    target_directory = Path(directory or DIRECTORY)
    target_directory.mkdir(parents=True, exist_ok=True)
    record_path = target_directory / ('account-item-write-' + uuid.uuid4().hex + '.json')
    record = dict(mode=WRITE_MODE, action=action, state='WRITE_RESERVED',
                  user_mask=common['user_mask'], write_attempted=False,
                  return_code=None)
    encrypted_write(record_path, record, exclusive=True)

    notify('仅发送一次账号物品写入请求；不会自动重试……')
    response = None
    write_error = None
    accepted = False
    state_before = 'WRITE_NOT_SENT'
    try:
        response = session.rpc.call(
            API, payload, session.user_id, session.budget, account_item_update=plan)
    except Exception as error:
        write_error = error
        last_event = _last_rpc_event(session.rpc)
        sent = getattr(error, 'request_sent', None) if isinstance(error, ProtocolError) else None
        if (last_event and last_event.get('request_sent') is True) or sent is True:
            state_before = 'WRITE_OUTCOME_UNKNOWN'
        elif sent is False or isinstance(error, ValueError):
            state_before = 'WRITE_NOT_SENT'
        else:
            state_before, accepted = _classify_write_error(error, session.rpc)
        return_code = _write_return_code(event=last_event, error=error)
    else:
        return_code = _write_return_code(
            response=response, event=_last_rpc_event(session.rpc))
        if isinstance(response, dict) and type(response.get('returnCode')) is int:
            accepted = response['returnCode'] == 1
            state_before = 'RECEIPT_ACCEPTED_NOT_YET_VERIFIED' if accepted else 'SERVER_REJECTED'
        else:
            accepted = False
            state_before = 'WRITE_OUTCOME_UNKNOWN'
    write_attempted = state_before != 'WRITE_NOT_SENT'
    record.update(state=state_before, write_attempted=write_attempted,
                  return_code=return_code)
    if write_error is not None:
        record['error_type'] = type(write_error).__name__
    try:
        encrypted_write(record_path, record, exclusive=False)
    except Exception as save_error:
        record['record_save_error_type'] = type(save_error).__name__

    after_items = None
    verification = None
    readback_error_type = None
    if state_before != 'WRITE_NOT_SENT':
        try:
            session.budget.require(80)
            notify('只读回查真实物品库存；不再写入……')
            after_items = read_user_items(session, item_kinds)
            verification = verify_items(baseline['items'], after_items,
                                        prep['expected_items'])
        except Exception as error:
            readback_error_type = type(error).__name__
            after_items = None
            verification = None
    final_state = _fail_state(state_before, accepted, verification, state_before)
    readback_verified = (verification.get('verified')
                         if isinstance(verification, dict) else None)
    record.update(state=final_state, write_attempted=write_attempted,
                  accepted=accepted, return_code=return_code,
                  verification=verification, readback_verified=readback_verified)
    if readback_error_type is not None:
        record['readback_error_type'] = readback_error_type
    try:
        encrypted_write(record_path, record, exclusive=False)
    except Exception as save_error:
        record['record_save_error_type'] = type(save_error).__name__

    result = {**common, 'mode': WRITE_MODE, 'state': final_state,
              'succeeded': final_state == 'VERIFIED', 'already_satisfied': False,
              'write_attempted': write_attempted, 'return_code': return_code,
              'verification': verification, 'readback_verified': readback_verified,
              'protected_record': str(record_path)}
    if 'record_save_error_type' in record:
        result['record_save_error_type'] = record['record_save_error_type']
    if write_error is not None:
        result['error_type'] = type(write_error).__name__
        result['error'] = str(write_error)[:300]
    if readback_error_type is not None:
        result['readback_error_type'] = readback_error_type
    if action == 'grant_mile':
        if after_items is not None:
            index = _index_items(after_items)
            row = index.get((ITEM_KIND_MILE, MILE_ITEM_ID))
            result['after_stock'] = row['stock'] if row else 0
        elif state_before == 'WRITE_NOT_SENT':
            result['after_stock'] = preview['baseline_stock']
        else:
            result['after_stock'] = None
    else:
        result['written_kinds'] = (list(preview['missing_kinds'])
                                    if final_state == 'VERIFIED' else [])
    return result


def run_account_item_action(qr, consent, action, params, review, notify=lambda text: None,
                            cancel=lambda: False, bind=lambda uid, name: None,
                            expected_user_id=None, directory=None, evidence_dir=None):
    if consent is not True:
        raise ValueError('需要本人授权；未发送请求')
    if not callable(review):
        raise ValueError('账号物品写入需要可调用的确认回调')
    validated = _validate_write_action(action, params, expected_user_id)
    if _is_game_running():
        raise ValueError('请先正常退出游戏；未消耗登录码')
    context = ensure_context(notify)
    budget = QrBudget.from_qr(qr)
    budget.require(90)
    if cancel():
        raise ValueError('已取消，未交换登录码')

    from player_authorization import exchange, protect
    auth = exchange(qr, True, preflight_revision=WRITE_MODE)
    path = Path(auth['protected_record'])
    secret = json.loads(protect(path.read_bytes(), decrypt=True))
    with path.with_suffix('.used').open('x', encoding='utf-8') as marker:
        marker.write('Consumed once by ScoreDesk account-item write.\n')
    uid = secret.get('user_id')
    if secret.get('selected_profile') != 'cabinet-2' or type(uid) is not int or uid <= 0:
        raise ValueError('二维码认证结果缺少真实玩家身份；未登录')
    if expected_user_id is not None and uid != expected_user_id:
        raise ValueError('扫码身份与所选账号绑定不一致；未登录')

    rpc = OfficialRpc(context)
    session = PlayerSession(rpc, context, budget, uid, secret['token'], logout_type=1)
    report = dict(mode=WRITE_MODE, action=action, state='STOPPED_WITH_ERROR',
                  succeeded=False, already_satisfied=False, write_attempted=False,
                  readback_verified=None, user_mask='…' + str(uid)[-4:])
    try:
        with session:
            session.start(True)
            session.login_started_monotonic = time.monotonic()
            session.budget = OperationBudget(time.time() + 900)
            report.update(apply_item_once(
                session, action, validated, review, notify, directory=directory,
                bind=bind, expected_user_id=expected_user_id))
    except Exception as error:
        if report['state'] == 'STOPPED_WITH_ERROR':
            report['error_type'] = type(error).__name__
            report['error'] = str(error)[:300]
        else:
            report['logout_error_type'] = type(error).__name__
            if not report['state'].endswith('_LOGOUT_UNCONFIRMED'):
                report['state'] += '_LOGOUT_UNCONFIRMED'
    finally:
        report['logout_confirmed'] = session.state == 'CLOSED'
        if (not report['logout_confirmed'] and report['state'] != 'STOPPED_WITH_ERROR'
                and not report['state'].endswith('_LOGOUT_UNCONFIRMED')):
            report['state'] += '_LOGOUT_UNCONFIRMED'
        if any(isinstance(e, dict) and e.get('api') == API and e.get('request_sent') is True
               for e in rpc.events):
            report['write_attempted'] = True
            if report['state'] == 'STOPPED_WITH_ERROR':
                report['state'] = 'WRITE_OUTCOME_UNKNOWN'
        fields = ('api', 'request_sent', 'accepted_http_response', 'http_status',
                  'elapsed_ms', 'return_code')
        report['rpc_events'] = [
            {k: e[k] for k in fields if k in e} for e in rpc.events if isinstance(e, dict)]
        _save_public_evidence(report, evidence_dir, 'account-item-')
    return report
