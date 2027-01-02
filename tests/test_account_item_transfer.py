"""Offline tests only: synthetic inventory and a recording RPC."""
import copy
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'engine/SDGB-official-integration'),
                str(ROOT / 'engine/SDGB-normal-play-adapter')]

import account_item_transfer as items
from official_player_session import DeadlineExceeded, OfficialRpc, ProtocolError, wire_components

UID = 123456
STRIDE = 10_000_000_000
READ = 'GetUserItemApi'


def item(kind=5, number=834, stock=1, valid=True):
    return dict(itemKind=kind, itemId=number, stock=stock, isValid=valid)


def page(*rows, cursor=0):
    return dict(userId=UID, userItemList=list(rows), length=len(rows), nextIndex=cursor)


def session(*responses):
    rpc = Mock()
    rpc.call.side_effect = responses
    return SimpleNamespace(user_id=UID, rpc=rpc, budget=Mock(), owns_session=True, state='LOGGED_IN')


class InventoryReadTests(unittest.TestCase):
    def test_unowned_or_closed_session_stops_before_request(self):
        for field, value in [('owns_session', False), ('state', 'CLOSED'), ('user_id', True)]:
            player = session()
            setattr(player, field, value)
            for reader in (items.read_item_baseline, items.read_user_items):
                with self.subTest(field=field, reader=reader), self.assertRaises(ValueError):
                    reader(player, [5])
            player.rpc.call.assert_not_called()

    def test_sorted_unique_segments_and_cross_segment_cursor(self):
        player = session(page(dict(item(), extra=9), cursor=5 * STRIDE + 9),
                         page(item(5, 999), item(6), cursor=6 * STRIDE + 1),
                         page(item(6)), page(item(13, 1, 123)))
        rows = items.read_user_items(player, [13, 5, 6, 5])
        self.assertEqual(rows, [item(), item(5, 999), item(6), item(13, 1, 123)])
        cursors = [5 * STRIDE, 5 * STRIDE + 9, 6 * STRIDE, 13 * STRIDE]
        self.assertEqual(player.rpc.call.call_args_list, [
            call(READ, dict(userId=UID, maxCount=100, nextIndex=i), UID, player.budget)
            for i in cursors])
        self.assertEqual(player.budget.require.call_args_list, [call(5)] * 4)

    def test_empty_null_matches_safe_null_member_without_length_field(self):
        # Real Net.VO.Mai2.UserItemResponseVO has no `length` field and SafeNullMember turns null into [].
        empty_with_len = dict(page(), userItemList=None)
        empty_real_vo = dict(userId=UID, nextIndex=0, itemKind=5, userItemList=None)
        self.assertEqual(items.read_user_items(session(empty_with_len), [5]), [])
        self.assertEqual(items.read_user_items(session(empty_real_vo), [5]), [])
        # Larger server page (>100 rows) is also accepted cleanly.
        many = [item(5, i + 1) for i in range(150)]
        self.assertEqual(len(items.read_user_items(session(dict(userId=UID, nextIndex=0, itemKind=5, userItemList=many)), [5])), 150)
        for invalid in (dict(empty_with_len, length=False), dict(empty_with_len, length=1)):
            with self.subTest(invalid=invalid), self.assertRaises(ProtocolError):
                items.read_user_items(session(invalid), [5])

    def test_page_and_row_validation(self):
        invalid = [None, [], {}, dict(page(), userId=UID + 1), dict(page(), userId=True),
                   dict(page(), nextIndex=False), dict(page(), nextIndex=-1),
                   dict(page(), nextIndex='0'), dict(page(), userItemList={}),
                   dict(page(), length=1), page(None), page({})]
        for field, value in [('itemId', False), ('itemId', -1), ('itemKind', 0), ('itemKind', True),
                             ('stock', -1), ('stock', False), ('stock', 1.0), ('isValid', 1)]:
            invalid.append(page(dict(item(), **{field: value})))
        for response in invalid:
            with self.subTest(response=response), self.assertRaises(ProtocolError):
                items.read_user_items(session(response), [5])

    def test_repeated_cursor_duplicate_rows_and_page_limit(self):
        cursor = 5 * STRIDE + 1
        for responses, reason in (
                ([page(cursor=cursor), page(cursor=cursor)], 'ITEM_PAGE_CYCLE'),
                ([page(item(), cursor=cursor), page(item())], 'ITEM_DUPLICATE'),
                ([page(item(stock=True))], 'ITEM_ROW_INVALID'),
                ([page(cursor=cursor + i) for i in range(64)], 'ITEM_PAGE_LIMIT')):
            player = session(*responses)
            with self.subTest(reason=reason), self.assertRaises(ProtocolError) as error:
                items.read_user_items(player, [5])
            self.assertEqual(error.exception.reason_code, reason)
            self.assertEqual(player.rpc.call.call_count, len(responses))
        player = session(*(page(cursor=cursor + i) for i in range(63)), page(item()))
        self.assertEqual(items.read_user_items(player, [5]), [item()])

    def test_invalid_kind_and_expired_budget_make_no_call(self):
        player = session()
        for kinds in (None, [], [5, 0], [5.0], [True], ['5'], [99]):
            with self.subTest(kinds=kinds), self.assertRaises(ValueError):
                items.read_item_baseline(player, kinds)
        player.budget.require.side_effect = DeadlineExceeded()
        with self.assertRaises(DeadlineExceeded):
            items.read_user_items(player, [5])
        player.rpc.call.assert_not_called()

    def test_expiry_before_second_page_does_not_return_partial_data(self):
        player = session(page(item(), cursor=5 * STRIDE + 1))
        player.budget.require.side_effect = [60, DeadlineExceeded()]
        with self.assertRaises(DeadlineExceeded):
            items.read_user_items(player, [5])
        self.assertEqual(player.rpc.call.call_count, 1)


