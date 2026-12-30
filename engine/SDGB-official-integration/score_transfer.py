"""One-shot, authenticated best-score correction for the supplied real case.

EXPERIMENTAL: official acceptance of this reduced request has NOT been tested.
No historical playlog, invented hardware report, full-profile overwrite, reward,
play-count increment, registration, force-login or automatic write retry.
"""
import copy
import hashlib
import json
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from official_allnet import ROOT, sha
from official_player_session import MachineContext, OfficialRpc, PlayerSession, QrBudget, ProtocolError

MODE = 'BEST_SCORE_ONLY_EXPERIMENTAL'
API = 'UpsertUserAllApi'
MUSIC_FIELDS = ('musicId', 'level', 'playCount', 'achievement', 'comboStatus',
                'syncStatus', 'deluxscoreMax', 'scoreRank', 'extNum1')
ALLOWED_CHANGES = {'achievement', 'deluxscoreMax', 'scoreRank'}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def offline_plan(case):
    if case.get('best_score_only_approved') is not True:
        raise ValueError('尚未确定只补单曲最佳成绩的范围')
    try:
        music = int(case['packet_music_id']); level = int(case['difficulty_index'])
    except (KeyError, TypeError, ValueError):
        raise ValueError('缺少有效的 packet_music_id / difficulty_index')
    if not case.get('packet_music_id_mapping_verified'):
        raise ValueError('曲目ID映射尚未核对，禁止写入')
    if not 0 <= music <= 10**9 or not 0 <= level <= 9:
        raise ValueError('曲目ID或难度索引超范围')
    if not isinstance(case.get('chart_type'), str) or not isinstance(case.get('difficulty'), str):
        raise ValueError('谱面类型或难度名称缺失')
    amount = Decimal(case['achievement']) * 10000
    if amount != amount.to_integral_value() or not 0 <= amount <= 1010000:
        raise ValueError('达成率精度或范围无效')
    if type(case.get('dx_score')) is not int or not 0 <= case['dx_score'] <= 99999:
        raise ValueError('DX 分数无效')
    identity = {k: case[k] for k in ('music_id', 'packet_music_id', 'difficulty_index',
                                    'achievement', 'dx_score', 'per_note_type_judges')}
    if case.get('sync_status',0) or case.get('player_num',1)!=1:
        from result_badges import sync_details
        identity['sync_result']=sync_details(case)
    rank_thresholds = (0, 500000, 600000, 700000, 750000, 800000, 900000, 940000,
                       970000, 980000, 990000, 995000, 1000000, 1005000)
    raw_rank = case.get('score_rank')
    rank = max(i for i, v in enumerate(rank_thresholds) if int(amount) >= v) if raw_rank is None or raw_rank == '' else raw_rank
    if type(rank) is not int or not 0 <= rank <= 13:
        raise ValueError('评级超出范围')
    return dict(mode=MODE, musicId=music, level=level, achievement=int(amount),
                deluxscoreMax=case['dx_score'], scoreRank=rank,
                case_fingerprint=sha(canonical(identity)),
                requires_existing_remote_record=True,
                changes_only=sorted(ALLOWED_CHANGES),
                official_partial_request_acceptance='UNTESTED',
                historical_playlog_created=False, play_count_increment=0)


def index_music(rows):
    if not isinstance(rows, list):
        raise ValueError('官服成绩列表不是数组')
    result = {}
    for row in rows:
        if (not isinstance(row, dict) or type(row.get('musicId')) is not int
                or type(row.get('level')) is not int):
            raise ValueError('官服成绩主键类型无效')
        key = (row['musicId'], row['level'])
        if key in result:
            raise ValueError('官服成绩存在重复主键，不猜测应覆盖哪条')
        result[key] = copy.deepcopy(row)
    return result


