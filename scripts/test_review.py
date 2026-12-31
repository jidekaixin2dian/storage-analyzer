"""Receipt reconciliation never turns old actions into permissions."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from review import reconcile, volume_changes


class RecheckTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'tree'
        self.root.mkdir()
        self.history = self.base / 'history'
        self.target = self.root / 'temporary'
        self.receipt = self.base / 'receipt.json'
        self.baseline = dict(snapshot_id='example', generated_at='2026-01-01T00:00:00+00:00')
        self.raw = dict(version=1, snapshot_id='example', id='0'*32, status='completed', mode='rm',
                        started_at='2026-01-01T00:01:00+00:00', finished_at='2026-01-01T00:01:01+00:00',
                        results=[dict(path=str(self.target), status='completed', device=1)],
                        volumes=[dict(name='X:', device=1, before_free_bytes=50, after_free_bytes=20,
                                      free_delta_bytes=100000)], ignored='do not propagate')

    def check(self, count=1):
        self.receipt.write_text(json.dumps(self.raw), encoding='utf-8')
        return reconcile([self.receipt]*count, False, self.baseline, 1800000000,
                         [str(self.root)], self.history)

    def test_duplicate_zero_and_signed_observations_and_recreated_file(self):
        item = self.check(2)
        self.assertTrue(item['checkpoint'])
        self.assertEqual(len(item['receipts']), 1)
        self.assertTrue(item['warnings'])
        receipt = item['receipts'][0]
        self.assertEqual(receipt['volumes'][0]['free_delta_bytes'], -30)
        self.assertEqual(receipt['results'][0]['current'], 'absent')
        self.assertNotIn('ignored', receipt)
        self.target.write_bytes(b'regenerated')
        self.raw['volumes'][0]['after_free_bytes'] = 50
        self.raw['mode'] = 'trash'
        item = self.check()
        self.assertEqual(item['receipts'][0]['volumes'][0]['free_delta_bytes'], 0)
        self.assertEqual(item['receipts'][0]['results'][0]['current'], 'present')

    def test_missing_before_or_device_change_is_not_zero(self):
        for prior in ([], [{'device': 4, 'free_bytes': 900}], [{'device': 3, 'free_bytes': None}]):
            [volume] = volume_changes([dict(device=3, name='X:', free_bytes=400)], prior)
            self.assertIsNone(volume['free_delta_bytes'])

    def test_bad_receipt_wrong_snapshot_and_out_of_window_are_ignored(self):
        for field, invalid in [('version', 2), ('snapshot_id', 'different'),
                               ('started_at', '2025-01-01T00:00:00+00:00'),
                               ('finished_at', '2050-01-01T00:00:00+00:00'),
                               ('results', []), ('mode', 'open')]:
            with patch.dict(self.raw, {field: invalid}):
                result = self.check()
                self.assertFalse(result['checkpoint'])
                self.assertFalse(result['receipts'])
                self.assertTrue(result['warnings'])

    def test_never_stat_receipt_paths_outside_the_requested_tree(self):
        self.raw['results'][0]['path'] = os.fspath(self.base / 'elsewhere')
        with patch('review.local_path', side_effect=AssertionError('out of scope')):
            result = self.check()
        self.assertFalse(result['checkpoint'])
        self.assertEqual(result['receipts'][0]['results'][0]['current'], 'outside')

    def test_malformed_nested_fields_are_warnings_not_failed_scans(self):
        for key, value in (('volumes', [None]), ('results', [1]), ('finished_at', {}),
                           ('version', True), ('volumes', [dict(device=True, name='X:',
                            before_free_bytes=1, after_free_bytes=2)])):
            with self.subTest(key=key, value=value), patch.dict(self.raw, {key: value}):
                result = self.check()
                self.assertFalse(result['checkpoint'])
                self.assertEqual(result['receipts'], [])
                self.assertTrue(result['warnings'])

    def test_cancelled_missing_failed_or_not_attempted_are_not_cleanups(self):
        for state in ('cancelled', 'failed', 'already_missing', 'not_attempted'):
            self.raw['results'][0]['status'] = state
            self.assertFalse(self.check()['checkpoint'])


if __name__ == '__main__':
    unittest.main()
