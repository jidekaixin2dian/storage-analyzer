"""End-to-end tests on isolated inputs, with controlled capacity samples."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import analyze


class AnalysisTests(unittest.TestCase):
    def windows_alias(self, path):
        import ctypes
        buffer = ctypes.create_unicode_buffer(32768)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
        if not 0 < n < len(buffer) or os.path.normcase(path) == os.path.normcase(buffer.value):
            self.skipTest('no 8.3 aliases on this volume')
        self.assertTrue(os.path.samefile(path, buffer.value))
        return Path(buffer.value)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / 'synthetic'
        self.work = self.root / 'Documents/Codex/2026-11-11/图文测试/work/frames'
        self.work.mkdir(parents=True)
        self.history = self.base / 'records'
        self.fixture = self.work / 'frame-01.png'
        self.fixture.write_bytes(b'x' * 96)
        self.command = ['--root', str(self.root), '--history', str(self.history)]
        self.capacity = (1024**3, 1024, 1024**3-1024)
        for p in (patch('shutil.disk_usage', side_effect=lambda path: self.capacity),
                  patch('scan.system_info_windows', side_effect=AssertionError('host scan')),
                  patch('scan.system_info_macos', side_effect=AssertionError('host scan')),
                  patch('probe_system.collect', side_effect=AssertionError('system probe'))):
            p.start()
            self.addCleanup(p.stop)

    def run_analysis(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            analyze.main(self.command + list(map(str, extra)))
        data = json.loads(out.getvalue())
        self.dest = Path(data['analysis']).parent
        self.assertTrue((self.dest / 'report.html').is_file())
        self.assertTrue((self.dest / 'scan.json').is_file())
        self.assertEqual(Path(data['report']), self.dest / 'report.html')
        analysis = json.loads((self.dest / 'analysis.json').read_text(encoding='utf-8'))
        self.assertEqual(analysis['snapshot_id'], data['snapshot_id'])
        self.assertEqual(analysis['changes']['status'], data['status'])
        self.assertFalse(analysis.get('green') or analysis.get('yellow') or analysis.get('red'))
        return analysis

    def test_first_scan_subthreshold_growth_and_negative_free_space_delta(self):
        original = self.run_analysis()
        self.assertEqual(original['changes']['status'], 'first_scan')
        self.assertIsNone(original['changes']['net_bytes'])
        self.assertEqual(original['measurements']['unique_bytes'], 96)
        self.assertIsNone(original['reclaim']['estimated_bytes'])
        self.assertFalse(original['cleanup']['receipts'])
        self.fixture.write_bytes(b'x' * 306)
        self.capacity = (1024**3, 4096, 1024**3-4096)
        current = self.run_analysis()
        diff = current['changes']
        self.assertEqual(diff['baseline']['snapshot_id'], original['snapshot_id'])
        self.assertEqual(diff['net_bytes'], 210)
        self.assertEqual(diff['growth'][0]['path'], str(self.work))
        self.assertEqual(diff['volumes'][0]['free_delta_bytes'], -3072)
        self.assertEqual(current['workspaces']['items'][0]['change_bytes'], 210)
        self.assertEqual(len(current['timeline']), 2)
        self.assertEqual(current['top5'][0]['size_bytes'], 306)

    def test_back_to_last_cleanup_not_simply_previous(self):
        initial = self.run_analysis()
        self.fixture.unlink()
        cleaned = self.run_analysis('--after-cleanup')
        self.assertEqual(cleaned['changes']['net_bytes'], -96)
        self.assertTrue(cleaned['cleanup']['checkpoint'])
        self.fixture.write_bytes(b'12345')
        self.run_analysis()
        self.fixture.write_bytes(b'1234567890')
        again = self.run_analysis('--compare', 'cleanup')
        self.assertEqual(again['changes']['net_bytes'], 10)
        self.assertEqual(again['changes']['baseline']['snapshot_id'], cleaned['snapshot_id'])
        fixed = self.run_analysis('--compare', initial['snapshot_id'])
        self.assertEqual(fixed['changes']['net_bytes'], -86)

    def test_free_space_can_fall_while_all_scanned_files_shrink(self):
        self.run_analysis()
        self.fixture.write_bytes(b'')
        self.capacity = (1024**3, 3072, 1024**3-3072)
        result = self.run_analysis()
        self.assertEqual(result['changes']['net_bytes'], -96)
        self.assertEqual(result['changes']['volumes'][0]['free_delta_bytes'], -2048)
        note = result['summary']['priority'][0]
        self.assertIn('2 KiB', note)
        self.assertIn('可用空间', note)
        self.assertIn('范围', note)

    def test_wrong_scope_corrupt_or_missing_history_never_claims_growth(self):
        previous = self.run_analysis()
        old = self.dest
        other = self.base / 'other'
        other.mkdir()
        self.command[1] = str(other)
        self.assertEqual(self.run_analysis('--compare', previous['snapshot_id'])['changes']['status'],
                         'unavailable')
        self.command[1] = str(self.root)
        (old / 'inventory.jsonl.gz').write_bytes(b'incomplete')
        result = self.run_analysis()
        self.assertIsNone(result['changes']['net_bytes'])
        self.assertTrue(result['changes']['warnings'])
        self.assertEqual(result['measurements']['unique_bytes'], 96)
        self.assertEqual(self.run_analysis('--compare', 'cleanup')['changes']['status'], 'unavailable')
        self.assertEqual(self.run_analysis('--compare', '7d')['changes']['status'], 'unavailable')

    def test_history_inside_scan_does_not_create_growth(self):
        self.history = self.root / 'records'
        self.command[-1] = str(self.history)
        first = self.run_analysis()
        result = self.run_analysis()
        self.assertEqual(first['measurements']['unique_bytes'], 96)
        self.assertEqual(result['changes']['net_bytes'], 0)
        self.assertEqual(len(list(self.history.glob('*/manifest.json'))), 2)
        self.assertEqual(result['coverage']['excluded'], [str(self.history)])

    @unittest.skipUnless(os.name == 'nt', 'Windows short paths')
    def test_short_and_long_roots_and_estimates_do_not_duplicate_bytes(self):
        alias = self.windows_alias(self.root)
        short_file = alias / self.fixture.relative_to(self.root)
        data = self.run_analysis('--root', alias, '--estimate', short_file)
        self.assertEqual(data['measurements']['unique_bytes'], 96)
        self.assertEqual(len(data['scope']['roots']), 1)
        self.assertEqual(data['reclaim']['items'][0]['size_bytes'], 96)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_analysis('--root', alias, '--estimate', short_file, '--estimate', self.fixture)

    @unittest.skipUnless(os.name == 'nt', 'Windows short paths')
    def test_short_path_to_new_history_never_counts_its_own_reports(self):
        alias = self.windows_alias(self.root)
        self.command[-1] = str(alias/'new-history'/'records')
        self.run_analysis()
        current = self.run_analysis()
        self.assertEqual(current['measurements']['unique_bytes'], 96)
        self.assertEqual(current['changes']['net_bytes'], 0)
        self.command[-1] = str(self.root/'new-history'/'records')
        self.assertEqual(self.run_analysis()['changes']['net_bytes'], 0)

    def test_inspect_rejects_unscanned_parent_without_traceback(self):
        self.run_analysis()
        for invalid in (self.root.parent, self.root.parent.parent):
            with self.subTest(depth=len(invalid.parts)):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err, \
                        self.assertRaises(SystemExit) as exit_code:
                    analyze.main(['--history', str(self.history), '--inspect', 'latest', '--focus', str(invalid)])
                self.assertEqual(exit_code.exception.code, 2)
                self.assertIn('error', json.loads(err.getvalue()))

    def test_read_only_list_and_repeated_legacy_invocation_work(self):
        sample = self.run_analysis()
        before = list(self.history.iterdir())
        output = subprocess.run([sys.executable, analyze.__file__, '--history', str(self.history), '--list'],
                                check=True, capture_output=True, encoding='utf-8')
        self.assertEqual(json.loads(output.stdout)['scans'][0]['snapshot_id'], sample['snapshot_id'])
        self.assertEqual(list(self.history.iterdir()), before)
        report = self.base / 'again.html'
        subprocess.run([sys.executable, str(Path(analyze.__file__).with_name('build_report.py')),
                        str(self.dest / 'analysis.json'), str(report)], check=True, capture_output=True)
        self.assertEqual(report.read_bytes(), (self.dest / 'report.html').read_bytes())

    def test_real_entry_point_for_custom_root(self):
        command = [sys.executable, analyze.__file__] + self.command + ['--progress', '--no-capacity']
        first = subprocess.run(command, check=True, capture_output=True, encoding='utf-8')
        self.assertIn('scan_progress', first.stderr)
        self.assertEqual(json.loads(first.stdout)['status'], 'first_scan')
        self.fixture.write_bytes(b'')
        second = subprocess.run(command, check=True, capture_output=True, encoding='utf-8')
        data = json.loads(second.stdout)
        self.assertEqual(data['status'], 'compared')
        analysis = json.loads(Path(data['analysis']).read_text(encoding='utf-8'))
        self.assertEqual(analysis['changes']['net_bytes'], -96)
        self.assertIsNone(analysis['changes']['volumes'][0]['free_delta_bytes'])

    def test_recompute_from_two_saved_inventories_without_restating_live_paths(self):
        original = self.run_analysis()
        self.fixture.write_bytes(b'x' * 107)
        (self.root / 'unrelated').write_bytes(b'y' * 8192)
        current = self.run_analysis()
        self.root.rename(self.base / 'not-mounted-now')
        count = len(list(self.history.iterdir()))
        output = io.StringIO()
        args = ['--history', str(self.history), '--inspect', current['snapshot_id'],
                '--compare', original['snapshot_id'], '--focus', str(self.work.parent)]
        with patch('analyze._targets', side_effect=AssertionError('rescan')), \
                patch('analyze._system', side_effect=AssertionError('capacity read')), \
                contextlib.redirect_stdout(output):
            analyze.main(args)
        focused = json.loads(output.getvalue())
        self.assertEqual(focused['changes']['net_bytes'], 11)
        self.assertEqual(focused['top5'][0]['path'], str(self.work))
        self.assertEqual(focused['top5'][0]['size_bytes'], 107)
        self.assertEqual(len(list(self.history.iterdir())), count)

    def test_target_date_uses_nearest_eligible_run_and_actual_elapsed_interval(self):
        with patch('analyze.time.time', return_value=1750000000):
            old = self.run_analysis()
        with patch('analyze.time.time', return_value=1750000000 + 5 * 86400):
            self.run_analysis()
        with patch('analyze.time.time', return_value=1750000000 + 9 * 86400):
            now = self.run_analysis('--compare', '7d')
        self.assertEqual(now['changes']['baseline']['snapshot_id'], old['snapshot_id'])
        self.assertEqual(now['changes']['elapsed_seconds'], 9 * 86400)

    def test_saved_read_includes_measurements_but_never_rechecks_live_evidence(self):
        current = self.run_analysis('--after-cleanup', '--estimate', self.fixture)
        self.root.rename(self.base / 'not-mounted-now')
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch('analyze.reconcile', side_effect=AssertionError('live target')):
            analyze.main(['--history', str(self.history), '--inspect', 'latest'])
        result = json.loads(output.getvalue())
        self.assertEqual(result['recorded_cleanup'], current['cleanup'])
        self.assertEqual(result['reclaim'], current['reclaim'])
        self.assertEqual(result['measurements']['unique_bytes'], 96)

    def test_mismatched_manifest_timestamp_never_moves_the_baseline(self):
        self.run_analysis()
        path = self.dest / 'manifest.json'
        meta = json.loads(path.read_text(encoding='utf-8'))
        meta['generated_at'] = '2025-01-01T00:00:00+00:00'
        path.write_text(json.dumps(meta), encoding='utf-8')
        now = self.run_analysis()
        self.assertIsNone(now['changes']['net_bytes'])
        self.assertEqual(len(now['timeline']), 1)
        self.assertTrue(now['changes']['warnings'])

    def test_manual_and_receipt_are_distinct_checkpoint_sources(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            analyze.options(self.command + ['--after-cleanup', '--receipt', 'foo'])

    def test_macos_hotspots_use_logical_inventory_and_no_du(self):
        self.command = ['--history', str(self.history)]
        apps = self.base / 'Applications'
        apps.mkdir()
        (apps / 'example').write_bytes(b'1234')
        with patch.object(analyze.sys, 'platform', 'darwin'), \
                patch.object(analyze.scan, 'MAC_TARGETS', [('home', str(self.root), 10),
                                                          ('applications', str(apps), 10)]), \
                patch.object(analyze.scan, 'run', side_effect=AssertionError('du')):
            a = self.run_analysis()
            self.fixture.write_bytes(b'test')
            b = self.run_analysis()
        self.assertEqual(a['scan_scope'], 'macos_hotspots')
        self.assertEqual(a['measurements']['unique_bytes'], 100)
        self.assertEqual(b['changes']['net_bytes'], -92)

    def test_windows_hotspots_and_full_drives_do_not_sum_nested_views(self):
        self.command = ['--history', str(self.history)]
        paths = {k: str(self.root) for k in ('user_profile', 'appdata_roaming', 'temp',
                                             'program_files', 'program_files_x86')}
        paths['appdata_local'] = str(self.work)
        paths['program_data'] = str(self.base / 'not-a-scan-root')
        with patch.object(analyze.sys, 'platform', 'win32'), \
                patch.dict(os.environ, {'SystemDrive': str(self.root)}), \
                patch.object(analyze, 'fixed_drives', return_value=[str(self.root)]), \
                patch.object(analyze, 'watch_paths', return_value=paths), \
                patch('probe_system.collect', return_value={'items': []}) as probe:
            hot = self.run_analysis('--no-system-probe')
            probe.assert_not_called()
            full = self.run_analysis('--all-drives')
            probe.assert_called_once()
        self.assertEqual(hot['scan_scope'], 'windows_hotspots')
        self.assertNotIn('program_data', hot['coverage']['groups'])
        self.assertEqual(full['scan_scope'], 'all_local_fixed_volumes')
        self.assertEqual(full['measurements']['unique_bytes'], 96)
        self.assertEqual(len(full['coverage']['volumes']), 1)
        self.assertEqual(full['changes']['status'], 'unavailable')

    def test_failure_of_optional_system_probe_does_not_lose_scan(self):
        self.command = ['--history', str(self.history)]
        with patch.object(analyze.sys, 'platform', 'win32'), \
                patch.object(analyze, 'fixed_drives', return_value=[str(self.root)]), \
                patch.object(analyze, 'watch_paths', return_value={}), \
                patch('probe_system.collect', side_effect=OSError('probe unavailable')):
            analysis = self.run_analysis('--all-drives')
        self.assertIn('probe unavailable', analysis['system_space']['error'])
        self.assertEqual(analysis['measurements']['unique_bytes'], 96)

    def test_one_missing_root_does_not_drop_readable_data_or_imply_zero(self):
        self.run_analysis()
        missing = self.base / 'missing'
        self.fixture.write_bytes(b'a' * 115)
        result = self.run_analysis('--ai-root', missing)
        self.assertEqual(result['measurements']['unique_bytes'], 115)
        self.assertFalse(result['measurements']['complete'])
        self.assertEqual(result['coverage']['omitted_roots'][0]['path'], str(missing))
        self.assertEqual(result['changes']['status'], 'partial')
        self.assertIsNone(result['changes']['net_bytes'])
        self.assertEqual(result['changes']['known_delta_bytes'], 19)

    def test_no_usable_explicit_root_never_falls_back_to_host(self):
        self.command[1] = str(self.base / 'missing')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit), \
                patch('analyze.fixed_drives', side_effect=AssertionError('unexpected fallback')):
            self.run_analysis()
        self.assertFalse(self.history.exists())

    def test_unavailable_fixed_drive_preserves_other_results_and_discloses_gap(self):
        self.command = ['--history', str(self.history)]
        missing = str(self.base / 'offline')
        with patch.object(analyze.sys, 'platform', 'win32'), \
                patch.object(analyze, 'fixed_drives', return_value=[str(self.root), missing]), \
                patch.object(analyze, 'watch_paths', return_value={'offline': missing}):
            result = self.run_analysis('--all-drives', '--no-system-probe')
        self.assertEqual(result['measurements']['unique_bytes'], 96)
        self.assertEqual(result['coverage']['status'], 'partial')
        self.assertNotIn('offline', result['coverage']['groups'])
        self.assertEqual(result['coverage']['omitted_roots'][0]['path'], missing)

    def test_damaged_manifest_or_newer_index_does_not_obscure_last_known_good(self):
        initial = self.run_analysis()
        self.run_analysis()
        (self.dest/'manifest.json').write_text('{', encoding='utf-8')
        self.run_analysis()
        (self.dest/'inventory.jsonl.gz').write_bytes(b'not a stream')
        self.fixture.write_bytes(b'abc')
        result = self.run_analysis()
        self.assertEqual(result['changes']['net_bytes'], -93)
        self.assertEqual(result['changes']['baseline']['snapshot_id'], initial['snapshot_id'])
        self.assertEqual(len(result['changes']['warnings']), 2)

    def test_fault_while_writing_report_never_commits_partial_scan(self):
        with patch('analyze.render_report', side_effect=OSError('no room')), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.run_analysis()
        self.assertEqual(list(self.history.glob('*/manifest.json')), [])
        self.assertEqual(self.fixture.read_bytes(), b'x' * 96)
        result = self.run_analysis()
        self.assertIsNone(result['changes']['net_bytes'])
        self.assertTrue(result['changes']['warnings'])


if __name__ == '__main__':
    unittest.main()
