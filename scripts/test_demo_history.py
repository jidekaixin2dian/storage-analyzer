import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import analyze
from demo_history import build_demo, MB


class HistoryDemoTests(unittest.TestCase):
    def test_replayed_or_late_receipt_does_not_reset_growth_since_last_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp).resolve() / 'case'
            build_demo(dest)
            store, root = dest / 'history', dest / 'synthetic'
            prior = sorted(store.glob('scan-*/analysis.json'))
            reference = prior[1].parent.name
            after = prior[2].parent.name
            source = next((dest / 'receipts').glob('receipt-*.json'))
            receipt = json.loads(source.read_text(encoding='utf-8'))

            def run(date, *extra):
                args = analyze.options(['--root', str(root), '--history', str(store), '--no-capacity']
                                       + list(map(str, extra)))
                now = datetime.fromisoformat('2027-01-%02dT08:00:00+00:00' % date).timestamp()
                with patch('analyze.time.time', return_value=now):
                    paths = analyze.capture(args, store)
                return json.loads(Path(paths['analysis']).read_text(encoding='utf-8'))

            repeated = run(1, '--compare', reference, '--receipt', source)
            self.assertFalse(repeated['cleanup']['checkpoint'])
            self.assertTrue(repeated['cleanup']['warnings'])
            self.assertEqual(len(repeated['cleanup']['receipts']), 1)
            later = run(2, '--compare', 'cleanup')
            self.assertEqual(later['changes']['baseline']['snapshot_id'], after)
            self.assertEqual(later['changes']['net_bytes'], 11 * MB)

            # A distinct, older input cannot displace a newer checkpoint.
            old = dest / 'late.json'
            receipt.update(id='2'*32, started_at='2026-12-08T08:45:00+00:00',
                           finished_at='2026-12-08T08:46:00+00:00')
            old.write_text(json.dumps(receipt), encoding='utf-8')
            self.assertFalse(run(3, '--compare', reference, '--receipt', old)['cleanup']['checkpoint'])

            # Mixed batches can establish a new checkpoint once for a later action.
            fresh = dest / 'fresh.json'
            receipt.update(id='3'*32, started_at='2027-01-03T12:00:00+00:00',
                           finished_at='2027-01-03T12:01:00+00:00')
            fresh.write_text(json.dumps(receipt), encoding='utf-8')
            new = run(4, '--compare', reference, '--receipt', source, '--receipt', fresh)
            self.assertTrue(new['cleanup']['checkpoint'])
            later = run(5, '--compare', 'cleanup')
            self.assertEqual(later['changes']['baseline']['snapshot_id'], new['snapshot_id'])
            self.assertEqual([r['id'] for r in later['cleanup']['receipts']], ['3'*32])
            receipt.update(started_at='2027-01-05T12:00:00+00:00', finished_at='2027-01-05T12:01:00+00:00')
            fresh.write_text(json.dumps(receipt), encoding='utf-8')
            self.assertFalse(run(6, '--compare', reference, '--receipt', fresh)['cleanup']['checkpoint'])

    def test_reviewed_cleanup_followed_by_regrowth(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp).resolve() / 'demo'
            output = build_demo(dest)
            runs = sorted((dest / 'history').glob('scan-*/analysis.json'))
            self.assertEqual(len(runs), 5)
            before, cleaned, now = [json.loads(runs[i].read_text(encoding='utf-8')) for i in (1, 2, 4)]
            self.assertEqual(before['reclaim']['items'][0]['size_bytes'], 8 * MB)
            self.assertEqual(cleaned['changes']['net_bytes'], -8 * MB)
            self.assertEqual(cleaned['cleanup']['receipts'][0]['results'][0]['current'], 'absent')
            self.assertEqual(now['changes']['baseline']['snapshot_id'], cleaned['snapshot_id'])
            self.assertEqual(now['changes']['growth'][0]['change_bytes'], 7 * MB)
            self.assertEqual(now['changes']['net_bytes'], 11 * MB)
            self.assertEqual(now['changes']['volumes'][0]['free_delta_bytes'], -13 * MB)
            receipt = now['cleanup']['receipts'][0]
            self.assertTrue(now['demo'])
            self.assertEqual(now['coverage']['volumes'][0]['disk_name'], now['system']['disk_name'])
            self.assertEqual(receipt['results'][0]['estimated_bytes'], before['reclaim']['estimated_bytes'])
            self.assertEqual(receipt['results'][0]['current'], 'present')
            self.assertEqual(receipt['volumes'][0]['free_delta_bytes'], 6 * MB)
            self.assertIn('render.tmp', now['summary']['priority'][0])
            self.assertIn('同名', now['summary']['priority'][0])
            self.assertEqual(' '.join(now['summary']['priority']).count('render.tmp'), 1)
            self.assertIn('过程文件', ' '.join(now['summary']['priority']))
            self.assertLessEqual(len(now['summary']['priority']), 3)
            self.assertEqual(len(list((dest / 'receipts').glob('receipt-*.json'))), 1)
            html = output.read_text(encoding='utf-8')
            self.assertIn('const DELETE = null;', html)
            self.assertNotIn(json.dumps(str(dest), ensure_ascii=False)[1:-1].lower(), html.lower())
            self.assertNotIn('fixture-session-token', html)
            self.assertFalse(now.get('green'))
            with self.assertRaises(FileExistsError):
                build_demo(dest)


if __name__ == '__main__':
    unittest.main()
