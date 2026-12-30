"""Normal player session transport and 600-second QR budget.

No request is run by importing this module. Callers must pass offline preflight
before acquiring QR, then check a fresh authenticated baseline. Only a bound,
reviewed best-score delta may enable the experimental single write operation.
No forced logout, fabricated successful response or authentication bypass.
"""
import hashlib
import base64
import http.client
import http.cookiejar
import json
import ssl
import time
import uuid
import zlib
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.request import Request

from official_allnet import ROOT, CHINA, PROFILE_FILE, client_id, sha
from official_game_readonly import local_parameters, encode_json, decode_json, validate_origin, ROUTE_SEGMENT

READ_APIS = {'GetGameSettingApi', 'GetUserPreviewApi', 'GetUserDataApi', 'GetUserMusicApi',
             'GetUserExtendApi','GetUserOptionApi','GetUserRatingApi','GetUserActivityApi',
             'GetUserChargeApi','GetUserMissionDataApi','GetUserFavoriteApi','GetUserCharacterApi'}
SESSION_APIS = {'UserLoginApi', 'UserLogoutApi'}


class ProtocolError(RuntimeError):
    def __init__(self, message, request_sent=False, reason_code=None):
        super().__init__(message)
        self.request_sent = request_sent
        self.reason_code = reason_code


class DeadlineExceeded(RuntimeError):
    pass


@dataclass
class QrBudget:
    expires_utc: float
    clock: object = time.time
    monotonic_clock: object = time.monotonic

    def __post_init__(self):
        self.expires_monotonic = self.monotonic_clock() + max(0, self.expires_utc - self.clock())

    @classmethod
    def from_qr(cls, qr, now=None):
        if not isinstance(qr, str) or not qr.startswith('SGWCMAID') or len(qr) <= 20:
            raise ValueError('登录码格式无效')
        try:
            created = datetime.strptime(qr[8:20], '%y%m%d%H%M%S').replace(tzinfo=CHINA).timestamp()
        except ValueError:
            raise ValueError('无法核对登录码的原始时间戳') from None
        current = time.time() if now is None else now
        if created > current + 30:
            raise ValueError('登录码时间在未来，先核对时间，不改写登录码')
        budget = cls(created + 600, lambda: time.time() if now is None else now)
        budget.require(60)
        return budget

    def require(self, reserve=0):
        # A backwards wall-clock adjustment must not extend the QR window.
        remaining = min(self.expires_utc - self.clock(), self.expires_monotonic - self.monotonic_clock())
        if remaining <= reserve:
            raise DeadlineExceeded('登录码窗口不足或已过期；停止，不延长或伪造时间戳')
        return remaining


@dataclass
class MachineContext:
    client_id: str
    place_id: int
    region_id: int
    auth_time_utc: int
    timezone_offset: int
    origin: str
    max_music_count: int
    profile_id: str = 'cabinet-2'
    place_name: str | None = None
    region_name: str | None = None
    country: str | None = None

    @classmethod
    def from_health(cls, report):
        if (report.get('selected_profile') != 'cabinet-2' or not report.get('machine_initialize_ok')
                or not report.get('game_setting_ok')):
            raise ValueError('第二台机台的真实联网检查未通过')
        auth_path = Path(report['initialization_evidence']['private_transcript']).resolve()
        if not auth_path.is_relative_to((ROOT / 'private').resolve()):
            raise ValueError('初始化记录不在本次私有目录')
        auth = json.loads(auth_path.read_text(encoding='utf-8'))
        profile = next(p for p in json.loads(PROFILE_FILE.read_text(encoding='utf-8'))['profiles'] if p['profile_id'] == 'cabinet-2')
        fields = auth['response_fields']
        if auth['client_id'] != client_id(profile['keychip']) or auth.get('full_serial')!=profile['keychip'] or (profile.get('tenpoName') and fields.get('name') != profile['tenpoName']):
            raise ValueError('机台配置与官服门店响应不一致')
        validate_origin(fields['uri1'])
        offset = fields['client_timezone'].strip()
        sign = -1 if offset.startswith('-') else 1
        offset = offset.lstrip('+-')
        if len(offset) != 4 or not offset.isdigit():
            raise ValueError('无法解析官服时区')
        seconds = sign * (int(offset[:2]) * 3600 + int(offset[2:]) * 60)
        game = json.loads(Path(report['game_evidence']['private_transcript']).read_text(encoding='utf-8'))
        maximum = game['response']['gameSetting']['maxCountMusic']
        # The actual official response on 2026-12-04 is 10000, not 1000.
        # Preserve that advertised page size rather than substituting a guess.
        if type(maximum) is not int or not 1 <= maximum <= 100000:
            raise ValueError('服务器分页限制异常')
        return cls(auth['client_id'], int(fields['place_id'], 16), int(fields['region0']),
                   int(datetime.fromisoformat(fields['utc_time'].replace('Z', '+00:00')).timestamp()),
                   seconds, fields['uri1'], maximum, place_name=fields['name'],
                   region_name=fields.get('region_name0'), country=fields.get('country'))


