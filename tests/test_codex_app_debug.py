"""Offline regressions using temporary data, synthetic tokens and fake workers."""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import runtime as rt
from account_tool_service import AccountToolController
from profiles import ProfileRegistry
from round_modes import ROUND_MODES, mode_from_label, mode_label, slot_labels, track_count
from score_image import parse_tokens
from service import DeskService, Store
from test_score_image import fixture, token


class Local(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for key, path in dict(HOME=root, DATA=root/'data', ENGINE=root/'engine', CORE=root/'core').items():
            path.mkdir(exist_ok=True)
            self.enterContext(patch.object(rt, key, path))
        rt.atomic_json(rt.ENGINE/'music-catalog.json', [
            dict(music_id=8, title='Demo', dir='demo', levels=[dict(level=2, maxNotes=3)])])


class Storage(Local):
    def test_atomic_flush_and_replace_fail_cleanly(self):
        path = rt.DATA/'test.json'
        rt.atomic_json(path, {'v': 1})
        for target in ('os.fsync', 'pathlib.Path.replace'):
            with patch(target, side_effect=PermissionError), self.assertRaises(PermissionError):
                rt.atomic_json(path, {'v': 2})
            self.assertEqual(json.loads(path.read_bytes()), {'v': 1})
            self.assertEqual(list(rt.DATA.iterdir()), [path])

    def test_windows_bom_and_repeat_configuration(self):
        rt.atomic_json(rt.HOME/'release.json', dict(product='test', version='1', program_folder='test'))
        (rt.HOME/'studio.json').write_text('{"round_seconds": 30}', encoding='utf-8-sig')
        with patch.dict(os.environ), patch.object(sys, 'path', sys.path.copy()):
            for _ in range(2):
                self.assertEqual(rt.configure()['round_seconds'], 30)
            self.assertEqual(sys.path.count(str(rt.ENGINE)), 1)

    def test_store_rollback_and_unreadable_rows(self):
        store = Store()
        draft = store.save_draft(dict(title='good'))
        with self.assertRaises(sqlite3.IntegrityError):
            with store.db() as db:
                db.execute('DELETE FROM drafts')
                db.execute("INSERT INTO drafts(id) VALUES ('a'), ('a')")
        with store.db() as db:
            db.execute("INSERT INTO drafts(id,payload) VALUES ('bad','[')")
            db.execute("INSERT INTO history(id,result) VALUES ('bad','false')")
        self.assertEqual([r['id'] for r in store.drafts()], [draft])
        self.assertEqual(store.history(), [])
        with self.assertRaises(ValueError):
            store.save_draft(dict(title='bad', n=float('nan')), draft)
        self.assertEqual(store.drafts()[0]['title'], 'good')

    def test_machine_id_collision_cannot_corrupt_registry(self):
        reg = ProfileRegistry()
        reg.save_machine('one', 'A63E01E1191', profile_id='ABC')
        with self.assertRaises(ValueError):
            reg.save_machine('two', 'A63E01E1192', profile_id='abc')
        self.assertEqual(ProfileRegistry().active_machine()['name'], 'one')

    def test_machine_switch_failure_keeps_original_selection(self):
        reg = ProfileRegistry()
        one = reg.save_machine('one', 'A63E01E1191')
        reg.save_machine('two', 'A63E01E1192')
        with patch.object(reg, 'apply_machine', side_effect=PermissionError), self.assertRaises(PermissionError):
            reg.activate('machine', one['id'])
        reg.reload()
        self.assertEqual(reg.active_machine()['name'], 'two')

    def test_machine_switch_preserves_other_cabinets(self):
        path = rt.ENGINE/'private/config/cabinet_profiles.json'
        other = dict(profile_id='cabinet-1')
        rt.atomic_json(path, dict(profiles=[other], version=2))
        ProfileRegistry().save_machine('one', 'A63E01E1191')
        data = json.loads(path.read_bytes())
        self.assertIn(other, data['profiles'])
        self.assertEqual(data['version'], 2)

    def test_selected_requires_only_machine_without_account_binding(self):
        reg = ProfileRegistry()
        reg.save_machine('one', 'A63E01E1191')
        sel = reg.selected()
        self.assertEqual(sel['machine']['name'], 'one')
        self.assertIsNone(sel['expected_user_id'])
        account = reg.save_account('user')
        with patch('player_authorization.protect', side_effect=lambda b, **kw: b):
            reg.bind(account['id'], 42, 'original')
            next((rt.DATA/'account-bindings').glob('*.dpapi')).unlink()
            # QR identity is now authoritative; missing legacy binding file must not block selected().
            self.assertIsNone(reg.selected()['expected_user_id'])
            with self.assertRaises(ValueError):
                reg.bind(account['id'], 99, 'other')


class Service(Local):
    def setUp(self):
        super().setUp()
        self.s = DeskService()
        self.s.config.update(wait_mode='custom', round_seconds=30)
        self.p = dict(packet_music_id=8, difficulty_index=2, achievement='0', confirmed=True,
                      per_note_type_judges={'tap': {'miss': 3}})

    def test_round_modes_round_trip(self):
        for mode in ROUND_MODES:
            self.assertEqual(mode_from_label(mode_label(mode)), mode)
            self.assertEqual(len(slot_labels(mode)), track_count(mode))
        for invalid in (None, [], 'five'):
            with self.assertRaises(ValueError):
                track_count(invalid)

    def test_bad_drafts_fail_closed(self):
        self.assertFalse(self.s.validate(self.p)[0])
        for change in (dict(confirmed='false'), dict(difficulty_index=2.2), dict(packet_music_id=8.1),
                       dict(per_note_type_judges={'tap': None}), dict(achievement='1e-10000000'),
                       dict(max_combo=1)):
            with self.subTest(change=change):
                self.assertTrue(self.s.validate({**self.p, **change})[0])
        self.s.catalog[0]['disable'] = True
        self.assertTrue(self.s.validate(self.p)[0])

    def test_build_case_rejects_conflicting_footer(self):
        chart, xml = rt.DATA/'chart.ma2', rt.DATA/'Music.xml'
        chart.write_text('T_REC_ALL\t3\nT_REC_ALL\t4\n', encoding='utf8')
        xml.write_text('<root><name><id>8</id></name></root>', encoding='utf8')
        with patch.object(self.s, 'resource_paths', return_value=(chart, xml)), \
             patch.object(self.s, 'backend', return_value=Mock()), self.assertRaises(ValueError):
            self.s.build_case(self.p, persist=False)

    def test_round_preflight_failure_does_not_leave_cases(self):
        path = rt.DATA/'case.json'
        backend = Mock()
        backend.require_ready.side_effect = ValueError('not ready')
        with patch.object(self.s, 'build_case', return_value=({}, path)), \
             patch.object(self.s.profiles, 'selected', return_value={}), \
             patch.object(self.s, 'round_backend', return_value=backend), self.assertRaises(ValueError):
            self.s.build_round(dict(mode='single', tracks=[self.p]))
        self.assertFalse(path.exists())

    def test_partial_round_write_removes_only_this_rounds_cases(self):
        folder = rt.ENGINE/'private/custom-cases'
        previous = folder/'previous.json'
        rt.atomic_json(previous, {})
        paths = [folder/f'track-{i}.json' for i in range(1, 4)]
        write = rt.atomic_json

        def fail_on_second(path, case):
            if path == paths[1]:
                self.assertTrue(paths[0].is_file())
                raise OSError('disk full')
            write(path, case)

        with patch.object(self.s, 'build_case', side_effect=[({}, p) for p in paths]), \
             patch.object(self.s.profiles, 'selected', return_value={}), \
             patch.object(self.s, 'round_backend', return_value=Mock()), \
             patch.object(rt, 'atomic_json', side_effect=fail_on_second), \
             self.assertRaisesRegex(OSError, 'disk full'):
            self.s.build_round(dict(mode='three', tracks=[self.p]*3), persist=True)
        self.assertEqual(list(folder.iterdir()), [previous])

    def test_failed_game_package_write_leaves_active_state_unchanged(self):
        package = rt.HOME/'new-package'
        managed = package/'Sinmai_Data/Managed'
        managed.mkdir(parents=True)
        (managed/'Assembly-CSharp.dll').touch()
        (package/'config_common.json').touch()
        old = rt.HOME/'old-package'
        module = SimpleNamespace(__name__='test_package_engine', PACKAGE=old)
        (rt.ENGINE/f'{module.__name__}.py').touch()
        self.s.config['game_package'] = str(old)
        previous = self.s.config.copy()
        runtime_config = dict(rt.CONFIG, game_package=str(old))
        with patch.object(rt, 'CONFIG', runtime_config.copy()), \
             patch.dict(os.environ, SDGB_GAME_PACKAGE=str(old)), \
             patch.dict(sys.modules, {module.__name__: module}), \
             patch.object(rt, 'atomic_json', side_effect=PermissionError) as write:
            with self.assertRaises(PermissionError):
                self.s.save_game_package(package)
            write.assert_called_once_with(rt.HOME/'studio.json', dict(previous, game_package=str(package.resolve())))
            self.assertEqual(self.s.config, previous)
            self.assertEqual(rt.CONFIG, runtime_config)
            self.assertEqual(os.environ['SDGB_GAME_PACKAGE'], str(old))
            self.assertEqual(module.PACKAGE, old)

    def test_failed_settings_write_not_applied(self):
        previous = self.s.config.copy()
        with patch.object(rt, 'atomic_json', side_effect=PermissionError), self.assertRaises(PermissionError):
            self.s.save_settings('adaptive')
        self.assertEqual(self.s.config, previous)

    def test_future_or_different_machine_health_is_not_ready(self):
        path = rt.ENGINE/'evidence/01-health-test.json'
        rt.atomic_json(path, {})
        now = path.stat().st_mtime
        with patch.object(self.s.profiles, 'selected', return_value=dict(machine=dict(keychip='A63E01E1191'))), \
             patch('official_player_session.MachineContext.from_health', return_value=SimpleNamespace(client_id='other')):
            for timestamp in (now-10, now+10, now+1200):
                self.assertFalse(self.s.connectivity_status(timestamp)['ok'])

    def test_worker_launch_failure_and_decision_irreversibility(self):
        with patch.object(self.s, 'build_round', return_value={}), \
             patch('threading.Thread.start', side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.s.start_round({}, '', True)
        self.assertFalse(self.s.busy)
        decision = [False]
        self.s._review = (threading.Event(), decision)
        self.s.decide_review(False)
        self.s.decide_review(True)
        self.assertFalse(decision[0])


class OCR(unittest.TestCase):
    def test_malformed_numbers_do_not_produce_partial_scores(self):
        for value in ('-1.0000%', '98.12345%', '1.2.34%'):
            rows, catalog, _ = fixture()
            rows[2]['text'] = value
            self.assertNotIn('achievement', parse_tokens(rows, catalog)['fields'], value)

    def test_split_percent_and_grouped_numbers(self):
        rows, catalog, _ = fixture()
        rows[2]['text'] = '１００．５'
        rows.append(token('％', 315, 70, 25, 35))
        rows[4]['text'] = 'DX １，２００／１，５００'
        rows[6]['text'] = '400 / 500'
        fields = parse_tokens(rows, catalog)['fields']
        self.assertEqual(fields.get('achievement'), '100.5000')
        self.assertEqual(fields.get('dx_score'), 1200)

    def test_dx_pair_not_used_as_combo(self):
        rows, catalog, _ = fixture()
        rows[5]['text'] = 'Max Combo'
        rows[6]['text'] = 'DX分数 99/105'
        self.assertNotIn('max_combo', parse_tokens(rows, catalog)['fields'])

    def test_conflicting_explicit_id_or_totals_blocks_selection(self):
        rows, catalog, _ = fixture()
        rows[0]['text'] = 'ID:9999'
        self.assertIsNone(parse_tokens(rows, catalog)['match'])
        rows[0]['text'] = '8'
        rows.append(token('EXPERT', 10, 195))
        rows[4]['text'] = 'DX 99/102'
        self.assertIsNone(parse_tokens(rows, catalog)['match'])

    def test_ambiguous_cells_stay_empty(self):
        rows, catalog, _ = fixture()
        rows.extend([token('5', 100, 260), token('7', 100, 260)])
        self.assertIn('TAP/critical_perfect', parse_tokens(rows, catalog)['missing_fields'])
        self.assertEqual(parse_tokens([token(n, i*90, 0) for i,n in enumerate(('tap','hold','slide'))])
                         ['recognized_cells'], 0)
