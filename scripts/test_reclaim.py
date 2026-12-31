"""A what-if estimate never creates a deletion target."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from inventory import collect_inventory
from reclaim import Estimates, allocated_bytes


class EstimateTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.base = Path(t.name).resolve()
        self.root = self.base / 'test'
        self.cache = self.root / 'cache'
        self.cache.mkdir(parents=True)
        self.first = self.cache / '旧 & .tmp'
        self.second = self.root / 'other'
        self.first.write_bytes(b'x' * 8231)
        self.second.write_bytes(b'123456789')

    def measure(self, *paths):
        estimates = Estimates(paths, [self.root], self.base / 'history')
        collect_inventory([str(self.root)], {}, self.base / 'inventory.gz', self.base / 'history',
                          estimates=estimates)
        return estimates.result()

    def test_native_allocation_query_never_changes_source(self):
        before = self.first.stat()
        allocated = allocated_bytes(str(self.first), before)
        self.assertGreaterEqual(allocated, 0)
        self.assertEqual(self.first.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.first.read_bytes(), b'x' * 8231)

    def test_only_explicitly_named_files_or_subtrees(self):
        with patch('reclaim.allocated_bytes', return_value=12288) as measure:
            result = self.measure(self.cache)
        measure.assert_called_once()
        self.assertEqual(result['estimated_bytes'], 12288)
        self.assertEqual(result['items'][0]['size_bytes'], 8231)
        self.assertNotIn('trash_paths', str(result))

    def test_mixed_failure_retains_known_subtotal_not_a_total(self):
        with patch('reclaim.allocated_bytes', side_effect=[8192, PermissionError()]):
            r = self.measure(self.second, self.cache)
        self.assertEqual(r['known_bytes'], 8192)
        self.assertIsNone(r['estimated_bytes'])
        self.assertEqual(r['unknown_count'], 1)

    def test_hard_link_never_grants_release_credit(self):
        os.link(self.first, self.root / 'copy')
        result = self.measure(self.first)
        self.assertIsNone(result['estimated_bytes'])
        self.assertTrue(result['items'][0]['reason'])

    def test_missing_is_not_zero_and_unknown_is_not_estimated(self):
        self.assertIsNone(self.measure(self.root / 'missing')['estimated_bytes'])

    def test_never_accept_an_external_or_double_counted_estimate(self):
        for targets in [(self.cache, self.first), (self.base,), (self.first, self.first)]:
            with self.assertRaises(ValueError):
                Estimates(targets, [self.root], self.base / 'history')


if __name__ == '__main__':
    unittest.main()