def baseline_responses():
    return [
        dict(userId=UID, banState=0, userData=dict(playCount=0, playerRating=0)),
        dict(userId=UID, userExtend={}), dict(userId=UID, userOption={}),
        dict(userId=UID, userRating={}), dict(userActivity={}),
        dict(userId=UID, userChargeList=[]), dict(userId=UID, userMissionDataList=[]),
        page(item(13, 1, 50))]


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.responses = baseline_responses()

    def test_inspect_mile(self):
        self.responses[0]['userData']['userName'] = '玩家'
        player = session(*self.responses)
        bind, notify = Mock(), Mock()
        result = items.inspect_once(player, 'inspect_mile', dict(amount=100), notify, bind, UID)
        bind.assert_called_once_with(UID, '玩家')
        notify.assert_called_once_with('正在只读查询真实账号资料与物品库存；不会写入服务器……')
        self.assertEqual(result['mode'], 'ACCOUNT_ITEM_READONLY_V1')
        self.assertEqual(result['state'], 'READ_OK')
        self.assertEqual(result['official_name'], '玩家')
        self.assertEqual(result['user_mask'], '…3456')
        self.assertIs(result['write_attempted'], False)
        self.assertIs(result['read_only'], True)
        self.assertEqual(result['preview']['target_stock'], 150)
        self.assertIn('50', result['before_summary'])
        self.assertIn('+100 后为 150', result['after_summary'])
        self.assertEqual(player.rpc.call.call_args.args[1]['nextIndex'], 13 * STRIDE)

    def test_inspect_song_queries_only_requested_kinds_and_music(self):
        player = session(*self.responses[:-1], page(item()), page())
        result = items.inspect_once(player, 'inspect_song',
                                    dict(music_id=834, kinds=['remaster'], music_title='曲名'))
        self.assertEqual(result['state'], 'READ_OK')
        self.assertEqual(result['target_label'], '曲名')
        self.assertEqual(result['preview']['missing_kinds'], ['remaster'])
        self.assertIn('music', result['before_summary'])
        self.assertIn('remaster', result['after_summary'])
        self.assertIn('未写入', result['after_summary'])
        self.assertEqual([c.args[1]['nextIndex'] for c in player.rpc.call.call_args_list
                          if c.args[0] == READ], [5 * STRIDE, 7 * STRIDE])

    def test_inspect_rejects_before_rpc(self):
        player = session()
        for action, expected in [('inspect_mile', UID + 1), ('grant_mile', UID)]:
            with self.assertRaises(ValueError):
                items.inspect_once(player, action, dict(amount=10), expected_user_id=expected)
        player.owns_session = False
        with self.assertRaises(ValueError):
            items.inspect_once(player, 'inspect_mile', dict(amount=10))
        player.rpc.call.assert_not_called()

    def test_baseline_reads_only_expected_nodes_in_order(self):
        player = session(*self.responses)
        snapshot = items.read_item_baseline(player, [13])
        self.assertEqual([c.args[0] for c in player.rpc.call.call_args_list],
                         ['GetUserDataApi', 'GetUserExtendApi', 'GetUserOptionApi',
                          'GetUserRatingApi', 'GetUserActivityApi', 'GetUserChargeApi',
                          'GetUserMissionDataApi', READ])
        self.assertEqual(snapshot['items'], [item(13, 1, 50)])
        self.assertEqual(snapshot['activity'], self.responses[4])
        self.assertEqual(snapshot['profile'], self.responses[0])

    def test_mismatch_on_any_read_including_activity_aborts_immediately(self):
        for i in range(len(self.responses)):
            responses = copy.deepcopy(self.responses)
            responses[i]['userId'] = UID + 1
            player = session(*responses)
            with self.subTest(index=i), self.assertRaises(ProtocolError):
                items.read_item_baseline(player, [13])
            self.assertEqual(player.rpc.call.call_count, i + 1)

    def test_restricted_or_incomplete_profiles(self):
        profile = self.responses[0]
        for change in (dict(banState=False), dict(banState=1), dict(userData={}),
                       dict(userData=dict(playCount=False, playerRating=0)),
                       dict(userData=dict(playCount=0, playerRating=-1)),
                       dict(userData=dict(playCount=1, playerRating=1, banState=2))):
            with self.subTest(change=change), self.assertRaises(ProtocolError):
                items.read_item_baseline(session(dict(profile, **change)), [13])


