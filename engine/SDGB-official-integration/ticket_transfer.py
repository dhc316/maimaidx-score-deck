"""Independent real-account ticket tool: normal QR login, one confirmed write, readback.

This module intentionally has no automatic login or automatic ticket submission.
Invalid inputs and an already-owned ticket stop before any write. Every write is
bound to the current normal player session and verified by GetUserChargeApi.
Song unlock is not implemented here.
"""
import copy
import json
import re
import subprocess
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from official_allnet import ROOT, PACKAGE, PROFILE_FILE, client_id
from official_player_session import OfficialRpc, PlayerSession, QrBudget, ProtocolError, DeadlineExceeded
from engine_command import python_command
from score_transfer import canonical

MODE = 'ACCOUNT_TICKET_V2'
API = 'UpsertUserChargelogApi'
TICKET_STOCK = 1
TICKET_VALID_DAYS = 90
WRITE_COOLDOWN_SECONDS = 45
MAX_CHARGE_ROWS = 10000
DIRECTORY = ROOT / 'private/account-tickets'
EVIDENCE = ROOT / 'evidence'

# Catalog metadata does not establish eligibility for limited-time tickets.
TICKET_CATALOG = {
    2: dict(name='区域前进速度 2 倍票', price=1, kind='paid'),
    3: dict(name='区域前进速度 3 倍票', price=2, kind='paid'),
    5: dict(name='区域前进速度 5 倍票', price=4, kind='paid'),
    10005: dict(name='活动区域前进速度 5 倍票 1', price=0, kind='event'),
    10105: dict(name='活动区域前进速度 5 倍票 2', price=0, kind='event'),
    10205: dict(name='活动区域前进速度 5 倍票 3', price=0, kind='event'),
    11001: dict(name='免费区域前进速度 1.5 倍票', price=0, kind='free'),
    30001: dict(name='联动特殊功能票', price=0, kind='link'),
    30002: dict(name='每周区域前进 2 倍票', price=0, kind='weekly'),
    30003: dict(name='旅行伙伴等级提升 5 倍票', price=0, kind='partner'),
}
# Read-only display names for expired/retired tickets if already present on an account.
LEGACY_TICKET_NAMES = {
    4: '区域前进速度 4 倍票（已移除）',
    6: '区域前进速度 6 倍票（已移除）',
}
TICKET_IDS = tuple(TICKET_CATALOG)
ISSUABLE_TICKET_IDS = TICKET_IDS
DEFAULT_TICKET_ID = 5
TICKET_KIND_LABELS = {
    'paid': '付费票', 'event': '活动票', 'free': '免费票', 'link': '联动票',
    'weekly': '每周票', 'partner': '旅行伙伴票',
}


def ticket_info(ticket_id):
    if type(ticket_id) is bool or not isinstance(ticket_id, int) or ticket_id not in TICKET_CATALOG:
        raise ValueError('不支持该票券编号；未发送任何请求')
    info = TICKET_CATALOG[ticket_id]
    return dict(id=ticket_id, name=info['name'], price=info['price'], kind=info['kind'],
                kind_label=TICKET_KIND_LABELS[info['kind']])


def _issuable_ticket(ticket_id):
    return ticket_info(ticket_id)

_PURCHASE_RE = re.compile(r'^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d$')
_VALID_RE = re.compile(r'^\d{4}-\d{2}-\d{2} 04:00:00$')
_HEX_RE = re.compile(r'^[0-9A-Fa-f]{11,32}$')


class OperationBudget(QrBudget):
    """Finite deadline for an already accepted game session, not QR validity."""

    def require(self, reserve=0):
        left = min(self.expires_utc - self.clock(), self.expires_monotonic - self.monotonic_clock())
        if left <= reserve:
            raise DeadlineExceeded('本次已登录的账号工具操作超时，停止并正常退出；不会复用登录码')
        return left


def local_readiness():
    """Offline checks only. Never sends a player login or ticket request."""
    if not PROFILE_FILE.is_file():
        raise ValueError('请先在设备与设置中保存要使用的机台')
    profiles = json.loads(PROFILE_FILE.read_text(encoding='utf-8'))
    profile = next((p for p in profiles.get('profiles', []) if p.get('profile_id') == 'cabinet-2'), None)
    if not profile:
        raise ValueError('未找到所选机台的正常联网配置')
    cid = client_id(str(profile.get('keychip', '')))
    try:
        from official_game_readonly import local_parameters
        local_parameters()
    except Exception as error:
        raise ValueError('游戏通信参数检查失败：' + str(error)) from error
    return dict(profile_id='cabinet-2', client_id=cid, package=str(PACKAGE))


