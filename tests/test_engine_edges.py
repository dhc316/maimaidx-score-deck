"""Negative protocol tests; nothing opens a network connection."""
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import runtime as rt
import bridge_assets as bridge
import final_readback
import music_timing
import normal_play_core as core
import normal_play_three_transfer as three
import normal_play_transfer_v41 as v41
import official_player_session as sessions
import profile_transfer
import round_core
import round_transfer
import score_transfer
import standalone_transfer_v3 as v3
import ticket_transfer as ticket
import timing_plans
from service import DeskService
from test_engine_bugfixes import _sample_case
from test_account_tool import FakeSession, profile_response, FIXED_NOW


class EngineInputs(unittest.TestCase):
    def test_custom_exact_types(self):
        for count in (True, 1.0):
            with self.assertRaises(ValueError):
                timing_plans.custom_plan(1, count)
        for change in (dict(track_count=True),dict(track_intervals=[True]),dict(track_intervals=[1.0])):
            with self.assertRaises(ValueError):
                timing_plans.validate_plan({**timing_plans.custom_plan(1,1),**change},1)

    def test_adaptive_exact_types(self):
        plan = music_timing.adaptive_plan([dict(sample_count=1,sample_rate=1)])
        for change in (dict(track_intervals=[61.0]),dict(durations=None),dict(durations=[None])):
            with self.assertRaises(ValueError):
                music_timing.validate_plan({**plan,**change},1)

    def test_truncated_audio_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'bad.awb'
            for data in (b'AFS2', b'AFS2'+bytes([1,2,2,0,1,0,0,0,1,0,0,0,0,0,22,0,34,0])
                         + b'HCA\0\0\0\0\x18fmt\0'):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    music_timing.probe_audio(path)

    def test_reject_coerced_score_fields(self):
        for key, value in [('difficulty_index', False),('score_rank', True),('achievement',True),
                           ('packet_music_id',1.25), ('achievement','98.00001'),('achievement','Infinity'),
                           ('achievement','1e-10000000')]:
            with self.subTest(key=key,value=value):
                for fn in (core.spec, score_transfer.offline_plan):
                    with self.assertRaises(ValueError):
                        fn({**_sample_case(), key:value})

    def test_bad_judgments_never_create_badge(self):
        for value in (True,1.2,None,-1):
            case = _sample_case()
            case['per_note_type_judges']['tap']['perfect'] = value
            with self.assertRaises(ValueError):
                core.spec(case)

    def test_duplicate_rating_identity(self):
        row = dict(musicId=8,level=0,achievement=0)
        table = dict(catalog={(8,0):dict(scoreRate=10,romVersion=1)},table=[dict(achievement=0,offset=0)])
        profile = dict(playerOldRating=0,playerNewRating=0,musicRating=0,playerRating=0,highestRating=0,gradeRating=0)
        with self.assertRaises(ValueError):
            core.rating_update(dict(ratingList=[row,row],newRatingList=[]),profile,table,8,0,0)


class Readback(unittest.TestCase):
    def setUp(self):
        self.target = dict(musicId=8, level=1, playCount=2)
        self.before = dict(rows=[dict(self.target,playCount=1)])
        self.partial = dict(snapshot=dict(rows=[self.target]), errors={})
        self.body = dict(upsertUserAll=dict(userMusicDetailList=[self.target]))

    def test_no_vacuous_round_success(self):
        self.body['upsertUserAll']['userMusicDetailList'] = []
        self.partial['snapshot'] = self.before
        result = round_core.assess(self.before,self.partial,self.body,{'returnCode':1},True)
        self.assertFalse(result['score_upload_succeeded'])

    def test_legacy_non_object_receipt(self):
        result = final_readback.assess(self.before,self.partial,self.body,[],True)
        self.assertFalse(result['score_upload_succeeded'])

    def test_legacy_unrelated_changes_block_success(self):
        self.before['rows'].append(dict(self.target,musicId=9))
        result = final_readback.assess(self.before,self.partial,self.body,{'returnCode':1},True)
        self.assertFalse(result['score_upload_succeeded'])

    def test_verify_readback_strict_types_and_missing_baseline(self):
        for old, got in (([self.target],dict(self.target,level=1,playCount=2.0)),([], self.target)):
            result = score_transfer.verify_readback(old,[got],{}, {}, self.target)
            self.assertFalse(result['score_verified'])

    def test_missing_music_page_is_not_empty_baseline(self):
        for cls in (sessions.PlayerSession, three.NormalFinishSession, v41.NormalFinishSession):
            rpc = Mock()
            session = cls(rpc, SimpleNamespace(max_music_count=100), Mock(), 1, 'test')
            session.owns_session = cls is sessions.PlayerSession
            session.state = 'CLOSED'
            session.normal_logout_confirmed = True
            for change in ({},dict(userMusicList=None,length=1),dict(userMusicList=[dict(userMusicDetailList=[None])])):
                rpc.call.return_value = dict(userId=1,nextIndex=0,**change)
                with self.assertRaises(sessions.ProtocolError):
                    session.download_music()
            rpc.call.return_value = dict(userId=1,nextIndex=0,length=0,userMusicList=None)
            self.assertEqual(session.download_music(), [])

    def test_no_repeat_unconfirmed_logout(self):
        rpc = Mock()
        rpc.call.side_effect = sessions.ProtocolError('unknown',request_sent=True)
        session = sessions.PlayerSession(rpc, SimpleNamespace(region_id=1,place_id=1,client_id='x'),Mock(),1,'test')
        session.owns_session = True
        with self.assertRaises(sessions.ProtocolError):
            session.close()
        with self.assertRaises(sessions.ProtocolError):
            session.close()
        self.assertEqual(rpc.call.call_count,1)

    def test_legacy_profile_verification_rejects_type_aliases(self):
        before = dict(userId=1,banState=0,userData={'flag':1})
        for after in (dict(before,banState=False),dict(before,userId=True),dict(before,userData={'flag':True})):
            result = profile_transfer.verify([self.target],[self.target],before,after,self.target,{})
            self.assertFalse(result['score_verified'])

    def test_full_verify_requires_new_profile_fields(self):
        import normal_play_transfer_v4 as single
        baseline = dict(rows=[self.target],profile=dict(userData={},banState=0),
                        rating=dict(userRating={}),characters=dict(userCharacterList=[]))
        self.body['upsertUserAll'].update(userData=[dict(playCount=2)],userRatingList=[{}],userCharacterList=[])
        self.assertFalse(single.verify(baseline,baseline,self.body)['verified'])


