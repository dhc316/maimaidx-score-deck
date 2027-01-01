# Adapted from the user-provided SDGB_usefultool backend; see ORIGIN.md.
"""Persistent local save management. No game transport or network code is used."""
import hashlib
import json
import time
from datetime import datetime, timezone
from uuid import UUID
from flask import has_app_context, current_app
from sqlalchemy.exc import IntegrityError
from . import settings
from .dbmodels import db, User, UserItem, LocalTicket, LocalSongUnlock, LocalOperation
from .locking import player_operation
from .cached_records import catalog_data

TICKETS = {
    2: '区域前进速度 2 倍票', 3: '区域前进速度 3 倍票',
    5: '区域前进速度 5 倍票',
    10005: '活动区域前进速度 5 倍票 1',
    10105: '活动区域前进速度 5 倍票 2',
    10205: '活动区域前进速度 5 倍票 3',
    11001: '免费区域前进速度 1.5 倍票',
    30001: '联动特殊功能票',
    30002: '每周区域前进 2 倍票',
    30003: '旅行伙伴等级提升 5 倍票',
}
LEGACY_TICKETS = {
    4: '区域前进速度 4 倍票（已移除）',
    6: '区域前进速度 6 倍票（已移除）',
}
MILE_ITEM_KIND = 13
MILE_ITEM_ID = 1
MAX_MILE_STOCK = 99999
UNLOCK_KINDS = {'music': 5, 'master': 6, 'remaster': 7}


class LocalActionError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def require_local():
    mode = current_app.config.get('ARCHIVE_MODE', settings.mode) if has_app_context() else settings.mode
    if mode not in {'local', 'demo'}:
        raise LocalActionError('该操作仅支持本地存档模式', 403)


def integer(value, name, minimum, maximum):
    if isinstance(value, bool):
        raise LocalActionError(name + '必须是整数')
    try:
        number = int(value)
    except (ValueError, TypeError):
        raise LocalActionError(name + '必须是整数')
    if str(number) != str(value) or not minimum <= number <= maximum:
        raise LocalActionError(name + f'应在 {minimum} 到 {maximum} 之间')
    return number


def request_id(value):
    try:
        if not isinstance(value, str):
            raise ValueError
        parsed = UUID(value)
        if str(parsed) != value.lower():
            raise ValueError
        return str(parsed)
    except (ValueError, AttributeError):
        raise LocalActionError('缺少有效的操作编号，请重新提交')


