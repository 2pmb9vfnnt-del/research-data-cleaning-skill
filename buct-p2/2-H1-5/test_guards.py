"""Synthetic regression checks for cohort_guard and stats_guard v6.

These tests use hand-constructed data only; they are not derived from the
platform cases. Run with: python -m unittest -v test_guards.py
"""
import sys
import unittest
from math import sqrt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cohort_guard import effective, paired
from stats_guard import (
    adjust_p, describe, hedges_g, mean_ci, outlier_flags, paired_t,
    t_critical, welch,
)


class TestDescribe(unittest.TestCase):
    def test_missing_and_quantiles(self):
        d = describe([1, 2, None, 4])
        self.assertEqual(d['total'], 4)
        self.assertEqual(d['n'], 3)
        self.assertEqual(d['missing'], 1)
        self.assertAlmostEqual(d['mean'], 7 / 3)
        self.assertAlmostEqual(d['median'], 2.0)
        self.assertAlmostEqual(d['q1'], 1.5)
        self.assertAlmostEqual(d['q3'], 3.0)
        self.assertAlmostEqual(d['sd'], sqrt(7 / 3))

    def test_skewness_kurtosis_and_degenerate(self):
        d = describe([1, 1, 1, 2])
        self.assertAlmostEqual(d['skewness'], 2.0, places=12)
        self.assertAlmostEqual(d['kurtosis'], 4.0, places=12)
        self.assertIsNone(describe([1, 2])['skewness'])
        self.assertIsNone(describe([5, 5, 5])['skewness'])
        self.assertIsNone(describe([1, 2, 3])['kurtosis'])
        self.assertIsNone(describe([5, 5, 5, 5])['kurtosis'])
        empty = describe([None, None])
        self.assertEqual(empty['n'], 0)
        self.assertIsNone(empty['mean'])
        self.assertIsNone(empty['skewness'])
        self.assertIsNone(empty['kurtosis'])

    def test_extreme_values(self):
        d = describe([1e308, 1e308])
        self.assertEqual(d['mean'], 1e308)
        self.assertEqual(d['sd'], 0.0)
        with self.assertRaises(ValueError):
            describe([1e308, -1e308])


class TestInference(unittest.TestCase):
    def test_welch_known(self):
        w = welch([4, 5, 6], [1, 2, 3])
        self.assertAlmostEqual(w['estimate'], 3.0)
        self.assertAlmostEqual(w['df'], 4.0)
        self.assertAlmostEqual(w['se'], sqrt(2 / 3))
        self.assertAlmostEqual(w['t'], 3.6742346, places=6)
        self.assertAlmostEqual(w['p'], 0.0213, places=4)
        self.assertAlmostEqual(w['ci_low'], 0.733, places=3)
        self.assertAlmostEqual(w['ci_high'], 5.267, places=3)
        self.assertFalse(w['p_underflow'])
        self.assertEqual(w['p_method'], 'student_t')

    def test_mean_ci_and_zero_variance(self):
        m = mean_ci([4, 5, 6])
        self.assertAlmostEqual(m['mean'], 5.0)
        self.assertAlmostEqual(m['ci_low'], 2.516, places=2)
        self.assertAlmostEqual(m['ci_high'], 7.484, places=2)
        with self.assertRaises(ValueError):
            mean_ci([5, 5, 5])

    def test_paired_t_and_missing(self):
        p = paired_t([1, 2, 3], [2, 4, 6])
        self.assertEqual(p['direction'], 'second-first')
        self.assertAlmostEqual(p['estimate'], 2.0)
        self.assertAlmostEqual(p['dz'], 2.0)
        self.assertEqual(p['n_pairs'], 3)
        self.assertEqual(p['df'], 2)
        self.assertLess(p['dz_ci_low'], p['dz'])
        self.assertLess(p['dz'], p['dz_ci_high'])
        p2 = paired_t([1, None, 3], [2, 4, 6])
        self.assertEqual(p2['n_pairs'], 2)
        self.assertEqual(p2['dropped'], 1)
        with self.assertRaises(ValueError):
            paired_t([1, 2], [2, 4, 6])
        with self.assertRaises(ValueError):
            paired_t([1, 2, 3], [2, 3, 4])

    def test_paired_rejects_invalid_partner_of_missing(self):
        with self.assertRaises(ValueError):
            paired_t([None, 1, 2], ['bad', 2, 3])
        with self.assertRaises(ValueError):
            paired_t(['bad', 1, 2], [None, 2, 3])
        with self.assertRaises(ValueError):
            paired_t([None, 1, 2], [float('inf'), 2, 3])

    def test_paired_dz_ci_t_zero_known(self):
        p = paired_t([0, 2], [-1, 3])
        self.assertAlmostEqual(p['estimate'], 0.0)
        self.assertAlmostEqual(p['dz'], 0.0)
        z = t_critical(0.95, float('inf'))
        self.assertAlmostEqual(p['dz_ci_low'], -z / sqrt(2), places=6)
        self.assertAlmostEqual(p['dz_ci_high'], z / sqrt(2), places=6)
        self.assertLess(p['dz_ci_low'], p['dz_ci_high'])

    def test_paired_dz_ci_sign_symmetry(self):
        p = paired_t([0, 0, 0, 0], [1, 2, 3, 4])
        q = paired_t([1, 2, 3, 4], [0, 0, 0, 0])
        self.assertGreater(p['dz_ci_low'], 0.0)
        self.assertLess(p['dz'], p['dz_ci_high'])
        self.assertAlmostEqual(p['dz_ci_low'], -q['dz_ci_high'], places=9)
        self.assertAlmostEqual(p['dz_ci_high'], -q['dz_ci_low'], places=9)

    def test_p_underflow_and_large_df(self):
        w = welch([0.0, 1e-154], [1.0, 1.0])
        self.assertEqual(w['p'], 0.0)
        self.assertTrue(w['p_underflow'])
        self.assertAlmostEqual(
            t_critical(0.95, float('inf')), 1.9599639845, places=6)
        self.assertAlmostEqual(
            t_critical(0.95, 1e20), 1.9599639845, places=6)
        with self.assertRaises(ValueError):
            welch([1e308, -1e308], [1, 2])

    def test_hedges_g_reproducible(self):
        h1 = hedges_g([4, 5, 6], [1, 2, 3], B=500, seed=42)
        h2 = hedges_g([4, 5, 6], [1, 2, 3], B=500, seed=42)
        self.assertEqual(h1, h2)
        self.assertAlmostEqual(h1['estimate'], 2.3937, places=4)
        self.assertLess(h1['ci_low'], h1['ci_high'])
        self.assertLessEqual(h1['failed'], 25)
        with self.assertRaises(ValueError):
            hedges_g([4, 5, 6], [1, 2, 3], B=499)

    def test_adjust_p(self):
        p = [0.01, 0.04, 0.03]
        for got, expected in zip(adjust_p(p, 'holm'), [0.03, 0.06, 0.06]):
            self.assertAlmostEqual(got, expected)
        for got, expected in zip(adjust_p(p, 'bh'), [0.03, 0.04, 0.04]):
            self.assertAlmostEqual(got, expected)
        with self.assertRaises(ValueError):
            adjust_p([0.1, 1.2])

    def test_outlier_flags(self):
        r = outlier_flags([1, 2, 3, 4, 100])
        self.assertEqual(r['flags'], [False, False, False, False, True])
        self.assertAlmostEqual(r['lower'], -1.0)
        self.assertAlmostEqual(r['upper'], 7.0)
        with self.assertRaises(ValueError):
            outlier_flags([1, 2, 3])
        with self.assertRaises(ValueError):
            outlier_flags([1, 1, 1, 1])
        with self.assertRaises(ValueError):
            outlier_flags([-1e308, -1e308, 1e308, 1e308])