def merge_best(case, rows):
    spec = offline_plan(case)
    old = index_music(rows).get((spec['musicId'], spec['level']))
    if old is None:
        raise ValueError('官服没有这张谱面的原有记录；本轮不猜测新记录的其他字段，未发送写入')
    for field in MUSIC_FIELDS:
        if type(old.get(field)) is not int or old[field] < 0 or old[field] > 0xffffffff:
            raise ValueError('官服原有成绩字段缺失或类型异常：' + field)
    if old['achievement'] > 1010000 or old['deluxscoreMax'] > 2163 or old['scoreRank'] > 13:
        raise ValueError('原有成绩范围与本次谱面不符，停止')
    # Get-only fields are not re-uploaded; the nine fields below are pinned in the
    # installed UserMusicDetail VO. Unrelated original values remain unchanged.
    before = {key: old[key] for key in MUSIC_FIELDS}
    after = copy.deepcopy(before)
    after['achievement'] = max(before['achievement'], spec['achievement'])
    after['deluxscoreMax'] = max(before['deluxscoreMax'], spec['deluxscoreMax'])
    if after['achievement'] > before['achievement']:
        after['scoreRank'] = max(before['scoreRank'], spec['scoreRank'])
    return before, after


@dataclass(frozen=True)
class PreparedBestUpdate:
    request_bytes: bytes
    case_fingerprint: str

    @property
    def payload(self):
        return json.loads(self.request_bytes)

    def validate_wire(self, api, payload, user_id):
        if api != API or canonical(payload) != self.request_bytes or payload.get('userId') != user_id:
            raise ValueError('写请求已改变或玩家不一致')
        if set(payload) != {'userId', 'playlogId', 'loginDateTime', 'userPlaylogList', 'upsertUserAll'}:
            raise ValueError('禁止夹带其他顶层写字段')
        for key in ('userId', 'playlogId', 'loginDateTime'):
            if type(payload[key]) is not int or payload[key] <= 0:
                raise ValueError('缺少真实会话绑定')
        node = payload['upsertUserAll']
        if (payload['userPlaylogList'] != [] or not isinstance(node, dict)
                or set(node) != {'userMusicDetailList', 'isNewMusicDetailList'}
                or node['isNewMusicDetailList'] != '0'
                or not isinstance(node['userMusicDetailList'], list) or len(node['userMusicDetailList']) != 1):
            raise ValueError('仅允许现有单曲成绩差分；不允许完整用户资料或游玩日志')
        row = node['userMusicDetailList'][0]
        if (set(row) != set(MUSIC_FIELDS) or type(row['musicId']) is not int
                or type(row['level']) is not int):
            raise ValueError('单曲成绩范围不一致')


def prepare_update(session, case, rows):
    if (not session.owns_session or session.state != 'LOGGED_IN'
            or type(session.login_id) is not int or session.login_id <= 0):
        raise ValueError('必须使用本工具刚刚正常登录的真实玩家会话')
    before, after = merge_best(case, rows)
    if before == after:
        return None, before, after
    # This is intentionally not a full game result. Inapplicable event/free-play
    # flags and every unrelated UserAll member are OMITTED, never guessed.
    body = dict(userId=session.user_id, playlogId=session.login_id,
                loginDateTime=session.login_date_time, userPlaylogList=[],
                upsertUserAll=dict(userMusicDetailList=[after], isNewMusicDetailList='0'))
    plan = PreparedBestUpdate(canonical(body), offline_plan(case)['case_fingerprint'])
    plan.validate_wire(API, body, session.user_id)
    return plan, before, after


