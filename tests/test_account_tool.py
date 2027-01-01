import copy
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'app'), str(ROOT / 'engine/SDGB-official-integration'), str(ROOT / 'engine/SDGB-normal-play-adapter')]

import ticket_transfer as tt
from official_player_session import ProtocolError, QrBudget, PlayerSession, wire_components

FIXED_NOW = 1797737696.0  # 2026-12-20 11:34:56 +08:00
USER_ID = 123456789
CID = 'A63E01E1191'


class FakeBudget:
    def __init__(self, now=FIXED_NOW):
        self.now = now

    def require(self, reserve=0):
        return 600 - reserve

    def clock(self):
        return self.now


class FakeContext:
    timezone_offset = 28800
    place_id = 2067
    region_id = 2
    client_id = CID
    place_name = '测试门店'
    region_name = '测试地区'


def profile_response(play_count=123, rating=15234, name='测试玩家'):
    return dict(userId=USER_ID, banState=0, userData=dict(userName=name, playCount=play_count, playerRating=rating))


class FakeRpc:
    def __init__(self, charges=None, *, accept=True, apply=True, write_raises=None, mutate_after=None):
        self.charges = copy.deepcopy(charges or [])
        self.accept = accept
        self.apply = apply
        self.write_raises = write_raises
        self.mutate_after = mutate_after
        self.calls = []
        self.events = []

    def call(self, api, payload, user_id=None, budget=None, cleanup=False, score_update=None, ticket_update=None):
        self.calls.append(dict(api=api, payload=copy.deepcopy(payload), user_id=user_id, cleanup=cleanup,
                               score_update=score_update, ticket_update=ticket_update))
        if api == 'GetUserDataApi':
            return profile_response()
        if api == 'GetUserChargeApi':
            return dict(userId=USER_ID, userChargeList=copy.deepcopy(self.charges), length=len(self.charges))
        if api == 'UpsertUserChargelogApi':
            self.events.append(dict(api=api, request_sent=True))
            if isinstance(self.write_raises, ProtocolError):
                if self.apply:
                    self.charges = [copy.deepcopy(payload['userCharge'])]
                    if self.mutate_after:
                        self.mutate_after(self.charges)
                raise self.write_raises
            if self.apply:
                self.charges = [copy.deepcopy(payload['userCharge'])]
            if self.mutate_after:
                self.mutate_after(self.charges)
            return dict(returnCode=1 if self.accept else 0)
        raise AssertionError('unexpected api ' + api)


class FakeSession:
    def __init__(self, rpc=None, *, owned=True, state='LOGGED_IN'):
        self.rpc = rpc or FakeRpc()
        self.context = FakeContext()
        self.user_id = USER_ID
        self.login_id = 987654321
        self.login_date_time = 1797737696
        self.owns_session = owned
        self.state = state
        self.budget = FakeBudget()


