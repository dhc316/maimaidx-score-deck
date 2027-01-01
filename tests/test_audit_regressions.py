"""Offline regression tests for account writes, sessions and result handling."""

import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / "app"),
    str(ROOT / "engine" / "SDGB-official-integration"),
    str(ROOT / "engine" / "SDGB-normal-play-adapter"),
]

import account_item_transfer as ait
import final_readback as fr
import official_player_session as ops
import response_diagnostics as rd
import result_badges as rb


USER_ID = 123456
LOGIN_TIME = 1700000000


def _context():
    return SimpleNamespace(
        auth_time_utc=LOGIN_TIME, client_id="TEST1234567",
        place_id=1, place_name="test", region_id=1, region_name="test",
        country="CHN",
    )


class AuditRegressionTests(unittest.TestCase):
    def test_chained_comparison_rejects_non_positive_login_ids(self):
        items = [dict(itemKind=13, itemId=1, stock=60, isValid=True)]
        baseline_profile_bytes = json.dumps(dict(
            userId=USER_ID, banState=0, userData=dict(playCount=0, playerRating=0),
        )).encode()
        for login_id, login_date_time in ((0, LOGIN_TIME), (123, 0)):
            with self.subTest(login_id=login_id, login_date_time=login_date_time):
                payload = dict(
                    userId=USER_ID, playlogId=login_id, loginDateTime=login_date_time,
                    isEventMode=False, isFreePlay=False, userPlaylogList=[],
                    upsertUserAll=dict(
                        userData=[dict(playCount=0, playerRating=0, banState=0)],
                        userMusicDetailList=[], isNewMusicDetailList="",
                        userItemList=items, isNewItemList="0",
                    ),
                )
                plan = ait.PreparedAccountItemUpdate(
                    request_bytes=ait.canonical(payload),
                    baseline_profile_bytes=baseline_profile_bytes,
                    user_id=USER_ID, login_id=login_id, login_date_time=login_date_time,
                    action="grant_mile", expected_items_bytes=ait.canonical(items),
                    approved=True,
                )
                with self.assertRaises(ValueError):
                    plan.validate_wire(ait.API, payload, USER_ID)

    def test_apply_item_once_persists_write_attempted_even_when_record_save_fails(self):
        rpc = Mock()
        rpc.call.return_value = {"returnCode": 1}
        rpc.events = [{"api": "UpsertUserAllApi", "request_sent": True}]
        rpc.context = _context()
        player = Mock(
            user_id=USER_ID, owns_session=True, state="LOGGED_IN",
            login_id=123, login_date_time=LOGIN_TIME, rpc=rpc,
        )
        item = dict(itemKind=13, itemId=1, stock=50, isValid=True)
        baseline = dict(
            profile=dict(userId=USER_ID, banState=0, userData=dict(playCount=0, playerRating=0)),
            extend=dict(userId=USER_ID, userExtend={}),
            option=dict(userId=USER_ID, userOption={}),
            rating=dict(userId=USER_ID, userRating={}),
            activity=dict(userActivity={}),
            charge=dict(userId=USER_ID, userChargeList=[]),
            mission=dict(userId=USER_ID, userMissionDataList=[]),
            items=[item], item_kinds=[13],
        )

        def save_record(*args, **kwargs):
            if save.call_count > 1:
                raise OSError("disk full")

        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(ait, "wait_for_write_window", return_value=None),
            patch.object(ait, "read_item_baseline", side_effect=[baseline, deepcopy(baseline)]),
            patch.object(ait, "read_user_items", return_value=[dict(item, stock=60)]),
            patch.object(ait, "encrypted_write", side_effect=save_record) as save,
        ):
            result = ait.apply_item_once(
                player, "grant_mile", {"amount": 10}, lambda summary, budget: True,
                directory=Path(tmp), expected_user_id=USER_ID,
            )
        self.assertGreaterEqual(save.call_count, 2)
        self.assertEqual(result["state"], "VERIFIED")
        self.assertIs(result["write_attempted"], True)
        self.assertIs(result["readback_verified"], True)
        self.assertEqual(result.get("record_save_error_type"), "OSError")

    def test_login_malformed_return_code_keeps_unknown_state_for_logout(self):
        rpc = Mock()
        context = SimpleNamespace(
            region_id=1, place_id=1, client_id="TEST1234567",
            region_name="test", place_name="test", max_music_count=50,
            timezone_offset=28800, auth_time_utc=1700000000,
        )
        budget = Mock()
        budget.clock.return_value = 1700000000
        rpc.events = []
        rpc.call.side_effect = [
            {"userId": USER_ID, "isLogin": False, "banState": 0, "errorId": 0},
            {"returnCode": None},
            {"returnCode": 1},
        ]
        session = ops.PlayerSession(
            rpc, context, budget, USER_ID, "synthetic-token", logout_type=1,
        )
        with self.assertRaises(ops.ProtocolError):
            session.start(True)
        self.assertEqual(session.state, "LOGIN_OUTCOME_UNKNOWN")
        rpc.call.reset_mock()
        session.close()
        self.assertEqual(rpc.call.call_args.args[0], "UserLogoutApi")
        self.assertEqual(session.state, "CLOSED")

    def test_response_diagnostics_redacts_newly_added_sensitive_keys(self):
        out = rd.safe_response({
            "keychip": "v0", "full_serial": "v1", "clientId": "v2",
            "sessionId": "v3", "secret": "v4", "apiKey": "v5", "safeField": "keep",
        })
        for key in ("keychip", "full_serial", "clientId", "sessionId", "secret", "apiKey"):
            with self.subTest(key=key):
                self.assertEqual(out[key], "[REDACTED]")
        self.assertEqual(out["safeField"], "keep")

    def test_result_badges_rejects_unicode_superscript_digits(self):
        with self.assertRaises(ValueError):
            rb.sync_code("²")

    def test_final_readback_result_message_handles_none_fields(self):
        self.assertIsInstance(fr.result_message({"state": None, "error": None}), str)