def verify_readback(before_rows, after_rows, before_profile, after_profile, expected):
    old, new = index_music(before_rows), index_music(after_rows)
    key = (expected['musicId'], expected['level'])
    unexpected = []
    if set(old) != set(new): unexpected.append('成绩主键集合发生额外变化')
    for item in set(old) & set(new):
        if item != key and old[item] != new[item]: unexpected.append('非目标谱面发生变化')
    if before_profile != after_profile: unexpected.append('用户资料出现非预期变化；保留快照，不自动覆盖恢复')
    got = new.get(key)
    target_exact = isinstance(got, dict) and all(got.get(k) == v for k, v in expected.items())
    if got is not None:
        extras_old = {k:v for k,v in old[key].items() if k not in MUSIC_FIELDS}
        extras_new = {k:v for k,v in got.items() if k not in MUSIC_FIELDS}
        if extras_old != extras_new: unexpected.append('目标记录的额外字段发生变化')
    return dict(target_exact=target_exact, unexpected_changes=sorted(set(unexpected)),
                score_verified=target_exact and not unexpected)


def encrypted_write(path, value, exclusive=False):
    from player_authorization import protect
    data = protect(canonical(value))
    path = Path(path)
    if exclusive:
        with path.open('xb') as file:
            file.write(data)
            file.flush()
            __import__('os').fsync(file.fileno())
    else:
        temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
        with temp.open('xb') as file:
            file.write(data)
            file.flush()
            __import__('os').fsync(file.fileno())
        temp.replace(path)


def read_profile(session):
    value = session.rpc.call('GetUserDataApi', {'userId':session.user_id},
                             session.user_id, session.budget)
    if (type(value.get('userId')) is not int or value['userId'] != session.user_id
            or not isinstance(value.get('userData'), dict) or not value['userData']
            or type(value.get('banState')) is not int or value['banState'] != 0):
        raise ProtocolError('用户资料快照缺少有效身份或内容；停止，不进行无法核对的写入')
    return value


def apply_once(session, case, directory=None, notify=lambda value: None):
    """Normal single attempt, followed by fresh official reads. No retry/fallback."""
    session.budget.require(100)
    notify('正在读取官服现有成绩和用户资料，尚未写入……')
    before_rows = session.download_music()
    before_profile = read_profile(session)
    plan, before, after = prepare_update(session, case, before_rows)
    if plan is None:
        return dict(state='ALREADY_AT_LEAST_REQUESTED', score_upload_attempted=False,
                    score_upload_succeeded=False, target_already_satisfied=True)
    session.budget.require(75)
    folder = Path(directory or ROOT / 'private/score-transfers')
    folder.mkdir(parents=True, exist_ok=True)
    key = sha(canonical([session.user_id, plan.case_fingerprint]))
    path = folder / (key + '.dpapi')
    record = dict(state='WRITE_RESERVED', request=plan.payload, before_rows=before_rows,
                  before_profile=before_profile, expected=after,
                  case_fingerprint=plan.case_fingerprint, reserved_utc=time.time())
    try:
        encrypted_write(path, record, exclusive=True)
    except FileExistsError:
        raise ValueError('这位玩家的这局已有写入记录；禁止重复提交。先检查已有加密回执与官服现状') from None
    notify('已保存加密基线，正在单次提交这一张谱面的最佳成绩……')
    try:
        reply = session.rpc.call(API, plan.payload, session.user_id, session.budget, score_update=plan)
        record['receipt'] = reply
        if type(reply.get('returnCode')) is not int or reply['returnCode'] != 1:
            record['state'] = 'SERVER_REJECTED'
            raise ProtocolError('官服未接受精简成绩请求；停止，不补造完整日志或改用其他写法', True)
        record['state'] = 'RECEIPT_ACCEPTED_NOT_YET_VERIFIED'
        encrypted_write(path, record)
        notify('正在重新从官服读取成绩和用户资料，核对是否真正保存……')
        after_rows = session.download_music()
        after_profile = read_profile(session)
        record.update(after_rows=after_rows, after_profile=after_profile)
        check = verify_readback(before_rows, after_rows, before_profile, after_profile, after)
        record['verification'] = check
        record['state'] = 'VERIFIED' if check['score_verified'] else 'READBACK_NOT_VERIFIED'
        encrypted_write(path, record)
        return dict(state=record['state'], score_upload_attempted=True,
                    score_upload_succeeded=check['score_verified'], target_already_satisfied=False,
                    readback=check, protected_record=str(path), return_code=1)
    except Exception as error:
        if record['state'] == 'WRITE_RESERVED':
            record['state'] = ('WRITE_NOT_SENT' if isinstance(error, ProtocolError) and not error.request_sent
                               else 'WRITE_OUTCOME_UNKNOWN')
        record['error_type'] = type(error).__name__
        try:
            encrypted_write(path, record)
        except Exception as audit_error:
            error.add_note('写后私有记录保存失败：' + type(audit_error).__name__)
        raise