class TicketProtocolTests(unittest.TestCase):
    def test_ticket_dates_match_installed_client_rules(self):
        purchase, valid = tt.ticket_dates(FIXED_NOW, 28800)
        self.assertEqual(purchase, '2026-12-20 11:34:56.0')
        self.assertEqual(valid, '2027-03-20 04:00:00')
        early = datetime(2026, 12, 20, 2, 5, 0, tzinfo=timezone(timedelta(hours=8))).timestamp()
        purchase2, valid2 = tt.ticket_dates(early, 28800)
        self.assertEqual(purchase2, '2026-12-20 02:05:00.0')
        self.assertEqual(valid2, '2027-03-19 04:00:00')
        with self.assertRaises(ValueError):
            tt.ticket_dates(0, 28800)

    def test_payload_matches_installed_client_schema(self):
        payload = tt.build_payload(USER_ID, profile_response(), FakeContext(), 1797737696,
                                   '2026-12-20 11:34:56.0', '2027-03-20 04:00:00')
        self.assertEqual(set(payload), {'userId', 'userChargelog', 'userCharge', 'loginDateTime'})
        self.assertEqual(set(payload['userChargelog']), {'chargeId', 'price', 'purchaseDate', 'playCount',
                                                         'playerRating', 'placeId', 'regionId', 'clientId'})
        self.assertEqual(payload['userChargelog'], dict(chargeId=5, price=4, purchaseDate='2026-12-20 11:34:56.0',
                                                         playCount=123, playerRating=15234, placeId=2067, regionId=2, clientId=CID))
        self.assertEqual(payload['userCharge'], dict(chargeId=5, stock=1, purchaseDate='2026-12-20 11:34:56.0',
                                                     validDate='2027-03-20 04:00:00'))
        self.assertEqual(payload['loginDateTime'], 1797737696)

    def test_catalog_covers_all_current_ticket_types(self):
        expected = {
            2: ('区域前进速度 2 倍票', 1, 'paid'), 3: ('区域前进速度 3 倍票', 2, 'paid'),
            5: ('区域前进速度 5 倍票', 4, 'paid'),
            10005: ('活动区域前进速度 5 倍票 1', 0, 'event'),
            10105: ('活动区域前进速度 5 倍票 2', 0, 'event'),
            10205: ('活动区域前进速度 5 倍票 3', 0, 'event'),
            11001: ('免费区域前进速度 1.5 倍票', 0, 'free'),
            30001: ('联动特殊功能票', 0, 'link'),
            30002: ('每周区域前进 2 倍票', 0, 'weekly'),
            30003: ('旅行伙伴等级提升 5 倍票', 0, 'partner'),
        }
        self.assertEqual(tt.DEFAULT_TICKET_ID, 5)
        self.assertEqual(tt.TICKET_IDS, tuple(expected))
        self.assertEqual(set(tt.TICKET_KIND_LABELS), {entry[2] for entry in expected.values()})
        for tid, (name, price, kind) in expected.items():
            info = tt.ticket_info(tid)
            self.assertEqual((info['name'], info['price'], info['kind']), (name, price, kind))
        for bad in (0, 1, 4, 6, 7, 8, 9, 10001, 999999, True, '5', None):
            with self.assertRaises(ValueError):
                tt.ticket_info(bad)

    def test_legacy_ticket_names_are_for_held_stock_only(self):
        expected = {4: '区域前进速度 4 倍票（已移除）', 6: '区域前进速度 6 倍票（已移除）'}
        self.assertEqual(tt.LEGACY_TICKET_NAMES, expected)
        for tid, name in expected.items():
            with self.subTest(ticket_id=tid):
                row = dict(chargeId=tid, stock=1)
                self.assertEqual(tt.held_ticket_summary([row]), [dict(row, name=name, validDate='')])
                self.assertEqual(tt.held_ticket_summary([dict(row, stock=0)]), [])
                with self.assertRaises(ValueError):
                    tt.ticket_info(tid)
                with self.assertRaises(ValueError):
                    tt.build_payload(USER_ID, profile_response(), FakeContext(), 1797737696,
                                     '2026-12-20 11:34:56.0', '2027-03-20 04:00:00', ticket_id=tid)

    def test_account_item_plan_rejects_mixed_or_wrong_api_before_encoding(self):
        for api, other in [('GetUserItemApi', {}), ('UpsertUserChargelogApi', {}),
                           ('UpsertUserAllApi', {}),
                           ('UpsertUserAllApi', {'ticket_update': object()}),
                           ('UpsertUserAllApi', {'score_update': object()})]:
            if other:
                reason = '只能使用一种'
            elif api != 'UpsertUserAllApi':
                reason = '账号物品写入方案只能用于完整存档接口'
            else:
                reason = '账号物品写入仅允许已冻结并本人确认的单次方案'
            with self.subTest(api=api, other=list(other)), self.assertRaisesRegex(ValueError, reason):
                wire_components(api, {}, USER_ID, None, None, None, None,
                                account_item_update=object(), **other)

    def test_write_cooldown_window_is_bounded_and_skipped_without_login_marker(self):
        session = FakeSession()
        self.assertEqual(tt.write_cooldown_remaining(session, now=1000.0), 0.0)
        session.login_started_monotonic = 1000.0
        self.assertEqual(tt.write_cooldown_remaining(session, now=1010.0), 35.0)
        self.assertEqual(tt.write_cooldown_remaining(session, now=1045.0), 0.0)
        sleeps = []; clock = [0.0]
        def sleep_tick(seconds):
            sleeps.append(seconds); clock[0] += seconds
        session.login_started_monotonic = 0.0
        tt.wait_for_write_window(session, lambda text: None, sleep=sleep_tick, monotonic=lambda: clock[0])
        self.assertAlmostEqual(sum(sleeps), 45.0, places=6)
        self.assertTrue(sleeps and all(0 < s <= 1.0 for s in sleeps))

    def test_issuable_ticket_types_build_payload_with_official_credit_num(self):
        self.assertEqual(len(tt.TICKET_CATALOG), 10)
        self.assertEqual(tt.ISSUABLE_TICKET_IDS, tuple(tt.TICKET_CATALOG))
        self.assertEqual(tt.ISSUABLE_TICKET_IDS, tt.TICKET_IDS)
        for tid in tt.ISSUABLE_TICKET_IDS:
            info = tt.ticket_info(tid)
            payload = tt.build_payload(USER_ID, profile_response(), FakeContext(), 1797737696,
                                       '2026-12-20 11:34:56.0', '2027-03-20 04:00:00', tid)
            self.assertEqual(payload['userChargelog']['chargeId'], tid)
            self.assertEqual(payload['userChargelog']['price'], info['price'], tid)
            self.assertEqual(payload['userCharge'], dict(chargeId=tid, stock=1, purchaseDate='2026-12-20 11:34:56.0',
                                                         validDate='2027-03-20 04:00:00'))
            plan = tt.PreparedTicketGrant(tt.canonical(payload), USER_ID, tid, 1797737696,
                                          '2026-12-20 11:34:56.0', '2027-03-20 04:00:00', approved=True)
            plan.validate_wire(tt.API, payload, USER_ID)

    def test_prepared_wire_requires_approval_and_exactly_planned_payload(self):
        payload = tt.build_payload(USER_ID, profile_response(), FakeContext(), 1797737696,
                                   '2026-12-20 11:34:56.0', '2027-03-20 04:00:00')
        plan = tt.PreparedTicketGrant(tt.canonical(payload), USER_ID, 5, 1797737696, '2026-12-20 11:34:56.0', '2027-03-20 04:00:00')
        with self.assertRaisesRegex(ValueError, '最终确认'):
            plan.validate_wire(tt.API, payload, USER_ID)
        approved = tt.replace(plan, approved=True)
        approved.validate_wire(tt.API, payload, USER_ID)
        changed = copy.deepcopy(payload); changed['userCharge']['stock'] = 99
        with self.assertRaisesRegex(ValueError, '发生变化'):
            approved.validate_wire(tt.API, changed, USER_ID)
        with self.assertRaises(ValueError):
            approved.validate_wire(tt.API, payload, USER_ID + 1)

    def test_wire_components_only_accepts_prepared_ticket_grant(self):
        import hashlib
        from official_game_readonly import decode_json
        payload = tt.build_payload(USER_ID, profile_response(), FakeContext(), 1797737696,
                                   '2026-12-20 11:34:56.0', '2027-03-20 04:00:00')
        plan = tt.PreparedTicketGrant(tt.canonical(payload), USER_ID, 5, 1797737696,
                                      '2026-12-20 11:34:56.0', '2027-03-20 04:00:00', approved=True)
        context = SimpleNamespace(origin='https://maimai-gm.wahlap.com:42081/Maimai2Servlet/', client_id=CID)
        key, iv, salt = b'k' * 32, b'i' * 16, 'synthetic-salt'
        origin, path, headers, wire = wire_components(tt.API, payload, USER_ID, context, key, iv, salt, ticket_update=plan)
        expected = hashlib.md5(('UpsertUserChargelogApiMaimaiChn' + salt).encode()).hexdigest()
        self.assertTrue(path.endswith('/Maimai2Servlet/mE2s3Jhd/' + expected))
        self.assertEqual(headers['User-Agent'], expected + '#' + str(USER_ID))
        self.assertEqual(headers['Mai-Encoding'], '1.55')
        self.assertEqual(decode_json(wire, key, iv), payload)
        with self.assertRaisesRegex(ValueError, '单次方案'):
            wire_components(tt.API, payload, USER_ID, context, key, iv, salt)
        with self.assertRaisesRegex(ValueError, '最终确认'):
            unapproved = tt.PreparedTicketGrant(plan.request_bytes, USER_ID, 5, 1797737696,
                                                '2026-12-20 11:34:56.0', '2027-03-20 04:00:00')
            wire_components(tt.API, payload, USER_ID, context, key, iv, salt, ticket_update=unapproved)

    def test_account_revision_is_wired_into_qr_exchange(self):
        import player_authorization
        now = datetime.now(timezone(timedelta(hours=8)))
        qr = 'SGWCMAID' + now.strftime('%y%m%d%H%M%S') + 'X' * 40
        calls = []
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(player_authorization, 'ROOT', Path(tmp)),
            patch.object(tt, 'require_ready', side_effect=lambda: calls.append('ready') or {}),
        ):
            (Path(tmp) / 'evidence').mkdir()
            with self.assertRaisesRegex(ValueError, '官服联网检查|最近一次机台联网检查|请先运行'):
                player_authorization.exchange(qr, True, preflight_revision='ACCOUNT_TICKET_V2')
        self.assertEqual(calls, ['ready'])

    def test_player_session_uses_returned_login_time_and_normal_logout_type(self):
        responses = {
            'GetUserPreviewApi': dict(userId=USER_ID, isLogin=False, banState=0, errorId=0),
            'UserLoginApi': dict(returnCode=1, loginId=987654321, loginDateTime=1797737001, token='next'),
            'UserLogoutApi': dict(returnCode=1),
        }
        class Rpc:
            events = []
            def __init__(self): self.calls = []
            def call(self, api, payload, user_id=None, budget=None, cleanup=False):
                self.calls.append((api, copy.deepcopy(payload), cleanup))
                return responses[api]
        rpc = Rpc(); ctx = FakeContext(); ctx.auth_time_utc = 1797737000
        session = PlayerSession(rpc, ctx, FakeBudget(), USER_ID, 'token', logout_type=1)
        session.start(True)
        self.assertEqual(session.login_date_time, 1797737001)
        session.close()
        logout = rpc.calls[-1]
        self.assertEqual(logout[0], 'UserLogoutApi'); self.assertTrue(logout[2])
        self.assertEqual(logout[1]['type'], 1); self.assertEqual(logout[1]['loginDateTime'], 1797737001)

    def test_charge_list_null_only_accepted_when_length_zero(self):
        self.assertEqual(tt.scan_charge_list(dict(userId=USER_ID, userChargeList=None, length=0), USER_ID), [])
        with self.assertRaises(ProtocolError):
            tt.scan_charge_list(dict(userId=USER_ID, userChargeList=None, length=2), USER_ID)
        with self.assertRaises(ProtocolError):
            tt.scan_charge_list(dict(userId=USER_ID + 1, userChargeList=[], length=0), USER_ID)


class TicketApplyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.records = []
        self.write_patch = patch.object(tt, 'encrypted_write',
                                        side_effect=lambda path, value, exclusive=False: self.records.append((Path(path), copy.deepcopy(value))))
        self.write_patch.start()

    def tearDown(self):
        self.write_patch.stop(); self.temp.cleanup()

    def run_apply(self, rpc, review=lambda summary, budget: True, **kwargs):
        session = FakeSession(rpc)
        return tt.apply_once(session, review, notify=lambda text: None, directory=self.dir, **kwargs), session

    def test_verified_single_write_and_readback(self):
        rpc = FakeRpc([]); summaries = []
        result, session = self.run_apply(rpc, review=lambda summary, budget: summaries.append(summary) or True)
        self.assertEqual(result['state'], 'VERIFIED')
        self.assertTrue(result['ticket_granted']); self.assertTrue(result['readback_verified'])
        self.assertEqual(result['baseline_stock'], 0); self.assertEqual(result['after_stock'], 1)
        self.assertEqual(result['purchase_date'], '2026-12-20 11:34:56.0')
        self.assertEqual(result['valid_date'], '2027-03-20 04:00:00')
        self.assertEqual((result['ticket_id'], result['ticket_name'], result['price'], result['ticket_kind']),
                         (5, '区域前进速度 5 倍票', 4, 'paid'))
        writes = [c for c in rpc.calls if c['api'] == tt.API]
        self.assertEqual(len(writes), 1)
        self.assertIsNotNone(writes[0]['ticket_update']); self.assertTrue(writes[0]['ticket_update'].approved)
        self.assertEqual([c['api'] for c in rpc.calls].count('GetUserChargeApi'), 3)  # baseline, display readback, confirmation
        self.assertEqual(len(summaries), 1); self.assertEqual(summaries[0]['baseline_stock'], 0)
        self.assertEqual(self.records[-1][1]['state'], 'VERIFIED')
        self.assertEqual(self.records[-1][1]['after_charges'][0]['stock'], 1)

    def test_every_issuable_ticket_can_be_written_and_verified(self):
        for tid in tt.ISSUABLE_TICKET_IDS:
            info = tt.ticket_info(tid)
            with self.subTest(ticket_id=tid):
                rpc = FakeRpc([])
                result, _ = self.run_apply(rpc, ticket_id=tid)
                self.assertEqual(result['state'], 'VERIFIED')
                self.assertEqual(result['ticket_id'], tid)
                self.assertEqual(result['ticket_name'], info['name'])
                self.assertEqual(result['price'], info['price'])
                writes = [c for c in rpc.calls if c['api'] == tt.API]
                self.assertEqual(len(writes), 1)
                self.assertEqual(writes[0]['ticket_update'].ticket_id, tid)
                self.assertEqual(writes[0]['payload']['userChargelog']['price'], info['price'])
                self.assertTrue(self.records[-1][1]['verification']['verified'])

    def test_any_other_held_ticket_blocks_second_purchase(self):
        rpc = FakeRpc([dict(chargeId=3, stock=1, purchaseDate='2026-12-01 10:00:00.0', validDate='2027-03-01 04:00:00',
                            extNum1=0)])
        reviews = []
        result, _ = self.run_apply(rpc, review=lambda summary, budget: reviews.append(summary) or True, ticket_id=5)
        self.assertEqual(result['state'], 'ACCOUNT_HAS_OTHER_TICKET')
        self.assertFalse(result['ticket_granted']); self.assertTrue(result['blocked_by_existing_ticket'])
        self.assertEqual(result['held_tickets'][0]['chargeId'], 3)
        self.assertEqual(result['held_tickets'][0]['name'], '区域前进速度 3 倍票')
        self.assertEqual(reviews, [])
        self.assertEqual([c['api'] for c in rpc.calls if c['api'] == tt.API], [])

    def test_removed_ticket_stock_blocks_without_review(self):
        for tid in (4, 6):
            with self.subTest(ticket_id=tid):
                rpc = FakeRpc([dict(chargeId=tid, stock=1)])
                result, _ = self.run_apply(rpc, review=lambda *_: self.fail('unexpected review'))
                self.assertEqual(result['state'], 'ACCOUNT_HAS_OTHER_TICKET')
                self.assertEqual(result['held_tickets'][0]['name'], f'区域前进速度 {tid} 倍票（已移除）')
                self.assertFalse(result['ticket_write_attempted'])
                self.assertNotIn(tt.API, [call['api'] for call in rpc.calls])

    def test_event_and_link_tickets_show_catalog_names(self):
        for tid in (10005, 10105, 10205, 30001):
            with self.subTest(ticket_id=tid):
                held = tt.held_ticket_summary([dict(chargeId=tid, stock=1)])
                self.assertEqual(held[0]['name'], tt.ticket_info(tid)['name'])

    def test_unknown_ticket_id_stops_before_any_rpc(self):
        for bad in (0, 1, 4, 6, 7, 999999, True, '5'):
            rpc = FakeRpc([])
            with self.assertRaisesRegex(ValueError, '不支持该票券编号'):
                self.run_apply(rpc, ticket_id=bad)
            self.assertEqual(rpc.calls, [])

    def test_existing_stock_skips_review_and_write(self):
        rpc = FakeRpc([dict(chargeId=5, stock=2, purchaseDate='2026-11-01 10:00:00.0', validDate='2027-01-30 04:00:00')])
        reviews = []
        result, _ = self.run_apply(rpc, review=lambda summary, budget: reviews.append(summary) or True)
        self.assertEqual(result['state'], 'ALREADY_HAS_TICKET')
        self.assertFalse(result['ticket_granted']); self.assertTrue(result['already_owned'])
        self.assertEqual(result['baseline_stock'], 2); self.assertEqual(result['after_stock'], 2)
        self.assertEqual(reviews, [])
        self.assertEqual([c['api'] for c in rpc.calls if c['api'] == tt.API], [])

    def test_cancel_before_write_never_calls_write(self):
        rpc = FakeRpc([])
        result, _ = self.run_apply(rpc, review=lambda summary, budget: False)
        self.assertEqual(result['state'], 'CANCELLED_BEFORE_WRITE')
        self.assertFalse(result['ticket_granted']); self.assertFalse(result['ticket_write_attempted'])
        self.assertEqual([c['api'] for c in rpc.calls if c['api'] == tt.API], [])

    def test_baseline_change_during_review_stops_before_write(self):
        rpc = FakeRpc([])
        def review(summary, budget):
            rpc.charges = [dict(chargeId=6, stock=1, purchaseDate='2026-12-20 11:30:00.0', validDate='2027-03-20 04:00:00')]
            return True
        with self.assertRaisesRegex(ValueError, '发生变化'):
            self.run_apply(rpc, review=review)
        self.assertEqual([c['api'] for c in rpc.calls if c['api'] == tt.API], [])

    def test_accepted_but_readback_missing_is_not_success(self):
        rpc = FakeRpc([], accept=True, apply=False)
        result, _ = self.run_apply(rpc)
        self.assertEqual(result['state'], 'ACCEPTED_READBACK_NOT_VERIFIED')
        self.assertFalse(result['ticket_granted']); self.assertFalse(result['readback_verified'])
        self.assertEqual(len([c for c in rpc.calls if c['api'] == tt.API]), 1)

    def test_server_rejection_is_not_success(self):
        rpc = FakeRpc([], accept=False, apply=False)
        result, _ = self.run_apply(rpc)
        self.assertEqual(result['state'], 'SERVER_REJECTED')
        self.assertFalse(result['ticket_granted']); self.assertEqual(result['return_code'], 0)

    def test_uncertain_write_with_matching_readback_is_not_claimed_success(self):
        rpc = FakeRpc([], accept=True, apply=True, write_raises=ProtocolError('connection lost', request_sent=True))
        result, _ = self.run_apply(rpc)
        self.assertEqual(result['state'], 'READBACK_MATCHES_UNCERTAIN_WRITE')
        self.assertFalse(result['ticket_granted']); self.assertTrue(result['readback_verified'])
        self.assertEqual(len([c for c in rpc.calls if c['api'] == tt.API]), 1)

    def test_rejected_receipt_but_readback_matches_is_flagged(self):
        rpc = FakeRpc([], accept=False, apply=True)
        result, _ = self.run_apply(rpc)
        self.assertEqual(result['state'], 'READBACK_MATCHES_RECEIPT_REJECTED')
        self.assertFalse(result['ticket_granted']); self.assertTrue(result['readback_verified'])

    def test_bind_receives_real_uid_and_official_name(self):
        rpc = FakeRpc([]); seen = []
        self.run_apply(rpc, bind=lambda uid, name: seen.append((uid, name)))
        self.assertEqual(seen, [(USER_ID, '测试玩家')])


