import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_classification_result_api as fixtures
from applications.extensions import db
from applications.models.classification_result import ClassificationEditAudit, ClassificationResult, ClassificationRevision
from applications.project_hub.classification_stats import _revision_stats_path

CASES=json.loads((Path(__file__).resolve().parent.parent/'docs/vector-result-rollback-fixtures.json').read_text(encoding='utf-8-sig'))


class TestRevisionRollbackAPI(unittest.TestCase):
    ROI=fixtures.TestClassificationResultAPI.ROI
    setUp=fixtures.TestClassificationResultAPI.setUp
    tearDown=fixtures.TestClassificationResultAPI.tearDown
    _create_project_resources=fixtures.TestClassificationResultAPI._create_project_resources
    _create_ready_result=fixtures.TestClassificationResultAPI._create_ready_result
    _editable_feature_collection=fixtures.TestClassificationResultAPI._editable_feature_collection
    _result_url=fixtures.TestClassificationResultAPI._result_url
    _revision_state=fixtures.TestClassificationResultAPI._revision_state

    def post(self, suffix, payload):return self.client.post(self._result_url('/revisions/'+suffix),json=payload)
    def remove_original(self):
        response=self.client.post(self._result_url('/revisions'),json={'base_revision_no':0,'feature_collection':{'type':'FeatureCollection','features':[]},'confirm_empty':True})
        self.assertEqual(response.status_code,200,response.data)

    def test_restores_historical_id_as_new_revision_without_overwriting_history(self):
        original=ClassificationRevision.query.filter_by(result_id=self.result.id,revision_no=0).first()
        original_json=original.feature_collection_json
        feature_id=json.loads(original_json)['features'][0]['properties']['feature_id']
        self.remove_original()
        preview=self.post('rollback-preview',{'base_revision_no':1,'target_revision_no':0})
        self.assertEqual(preview.status_code,CASES['success']['preview_http'],preview.data)
        data=preview.get_json()['data'];self.assertEqual(data['diff']['counts']['added'],1)
        saved=self.post('rollback',{'base_revision_no':1,'target_revision_no':0,'confirm':True,'fingerprint':data['fingerprint']})
        self.assertEqual(saved.status_code,CASES['success']['commit_http'],saved.data)
        value=saved.get_json()['data'];self.assertEqual(value['current_revision_no'],CASES['success']['new_revision'])
        self.assertEqual(value['feature_collection']['features'][0]['properties']['feature_id'],feature_id)
        self.assertEqual(ClassificationRevision.query.filter_by(result_id=self.result.id,revision_no=0).first().feature_collection_json,original_json)
        self.assertEqual(ClassificationRevision.query.filter_by(result_id=self.result.id,revision_no=2).first().source,'rollback')
        audit=ClassificationEditAudit.query.filter_by(result_id=self.result.id,revision_no=2).first()
        self.assertEqual(audit.action,'rollback');self.assertEqual(json.loads(audit.details_json)['target_revision_no'],0)
        details=json.loads(audit.details_json)
        self.assertTrue(details['diff']['complete'])
        self.assertEqual(details['diff']['counts']['added'],1)
        self.assertEqual(details['diff']['changes'][0]['feature_id'],feature_id)

    def test_empty_target_preview_and_explicit_confirmation(self):
        original=self._editable_feature_collection()
        self.remove_original()
        # 使用新临时编号创建后继版本，构造回滚到空版本。
        original['features'][0]['properties']['feature_id']='client-new'
        response=self.client.post(self._result_url('/revisions'),json={'base_revision_no':1,'feature_collection':original})
        self.assertEqual(response.status_code,200,response.data)
        preview=self.post('rollback-preview',{'base_revision_no':2,'target_revision_no':1})
        self.assertEqual(preview.status_code,CASES['empty']['preview_http'],preview.data)
        self.assertEqual(preview.get_json()['data']['target_revision']['feature_count'],0)
        saved=self.post('rollback',{'base_revision_no':2,'target_revision_no':1,'confirm':True,'fingerprint':preview.get_json()['data']['fingerprint']})
        self.assertEqual(saved.status_code,200,saved.data)
        self.assertEqual(saved.get_json()['data']['feature_collection']['features'],[])

    def test_invalid_and_stale_fingerprint_do_not_write(self):
        self.remove_original();before=self._revision_state()
        preview=self.post('rollback-preview',{'base_revision_no':1,'target_revision_no':0})
        self.assertEqual(preview.status_code,200,preview.data)
        invalid=self.post('rollback',{'base_revision_no':1,'target_revision_no':0,'confirm':False,'fingerprint':preview.get_json()['data']['fingerprint']})
        self.assertEqual(invalid.status_code,CASES['invalid']['expected_http'])
        self.assertEqual(invalid.get_json()['data']['details']['field'],CASES['invalid']['field'])
        stale=self.post('rollback',{'base_revision_no':1,'target_revision_no':0,'confirm':True,'fingerprint':'0'*64})
        self.assertEqual(stale.status_code,CASES['stale_confirmation']['expected_http'])
        self.assertEqual(stale.get_json()['data']['details']['code'],CASES['stale_confirmation']['code'])
        self.assertEqual(self._revision_state(),before)

    def test_historical_file_tampering_is_rejected(self):
        self.remove_original();before=self._revision_state()
        revision=ClassificationRevision.query.filter_by(result_id=self.result.id,revision_no=0).first()
        target=Path(os.environ['PROJECT_STORAGE_ROOT'])/revision.snapshot_path
        target.write_text('{}',encoding='utf-8')
        response=self.post('rollback-preview',{'base_revision_no':1,'target_revision_no':0})
        self.assertEqual(response.status_code,CASES['failure']['expected_http'])
        self.assertEqual(response.get_json()['data']['details']['code'],CASES['failure']['code'])
        self.assertEqual(self._revision_state(),before)

    def test_current_row_inconsistent_with_base_snapshot_is_rejected(self):
        self.remove_original()
        result=ClassificationResult.query.get(self.result.id)
        current=json.loads(result.current_feature_collection_json)
        current['features'].append({'type':'Feature','properties':{'feature_id':'unexpected','class_code':0},'geometry':{'type':'Polygon','coordinates':[[[1,1],[2,1],[2,2],[1,1]]]}})
        result.current_feature_collection_json=json.dumps(current);db.session.commit()
        before=self._revision_state()
        response=self.post('rollback-preview',{'base_revision_no':1,'target_revision_no':0})
        self.assertEqual(response.status_code,422)
        self.assertEqual(response.get_json()['data']['details']['code'],'INVALID_REVISION_SNAPSHOT')
        self.assertEqual(self._revision_state(),before)

    def test_concurrent_claim_loses_without_new_revision(self):
        self.remove_original();preview=self.post('rollback-preview',{'base_revision_no':1,'target_revision_no':0}).get_json()['data'];before=self._revision_state()
        from applications.project_hub import classification_results
        real_claim=classification_results._claim_current_revision
        def other_writer_wins_first(*args,**kwargs):
            # 轮到本次条件更新之前，另一个写者已经提交了下一版（这里只把版本号推进一步来模拟并提交）
            ClassificationResult.query.filter_by(id=self.result.id).update(
                {'current_revision_no':ClassificationResult.current_revision_no+1},synchronize_session=False)
            db.session.commit()
            return real_claim(*args,**kwargs)
        with patch('applications.project_hub.classification_results._claim_current_revision',other_writer_wins_first):
            response=self.post('rollback',{'base_revision_no':1,'target_revision_no':0,'confirm':True,'fingerprint':preview['fingerprint']})
        self.assertEqual(response.status_code,CASES['conflict']['expected_http'],response.data)
        after=self._revision_state()
        self.assertEqual(after['revision_count'],before['revision_count'])   # 回滚没有落库
        self.assertEqual(after['audit_count'],before['audit_count'])
        self.assertEqual(after['current_revision_no'],before['current_revision_no']+1)

    def test_rollback_to_current_revision_is_rejected(self):
        before=self._revision_state()
        response=self.post('rollback-preview',{'base_revision_no':0,'target_revision_no':0})
        self.assertEqual(response.status_code,CASES['same_revision']['expected_http'],response.data)
        self.assertEqual(response.get_json()['data']['details']['field'],CASES['same_revision']['field'])
        self.assertEqual(self._revision_state(),before)

    def test_commit_failure_does_not_leave_revision_or_snapshot(self):
        self.remove_original();preview=self.post('rollback-preview',{'base_revision_no':1,'target_revision_no':0}).get_json()['data'];before=self._revision_state()
        with patch.object(db.session,'commit',side_effect=RuntimeError('模拟事务失败')):
            response=self.post('rollback',{'base_revision_no':1,'target_revision_no':0,'confirm':True,'fingerprint':preview['fingerprint']})
        self.assertEqual(response.status_code,500)
        self.assertEqual(self._revision_state(),before)
        self.assertIsNone(ClassificationRevision.query.filter_by(result_id=self.result.id,revision_no=2).first())
        target=Path(os.environ['PROJECT_STORAGE_ROOT'])/'projects'/str(self.project_id)/'outputs'/'classification-results'/str(self.result.id)/'revisions'/'2.geojson'
        self.assertFalse(target.exists())

    def test_snapshot_install_failure_cleans_unreferenced_sidecar(self):
        self.remove_original();preview=self.post('rollback-preview',{'base_revision_no':1,'target_revision_no':0}).get_json()['data'];before=self._revision_state()
        real_replace=os.replace
        def fail_snapshot(source,destination):
            if Path(destination).name=='2.geojson':raise OSError('模拟快照转正失败')
            return real_replace(source,destination)
        with patch('applications.project_hub.classification_results.os.replace',side_effect=fail_snapshot):
            response=self.post('rollback',{'base_revision_no':1,'target_revision_no':0,'confirm':True,'fingerprint':preview['fingerprint']})
        self.assertEqual(response.status_code,500)
        self.assertEqual(self._revision_state(),before)
        self.assertFalse(_revision_stats_path(self.project_id,self.result.id,2).exists())

    def test_cannot_send_arbitrary_snapshot_and_requires_login(self):
        response=self.post('rollback',{'base_revision_no':0,'target_revision_no':0,'confirm':True,'fingerprint':'0'*64,'feature_collection':{'type':'FeatureCollection','features':[]}})
        self.assertEqual(response.status_code,422)
        other=f'/api/projects/{self.project_id+100000}/classification-results/{self.result.id}/revisions/rollback-preview'
        self.assertEqual(self.client.post(other,json={'base_revision_no':0,'target_revision_no':0}).status_code,404)
        self.client.post('/api/auth/logout')
        self.assertEqual(self.post('rollback-preview',{'base_revision_no':0,'target_revision_no':0}).status_code,401)


if __name__=='__main__':unittest.main()
