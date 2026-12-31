"""Pre-order streaming comparison. No filesystem or personal inputs."""
import os
import unittest
from pathlib import PurePath

from changes import summarize, system_changes, workspace_changes
from inventory import Row, path_key

ROOT = PurePath('Q:/fixture' if os.name == 'nt' else '/fixture')


def rows(values):
    result = []
    for name, value in values.items():
        props = value if isinstance(value, dict) else dict(size=value)
        result.append(Row(str(ROOT / name), props.get('size', 0), 1, props.get('shared', 0),
                          props.get('partial', False), props.get('incomplete', False),
                          props.get('blocked', [])))
    return iter(sorted(result, key=lambda r: path_key(r.path)))


def diff(before, after, **kwargs):
    return summarize([str(ROOT)], rows(after), rows(before) if before is not None else None,
                     elapsed=2 * 86400, **kwargs)


class DiffTests(unittest.TestCase):
    def test_first_scan_reports_occupancy_but_never_growth(self):
        top, report = diff(None, {'': 30, 'small': 15, 'small/child': 100})
        self.assertEqual([t['size_bytes'] for t in top], [115, 30])
        self.assertTrue(top[1]['direct'])
        self.assertIsNone(report['net_bytes'])
        self.assertFalse(report['growth'])
        self.assertEqual(report['status'], 'first_scan')

    def test_rollup_locates_nested_delta_and_does_not_double_count(self):
        before = {'': 9, 'app': 30, 'app/cache': 15, 'app/data': 10, 'gone': 20}
        after = {'': 9, 'app': 40, 'app/cache': 65, 'app/data': 0, 'new': 11}
        top, r = diff(before, after)
        self.assertEqual(r['growth_bytes'], 71)
        self.assertEqual(r['decrease_bytes'], 30)
        self.assertEqual(r['net_bytes'], 41)
        self.assertEqual([t['change_bytes'] for t in r['growth']], [50, 11, 10])
        self.assertEqual(r['growth'][0]['per_day_bytes'], 25)
        self.assertEqual(r['growth'][1]['kind'], 'new')
        self.assertEqual(r['decrease'][0]['kind'], 'gone')
        self.assertEqual(r['branches'][0]['change_bytes'], 50)
        self.assertEqual(r['branches'][0]['driver'], str(ROOT / 'app/cache'))
        self.assertEqual(sum(t['size_bytes'] for t in top), 125)

    def test_lost_directory_listing_never_means_reclaimed(self):
        before = {'': 0, 'private': 470, 'private/hidden': 210, 'other': 42}
        after = {'': 0, 'private': dict(incomplete=True), 'other': 49}
        for old, new, expected in [(before, after, 7), (after, before, -7)]:
            top, r = diff(old, new)
            self.assertEqual(r['status'], 'partial')
            self.assertIsNone(r['net_bytes'])
            self.assertEqual(r['known_delta_bytes'], expected)
            self.assertEqual(r['uncertain_count'], 2)
            self.assertEqual(len(r['growth']) + len(r['decrease']), 1)

    def test_file_stat_failure_and_link_replacement_only_exclude_affected_locations(self):
        before = {'': 20, 'old': 91, 'old/nested': 42, 'ok': 5}
        after = {'': dict(partial=True, blocked=['old']), 'ok': 13}
        _, r = diff(before, after)
        self.assertEqual(r['known_delta_bytes'], 8)
        self.assertEqual(r['decrease_bytes'], 0)
        self.assertIsNone(r['net_bytes'])
        after['']['partial'] = False
        _, r = diff(before, after)
        self.assertEqual(r['decrease_bytes'], 0)

    def test_hard_link_losing_an_alias_does_not_create_fictitious_growth(self):
        before = {'': 0, 'a': dict(shared=60), 'b': dict(shared=60)}
        after = {'': 0, 'a': 60, 'b': 0}
        _, r = diff(before, after)
        self.assertFalse(r['growth'])
        self.assertEqual(r['status'], 'partial')

    def test_top_n_does_not_drop_small_changes_from_known_total(self):
        before = {'': 1}
        after = {'': 1, **{str(i): i+1 for i in range(200)}}
        _, r = diff(before, after, limit=4)
        self.assertEqual(r['growth_bytes'], 20100)
        self.assertEqual([x['change_bytes'] for x in r['growth']], [200, 199, 198, 197])
        self.assertEqual(r['growth_count'], 200)

    def test_workspace_deltas_use_full_role_identity_and_never_impute_unlisted_zero(self):
        def item(category, size, **flags):
            return dict(path=str(ROOT), tool='Codex', category=category, size_bytes=size, **flags)
        before = dict(items=[item('db', 20), item('log', 30), item('cache', 20, partial=True)])
        now = dict(items=[item('log', 45), item('db', 10), item('cache', 40), item('tmp', 11)])
        workspace_changes(now, before)
        self.assertEqual([x['change_bytes'] for x in now['items']], [15, -10, None, None])

    def test_focus_preserves_unreadable_ancestor_and_absent_directory_is_not_zero(self):
        old = {'': 0, 'top': 0, 'top/locked': 90, 'other': 20}
        now = {'': 0, 'top': dict(incomplete=True), 'other': 10}
        _, r = diff(old, now, focus=str(ROOT/'top/locked'))
        self.assertIsNone(r['net_bytes'])
        self.assertFalse(r['decrease'])
        with self.assertRaises(ValueError):
            diff(old, now, focus=str(ROOT/'never-scanned'))

    def test_known_system_items_only_comparable_on_the_same_device(self):
        def probe(size, device=55, partial=False):
            return dict(devices={'D:': device}, items=[
                dict(id='pagefile', name='系统分页', partial=partial, present=True,
                     by_drive=[dict(path=r'D:\pagefile.sys', size_bytes=size)]),
                dict(id='wsl_vhdx', name='WSL', present=True,
                     disks=[dict(path=r'D:\WSL\disk.vhdx',size_bytes=12)])])
        [growth] = system_changes(probe(120), probe(75))
        self.assertEqual(growth['change_bytes'], 45)
        self.assertEqual(growth['path'], r'D:\pagefile.sys')
        for before in (None, probe(75, device=999), probe(75, partial=True)):
            self.assertEqual(system_changes(probe(120), before), [])


if __name__ == '__main__':
    unittest.main()
