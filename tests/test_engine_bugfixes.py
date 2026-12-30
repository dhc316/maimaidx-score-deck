import copy
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / 'app'),
    str(ROOT / 'engine/SDGB-official-integration'),
    str(ROOT / 'engine/SDGB-normal-play-adapter'),
]

import native_context
import normal_play_core as npc
import round_transfer as rt_mod
import score_transfer as st
import standalone_transfer_v3 as v3
import ticket_transfer as tt


def _sample_case(achievement='79.9999', score_rank=None):
    notes = 10
    case = dict(
        best_score_only_approved=True,
        music_id=8,
        packet_music_id=8,
        packet_music_id_mapping_verified=True,
        difficulty_index=0,
        difficulty='BASIC',
        chart_type='STD',
        achievement=achievement,
        dx_score=notes * 3,
        max_combo=notes,
        max_combo_total=notes,
        fast=0,
        late=0,
        per_note_type_judges={
            'tap': dict(critical_perfect=notes, perfect=0, great=0, good=0, miss=0),
            'hold': dict(critical_perfect=0, perfect=0, great=0, good=0, miss=0),
            'slide': dict(critical_perfect=0, perfect=0, great=0, good=0, miss=0),
            'touch': dict(critical_perfect=0, perfect=0, great=0, good=0, miss=0),
            'break': dict(critical_perfect=0, perfect=0, great=0, good=0, miss=0),
        },
        simulated_normal_play=dict(mode='NORMAL_SINGLE_PLAY_V4', authorized_by_user=True),
    )
    if score_rank is not None:
        case['score_rank'] = score_rank
    return case