def run_transfer(qr, consent, notify=lambda value: None):
    from score_case_preflight import require_ready, CASE
    from player_authorization import exchange, protect
    if consent is not True: raise ValueError('需要玩家本人授权此次单曲成绩补传')
    require_ready()
    budget = QrBudget.from_qr(qr)
    case = json.loads(CASE.read_text(encoding='utf-8'))
    if case.get('reviewed_upload_plan',{}).get('mode')!=MODE:
        raise ValueError('第一版精简请求已停用，请关闭旧窗口并使用修订版；未发送登录码')
    health_path = sorted((ROOT/'evidence').glob('*-health-*.json'))[-1]
    if time.time() - health_path.stat().st_mtime > 1200:
        notify('第二机台联网记录已过20分钟，先刷新只读检查；尚未发送登录码……')
        check = subprocess.run([sys.executable, '-X', 'utf8', str(ROOT/'live_healthcheck.py'), '--live'],
                               cwd=ROOT, capture_output=True, encoding='utf-8', timeout=180)
        if check.returncode:
            raise ValueError('第二机台只读联网复核未通过；没有发送登录码')
        health_path = Path(json.loads(check.stdout)['evidence'])
    context = MachineContext.from_health(json.loads(health_path.read_text(encoding='utf-8')))
    notify('正在用原通信库验证新鲜登录码；不会自动重试……')
    auth = exchange(qr, True)
    secret_path = Path(auth['protected_record'])
    secret = json.loads(protect(secret_path.read_bytes(), decrypt=True))
    if secret.get('selected_profile') != 'cabinet-2': raise ValueError('认证机台不一致')
    # One-use local lease. It contains no QR/token and is never deleted to retry.
    with secret_path.with_suffix('.used').open('x', encoding='utf-8') as file:
        file.write('Consumed by the single-chart transfer controller; do not replay.\n')
    rpc = OfficialRpc(context)
    session = PlayerSession(rpc, context, budget, secret['user_id'], secret['token'])
    report = dict(mode=MODE, user_id_mask='…'+str(secret['user_id'])[-4:],
                  player_login_started=False, score_upload_attempted=False,
                  score_upload_succeeded=False, logout_confirmed=False)
    try:
        with session:
            notify('正在建立正常玩家会话；已有会话或限制时停止，不踢号……')
            report['player_login_started'] = True
            session.start(True)
            report.update(apply_once(session, case, notify=notify))
    except Exception as error:
        report.update(state='STOPPED_WITH_ERROR', error_type=type(error).__name__, error=str(error))
    finally:
        report['logout_confirmed'] = session.state == 'CLOSED'
        report['logout_required_but_unconfirmed'] = bool(session.owns_session or session.state in ('LOGIN_OUTCOME_UNKNOWN','LOGOUT_UNCONFIRMED'))
        report['session_final_state'] = session.state
        report['rpc_events'] = rpc.events
        report['player_login_started'] = any(e['api']=='UserLoginApi' and e['request_sent'] for e in rpc.events)
        report['score_upload_attempted'] = any(e['api']==API and e['request_sent'] for e in rpc.events)
        target = ROOT / 'evidence' / ('best-score-transfer-'+uuid.uuid4().hex+'.json')
        target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        report['public_evidence'] = str(target)
    return report
