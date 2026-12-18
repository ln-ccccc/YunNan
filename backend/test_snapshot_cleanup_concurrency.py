"""文件清理与另一事务提交同一版本的真实 SQLite 并发回归。"""
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from flask import Flask
from sqlalchemy import text
from applications.extensions import db
from applications.models.classification_result import ClassificationResult, ClassificationRevision
from applications.project_hub.classification_results import _settle_snapshot_after_failure


class TestSnapshotCleanupConcurrency(unittest.TestCase):
    def test_cleanup_waits_for_inflight_winner_before_deleting(self):
        with tempfile.TemporaryDirectory() as directory:
            app=Flask(__name__)
            app.config.update(SQLALCHEMY_DATABASE_URI='sqlite:///'+str(Path(directory)/'race.sqlite'),SQLALCHEMY_TRACK_MODIFICATIONS=False)
            db.init_app(app)
            with app.app_context():
                db.create_all()
                result=ClassificationResult(project_id=1,mine_fid=1,year=2024,inference_job_id='test',model_id='test',mine_resource_id=1,vector_status='ready',current_revision_no=0,feature_count=0)
                db.session.add(result);db.session.commit();result_id=result.id
            snapshot=Path(directory)/'1.geojson';stats=Path(directory)/'1.stats.json'
            locked=threading.Event();release=threading.Event();finished=threading.Event();errors=[];outcome=[]
            def winner():
                try:
                    with app.app_context():
                        db.session.execute(text('UPDATE classification_results SET id=id WHERE id=:id'),{'id':result_id})
                        snapshot.write_text('winner',encoding='utf-8');stats.write_text('winner',encoding='utf-8')
                        db.session.add(ClassificationRevision(result_id=result_id,revision_no=1,source='manual',author='test',feature_count=0,snapshot_path='test',feature_collection_json='{}'))
                        db.session.flush();locked.set()
                        if not release.wait(5):raise RuntimeError('等待释放超时')
                        db.session.commit()
                except Exception as error:errors.append(error);locked.set()
            def cleanup():
                try:
                    with app.app_context():
                        outcome.append(_settle_snapshot_after_failure(SimpleNamespace(id=result_id),1,snapshot,stats,True))
                except Exception as error:errors.append(error)
                finally:finished.set()
            a=threading.Thread(target=winner);a.start()
            try:
                self.assertTrue(locked.wait(5));self.assertFalse(errors)
                b=threading.Thread(target=cleanup);b.start()
                self.assertFalse(finished.wait(.3),'另一写者尚未提交时不能判断文件为孤儿')
            finally:
                release.set();a.join(5)
                if 'b' in locals():b.join(5)
            self.assertFalse(errors,errors)
            self.assertEqual(outcome,['committed'])
            self.assertEqual(snapshot.read_text(encoding='utf-8'),'winner')
            self.assertTrue(stats.exists())


if __name__=='__main__':unittest.main()
