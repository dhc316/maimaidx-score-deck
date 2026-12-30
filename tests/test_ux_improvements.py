import json
import os
import sys
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT / 'app'),
    str(ROOT / 'engine/SDGB-official-integration'),
    str(ROOT / 'engine/SDGB-normal-play-adapter'),
]

import runtime as rt
from profiles import ProfileRegistry
from service import DeskService, Store, NOTES, JUDGES


class UxImprovementTests(unittest.TestCase):
    def test_validate_computes_chart_constant_and_native_single_rating(self):
        service = DeskService()
        row = next(r for r in service.catalog if r.get('levels') and int(r['music_id']) < 100000 and not r.get('disable'))
        meta = row['levels'][0]
        notes = meta['maxNotes']
        payload = dict(
            packet_music_id=row['music_id'],
            difficulty_index=meta['level'],
            achievement='100.5000',
            dx_score=notes * 3,
            max_combo=notes,
            fast=0,
            late=0,
            confirmed=True,
            per_note_type_judges={
                n: {j: notes if n == 'tap' and j == 'critical_perfect' else 0 for j in JUDGES}
                for n in NOTES
            },
        )
        errors, metrics = service.validate(payload)
        self.assertEqual(errors, [])
        self.assertAlmostEqual(metrics['constant'], meta['scoreRate'] / 10.0)
        # 100.5000% uses SSS+ multiplier 22.4 (offset 224)
        expected = meta['scoreRate'] * 1005000 * 224 // 100000000
        self.assertEqual(metrics['rating'], expected)
        # Higher than 100.5000% clamps at 100.5000%
        self.assertEqual(service.single_rating(meta, Decimal('101.0000')), expected)

    def test_utage_chart_does_not_fabricate_constant_or_rating(self):
        service = DeskService()
        utage = next((r for r in service.catalog if int(r.get('music_id', 0)) >= 100000 and r.get('levels')), None)
        if utage is None:
            self.skipTest('Catalog has no utage chart')
        meta = utage['levels'][0]
        _, metrics = service.validate(dict(
            packet_music_id=utage['music_id'],
            difficulty_index=meta['level'],
            achievement='100.5000',
        ))
        self.assertIsNone(metrics['constant'])
        self.assertIsNone(metrics['rating'])

    def test_store_delete_draft_removes_only_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_data = rt.DATA
            rt.DATA = Path(tmp)
            try:
                store = Store()
                id1 = store.save_draft(dict(title='草稿一'))
                id2 = store.save_draft(dict(title='草稿二'))
                self.assertEqual(len(store.drafts()), 2)
                self.assertTrue(store.delete_draft(id1))
                self.assertFalse(store.delete_draft(id1))
                remaining = store.drafts()
                self.assertEqual([r['id'] for r in remaining], [id2])
            finally:
                rt.DATA = old_data

    def test_profile_increment_machine_count_and_update_official_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_data, old_engine = rt.DATA, rt.ENGINE
            rt.DATA = Path(tmp) / 'data'
            rt.ENGINE = Path(tmp) / 'engine'
            (rt.ENGINE / 'private/config').mkdir(parents=True, exist_ok=True)
            rt.DATA.mkdir(parents=True, exist_ok=True)
            try:
                reg = ProfileRegistry()
                m = reg.save_machine('测试机台', 'A63E01E1191')
                a = reg.save_account('主号')
                self.assertEqual(m['runtime_base_count'], 0)
                self.assertEqual(reg.increment_machine_count(m['id']), 1)
                self.assertEqual(reg.increment_machine_count(m['id'], 2), 3)
                reg.reload()
                self.assertEqual(reg.active_machine()['runtime_base_count'], 3)
                with self.assertRaises(ValueError):
                    reg.increment_machine_count(m['id'], 0)

                reg.bind(a['id'], 123456, '旧昵称')
                self.assertEqual(reg.binding()['official_name'], '旧昵称')
                # Same user_id with updated official_name refreshes stored nickname
                reg.bind(a['id'], 123456, '新昵称')
                self.assertEqual(reg.binding()['official_name'], '新昵称')
                # Different user_id is still strictly rejected
                with self.assertRaisesRegex(ValueError, '不一致'):
                    reg.bind(a['id'], 999999, '其他人')
            finally:
                rt.DATA, rt.ENGINE = old_data, old_engine

    def test_connectivity_status_reports_remaining_ttl_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_engine = rt.ENGINE
            rt.ENGINE = Path(tmp)
            evidence = rt.ENGINE / 'evidence'
            evidence.mkdir(parents=True, exist_ok=True)
            try:
                service = DeskService.__new__(DeskService)
                service.profiles = SimpleNamespace(selected=lambda: dict(machine={}, account={}))
                self.assertFalse(service.connectivity_status()['ok'])

                health_file = evidence / '20261230-230000-health-abcd1234.json'
                health_file.write_text(json.dumps(dict(machine_initialize_ok=True)), encoding='utf-8')
                now = time.time()
                os.utime(health_file, (now - 300, now - 300))

                with patch('official_player_session.MachineContext.from_health',
                           return_value=SimpleNamespace(place_name='示例门店')):
                    fresh = service.connectivity_status(now=now)
                self.assertTrue(fresh['ok'])
                self.assertEqual(fresh['store_name'], '示例门店')
                self.assertTrue(890 <= fresh['remaining_seconds'] <= 905)

                expired = service.connectivity_status(now=now + 1000)
                self.assertFalse(expired['ok'])
                self.assertEqual(expired['remaining_seconds'], 0)
            finally:
                rt.ENGINE = old_engine


if __name__ == '__main__':
    unittest.main()