def wire_components(api, payload, user_id, context, key, iv, salt, score_update=None, ticket_update=None):
    if score_update is not None and ticket_update is not None:
        raise ValueError('一次请求只能使用一种已确认的写入方案')
    if api == 'UpsertUserAllApi':
        if ticket_update is not None:
            raise ValueError('票券写入方案不能用于完整存档接口')
        from score_transfer import PreparedBestUpdate
        from profile_transfer import PreparedProfileUpdate
        from standalone_transfer_v3 import PreparedServerSnapshotUpdate
        from normal_play_transfer_v4 import PreparedNormalPlay
        if not isinstance(score_update, (PreparedBestUpdate, PreparedProfileUpdate, PreparedServerSnapshotUpdate, PreparedNormalPlay)):
            raise ValueError('写接口仅允许已实现、冻结并本人确认的单次方案')
        score_update.validate_wire(api, payload, user_id)
    elif api == 'UpsertUserChargelogApi':
        if score_update is not None:
            raise ValueError('完整存档写入方案不能用于票券接口')
        from ticket_transfer import PreparedTicketGrant
        if not isinstance(ticket_update, PreparedTicketGrant):
            raise ValueError('票券写入仅允许已冻结并本人确认的单次方案')
        ticket_update.validate_wire(api, payload, user_id)
    elif api not in READ_APIS | SESSION_APIS:
        raise ValueError('此传输入口仅允许已实现的读取、会话和受控写入接口；不开放任意写接口')
    elif ticket_update is not None:
        raise ValueError('票券写入方案不能用于只读或会话接口')
    if api != 'GetGameSettingApi' and user_id is None:
        raise ValueError('玩家接口必须明确绑定本次已验证的玩家身份')
    if user_id is not None and (type(user_id) is not int or user_id <= 0
            or type(payload.get('userId')) is not int or payload['userId'] != user_id):
        raise ValueError('请求玩家身份不一致')
    origin = validate_origin(context.origin)
    logical = api + 'MaimaiChn'
    transformed = hashlib.md5((logical + salt).encode('utf-8')).hexdigest()
    path = origin.path + 'Maimai2Servlet/' + ROUTE_SEGMENT + '/' + transformed
    headers = {'User-Agent': transformed + '#' + (str(user_id) if user_id else context.client_id),
               'Content-Type': 'application/json', 'Content-Encoding': 'deflate',
               'Accept-Encoding': '', 'charset': 'UTF-8', 'Mai-Encoding': '1.55', 'number': '0'}
    return origin, path, headers, encode_json(payload, key, iv)


