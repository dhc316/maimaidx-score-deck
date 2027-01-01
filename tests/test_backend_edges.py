"""Offline regressions: temporary stores, synthetic OCR and mocked workers."""
import json
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import runtime as rt
from account_tool_service import AccountToolController
from archive_service import ArchiveService
from profiles import ProfileRegistry
from round_modes import mode_from_label, track_count
from score_image import parse_tokens
from service import DeskService, Store
from test_archive_service import CATALOG, fixture as snapshot
from test_score_image import fixture, token


class OCR(unittest.TestCase):
    def test_three_candidates_stay_ambiguous(self):
        rows, catalog, _ = fixture()
        rows.extend([token('7', 100, 260), token('9', 100, 260)])
        self.assertIn('TAP/critical_perfect', parse_tokens(rows, catalog)['missing_fields'])

    def test_flat_anchors_no_cells(self):
        rows = [token(note, 70*i, 40) for i, note in enumerate(('tap', 'hold', 'slide'))]
        self.assertEqual(parse_tokens(rows)['recognized_cells'], 0)

    def test_nonfinite_confidence(self):
        rows, catalog, _ = fixture()
        next(t for t in rows if t['text'] == '20')['score'] = float('nan')
        self.assertEqual(parse_tokens(rows, catalog)['recognized_cells'], 24)

    def test_conflicting_id_before_note_filter(self):
        rows, catalog, _ = fixture()
        catalog.append(dict(music_id=9, movie_id=9, title='Other', levels=[dict(level=2,maxNotes=90)]))
        rows[0]['text'] = 'ID:9'
        self.assertIsNone(parse_tokens(rows, catalog)['match'])

    def test_conflicting_totals_even_with_level(self):
        rows, catalog, _ = fixture()
        rows.append(token('EXPERT', 10, 195))
        for maximum in (102, 104):
            rows[4]['text'] = 'DX 99/' + str(maximum)
            self.assertIsNone(parse_tokens(rows, catalog)['match'])

    def test_footer_is_not_current_result(self):
        rows, catalog, _ = fixture()
        del rows[2]
        self.assertIn('achievement', parse_tokens(rows, catalog)['missing_fields'])


class Temporary(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(rt, 'DATA', self.root))
        self.enterContext(patch.object(rt, 'ENGINE', self.root / 'engine'))


class Archives(Temporary):
    def setUp(self):
        super().setUp()
        self.db = ArchiveService(self.root/'local.db', CATALOG)
        self.addCleanup(self.db.close)
        self.path = self.root/'fixture.json'

    def load(self, data):
        self.path.write_text(json.dumps(data), encoding='utf8')
        return self.db.import_snapshot(self.path)['id']

    def test_snapshot_types_rollback(self):
        for dataset, field, value in [('music','achievement',True), ('items','isValid',1.0),
                                      ('profile','userId',12345678.5)]:
            with self.subTest(field=field):
                data = snapshot()
                data['datasets'][dataset][0][field] = value
                with self.assertRaises(ValueError):
                    self.load(data)
                self.assertEqual(self.db.profiles(), [])

    def test_refresh_rechecks_snapshot(self):
        data = snapshot()
        pid = self.load(data)
        data['sourceUserId'] = float(data['sourceUserId'])
        data['datasets']['music'] = []
        self.path.write_text(json.dumps(data), encoding='utf8')
        with self.assertRaises(ValueError):
            self.db.refresh(pid)
        self.assertEqual(self.db.records(pid,'music')['total'], 1)

    def test_retry_requires_integer_profile(self):
        pid = self.db.create_profile('A')['id']
        op = str(uuid.uuid4())
        self.db.perform(pid, 'grant_ticket', dict(ticketId=5), op)
        with self.assertRaises(ValueError):
            self.db.retry(True, op)

    def test_operation_id_cannot_replay_bool_as_quantity(self):
        pid = self.db.create_profile('A')['id']
        op = str(uuid.uuid4())
        self.db.perform(pid, 'grant_ticket', dict(ticketId=5,quantity=1), op)
        with self.assertRaises(ValueError):
            self.db.perform(pid, 'grant_ticket', dict(ticketId=5,quantity=True), op)

    def test_closed_service_cannot_reopen(self):
        self.db.close()
        with self.assertRaises(RuntimeError):
            self.db.create_profile('closed')

    def test_minimum_is_not_rounded_down(self):
        pid = self.load(snapshot())
        self.assertEqual(self.db.records(pid, 'music', dict(minAchievement='100.50001'))['total'], 0)

    def test_expired_items_match_inventory(self):
        pid = self.db.create_profile('A')['id']
        self.db.perform(pid,'grant_ticket',dict(ticketId=5, validDays=1))
        with patch('time.time',return_value=2100000000):
            self.assertEqual(self.db.state(pid)['tickets']['activeStock'], 0)
            self.assertEqual(self.db.records(pid,'items',dict(owned=1))['total'], 0)

    def test_invalid_batch_cannot_break_overview(self):
        data = snapshot()
        data['local']['localTicket'] = [dict(id=3, ticketId=6, stock=2, issuedAt=1, expiresAt=2**62)]
        with self.assertRaises(ValueError):
            self.load(data)

    def test_invalid_database_closes_both_connections(self):
        import sqlite3
        self.path.write_bytes(b'not sqlite')
        connections = []
        connect = sqlite3.connect
        def record(*a, **kw):
            connections.append(connect(*a, **kw))
            return connections[-1]
        with patch.object(sqlite3, 'connect', side_effect=record):
            with self.assertRaises(sqlite3.DatabaseError):
                self.db.preview_legacy(self.path)
        for conn in connections:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute('select 1')

    def test_finite_backup_wait(self):
        import sqlite3
        from unittest.mock import MagicMock
        self.path.write_bytes(b'')
        source = MagicMock()
        def busy(target,progress):
            progress(sqlite3.SQLITE_BUSY,1,1)
        source.backup.side_effect = busy
        with patch.object(sqlite3,'connect',side_effect=[MagicMock(),source]), \
             patch('archive_service.time.monotonic',side_effect=[1,20]), self.assertRaises(TimeoutError):
            self.db.preview_legacy(self.path)

    def test_friend_code_excluded(self):
        data = snapshot()
        data['datasets']['profile'][0]['friendCode'] = 'private'
        pid = self.load(data)
        self.assertNotIn('friendCode',self.db.records(pid,'profile')['record'])


