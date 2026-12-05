# -*- coding: utf-8 -*-
"""几何完整性新接口：四态、服务端复核、旧接口兼容与并发。"""
import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import test_classification_result_api as fixtures
from applications.extensions import db
from applications.project_hub import classification_results as service
from applications.project_hub.topology_review import HISTORICAL_OVERLAP_TOLERANCE_M2

FIXTURES = json.loads((Path(__file__).resolve().parent.parent / 'docs/vector-result-topology-fixtures.json').read_text(encoding='utf-8-sig'))


class TestTopologyAPI(unittest.TestCase):
    ROI = fixtures.TestClassificationResultAPI.ROI
    setUp = fixtures.TestClassificationResultAPI.setUp
    tearDown = fixtures.TestClassificationResultAPI.tearDown
    _create_project_resources = fixtures.TestClassificationResultAPI._create_project_resources
    _create_ready_result = fixtures.TestClassificationResultAPI._create_ready_result
    _create_empty_result = fixtures.TestClassificationResultAPI._create_empty_result
    _editable_feature_collection = fixtures.TestClassificationResultAPI._editable_feature_collection
    _result_url = fixtures.TestClassificationResultAPI._result_url
    _revision_state = fixtures.TestClassificationResultAPI._revision_state

    def overlapping(self):
        current = self._editable_feature_collection()
        added = copy.deepcopy(current['features'][0])
        added['properties'] = {'feature_id':'client-new', 'class_code':1}
        current['features'].append(added)
        return current

    def post(self, suffix, payload):
        return self.client.post(self._result_url(suffix),json=payload)

    def test_fixture_success_reports_new_overlap_without_writes(self):
        before = self._revision_state()
        response = self.post('/geometry/topology-check', {'base_revision_no':0,'feature_collection':self.overlapping()})
        self.assertEqual(response.status_code,FIXTURES['success']['expected_http'],response.data)
        data=response.get_json()['data']
        self.assertTrue(data['complete'])
        self.assertEqual(data['overlaps'][0]['status'],FIXTURES['success']['expected_overlap_status'])
        self.assertEqual(data['overlaps'][0]['new_feature_ids'],FIXTURES['success']['expected_new_feature_ids'])
        self.assertEqual(data['overlaps'][0]['relation'],'different_class')
        self.assertEqual(data['overlaps'][0]['inside_historical_overlap'],FIXTURES['success']['expected_inside_historical_overlap'])
        self.assertEqual(data['overlaps'][0]['fresh_area_m2'],data['overlaps'][0]['added_area_m2'])
        self.assertEqual(self._revision_state(),before)

    def test_fixture_relabelled_split_keeps_confirmation_but_reports_no_new_overlap_land(self):
        # V1：自动基线的面 + 一个与它重叠的面，造出一对历史重叠
        original = self._editable_feature_collection()['features'][0]
        overlap = copy.deepcopy(original)
        overlap['properties'] = {'feature_id':'client-overlap','class_code':1}
        overlap['geometry']['coordinates'] = [[[x + 1.0,y] for x,y in ring] for ring in overlap['geometry']['coordinates']]
        saved = self.post('/revisions',{'base_revision_no':0,'feature_collection':{'type':'FeatureCollection','features':[original,overlap]}})
        self.assertEqual(saved.status_code,200,saved.data)
        overlap_id = saved.get_json()['data']['feature_collection']['features'][1]['properties']['feature_id']
        xs = [point[0] for point in original['geometry']['coordinates'][0]]
        ys = [point[1] for point in original['geometry']['coordinates'][0]]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        xm = (x0 + x1) / 2
        part = lambda fid, left, right: {'type':'Feature','properties':{'class_code':0,'feature_id':fid},
            'geometry':{'type':'Polygon','coordinates':[[[left,y0],[right,y0],[right,y1],[left,y1],[left,y0]]]}}
        # V2 候选：原面被竖切成两个新编号的面，两半都与那个面重叠
        candidate = {'type':'FeatureCollection','features':[
            part('client-left',x0,xm),part('client-right',xm,x1),
            {'type':'Feature','properties':{'class_code':1,'feature_id':overlap_id},'geometry':overlap['geometry']},
        ]}
        case = FIXTURES['relabelled']
        before = self._revision_state()
        response = self.post('/geometry/topology-check',{'base_revision_no':1,'feature_collection':candidate})
        self.assertEqual(response.status_code,case['expected_http'],response.data)
        data = response.get_json()['data']
        self.assertEqual(data['complete'],case['expected_complete'])
        fresh_rows = [row for row in data['overlaps'] if row['status'] == 'new']
        self.assertEqual(len(fresh_rows),case['expected_new_rows'])
        self.assertTrue(all(row['inside_historical_overlap'] == case['expected_inside_historical_overlap'] for row in fresh_rows),fresh_rows)
        self.assertLessEqual(data['overlap_change']['gained_area_m2'],HISTORICAL_OVERLAP_TOLERANCE_M2)
        self.assertEqual([row['status'] for row in data['overlaps'] if row['status'] == 'removed'],['removed'])
        self.assertEqual(self._revision_state(),before)
        # 确认规则不放松：带新编号的历史重叠仍是 new，未确认时受检保存照旧 422
        payload = {'base_revision_no':1,'feature_collection':candidate}
        rejected = self.post('/revisions/checked',payload)
        self.assertEqual(rejected.status_code,422,rejected.data)
        self.assertEqual(rejected.get_json()['data']['details']['code'],'NEW_OVERLAP_CONFIRMATION_REQUIRED')
        preview = self.post('/geometry/topology-check',payload).get_json()['data']
        accepted = self.post('/revisions/checked',{**payload,'confirm_new_overlap':True,'topology_fingerprint':preview['fingerprint']})
        self.assertEqual(accepted.status_code,200,accepted.data)

    def test_fixture_empty_returns_no_overlap(self):
        self.result = self._create_empty_result()
        response=self.post('/geometry/topology-check',{'base_revision_no':0,'feature_collection':{'type':'FeatureCollection','features':[]}})
        self.assertEqual(response.status_code,FIXTURES['empty']['expected_http'],response.data)
        data=response.get_json()['data'];self.assertTrue(data['complete']);self.assertEqual(data['overlaps'],[])
        self.assertEqual(data['coverage']['lost_area_m2'],0)

    def test_fixture_invalid_parameters(self):
        response=self.post('/geometry/topology-check',{'base_revision_no':-1,'feature_collection':self._editable_feature_collection()})
        self.assertEqual(response.status_code,FIXTURES['invalid']['expected_http'],response.data)
        self.assertEqual(response.get_json()['data']['details']['field'],FIXTURES['invalid']['expected_field'])

    def test_fixture_incomplete_check_blocks_checked_save(self):
        before=self._revision_state()
        with patch('applications.project_hub.topology_review.compare_feature_collections',return_value={'complete':False,'errors':[{'code':'TOPOLOGY_TOO_COMPLEX','reason':'超出预算'}],'overlaps':[],'coverage':None}):
            response=self.post('/revisions/checked',{'base_revision_no':0,'feature_collection':self.overlapping(),'confirm_new_overlap':True,'topology_fingerprint':'0'*64})
        self.assertEqual(response.status_code,FIXTURES['failure']['expected_http'],response.data)
        self.assertEqual(response.get_json()['data']['details']['code'],FIXTURES['failure']['expected_code'])
        self.assertEqual(self._revision_state(),before)

    def test_checked_save_requires_explicit_confirmation_and_keeps_legacy_compatibility(self):
        payload={'base_revision_no':0,'feature_collection':self.overlapping()}
        before=self._revision_state();response=self.post('/revisions/checked',payload)
        self.assertEqual(response.status_code,422,response.data)
        self.assertEqual(response.get_json()['data']['details']['code'],'NEW_OVERLAP_CONFIRMATION_REQUIRED')
        self.assertEqual(self._revision_state(),before)
        preview=self.post('/geometry/topology-check',payload).get_json()['data']
        response=self.post('/revisions/checked',{**payload,'confirm_new_overlap':True,'topology_fingerprint':preview['fingerprint']})
        self.assertEqual(response.status_code,200,response.data)
        self.assertEqual(response.get_json()['data']['current_revision_no'],1)
        stale=self.post('/revisions/checked',{**payload,'confirm_new_overlap':True,'topology_fingerprint':preview['fingerprint']})
        self.assertEqual(stale.status_code,409)

    def test_confirmed_snapshot_cannot_be_reused_for_different_geometry(self):
        payload={'base_revision_no':0,'feature_collection':self.overlapping()}
        preview=self.post('/geometry/topology-check',payload).get_json()['data']
        later=copy.deepcopy(payload)
        later['feature_collection']['features'][1]['properties']['class_code']=2
        before=self._revision_state()
        response=self.post('/revisions/checked',{**later,'confirm_new_overlap':True,'topology_fingerprint':preview['fingerprint']})
        self.assertEqual(response.status_code,FIXTURES['stale_confirmation']['expected_http'],response.data)
        self.assertEqual(response.get_json()['data']['details']['code'],FIXTURES['stale_confirmation']['expected_code'])
        self.assertEqual(self._revision_state(),before)

    def test_cas_failure_after_check_never_creates_revision(self):
        payload={'base_revision_no':0,'feature_collection':self.overlapping()}
        preview=self.post('/geometry/topology-check',payload).get_json()['data']
        before=self._revision_state()
        with patch.object(service,'_claim_current_revision',return_value=0):
            response=self.post('/revisions/checked',{**payload,'confirm_new_overlap':True,'topology_fingerprint':preview['fingerprint']})
        self.assertEqual(response.status_code,409,response.data)
        self.assertEqual(self._revision_state(),before)

    def test_oversized_request_returns_explicit_limit_error(self):
        body='{"extra":"' + 'x'*(service.MAX_SAVE_BODY_BYTES+1) + '"}'
        for suffix in ('/geometry/topology-check','/revisions/checked'):
            response=self.client.post(self._result_url(suffix),data=body,content_type='application/json')
            self.assertEqual(response.status_code,422)
            self.assertIn('超过 10 MiB',response.get_json()['data']['details']['reason'])

    def test_legacy_save_remains_compatible_and_invalid_confirmation_rejected(self):
        payload={'base_revision_no':0,'feature_collection':self.overlapping()}
        rejected=self.post('/revisions/checked',{**payload,'confirm_new_overlap':'yes'})
        self.assertEqual(rejected.status_code,422)
        self.assertEqual(self.post('/revisions',payload).status_code,200)

    def test_authentication_and_result_ownership(self):
        payload={'base_revision_no':0,'feature_collection':self._editable_feature_collection()}
        self.assertEqual(self.app.test_client().post(self._result_url('/geometry/topology-check'),json=payload).status_code,401)
        response=self.client.post(f'/api/projects/{self.project_id+999}/classification-results/{self.result.id}/geometry/topology-check',json=payload)
        self.assertEqual(response.status_code,404)