def latest_context():
    files = sorted((ROOT / 'evidence').glob('*-health-*.json'))
    if not files or not 0 <= time.time() - files[-1].stat().st_mtime < 1200:
        raise ValueError('机台联网检查已过期；先刷新，不消耗登录码')
    from official_player_session import MachineContext
    return MachineContext.from_health(json.loads(files[-1].read_text(encoding='utf-8')))


def _is_game_running():
    import psutil
    for proc in psutil.process_iter(['name']):
        try:
            info = getattr(proc, 'info', None)
            name = info.get('name') if isinstance(info, dict) else proc.name()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
        if isinstance(name, str) and name.lower() == 'sinmai.exe':
            return True
    return False


def ensure_context(notify=lambda text: None):
    """Return a fresh normal machine context, running an offline-to-player healthcheck if needed."""
    local_readiness()
    try:
        return latest_context()
    except (ValueError, FileNotFoundError, KeyError, json.JSONDecodeError, OSError):
        notify('刷新所选机台正常联网状态；不登录玩家、不写票券……')
        cmd = python_command([str(ROOT / 'live_healthcheck.py'), '--live'])
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, encoding='utf-8', errors='replace',
                              timeout=190, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        log = dict(command=cmd, exit_code=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
        target = Path(EVIDENCE); target.mkdir(parents=True, exist_ok=True)
        evidence = target / ('account-ticket-connectivity-' + uuid.uuid4().hex + '.json')
        evidence.write_text(json.dumps(log, ensure_ascii=False, indent=2), encoding='utf-8')
        if proc.returncode:
            raise ValueError('机台联网检查失败，没有交换登录码；详见 engine/evidence/' + evidence.name)
        return latest_context()


def require_ready():
    local_readiness()
    latest_context()
    return dict(mode=MODE, stock=TICKET_STOCK, valid_days=TICKET_VALID_DAYS,
                tickets=[ticket_info(tid) for tid in ISSUABLE_TICKET_IDS])


def scan_charge_list(response, user_id):
    if not isinstance(response, dict):
        raise ProtocolError('票券列表返回值不是对象', reason_code='NON_OBJECT_RESPONSE')
    if type(response.get('userId')) is not int or response['userId'] != user_id:
        raise ProtocolError('票券列表响应身份不匹配', reason_code='UID_MISMATCH_OR_NULL')
    rows = response.get('userChargeList')
    if rows is None:
        if type(response.get('length')) is int and response['length'] == 0:
            return []
        raise ProtocolError('票券列表缺失或长度无效', reason_code='CHARGE_LIST_MISSING')
    if (not isinstance(rows, list) or len(rows) > MAX_CHARGE_ROWS or
            ('length' in response and (type(response['length']) is not int or response['length'] != len(rows)))):
        raise ProtocolError('票券列表类型或数量异常', reason_code='CHARGE_LIST_INVALID')
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            raise ProtocolError('票券列表项不是对象', reason_code='CHARGE_ROW_INVALID')
        charge_id, stock = row.get('chargeId'), row.get('stock')
        if type(charge_id) is not int or charge_id <= 0 or type(stock) is not int or stock < 0:
            raise ProtocolError('票券列表项编号或库存无效', reason_code='CHARGE_ROW_INVALID')
        for key in ('purchaseDate', 'validDate'):
            if key in row and not isinstance(row[key], str):
                raise ProtocolError('票券列表日期字段类型无效', reason_code='CHARGE_ROW_INVALID')
        clean.append(copy.deepcopy(row))
    return clean


def read_charges(session):
    value = session.rpc.call('GetUserChargeApi', {'userId': session.user_id}, session.user_id, session.budget)
    return scan_charge_list(value, session.user_id)


def read_profile(session):
    value = session.rpc.call('GetUserDataApi', {'userId': session.user_id}, session.user_id, session.budget)
    if not isinstance(value, dict):
        raise ProtocolError('用户资料响应不是对象', reason_code='NON_OBJECT_RESPONSE')
    if type(value.get('userId')) is not int or value['userId'] != session.user_id:
        raise ProtocolError('用户资料响应身份不匹配', reason_code='UID_MISMATCH_OR_NULL')
    if type(value.get('banState')) is not int or value['banState'] != 0 or not isinstance(value.get('userData'), dict) or not value['userData']:
        raise ProtocolError('账号资料不完整或受限；未写入票券', reason_code='PROFILE_INCOMPLETE')
    user = value['userData']
    for key in ('playCount', 'playerRating'):
        if type(user.get(key)) is not int or user[key] < 0:
            raise ProtocolError('账号资料缺少有效的 ' + key + '；未写入票券', reason_code='PROFILE_FIELD_INVALID')
    return value


def read_baseline(session):
    return dict(profile=read_profile(session), charges=read_charges(session))


def write_cooldown_remaining(session, now=None, cooldown=WRITE_COOLDOWN_SECONDS):
    started = getattr(session, 'login_started_monotonic', None)
    if started is None:
        return 0.0
    current = time.monotonic() if now is None else now
    return max(0.0, float(cooldown) - (current - float(started)))


def wait_for_write_window(session, notify=lambda text: None, sleep=time.sleep, monotonic=time.monotonic):
    """Observed client/server behavior needs a short post-login delay before charging."""
    last_bucket = None
    while True:
        remaining = write_cooldown_remaining(session, now=monotonic())
        if remaining <= 0:
            return
        session.budget.require(60)
        bucket = int(remaining + 0.999) // 5
        if bucket != last_bucket:
            notify(f'登录后写入冷却中：约 {int(remaining + 0.999)} 秒后再发送；尚未写入……')
            last_bucket = bucket
        sleep(min(1.0, remaining))


def ticket_dates(now_epoch, timezone_offset):
    """Match the installed 1.55 client: purchase yyyy-MM-dd HH:mm:ss.f, valid = local-4h+90d at 04:00."""
    if type(now_epoch) not in (int,float) or not 0 < now_epoch < 253402300800 - (TICKET_VALID_DAYS+1)*86400:
        raise ValueError('当前时间无效')
    offset = timezone_offset
    if type(offset) is not int or not -24 * 3600 < offset < 24 * 3600:
        raise ValueError('机台时区偏移无效')
    tz = timezone(timedelta(seconds=offset))
    now = datetime.fromtimestamp(float(now_epoch), tz)
    purchase = now.strftime('%Y-%m-%d %H:%M:%S.') + str(now.microsecond // 100000)
    valid = (now - timedelta(hours=4) + timedelta(days=TICKET_VALID_DAYS)).strftime('%Y-%m-%d 04:00:00')
    return purchase, valid


def build_payload(user_id, profile_response, context, login_date_time, purchase_date, valid_date, ticket_id=DEFAULT_TICKET_ID):
    if type(user_id) is not int or user_id <= 0:
        raise ValueError('玩家身份无效')
    ticket = _issuable_ticket(ticket_id)
    if type(login_date_time) is not int or login_date_time <= 0:
        raise ValueError('缺少正常登录时间，不能构造票券请求')
    if not isinstance(profile_response, dict) or not isinstance(profile_response.get('userData'), dict):
        raise ValueError('账号资料基线无效')
    user = profile_response['userData']
    play_count, rating = user.get('playCount'), user.get('playerRating')
    if type(play_count) is not int or play_count < 0 or type(rating) is not int or rating < 0:
        raise ValueError('账号资料中的次数或 Rating 无效')
    place_id, region_id, cid = context.place_id, context.region_id, context.client_id
    if type(place_id) is not int or place_id <= 0 or type(region_id) is not int or region_id < 0:
        raise ValueError('机台地区或门店编号无效')
    if not isinstance(cid, str) or not _HEX_RE.fullmatch(cid):
        raise ValueError('机台 clientId 无效')
    if not isinstance(purchase_date, str) or not _PURCHASE_RE.fullmatch(purchase_date):
        raise ValueError('购买时间格式无效')
    if not isinstance(valid_date, str) or not _VALID_RE.fullmatch(valid_date):
        raise ValueError('有效日期格式无效')
    return {
        'userId': user_id,
        'userChargelog': {
            'chargeId': ticket['id'],
            'price': ticket['price'],
            'purchaseDate': purchase_date,
            'playCount': play_count,
            'playerRating': rating,
            'placeId': place_id,
            'regionId': region_id,
            'clientId': cid,
        },
        'userCharge': {
            'chargeId': ticket['id'],
            'stock': TICKET_STOCK,
            'purchaseDate': purchase_date,
            'validDate': valid_date,
        },
        'loginDateTime': login_date_time,
    }


@dataclass(frozen=True)
class PreparedTicketGrant:
    request_bytes: bytes
    user_id: int
    ticket_id: int
    login_date_time: int
    purchase_date: str
    valid_date: str
    approved: bool = False

    @property
    def payload(self):
        return json.loads(self.request_bytes)

    def validate_wire(self, api, payload, user_id):
        if self.approved is not True:
            raise ValueError('缺少本人最终确认，未发送票券写入')
        if (api != API or type(user_id) is not int or user_id <= 0 or type(self.user_id) is not int
                or user_id != self.user_id or not isinstance(payload, dict)
                or type(payload.get('userId')) is not int or payload['userId'] != user_id):
            raise ValueError('票券写入接口或玩家身份不一致')
        if canonical(payload) != self.request_bytes:
            raise ValueError('票券写入请求在确认后发生变化')
        if set(payload) != {'userId', 'userChargelog', 'userCharge', 'loginDateTime'}:
            raise ValueError('票券写入请求包含未授权字段')
        if type(self.login_date_time) is not int or type(payload['loginDateTime']) is not int or payload['loginDateTime'] != self.login_date_time or payload['loginDateTime'] <= 0:
            raise ValueError('票券写入缺少当前正常登录绑定')
        log = payload['userChargelog']; charge = payload['userCharge']
        if set(log) != {'chargeId', 'price', 'purchaseDate', 'playCount', 'playerRating', 'placeId', 'regionId', 'clientId'}:
            raise ValueError('票券流水字段范围不一致')
        if set(charge) != {'chargeId', 'stock', 'purchaseDate', 'validDate'}:
            raise ValueError('票券库存字段范围不一致')
        ticket = _issuable_ticket(self.ticket_id)
        if type(log['chargeId']) is not int or log['chargeId'] != ticket['id'] or type(charge['chargeId']) is not int or charge['chargeId'] != ticket['id']:
            raise ValueError('只允许办理已选择的票券')
        if type(log['price']) is not int or log['price'] != ticket['price']:
            raise ValueError('票券价格字段与官方 creditNum 不一致')
        if type(charge['stock']) is not int or charge['stock'] != TICKET_STOCK:
            raise ValueError('票券库存字段超出本工具范围')
        if type(log['playCount']) is not int or log['playCount'] < 0 or type(log['playerRating']) is not int or log['playerRating'] < 0:
            raise ValueError('票券流水中的账号数据无效')
        if type(log['placeId']) is not int or log['placeId'] <= 0 or type(log['regionId']) is not int or log['regionId'] < 0 or not isinstance(log['clientId'], str) or not _HEX_RE.fullmatch(log['clientId']):
            raise ValueError('票券流水中的机台信息无效')
        if log['purchaseDate'] != self.purchase_date or charge['purchaseDate'] != self.purchase_date or not _PURCHASE_RE.fullmatch(self.purchase_date):
            raise ValueError('购买时间字段不一致')
        if charge['validDate'] != self.valid_date or not _VALID_RE.fullmatch(self.valid_date):
            raise ValueError('有效日期字段不一致')


def held_ticket_summary(charges):
    held = []
    for row in charges:
        if row.get('stock', 0) > 0:
            cid = row.get('chargeId'); info = TICKET_CATALOG.get(cid, {})
            name = info.get('name') or LEGACY_TICKET_NAMES.get(cid) or ('功能票 #' + str(cid))
            held.append(dict(chargeId=cid, name=name,
                             stock=row.get('stock'), validDate=row.get('validDate', '')))
    return held


def prepare_ticket(session, baseline, now_epoch, ticket_id=DEFAULT_TICKET_ID):
    if not getattr(session, 'owns_session', False) or session.state != 'LOGGED_IN':
        raise ValueError('必须使用本工具刚刚正常登录的真实玩家会话')
    if type(session.login_id) is not int or session.login_id <= 0 or type(session.login_date_time) is not int or session.login_date_time <= 0:
        raise ValueError('缺少当前会话的 loginId 或 loginDateTime')
    ticket = _issuable_ticket(ticket_id)
    held = held_ticket_summary(baseline['charges'])
    if held:
        target_held = [row for row in baseline['charges'] if row.get('chargeId') == ticket['id'] and row.get('stock', 0) > 0]
        active_stock = sum(row.get('stock', 0) for row in target_held)
        target = copy.deepcopy(target_held[0]) if target_held else None
        return dict(already_owned=bool(target_held), blocked_by_existing_ticket=True,
                    baseline_stock=active_stock, target=target, held=held, plan=None)
    purchase_date, valid_date = ticket_dates(now_epoch, session.context.timezone_offset)
    payload = build_payload(session.user_id, baseline['profile'], session.context, session.login_date_time,
                            purchase_date, valid_date, ticket['id'])
    plan = PreparedTicketGrant(canonical(payload), session.user_id, ticket['id'], session.login_date_time,
                               purchase_date, valid_date, approved=False)
    return dict(already_owned=False, blocked_by_existing_ticket=False, baseline_stock=0, target=None,
                held=[], plan=plan, purchase_date=purchase_date, valid_date=valid_date, payload=payload)


def verify_charges(before, after, plan):
    target_id = plan.ticket_id
    target_rows = [row for row in after if row.get('chargeId') == target_id]
    total_target_stock = sum(row.get('stock', 0) for row in target_rows)
    target_exact = (total_target_stock == TICKET_STOCK and any(
        row.get('stock') == TICKET_STOCK and row.get('purchaseDate') == plan.purchase_date and row.get('validDate') == plan.valid_date
        for row in target_rows))
    other_before = sorted([row for row in before if row.get('chargeId') != target_id], key=canonical)
    other_after = sorted([row for row in after if row.get('chargeId') != target_id], key=canonical)
    unrelated = canonical(other_before) == canonical(other_after)
    return dict(target_exact=target_exact, unrelated_charges_unchanged=unrelated,
                total_target_stock=total_target_stock, target_rows=copy.deepcopy(target_rows),
                verified=target_exact and unrelated)


def encrypted_write(path, value, exclusive=False):
    from player_authorization import protect
    data = protect(canonical(value))
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    if exclusive:
        with path.open('xb') as file:
            file.write(data); file.flush(); __import__('os').fsync(file.fileno())
    else:
        from atomic_storage import atomic_bytes
        atomic_bytes(path, data)


def _fail_state(state, accepted, verification, state_before_write):
    if accepted and verification and verification.get('verified'):
        return 'VERIFIED'
    if accepted:
        return 'ACCEPTED_READBACK_NOT_VERIFIED'
    if verification and verification.get('verified'):
        if state_before_write == 'SERVER_REJECTED':
            return 'READBACK_MATCHES_RECEIPT_REJECTED'
        if state_before_write == 'WRITE_OUTCOME_UNKNOWN':
            return 'READBACK_MATCHES_UNCERTAIN_WRITE'
    if state_before_write in ('WRITE_NOT_SENT', 'SERVER_REJECTED', 'WRITE_OUTCOME_UNKNOWN'):
        return state_before_write
    return 'WRITE_OUTCOME_UNKNOWN'


def apply_once(session, review, notify=lambda text: None, directory=None, bind=None,
               expected_user_id=None, ticket_id=DEFAULT_TICKET_ID):
    info = _issuable_ticket(ticket_id)
    if not callable(review):
        raise ValueError('需要本人最终确认；未发送票券写入')
    if not getattr(session, 'owns_session', False) or session.state != 'LOGGED_IN':
        raise ValueError('必须使用本工具刚刚正常登录的真实玩家会话')
    if expected_user_id is not None and session.user_id != expected_user_id:
        raise ValueError('当前登录玩家与所选账号绑定不一致；未写入')
    session.budget.require(120)
    notify('正在读取真实账号资料与现有票券；尚未写入……')
    baseline = read_baseline(session)
    official_name = str(baseline['profile']['userData'].get('userName') or '')
    if callable(bind):
        bind(session.user_id, official_name)
    prep = prepare_ticket(session, baseline, session.budget.clock(), info['id'])
    common = dict(ticket_id=info['id'], ticket_name=info['name'], ticket_kind=info['kind'],
                  ticket_kind_label=info['kind_label'], price=info['price'],
                  official_name=official_name, user_mask='…' + str(session.user_id)[-4:],
                  baseline_stock=prep['baseline_stock'])
    if prep['already_owned']:
        target = prep['target']
        return {**common, 'state': 'ALREADY_HAS_TICKET', 'ticket_granted': False, 'already_owned': True,
                'blocked_by_existing_ticket': True, 'ticket_write_attempted': False,
                'after_stock': prep['baseline_stock'], 'held_tickets': prep['held'],
                'purchase_date': target.get('purchaseDate'), 'valid_date': target.get('validDate'),
                'verification': dict(target_already_present=True, total_target_stock=prep['baseline_stock'],
                                     held_tickets=prep['held']),
                'readback_verified': None}
    if prep['blocked_by_existing_ticket']:
        return {**common, 'state': 'ACCOUNT_HAS_OTHER_TICKET', 'ticket_granted': False, 'already_owned': False,
                'blocked_by_existing_ticket': True, 'ticket_write_attempted': False,
                'after_stock': 0, 'held_tickets': prep['held'],
                'purchase_date': None, 'valid_date': None,
                'verification': dict(other_ticket_held=True, held_tickets=prep['held']),
                'readback_verified': None}
    plan = prep['plan']; payload = prep['payload']
    summary = dict(mode=MODE, action='grant_ticket', **common, quantity=TICKET_STOCK,
                   valid_days=TICKET_VALID_DAYS, expected_stock=TICKET_STOCK,
                   purchase_date=prep['purchase_date'], valid_date=prep['valid_date'],
                   store_name=getattr(session.context, 'place_name', '') or '',
                   region_name=getattr(session.context, 'region_name', '') or '',
                   client_id_suffix=str(session.context.client_id)[-4:],
                   existing_charge_count=len(baseline['charges']), write_count=1,
                   notes=['账号已持有任意功能票时不写入', '仅提交一次',
                          '写入后以 GetUserChargeApi 回读为准', '不自动重试'])
    session.budget.require(80)
    if review(summary, session.budget) is not True:
        return {**common, 'state': 'CANCELLED_BEFORE_WRITE', 'ticket_granted': False, 'already_owned': False,
                'blocked_by_existing_ticket': False, 'ticket_write_attempted': False,
                'after_stock': 0, 'expected_stock': TICKET_STOCK,
                'purchase_date': prep['purchase_date'], 'valid_date': prep['valid_date']}
    wait_for_write_window(session, notify)
    session.budget.require(160)
    notify('确认期间重新核对账号资料与票券列表；尚未写入……')
    fresh = read_baseline(session)
    if canonical(fresh) != canonical(baseline):
        raise ValueError('预览期间账号资料或票券列表发生变化；未写入，请重新读取')
    plan = replace(plan, approved=True)
    plan.validate_wire(API, payload, session.user_id)
    folder = Path(directory or DIRECTORY); folder.mkdir(parents=True, exist_ok=True)
    path = folder / ('ticket-' + uuid.uuid4().hex + '.dpapi')
    record = dict(state='WRITE_RESERVED', mode=MODE, request=payload, baseline=baseline, summary=summary,
                  reserved_utc=time.time())
    encrypted_write(path, record, exclusive=True)
    notify('仅发送一次票券写入请求；不会自动重试……')
    reply = None; write_error = None; state_before = 'WRITE_RESERVED'
    try:
        reply = session.rpc.call(API, payload, session.user_id, session.budget, ticket_update=plan)
        record['receipt'] = reply
        if isinstance(reply, dict) and type(reply.get('returnCode')) is int:
            accepted = reply['returnCode'] == 1
            state_before = 'RECEIPT_ACCEPTED_NOT_YET_VERIFIED' if accepted else 'SERVER_REJECTED'
        else:
            accepted = False
            state_before = 'WRITE_OUTCOME_UNKNOWN'
    except Exception as error:
        accepted = False
        last_event = next((e for e in reversed(getattr(session.rpc, 'events', []))
                           if isinstance(e, dict) and e.get('api') == API), None)
        sent = (last_event and last_event.get('request_sent') is True) or (
            isinstance(error, ProtocolError) and error.request_sent)
        state_before = 'WRITE_OUTCOME_UNKNOWN' if sent or not isinstance(error, (ValueError, ProtocolError)) else 'WRITE_NOT_SENT'
        write_error = error
        record.update(state=state_before, error_type=type(error).__name__, error=str(error)[:300])
    record['state'] = state_before
    try:
        encrypted_write(path, record)
    except Exception as save_error:
        record['record_save_error_type'] = type(save_error).__name__
    after = None; verification = None
    if state_before != 'WRITE_NOT_SENT':
        try:
            session.budget.require(80)
            notify('只读回查真实票券列表；不再写入……')
            after = read_charges(session)
            verification = verify_charges(baseline['charges'], after, plan)
            record.update(after_charges=after, verification=verification)
        except Exception as error:
            record['readback_error_type'] = type(error).__name__
            record['readback_error'] = str(error)[:300]
            verification = None
    final_state = _fail_state(state_before, accepted, verification, state_before)
    record['state'] = final_state
    try:
        encrypted_write(path, record)
    except Exception as save_error:
        record['record_save_error_type'] = type(save_error).__name__
    success = final_state == 'VERIFIED'
    result = {**common, 'state': final_state, 'ticket_granted': success, 'already_owned': False,
              'blocked_by_existing_ticket': False,
              'ticket_write_attempted': any(isinstance(e, dict) and e.get('api') == API and e.get('request_sent')
                                            for e in getattr(session.rpc, 'events', [])),
              'expected_stock': TICKET_STOCK, 'after_stock': verification.get('total_target_stock') if verification else None,
              'purchase_date': plan.purchase_date, 'valid_date': plan.valid_date,
              'return_code': reply.get('returnCode') if isinstance(reply, dict) else None,
              'verification': verification, 'readback_verified': bool(verification and verification.get('verified')),
              'protected_record': str(path)}
    if 'record_save_error_type' in record:
        result['record_save_error_type'] = record['record_save_error_type']
    if isinstance(reply, dict):
        result['save_response'] = {k: reply.get(k) for k in ('returnCode', 'statusCode') if k in reply}
    if write_error is not None:
        result.update(error_type=type(write_error).__name__, error=str(write_error)[:300])
    elif 'readback_error' in record:
        result.update(error_type=record.get('readback_error_type'), error='回读失败：' + record.get('readback_error', ''))
    return result

def run_ticket_grant(qr, consent, review, notify=lambda text: None, cancel=lambda: False,
                     bind=lambda uid, name: None, expected_user_id=None, directory=None, evidence_dir=None,
                     ticket_id=DEFAULT_TICKET_ID):
    from player_authorization import exchange, protect
    if consent is not True or not callable(review):
        raise ValueError('需要本人授权及最终确认；未发送请求')
    if expected_user_id is not None and (type(expected_user_id) is not int or expected_user_id <= 0):
        raise ValueError('所选账号的玩家 ID 必须是正整数；未发送请求')
    info = _issuable_ticket(ticket_id)
    if _is_game_running():
        raise ValueError('请先正常退出游戏；未消耗登录码')
    context = ensure_context(notify)
    require_ready()
    budget = QrBudget.from_qr(qr)
    budget.require(90)
    if callable(cancel) and cancel():
        raise ValueError('已取消，未交换登录码')
    notify('正在用原通信库验证新鲜登录码；尚未登录或写入……')
    auth = exchange(qr, True, preflight_revision=MODE)
    path = Path(auth['protected_record'])
    secret = json.loads(protect(path.read_bytes(), decrypt=True))
    with path.with_suffix('.used').open('x', encoding='utf-8') as file:
        file.write('Consumed once by ScoreDesk account ticket tool.\n')
    if secret.get('selected_profile') != 'cabinet-2' or type(secret.get('user_id')) is not int or secret['user_id'] <= 0:
        raise ValueError('二维码认证结果缺少真实玩家身份；未登录或写入')
    if expected_user_id is not None and secret['user_id'] != expected_user_id:
        raise ValueError('扫码身份与所选账号绑定不一致；未登录或写入')
    rpc = OfficialRpc(context)
    session = PlayerSession(rpc, context, budget, secret['user_id'], secret['token'], logout_type=1)
    report = dict(mode=MODE, action='grant_ticket', ticket_id=info['id'], ticket_name=info['name'],
                  ticket_kind=info['kind'], ticket_kind_label=info['kind_label'], price=info['price'],
                  user_mask='…' + str(secret['user_id'])[-4:], ticket_granted=False, ticket_write_attempted=False,
                  player_login_started=False, logout_confirmed=False, selected_profile='cabinet-2',
                  store_name=getattr(context, 'place_name', '') or '')
    try:
        with session:
            notify('正在建立正常玩家会话；已有会话或限制时停止，不踢号……')
            report['player_login_started'] = True
            login_response = session.start(True)
            report['login_id_present'] = type(session.login_id) is int and session.login_id > 0
            report['login_date_time_present'] = type(session.login_date_time) is int and session.login_date_time > 0
            report['qr_expiry_unchanged'] = budget.expires_utc
            # Normal login succeeded. Keep a finite operation window for review/cleanup.
            session.login_started_monotonic = time.monotonic()
            session.budget = OperationBudget(time.time() + 900)
            report.update(apply_once(session, review, notify, directory=directory, bind=bind,
                                     expected_user_id=expected_user_id, ticket_id=info['id']))
    except Exception as error:
        if report.get('ticket_granted'):
            report.update(state='VERIFIED_LOGOUT_UNCONFIRMED', logout_error_type=type(error).__name__, error=str(error)[:300])
        elif report.get('already_owned'):
            report.update(state='ALREADY_HAS_TICKET_LOGOUT_UNCONFIRMED', logout_error_type=type(error).__name__, error=str(error)[:300])
        elif report.get('blocked_by_existing_ticket'):
            report.update(state='ACCOUNT_HAS_OTHER_TICKET_LOGOUT_UNCONFIRMED', logout_error_type=type(error).__name__, error=str(error)[:300])
        elif report.get('state') in (
            'SERVER_REJECTED', 'WRITE_OUTCOME_UNKNOWN', 'ACCEPTED_READBACK_NOT_VERIFIED',
            'READBACK_MATCHES_RECEIPT_REJECTED', 'READBACK_MATCHES_UNCERTAIN_WRITE',
            'CANCELLED_BEFORE_WRITE', 'WRITE_NOT_SENT',
        ):
            report['logout_error_type'] = type(error).__name__
        else:
            report.update(state='STOPPED_WITH_ERROR', error_type=type(error).__name__, error=str(error)[:300])
    finally:
        report['logout_confirmed'] = session.state == 'CLOSED'
        report['logout_required_but_unconfirmed'] = bool(session.owns_session or session.state in ('LOGIN_OUTCOME_UNKNOWN', 'LOGOUT_UNCONFIRMED'))
        report['session_final_state'] = session.state
        report['rpc_events'] = rpc.events
        report['player_login_started'] = any(isinstance(e, dict) and e.get('api') == 'UserLoginApi' and e.get('request_sent') for e in rpc.events)
        report['ticket_write_attempted'] = any(isinstance(e, dict) and e.get('api') == API and e.get('request_sent') for e in rpc.events)
        if report['ticket_write_attempted'] and report.get('state') == 'STOPPED_WITH_ERROR':
            report['state'] = 'WRITE_OUTCOME_UNKNOWN'
        state = report.get('state')
        if not report['logout_confirmed']:
            if state == 'VERIFIED':
                report['state'] = 'VERIFIED_LOGOUT_UNCONFIRMED'
            elif state == 'ALREADY_HAS_TICKET':
                report['state'] = 'ALREADY_HAS_TICKET_LOGOUT_UNCONFIRMED'
            elif state == 'ACCOUNT_HAS_OTHER_TICKET':
                report['state'] = 'ACCOUNT_HAS_OTHER_TICKET_LOGOUT_UNCONFIRMED'
            elif state == 'CANCELLED_BEFORE_WRITE':
                report['state'] = 'CANCELLED_LOGOUT_UNCONFIRMED'
        public_report = {k: v for k, v in report.items()
                         if k not in ('protected_record', 'official_name', 'held_tickets')}
        verification = report.get('verification')
        if isinstance(verification, dict):
            public_report['verification'] = {
                key: verification[key]
                for key in ('verified', 'target_exact', 'unrelated_charges_unchanged',
                            'unrelated_unchanged', 'total_target_stock', 'target_already_present',
                            'other_ticket_held')
                if type(verification.get(key)) in (bool, int)
            }
        try:
            target = Path(evidence_dir or EVIDENCE)
            target.mkdir(parents=True, exist_ok=True)
            output = target / ('account-ticket-' + uuid.uuid4().hex + '.json')
            output.write_text(json.dumps(public_report, ensure_ascii=False, indent=2), encoding='utf-8')
        except OSError as error:
            report['evidence_write_error_type'] = type(error).__name__
        else:
            report['public_evidence'] = str(output)
    return report
