"""Pure synthetic metadata: the classifier must not look at any file body."""
import json
import os
import posixpath
import tempfile
import unittest
from pathlib import Path, PurePath
from types import SimpleNamespace
from unittest.mock import patch

from ai_workspace import WorkspaceInventory


NOW = 1800000000
DAY = 86400
ROOT = PurePath('X:/synthetic' if os.name == 'nt' else '/synthetic')
PROJECT = ROOT/'Documents/Codex/2026-10-02/剪辑 & 代码'


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.inv = WorkspaceInventory(now=NOW, scan_roots=[ROOT])

    def add(self, directory, filename='example.tmp', size=20, days=45, shared=False):
        handler = self.inv.directory(str(directory))
        self.assertIsNotNone(handler, str(directory))
        handler.file(filename, size, NOW - DAY * days, shared=shared)

    def rows(self):
        return {r['category']: r for r in self.inv.result()['items']}

    def test_ordinary_work_cache_and_similarly_named_folders_are_not_ai(self):
        for d in ('work', 'cache', 'Documents/Codex-copy/old/work', 'src/cursor/cache',
                  'codex-runtimes', '.codex.old', 'proj/outputs', 'project/claude/logs'):
            self.assertIsNone(self.inv.directory(ROOT/d), d)
        self.inv.issue(ROOT/'other/unknown')
        self.assertEqual(self.inv.result()['items'], [])

    def test_task_root_work_outputs_and_source_are_separate(self):
        self.inv = WorkspaceInventory(scan_roots=[PROJECT], now=NOW)
        self.add(PROJECT/'work/frames', 'frame-0001.png', 70)
        self.add(PROJECT/'work/frames', 'frame-0002.png', 50, 30)
        self.add(PROJECT/'outputs', 'delivery.zip', 230)
        self.add(PROJECT/'src', 'make.py', 17)
        rows = self.rows()
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows['work']['decision'], 'review')
        self.assertEqual(rows['work']['files'], 2)
        self.assertEqual(rows['work']['size_bytes'], 120)
        self.assertEqual(rows['work']['age_days'], 30)
        self.assertTrue(rows['work']['last_modified'].endswith('Z'))
        self.assertEqual(rows['outputs']['decision'], 'archive')
        self.assertEqual(rows['project']['decision'], 'keep')
        self.assertEqual(self.inv.result()['totals']['size_bytes'], 367)
        for row in rows.values():
            self.assertTrue(row['evidence'] and row['next_step'] and row['name'])
            self.assertNotIn('trash_paths', row)
            self.assertNotIn('size_estimate', row)
            self.assertEqual(row['tool'], 'Codex')

    def test_work_is_not_implicitly_disposable(self):
        cases = [('handmade.blend', 180), ('first-version.docx', 63),
                 ('preview.png', 60), ('draft.md', 41), ('model.safetensors', 90),
                 ('compile.log', 1), ('compile.log', -2), ('app.py', 220)]
        for i, (name, age) in enumerate(cases):
            self.add(PROJECT.parent/str(i)/'work', name, days=age)
        items = self.inv.result()['items']
        self.assertEqual(len(items), len(cases))
        self.assertTrue(all(row['decision'] in ('inspect', 'keep') for row in items))

    def test_conflicting_materials_are_not_recommended_for_cleanup(self):
        self.add(ROOT/'.codex/tmp', 'family-album.docx')
        self.add(ROOT/'.codex/log', 'personal-budget.xlsx')
        self.add(ROOT/'.codex/cache', 'artwork.psd')
        self.add(PROJECT/'outputs/project/.git', 'config')
        self.add(ROOT/'.codex', 'auth.json.bak-20261231')
        for item in self.inv.result()['items']:
            self.assertIn(item['decision'], ('inspect', 'keep'), item)

    def test_intermediate_image_count_survives_mixed_work_area(self):
        self.add(PROJECT/'work/previews', 'sheet.png')
        self.add(PROJECT/'work/frames/first', 'still.jpg')
        self.add(PROJECT/'work', 'edit.py')
        row = self.rows()['work']
        self.assertEqual(row['decision'], 'keep')
        self.assertEqual(row['files'], 3)
        self.assertEqual(row['artifacts']['images'], 2)

    def test_artifact_breakdown_never_inflates_mixed_project_or_shared_size(self):
        self.add(PROJECT/'work/frames', '0001.png', 210)
        self.add(PROJECT/'work/frames', '0002.png', 210, shared=True)
        self.add(PROJECT/'work', 'progress.log', 30)
        self.add(PROJECT/'work', 'preview.tmp', 11)
        self.add(PROJECT/'work', 'render.py', 41)
        row = self.rows()['work']
        self.assertEqual(row['decision'], 'keep')
        self.assertEqual(row['artifacts'], {'images': 2, 'logs': 1, 'temp': 1})
        self.assertEqual(row['artifact_bytes'], {'images': 210, 'logs': 30, 'temp': 11})
        self.assertEqual(row['size_bytes'], 292)
        self.assertEqual(row['shared_bytes'], 210)
        self.assertNotIn('0001.png', str(row))

    def test_youngest_file_and_unknown_times_override_old_candidate(self):
        for mtime in (None, 0, float('nan'), float('inf'), 1e22, NOW + DAY, NOW - 3):
            with self.subTest(mtime=mtime):
                self.setUp()
                self.add(PROJECT/'work', 'old.log')
                self.inv.directory(PROJECT/'work').file('recent.log', 2, mtime)
                self.assertNotEqual(self.rows()['work']['decision'], 'review')
                json.dumps(self.inv.result(), allow_nan=False)

    def test_repository_marker_and_private_files_block_cleanup_candidate(self):
        for path, filename in (('.git/objects', 'hash'), ('nested', '.git'),
                               ('nested', 'source.ts'), ('nested', '.env.production'),
                               ('secrets', 'key.pem'), ('outputs', 'final.tmp')):
            with self.subTest(path=path, filename=filename):
                self.setUp()
                self.add(PROJECT/'work', 'old.log')
                self.add(PROJECT/'work'/path, filename)
                self.assertNotIn('review', {row['decision'] for row in self.inv.result()['items']})

    def test_codex_state_uses_file_roles_not_names_and_never_reads_disk(self):
        root = ROOT/'.codex'
        with patch('builtins.open', side_effect=AssertionError('no content read')), \
                patch('os.stat', side_effect=AssertionError('no additional stat')):
            self.add(root, 'auth.json')
            self.add(root, 'user-secret.sqlite-wal', 70)
            self.add(root, 'user-secret.sqlite.bak-20261030', 71)
            self.add(root/'sessions/2026/02/01', 'sensitive-rollout.jsonl')
            self.add(root/'archived_sessions', 'old-task.jsonl')
            self.add(root/'log', 'codex-audit.log')
            self.add(root/'tmp', 'run.tmp', days=2)
            self.add(root/'mystery', 'data.txt')
            rows = self.rows()
        self.assertEqual(rows['database']['decision'], 'keep')
        self.assertEqual(rows['settings']['decision'], 'keep')
        self.assertEqual(rows['sessions']['decision'], 'keep')
        self.assertEqual(rows['archived_sessions']['decision'], 'archive')
        self.assertEqual(rows['backup']['decision'], 'archive')
        self.assertEqual(rows['logs']['decision'], 'review')
        self.assertNotEqual(rows['temp']['decision'], 'review')
        self.assertEqual(rows['unknown']['decision'], 'inspect')
        serialized = json.dumps(self.inv.result(), ensure_ascii=False)
        for private in ('auth.json', 'user-secret', 'sensitive-rollout', 'old-task.jsonl',
                        'codex-audit.log', 'data.txt'):
            self.assertNotIn(private, serialized)

    def test_runtimes_and_other_tools(self):
        root = ROOT/'.cache/codex-runtimes'
        self.add(root/'python-runtime/bin', 'python')
        self.add(root/'python-runtime.previous-001/lib', 'old.dat')
        self.add(ROOT/'.claude/projects/private-project', 'session.jsonl')
        self.add(ROOT/'.cursor/extensions/pkg', 'tool.dll')
        self.add(ROOT/'AppData/Roaming/Cursor/User/workspaceStorage', 'state.vscdb')
        self.add(ROOT/'Library/Application Support/Cursor/Cache/Cache_Data', 'cache-entry')
        items = self.inv.result()['items']
        self.assertEqual({i['tool'] for i in items}, {'Codex', 'Claude Code', 'Cursor'})
        self.assertEqual(self.rows()['runtime']['decision'], 'keep')
        self.assertNotEqual(self.rows()['old_runtime']['decision'], 'review')
        self.assertEqual(self.rows()['cache']['decision'], 'review')
        self.assertNotIn('private-project', json.dumps(items))
        self.assertEqual(self.inv.result()['totals']['files'], 6)

    def test_tool_preferences_and_memory_need_preservation(self):
        for relative, filename in (('.cursor', 'mcp.json'), ('.claude', 'settings.local.json'),
                                   ('.codex', 'AGENTS.md'), ('.codex/memories', 'MEMORY.md')):
            self.add(ROOT/relative, filename)
        rows = self.inv.result()
        self.assertEqual(rows['totals']['files'], 4)
        self.assertTrue(all(r['decision'] == 'keep' for r in rows['items']))

    def test_explicit_workspace_state_root_and_repeated_nested_anchors(self):
        custom = ROOT/'开发/项目'
        state = ROOT/'custom-state'
        self.inv = WorkspaceInventory([custom, custom, custom.parent], NOW, codex_home=state)
        self.add(custom/'work', 'compile.log')
        self.add(custom/'outputs', '交付.mp4', days=1)
        self.add(state/'sessions', 'work.jsonl')
        self.assertIsNone(self.inv.directory(ROOT/'开发副本/项目/work'))
        self.assertIsNone(self.inv.directory(ROOT/'custom-state.backup/sessions'))
        self.assertEqual(self.rows()['sessions']['decision'], 'keep')
        self.assertEqual(self.rows()['outputs']['decision'], 'keep')
        self.assertEqual(self.rows()['work']['decision'], 'review')
        self.assertEqual(self.inv.result()['totals']['files'], 3)

    def test_ignore_unrelated_outer_codex_directory_but_allow_direct_work_scan(self):
        inner = PROJECT/'work/validation/mock-home'
        self.inv = WorkspaceInventory(now=NOW, scan_roots=[inner])
        self.assertIsNone(self.inv.directory(inner/'downloads/work'))
        self.assertIsNone(self.inv.directory(PROJECT/'outputs'))
        self.add(inner/'.codex/tmp')
        self.assertEqual(len(self.inv.result()['items']), 1)
        self.inv = WorkspaceInventory(now=NOW, scan_roots=[PROJECT/'work'])
        self.add(PROJECT/'work', 'compile.log')
        self.assertEqual(self.rows()['work']['decision'], 'review')

    def test_direct_non_dated_project_scan_preserves_source_location(self):
        custom = ROOT/'Documents/Codex/editor'
        self.inv = WorkspaceInventory(now=NOW, scan_roots=[custom])
        self.add(custom/'src', 'index.js')
        self.add(custom/'outputs', 'latest.png')
        self.assertEqual(self.rows()['project']['path'], str(custom))
        self.assertEqual(self.rows()['outputs']['path'], str(custom/'outputs'))

    def test_explicit_subtree_of_state_or_frames_stays_inside_requested_scope(self):
        session_root = ROOT/'.codex/sessions/2026'
        frames = PROJECT/'work/frames'
        self.inv = WorkspaceInventory(now=NOW, scan_roots=[session_root, frames])
        self.add(session_root/'10/01', 'history.jsonl')
        self.add(frames/'shot-01', 'frame.png')
        self.assertEqual(self.rows()['sessions']['path'], str(session_root))
        self.assertEqual(self.rows()['work']['path'], str(frames))
        self.assertEqual(self.rows()['work']['artifacts']['images'], 1)

    def test_posix_paths_keep_original_case_and_literal_backslashes(self):
        posix = SimpleNamespace(path=posixpath, sep='/', altsep=None, name='posix', fspath=os.fspath)
        with patch('ai_workspace.os', posix):
            self.inv = WorkspaceInventory(['/AI'], NOW, scan_roots=['/AI', '/Library'])
            self.assertIsNone(self.inv.directory('/ai/work'))
            self.add('/AI/Shot\\02/work/frames', 'capture.png')
            self.add('/Library/Application Support/Cursor/User', 'settings.json')
            self.assertEqual(self.rows()['work']['path'], '/AI/Shot\\02/work')
            self.assertEqual(self.rows()['settings']['decision'], 'keep')

    def test_nested_tool_cache_in_repository_metadata_is_not_a_candidate(self):
        self.add(PROJECT/'work/test/.git/refs/.codex/tmp', 'old.tmp')
        self.add(PROJECT/'work/test/.git/refs/.codex', 'old.log')
        self.assertEqual(self.rows()['temp']['decision'], 'keep')
        self.assertEqual(self.rows()['logs']['decision'], 'keep')

    def test_issue_before_or_after_enumeration_prevents_false_certainty(self):
        root = ROOT/'.codex'
        self.inv.issue(root/'log/unreadable-file')
        self.add(root/'log', 'sample.log')
        self.add(PROJECT/'work', 'test.tmp')
        self.inv.issue(PROJECT/'work/incomplete/secret-file')
        self.inv.issue(root/'sessions')
        self.add(PROJECT/'outputs', 'done.mp4')
        rows = self.rows()
        self.assertTrue(rows['logs']['partial'])
        self.assertTrue(rows['work']['partial'])
        self.assertTrue(rows['sessions']['partial'])
        self.assertEqual(rows['sessions']['files'], 0)
        self.assertEqual(rows['work']['decision'], 'inspect')
        self.assertEqual(rows['logs']['decision'], 'inspect')
        self.assertFalse(rows['outputs']['partial'])
        self.assertTrue(self.inv.result()['totals']['partial'])
        self.assertNotIn('secret-file', json.dumps(rows))

    def test_issue_on_a_direct_file_does_not_persist_the_failed_name(self):
        self.add(ROOT/'.codex', 'known.log')
        self.inv.issue(ROOT/'.codex/secret-in-log.log')
        self.inv.issue(PROJECT.parent/'secret-in-workspace')
        self.inv.issue(ROOT/'.cache/codex-runtimes/secret-in-runtime')
        self.assertNotIn('secret-in-', json.dumps(self.inv.result()))
        self.assertTrue(self.rows()['logs']['partial'])
        self.assertEqual(self.rows()['logs']['decision'], 'inspect')

    def test_custom_state_coverage_gap_applies_to_split_buckets(self):
        state = ROOT/'AI settings'
        self.inv = WorkspaceInventory(now=NOW, codex_home=state)
        self.inv.issue(state)
        self.add(state, 'known.log')
        self.add(state, 'backup.sqlite.bak-1202')
        self.assertTrue(self.rows()['logs']['partial'])
        self.assertTrue(self.rows()['backup']['partial'])
        self.assertEqual(self.rows()['backup']['decision'], 'inspect')

    def test_shared_bytes_never_enter_totals_and_limits_only_affect_visible_rows(self):
        self.add(PROJECT/'work', 'x.tmp', 100, shared=True)
        self.add(PROJECT/'work', 'y.tmp', 10)
        self.add(PROJECT/'outputs', 'z.txt', 80)
        self.add(ROOT/'.codex/log', 'run.log', 12)
        self.assertNotEqual(self.rows()['work']['decision'], 'review')
        small = self.inv.result(limit=1)
        self.assertEqual(small['items'][0]['size_bytes'], 80)
        self.assertEqual(small['omitted'], 2)
        self.assertEqual(small['totals']['size_bytes'], 102)
        self.assertEqual(small['totals']['shared_bytes'], 100)
        self.assertEqual(small['totals']['files'], 4)
        self.assertEqual(small['totals'], self.inv.result(limit=0)['totals'])
        self.assertEqual(self.inv.result(), self.inv.result())

    def test_inventory_walk_integrates_without_a_second_pass(self):
        from inventory import collect_inventory
        from scan_windows_full import display_path
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            tree = base/'tree'
            work = tree/'Documents/Codex/2026-09-01/demo/work'
            sessions = tree/'.codex/sessions'
            work.mkdir(parents=True)
            sessions.mkdir(parents=True)
            sample = work/'small.tmp'
            sample.write_bytes(b'abcdef')
            os.utime(sample, (NOW - 50 * DAY,) * 2)
            (sessions/'conversation.jsonl').write_bytes(b'xyz')
            (tree/'personal.txt').write_bytes(b'other')
            actual = os.scandir
            visits = []

            def guarded(path):
                target = Path(display_path(os.fspath(path)))
                self.assertTrue(target == tree or tree in target.parents)
                visits.append(target)
                return actual(path)

            workspace = WorkspaceInventory(scan_roots=[tree], now=NOW)
            with patch('scan_windows_full.os.scandir', side_effect=guarded):
                result = collect_inventory([str(tree)], {}, base/'index.gz', base/'history',
                                           workspace=workspace)
            self.assertEqual(len(visits), len(set(visits)))
            self.assertEqual(result['measurements']['independent_bytes'], 14)
            self.assertEqual(result['workspaces']['totals']['size_bytes'], 9)
            self.assertEqual(result['workspaces']['items'][0]['decision'], 'review')
            self.assertNotIn('conversation.jsonl', json.dumps(result['workspaces']))
            self.assertEqual(sample.stat().st_mtime, NOW - 50 * DAY)


if __name__ == '__main__':
    unittest.main()
