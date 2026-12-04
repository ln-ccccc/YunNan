# -*- coding: utf-8 -*-
"""基准与编辑快照的几何风险：不更改或假设填满已有空白。"""
import math
import copy
import time
import unittest

from applications.project_hub.topology_review import compare_feature_collections


def rectangle(x0, y0, x1, y1):
    return {"type": "Polygon", "coordinates": [[[x0,y0],[x1,y0],[x1,y1],[x0,y1],[x0,y0]]]}


def feature(fid, cls, geometry):
    return {"type":"Feature", "properties":{"feature_id":fid, "class_code":cls}, "geometry":geometry}


def fc(*items):
    return {"type":"FeatureCollection", "features":list(items)}


class TopologyReviewTests(unittest.TestCase):
    def setUp(self):
        self.a = feature('a', 0, rectangle(100, 26, 100.001, 26.001))

    def test_disjoint_common_edge_and_point_are_not_area_overlap(self):
        for geom in (rectangle(100.002,26,100.003,26.001), rectangle(100.001,26,100.002,26.001), rectangle(100.001,26.001,100.002,26.002)):
            with self.subTest(geometry=geom):
                result = compare_feature_collections(fc(self.a), fc(self.a,feature('b',1,geom)))
                self.assertEqual(result['overlaps'], [])

    def test_same_different_class_containment_and_tiny_positive_overlap(self):
        for cls in (0,1):
            b = feature('b',cls,rectangle(100.0002,26.0002,100.0003,26.0003))
            result = compare_feature_collections(fc(self.a), fc(self.a,b))
            row = result['overlaps'][0]
            self.assertEqual(row['feature_ids'], ['a','b'])
            self.assertEqual(row['relation'], 'same_class' if cls == 0 else 'different_class')
            self.assertEqual(row['status'], 'new')
            self.assertGreater(row['added_area_m2'],0)
        tiny = feature('tiny',1,rectangle(100.00099999,26,100.002,26.001))
        self.assertGreater(compare_feature_collections(fc(self.a),fc(self.a,tiny))['overlaps'][0]['added_area_m2'],0)

    def test_hole_and_multipolygon(self):
        outer=rectangle(100,26,100.004,26.004)['coordinates'][0]
        hole=rectangle(100.001,26.001,100.003,26.003)['coordinates'][0]
        donut=feature('donut',0,{'type':'Polygon','coordinates':[outer,hole]})
        in_hole=feature('inside',1,rectangle(100.0012,26.0012,100.002,26.002))
        multi=feature('multi',2,{'type':'MultiPolygon','coordinates':[[rectangle(100.01,26,100.011,26.001)['coordinates'][0]],[rectangle(100.02,26,100.021,26.001)['coordinates'][0]]]})
        self.assertEqual(compare_feature_collections(fc(),fc(donut,in_hole,multi))['overlaps'],[])

    def test_existing_reduced_increased_and_moved_equal_area(self):
        old_b=feature('b',1,rectangle(100.0005,26,100.0015,26.001))
        base=fc(self.a,old_b)
        same=compare_feature_collections(base,base)['overlaps'][0]
        self.assertEqual(same['status'],'unchanged')
        smaller=feature('b',1,rectangle(100.00075,26,100.0015,26.001))
        self.assertEqual(compare_feature_collections(base,fc(self.a,smaller))['overlaps'][0]['status'],'reduced')
        larger=feature('b',1,rectangle(100.00025,26,100.0015,26.001))
        self.assertEqual(compare_feature_collections(base,fc(self.a,larger))['overlaps'][0]['status'],'increased')
        # 新旧总面积相等，但覆盖的位置不同，不得互相抵消。
        a=feature('a',0,rectangle(100,26,100.004,26.001))
        before=feature('b',1,rectangle(100,26,100.001,26.001))
        after=feature('b',1,rectangle(100.003,26,100.004,26.001))
        row=compare_feature_collections(fc(a,before),fc(a,after))['overlaps'][0]
        self.assertEqual(row['status'],'changed')
        self.assertGreater(row['added_area_m2'],0)
        self.assertGreater(row['removed_area_m2'],0)

    def test_delete_coverage_loss_and_preexisting_gaps(self):
        separate=feature('b',1,rectangle(100.003,26,100.004,26.001))
        base=fc(self.a,separate)
        unchanged=compare_feature_collections(base,base)
        self.assertEqual(unchanged['coverage']['lost_area_m2'],0)
        changed=compare_feature_collections(base,fc(self.a))
        self.assertGreater(changed['coverage']['lost_area_m2'],0)
        self.assertEqual(changed['coverage']['gained_area_m2'],0)
        self.assertEqual(changed['coverage']['lost_feature_ids'], ['b'])

    def test_invalid_geometry_and_outside_roi_are_reported_without_partial_results(self):
        bad = feature('bad', 0, {'type':'Polygon', 'coordinates':[[[100,26],[100.001,26.001],[100,26.001],[100.001,26],[100,26]]]})
        report = compare_feature_collections(fc(), fc(bad))
        self.assertFalse(report['complete'])
        self.assertEqual(report['errors'][0]['code'], 'INVALID_GEOMETRY')
        report = compare_feature_collections(fc(), fc(self.a), rectangle(100.01,26,100.02,26.01))
        self.assertFalse(report['complete'])
        self.assertEqual(report['errors'][0]['code'], 'OUTSIDE_ROI')

    def test_malformed_properties_are_reported_and_input_is_unchanged(self):
        b = feature('b', 1, rectangle(100.0005,26,100.0015,26.001))
        base, candidate = fc(self.a), fc(self.a, b)
        original = copy.deepcopy((base, candidate))
        compare_feature_collections(base, candidate)
        self.assertEqual((base, candidate), original)
        candidate['features'][1]['properties'] = []
        report = compare_feature_collections(base, candidate)
        self.assertFalse(report['complete'])
        self.assertEqual(report['errors'][0]['code'], 'INVALID_PROPERTIES')

    def test_missing_baseline_identity_never_guesses_new_overlap(self):
        b = feature('b', 1, rectangle(100.0005,26,100.0015,26.001))
        del b['properties']['feature_id']
        baseline = fc(self.a, b)
        report = compare_feature_collections(baseline, baseline)
        self.assertFalse(report['complete'])
        self.assertEqual(report['errors'][0]['code'], 'BASE_MISSING_ID')
        self.assertEqual(report['overlaps'], [])

    def test_new_pair_reports_which_feature_ids_are_not_in_baseline(self):
        old_b = feature('b',1,rectangle(100.0005,26,100.0015,26.001))
        new_b = feature('client-b',1,rectangle(100.0005,26,100.0015,26.001))
        report = compare_feature_collections(fc(self.a, old_b), fc(self.a, new_b))
        new_row = next(row for row in report['overlaps'] if row['status'] == 'new')
        removed_row = next(row for row in report['overlaps'] if row['status'] == 'removed')
        self.assertEqual(new_row['new_feature_ids'], ['client-b'])
        self.assertEqual(removed_row['new_feature_ids'], [])

    def test_generated_candidate_identity_cannot_collide_with_baseline_id(self):
        old = feature('candidate-index-1',1,rectangle(100.0005,26,100.0015,26.001))
        new = copy.deepcopy(old)
        del new['properties']['feature_id']
        report = compare_feature_collections(fc(self.a,old), fc(self.a,new))
        self.assertTrue(report['complete'])
        self.assertEqual(sorted(row['status'] for row in report['overlaps']), ['new','removed'])

    def test_removed_overlap_keeps_base_and_candidate_indices_distinct(self):
        b = feature('b', 1, rectangle(100.0005,26,100.0015,26.001))
        c = feature('c', 2, rectangle(100.005,26,100.006,26.001))
        row = compare_feature_collections(fc(self.a,b,c),fc(c,self.a))['overlaps'][0]
        self.assertEqual(row['status'], 'removed')
        self.assertEqual(row['base_feature_indices'], [0,1])
        self.assertEqual(row['candidate_feature_indices'], [1,None])

    def test_invalid_empty_roi_is_not_treated_as_missing(self):
        with self.assertRaises(ValueError):
            compare_feature_collections(fc(), fc(self.a), {})

    def test_complexity_limit_reports_incomplete_instead_of_silently_truncating(self):
        items = [feature(str(i), i % 2, rectangle(100,26,100.001,26.001)) for i in range(4)]
        result = compare_feature_collections(fc(*items), fc(*items), max_pair_checks=2)
        self.assertFalse(result['complete'])
        self.assertEqual(result['errors'][0]['code'], 'TOPOLOGY_TOO_COMPLEX')
        self.assertEqual(result['overlaps'], [])

    def test_coverage_identifies_each_changed_disjoint_feature(self):
        old, new = [], []
        for i in range(200):
            x, y = 100 + (i % 20) * 0.0002, 26 + (i // 20) * 0.0002
            old.append(feature(str(i), 0, rectangle(x, y, x + 0.0001, y + 0.0001)))
            new.append(feature(str(i), 0, rectangle(x + 0.00001, y, x + 0.00011, y + 0.0001)))
        result = compare_feature_collections(fc(*old), fc(*new))
        self.assertTrue(result['complete'])
        self.assertEqual(set(result['coverage']['lost_feature_ids']), {str(i) for i in range(200)})
        self.assertEqual(set(result['coverage']['gained_feature_ids']), {str(i) for i in range(200)})

    def test_many_vertices_and_multiple_changed_features(self):
        ring=[[100+0.001*math.cos(i*2*math.pi/1200),26+0.001*math.sin(i*2*math.pi/1200)] for i in range(1200)]
        ring.append(ring[0]); big=feature('circle',0,{'type':'Polygon','coordinates':[ring]})
        b=feature('b',1,rectangle(100.0002,26,100.0012,26.0005))
        c=feature('c',2,rectangle(99.999,25.9998,100.0004,26.0002))
        started=time.perf_counter();r=compare_feature_collections(fc(big),fc(big,b,c));elapsed=time.perf_counter()-started
        self.assertGreaterEqual(len(r['overlaps']),2)
        self.assertGreaterEqual(elapsed,0)


if __name__ == '__main__':
    unittest.main()