class NoSideEffectTests(unittest.TestCase):
    def test_invalid_input_never_exchanges_qr_or_logs_in(self):
        ctx = FakeContext()
        with (patch.object(tt, 'require_ready', return_value={}),
              patch.object(tt, 'ensure_context', return_value=ctx),
              patch.object(tt, '_is_game_running', return_value=False),
              patch('player_authorization.exchange', side_effect=AssertionError('must not exchange'))):
            with self.assertRaisesRegex(ValueError, '授权'):
                tt.run_ticket_grant('', False, lambda s, b: True)
            with self.assertRaisesRegex(ValueError, '登录码'):
                tt.run_ticket_grant('not-a-login-code', True, lambda s, b: True)
            with self.assertRaisesRegex(ValueError, '不支持该票券编号'):
                tt.run_ticket_grant('SGWCMAID' + 'X' * 40, True, lambda s, b: True, ticket_id=999999)
        # Invalid consent, QR or ticket selection stops before require_ready/exchange/login.

    def test_mismatched_qr_identity_stops_before_game_login(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        from player_authorization import protect
        path = Path(temp.name) / 'qr.dpapi'
        path.write_bytes(protect(json.dumps(dict(user_id=USER_ID + 1, token='synthetic-token',
                                                 selected_profile='cabinet-2')).encode('utf-8')))
        qr = 'SGWCMAID' + datetime.now(timezone(timedelta(hours=8))).strftime('%y%m%d%H%M%S') + 'X' * 40
        fake_auth = dict(protected_record=str(path))
        with (patch.object(tt, 'require_ready', return_value={}),
              patch.object(tt, 'ensure_context', return_value=FakeContext()),
              patch.object(tt, '_is_game_running', return_value=False),
              patch('player_authorization.exchange', return_value=fake_auth),
              patch.object(tt, 'OfficialRpc', side_effect=AssertionError('must not create rpc')),
              patch.object(tt, 'PlayerSession', side_effect=AssertionError('must not start game login'))):
            with self.assertRaisesRegex(ValueError, '绑定不一致'):
                tt.run_ticket_grant(qr, True, lambda s, b: True, expected_user_id=USER_ID)
        self.assertTrue(Path(str(path).replace('.dpapi', '.used')).is_file())

    def test_controller_invalid_qr_does_not_touch_network(self):
        from account_tool_service import AccountToolController
        class Profiles:
            def selected(self):
                raise AssertionError('must validate QR before profiles/network')
        controller = AccountToolController(SimpleNamespace(profiles=Profiles(), config={}))
        try:
            with self.assertRaisesRegex(ValueError, '格式无效'):
                controller.start_qr('bad', True)
            with self.assertRaisesRegex(ValueError, '授权'):
                controller.start_qr('SGWCMAID' + 'X' * 40, False)
            with self.assertRaisesRegex(ValueError, '不支持该票券编号'):
                controller.start_qr('SGWCMAID' + 'X' * 40, True, 999999)
        finally:
            controller.close()

    def test_controller_result_messages_never_call_unverified_success(self):
        from account_tool_service import AccountToolController
        for state in ('ACCEPTED_READBACK_NOT_VERIFIED', 'READBACK_MATCHES_RECEIPT_REJECTED', 'WRITE_OUTCOME_UNKNOWN', 'SERVER_REJECTED', 'ACCOUNT_HAS_OTHER_TICKET'):
            message = AccountToolController.result_message(dict(state=state, return_code=0,
                                                                held_tickets=[dict(chargeId=3, name='区域前进速度 3 倍票', stock=1)]))
            self.assertNotIn('回读核验通过', message)
            self.assertNotIn('已写入真实账号', message)
        held = AccountToolController.result_message(dict(state='ACCOUNT_HAS_OTHER_TICKET', ticket_name='区域前进速度 5 倍票', logout_confirmed=True,
                                                         held_tickets=[dict(chargeId=3, name='区域前进速度 3 倍票', stock=1)]))
        self.assertIn('区域前进速度 3 倍票', held); self.assertIn('没有写入区域前进速度 5 倍票', held)


if __name__ == '__main__':
    unittest.main()
