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
        self.assertEqual(self._revision_state(),before)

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