class ProtocolGuards(unittest.TestCase):
    def test_round_reentry_cannot_replace_active_job(self):
        job = dict(cases=[])
        def preflight(active):
            with patch.object(round_transfer,'require_ready',side_effect=ValueError('nested')):
                with self.assertRaises(ValueError):
                    round_transfer.run_transfer(dict(cases=[1]),'',True,lambda *_:False)
            self.assertEqual(round_transfer.CURRENT_JOB,job)
            raise ValueError('stopped')
        with patch.object(round_transfer,'require_ready',side_effect=preflight):
            with self.assertRaisesRegex(ValueError,'stopped'):
                round_transfer.run_transfer(job,'',True,lambda *_:False)
        self.assertIsNone(round_transfer.CURRENT_JOB)

    def test_malformed_bridge_manifest(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(bridge,'ROOT',Path(tmp)/'engine'):
            folder = Path(tmp)/'bridge'
            folder.mkdir()
            (folder/'manifest.json').write_text('null')
            with self.assertRaises(ValueError):
                bridge.bundled_bridge()

    def test_health_requires_valid_time_and_paired_transcripts(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(sessions,'ROOT',Path(tmp)), \
             patch.object(sessions,'PROFILE_FILE',Path(tmp)/'profiles.json'), patch.object(sessions,'validate_origin'):
            private = Path(tmp)/'private'
            private.mkdir()
            auth, game = private/'auth.json', private/'game.json'
            serial = 'A63E01E1191'
            sessions.PROFILE_FILE.write_text(json.dumps(dict(profiles=[dict(profile_id='cabinet-2',keychip=serial)])))
            report = dict(selected_profile='cabinet-2',machine_initialize_ok=True,game_setting_ok=True,
                          initialization_evidence=dict(private_transcript=str(auth)),
                          game_evidence=dict(private_transcript=str(game)))
            fields = dict(uri1='test', place_id='1', region0='1',name='M',utc_time='2026-01-01T00:00:00Z')
            def load(offset,source=auth):
                auth.write_text(json.dumps(dict(full_serial=serial,client_id=serial,
                                                response_fields=dict(fields,client_timezone=offset))))
                game.write_text(json.dumps(dict(source_initialization=str(source),
                                                response=dict(gameSetting=dict(maxCountMusic=10)))))
                return sessions.MachineContext.from_health(report)
            self.assertEqual(load('-0330').timezone_offset,-12600)
            for bad in ('+0860','-2400','++0800'):
                with self.assertRaises(ValueError):load(bad)
            with self.assertRaises(ValueError):load('+0800',game)
            report['game_evidence']['private_transcript']=str(Path(tmp)/'outside')
            with self.assertRaises(ValueError):load('+0800')

    def test_ambiguous_score_plan_on_read_is_rejected(self):
        with patch.object(sessions,'validate_origin',side_effect=AssertionError), self.assertRaises(ValueError):
            sessions.wire_components('GetUserDataApi',dict(userId=1),1,Mock(),None,None,None,score_update=object())

    def test_bad_expected_user_rejected_before_preflight(self):
        with patch.object(ticket,'_is_game_running',side_effect=AssertionError),self.assertRaises(ValueError):
            ticket.run_ticket_grant('invalid',True,lambda *_:False,expected_user_id=True)

    def test_display_option_rejects_bool(self):
        from test_engine_bugfixes import EngineBugfixTests
        original=core.build_normal
        def wrapped(base,snapshot,*a):
            snapshot['option']['userOption']['dispJudge']=False
            return original(base,snapshot,*a)
        with patch.object(core,'build_normal',side_effect=wrapped), self.assertRaisesRegex(ValueError,'判定显示'):
            EngineBugfixTests('test_is_clear_matches_80_percent_threshold').test_is_clear_matches_80_percent_threshold()

    def test_charge_length_strict(self):
        for rows, length in ((None,False), (None,0.0), ([],1), ([],False)):
            with self.assertRaises(sessions.ProtocolError):
                ticket.scan_charge_list(dict(userId=1,userChargeList=rows,length=length),1)

    def test_ticket_identity_must_match_frozen_payload(self):
        plan = ticket.prepare_ticket(FakeSession(),dict(charges=[],profile=profile_response()),FIXED_NOW)['plan']
        for uid in (True, 1):
            bad = replace(plan, approved=True,user_id=uid)
            with self.assertRaises(ValueError):
                bad.validate_wire(ticket.API,bad.payload,uid)

    def test_invalid_ticket_dates(self):
        for now, offset in ((True,0),(FIXED_NOW,True),(FIXED_NOW,2.5),(float('inf'),0)):
            with self.assertRaises(ValueError):
                ticket.ticket_dates(now,offset)

    def test_ledger_failure_preserves_original(self):
        with tempfile.TemporaryDirectory() as tmp, patch('player_authorization.protect',return_value=b'protected'):
            path = Path(tmp)/'audit.dpapi'
            path.write_bytes(b'old')
            for module in (score_transfer,ticket):
                with patch.object(Path,'replace',side_effect=PermissionError), self.assertRaises(PermissionError):
                    module.encrypted_write(path, {})
                self.assertEqual(path.read_bytes(),b'old')
                self.assertFalse(list(path.parent.glob('*.tmp')))

    def test_bridge_requires_success_boolean(self):
        reply = dict(format_only=True, network_attempted=False, authentication_verified=False, ok=False)
        with patch.object(bridge.subprocess,'run', return_value=SimpleNamespace(returncode=0,stdout=json.dumps(reply))):
            with self.assertRaises(ValueError):
                bridge.probe_bridge(Path('fixture.exe'))

    def test_bridge_start_error_identified(self):
        with patch.object(bridge.subprocess,'run',return_value=SimpleNamespace(returncode=0x8007045a,stdout='')):
            with self.assertRaisesRegex(ValueError,'8007045A'):
                bridge.probe_bridge(Path('fixture.exe'))

    def test_health_clock_reversal_is_not_fresh(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(rt,'ENGINE',Path(tmp)), \
             patch.object(sessions.MachineContext,'from_health',return_value=Mock()):
            evidence = Path(tmp)/'evidence'
            evidence.mkdir()
            health = evidence/'20260101-health-1234.json'
            health.write_text('{}')
            os.utime(health,(1800000000,1800000000))
            desk = DeskService.__new__(DeskService)
            desk.profiles = Mock()
            self.assertFalse(desk.connectivity_status(now=1799999999)['ok'])
            for module in (ticket,v3):
                with patch.object(module,'ROOT',Path(tmp)), patch('time.time',return_value=1799999999):
                    with self.assertRaises(ValueError):
                        module.latest_context()

    def test_legacy_process_guards_continue_after_race(self):
        import psutil
        import normal_play_transfer_v4 as v4
        from contextlib import ExitStack
        for module in (three,v4,v41,v3):
            with self.subTest(module=module.__name__), ExitStack() as stack:
                for fn in ('require_ready','load_case','attempt_key','completed_result','latest_context','offline_plan'):
                    if hasattr(module,fn):
                        result = {'case_fingerprint':'x'} if fn=='offline_plan' else 'fake' if fn=='attempt_key' else None
                        stack.enter_context(patch.object(module,fn,return_value=result))
                stack.enter_context(patch.object(v3,'expected_identity',return_value=1))
                gone = Mock()
                gone.name.side_effect = psutil.NoSuchProcess(1)
                game = SimpleNamespace(info={'name':'Sinmai.exe'})
                stack.enter_context(patch('psutil.process_iter',return_value=[gone,game]))
                stack.enter_context(patch('player_authorization.exchange',side_effect=AssertionError))
                with self.assertRaisesRegex(ValueError,'正常'):
                    module.run_transfer('', True, lambda *_: False)
