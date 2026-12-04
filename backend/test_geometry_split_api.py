import json
import unittest
from pathlib import Path
from unittest.mock import patch
from shapely.geometry import Point

import test_classification_result_api as fixtures
from applications.project_hub.geometry_engine import GeometryProblem

CASES = json.loads((Path(__file__).resolve().parent.parent / 'docs/vector-result-split-fixtures.json').read_text(encoding='utf-8-sig'))
FACE = {'type':'Polygon','coordinates':[[[1,1],[5,1],[5,5],[1,5],[1,1]]]}
LINE = {'type':'LineString','coordinates':[[0,3],[6,3]]}


class TestGeometrySplitAPI(unittest.TestCase):
    ROI = fixtures.TestClassificationResultAPI.ROI
    setUp = fixtures.TestClassificationResultAPI.setUp
    tearDown = fixtures.TestClassificationResultAPI.tearDown
    _create_project_resources = fixtures.TestClassificationResultAPI._create_project_resources
    _create_ready_result = fixtures.TestClassificationResultAPI._create_ready_result
    _result_url = fixtures.TestClassificationResultAPI._result_url
    _revision_state = fixtures.TestClassificationResultAPI._revision_state

    def post(self, payload):
        return self.client.post(self._result_url('/geometry/split'), json=payload)

    def test_fixture_success_is_read_only(self):
        before = self._revision_state()
        response = self.post({'geometry':FACE,'line':LINE})
        self.assertEqual(response.status_code, CASES['success']['expected_http'], response.data)
        data = response.get_json()['data']
        self.assertEqual(data['outcome'], CASES['success']['outcome'])
        self.assertEqual(len(data['geometries']), 2)
        self.assertEqual(len(data['areas_m2']), 2)
        self.assertAlmostEqual(sum(data['areas_m2']), data['original_area_m2'], delta=0.01 * data['original_area_m2'])
        self.assertEqual(self._revision_state(), before)

    def test_fixture_unchanged(self):
        response = self.post({'geometry':FACE,'line':{'type':'LineString','coordinates':[[6,6],[7,7]]}})
        self.assertEqual(response.status_code, CASES['empty']['expected_http'])
        data = response.get_json()['data']
        self.assertEqual(data['outcome'], CASES['empty']['outcome'])
        self.assertEqual(data['geometries'], [])

    def test_fixture_invalid(self):
        response = self.post({'geometry':FACE,'line':{'type':'Point','coordinates':[1,1]}})
        self.assertEqual(response.status_code, CASES['invalid']['expected_http'])
        self.assertEqual(response.get_json()['data']['details']['field'], CASES['invalid']['field'])

    def test_fixture_safe_failure_does_not_write(self):
        before = self._revision_state()
        with patch('applications.project_hub.geometry_engine.split_polygon', side_effect=GeometryProblem('geometry','模拟守恒失败')):
            response = self.post({'geometry':FACE,'line':LINE})
        self.assertEqual(response.status_code, CASES['failure']['expected_http'])
        self.assertEqual(response.get_json()['data']['details']['field'], CASES['failure']['field'])
        self.assertEqual(self._revision_state(), before)

    def test_project_scope_and_login(self):
        missing = self.client.post(f'/api/projects/{self.project_id + 100000}/classification-results/{self.result.id}/geometry/split', json={'geometry':FACE,'line':LINE})
        self.assertEqual(missing.status_code, 404)
        self.client.post('/api/auth/logout')
        response = self.post({'geometry':FACE,'line':LINE})
        self.assertEqual(response.status_code, 401)

    def test_extra_fields_and_oversized_line_rejected(self):
        response = self.post({'geometry':FACE,'line':LINE,'unexpected':True})
        self.assertEqual(response.status_code, 422)
        long_line = {'type':'LineString','coordinates':[[1,1]] * 5001}
        response = self.post({'geometry':FACE,'line':long_line})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()['data']['details']['field'], 'line')

    def test_split_part_above_new_feature_limit_is_rejected(self):
        oversized = Point(2, 2).buffer(0.1, resolution=1250)
        self.assertGreater(len(oversized.exterior.coords), 5000)
        with patch('applications.project_hub.geometry_engine.split_polygon', return_value=[oversized, oversized]):
            response = self.post({'geometry':FACE,'line':LINE})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.get_json()['data']['details']['field'], 'geometry')


if __name__ == '__main__':
    unittest.main()