def _date(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _mirror_item(user_id, kind, identity, stock, stamp):
    row = UserItem.query.filter_by(userId=user_id, itemKind=kind, itemId=identity).first()
    if row is None:
        row = UserItem(userId=user_id, itemKind=kind, itemId=identity)
        db.session.add(row)
    row.stock, row.isValid, row.updateTime = stock, stock > 0, stamp


def _apply(user_id, action, payload, operation_id, mutate):
    require_local()
    operation_id = request_id(operation_id)
    digest = hashlib.sha256(json.dumps({'action': action, **payload}, sort_keys=True, separators=(',', ':')).encode()).hexdigest()

    def replay(row):
        if row.payloadHash != digest or row.action != action:
            raise LocalActionError('此操作编号已用于不同参数，请重新提交', 409)
        return {**row.result, 'replayed': True}

    with player_operation(user_id):
        try:
            previous = LocalOperation.query.filter_by(userId=user_id, requestId=operation_id).first()
            if previous:
                return replay(previous)
            if db.session.get(User, user_id) is None:
                raise LocalActionError('请先初始化或同步本地存档', 409)
            stamp = int(time.time())
            result = {**mutate(stamp), 'operationId': operation_id, 'createdAt': stamp}
            db.session.add(LocalOperation(userId=user_id, requestId=operation_id, action=action,
                payloadHash=digest, payload=payload, result=result, createdAt=stamp))
            db.session.commit()
            return {**result, 'replayed': False}
        except IntegrityError:
            db.session.rollback()
            previous = LocalOperation.query.filter_by(userId=user_id, requestId=operation_id).first()
            if previous:
                return replay(previous)
            raise
        except Exception:
            db.session.rollback()
            raise


def grant_ticket(user_id, params):
    require_local()
    ticket = integer(params.get('ticketId'), '票券编号', 1, 999999)
    if ticket not in TICKETS:
        raise LocalActionError('不支持该票券')
    quantity = integer(params.get('quantity', 1), '发放数量', 1, 99)
    days = integer(params.get('validDays', 90), '有效天数', 1, 365)
    payload = {'ticketId': ticket, 'quantity': quantity, 'validDays': days}

    def mutate(stamp):
        stock = sum(row.stock for row in LocalTicket.query.filter_by(userId=user_id, ticketId=ticket).filter(LocalTicket.expiresAt > stamp).all())
        if stock + quantity > 9999:
            raise LocalActionError('该类票券的有效库存不能超过 9999')
        batch = LocalTicket(userId=user_id, ticketId=ticket, stock=quantity,
                            issuedAt=stamp, expiresAt=stamp + days * 86400)
        db.session.add(batch)
        db.session.flush()
        _mirror_item(user_id, 12, ticket, stock + quantity, stamp)
        return {'ticketId': ticket, 'quantity': quantity, 'batchId': batch.id,
                'activeStock': stock + quantity, 'expiresAt': batch.expiresAt}
    return _apply(user_id, 'grant_ticket', payload, params.get('operationId'), mutate)


def _mile_stock(user_id):
    row = UserItem.query.filter_by(userId=user_id, itemKind=MILE_ITEM_KIND,
                                   itemId=MILE_ITEM_ID, isValid=True).first()
    return row.stock if row else 0


def grant_mile(user_id, params):
    require_local()
    amount = integer(params.get('amount'), '舞里程数量', 1, MAX_MILE_STOCK)

    def mutate(stamp):
        current = _mile_stock(user_id)
        total = current + amount
        if total > MAX_MILE_STOCK:
            raise LocalActionError('舞里程有效库存不能超过 99999')
        _mirror_item(user_id, MILE_ITEM_KIND, MILE_ITEM_ID, total, stamp)
        return {'amount': amount, 'beforeStock': current, 'afterStock': total}

    return _apply(user_id, 'grant_mile', {'amount': amount}, params.get('operationId'), mutate)


def unlock_song(user_id, params):
    require_local()
    music_id = integer(params.get('musicId'), '歌曲编号', 1, 999999)
    kinds = params.get('kinds', ['music'])
    if not isinstance(kinds, list) or not kinds or len(kinds) > 3 or any(not isinstance(kind, str) or kind not in UNLOCK_KINDS for kind in kinds):
        raise LocalActionError('请选择基础谱面、MASTER 或 Re:MASTER')
    # Higher charts include basic song access in the local save.
    kinds = sorted(set(kinds) | {'music'})
    payload = {'musicId': music_id, 'kinds': kinds}

    def mutate(stamp):
        changed, existing = [], []
        for kind in kinds:
            item_kind = UNLOCK_KINDS[kind]
            local = LocalSongUnlock.query.filter_by(userId=user_id, musicId=music_id, itemKind=item_kind).first()
            cached = UserItem.query.filter_by(userId=user_id, itemId=music_id, itemKind=item_kind).first()
            owned = bool(cached and cached.isValid and cached.stock > 0)
            if local is None:
                db.session.add(LocalSongUnlock(userId=user_id, musicId=music_id, itemKind=item_kind, unlockedAt=stamp))
            (existing if local is not None or owned else changed).append(kind)
            _mirror_item(user_id, item_kind, music_id, max(1, cached.stock if cached else 1), stamp)
        return {'musicId': music_id, 'kinds': kinds, 'changedKinds': changed, 'alreadyUnlockedKinds': existing}
    return _apply(user_id, 'unlock_song', payload, params.get('operationId'), mutate)


def ticket_inventory(user_id, include_expired=False):
    require_local()
    now = int(time.time())
    rows = LocalTicket.query.filter_by(userId=user_id).order_by(LocalTicket.expiresAt.asc(), LocalTicket.id.asc()).all()
    batches = [{'batchId': row.id, 'chargeId': row.ticketId, 'name': TICKETS.get(row.ticketId) or LEGACY_TICKETS.get(row.ticketId) or str(row.ticketId),
                'stock': row.stock, 'purchaseDate': _date(row.issuedAt), 'validDate': _date(row.expiresAt),
                'expiresAt': row.expiresAt, 'expired': row.expiresAt <= now, 'source': 'local'}
               for row in rows if include_expired or row.expiresAt > now]
    return {'userId': user_id, 'userChargeList': batches,
            'activeStock': sum(row.stock for row in rows if row.expiresAt > now),
            'expiredStock': sum(row.stock for row in rows if row.expiresAt <= now)}


def state(user_id, params):
    require_local()
    flag = integer(params.get('includeExpired', 0), '显示过期票券', 0, 1)
    page = integer(params.get('page', 1), '页码', 1, 1000000)
    catalog, warning = catalog_data()
    music = catalog.get('music', {})
    music = music if isinstance(music, dict) else {}
    grouped = {}
    # Only inventory records are displayed; no fake score or play history is created.
    for row in UserItem.query.filter_by(userId=user_id, isValid=True).filter(UserItem.itemKind.in_([5, 6, 7]), UserItem.stock > 0).all():
        grouped.setdefault(row.itemId, set()).add(next(key for key, number in UNLOCK_KINDS.items() if number == row.itemKind))
    unlocks = [{'musicId': identity, 'name': music.get(str(identity), {}).get('name', f'歌曲 #{identity}') if isinstance(music.get(str(identity), {}), dict) else f'歌曲 #{identity}',
                'kinds': sorted(kinds)} for identity, kinds in sorted(grouped.items())]
    history_query = LocalOperation.query.filter_by(userId=user_id)
    total = history_query.count()
    pages = max(1, (total + 19) // 20)
    page = min(page, pages)
    history = [{'operationId': row.requestId, 'action': row.action, 'payload': row.payload,
                'result': row.result, 'createdAt': row.createdAt}
               for row in history_query.order_by(LocalOperation.id.desc()).offset((page - 1) * 20).limit(20).all()]
    return {'mode': settings.mode, 'cacheReady': db.session.get(User, user_id) is not None,
            'tickets': ticket_inventory(user_id, bool(flag)), 'unlocks': unlocks,
            'mileStock': _mile_stock(user_id),
            'ticketTypes': [{'id': key, 'name': value} for key, value in TICKETS.items()],
            'songs': [{'id': int(key), 'name': value.get('name', '歌曲 #' + key)} for key, value in music.items()
                      if key.isdigit() and isinstance(value, dict)],
            'catalogWarning': warning, 'history': history, 'historyPage': page,
            'historyPages': pages, 'historyTotal': total}


def merge_local_items(user_id, kind, baseline):
    """Overlay persistent local grants when the synthetic source is re-synced."""
    if not has_app_context() or current_app.config.get('ARCHIVE_MODE', settings.mode) not in {'local', 'demo'}:
        return baseline
    rows = {row['itemId']: dict(row) for row in baseline}
    if kind == 12:
        totals = {}
        for batch in LocalTicket.query.filter_by(userId=user_id).filter(LocalTicket.expiresAt > int(time.time())).all():
            totals[batch.ticketId] = totals.get(batch.ticketId, 0) + batch.stock
        rows = {identity: dict(itemKind=12, itemId=identity, stock=stock, isValid=True) for identity, stock in totals.items()}
    elif kind == MILE_ITEM_KIND:
        grants = LocalOperation.query.filter_by(userId=user_id, action='grant_mile')
        amount = sum(payload['amount'] for (payload,) in grants.with_entities(LocalOperation.payload))
        if amount:
            previous = rows.get(MILE_ITEM_ID, {})
            stock = previous.get('stock', 0) if previous.get('isValid', True) else 0
            rows[MILE_ITEM_ID] = dict(itemKind=kind, itemId=MILE_ITEM_ID,
                                      stock=min(MAX_MILE_STOCK, stock + amount), isValid=True)
    elif kind in UNLOCK_KINDS.values():
        for unlock in LocalSongUnlock.query.filter_by(userId=user_id, itemKind=kind).all():
            previous = rows.get(unlock.musicId, {})
            rows[unlock.musicId] = dict(itemKind=kind, itemId=unlock.musicId,
                                       stock=max(1, previous.get('stock', 0)), isValid=True)
    return list(rows.values())
