import unittest

from applications.project_hub.revision_diff import RevisionDiffError, compare_snapshots, build_audit_summary
import json


def feature(fid, code, rings):
    return {'type':'Feature','properties':{'feature_id':fid,'class_code':code},'geometry':{'type':'Polygon','coordinates':rings}}


def fc(*features):
    return {'type':'FeatureCollection','features':list(features)}


A=[[100,25],[100.01,25],[100.01,25.01],[100,25.01],[100,25]]
B=[[100.02,25],[100.03,25],[100.03,25.01],[100.02,25.01],[100.02,25]]


class TestRevisionDiff(unittest.TestCase):
    def test_rotation_and_ring_direction_are_not_geometry_edits(self):
        reverse=list(reversed(A[:-1]));reverse=reverse[2:]+reverse[:2];reverse.append(reverse[0])
        self.assertEqual(compare_snapshots(fc(feature('a',1,[A])),fc(feature('a',1,[reverse])))['changes'],[])

    def test_multipolygon_order_is_not_geometry_edit(self):
        a={'type':'Feature','properties':{'feature_id':'m','class_code':1},'geometry':{'type':'MultiPolygon','coordinates':[[A],[B]]}}
        b={'type':'Feature','properties':{'feature_id':'m','class_code':1},'geometry':{'type':'MultiPolygon','coordinates':[[B],[A]]}}
        self.assertEqual(compare_snapshots(fc(a),fc(b))['changes'],[])

    def test_added_removed_class_and_geometry_changes(self):
        before=fc(feature('a',1,[A]),feature('b',1,[B]))
        shifted=[[x+0.001,y] for x,y in A]
        after=fc(feature('a',2,[shifted]),feature('c',0,[B]))
        result=compare_snapshots(before,after)
        rows={row['feature_id']:row for row in result['changes']}
        self.assertTrue(rows['a']['class_changed'] and rows['a']['geometry_changed'])
        self.assertTrue(rows['b']['removed'])
        self.assertTrue(rows['c']['added'])
        self.assertEqual(result['counts'],{'added':1,'removed':1,'class_changed':1,'geometry_changed':1})
        self.assertIsNotNone(rows['a']['before_bounds'])
        self.assertIsNotNone(rows['a']['after_bounds'])

    def test_missing_duplicate_or_invalid_identity_fails_explicitly(self):
        missing=feature(None,1,[A])
        for before in (fc(missing),fc(feature('a',1,[A]),feature('a',1,[B]))):
            with self.assertRaises(RevisionDiffError):compare_snapshots(before,fc())

    def test_extreme_coordinate_reports_invalid_snapshot(self):
        invalid=feature('bad',1,[[[10**400,25],[101,25],[101,26],[10**400,25]]])
        with self.assertRaises(RevisionDiffError):compare_snapshots(fc(invalid),fc())

    def test_audit_tracks_per_feature_changes_with_bounded_size(self):
        before=fc(*(feature('a'+str(i),1,[A]) for i in range(700)))
        after=fc(*(feature('a'+str(i),2,[A]) for i in range(700)))
        data=build_audit_summary(before,after,{'feature_count':700})
        self.assertEqual(data['diff']['counts']['class_changed'],700)
        self.assertGreater(data['diff']['omitted'],0)
        self.assertEqual(data['diff']['changes'][0]['before_class_code'],1)
        self.assertEqual(data['diff']['changes'][0]['after_class_code'],2)
        self.assertLessEqual(len(json.dumps(data,ensure_ascii=False).encode('utf-8')),48000)

    def test_unusable_historical_identity_is_explicit_in_audit(self):
        data=build_audit_summary(fc(feature(None,1,[A])),fc(),{'feature_count':0})
        self.assertFalse(data['diff']['complete'])
        self.assertIn('编号',data['diff']['reason'])


if __name__=='__main__': unittest.main()
