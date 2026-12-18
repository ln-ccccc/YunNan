import json
import unittest
from pathlib import Path

import test_classification_result_api as fixtures
from applications.extensions import db
from applications.models.classification_result import ClassificationEditAudit, ClassificationRevision

CASES=json.loads((Path(__file__).resolve().parent.parent/'docs/vector-result-compare-fixtures.json').read_text(encoding='utf-8-sig'))


class TestRevisionDiffAPI(unittest.TestCase):
    ROI=fixtures.TestClassificationResultAPI.ROI
    setUp=fixtures.TestClassificationResultAPI.setUp
    tearDown=fixtures.TestClassificationResultAPI.tearDown
    _create_project_resources=fixtures.TestClassificationResultAPI._create_project_resources
    _create_ready_result=fixtures.TestClassificationResultAPI._create_ready_result
    _editable_feature_collection=fixtures.TestClassificationResultAPI._editable_feature_collection
    _result_url=fixtures.TestClassificationResultAPI._result_url
    _revision_state=fixtures.TestClassificationResultAPI._revision_state

    def get(self, query): return self.client.get(self._result_url('/revisions/compare')+'?'+query)

    def test_fixture_success_and_readonly(self):
        collection=self._editable_feature_collection()
        collection['features'][0]['properties']['class_code']=2
        saved=self.client.post(self._result_url('/revisions'),json={'base_revision_no':0,'feature_collection':collection})
        self.assertEqual(saved.status_code,200,saved.data)
        before=self._revision_state()
        response=self.get('from_revision=0&to_revision=1')
        self.assertEqual(response.status_code,CASES['success']['expected_http'],response.data)
        data=response.get_json()['data']
        self.assertTrue(data['changes'][0][CASES['success']['expected_change']])
        self.assertFalse(data['changes'][0]['geometry_changed'])
        self.assertEqual(data['from_revision']['revision_no'],0)
        self.assertEqual(data['to_revision']['revision_no'],1)
        self.assertEqual(self._revision_state(),before)
        audit=ClassificationEditAudit.query.filter_by(result_id=self.result.id,revision_no=1).first()
        details=json.loads(audit.details_json)
        self.assertTrue(details['diff']['complete'])
        self.assertEqual(details['diff']['counts']['class_changed'],1)
        self.assertTrue(details['diff']['changes'][0]['class_changed'])

    def test_fixture_empty(self):
        response=self.get('from_revision=0&to_revision=0')
        self.assertEqual(response.status_code,CASES['empty']['expected_http'])
        self.assertEqual(len(response.get_json()['data']['changes']),CASES['empty']['change_count'])

    def test_fixture_invalid_and_missing(self):
        response=self.get('from_revision=-1&to_revision=0')
        self.assertEqual(response.status_code,CASES['invalid']['expected_http'])
        self.assertEqual(response.get_json()['data']['details']['field'],CASES['invalid']['field'])
        self.assertEqual(self.get('from_revision=0&to_revision=99999').status_code,404)

    def test_fixture_invalid_snapshot_never_returns_partial(self):
        revision=ClassificationRevision.query.filter_by(result_id=self.result.id,revision_no=0).first()
        snapshot=json.loads(revision.feature_collection_json)
        snapshot['features'][0]['properties'].pop('feature_id',None)
        revision.feature_collection_json=json.dumps(snapshot);db.session.commit()
        response=self.get('from_revision=0&to_revision=0')
        self.assertEqual(response.status_code,CASES['failure']['expected_http'])
        self.assertEqual(response.get_json()['data']['details']['code'],CASES['failure']['code'])

    def test_project_scope_and_login(self):
        url=f'/api/projects/{self.project_id+100000}/classification-results/{self.result.id}/revisions/compare?from_revision=0&to_revision=0'
        self.assertEqual(self.client.get(url).status_code,404)
        self.client.post('/api/auth/logout')
        self.assertEqual(self.get('from_revision=0&to_revision=0').status_code,401)


if __name__=='__main__':unittest.main()