class Storage(Temporary):
    def test_apply_machine_preserves_unrelated_profiles(self):
        path = rt.ENGINE/'private/config/cabinet_profiles.json'
        other = dict(profile_id='unrelated')
        rt.atomic_json(path,dict(profiles=[other],version=2))
        reg = ProfileRegistry()
        reg.save_machine('M','A63E01E1191')
        saved = json.loads(path.read_bytes())
        self.assertIn(other,saved['profiles'])
        self.assertEqual(saved['version'],2)

    def test_machine_id_conflict_rejected_before_save(self):
        reg = ProfileRegistry()
        reg.save_machine('M','A63E01E1191',profile_id='abc')
        with self.assertRaises(ValueError):
            reg.save_machine('M','A63E01E1191',profile_id='ABC')
        reg.reload()
        self.assertEqual(len(reg.data['machines']),1)

    def test_atomic_cleanup(self):
        dest = self.root/'state.json'
        rt.atomic_json(dest, {'ok':True})
        with patch.object(Path, 'replace', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                rt.atomic_json(dest, {})
        self.assertEqual(json.loads(dest.read_bytes()), {'ok':True})
        self.assertFalse(list(self.root.glob('*.tmp')))

    def test_stale_registry_preserves_accounts_and_counts(self):
        a = ProfileRegistry()
        machine = a.save_machine('M', 'A63E01E1191')
        b = ProfileRegistry()
        a.save_account('user')
        a.increment_machine_count(machine['id'])
        self.assertEqual(b.increment_machine_count(machine['id']), 2)
        self.assertEqual(b.active_account()['name'], 'user')

    def test_failed_save_not_active(self):
        reg = ProfileRegistry()
        with patch.object(rt, 'atomic_json', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                reg.save_account('unsaved')
        self.assertFalse(reg.active_account())

    def test_profile_ids_cannot_escape_binding_dir(self):
        reg = ProfileRegistry()
        with self.assertRaises(ValueError):
            reg.save_account('unsafe', '../foo')

    def test_incomplete_binding_cannot_rebind(self):
        reg = ProfileRegistry()
        account = reg.save_account('user')
        with patch.object(rt,'atomic_json',side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                reg.bind(account['id'], 23, 'first')
        reg.reload()
        with self.assertRaises(ValueError):
            reg.bind(account['id'], 24, 'second')

    def test_invalid_profile_not_used_as_unbound(self):
        reg = ProfileRegistry()
        reg.save_account('user')
        reg.data['accounts'][0]['binding'] = False
        rt.atomic_json(reg.path, reg.data)
        with self.assertRaises(ValueError):
            reg.reload()

    def test_bad_store_rows_are_isolated_not_deleted(self):
        store = Store()
        store.save_draft(dict(title='good'))
        store.add_history('good', '90', {'state':'OK'})
        with store.db() as conn:
            conn.execute("INSERT INTO drafts VALUES ('bad','','','{')")
            conn.execute("INSERT INTO history VALUES ('bad','','','','','null')")
        self.assertEqual([d['title'] for d in store.drafts()], ['good'])
        self.assertEqual([d['title'] for d in store.history()], ['good'])
        with store.db() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM drafts').fetchone()[0], 2)


class Services(Temporary):
    def setUp(self):
        super().setUp()
        rt.ENGINE.mkdir()
        (rt.ENGINE/'music-catalog.json').write_text(json.dumps([dict(music_id=8, title='test',
            levels=[dict(level=0,maxNotes=3)])]),encoding='utf8')
        self.s = DeskService()
        self.controller = AccountToolController(self.s)
        self.addCleanup(self.controller.close)

    def test_malformed_draft_rejected(self):
        for value in (None, [], {'per_note_type_judges':None}, {'per_note_type_judges':{'tap':None}}):
            self.assertTrue(self.s.validate(value)[0])
        for fn, value in ((track_count,[]), (mode_from_label,'unknown')):
            with self.assertRaises(ValueError):
                fn(value)

    def test_invalid_confirm_and_chart(self):
        row = self.s.catalog[0]
        level = row['levels'][0]
        n = level['maxNotes']
        data = dict(packet_music_id=row['music_id'], difficulty_index=level['level'], achievement='0',
                    per_note_type_judges={'tap':{'miss':n}}, confirmed=True)
        self.assertFalse(self.s.validate(data)[0])
        for change in (dict(confirmed='false'), dict(difficulty_index=False),
                       dict(packet_music_id=row['music_id']+.2), dict(achievement='1e-10000000')):
            self.assertTrue(self.s.validate({**data, **change})[0], change)

    def test_round_start_failure_releases_busy(self):
        with patch.object(self.s,'build_round',return_value={}), patch('threading.Thread.start', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.s.start_round({}, '', True)
        self.assertFalse(self.s.busy)

    def test_failed_settings_not_active(self):
        original = dict(self.s.config)
        with patch.object(rt,'atomic_json',side_effect=PermissionError), self.assertRaises(PermissionError):
            self.s.save_settings('custom',478)
        self.assertEqual(self.s.config,original)

    def test_cancel_at_write_boundary(self):
        for obj, message in ((self.s,'仅发送一次结算请求'),(self.controller,'仅发送一次票券写入')):
            obj.cancel()
            with self.assertRaises(ValueError):
                obj.notify(message)
            self.assertFalse(obj.writing)

    def test_controller_write_error_is_uncertain(self):
        def failed(qr, consent, review, notify, *a, **kw):
            notify('仅发送一次票券写入')
            raise OSError('disk')
        selected = dict(account=dict(id='1',name='a'),machine=dict(name='b'))
        with patch.object(self.s.profiles,'selected',return_value=selected), \
             patch('ticket_transfer.run_ticket_grant',side_effect=failed), \
             patch.object(self.controller.pool,'submit',side_effect=lambda worker:worker()):
            self.controller.start_qr('SGWCMAID'+'0'*32,True)
        record = self.controller.load_history()[0]
        self.assertEqual(record['state'],'WRITE_OUTCOME_UNKNOWN')
        self.assertTrue(record['ticket_write_attempted'])

    def test_configuration_reload_error_not_ready(self):
        self.s.profiles.save_account('alias')
        self.s.profiles.path.write_bytes(b'{')
        self.s.config['game_package']=''
        with patch('ticket_transfer.latest_context',side_effect=ValueError):
            summary=self.controller.config_summary()
        self.assertFalse(summary['account'])
        self.assertFalse(summary['ready'])

    def test_badge_failure_still_finishes(self):
        job = dict(account={'name':'A'},machine={'name':'M'},cases=[{}])
        backend = SimpleNamespace(run_transfer=lambda *a:dict(state='CANCELLED',score_upload_succeeded=False))
        with patch.object(self.s,'build_round',return_value=job), patch.object(self.s,'round_backend',return_value=backend), \
             patch('threading.Thread.start', lambda thread:thread.run()):
            self.s.start_round({}, '', True)
        self.assertFalse(self.s.busy)
        self.assertEqual(self.s.events.get_nowait()[0], 'phase')
        self.assertEqual(self.s.events.get_nowait()[0], 'result')

    def test_review_is_single_decision(self):
        for obj in (self.s, self.controller):
            gate = threading.Event()
            answer = [False]
            obj._review = (gate,answer)
            obj.decide_review(False)
            obj.decide_review(True)
            self.assertFalse(answer[0])
            obj._review = (threading.Event(),answer)
            obj.decide_review('false')
            self.assertFalse(answer[0])

    def test_controller_rejected_submission_not_busy(self):
        with patch.object(self.controller.pool, 'submit', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.controller.check_connection()
        self.assertFalse(self.controller.busy)

    def test_close_preflight_suppresses_ready(self):
        def close_during_check(*args):
            self.controller.close()
            return SimpleNamespace(client_id='abc')
        with patch('ticket_transfer.local_readiness'), patch('psutil.process_iter',return_value=[]), \
             patch.object(self.s.profiles,'selected',return_value={}), \
             patch('ticket_transfer.ensure_context',side_effect=close_during_check), \
             patch.object(self.controller.pool,'submit',side_effect=lambda worker:worker()):
            self.controller.prepare_qr_flow()
        self.assertNotIn('ready_for_qr',[kind for kind, _ in self.controller.events.queue])

    def test_history_parse_error_never_overwrites(self):
        path = self.controller.history_path
        path.parent.mkdir()
        path.write_bytes(b'{')
        with self.assertRaises(ValueError):
            self.controller.append_history({'state':'UNKNOWN'})
        self.assertEqual(path.read_bytes(), b'{')