class TestCohort(unittest.TestCase):
    def test_effective_receipt_excluded_and_lineage(self):
        rows = [
            {'obs': '01', 'lot': 'A', 'y': 4},
            {'obs': '02', 'lot': 'A', 'y': 4},
            {'obs': '03', 'lot': 'B', 'y': 7},
        ]
        amend = [
            {'obs': '01', 'lot': 'B', 'y': 7},
            {'obs': '03', 'lot': 'C', 'y': 8},
        ]
        eff, audit = effective(
            rows, amend, identity=('obs',), evidence='synthetic dictionary',
            group='lot', receipts=[(0, ('01',), 'receipt#1')],
            excluded=[(1, ('03',), 'void#2')], duplicates=[])
        self.assertEqual([r['lot'] for r in eff], ['B', 'A', 'B'])
        self.assertEqual(audit['groups'], [('B', 2), ('A', 1)])
        self.assertEqual(audit['lineage'][0]['amendment'], 0)
        self.assertIsNone(audit['lineage'][2]['amendment'])

    def test_effective_duplicates(self):
        rows = [
            {'obs': '01', 'lot': 'A', 'y': 4},
            {'obs': '01', 'lot': 'A', 'y': 4},
            {'obs': '02', 'lot': 'B', 'y': 7},
        ]
        eff, audit = effective(
            rows, [], identity=('obs',), evidence='synthetic dictionary',
            group='lot', receipts=[], excluded=[], duplicates=[(1, 0, 'dup#1')])
        self.assertEqual([r['obs'] for r in eff], ['01', '02'])
        self.assertEqual(audit['groups'], [('A', 1), ('B', 1)])

    def test_effective_rejects_conflicts(self):
        rows = [{'obs': '01', 'lot': 'A', 'y': 4}]
        amend = [{'obs': '01', 'lot': 'B', 'y': 5}]
        with self.assertRaises(ValueError):
            effective(
                rows, amend, identity=('obs',), evidence='d', group='lot',
                receipts=[(0, ('01',), 'r')],
                excluded=[(0, ('01',), 'x')], duplicates=[])
        with self.assertRaises(ValueError):
            effective(
                rows, amend, identity=('obs',), evidence='d', group='lot',
                receipts=[], excluded=[], duplicates=[])

    def test_paired_complete_incomplete_and_date_ids(self):
        rows = [
            {'id': '2024-01-01', 'arm': 'pre', 'y': 1},
            {'id': '2024-01-01', 'arm': 'post', 'y': 3},
            {'id': '2024-01-02', 'arm': 'pre', 'y': None},
            {'id': '2024-01-02', 'arm': 'post', 'y': 4},
        ]
        complete, incomplete = paired(
            rows, pair='id', arm='arm', levels=('pre', 'post'), value='y')
        self.assertEqual(complete, [('2024-01-01', 1, 3, 2)])
        self.assertEqual(incomplete, [('2024-01-02', [('pre', 'null')])])
        with self.assertRaises(ValueError):
            paired(
                rows + [{'id': '2024-01-01', 'arm': 'pre', 'y': 2}],
                pair='id', arm='arm', levels=('pre', 'post'), value='y')


if __name__ == '__main__':
    unittest.main()