class EngineBugfixTests(unittest.TestCase):
    def test_ticket_run_refreshes_expired_healthcheck_before_require_ready(self):
        order = []
        refreshed = [False]

        def fake_ensure(notify=lambda text: None):
            order.append('ensure_context')
            refreshed[0] = True
            return SimpleNamespace(place_name='测试门店', client_id='A63E01E1191')

        def fake_latest():
            order.append('latest_context')
            if not refreshed[0]:
                raise ValueError('机台联网检查已过期；先刷新，不消耗登录码')
            return SimpleNamespace(place_name='测试门店', client_id='A63E01E1191')

        qr = 'SGWCMAID' + datetime.now(timezone(timedelta(hours=8))).strftime('%y%m%d%H%M%S') + 'X' * 40
        with patch.object(tt, '_is_game_running', return_value=False), \
             patch.object(tt, 'ensure_context', side_effect=fake_ensure), \
             patch.object(tt, 'local_readiness', return_value={}), \
             patch.object(tt, 'latest_context', side_effect=fake_latest), \
             patch('player_authorization.exchange', side_effect=AssertionError('should stop on cancel')):
            with self.assertRaisesRegex(ValueError, '已取消'):
                tt.run_ticket_grant(qr, True, lambda s, b: True, cancel=lambda: True)
        self.assertEqual(order, ['ensure_context', 'latest_context'])

    def test_ensure_context_checks_local_readiness_before_live_healthcheck(self):
        with patch.object(tt, 'local_readiness', side_effect=ValueError('缺少本地配置')), \
             patch.object(tt, 'latest_context', side_effect=AssertionError('must not check latest_context')), \
             patch('subprocess.run', side_effect=AssertionError('must not run live_healthcheck')):
            with self.assertRaisesRegex(ValueError, '缺少本地配置'):
                tt.ensure_context()

    def test_process_iter_tolerates_no_such_process_and_access_denied(self):
        class FlakyProc:
            def __init__(self, exc):
                self._exc = exc

            def name(self):
                raise self._exc

        class GameProc:
            info = {'name': 'Sinmai.exe'}

        class OtherProc:
            info = {'name': 'explorer.exe'}

        for module in (tt, rt_mod):
            with patch('psutil.process_iter', return_value=[
                FlakyProc(psutil.NoSuchProcess(1)),
                FlakyProc(psutil.AccessDenied(2)),
                OtherProc(),
            ]):
                self.assertFalse(module._is_game_running())
            with patch('psutil.process_iter', return_value=[
                FlakyProc(psutil.AccessDenied(2)),
                GameProc(),
            ]):
                self.assertTrue(module._is_game_running())

    def test_round_transfer_clears_current_job_on_early_failures(self):
        fake_job = dict(cases=[], track_seconds=150)
        with patch.object(rt_mod, 'require_ready', side_effect=ValueError('preflight failed')):
            with self.assertRaisesRegex(ValueError, 'preflight failed'):
                rt_mod.run_transfer(fake_job, 'bad-qr', True, lambda s, b: True)
        self.assertIsNone(rt_mod.CURRENT_JOB)

        with patch.object(rt_mod, 'require_ready', return_value={}), \
             patch.object(rt_mod, '_is_game_running', return_value=True):
            with self.assertRaisesRegex(ValueError, '正常退出游戏'):
                rt_mod.run_transfer(fake_job, 'bad-qr', True, lambda s, b: True)
        self.assertIsNone(rt_mod.CURRENT_JOB)

    def test_score_rank_derived_from_achievement_and_bounded_to_13(self):
        cases = [
            ('0.0000', 0),
            ('79.9999', 4),
            ('80.0000', 5),
            ('97.0000', 8),
            ('100.0361', 12),
            ('100.5000', 13),
            ('101.0000', 13),
        ]
        for ach, expected_rank in cases:
            case = _sample_case(ach)
            self.assertEqual(npc.spec(case)['score_rank'], expected_rank, ach)
            self.assertEqual(st.offline_plan(case)['scoreRank'], expected_rank, ach)

        for bad_rank in (-1, 14, 15):
            case = _sample_case('100.0000', score_rank=bad_rank)
            with self.assertRaisesRegex(ValueError, '评级'):
                npc.spec(case)
            with self.assertRaisesRegex(ValueError, '评级'):
                st.offline_plan(case)

    def test_is_clear_matches_80_percent_threshold(self):
        ctx = npc.prepare_context(native_context.context())
        ctx['clientId'] = 'A63E01E1191'
        chart_key = (8, 0)
        notes = ctx['catalog'][chart_key]['maxNotes']
        machine = SimpleNamespace(
            client_id='A63E01E1191',
            place_id=100,
            place_name='TestStore',
            region_id=1,
            region_name='TestRegion',
            country='CHN',
            auth_time_utc=1797737000,
            timezone_offset=28800,
        )
        snapshot = dict(
            rows=[],
            profile=dict(
                userId=12345,
                banState=0,
                userData=dict(
                    playCount=10,
                    currentPlayCount=1,
                    playerOldRating=0,
                    playerNewRating=0,
                    musicRating=0,
                    playerRating=0,
                    highestRating=0,
                    gradeRating=0,
                    lastRomVersion='1.55.01',
                    lastDataVersion=ctx['nativeData'],
                    charaSlot=[0, 0, 0, 0, 0],
                ),
            ),
            rating=dict(
                userRating=dict(
                    ratingList=[],
                    newRatingList=[],
                    nextRatingList=[],
                    nextNewRatingList=[],
                    udemae=dict(classValue=0),
                )
            ),
            option=dict(userOption=dict(dispJudge=0)),
            extend=dict(userExtend={}),
            activity=dict(userActivity={}),
            charge=dict(userChargeList=[], length=0),
            mission=dict(),
            characters=dict(userCharacterList=[]),
        )
        for ach, expected_clear in (('79.9999', False), ('80.0000', True), ('100.5000', True)):
            case = _sample_case(ach)
            case['max_combo'] = notes
            case['max_combo_total'] = notes
            case['dx_score'] = notes * 3
            case['per_note_type_judges']['tap']['critical_perfect'] = notes
            base, _, _ = v3.build_payload(case, snapshot, machine, 12345, 999, 1797737696, allow_new=True)
            body, _ = npc.build_normal(base, snapshot, case, machine, ctx, 12345, 999, 1797737696, 1797737796, 42)
            self.assertIs(body['userPlaylogList'][0]['isClear'], expected_clear, ach)


if __name__ == '__main__':
    unittest.main()