class PreviewTests(unittest.TestCase):
    def test_unread_categories_do_not_count_as_empty_inventory(self):
        baseline = dict(items=[], item_kinds=[5])
        with self.assertRaises(ValueError):
            items.preview_mile(baseline, 10)
        with self.assertRaises(ValueError):
            items.preview_song(baseline, 834, ['master'])

    def test_amount_range_and_type(self):
        for amount in (1, 99999):
            self.assertEqual(items.validate_mile_params(dict(amount=amount)), dict(amount=amount))
        for bad in (None, {}, [], dict(amount=True), dict(amount=0), dict(amount=100000),
                    dict(amount=-1), dict(amount=1.0), dict(amount='2')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                items.validate_mile_params(bad)

    def test_mile_cap_and_missing_balance(self):
        for stock, target, delta in [(None, 50, 50), (12, 62, 50), (99998, 99999, 1),
                                     (99999, 99999, 0), (100000, 100000, 0)]:
            baseline = dict(items=[item(13, 2, 90)])
            if stock is not None:
                baseline['items'].append(item(13, 1, stock))
            original = copy.deepcopy(baseline)
            with self.subTest(stock=stock):
                result = items.preview_mile(baseline, 50)
                self.assertEqual(result['baseline_stock'], stock or 0)
                self.assertEqual(result['target_stock'], target)
                self.assertEqual(result['actual_added'], delta)
                self.assertEqual(result['already_satisfied'], delta == 0)
                self.assertEqual(result['state_hint'], 'ALREADY_AT_CAP' if not delta else 'PREVIEW_ONLY')
                self.assertEqual(baseline, original)

    def test_song_validation_and_order(self):
        params = dict(music_id=999999, kinds=('remaster', 'music', 'master', 'master'), music_title='曲名')
        self.assertEqual(items.validate_unlock_params(params),
                         dict(params, kinds=['music', 'master', 'remaster']))
        self.assertEqual(items.validate_unlock_params(dict(music_id=1, kinds=['master']))['kinds'],
                         ['music', 'master'])
        for key, value in [('music_id', 0), ('music_id', -1), ('music_id', True), ('music_id', 1000000),
                           ('music_id', 1.0), ('kinds', []), ('kinds', 'music'),
                           ('kinds', ['unknown']), ('kinds', [[]]), ('music_title', None)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                items.validate_unlock_params(dict(params, **{key: value}))

    def test_song_missing_partial_invalid_and_complete(self):
        cases = [([], ['music'], ['music']),
                 ([item(5, 835)], ['master'], ['music', 'master']),
                 ([item(), item(6, stock=0), item(7, valid=False)], ['remaster', 'master'],
                  ['master', 'remaster']),
                 ([item(), item(6), item(7)], ['remaster', 'master'], [])]
        for rows, kinds, missing in cases:
            with self.subTest(rows=rows):
                snapshot = copy.deepcopy(rows)
                result = items.preview_song(dict(items=rows), 834, kinds)
                self.assertEqual(result['missing_kinds'], missing)
                self.assertEqual(result['already_satisfied'], not missing)
                self.assertEqual(result['state_hint'], 'PREVIEW_ONLY' if missing else 'ALREADY_UNLOCKED')
                self.assertEqual(rows, snapshot)

    def test_snapshot_comparison_requires_exact_targets_and_unchanged_other_rows(self):
        before = [item(), item(6, stock=0)]
        expected = [item(6), item(7)]
        after = [item(7), item(), item(6)]
        self.assertTrue(items.verify_items(before, after, expected)['verified'])
        for bad in (after[1:], after[:-1], [*expected, item(stock=2)], expected,
                    [*after, item(5, 12)], [item(), item(6), item(7, valid=False)],
                    [item(), item(6, stock=2), item(7)]):
            with self.subTest(bad=bad):
                self.assertFalse(items.verify_items(before, bad, expected)['verified'])
        self.assertFalse(items.verify_items(before, before, [])['verified'])
        with self.assertRaises(ProtocolError):
            items.verify_items(before, after + [item()], expected)


class InspectionFlowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.record = self.root / 'auth.dpapi'
        self.record.write_bytes(b'opaque')
        self.secret = dict(selected_profile='cabinet-2', user_id=UID, token='private-token')
        self.auth = Mock()
        self.auth.exchange.return_value = dict(protected_record=self.record)
        self.auth.protect.side_effect = lambda data, decrypt: json.dumps(self.secret)
        self.enterContext(patch.dict(sys.modules, player_authorization=self.auth))
        self.game = self.enterContext(patch.object(items, '_is_game_running', return_value=False))
        self.context = self.enterContext(patch.object(items, 'ensure_context'))
        self.qr = self.enterContext(patch.object(items.QrBudget, 'from_qr'))
        self.rpc = self.enterContext(patch.object(items, 'OfficialRpc'))
        self.rpc.return_value.events = [dict(api=READ, request_sent=True, token='private-token')]
        self.factory = self.enterContext(patch.object(items, 'PlayerSession'))
        self.player = self.factory.return_value
        self.player.user_id = UID
        self.player.owns_session = True
        self.player.state = 'LOGGED_IN'
        self.player.rpc = self.rpc.return_value
        self.player.__exit__.side_effect = self.close
        snapshot = dict(profile=dict(userData=dict(userName='private-name')), items=[])
        self.baseline = self.enterContext(patch.object(items, 'read_item_baseline', return_value=snapshot))

    def close(self, *args):
        self.player.state = 'CLOSED'
        return False

    def inspect(self, **updates):
        args = dict(qr='private-qr', consent=True, action='inspect_mile', params=dict(amount=1),
                    expected_user_id=UID, evidence_dir=self.root)
        return items.run_account_item_inspection(**{**args, **updates})

    def test_preflight_stops_before_exchange(self):
        for changes in (dict(consent=1), dict(expected_user_id=True), dict(expected_user_id=0),
                        dict(action='unlock_song'), dict(params=dict(amount=False)),
                        dict(action='inspect_song', params=dict(music_id=1, kinds=[]))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.inspect(**changes)
        self.game.assert_not_called()
        self.game.return_value = True
        with self.assertRaises(ValueError):
            self.inspect()
        self.context.assert_not_called()
        self.game.return_value = False
        with self.assertRaises(ValueError):
            self.inspect(cancel=lambda: True)
        self.auth.exchange.assert_not_called()

    def test_identity_mismatch_consumes_record_without_login(self):
        with self.assertRaises(ValueError):
            self.inspect(expected_user_id=UID + 1)
        self.assertTrue(self.record.with_suffix('.used').exists())
        with self.assertRaises(FileExistsError):
            self.inspect()
        self.factory.assert_not_called()

    def test_wrong_profile_rejected(self):
        self.secret['selected_profile'] = 'other'
        with self.assertRaises(ValueError):
            self.inspect()
        self.rpc.assert_not_called()

    def test_success_and_sanitized_evidence(self):
        result = self.inspect(action='inspect_song',
                              params=dict(music_id=834, music_title='private-title', kinds=['master']))
        self.auth.exchange.assert_called_once_with('private-qr', True, preflight_revision=items.MODE)
        self.auth.protect.assert_called_once_with(b'opaque', decrypt=True)
        self.factory.assert_called_once_with(self.rpc.return_value, self.context.return_value,
                                             self.qr.return_value, UID, 'private-token', logout_type=1)
        self.player.start.assert_called_once_with(True)
        self.assertIsInstance(self.player.budget, items.OperationBudget)
        self.assertEqual(result['state'], 'READ_OK')
        self.assertTrue(result['logout_confirmed'])
        self.assertFalse(result['write_attempted'])
        path = Path(result['public_evidence'])
        self.assertRegex(path.name, r'^account-item-read-[a-f0-9]{32}\.json$')
        raw = path.read_text(encoding='utf-8')
        self.assertNotIn('private-', raw)
        self.assertNotIn(str(UID), raw)
        self.assertEqual(json.loads(raw)['rpc_events'], [dict(api=READ, request_sent=True)])

    def test_logout_failure_preserves_preview(self):
        self.player.__exit__.side_effect = RuntimeError('private-token')
        result = self.inspect()
        self.assertEqual(result['state'], 'READ_OK_LOGOUT_UNCONFIRMED')
        self.assertFalse(result['logout_confirmed'])
        self.assertEqual(result['preview']['target_stock'], 1)
        self.assertNotIn('private-token', Path(result['public_evidence']).read_text(encoding='utf-8'))

    def test_read_failure_still_closes(self):
        self.baseline.side_effect = ProtocolError('private-token')
        result = self.inspect()
        self.assertEqual(result['state'], 'STOPPED_WITH_ERROR')
        self.assertTrue(result['logout_confirmed'])
        self.assertNotIn('preview', result)
        self.assertNotIn('private-token', Path(result['public_evidence']).read_text(encoding='utf-8'))

    def test_unexpected_write_event_is_not_reported_as_read_success(self):
        self.rpc.return_value.events.append(dict(api='UpsertUnexpectedApi'))
        with self.assertRaises(AssertionError):
            self.inspect()


def write_fixture():
    player = session()
    player.login_id = 123
    player.login_date_time = 1700000000
    player.rpc.context = SimpleNamespace(
        auth_time_utc=1700000000, client_id='TEST1234567', place_id=1,
        place_name='test', region_id=1, region_name='test', country='CHN')
    baseline = items.read_item_baseline(session(*baseline_responses()), [13])
    return player, baseline


class ItemWriteTests(unittest.TestCase):
    def setUp(self):
        self.player, self.base = write_fixture()

    def test_payload_maps_inner_nodes_and_only_item_changes(self):
        self.base['rating']['userRating'] = dict(rating=42)
        self.base['activity']['userActivity'] = dict(activityId=7)
        rows = [item(13, 1, 60)]
        payload = items.build_item_upsert_payload(
            self.base, self.player.rpc.context, UID, self.player.login_id,
            self.player.login_date_time, rows, '0')['upsertUserAll']
        self.assertEqual(payload['userRatingList'], [dict(rating=42)])
        self.assertEqual(payload['userActivityList'], [dict(activityId=7)])
        self.assertEqual(payload['userMusicDetailList'], [])
        self.assertEqual(payload['userItemList'], rows)
        self.assertEqual(payload['isNewItemList'], '0')

    def test_validate_wire_requires_approval_and_checks_frozen_content(self):
        plan = items.prepare_mile_grant(self.player, self.base, 10)['plan']
        self.assertIs(plan.approved, False)
        with self.assertRaises(ValueError):
            plan.validate_wire(items.API, plan.payload, UID)
        plan = replace(plan, approved=True)
        plan.validate_wire(items.API, plan.payload, UID)
        for field, change in (
                ('stock', lambda body: body['userItemList'][0].update(stock=999)),
                ('playCount', lambda body: body['userData'][0].update(playCount=1)),
                ('banState', lambda body: body['userData'][0].update(banState=1)),
                ('music', lambda body: body['userMusicDetailList'].append(dict(musicId=834)))):
            with self.subTest(field=field):
                payload = plan.payload
                change(payload['upsertUserAll'])
                with self.assertRaises(ValueError):
                    plan.validate_wire(items.API, payload, UID)
                # Keep the bytes consistent to exercise the semantic checks too.
                raw = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
                frozen = replace(plan, request_bytes=raw)
                with self.assertRaises(ValueError):
                    frozen.validate_wire(items.API, payload, UID)

    def test_mile_new_existing_and_cap(self):
        for stock, target, flag in [(None, 10, '1'), (50, 60, '0'), (99998, 99999, '0')]:
            with self.subTest(stock=stock):
                rows = [] if stock is None else [item(13, 1, stock)]
                result = items.prepare_mile_grant(self.player, dict(self.base, items=rows), 10)
                body = result['plan'].payload['upsertUserAll']
                self.assertEqual(body['userItemList'], [item(13, 1, target)])
                self.assertEqual(body['isNewItemList'], flag)
        full = dict(self.base, items=[item(13, 1, 99999)])
        result = items.prepare_mile_grant(self.player, full, 10)
        self.assertEqual(result['state_hint'], 'ALREADY_AT_CAP')
        self.assertIsNone(result['plan'])

    def test_song_only_missing_or_invalid_difficulties(self):
        base = dict(self.base, items=[item(), item(6, valid=False)], item_kinds=[5, 6, 7])
        kinds = ['master', 'remaster']
        result = items.prepare_song_unlock(self.player, base, 834, kinds)
        body = result['plan'].payload['upsertUserAll']
        self.assertEqual(body['userItemList'], [item(6), item(7)])
        self.assertEqual(body['isNewItemList'], '01')
        base['items'] = [item(), item(6), item(7)]
        result = items.prepare_song_unlock(self.player, base, 834, kinds)
        self.assertEqual(result['state_hint'], 'ALREADY_UNLOCKED')
        self.assertIsNone(result['plan'])


class ApplyItemTests(unittest.TestCase):
    def setUp(self):
        self.player, self.base = write_fixture()
        self.review = Mock(return_value=True)
        self.enterContext(patch('account_item_transfer.wait_for_write_window'))
        self.enterContext(patch('account_item_transfer.encrypted_write'))
        self.baseline = self.enterContext(patch.object(
            items, 'read_item_baseline', side_effect=[self.base, copy.deepcopy(self.base)]))
        self.readback = self.enterContext(patch.object(
            items, 'read_user_items', return_value=[item(13, 1, 60)]))
        self.player.rpc.call.side_effect = [dict(returnCode=1)]

    def apply(self):
        return items.apply_item_once(self.player, 'grant_mile', dict(amount=10),
                                     self.review, directory=ROOT, expected_user_id=UID)

    def test_verified_readback(self):
        self.assertEqual(self.apply()['state'], 'VERIFIED')
        self.review.assert_called_once()
        self.readback.assert_called_once()
        self.player.rpc.call.assert_called_once()
        self.assertEqual(self.player.rpc.call.call_args.args[0], 'UpsertUserAllApi')

    def test_unverified_readback_does_not_retry(self):
        self.readback.return_value = [item(13, 1, 50)]
        self.assertEqual(self.apply()['state'], 'ACCEPTED_READBACK_NOT_VERIFIED')
        self.readback.assert_called_once()
        self.player.rpc.call.assert_called_once()

    def test_server_rejected(self):
        self.player.rpc.call.side_effect = [dict(returnCode=0)]
        self.readback.return_value = [item(13, 1, 50)]
        self.assertEqual(self.apply()['state'], 'SERVER_REJECTED')
        self.player.rpc.call.assert_called_once()

    def test_cancelled_before_write(self):
        self.review.return_value = False
        self.assertEqual(self.apply()['state'], 'CANCELLED_BEFORE_WRITE')
        self.player.rpc.call.assert_not_called()

    def test_changed_baseline_after_review_aborts_before_send(self):
        self.baseline.side_effect = [self.base, dict(self.base, items=[item(13, 1, 51)])]
        with self.assertRaises(ValueError):
            self.apply()
        self.review.assert_called_once()
        self.assertEqual(self.baseline.call_count, 2)
        self.player.rpc.call.assert_not_called()


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.context = SimpleNamespace(origin='https://maimai-gm.wahlap.com:42081/Maimai2Servlet/')
        self.rpc = OfficialRpc.__new__(OfficialRpc)
        self.rpc.context = self.context
        self.rpc.key, self.rpc.iv, self.rpc.salt = b'k' * 32, b'i' * 16, 'synthetic'
        self.payload = dict(userId=UID, nextIndex=5 * STRIDE, maxCount=100)

    def wire(self, api, **updates):
        return wire_components(api, self.payload, UID, self.context, self.rpc.key,
                               self.rpc.iv, self.rpc.salt, **updates)

    def test_read_allowed_only_for_bound_user(self):
        from official_game_readonly import decode_json
        _, _, _, body = self.wire(READ)
        self.assertEqual(decode_json(body, self.rpc.key, self.rpc.iv), self.payload)
        self.payload['userId'] = UID + 1
        with self.assertRaisesRegex(ValueError, '身份不一致'):
            self.wire(READ)

    def test_all_update_combinations_mutually_exclusive_before_encoding(self):
        from itertools import combinations
        names = ('score_update', 'ticket_update', 'account_item_update')
        with patch('official_player_session.encode_json') as encode:
            for pair in [*combinations(names, 2), names]:
                kwargs = dict.fromkeys(pair, False)
                with self.subTest(pair=pair):
                    with self.assertRaisesRegex(ValueError, '只能使用一种'):
                        self.wire('UpsertUserAllApi', **kwargs)
                    with self.assertRaisesRegex(ValueError, '只能使用一种'):
                        self.rpc.call('UpsertUserAllApi', self.payload, UID, **kwargs)
            encode.assert_not_called()

    def test_item_write_requires_approved_plan_and_full_save_route(self):
        player, base = write_fixture()
        plan = replace(items.prepare_mile_grant(player, base, 10)['plan'], approved=True)
        self.assertIsInstance(plan, items.PreparedAccountItemUpdate)
        self.payload = plan.payload
        with patch('official_player_session.encode_json', return_value=b'encoded') as encode:
            with self.assertRaisesRegex(ValueError, '账号物品写入仅允许已冻结并本人确认的单次方案'):
                self.wire('UpsertUserAllApi', account_item_update=object())
            for api in (READ, 'UserLoginApi', 'UpsertUserChargelogApi'):
                for candidate in (object(), plan):
                    with self.subTest(api=api, candidate=type(candidate)):
                        with self.assertRaisesRegex(ValueError, '账号物品写入方案只能用于完整存档接口'):
                            self.wire(api, account_item_update=candidate)
            encode.assert_not_called()
            result = self.wire('UpsertUserAllApi', account_item_update=plan)
            self.assertEqual(result[3], b'encoded')
            encode.assert_called_once()

    def test_item_revisions_wired_into_player_authorization_exchange(self):
        from datetime import datetime, timedelta, timezone
        import player_authorization
        import ticket_transfer as tt
        now = datetime.now(timezone(timedelta(hours=8)))
        qr = 'SGWCMAID' + now.strftime('%y%m%d%H%M%S') + 'X' * 40
        for rev in (items.MODE, items.WRITE_MODE):
            calls = []
            with (
                tempfile.TemporaryDirectory() as tmp,
                patch.object(player_authorization, 'ROOT', Path(tmp)),
                patch.object(tt, 'require_ready', side_effect=lambda: calls.append(rev) or {}),
            ):
                (Path(tmp) / 'evidence').mkdir()
                with self.assertRaisesRegex(ValueError, '官服联网检查|最近一次机台联网检查|请先运行'):
                    player_authorization.exchange(qr, True, preflight_revision=rev)
            self.assertEqual(calls, [rev])

    def test_build_item_upsert_skips_null_optional_baseline_nodes(self):
        player, base = write_fixture()
        base['item_kinds'] = [5, 6, 7]
        base['items'] = []
        base['activity'] = {'userActivity': None}
        base['extend'] = {'userId': UID, 'userExtend': None}
        prep = items.prepare_song_unlock(player, base, 11820, ['music', 'master', 'remaster'], 'Xaleid◆scopiX')
        nodes = prep['payload']['upsertUserAll']
        self.assertNotIn('userActivityList', nodes)
        self.assertNotIn('userExtend', nodes)
        self.assertEqual(len(nodes['userItemList']), 3)
        self.assertEqual(nodes['isNewItemList'], '111')


if __name__ == '__main__':
    unittest.main()
