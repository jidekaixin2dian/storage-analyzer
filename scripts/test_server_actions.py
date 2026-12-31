import json
import ctypes
import hashlib
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import server


class ActionSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Windows runners may expose TEMP via an 8.3 alias. Share the exact
        # canonical spelling between the simulated HOME and the reviewed paths.
        self.home = Path(self.temp.name).resolve()
        self.first, self.second = self.home/'first', self.home/'second'
        self.first.write_text('keep until authorized', encoding='utf-8')
        self.second.write_text('second fixture', encoding='utf-8')
        self.analysis_path = self.home/'analysis.json'
        self.analysis_path.write_text(json.dumps({'green': [
            {'trash_paths': [str(self.first), str(self.second), str(self.home)]}]}), encoding='utf-8')
        patches = [patch.object(server, key) for key in
                   ('DATA', 'TPL', 'DATA_SOURCE', 'DATA_MTIME', 'DATA_DIGEST',
                    'RM_ALLOW', 'TRASH_ALLOW', 'OPEN_ALLOW')]
        patches.extend([patch.object(server, 'HOME', str(self.home)),
                        patch.object(server, 'TOKEN', 'test-only-token')])
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        server.load(self.analysis_path)
        self.http = ThreadingHTTPServer(('127.0.0.1',0),server.Handler)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def action(self, paths, token='test-only-token', mode='rm'):
        request = urllib.request.Request(f'http://127.0.0.1:{self.http.server_port}/action', data=json.dumps({'mode':mode,'paths':paths,'token':token}).encode('utf-8'), headers={'Content-Type':'application/json'})
        try:
            response = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=3)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_invalid_second_path_leaves_first_untouched(self):
        code, _ = self.action([str(self.first),str(self.home/'not-allowlisted')])
        self.assertEqual(code,403)
        self.assertTrue(self.first.is_file())

    def test_home_root_is_never_a_destructive_target(self):
        code, _ = self.action([str(self.home)])
        self.assertEqual(code,403)
        self.assertTrue(self.first.is_file())

    def test_authorized_fixture_is_deleted(self):
        code, result = self.action([str(self.first)])
        self.assertEqual(code,200)
        self.assertEqual(result['done'],[str(self.first)])
        self.assertFalse(self.first.exists())
        self.assertTrue(self.second.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows short paths')
    def test_short_alias_cannot_replace_an_authorized_long_path(self):
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetShortPathNameW(str(self.first), buf, len(buf))
        self.assertTrue(0 < size < len(buf))
        if os.path.normcase(buf.value) == os.path.normcase(self.first):
            self.skipTest('no 8.3 aliases on this volume')
        self.assertTrue(os.path.samefile(self.first, buf.value))
        self.assertIn(str(self.first), server.RM_ALLOW)
        for mode, operation in (('rm', 'hard_delete'), ('trash', 'move_to_trash')):
            with self.subTest(mode=mode), patch.object(server, operation) as execute:
                code, _ = self.action([buf.value], mode=mode)
                self.assertEqual(code, 403)
                execute.assert_not_called()
                self.assertTrue(self.first.exists())

    def test_wrong_token_has_no_side_effect(self):
        code, _ = self.action([str(self.first)],token='wrong')
        self.assertEqual(code,403)
        self.assertTrue(self.first.exists())

    def test_io_failure_reports_completed_paths(self):
        real = server.hard_delete
        def fail_second(path):
            if path == str(self.second.resolve()):
                raise PermissionError('synthetic file lock')
            real(path)
        with patch.object(server,'hard_delete',side_effect=fail_second):
            code, result = self.action([str(self.first),str(self.second)])
        self.assertEqual(code,500)
        self.assertEqual(result['done'],[str(self.first)])
        self.assertTrue(self.second.exists())
        self.assertEqual(result['status'], 'partial')
        self.assertEqual([r['status'] for r in result['results']], ['completed', 'failed'])

    def test_cancelled_batch_preserves_done_and_unattempted_paths(self):
        third = self.home/'third'
        third.write_bytes(b'synthetic')
        with patch.object(server, 'TRASH_ALLOW', {str(p.resolve()) for p in (self.first, self.second, third)}):
            def controlled(path):
                if path == str(self.second.resolve()):
                    raise server.OperationCancelled('synthetic cancellation')
                os.remove(path)
            with patch.object(server, 'move_to_trash', side_effect=controlled):
                code, result = self.action([str(self.first), str(self.second), str(third)], mode='trash')
        self.assertEqual(code, 500)
        self.assertEqual([r['status'] for r in result['results']], ['completed', 'cancelled', 'not_attempted'])
        self.assertTrue(self.second.exists())
        self.assertTrue(third.exists())

    def test_missing_target_is_not_reported_as_deleted(self):
        self.first.unlink()
        code, result = self.action([str(self.first)])
        self.assertEqual(code, 200)
        self.assertEqual(result['results'][0]['status'], 'already_missing')

    def test_successful_return_with_remaining_target_is_failure(self):
        with patch.object(server, 'hard_delete'):
            code, result = self.action([str(self.first)])
        self.assertEqual(code, 500)
        self.assertEqual(result['done'], [])
        self.assertTrue(self.first.exists())

    def test_open_is_only_submitted_and_missing_target_fails(self):
        with patch.object(server, 'OPEN_ALLOW', {str(self.first.resolve())}), \
                patch.object(server, 'open_in_file_manager', return_value='opened'):
            code, result = self.action([str(self.first)], mode='open')
            self.assertEqual(code, 200)
            self.assertEqual(result['results'][0]['status'], 'submitted')
            self.first.unlink()
            code, result = self.action([str(self.first)], mode='open')
            self.assertEqual(code, 500)

    @unittest.skipUnless(os.name == 'nt', 'Windows explorer foreground contract')
    def test_open_windows_uses_shell_execute_and_focuses_new_window(self):
        focused = []
        with patch.object(server, 'WIN_WAIT_TIMEOUT', 0.2), \
                patch.object(server, '_win_cabinet_windows', side_effect=[[11], [11, 22]]), \
                patch.object(server, '_win_shell_execute', return_value=True) as shell, \
                patch.object(server, '_win_title', return_value='somewhere'), \
                patch.object(server, '_win_focus_window',
                             side_effect=lambda hwnd, timeout=None: focused.append(hwnd) or True):
            self.assertEqual(server.open_in_file_manager(str(self.home)), 'foreground')
        shell.assert_called_once()
        self.assertEqual(focused, [22])

    @unittest.skipUnless(os.name == 'nt', 'Windows explorer foreground contract')
    def test_open_windows_falls_back_to_explorer_when_shell_execute_fails(self):
        with patch.object(server, 'WIN_WAIT_TIMEOUT', 0.2), \
                patch.object(server, '_win_cabinet_windows', return_value=[]), \
                patch.object(server, '_win_shell_execute', return_value=False), \
                patch.object(server.subprocess, 'run') as run:
            self.assertEqual(server.open_in_file_manager(str(self.home)), 'background')
        self.assertEqual(run.call_args[0][0][0], 'explorer')

    def test_open_reports_foreground_state_in_payload(self):
        with patch.object(server, 'OPEN_ALLOW', {str(self.first.resolve())}), \
                patch.object(server, 'open_in_file_manager', return_value='foreground'):
            code, result = self.action([str(self.first)], mode='open')
        self.assertEqual(code, 200)
        self.assertTrue(result['focused'])
        self.assertEqual(result['results'][0]['open_state'], 'foreground')

    def test_overlapping_batch_is_rejected_before_mutation(self):
        parent = self.home/'parent'
        parent.mkdir()
        child = parent/'child'
        child.write_bytes(b'keep')
        with patch.object(server, 'RM_ALLOW', {str(parent.resolve()), str(child.resolve())}):
            code, _ = self.action([str(parent), str(child)])
        self.assertEqual(code, 400)
        self.assertTrue(child.exists())

    def test_paths_string_is_rejected(self):
        code,_ = self.action(str(self.first))
        self.assertEqual(code,400)
        self.assertTrue(self.first.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows shell cancellation contract')
    def test_cancelled_trash_is_not_reported_as_completed(self):
        def cancelled(operation):
            operation._obj.fAnyOperationsAborted = True
            return 0
        with patch.object(server, 'TRASH_ALLOW', {str(self.first.resolve())}), \
                patch.object(ctypes.windll.shell32, 'SHFileOperationW', side_effect=cancelled):
            code, result = self.action([str(self.first)], mode='trash')
        self.assertEqual(code, 500)
        self.assertFalse(result['ok'])
        self.assertEqual(result['done'], [])
        self.assertEqual(result['failed'], str(self.first))
        self.assertIn('取消', result['error'])
        self.assertTrue(self.first.exists())

    def test_heartbeat_ignores_environment_proxy(self):
        # An unusable proxy must not intercept local health checks.
        with patch.dict('os.environ',{'http_proxy':'http://127.0.0.1:1','HTTP_PROXY':'http://127.0.0.1:1','no_proxy':'','NO_PROXY':''}):
            with server.local_urlopen(f'http://127.0.0.1:{self.http.server_port}/heartbeat') as response:
                self.assertTrue(json.load(response)['ok'])

    def test_heartbeat_never_bypasses_proxy_for_remote_host(self):
        with self.assertRaises(ValueError):
            server.local_urlopen('http://example.com/heartbeat')

    def test_rebuilt_analysis_with_identical_mtime_invalidates_old_page_and_actions(self):
        url = f'http://127.0.0.1:{self.http.server_port}/'
        self.assertTrue(server.reusable_report(url))
        with server.local_urlopen(url+'heartbeat') as response:
            info = json.load(response)
        self.assertEqual(info['digest'], hashlib.sha256(self.analysis_path.read_bytes()).hexdigest())
        mtime = self.analysis_path.stat().st_mtime_ns
        replacement = self.home/'replacement.json'
        replacement.write_text('{"green":[]}', encoding='utf-8')
        os.utime(replacement, ns=(mtime, mtime))
        replacement.replace(self.analysis_path)
        self.assertEqual(self.analysis_path.stat().st_mtime_ns, mtime)
        with self.assertRaises(urllib.error.HTTPError) as heartbeat:
            server.local_urlopen(url+'heartbeat')
        with heartbeat.exception as response:
            self.assertEqual(response.code, 409)
            changed = json.load(response)
        self.assertEqual(changed['digest'], info['digest'])
        self.assertFalse(changed['ok'])
        self.assertEqual(changed['mtime_ns'], info['mtime_ns'])
        self.assertNotEqual(changed['digest'], hashlib.sha256(self.analysis_path.read_bytes()).hexdigest())
        with self.assertRaises(urllib.error.HTTPError) as page:
            server.local_urlopen(url)
        with page.exception as response:
            self.assertEqual(response.code, 409)
        code, error = self.action([str(self.first)])
        self.assertEqual(code, 409)
        self.assertIn('分析文件已更新', error['error'])
        self.assertTrue(self.first.exists())

    def test_overlapping_requests_are_rejected_and_independent_card_still_works(self):
        parent = self.home/'directory'
        parent.mkdir()
        child = parent/'child'
        child.write_bytes(b'demo')
        started = threading.Event()
        finish = threading.Event()
        delete = server.hard_delete

        def blocked_delete(path):
            if path == str(parent.resolve()):
                started.set()
                if not finish.wait(5):
                    raise TimeoutError('fixture timed out')
            delete(path)

        allowed = server.RM_ALLOW | {str(parent.resolve()), str(child.resolve())}
        with patch.object(server, 'RM_ALLOW', allowed), \
                patch.object(server, 'hard_delete', side_effect=blocked_delete), \
                ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(self.action, [str(parent)])
            try:
                self.assertTrue(started.wait(3))
                for overlap in (parent, child):
                    code, _ = self.action([str(overlap), str(self.second)])
                    self.assertEqual(code, 409)
                    self.assertTrue(child.is_file())
                    self.assertTrue(self.second.is_file())
                code, _ = self.action([str(self.second)])
                self.assertEqual(code, 200)
                self.assertFalse(self.second.exists())
            finally:
                finish.set()
            code, _ = pending.result(3)
            self.assertEqual(code, 200)
            self.assertFalse(parent.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows fixed-volume open support')
    def test_other_local_path_can_be_opened_but_not_deleted(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        path = str(Path(other.name).resolve())
        with patch.object(server,'OPEN_ALLOW',{path}), \
                patch.object(server,'open_in_file_manager', return_value='opened') as opened:
            code,_ = self.action([path],mode='open')
            self.assertEqual(code,200)
            opened.assert_called_once_with(path)
        with patch.object(server,'RM_ALLOW',{path}):
            code,_ = self.action([path],mode='rm')
            self.assertEqual(code,403)
            self.assertTrue(Path(path).is_dir())


@unittest.skipUnless(os.name == 'nt', 'Windows shell return contract')
class WindowsTrashTests(unittest.TestCase):
    def test_recycle_warns_before_permanent_removal_and_excludes_connected_items(self):
        def check(arg):
            self.assertTrue(arg._obj.fFlags & 0x0040)
            self.assertTrue(arg._obj.fFlags & 0x4000)
            self.assertTrue(arg._obj.fFlags & 0x2000)
            return 0
        with patch.object(ctypes.windll.shell32, 'SHFileOperationW', side_effect=check):
            server._trash_windows('synthetic-file.html')

    def test_successful_shell_return_is_accepted(self):
        with patch.object(ctypes.windll.shell32, 'SHFileOperationW', return_value=0) as shell:
            server._trash_windows('synthetic-path-not-created')
        shell.assert_called_once()

    def test_shell_error_is_preserved(self):
        with patch.object(ctypes.windll.shell32, 'SHFileOperationW', return_value=5):
            with self.assertRaisesRegex(OSError, 'code 5'):
                server._trash_windows('synthetic-path-not-created')


class MacTrashFailureTests(unittest.TestCase):
    def test_supplies_exact_unicode_path_as_argument_to_finder_script(self):
        target = '/tmp/synthetic/样片 "中文"& \n 新版.tmp'
        with patch.object(server.subprocess, 'run', return_value=type('Result', (), {'returncode': 0})()) as run:
            server._trash_macos(target)
        args = run.call_args.args[0]
        self.assertEqual(args[-1], target)
        self.assertNotIn(target, args[2])
        self.assertIn('item 1 of argv', args[2])

    def test_cancel_does_not_fall_back_to_move(self):
        result = type('Result', (), {'returncode': 1, 'stderr': 'User canceled. (-128)'})()
        with patch.object(server.subprocess, 'run', return_value=result), patch.object(server.shutil, 'move') as move:
            with self.assertRaises(server.OperationCancelled):
                server._trash_macos('synthetic-not-created')
        move.assert_not_called()

    def test_finder_error_is_preserved(self):
        result = type('Result', (), {'returncode': 1, 'stderr': 'synthetic Finder error'})()
        with patch.object(server.subprocess, 'run', return_value=result):
            with self.assertRaisesRegex(OSError, 'synthetic Finder error'):
                server._trash_macos('synthetic-not-created')


if __name__ == '__main__':
    unittest.main(verbosity=2)
