# Adapted from the user-provided SDGB_usefultool backend; see ORIGIN.md.
"""Read-only, account-scoped browsing of the last successfully synced snapshot."""
import json
import time
from flask import current_app, has_app_context
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from functools import lru_cache
from pathlib import Path
from sqlalchemy import String, cast, or_, and_, tuple_, select, func, case
from . import settings
from .dbmodels import db, User, UserMusic, UserMap, UserItem, UserCharacter, UserCourse, UserLoginBonus, UserOption, LocalTicket

DATASETS = {
    'music': (UserMusic, 'musicId', 'achievement', ('musicId', 'achievement', 'deluxscoreMax', 'playCount', 'level')),
    'maps': (UserMap, 'mapId', 'distance', ('mapId', 'distance', 'isComplete', 'isClear')),
    'items': (UserItem, 'itemId', 'itemId', ('itemId', 'itemKind', 'stock', 'isValid')),
    'characters': (UserCharacter, 'characterId', 'level', ('characterId', 'level', 'point', 'awakening', 'useCount')),
    'courses': (UserCourse, 'courseId', 'bestAchievement', ('courseId', 'bestAchievement', 'bestDeluxscore', 'playCount', 'lastPlayDate')),
    'login-bonuses': (UserLoginBonus, 'bonusId', 'bonusId', ('bonusId', 'point', 'isCurrent', 'isComplete')),
}
ITEM_NAMES = {1: '姓名框', 2: '称号', 3: '头像', 4: '礼物', 5: '乐曲解锁',
              6: 'MASTER 解锁', 7: 'Re:MASTER 解锁', 8: '特殊谱面解锁', 9: '旅行伙伴',
              10: '搭档', 11: '背景', 12: '功能票', 13: '里程', 14: '亲密度道具', 15: '钥匙'}
PROFILE_EXCLUDED = {'accessCode', 'lastClientId', 'lastAllNetId', 'lastPlaceId', 'lastRegionId', 'friendCode'}


class CachedQueryError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


@lru_cache(maxsize=4)
def _read_catalog(path, modified):
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError('catalog must be an object')
    return data


def catalog_data():
    path = current_app.config.get('ARCHIVE_CATALOG', '') if has_app_context() else settings.content_metadata_path
    if not path and settings.mode in {'demo', 'local'}:
        path = settings.BASE_DIR / 'demo-catalog.json'
    if not path:
        return {}, None
    try:
        path = Path(path)
        return _read_catalog(str(path), path.stat().st_mtime_ns), None
    except (OSError, ValueError):
        return {}, '名称资料暂不可用，当前按编号展示'


def integer(params, key, default, minimum=0, maximum=2147483647):
    value = params.get(key, default)
    if isinstance(value, bool):
        raise CachedQueryError(key + ' 参数无效')
    try:
        result = int(value)
    except (ValueError, TypeError, OverflowError):
        raise CachedQueryError(key + ' 参数无效')
    if str(result) != str(value) or not minimum <= result <= maximum:
        raise CachedQueryError(key + ' 参数超出范围')
    return result


def flag_filter(query, model, params, key):
    value = params.get(key, '')
    if value != '':
        flag = integer(params, key, 0, maximum=1)
        query = query.filter(getattr(model, key) == bool(flag))
    return query


def _info(catalog, dataset, row, id_key):
    section = catalog.get(dataset, {})
    if not isinstance(section, dict):
        return {}
    identity = str(getattr(row, id_key))
    if dataset == 'items':
        identity = str(row.itemKind) + ':' + identity
    source = section.get(identity, {})
    if not isinstance(source, dict):
        return {}
    info = {key: source[key] for key in ('name', 'artist', 'image') if isinstance(source.get(key), str)}
    if dataset == 'maps' and type(source.get('totalDistance')) is int and source['totalDistance'] > 0:
        info['totalDistance'] = source['totalDistance']
    return info


