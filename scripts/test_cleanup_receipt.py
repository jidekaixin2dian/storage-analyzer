"""Synthetic action-to-receipt checks. No desktop Trash or personal files."""
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import cleanup_receipt as receipts
import server


def usage(free):
    return (1000, 1000 - free, free)


class VolumeTests(unittest.TestCase):
    def test_full_disk_does_not_leave_truncated_receipt(self):
        def failed_write(data, stream, **kwargs):
            stream.write('{')
            raise OSError('simulated disk full')

        with tempfile.TemporaryDirectory() as destination, \
                patch.object(receipts.json, 'dump', side_effect=failed_write):
            folder = Path(destination).resolve()
            with self.assertRaisesRegex(OSError, 'disk full'):
                receipts.save(folder, {'id': 'a' * 32})
            self.assertEqual(list(folder.iterdir()), [])

    def test_already_removed_parent_uses_surviving_home(self):
        with tempfile.TemporaryDirectory() as destination:
            home = Path(destination).resolve()
            path = str(home / 'removed-parent' / 'old-cache')
            with patch.object(receipts.shutil, 'disk_usage', return_value=usage(29)) as sensor:
                rows = receipts.Measurement([(path, path)], str(home)).finish()
            self.assertEqual(rows[0]['free_delta_bytes'], 0)
            self.assertEqual([c[0] for c in sensor.call_args_list], [(str(home),)] * 2)

    def test_group_by_device_and_reject_device_change(self):
        paths = [('a', 'a'), ('b', 'b'), ('c', 'c'), ('d', 'd')]
        with patch.object(receipts, '_anchor', side_effect=[
                ('parent-a', 1), ('parent-b', 1), ('parent-c', 2), ('parent-d', 3)]), \
                patch.object(receipts, '_device', side_effect=[1, 2, 3, 1, 4, 3]), \
                patch.object(receipts.shutil, 'disk_usage', side_effect=[
                    usage(10), usage(100), usage(70), usage(6), usage(70)]) as measure:
            sample = receipts.Measurement(paths, 'home')
            rows = sample.finish()
        self.assertEqual(measure.call_count, 5)
        self.assertEqual([r['device'] for r in rows], [1, 2, 3])
        self.assertEqual([r['free_delta_bytes'] for r in rows], [-4, None, 0])
        self.assertIsNone(rows[1]['after_free_bytes'])
        self.assertTrue(rows[1]['error'])

    def test_unknown_device_and_failed_before_do_not_claim_zero(self):
        with patch.object(receipts, '_anchor', side_effect=[
                ('parent', 1), PermissionError('unreadable probe')]), \
                patch.object(receipts, '_device', return_value=1), \
                patch.object(receipts.shutil, 'disk_usage',
                             side_effect=[OSError('capacity failure'), usage(91)]):
            rows = receipts.Measurement([('a', 'a'), ('b', 'b')], 'home').finish()
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0]['before_free_bytes'])
        self.assertEqual(rows[0]['after_free_bytes'], 91)
        self.assertIsNone(rows[1]['device'])
        self.assertTrue(all(r['free_delta_bytes'] is None and r['error'] for r in rows))


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'synthetic'
        self.home.mkdir()
        self.out = self.root / 'receipts'
        self.out.mkdir()
        self.files = [self.home / ('缓存 %s.txt' % i) for i in range(3)]
        for path in self.files:
            path.write_bytes(b'synthetic')
        self.source = self.root / 'analysis.json'
        self.source.write_text(json.dumps({
            'snapshot_id': 'synthetic-snapshot',
            'green': [{'trash_paths': list(map(str, self.files))}],
            'yellow': [{'path': str(self.home)}],
            'receipts': str(self.root / 'untrusted'),
            'summary': {'overview': 'never-saved-in-receipt'}
        }), encoding='utf-8')
        for key in ('DATA', 'TPL', 'DATA_SOURCE', 'DATA_MTIME', 'DATA_DIGEST',
                    'RM_ALLOW', 'TRASH_ALLOW', 'OPEN_ALLOW', 'RECEIPT_DIR',
                    'TARGET_STATES', 'TOKEN', 'HOME'):
            restore = patch.object(server, key, getattr(server, key))
            restore.start()
            self.addCleanup(restore.stop)
        server.HOME = str(self.home)
        server.TOKEN = 'fixture-token'
        server.RECEIPT_DIR = None
        server.load(self.source)
        self.http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        thread = threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.url = 'http://127.0.0.1:%d/' % self.http.server_port

    def action(self, paths, mode='rm', token='fixture-token'):
        req = urllib.request.Request(self.url + 'action', data=json.dumps({
            'token': token, 'mode': mode, 'paths': list(map(str, paths))
        }).encode('utf-8'))
        try:
            response = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def reviewed(self, *targets):
        """A real analysis, then an explicit allowlist in a separate file."""
        import analyze
        store = self.root / 'history'
        args = ['--root', str(self.home), '--history', str(store), '--no-capacity']
        for path in targets:
            args.extend(['--estimate', str(path)])
        files = analyze.capture(analyze.options(args), store)
        data = json.loads(Path(files['analysis']).read_text(encoding='utf-8'))
        data['green'] = [{'trash_paths': list(map(str, targets))}]
        self.source.write_text(json.dumps(data), encoding='utf-8')
        return data

    def test_target_replaced_before_starting_service_blocks_whole_batch(self):
        self.reviewed(*self.files)
        self.files[-1].write_bytes(b'a new task has written its own output')
        server.load(self.source)
        with patch('server.hard_delete') as delete:
            self.assertEqual(self.action(self.files)[0], 409)
            delete.assert_not_called()
        self.assertTrue(all(p.exists() for p in self.files))

    def test_directory_descendant_changed_after_review_prevents_removal(self):
        folder = self.home / 'render'
        nested = folder / 'frames' / 'sample.tmp'
        nested.parent.mkdir(parents=True)
        nested.write_bytes(b'synthetic')
        self.reviewed(folder)
        server.load(self.source)
        identity = server.target_state(str(folder))
        nested.write_bytes(b'revised synthetic source')
        self.assertEqual(server.target_state(str(folder)), identity)
        with patch('server.move_to_trash') as move:
            self.assertEqual(self.action([folder], mode='trash')[0], 409)
            move.assert_not_called()
        self.assertTrue(nested.is_file())

    def test_unchanged_reviewed_directory_validates_without_reading_file_bodies(self):
        folder = self.home / 'render'
        (folder / 'frames').mkdir(parents=True)
        for name in ('b', 'a', '帧.tmp'):
            (folder / 'frames' / name).write_bytes(b'synthetic')
        self.reviewed(folder)
        server.load(self.source)
        with patch('cleanup_receipt.shutil.disk_usage', return_value=(100, 25, 75)):
            code, _ = self.action([folder])
        self.assertEqual(code, 200)
        self.assertFalse(folder.exists())

    def test_estimated_and_allowlisted_must_both_match_for_tracking_report(self):
        first, second, third = self.files
        data = self.reviewed(first, second)
        data['green'] = [{'trash_paths': [str(first), str(third)]}]
        self.source.write_text(json.dumps(data), encoding='utf-8')
        server.load(self.source)
        with patch('server.hard_delete') as delete:
            self.assertEqual(self.action([second])[0], 403)  # estimated only
            self.assertEqual(self.action([third])[0], 403)   # no scan evidence
            self.assertEqual(self.action([first, third])[0], 403)
            delete.assert_not_called()
        self.assertEqual(server.RM_ALLOW, {str(first)})
        self.assertTrue(all(p.exists() for p in self.files))

    def test_one_volume_sample_per_batch_brackets_real_deletions(self):
        server.RECEIPT_DIR = str(self.out)
        observed = []

        def capacity(parent):
            self.assertEqual(Path(parent), self.home)
            observed.append(sum(f.exists() for f in self.files))
            return usage(100 if observed[-1] else 120)

        with patch.object(receipts.shutil, 'disk_usage', side_effect=capacity):
            code, result = self.action(self.files)
        self.assertEqual(code, 200)
        self.assertEqual(observed, [3, 0])
        receipt = result['receipt']
        self.assertEqual(receipt['snapshot_id'], 'synthetic-snapshot')
        self.assertEqual((receipt['version'], receipt['mode'], receipt['status']),
                         (1, 'rm', 'completed'))
        self.assertLessEqual(receipt['started_at'], receipt['finished_at'])
        self.assertEqual([r['path'] for r in receipt['results']], list(map(str, self.files)))
        self.assertEqual(len(receipt['volumes']), 1)
        row = receipt['volumes'][0]
        self.assertEqual((row['before_free_bytes'], row['after_free_bytes'],
                          row['free_delta_bytes']), (100, 120, 20))
        self.assertEqual(row['device'], self.home.stat().st_dev)
        self.assertRegex(result['receipt_file'], r'^receipt-[0-9a-f]{32}\.json$')
        saved = self.out / result['receipt_file']
        text = saved.read_text(encoding='utf-8')
        self.assertEqual(json.loads(text), receipt)
        for value in (server.TOKEN, 'never-saved-in-receipt', 'actual_release_bytes'):
            self.assertNotIn(value, text)
        with self.assertRaises(FileExistsError):
            receipts.save(str(self.out), receipt)
        self.assertEqual(saved.read_text(encoding='utf-8'), text)

    def test_partial_trash_records_only_outcomes_and_signed_change(self):
        server.RECEIPT_DIR = str(self.out)

        def simulated_move(path):
            if path == str(self.files[1]):
                raise server.OperationCancelled('fixture-private-error')
            Path(path).rename(self.root / 'simulated-trash')

        with patch.object(receipts.shutil, 'disk_usage', side_effect=[usage(900), usage(870)]), \
                patch.object(server, 'move_to_trash', side_effect=simulated_move):
            code, response = self.action(self.files, mode='trash')
        self.assertEqual(code, 500)
        receipt = response['receipt']
        self.assertEqual(receipt['status'], 'partial')
        self.assertEqual(receipt['mode'], 'trash')
        self.assertEqual(receipt['volumes'][0]['free_delta_bytes'], -30)
        self.assertEqual([r['status'] for r in receipt['results']],
                         ['completed', 'cancelled', 'not_attempted'])
        self.assertNotIn('fixture-private-error', json.dumps(receipt))
        self.assertEqual(len(list(self.out.iterdir())), 1)
        self.assertTrue(self.files[1].exists() and self.files[2].exists())

    def test_missing_is_not_completed_and_persistence_is_opt_in(self):
        self.files[0].unlink()
        with patch.object(receipts.shutil, 'disk_usage', return_value=usage(100)):
            code, result = self.action(self.files[:1])
        self.assertEqual(code, 200)
        self.assertEqual(result['receipt']['status'], 'already_missing')
        self.assertEqual(result['receipt']['volumes'][0]['free_delta_bytes'], 0)
        self.assertNotIn('receipt_file', result)
        self.assertFalse((self.root / 'untrusted').exists())
        self.assertEqual(list(self.out.iterdir()), [])

    def test_new_target_at_completed_path_cannot_be_processed_again(self):
        target = self.files[0]
        with patch.object(receipts.shutil, 'disk_usage', return_value=usage(500)):
            self.assertEqual(self.action([target])[0], 200)
            target.write_bytes(b'new content at old location')
            self.assertEqual(self.action([target])[0], 409)
            self.assertEqual(self.action([target], mode='trash')[0], 409)
        self.assertEqual(target.read_bytes(), b'new content at old location')
        with server.local_urlopen(self.url) as response:
            page = response.read().decode('utf-8')
        rows = json.loads(page.split('const DATA = ', 1)[1].split(';\n', 1)[0])['green']
        self.assertEqual(rows[0]['trash_paths'], [str(t) for t in self.files[1:]])

    def test_new_content_since_report_load_stops_entire_batch_before_action(self):
        self.files[1].write_bytes(b'completely different data')
        with patch.object(receipts, 'Measurement') as probe, patch.object(server, 'hard_delete') as delete:
            self.assertEqual(self.action(self.files[:2])[0], 409)
            delete.assert_not_called()
            probe.assert_not_called()
        self.assertTrue(self.files[0].is_file())

    def test_denial_postcheck_does_not_report_a_success(self):
        with patch.object(server, 'target_present',
                          side_effect=[True, PermissionError('cannot verify')]), \
                patch.object(server, 'hard_delete'), \
                patch.object(receipts.shutil, 'disk_usage', return_value=usage(100)):
            code, result = self.action(self.files[:1])
        self.assertEqual(code, 500)
        self.assertEqual(result['receipt']['status'], 'failed')
        self.assertEqual(result['receipt']['results'][0]['status'], 'failed')
        self.assertEqual(result['done'], [])
        self.assertTrue(self.files[0].exists())

    def test_measurement_and_storage_failures_never_repeat_an_operation(self):
        server.RECEIPT_DIR = str(self.out)
        with patch.object(receipts.shutil, 'disk_usage', side_effect=PermissionError('sensor')), \
                patch.object(receipts, 'save', side_effect=OSError('full')), \
                patch.object(server, 'hard_delete', wraps=server.hard_delete) as remove:
            code, result = self.action(self.files[:1])
        remove.assert_called_once()
        self.assertTrue(code == 200 and result['ok'])
        self.assertFalse(self.files[0].exists())
        self.assertIsNone(result['receipt']['volumes'][0]['free_delta_bytes'])
        self.assertIn('receipt_error', result)
        self.assertNotIn('receipt_file', result)

    def test_invalid_and_open_requests_neither_probe_nor_save(self):
        server.RECEIPT_DIR = str(self.out)
        with patch.object(receipts.shutil, 'disk_usage') as probe, \
                patch.object(server, 'open_in_file_manager', return_value='opened'):
            self.assertEqual(self.action(self.files[:1], token='incorrect')[0], 403)
            self.assertEqual(self.action([self.files[0], self.source])[0], 403)
            self.assertEqual(self.action([self.files[0]] * 2)[0], 400)
            self.assertEqual(self.action([self.files[0]], mode=[])[0], 400)
            self.assertEqual(self.action(['invalid\x00path'])[0], 400)
            code, result = self.action([self.home], mode='open')
            self.assertEqual(code, 200)
            self.assertNotIn('receipt', result)
            self.source.write_text('{}', encoding='utf-8')
            self.assertEqual(self.action(self.files[:1])[0], 409)
        probe.assert_not_called()
        self.assertTrue(self.files[0].exists())
        self.assertEqual(list(self.out.iterdir()), [])

    def test_different_receipt_policies_do_not_reuse_a_service(self):
        with server.local_urlopen(self.url + 'heartbeat') as response:
            old = response.read()
        self.assertTrue(server.reusable_report(self.url))
        server.RECEIPT_DIR = str(self.out)
        with patch.object(server, 'local_urlopen', return_value=io.BytesIO(old)):
            self.assertFalse(server.reusable_report(self.url))
        with patch.object(server, 'local_urlopen', return_value=io.BytesIO(old)), \
                self.assertRaisesRegex(SystemExit, '请先停止旧服务'):
            server.reusable_report(self.url, require_same_policy=True)
        self.assertTrue(server.reusable_report(self.url))

    def test_cli_creates_receipt_directory_and_serves_one_request(self):
        destination = self.out / '清理记录'
        handoff = self.source.with_suffix('.server-url.txt')
        argv = ['server.py', '--receipts', str(destination), str(self.source)]

        class OneBatch(ThreadingHTTPServer):
            def serve_forever(http):
                thread = threading.Thread(target=ThreadingHTTPServer.serve_forever,
                                          args=(http, 0.01), daemon=True)
                thread.start()
                try:
                    self.url = handoff.read_text(encoding='utf-8').strip()
                    self.assertEqual(self.url, 'http://127.0.0.1:%d/' % http.server_port)
                    code, result = self.action(self.files[:1])
                    self.assertEqual(code, 200)
                    self.assertTrue((destination / result['receipt_file']).is_file())
                finally:
                    http.shutdown()
                    thread.join()

        with patch.object(server.sys, 'argv', argv), \
                patch.object(server.sys, 'stdout', io.StringIO()), \
                patch.object(server, 'ThreadingHTTPServer', OneBatch), \
                patch.object(server.threading, 'excepthook'), \
                patch.object(server.webbrowser, 'open') as browser, \
                patch.object(receipts.shutil, 'disk_usage', return_value=usage(123)):
            server.main()
        browser.assert_called_once_with(self.url)
        self.assertFalse(self.files[0].exists())
        self.assertNotIn(server.TOKEN, handoff.read_text(encoding='utf-8'))

    def test_cannot_delete_current_analysis_or_receipt_directory(self):
        folder = self.home / 'storage'
        folder.mkdir()
        server.RECEIPT_DIR = str(folder / 'receipts')
        self.source = folder / 'analysis.json'
        for name in ('analysis.json', 'inside.json'):
            src = self.source if name == 'analysis.json' else self.root / name
            src.write_text(json.dumps({'green': [{'trash_paths': [str(folder)]}]}),
                           encoding='utf-8')
            server.load(src)
            self.assertEqual(self.action([folder])[0], 403)
            self.assertTrue(self.source.is_file())

    def test_invalid_host_cannot_read_report_or_submit_authorized_action(self):
        for path, data in [('', None), ('heartbeat', None), ('action', json.dumps({
                'mode': 'rm', 'paths': [str(self.files[0])], 'token': server.TOKEN
        }).encode('utf-8'))]:
            req = urllib.request.Request(self.url + path, data=data,
                                         headers={'Host': 'untrusted.invalid'})
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req)
            with error.exception as response:
                self.assertEqual(response.code, 403)
                self.assertNotIn(server.TOKEN, response.read().decode('utf-8'))
        self.assertTrue(self.files[0].exists())

    def test_yellow_is_trash_only_and_constructor_failure_is_nonblocking(self):
        self.source.write_text(json.dumps({
            'yellow': [{'trash_paths': [str(self.files[0])]}],
            'red': [{'trash_paths': [str(self.files[1])]}],
            'green': [{'trash_paths': str(self.files[2])}]
        }), encoding='utf-8')
        server.load(self.source)
        self.assertFalse(server.RM_ALLOW)
        self.assertEqual(server.TRASH_ALLOW, {str(self.files[0])})
        self.assertEqual(self.action(self.files[:1])[0], 403)
        self.assertEqual(self.action(self.files[1:2], mode='trash')[0], 403)
        with patch.object(receipts, 'Measurement', side_effect=OSError('no capacity data')), \
                patch.object(server, 'move_to_trash',
                             side_effect=lambda p: Path(p).rename(self.root / 'simulated-trash')) as move:
            code, result = self.action(self.files[:1], mode='trash')
        move.assert_called_once()
        self.assertEqual(code, 200)
        self.assertTrue(result['ok'])
        self.assertIn('receipt_error', result)

    def test_alias_within_home_cannot_delete_its_destination(self):
        alias = str(self.home / 'alias')
        with patch.object(server, 'expand', return_value=str(self.files[0])), \
                patch.object(receipts.shutil, 'disk_usage') as probe:
            code, result = self.action([alias])
            with patch.object(server.os.path, 'realpath', return_value=str(self.home)):
                self.assertIsNone(server.delete_target(os.path.join(alias, self.files[0].name)))
        self.assertEqual(code, 403)
        self.assertNotIn('receipt', result)
        self.assertTrue(self.files[0].exists())
        probe.assert_not_called()


if __name__ == '__main__':
    unittest.main()
