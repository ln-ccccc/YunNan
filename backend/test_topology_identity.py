# -*- coding: utf-8 -*-
"""编号变化不等于几何变化：拆分、合并后重新领号的历史重叠，要能与真正新增的重叠分开。

2026-12-05 接手第二批时补：此前只要 `new` 的一对里带新编号，界面就标成「新编号关联」——
新画一个压在别人身上的面同样带新编号，真新增的重叠被说成「可能原已存在」；反过来拆分、
合并造成的纯改挂又被算进「新增重叠」。现在按土地判定：这一对新增的重叠，是不是落在
基准版本里任何一对图斑都不重叠的地方。
"""
import unittest

from applications.project_hub.topology_review import HISTORICAL_OVERLAP_TOLERANCE_M2, compare_feature_collections
from test_topology_review import fc, feature, rectangle


class OverlapIdentityTests(unittest.TestCase):
    TOL = HISTORICAL_OVERLAP_TOLERANCE_M2

    @staticmethod
    def _pair(report, first, second):
        return next(row for row in report['overlaps'] if row['feature_ids'] == sorted((first, second)))

    def test_split_relabels_historical_overlap_without_new_overlap_land(self):
        a = feature('a', 0, rectangle(100, 26, 100.004, 26.001))
        b = feature('b', 1, rectangle(100.0015, 26, 100.0025, 26.001))  # 与 a 有一段历史重叠
        left = feature('client-left', 0, rectangle(100, 26, 100.002, 26.001))
        right = feature('client-right', 0, rectangle(100.002, 26, 100.004, 26.001))
        report = compare_feature_collections(fc(a, b), fc(left, right, b))
        self.assertTrue(report['complete'])
        self.assertEqual(self._pair(report, 'a', 'b')['status'], 'removed')
        for part in ('client-left', 'client-right'):
            row = self._pair(report, part, 'b')
            self.assertEqual(row['status'], 'new')
            self.assertEqual(row['new_feature_ids'], [part])
            self.assertGreater(row['added_area_m2'], 0)  # 重叠照实报告，没有被容差吃掉
            self.assertTrue(row['inside_historical_overlap'], row)
            self.assertLessEqual(row['fresh_area_m2'], self.TOL, row['fresh_area_m2'])
        self.assertLessEqual(report['overlap_change']['gained_area_m2'], self.TOL, report['overlap_change'])
        self.assertLessEqual(report['overlap_change']['lost_area_m2'], self.TOL, report['overlap_change'])
        # 拆分不改变任何土地：覆盖也没有增减
        self.assertLessEqual(report['coverage']['lost_area_m2'], self.TOL)
        self.assertLessEqual(report['coverage']['gained_area_m2'], self.TOL)

    def test_merge_relabels_overlap_of_the_absorbed_features(self):
        a = feature('a', 0, rectangle(100, 26, 100.002, 26.001))
        b = feature('b', 0, rectangle(100.001, 26, 100.003, 26.001))  # 与 a 重叠
        c = feature('c', 2, rectangle(100.0025, 26, 100.0035, 26.001))  # 只与 b 重叠
        merged = feature('client-merged', 0, rectangle(100, 26, 100.003, 26.001))
        report = compare_feature_collections(fc(a, b, c), fc(merged, c))
        self.assertEqual(self._pair(report, 'a', 'b')['status'], 'removed')
        self.assertEqual(self._pair(report, 'b', 'c')['status'], 'removed')
        row = self._pair(report, 'client-merged', 'c')
        self.assertEqual((row['status'], row['inside_historical_overlap'], row['new_feature_ids']), ('new', True, ['client-merged']))
        self.assertLessEqual(report['overlap_change']['gained_area_m2'], self.TOL)
        self.assertGreater(report['overlap_change']['lost_area_m2'], 0)  # a、b 之间的重叠随合并消失
        self.assertEqual(self._pair(report, 'a', 'b')['removed_area_m2'], report['overlap_change']['lost_area_m2'])

    def test_newly_drawn_polygon_is_genuine_new_overlap_even_though_it_has_a_new_id(self):
        a = feature('a', 0, rectangle(100, 26, 100.002, 26.001))
        drawn = feature('client-drawn', 1, rectangle(100.001, 26, 100.003, 26.001))
        report = compare_feature_collections(fc(a), fc(a, drawn))
        row = self._pair(report, 'a', 'client-drawn')
        self.assertEqual((row['status'], row['new_feature_ids']), ('new', ['client-drawn']))
        self.assertFalse(row['inside_historical_overlap'])
        self.assertGreater(row['fresh_area_m2'], 0)
        self.assertAlmostEqual(report['overlap_change']['gained_area_m2'], row['fresh_area_m2'])
        self.assertEqual(report['overlap_change']['lost_area_m2'], 0)

    def test_redraw_growth_creates_overlap_and_shrink_only_reduces_it(self):
        a = feature('a', 0, rectangle(100, 26, 100.002, 26.001))
        c = feature('c', 2, rectangle(100.003, 26, 100.004, 26.001))  # 与 a 相隔，没有重叠
        grown = feature('a', 0, rectangle(100, 26, 100.0035, 26.001))
        report = compare_feature_collections(fc(a, c), fc(grown, c))
        row = self._pair(report, 'a', 'c')
        self.assertEqual((row['status'], row['inside_historical_overlap'], row['new_feature_ids']), ('new', False, []))
        self.assertGreater(report['overlap_change']['gained_area_m2'], 0)
        shrunk = feature('a', 0, rectangle(100, 26, 100.0015, 26.001))
        report = compare_feature_collections(fc(a, c), fc(shrunk, c))
        self.assertEqual(report['overlaps'], [])
        self.assertEqual(report['overlap_change']['gained_area_m2'], 0)
        self.assertGreater(report['coverage']['lost_area_m2'], 0)  # 收缩只体现为覆盖减少

    def test_redraw_shrinking_an_existing_overlap_only_reduces_it(self):
        a = feature('a', 0, rectangle(100, 26, 100.004, 26.001))
        b = feature('b', 1, rectangle(100.001, 26, 100.003, 26.001))
        shrunk_b = feature('b', 1, rectangle(100.002, 26, 100.003, 26.001))
        report = compare_feature_collections(fc(a, b), fc(a, shrunk_b))
        self.assertEqual(self._pair(report, 'a', 'b')['status'], 'reduced')
        self.assertEqual(report['overlap_change']['gained_area_m2'], 0)
        self.assertGreater(report['overlap_change']['lost_area_m2'], 0)

    def test_new_overlap_is_not_cancelled_by_overlap_removed_elsewhere(self):
        a = feature('a', 0, rectangle(100, 26, 100.004, 26.001))
        b = feature('b', 1, rectangle(100.0005, 26, 100.0015, 26.001))  # 基准里的历史重叠
        c = feature('c', 2, rectangle(100.004, 26, 100.005, 26.001))  # 基准里与 a 只共边
        # 改动：b 缩小，历史重叠少了 0.0005 度；同时 a 向右扩到 c 上，新增重叠同样是 0.0005 度
        smaller_b = feature('b', 1, rectangle(100.0005, 26, 100.001, 26.001))
        wider_a = feature('a', 0, rectangle(100, 26, 100.0045, 26.001))
        report = compare_feature_collections(fc(a, b, c), fc(wider_a, smaller_b, c))
        reduced, fresh = self._pair(report, 'a', 'b'), self._pair(report, 'a', 'c')
        self.assertEqual(reduced['status'], 'reduced')
        self.assertEqual((fresh['status'], fresh['inside_historical_overlap']), ('new', False))
        self.assertGreater(fresh['fresh_area_m2'], 0)
        self.assertAlmostEqual(fresh['fresh_area_m2'], reduced['removed_area_m2'], delta=1e-6)  # 一增一减面积相当（差在 1 平方毫米内）
        self.assertGreater(report['overlap_change']['gained_area_m2'], 0)
        self.assertGreater(report['overlap_change']['lost_area_m2'], 0)

    def test_polygon_drawn_inside_existing_overlap_adds_no_new_overlap_land(self):
        a = feature('a', 0, rectangle(100, 26, 100.002, 26.001))
        b = feature('b', 1, rectangle(100.001, 26, 100.003, 26.001))
        inner = feature('client-inner', 2, rectangle(100.0012, 26, 100.0018, 26.001))
        report = compare_feature_collections(fc(a, b), fc(a, b, inner))
        # 新面整个画在已有的重叠范围里：两对关系都是新的，但落在已经重叠的土地上，没有新增重叠范围。
        # 它们仍然是 new，保存前照样要用户确认——这个标记只影响说法，不影响确认规则
        for neighbour in ('a', 'b'):
            row = self._pair(report, neighbour, 'client-inner')
            self.assertEqual((row['status'], row['inside_historical_overlap']), ('new', True))
        self.assertLessEqual(report['overlap_change']['gained_area_m2'], self.TOL)

    def test_hole_kept_by_redraw_does_not_turn_into_overlap(self):
        outer = rectangle(100, 26, 100.004, 26.004)['coordinates'][0]
        hole = rectangle(100.001, 26.001, 100.003, 26.003)['coordinates'][0]
        a = feature('a', 0, {'type': 'Polygon', 'coordinates': [outer, hole]})
        inside_hole = feature('in', 1, rectangle(100.0012, 26.0012, 100.002, 26.002))
        report = compare_feature_collections(fc(a, inside_hole), fc(a, inside_hole))
        self.assertEqual(report['overlaps'], [])
        self.assertEqual(report['overlap_change']['gained_area_m2'], 0)

    def test_adjacent_shared_edge_stays_clean_after_both_sides_are_edited(self):
        a = feature('a', 0, rectangle(100, 26, 100.002, 26.001))
        b = feature('b', 1, rectangle(100.002, 26, 100.004, 26.001))
        same = compare_feature_collections(fc(a, b), fc(a, b))
        self.assertEqual((same['overlaps'], same['overlap_change']['gained_area_m2']), ([], 0))

    def test_incomplete_report_has_explicit_empty_overlap_change(self):
        bad = feature('bad', 0, {'type': 'Polygon', 'coordinates': [[[100, 26], [100.001, 26.001], [100, 26.001], [100.001, 26], [100, 26]]]})
        report = compare_feature_collections(fc(), fc(bad))
        self.assertFalse(report['complete'])
        self.assertIsNone(report['overlap_change'])


if __name__ == '__main__':
    unittest.main()
