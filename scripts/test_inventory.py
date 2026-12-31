"""The tracking walk only touches a temporary tree of synthetic inputs."""
import gzip
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from inventory import collect_inventory, select_roots, read_rows
from scan_windows_full import display_path


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.tree = self.base / '盘 & <workspace>' if os.name != 'nt' else self.base / '盘 & workspace'
        self.tree.mkdir()
        self.output = self.base / 'inventory.jsonl.gz'

    def collect(self, roots=None, history=None, **kwargs):
        roots = select_roots(roots or [self.tree])
        return collect_inventory(roots, {'sample': str(self.tree)}, self.output,
                                 history or self.base / 'history', **kwargs)

    def test_nested_inputs_walked_once_history_excluded_and_no_file_contents(self):
        child = self.tree / 'foo'
        child.mkdir()
        history = self.tree / 'history'
        history.mkdir()
        (history / 'old.json').write_bytes(b'never count this')
        sample = child / 'do-not-store-name.txt'
        sample.write_bytes(b'only counted once')
        before = sample.stat().st_mtime_ns
        calls = []
        scandir = os.scandir

        def tracked(path):
            calls.append(Path(display_path(os.fspath(path))))
            return scandir(path)

        with patch('scan_windows_full.os.scandir', side_effect=tracked):
            result = self.collect([child, self.tree, child], history=history)
        self.assertCountEqual(calls, [self.tree, child])
        self.assertEqual(sample.stat().st_mtime_ns, before)
        self.assertEqual(result['measurements']['unique_bytes'], 17)
        self.assertEqual(result['measurements']['files'], 1)
        self.assertEqual(result['coverage']['excluded'], [str(history)])
        self.assertEqual(result['groups']['sample'], [])  # below the legacy threshold
        self.assertEqual(list(read_rows(self.output))[-1].size, 17)
        with gzip.open(self.output, 'rt', encoding='utf-8') as stream:
            data = stream.read()
        self.assertNotIn('do-not-store-name', data)
        self.assertNotIn('only counted once', data)

    def test_hard_links_are_a_separate_pool_not_credited_to_the_first_directory(self):
        a, b = self.tree / 'a', self.tree / 'b'
        a.mkdir()
        b.mkdir()
        (a / 'file').write_bytes(b'123456')
        os.link(a / 'file', b / 'copy')
        (b / 'extra').write_bytes(b'78')
        result = self.collect()
        m = result['measurements']
        self.assertEqual(m['logical_bytes'], 14)
        self.assertEqual(m['unique_bytes'], 8)
        self.assertEqual(m['shared_bytes'], 6)
        self.assertEqual(m['independent_bytes'], 2)
        self.assertEqual(m['shared_entries'], 2)
        self.assertEqual([(Path(r.path).name, r.size, r.shared) for r in read_rows(self.output)],
                         [(self.tree.name, 0, 0), ('a', 0, 6), ('b', 2, 6)])

    def test_scan_omission_is_attached_to_its_subtree_not_a_zero(self):
        denied, readable = self.tree / 'hidden', self.tree / 'normal'
        denied.mkdir()
        readable.mkdir()
        (denied / 'x').write_bytes(b'not measured')
        (readable / 'y').write_bytes(b'ok')
        scandir = os.scandir

        def controlled(path):
            if Path(display_path(os.fspath(path))) == denied:
                raise PermissionError('controlled')
            return scandir(path)

        with patch('scan_windows_full.os.scandir', side_effect=controlled):
            result = self.collect()
        self.assertEqual(result['coverage']['denied_count'], 1)
        rows = {Path(r.path): r for r in read_rows(self.output)}
        self.assertTrue(rows[denied].incomplete)
        self.assertFalse(rows[readable].incomplete)
        self.assertEqual(rows[readable].size, 2)
        self.assertEqual(result['measurements']['unique_bytes'], 2)

    def test_root_inside_history_or_missing_never_falls_back_to_host(self):
        with self.assertRaises(ValueError):
            self.collect(history=self.tree)
        with self.assertRaises((ValueError, FileNotFoundError)):
            select_roots([self.tree / 'missing'])
        with self.assertRaises(ValueError):
            select_roots([])

    def test_mount_under_target_is_not_walked_or_approved(self):
        from reclaim import Estimates
        mount = self.tree / 'mounted-elsewhere'
        mount.mkdir()
        (mount / 'other-volume').write_bytes(b'unrelated data')
        original_stat = os.stat
        def stat(path, *args, **kwargs):
            info = original_stat(path, *args, **kwargs)
            if isinstance(path, str) and Path(display_path(path)) == mount:
                from types import SimpleNamespace
                return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev + 1)
            return info
        targets = Estimates([self.tree], [self.tree], self.base / 'history')
        with patch('scan_windows_full.os.stat', side_effect=stat):
            result = self.collect(estimates=targets)
        self.assertEqual(result['measurements']['files'], 0)
        self.assertFalse(result['measurements']['complete'])
        self.assertEqual(result['coverage']['denied'][0]['reason'], 'other_volume')
        self.assertIsNone(targets.result()['items'][0]['metadata_digest'])

    def test_preorder_is_stable_including_path_prefixes_and_nested_roots(self):
        for suffix in ['z', 'aa', 'a-', 'a/d', 'a/c/zz', 'a/c/test', 'zhong']:
            (self.tree / suffix).mkdir(parents=True)
        self.collect()
        paths = [Path(row.path).relative_to(self.tree).as_posix() for row in read_rows(self.output)]
        self.assertEqual(paths, ['.', 'a', 'a/c', 'a/c/test', 'a/c/zz', 'a/d', 'a-', 'aa', 'z', 'zhong'])

    @unittest.skipUnless(os.name == 'nt', 'NTFS junction behavior')
    def test_real_junction_and_explicit_descendant_never_followed(self):
        outside, junction = self.base/'elsewhere', self.tree/'redirect'
        (outside/'nested').mkdir(parents=True)
        (outside/'nested/test').write_bytes(b'keep')
        cmd = ('New-Item -ItemType Junction -Path $env:FIXTURE_LINK '
               '-Target $env:FIXTURE_TARGET -ErrorAction Stop | Out-Null')
        subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', cmd],
                       env=dict(os.environ, FIXTURE_LINK=str(junction), FIXTURE_TARGET=str(outside)),
                       creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True, check=True)
        self.addCleanup(os.rmdir, junction)
        result = self.collect()
        self.assertEqual(result['measurements']['unique_bytes'], 0)
        self.assertEqual(result['coverage']['skipped_reparse_count'], 1)
        with self.assertRaises(ValueError):
            select_roots([junction/'nested'])
        self.assertEqual((outside/'nested/test').read_bytes(), b'keep')


if __name__ == '__main__':
    unittest.main()