def browse_records(user_id, dataset, params):
    user = db.session.get(User, user_id)
    if user is None:
        raise CachedQueryError('尚无本地存档，请先同步数据', 404)
    catalog, warning = catalog_data()
    base = {'updatedAt': user.updateTime, 'userId': user_id, 'catalogWarning': warning}
    if dataset in {'profile', 'options'}:
        row = user if dataset == 'profile' else db.session.get(UserOption, user_id)
        fields = {column.name: getattr(row, column.name) for column in row.__table__.columns
                  if column.name not in {'id', 'userId', 'updateTime'} | PROFILE_EXCLUDED} if row else {}
        return {**base, 'record': fields, 'total': int(row is not None)}
    if dataset not in DATASETS:
        raise CachedQueryError('该类存档数据不存在', 404)
    model, id_key, default_sort, sorts = DATASETS[dataset]
    page = integer(params, 'page', 1, minimum=1, maximum=1000000)
    page_size = integer(params, 'pageSize', 20, minimum=1, maximum=100)
    query = model.query.filter_by(userId=user_id)
    facets = {}
    if dataset == 'music':
        difficulty = integer(params, 'diff', 99, maximum=99)
        if difficulty not in {0, 1, 2, 3, 4, 99}:
            raise CachedQueryError('难度参数无效')
        if difficulty != 99:
            query = query.filter_by(level=difficulty)
        for key, maximum in (('comboStatus', 4), ('syncStatus', 5), ('scoreRank', 13)):
            if params.get(key, '') != '':
                query = query.filter(getattr(model, key) == integer(params, key, 0, maximum=maximum))
        if params.get('minAchievement', '') != '':
            try:
                minimum = Decimal(str(params['minAchievement']))
                if not minimum.is_finite() or not 0 <= minimum <= 101:
                    raise InvalidOperation
            except (InvalidOperation, ValueError):
                raise CachedQueryError('最低达成率应在 0 到 101 之间')
            threshold = minimum.quantize(Decimal('0.0001'), rounding=ROUND_CEILING)
            query = query.filter(UserMusic.achievement >= int(threshold * 10000))
    elif dataset == 'maps':
        state = params.get('state', '')
        predicates = {'locked': model.isLock.is_(True), 'active': and_(model.isLock.is_(False), model.isComplete.is_(False)),
                      'clear': model.isClear.is_(True), 'complete': model.isComplete.is_(True)}
        if state:
            if not isinstance(state, str) or state not in predicates:
                raise CachedQueryError('地图状态参数无效')
            query = query.filter(predicates[state])
    elif dataset == 'items':
        facets['itemKinds'] = [{'value': kind, 'label': ITEM_NAMES.get(kind, '其他类型 ' + str(kind))}
                              for (kind,) in db.session.query(UserItem.itemKind).filter_by(userId=user_id).distinct().order_by(UserItem.itemKind).all()]
        if params.get('itemKind', '') != '':
            query = query.filter_by(itemKind=integer(params, 'itemKind', 0, minimum=1, maximum=255))
        # The item mirror is a write-time snapshot. Apply expiry before
        # filtering, counting and pagination, without mutating the archive.
        active = (select(func.coalesce(func.sum(LocalTicket.stock), 0))
                  .where(LocalTicket.userId == user_id, LocalTicket.ticketId == model.itemId,
                         LocalTicket.expiresAt > int(time.time())).scalar_subquery())
        stock = case((model.itemKind == 12, active), else_=model.stock)
        valid = case((model.itemKind == 12, active > 0), else_=model.isValid)
        query = query.add_columns(stock, valid)
        if params.get('isValid', '') != '':
            query = query.filter(valid == bool(integer(params, 'isValid', 0, maximum=1)))
        if params.get('owned', '') != '':
            owned = integer(params, 'owned', 0, maximum=1)
            query = query.filter(stock > 0 if owned else stock == 0)
    elif dataset == 'characters':
        if params.get('minLevel', '') != '':
            query = query.filter(model.level >= integer(params, 'minLevel', 0, maximum=100000))
        if params.get('inTeam', '') != '':
            in_team = integer(params, 'inTeam', 0, maximum=1)
            team = user.charaSlot
            if isinstance(team, str):
                try:
                    team = json.loads(team)
                except ValueError:
                    team = []
            team = [value for value in team if type(value) is int and value > 0] if isinstance(team, list) else []
            query = query.filter(model.characterId.in_(team) if in_team else ~model.characterId.in_(team))
    elif dataset == 'courses':
        query = flag_filter(query, model, params, 'isLastClear')
    elif dataset == 'login-bonuses':
        query = flag_filter(query, model, params, 'isCurrent')
        query = flag_filter(query, model, params, 'isComplete')

    search = params.get('q', '')
    if not isinstance(search, str) or len(search) > 100:
        raise CachedQueryError('搜索词最多 100 个字符')
    search = search.strip().casefold()
    if search:
        matches = [cast(getattr(model, id_key), String).contains(search, autoescape=True)]
        named_ids, named_items = [], []
        section = catalog.get(dataset, {})
        if isinstance(section, dict):
            for identity, info in section.items():
                if isinstance(info, dict) and any(search in str(info.get(key, '')).casefold() for key in ('name', 'artist')):
                    parts = identity.split(':')
                    if dataset == 'items' and len(parts) == 2 and all(part.isdigit() for part in parts):
                        named_items.append((int(parts[0]), int(parts[1])))
                    elif identity.isdigit():
                        named_ids.append(int(identity))
        if named_ids:
            matches.append(getattr(model, id_key).in_(named_ids))
        if named_items:
            matches.append(tuple_(model.itemKind, model.itemId).in_(named_items))
        query = query.filter(or_(*matches))
    sort = params.get('sort', default_sort)
    direction = params.get('direction', 'desc')
    if not isinstance(sort, str) or not isinstance(direction, str) or sort not in sorts or direction not in {'asc', 'desc'}:
        raise CachedQueryError('排序参数无效')
    column = stock if dataset == 'items' and sort == 'stock' else getattr(model, sort)
    query = query.order_by(column.desc() if direction == 'desc' else column.asc(), getattr(model, id_key).asc(), model.id.asc())
    total = query.count()
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    rows = query.offset((page - 1) * page_size).limit(page_size).all()
    items = []
    for row in rows:
        if dataset == 'items':
            row, current_stock, current_valid = row
        item = {column.name: getattr(row, column.name) for column in model.__table__.columns
                if column.name not in {'id', 'userId', 'extNum1', 'extNum2'}}
        item['catalog'] = _info(catalog, dataset, row, id_key)
        if dataset == 'items':
            item.update(stock=current_stock, isValid=bool(current_valid))
            item['kindName'] = ITEM_NAMES.get(row.itemKind, '其他类型 ' + str(row.itemKind))
        if dataset == 'characters':
            team = user.charaSlot
            if isinstance(team, str):
                try:
                    team = json.loads(team)
                except ValueError:
                    team = []
            item['inTeam'] = isinstance(team, list) and row.characterId in team
        items.append(item)
    return {**base, 'items': items, 'total': total, 'page': page, 'pageSize': page_size,
            'pages': pages, 'facets': facets, 'named': sum(bool(item['catalog'].get('name')) for item in items)}