class OfficialRpc:
    def __init__(self, context, directory=None):
        self.context = context
        self.key, self.iv, self.salt = local_parameters()
        self.cookies = http.cookiejar.CookieJar()
        self.directory = directory or ROOT / 'private/player-rpc' / uuid.uuid4().hex
        self.directory = Path(self.directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.events = []

    def call(self, api, payload, user_id=None, budget=None, cleanup=False, score_update=None, ticket_update=None):
        if budget is not None and not cleanup:
            budget.require(5)
        origin, path, headers, wire = wire_components(api, payload, user_id, self.context, self.key, self.iv, self.salt, score_update, ticket_update)
        url = f'https://{origin.netloc}{path}'
        cookie_request = Request(url)
        self.cookies.add_cookie_header(cookie_request)
        cookie = cookie_request.get_header('Cookie')
        if cookie:
            headers['Cookie'] = cookie
        tls = ssl.create_default_context()
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        timeout_ceiling = 60 if api == 'UpsertUserAllApi' else 20
        reserve = 15 if api == 'UpsertUserAllApi' else 1
        timeout = (min(timeout_ceiling, max(1, budget.require(reserve) - reserve))
                   if budget is not None and not cleanup else timeout_ceiling)
        connection = http.client.HTTPSConnection(origin.hostname, origin.port or 443, context=tls, timeout=timeout)
        audit = {'api': api, 'request': payload, 'request_headers': dict(headers),
                 'request_sha256': sha(wire), 'request_sent': False}
        event = {'api': api, 'request_sent': False, 'accepted_http_response': False,
                 'cookie_sent': bool(cookie)}
        pending_error = None
        started = time.monotonic()
        try:
            connection.connect()
            # No redirect following or retry of a token-consuming operation.
            audit['request_sent'] = event['request_sent'] = True
            connection.request('POST', path, wire, headers)
            response = connection.getresponse()
            # Only presence is public; cookie/header values stay in the encrypted audit.
            event['set_cookie_received'] = bool(response.headers.get('Set-Cookie'))
            audit['response_headers'] = list(response.headers.items())
            class CookieResponse:
                def info(self): return response.headers
            self.cookies.extract_cookies(CookieResponse(), cookie_request)
            blob = response.read(2 * 1024 * 1024 + 1)
            audit['http_status'] = event['http_status'] = response.status
            audit['wire_response_sha256'] = sha(blob)
            audit['wire_response_base64'] = base64.b64encode(blob).decode('ascii')
            if response.status != 200 or len(blob) > 2 * 1024 * 1024:
                raise ProtocolError('官服未返回可用的正常响应；不重试或判成功', reason_code='HTTP_OR_SIZE')
            value = decode_json(blob, self.key, self.iv)
            audit['response'] = value
            if not isinstance(value, dict):
                raise ProtocolError('响应不是正常 JSON 对象', reason_code='NON_OBJECT_RESPONSE')
            if user_id and 'userId' in value and (type(value['userId']) is not int or value['userId'] != user_id):
                raise ProtocolError('响应玩家身份不匹配或为空', reason_code='UID_MISMATCH_OR_NULL')
            event['accepted_http_response'] = True
            return value
        except (OSError, ValueError, zlib.error, http.client.HTTPException, ProtocolError) as error:
            audit['error_type'] = event['error_type'] = type(error).__name__
            audit['error_message'] = str(error)
            reason = getattr(error, 'reason_code', None) or type(error).__name__
            event['failure_reason'] = reason
            pending_error = ProtocolError(f'{api} 通信或响应校验失败（{reason}）；结果不能视为成功',
                                          event['request_sent'], reason_code=reason)
            raise pending_error from error
        finally:
            connection.close()
            event['elapsed_ms'] = round((time.monotonic() - started) * 1000)
            self.events.append(event)
            # Player payloads and cookies never go into a public plaintext transcript.
            try:
                from player_authorization import protect
                with (self.directory / (str(len(self.events)).zfill(3) + '.dpapi')).open('xb') as file:
                    file.write(protect(json.dumps(audit, ensure_ascii=False).encode('utf-8')))
            except Exception as audit_error:
                event['audit_failed'] = True
                if pending_error is not None:
                    pending_error.add_note('私有加密记录保存失败：' + type(audit_error).__name__)
                else:
                    raise ProtocolError('请求已处理，但私有加密记录保存失败；停止后续操作',
                                        event['request_sent']) from audit_error


class PlayerSession:
    def __init__(self, rpc, context, budget, user_id, token, logout_type=5):
        if type(user_id) is not int or user_id <= 0 or not token:
            raise ValueError('缺少真实玩家身份或验证材料')
        if type(logout_type) is not int or logout_type not in (1, 2, 3, 4, 5):
            raise ValueError('退出类型无效')
        self.rpc, self.context, self.budget = rpc, context, budget
        self.user_id, self.token = user_id, token
        self.logout_type = logout_type
        self.state = 'NOT_STARTED'
        self.login_id = None
        self.login_date_time = None
        self.owns_session = False
        self.login_attempted = False

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        try:
            self.close()
        except Exception as cleanup_error:
            if error is not None:
                raise ExceptionGroup('原操作失败，且退出回执未确认', [error, cleanup_error])
            raise
        return False

    def start(self, consent):
        if consent is not True or self.state != 'NOT_STARTED':
            raise ValueError('缺少授权或已经用过本次验证材料；不重复登录')
        self.budget.require(30)
        self.state = 'PREVIEW_REQUESTED'
        preview = self.rpc.call('GetUserPreviewApi', dict(userId=self.user_id, segaIdAuthKey='',
                                token=self.token, clientId=self.context.client_id), self.user_id, self.budget)
        if (type(preview.get('userId')) is not int or preview['userId'] != self.user_id
                or type(preview.get('isLogin')) is not bool):
            raise ProtocolError('玩家预览响应缺少有效身份或登录状态')
        if (preview['isLogin'] or type(preview.get('banState')) is not int or preview['banState'] != 0
                or type(preview.get('errorId')) is not int or preview['errorId'] != 0):
            self.state = 'BLOCKED_BY_SERVER_STATE'
            raise ProtocolError('玩家已有会话或存在限制；不踢号、不绕过限制')
        # MAI2.DateTime.GetDateTimeNow preserves UTC Kind while adding local offset.
        # This legacy game field is deliberately separate from the real QR expiry clock.
        self.login_date_time = int(self.budget.clock()) + self.context.timezone_offset
        request = dict(userId=self.user_id, accessCode='', regionId=self.context.region_id,
                       placeId=self.context.place_id, clientId=self.context.client_id,
                       dateTime=self.context.auth_time_utc, loginDateTime=self.login_date_time,
                       isContinue=False, genericFlag=0, token=self.token)
        self.budget.require(5)
        self.login_attempted = True
        self.state = 'LOGIN_OUTCOME_UNKNOWN'
        try:
            response = self.rpc.call('UserLoginApi', request, self.user_id, self.budget)
        except DeadlineExceeded:
            self.state = 'EXPIRED_BEFORE_LOGIN'
            self.login_attempted = False
            raise
        except ProtocolError as error:
            if not error.request_sent:
                self.state = 'LOGIN_NOT_SENT'
                self.login_attempted = False
            raise
        if type(response.get('returnCode')) is not int or response['returnCode'] != 1:
            self.state = 'LOGIN_REJECTED'
            raise ProtocolError('官服未接受玩家登录；不复用二维码或自动重试')
        self.owns_session = True
        self.state = 'LOGGED_IN'
        self.login_id = response.get('loginId')
        if type(self.login_id) is not int or self.login_id <= 0:
            raise ProtocolError('登录响应缺少服务器生成的 loginId；不构造替代编号')
        returned_login_time = response.get('loginDateTime')
        if type(returned_login_time) is int and returned_login_time > 0:
            self.login_date_time = returned_login_time
        if isinstance(response.get('token'), str) and response['token']:
            self.token = response['token']
        return response

    def download_music(self):
        if not self.owns_session:
            raise ValueError('尚未建立本工具自己的玩家会话')
        index, seen, rows = 0, set(), []
        for _ in range(64):
            self.budget.require(5)
            if index in seen:
                raise ProtocolError('分页游标循环，停止而不是重复请求')
            seen.add(index)
            page = self.rpc.call('GetUserMusicApi', dict(userId=self.user_id, nextIndex=index,
                                 maxCount=self.context.max_music_count), self.user_id, self.budget)
            if (type(page.get('userId')) is not int or page['userId'] != self.user_id
                    or type(page.get('nextIndex')) is not int or page['nextIndex'] < 0):
                raise ProtocolError('成绩分页响应无效')
            music = page.get('userMusicList')
            if music is None: music = []
            if not isinstance(music, list): raise ProtocolError('成绩列表类型无效')
            for item in music:
                if not isinstance(item, dict) or not isinstance(item.get('userMusicDetailList'), list):
                    raise ProtocolError('成绩行类型无效')
                rows.extend(item['userMusicDetailList'])
            index = page['nextIndex']
            if index == 0:
                return rows
        raise ProtocolError('分页数超出上限，不继续拉取')

    def close(self):
        if not self.owns_session and self.state != 'LOGIN_OUTCOME_UNKNOWN':
            return {'logout_attempted': False}
        # Exact requested login time binds cleanup to this request, not another player session.
        try:
            result = self.rpc.call('UserLogoutApi', dict(userId=self.user_id, accessCode='',
                     regionId=self.context.region_id, placeId=self.context.place_id,
                     clientId=self.context.client_id, loginDateTime=self.login_date_time, type=self.logout_type),
                     self.user_id, self.budget, cleanup=True)
        except Exception:
            self.state = 'LOGOUT_UNCONFIRMED'
            raise
        if type(result.get('returnCode')) is not int or result['returnCode'] != 1:
            self.state = 'LOGOUT_UNCONFIRMED'
            raise ProtocolError('官服退出回执未确认；不伪报已退出')
        self.owns_session = False
        self.state = 'CLOSED'
        return {'logout_attempted': True, 'logout_confirmed': True}
