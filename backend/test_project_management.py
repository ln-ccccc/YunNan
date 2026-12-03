# -*- coding: utf-8 -*-
"""M2 项目管理增强契约测试：删除（移入回收站，活动项目也可直接删）、回收站（清单/恢复/彻底删除）、
批量归档/删除、快照跨环境导入、鉴权与上限。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications import create_app
from applications.extensions import db
from applications.models.classification_result import (
    ClassificationEditAudit,
    ClassificationResult,
    ClassificationRevision,
)
from applications.models.inference_job import InferenceJob
from applications.models.project import (
    Project,
    ProjectActivityLog,
    ProjectBackupRecord,
    ProjectDataset,
    ProjectExportRecord,
    ProjectMineBinding,
)
from applications.models.project_spatial import ProjectSpatialJob, ProjectSpatialResource
from applications.project_hub.service import (
    PURGE_DEPENDENT_MODELS,
    PURGE_KEPT_TABLES,
    ProjectDeleteNotAllowed,
    create_backup,
    delete_dataset,
    delete_project,
)
from test_project_api import TestProjectAPI


class ProjectManageBase(TestProjectAPI):
    def _archive(self, project_id):
        response = self.client.post(f"/api/projects/{project_id}/archive")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))

    def _make_project_dir(self, project_id, sentinel="marker.txt"):
        root = self.storage_root / "projects" / str(project_id)
        root.mkdir(parents=True, exist_ok=True)
        (root / sentinel).write_text("data")
        return root

    def _add_running_job(self, project_id, job_id="job-running-1"):
        db.session.add(
            InferenceJob(
                id=job_id,
                project_id=project_id,
                status="running",
                request_payload_json=json.dumps({"project_id": project_id}),
            )
        )
        db.session.commit()

    def _set_status(self, project_id, status):
        project = db.session.get(Project, project_id)
        project.status = status
        db.session.commit()


class TestProjectDelete(ProjectManageBase):
    def test_active_project_deletes_directly_and_restores_to_active(self):
        """2026-12-03 负责人决定：活动项目不必先归档，确认后直接进回收站；恢复后回到活动状态。"""
        self.login_as_admin()
        project_id = self._create_project("活动项目直接删")
        self._set_status(project_id, "active")
        project_dir = self._make_project_dir(project_id)

        response = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()["data"]
        self.assertTrue(body["deleted"])
        self.assertIsNotNone(body["trash_target"])
        self.assertFalse(project_dir.exists())
        self.assertEqual(len(list((self.storage_root / "trash").glob(f"{project_id}_*"))), 1)
        # 列表不可见，记录与生命周期状态保留
        listing = self.client.get("/api/projects").get_json()["data"]["items"]
        self.assertFalse(any(i["id"] == project_id for i in listing))
        project = db.session.get(Project, project_id)
        self.assertIsNotNone(project.deleted_at)
        self.assertEqual(project.status, "active")

        recovery = self.client.post(f"/api/projects/{project_id}/undelete", json={})
        self.assertEqual(recovery.status_code, 200, recovery.get_data(as_text=True))
        self.assertTrue(project_dir.exists())
        self.assertTrue((project_dir / "marker.txt").is_file())
        project = db.session.get(Project, project_id)
        self.assertIsNone(project.deleted_at)
        self.assertEqual(project.status, "active")
        # 删除记录里带着删除时的生命周期状态
        event = self._timeline_item(project_id, "project_deleted")
        self.assertEqual(event["payload"]["lifecycle_status"], "active")

    def test_project_with_running_job_cannot_be_deleted(self):
        self.login_as_admin()
        project_id = self._create_project("有任务在跑")
        self._make_project_dir(project_id)
        self._add_running_job(project_id)
        response = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 409)
        self.assertIn("进行中的任务", response.get_json()["msg"])
        # 什么都没动
        self.assertTrue((self.storage_root / "projects" / str(project_id) / "marker.txt").is_file())
        self.assertIsNone(db.session.get(Project, project_id).deleted_at)

    def test_project_with_finished_job_deletes(self):
        self.login_as_admin()
        project_id = self._create_project("任务已结束")
        self._add_running_job(project_id)
        db.session.get(InferenceJob, "job-running-1").status = "succeeded"
        db.session.commit()
        self.assertEqual(self.client.delete(f"/api/projects/{project_id}").status_code, 200)

    def test_archived_project_deletes_soft_and_moves_storage_to_trash(self):
        self.login_as_admin()
        project_id = self._create_project("可删项目")
        project_dir = self._make_project_dir(project_id)
        self._archive(project_id)

        response = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = response.get_json()["data"]
        self.assertTrue(body["deleted"])
        self.assertIsNotNone(body["trash_target"])
        # 目录已移入 trash 且数据保留（人工可恢复）
        self.assertFalse(project_dir.exists())
        trash_root = self.storage_root / "trash"
        moved = list(trash_root.glob(f"{project_id}_*"))
        self.assertEqual(len(moved), 1)
        self.assertTrue((moved[0] / "marker.txt").is_file())
        # DB 软删：列表不再可见，记录仍在
        listing = self.client.get("/api/projects").get_json()["data"]["items"]
        self.assertFalse(any(i["id"] == project_id for i in listing))
        self.assertIsNotNone(db.session.get(Project, project_id).deleted_at)

    def test_archived_project_without_storage_dir_deletes(self):
        self.login_as_admin()
        project_id = self._create_project("无目录项目")
        self._archive(project_id)
        response = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.get_json()["data"]["trash_target"])

    def test_archived_project_without_storage_dir_restores_as_archived(self):
        self.login_as_admin()
        project_id = self._create_project("空项目回收")
        self._archive(project_id)
        deleted = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertIsNone(deleted.get_json()["data"]["trash_target"])

        recovery = self.client.post(f"/api/projects/{project_id}/undelete", json={})

        self.assertEqual(recovery.status_code, 200, recovery.get_data(as_text=True))
        project = db.session.get(Project, project_id)
        self.assertEqual(project.status, "archived")
        self.assertIsNone(project.deleted_at)
        self.assertFalse((self.storage_root / "projects" / str(project_id)).exists())
        self._timeline_item(project_id, "project_undeleted")
        self.assertEqual(self.client.post(f"/api/projects/{project_id}/undelete", json={}).status_code, 409)

    def test_delete_requires_login(self):
        self.login_as_admin()
        project_id = self._create_project("鉴权项目")
        self._archive(project_id)
        fresh = self.app.test_client()
        response = fresh.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 401)


class TestProjectBatch(ProjectManageBase):
    def test_batch_archive_reports_per_item_results(self):
        self.login_as_admin()
        a = self._create_project("批归A")
        b = self._create_project("批归B")
        response = self.client.post(
            "/api/projects/batch/archive",
            json={"project_ids": [a, b, 99999]},
        )
        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"]
        self.assertEqual(data["succeeded"], 2)
        self.assertEqual(data["failed"], 1)
        by_id = {r["project_id"]: r for r in data["results"]}
        self.assertTrue(by_id[a]["ok"])
        self.assertFalse(by_id[99999]["ok"])

    def test_batch_delete_reports_running_job_and_deletes_the_rest(self):
        self.login_as_admin()
        active = self._create_project("活动项目直接删")
        archived = self._create_project("已归档可删")
        self._make_project_dir(archived)
        self._archive(archived)
        busy = self._create_project("有任务在跑")
        self._add_running_job(busy)
        response = self.client.post(
            "/api/projects/batch/delete",
            json={"project_ids": [active, archived, busy, "not-int"]},
        )
        # R08 EM-04 新契约：含非法 ID 整批 400，不产生任何写入
        self.assertEqual(response.status_code, 400)
        response = self.client.post(
            "/api/projects/batch/delete",
            json={"project_ids": [active, archived, busy]},
        )
        data = response.get_json()["data"]
        by_id = {r["project_id"]: r for r in data["results"]}
        self.assertTrue(by_id[active]["ok"], "活动项目不需要先归档")
        self.assertTrue(by_id[archived]["ok"])
        self.assertFalse(by_id[busy]["ok"])
        self.assertIn("进行中的任务", by_id[busy]["msg"])
        self.assertEqual(data["succeeded"], 2)
        self.assertEqual(data["failed"], 1)
        self.assertIsNone(db.session.get(Project, busy).deleted_at)

    def test_batch_rejects_invalid_payloads(self):
        self.login_as_admin()
        for payload in (None, {}, {"project_ids": []}, {"project_ids": "1,2"}, {"project_ids": [1] * 101}):
            response = self.client.post("/api/projects/batch/archive", json=payload)
            self.assertEqual(response.status_code, 422, payload)


class TestProjectTrash(ProjectManageBase):
    """回收站（2026-12-03 负责人反馈：进了回收站的项目看不见、不能恢复、不能清空）。"""

    def _trash_names(self):
        response = self.client.get("/api/projects/trash")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)["data"]
        self.assertEqual(body["count"], len(body["items"]))
        return [(item["id"], item["has_storage_directory"]) for item in body["items"]]

    def test_trash_lists_only_deleted_projects_newest_first(self):
        self.login_as_admin()
        with_dir = self._create_project("有目录的已删项目")
        self._set_status(with_dir, "active")
        self._make_project_dir(with_dir)
        self.assertEqual(self.client.delete(f"/api/projects/{with_dir}").status_code, 200)
        without_dir = self._create_project("无目录的已删项目")
        self._set_status(without_dir, "archived")
        self.assertEqual(self.client.delete(f"/api/projects/{without_dir}").status_code, 200)
        alive = self._create_project("还在用的项目")

        self.assertEqual(
            self._trash_names(), [(without_dir, False), (with_dir, True)]
        )
        response = self._json(self.client.get("/api/projects/trash"))["data"]["items"][0]
        self.assertEqual(response["name"], "无目录的已删项目")
        self.assertEqual(response["status"], "archived", "删除前的生命周期状态原样带出")
        self.assertTrue(response["deleted_at"].endswith("Z"), "时间要带 UTC 标记")
        self.assertNotIn(alive, [item[0] for item in self._trash_names()])

        fresh = self.app.test_client()
        self.assertEqual(fresh.get("/api/projects/trash").status_code, 401)

    def _add_business_rows(self, project_id):
        """把彻底删除要清的每类记录各造一条（外加成果的修订与编辑审计两条子记录）。"""
        job = InferenceJob(
            id="job-purge-1", project_id=project_id, status="succeeded",
            request_payload_json=json.dumps({"project_id": project_id}),
        )
        resource = ProjectSpatialResource(
            project_id=project_id, resource_type="basemap", version=1,
            source_path="incoming/a.tif", source_format="tif",
        )
        db.session.add_all([job, resource])
        db.session.flush()
        db.session.add_all([
            ProjectDataset(
                project_id=project_id, dataset_kind="imagery", display_name="影像",
                file_path=f"projects/{project_id}/inputs/imagery/a.tif",
                source_format="tif", slice_config_json="{}",
            ),
            ProjectExportRecord(project_id=project_id, format="geojson"),
            ProjectBackupRecord(project_id=project_id, manifest_path="backups/1/manifest.json"),
            ProjectMineBinding(project_id=project_id, mine_fid=713),
            ProjectSpatialJob(
                id="spatial-job-1", project_id=project_id, resource_id=resource.id,
                job_type="tiles", status="succeeded",
            ),
            ClassificationResult(
                project_id=project_id, mine_fid=713, year=2023, inference_job_id=job.id,
                model_id="cc-ln/CUGRS", mine_resource_id=1, feature_count=3,
            ),
        ])
        db.session.flush()
        db.session.add_all([
            ClassificationRevision(
                result_id=ClassificationResult.query.filter_by(project_id=project_id).first().id,
                revision_no=0, source="auto", feature_count=3, snapshot_path="x.geojson",
                feature_collection_json=json.dumps({"type": "FeatureCollection", "features": []}),
            ),
        ])
        db.session.flush()
        db.session.add_all([
            ClassificationEditAudit(
                result_id=ClassificationResult.query.filter_by(project_id=project_id).first().id,
                revision_no=0, action="save", request_source="test",
            ),
        ])
        db.session.commit()

    def _remaining_rows(self, project_id):
        result_ids = [r.id for r in ClassificationResult.query.filter_by(project_id=project_id).all()]
        return {
            "inference_jobs": InferenceJob.query.filter_by(project_id=project_id).count(),
            "spatial_resources": ProjectSpatialResource.query.filter_by(project_id=project_id).count(),
            "spatial_jobs": ProjectSpatialJob.query.filter_by(project_id=project_id).count(),
            "datasets": ProjectDataset.query.filter_by(project_id=project_id).count(),
            "exports": ProjectExportRecord.query.filter_by(project_id=project_id).count(),
            "backups": ProjectBackupRecord.query.filter_by(project_id=project_id).count(),
            "bindings": ProjectMineBinding.query.filter_by(project_id=project_id).count(),
            "results": len(result_ids),
            "revisions": ClassificationRevision.query.filter(ClassificationRevision.result_id.in_(result_ids)).count() if result_ids else 0,
            "audits": ClassificationEditAudit.query.filter(ClassificationEditAudit.result_id.in_(result_ids)).count() if result_ids else 0,
        }

    def test_purge_contract(self):
        """彻底删除四态：成功（数据与回收站目录清掉，只留项目行和活动记录）/ 无数据（404）/
        参数边界（未删除 409、已彻底删除再彻底删除 409、彻底删除后不能恢复 409）。"""
        self.login_as_admin()
        project_id = self._create_project("待彻底删除")
        project_dir = self._make_project_dir(project_id)
        (project_dir / "outputs").mkdir()
        self._add_business_rows(project_id)
        before = self._remaining_rows(project_id)
        self.assertTrue(all(before.values()), before)

        # 参数边界：还在使用中的项目不能彻底删除
        response = self.client.delete(f"/api/projects/{project_id}/purge")
        self.assertEqual(response.status_code, 409)
        self.assertIn("回收站", self._json(response)["msg"])

        deleted = self._json(self.client.delete(f"/api/projects/{project_id}"))["data"]
        trash_dir = self.storage_root / "trash" / deleted["trash_target"]
        self.assertTrue(trash_dir.exists())
        self.assertIn((project_id, True), self._trash_names())

        # 成功
        response = self.client.delete(f"/api/projects/{project_id}/purge")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)["data"]
        self.assertTrue(body["purged"])
        self.assertTrue(body["storage_removed"])
        self.assertEqual(sum(body["removed"].values()), sum(before.values()))
        self.assertFalse(trash_dir.exists())
        self.assertFalse(project_dir.exists())
        self.assertEqual(set(self._remaining_rows(project_id).values()), {0})
        # 留痕：项目行（带软删位）与活动记录都在
        project = db.session.get(Project, project_id)
        self.assertIsNotNone(project.deleted_at)
        events = [
            log.event_type
            for log in ProjectActivityLog.query.filter_by(project_id=project_id).order_by(ProjectActivityLog.id).all()
        ]
        self.assertEqual(events[-1], "project_purged")
        self.assertIn("project_deleted", events)
        # 回收站里不再出现
        self.assertEqual(self._trash_names(), [])

        # 参数边界：已彻底删除的不能恢复、不能再次彻底删除
        response = self.client.post(f"/api/projects/{project_id}/undelete", json={})
        self.assertEqual(response.status_code, 409)
        self.assertIn("彻底删除", self._json(response)["msg"])
        response = self.client.delete(f"/api/projects/{project_id}/purge")
        self.assertEqual(response.status_code, 409)
        self.assertIn("已经彻底删除", self._json(response)["msg"])

        # 无数据：不存在的项目 404；未登录 401
        self.assertEqual(self.client.delete("/api/projects/999999/purge").status_code, 404)
        fresh = self.app.test_client()
        self.assertEqual(fresh.delete(f"/api/projects/{project_id}/purge").status_code, 401)

    def test_purge_clears_rows_even_when_trash_directory_is_gone(self):
        """目录已被人工清掉（生产上 12-03 清过一次回收站）：恢复会报找不到目录，彻底删除照常清数据。"""
        self.login_as_admin()
        project_id = self._create_project("目录已不在回收站")
        self._add_business_rows(project_id)
        self.assertEqual(self.client.delete(f"/api/projects/{project_id}").status_code, 200)
        self.assertEqual((project_id, False), self._trash_names()[0])

        response = self.client.delete(f"/api/projects/{project_id}/purge")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)["data"]
        self.assertTrue(body["purged"])
        self.assertTrue(body["storage_removed"])
        self.assertEqual(set(self._remaining_rows(project_id).values()), {0})

    def _set_status(self, project_id, status):
        project = db.session.get(Project, project_id)
        project.status = status
        db.session.commit()

    def test_every_table_with_project_id_is_classified_for_purge(self):
        """守护：新出现带 project_id 列（或引用成果、空间资源）的表时，必须决定它归"彻底删除时清掉"
        还是"保留"，否则这里失败。"""
        purged = {model.__tablename__ for model in PURGE_DEPENDENT_MODELS}
        expected = {model.__tablename__ for model in PURGE_DEPENDENT_MODELS if "project_id" in model.__table__.c}
        expected |= set(PURGE_KEPT_TABLES) - {"project"}   # project 表自己没有 project_id 列
        actual = {name for name, table in db.metadata.tables.items() if "project_id" in table.c}
        self.assertEqual(expected, actual)
        for column, owner in (("result_id", "classification_results"), ("resource_id", "project_spatial_resource")):
            referencing = {
                name for name, table in db.metadata.tables.items()
                if column in table.c and any(fk.column.table.name == owner for fk in table.c[column].foreign_keys)
            } - {owner}
            self.assertTrue(referencing <= purged, f"引用 {owner} 的表没有归类: {referencing - purged}")
        # 清掉的表里不能有项目行本身，也不能把活动记录清掉
        self.assertNotIn("project", purged)
        self.assertNotIn("project_activity_log", purged)


class TestDatasetClipProductDelete(ProjectManageBase):
    """裁剪/切片产物是登记行独有的文件：删除登记时一并删掉（其它登记仍然只删登记）。"""

    def _add_dataset(self, project_id, file_path, origin):
        dataset = ProjectDataset(
            project_id=project_id,
            dataset_kind="imagery",
            display_name=f"裁剪测试 {origin}",
            file_path=file_path,
            source_format="tif",
            slice_config_json=json.dumps({"origin": origin}),
        )
        db.session.add(dataset)
        db.session.commit()
        return dataset

    def test_deleting_clip_or_slice_registration_removes_its_file(self):
        self.login_as_admin()
        project_id = self._create_project("裁剪产物清理")
        imagery_dir = self.storage_root / "projects" / str(project_id) / "inputs" / "imagery"
        imagery_dir.mkdir(parents=True)
        for origin in ("clip", "slice"):
            key = f"projects/{project_id}/inputs/imagery/{origin}_x.tif"
            (self.storage_root / key).write_bytes(b"II*\x00")
            dataset = self._add_dataset(project_id, key, origin)

            response = self.client.delete(f"/api/projects/{project_id}/datasets/{dataset.id}")
            self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
            self.assertTrue(self._json(response)["data"]["file_removed"])
            self.assertFalse((self.storage_root / key).exists(), origin)

    def test_shared_clip_file_and_files_outside_project_are_kept(self):
        self.login_as_admin()
        project_id = self._create_project("共享与外部文件")
        shared_key = f"projects/{project_id}/inputs/imagery/shared.tif"
        (self.storage_root / shared_key).parent.mkdir(parents=True)
        (self.storage_root / shared_key).write_bytes(b"II*\x00")
        first = self._add_dataset(project_id, shared_key, "slice")
        second = self._add_dataset(project_id, shared_key, "slice")
        incoming_key = self._create_incoming_tif("uploaded-original.tif")
        outside = self._add_dataset(project_id, incoming_key, "clip")

        response = self.client.delete(f"/api/projects/{project_id}/datasets/{first.id}")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("file_removed", self._json(response)["data"])
        self.assertTrue((self.storage_root / shared_key).exists(), "另一条登记还在用这个文件")

        response = self.client.delete(f"/api/projects/{project_id}/datasets/{outside.id}")
        self.assertEqual(response.status_code, 200)
        self.assertTrue((self.storage_root / incoming_key).exists(), "不在本项目裁剪目录里的文件不归登记所有")
        self.assertTrue(ProjectDataset.query.get(second.id) is not None)

    def test_candidates_expose_deletes_file_by_the_same_rule(self):
        """影像管理清单的 deletes_file 与删除登记同判定：裁剪产物 True、共用/外部/普通登记 False、未登记文件 None。"""
        self.login_as_admin()
        project_id = self._create_project("清单删除标记")
        owned_key = f"projects/{project_id}/inputs/imagery/clip_a.tif"
        shared_key = f"projects/{project_id}/inputs/imagery/shared.tif"
        (self.storage_root / owned_key).parent.mkdir(parents=True)
        (self.storage_root / owned_key).write_bytes(b"II*\x00")
        (self.storage_root / shared_key).write_bytes(b"II*\x00")
        incoming_key = self._create_incoming_tif("plain-upload.tif")
        owned = self._add_dataset(project_id, owned_key, "clip")
        self._add_dataset(project_id, shared_key, "slice")
        self._add_dataset(project_id, shared_key, "slice")
        self._add_dataset(project_id, incoming_key, None)

        response = self.client.get(f"/api/projects/{project_id}/imagery/candidates")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        items = self._json(response)["data"]["items"]
        flags = {item["dataset_id"]: item["deletes_file"] for item in items}
        self.assertTrue(flags[owned.id])
        self.assertEqual(
            [value for key, value in flags.items() if key is not None and key != owned.id],
            [False, False, False],
        )
        self.assertTrue(all(value is None for key, value in flags.items() if key is None))

    def test_clip_file_referenced_by_inference_job_is_refused(self):
        self.login_as_admin()
        project_id = self._create_project("被引用的裁剪产物")
        key = f"projects/{project_id}/inputs/imagery/clip_y.tif"
        (self.storage_root / key).parent.mkdir(parents=True)
        (self.storage_root / key).write_bytes(b"II*\x00")
        dataset = self._add_dataset(project_id, key, "clip")
        db.session.add(
            InferenceJob(
                id="job-clip-1", project_id=project_id,
                request_payload_json=json.dumps({"project_id": project_id, "dataset_id": dataset.id}),
            )
        )
        db.session.commit()

        response = self.client.delete(f"/api/projects/{project_id}/datasets/{dataset.id}")
        self.assertEqual(response.status_code, 409)
        self.assertTrue((self.storage_root / key).exists())
        self.assertIsNotNone(ProjectDataset.query.get(dataset.id))


class TestBackupImport(ProjectManageBase):
    def _build_manifest(self, source_project_id, name="迁移项目", dataset_path_prefix=None):
        prefix = dataset_path_prefix or f"projects/{source_project_id}/inputs/imagery"
        return {
            "snapshot_version": 1,
            "project_id": source_project_id,
            "backup_id": 7,
            "summary": {
                "name": name, "region": "大理", "manager": "张三", "remark": "迁移",
                "status": "active", "monitor_start_year": 2023, "monitor_end_year": 2025,
            },
            "mines": [
                {"mine_fid": 101, "mine_name_snapshot": "矿山一", "sort_order": 0},
                {"mine_fid": 102, "sort_order": 1},
            ],
            "datasets": [
                # file_path 必须是本项目根内的路径（收官审查 S1 收口后非法路径整批 422）
                {"dataset_kind": "imagery", "display_name": "影像A",
                 "file_path": f"{prefix}/a.tif"},
            ],
            "exports": [{"format": "geojson", "file_path": "out.geojson"}],
            "activities": [{"event_type": "project_created", "created_at": "2026-01-01T00:00:00"}],
        }

    def test_import_manifest_applies_summary_and_rebuilds_bindings(self):
        self.login_as_admin()
        target = self._create_project("导入目标")
        db.session.add(ProjectMineBinding(project_id=target, mine_fid=555))
        db.session.commit()

        response = self.client.post(
            f"/api/projects/{target}/backups/import",
            json={"manifest": self._build_manifest(
                999, name="迁移后的项目",
                dataset_path_prefix=f"projects/{target}/inputs/imagery",
            )},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        project = db.session.get(Project, target)
        # 项目名称保留目标项目自己的（导入是在新建的项目上做的，用快照里的旧名覆盖会出现同名项目）；
        # 地区等属于快照内容，照常恢复
        self.assertEqual(project.name, "导入目标")
        self.assertEqual(project.region, "大理")
        fids = sorted(b.mine_fid for b in project.mines)
        self.assertEqual(fids, [101, 102])
        kinds = [d.dataset_kind for d in project.datasets]
        self.assertIn("imagery", kinds)
        # 导入来源 manifest 已存档
        imports_dir = self.storage_root / "projects" / str(target) / "imports"
        self.assertTrue(list(imports_dir.glob("manifest_*.json")))
        # 活动只追加一条导入事件；源 manifest 里的活动不重放
        # （project_created 计数保持建项目时的 1，不因导入 +1）
        events = [a.event_type for a in project.activities]
        self.assertIn("project_imported", events)
        self.assertEqual(events.count("project_created"), 1)

    def test_own_downloaded_snapshot_requires_restore_without_changing_imagery(self):
        self.login_as_admin()
        target = self._create_project("原位恢复项目")
        key = self._create_incoming_tif("snapshot-own.tif")
        dataset_id = self.client.post(
            f"/api/projects/{target}/datasets",
            json={"display_name": "原影像", "dataset_kind": "imagery", "storage_key": key},
        ).get_json()["data"]["id"]
        snapshot = self.client.post(f"/api/projects/{target}/backups", json={})
        backup_id = snapshot.get_json()["data"]["id"]
        with self.client.get(f"/api/projects/{target}/backups/{backup_id}/manifest") as download:
            manifest = download.get_json()
        original_bytes = (self.storage_root / key).read_bytes()

        response = self.client.post(
            f"/api/projects/{target}/backups/import", json={"manifest": manifest}
        )

        self.assertEqual(response.status_code, 422, response.get_data(as_text=True))
        self.assertIn("恢复配置", response.get_json()["msg"])
        self.assertEqual(db.session.get(ProjectDataset, dataset_id).file_path, key)
        self.assertEqual((self.storage_root / key).read_bytes(), original_bytes)
        self.assertFalse(any(a.event_type == "project_imported" for a in db.session.get(Project, target).activities))
        assets = self.client.get(f"/api/projects/{target}/assets?type=imagery&status=ready").get_json()["data"]["items"]
        self.assertEqual([asset["source_id"] for asset in assets], [dataset_id])
        restored = self.client.post(f"/api/projects/{target}/backups/{backup_id}/restore", json={})
        self.assertEqual(restored.status_code, 200, restored.get_data(as_text=True))
        self.assertEqual(db.session.get(ProjectDataset, dataset_id).file_path, key)

    def test_import_cannot_replace_ready_imagery_with_missing_target_file(self):
        self.login_as_admin()
        target = self._create_project("已有就绪影像")
        key = self._create_incoming_tif("migration-a.tif")
        dataset_id = self.client.post(
            f"/api/projects/{target}/datasets",
            json={"display_name": "已有影像", "dataset_kind": "imagery", "storage_key": key},
        ).get_json()["data"]["id"]
        saved = self.client.post(f"/api/projects/{target}/backups", json={}).get_json()["data"]
        manifest = self._build_manifest(target, name="外部迁移", dataset_path_prefix="incoming")
        manifest["backup_id"] = saved["id"]
        manifest["datasets"][0].update(file_path=key, source_format="tif")

        response = self.client.post(
            f"/api/projects/{target}/backups/import", json={"manifest": manifest}
        )

        self.assertEqual(response.status_code, 422)
        self.assertIn("就绪影像", response.get_json()["msg"])
        project = db.session.get(Project, target)
        self.assertEqual(project.name, "已有就绪影像")
        self.assertEqual([(row.id, row.file_path) for row in project.datasets], [(dataset_id, key)])
        self.assertFalse((self.storage_root / "projects" / str(target) / "imports").exists())
        target_file = self.storage_root / "projects" / str(target) / "inputs" / "imagery" / "migration-a.tif"
        target_file.parent.mkdir(parents=True, exist_ok=True)
        target_file.write_bytes((self.storage_root / key).read_bytes())
        migrated = self.client.post(
            f"/api/projects/{target}/backups/import", json={"manifest": manifest}
        )
        self.assertEqual(migrated.status_code, 200, migrated.get_data(as_text=True))
        # 导入成功后项目名称仍是目标项目自己的（不被快照里的名字覆盖）
        self.assertEqual(db.session.get(Project, target).name, "已有就绪影像")
        assets = self.client.get(f"/api/projects/{target}/assets?type=imagery&status=ready").get_json()["data"]["items"]
        self.assertEqual([a["name"] for a in assets], ["影像A"])

    def test_import_rejects_dataset_path_outside_project_root(self):
        """收官审查 S1：manifest 直传任意路径曾被原样入库，间接读取服务器任意栅格。"""
        self.login_as_admin()
        target = self._create_project("越界导入目标")
        manifest = self._build_manifest(999, name="越界尝试")
        manifest["datasets"] = [
            {"dataset_kind": "imagery", "display_name": "evil", "file_path": "/etc/passwd"},
        ]
        response = self.client.post(
            f"/api/projects/{target}/backups/import",
            json={"manifest": manifest},
        )
        self.assertEqual(response.status_code, 422)
        self.assertIn("不在本项目存储内", response.get_json()["msg"])

    def test_import_rebases_incoming_and_foreign_project_dataset_keys(self):
        """契约 B（2026-10-24 审查 P2-3）：incoming/ 与他项目键跨环境导入不再
        整批 422 死路，统一重定位到目标项目 inputs/imagery/ 相对键落库。"""
        self.login_as_admin()
        target = self._create_project("重定位目标")
        manifest = self._build_manifest(999)
        manifest["datasets"] = [
            {"dataset_kind": "imagery", "display_name": "上传件", "file_path": "incoming/upload.tif"},
            {"dataset_kind": "imagery", "display_name": "他项目裁剪", "file_path": "projects/999/inputs/imagery/clip_x.tif"},
        ]
        response = self.client.post(
            f"/api/projects/{target}/backups/import",
            json={"manifest": manifest},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        paths = sorted(d.file_path for d in db.session.get(Project, target).datasets)
        self.assertEqual(paths, [
            f"projects/{target}/inputs/imagery/clip_x.tif",
            f"projects/{target}/inputs/imagery/upload.tif",
        ])

    def test_import_rejects_malformed_manifest(self):
        self.login_as_admin()
        target = self._create_project("坏清单目标")
        for bad in (
            {},
            {"snapshot_version": 2, "summary": {}, "mines": [], "datasets": [], "exports": [], "activities": []},
            {"snapshot_version": 1, "summary": {}, "mines": "not-list", "datasets": [], "exports": [], "activities": []},
            {"snapshot_version": 1, "summary": {}, "mines": [{"no_fid": 1}], "datasets": [], "exports": [], "activities": []},
        ):
            response = self.client.post(
                f"/api/projects/{target}/backups/import",
                json={"manifest": bad},
            )
            self.assertEqual(response.status_code, 422, bad)

    def test_import_requires_login(self):
        fresh = self.app.test_client()
        response = fresh.post(
            "/api/projects/1/backups/import",
            json={"manifest": {"snapshot_version": 1}},
        )
        self.assertEqual(response.status_code, 401)

    def test_import_creates_new_identity_with_explicit_dataset_mapping(self):
        """问题3 跨环境规则：导入生成新身份并显式记录 源ID→新ID 映射，
        旧引用不得视为新环境有效引用（映射随事件与导入存档可查）。"""
        self.login_as_admin()
        target = self._create_project("映射目标")
        manifest = self._build_manifest(999, name="映射项目")
        manifest["datasets"] = [
            {"id": 501, "dataset_kind": "imagery", "display_name": "源影像A",
             "file_path": f"projects/{target}/inputs/imagery/map_a.tif"},
            {"id": 502, "dataset_kind": "imagery", "display_name": "源影像B",
             "file_path": f"projects/{target}/inputs/imagery/map_b.tif"},
        ]
        response = self.client.post(
            f"/api/projects/{target}/backups/import",
            json={"manifest": manifest},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        rows = {d.id for d in db.session.get(Project, target).datasets}
        self.assertEqual(len(rows), 2)
        event = (
            ProjectActivityLog.query.filter_by(project_id=target, event_type="project_imported")
            .order_by(ProjectActivityLog.id.desc())
            .first()
        )
        payload = json.loads(event.payload_json)
        mapping = payload["dataset_id_map"]
        self.assertEqual(sorted(mapping), ["501", "502"])
        for source_id, new_id in mapping.items():
            self.assertIn(new_id, rows)
            self.assertNotEqual(int(source_id), new_id, "跨环境导入必须生成新身份")
        # 导入存档携带映射，供追溯新旧引用
        archived = sorted(
            (self.storage_root / "projects" / str(target) / "imports").glob("manifest_*.json")
        )[-1]
        archived_data = json.loads(archived.read_text(encoding="utf-8"))
        self.assertEqual(archived_data["import_result"]["dataset_id_map"], mapping)

    def test_import_keeps_target_dataset_referenced_by_jobs(self):
        """问题3 引用保护同口径：目标项目被推理任务引用的登记不随导入删除。"""
        self.login_as_admin()
        target = self._create_project("引用保护目标")
        referenced = ProjectDataset(
            project_id=target,
            dataset_kind="imagery",
            display_name="目标既有影像",
            file_path=f"projects/{target}/inputs/imagery/keep.tif",
        )
        db.session.add(referenced)
        db.session.flush()
        db.session.add(InferenceJob(
            id="job-import-keep-1",
            project_id=target,
            request_payload_json=json.dumps(
                {"project_id": target, "dataset_id": referenced.id}
            ),
        ))
        db.session.commit()
        response = self.client.post(
            f"/api/projects/{target}/backups/import",
            json={"manifest": self._build_manifest(
                999, dataset_path_prefix=f"projects/{target}/inputs/imagery",
            )},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertIsNotNone(
            db.session.get(ProjectDataset, referenced.id),
            "被任务引用的目标登记必须保留",
        )
        event = (
            ProjectActivityLog.query.filter_by(project_id=target, event_type="project_imported")
            .order_by(ProjectActivityLog.id.desc())
            .first()
        )
        payload = json.loads(event.payload_json)
        self.assertIn(referenced.id, payload["retained_dataset_ids"])


class TestBackupRestoreIdentity(ProjectManageBase):
    """问题3+4（2026-11 审查）：恢复按记录身份原位更新，不删表重建；
    审计只追加；旧快照缺身份时限制恢复范围。"""

    def _register_dataset(self, project_id, display_name, filename):
        return self._json(self.client.post(
            f"/api/projects/{project_id}/datasets",
            json={
                "dataset_kind": "imagery",
                "display_name": display_name,
                "storage_key": self._create_incoming_tif(filename),
            },
        ))["data"]["id"]

    def _make_export_record(self, project_id, artifact="ledger.csv"):
        record = ProjectExportRecord(
            project_id=project_id,
            format="csv",
            file_path=f"projects/{project_id}/exports/pending/{artifact}",
            status="completed",
            request_params_json="{}",
        )
        db.session.add(record)
        db.session.flush()
        export_dir = (
            self.storage_root / "projects" / str(project_id) / "exports" / str(record.id)
        )
        export_dir.mkdir(parents=True, exist_ok=True)
        (export_dir / artifact).write_text("id,name\n1,demo\n", encoding="utf-8")
        db.session.commit()
        return record.id

    def _restore(self, project_id, backup_id):
        response = self.client.post(
            f"/api/projects/{project_id}/backups/{backup_id}/restore", json={}
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return self._json(response)

    def _restore_event_payload(self, project_id):
        event = (
            ProjectActivityLog.query.filter_by(
                project_id=project_id, event_type="backup_restored"
            )
            .order_by(ProjectActivityLog.id.desc())
            .first()
        )
        self.assertIsNotNone(event)
        return json.loads(event.payload_json)

    def test_restore_preserves_identity_and_reference_targets(self):
        self.login_as_admin()
        project_id = self._create_project("身份保留项目")
        dataset_id = self._register_dataset(project_id, "快照时影像", "identity-a.tif")
        export_id = self._make_export_record(project_id)
        db.session.add(InferenceJob(
            id="job-restore-identity-1",
            project_id=project_id,
            request_payload_json=json.dumps(
                {"project_id": project_id, "dataset_id": dataset_id}
            ),
        ))
        db.session.commit()
        backup_id = self._json(self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        ))["data"]["id"]

        # 快照后的演化：改名、新增登记、新增导出
        db.session.get(ProjectDataset, dataset_id).display_name = "快照后改名"
        post_dataset_id = self._register_dataset(project_id, "快照后新增", "identity-b.tif")
        post_export_id = self._make_export_record(project_id, "post.csv")

        self._restore(project_id, backup_id)

        dataset = db.session.get(ProjectDataset, dataset_id)
        self.assertIsNotNone(dataset, "快照时数据集必须保留原身份（不删表重建）")
        self.assertEqual(dataset.display_name, "快照时影像", "快照时记录恢复到快照时刻字段值")
        self.assertIsNotNone(
            db.session.get(ProjectExportRecord, export_id),
            "快照时导出记录是不可变历史，不得删除",
        )
        self.assertIsNotNone(
            db.session.get(ProjectExportRecord, post_export_id),
            "快照后导出记录必须保留",
        )
        artifact = (
            self.storage_root / "projects" / str(project_id)
            / "exports" / str(export_id) / "ledger.csv"
        )
        self.assertTrue(artifact.is_file(), "原导出物理文件必须仍可按原记录 ID 定位下载")
        payload = json.loads(
            db.session.get(InferenceJob, "job-restore-identity-1").request_payload_json
        )
        self.assertIsNotNone(
            db.session.get(ProjectDataset, payload["dataset_id"]),
            "历史任务载荷 dataset_id 必须仍能定位输入",
        )
        self.assertIsNone(
            db.session.get(ProjectDataset, post_dataset_id),
            "快照后新增且未被引用的登记按恢复语义移除",
        )

    def test_restore_keeps_referenced_dataset_added_after_snapshot(self):
        self.login_as_admin()
        project_id = self._create_project("引用保留项目")
        self._register_dataset(project_id, "快照时影像", "keepref-a.tif")
        backup_id = self._json(self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        ))["data"]["id"]

        post_dataset_id = self._register_dataset(project_id, "快照后被引用影像", "keepref-b.tif")
        db.session.add(InferenceJob(
            id="job-restore-keepref-1",
            project_id=project_id,
            request_payload_json=json.dumps(
                {"project_id": project_id, "dataset_id": post_dataset_id}
            ),
        ))
        db.session.commit()

        self._restore(project_id, backup_id)

        self.assertIsNotNone(
            db.session.get(ProjectDataset, post_dataset_id),
            "快照后新增但被任务引用的登记不得删除（引用保护）",
        )
        payload = self._restore_event_payload(project_id)
        self.assertIn(post_dataset_id, payload["retained_referenced_datasets"])

    def test_restore_appends_audit_instead_of_truncating_history(self):
        self.login_as_admin()
        project_id = self._create_project("审计追加项目")
        self._register_dataset(project_id, "快照时影像", "audit-a.tif")
        backup_id = self._json(self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        ))["data"]["id"]

        self._register_dataset(project_id, "快照后新增", "audit-b.tif")
        events_before = [
            a.id for a in ProjectActivityLog.query.filter_by(project_id=project_id).all()
        ]

        self._restore(project_id, backup_id)

        events_after = [
            a.id for a in ProjectActivityLog.query.filter_by(project_id=project_id).all()
        ]
        for activity_id in events_before:
            self.assertIn(activity_id, events_after, "快照后活动不得随恢复消失（审计只追加）")
        payload = self._restore_event_payload(project_id)
        self.assertEqual(payload["backup_id"], backup_id)
        self.assertIn("restored", payload)

    def test_restore_legacy_manifest_limits_scope_without_guessing(self):
        self.login_as_admin()
        project_id = self._create_project("旧快照项目")
        dataset_id = self._register_dataset(project_id, "快照时影像", "legacy-a.tif")
        backup_id = self._json(self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        ))["data"]["id"]

        # 改写为旧版 manifest（序列化不含记录 id），模拟历史快照
        manifest_path = (
            self.storage_root / "projects" / str(project_id)
            / "snapshots" / str(backup_id) / "manifest.json"
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for dataset in manifest["datasets"]:
            dataset.pop("id", None)
        for mine in manifest["mines"]:
            mine.pop("id", None)
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

        db.session.get(Project, project_id).name = "旧快照项目-改名"
        db.session.get(ProjectDataset, dataset_id).display_name = "快照后改名"
        db.session.commit()

        self._restore(project_id, backup_id)

        dataset = db.session.get(ProjectDataset, dataset_id)
        self.assertIsNotNone(dataset)
        self.assertEqual(
            dataset.display_name, "快照后改名",
            "旧快照缺记录身份：不得猜测关联重建，数据集段跳过",
        )
        self.assertEqual(
            db.session.get(Project, project_id).name, "旧快照项目",
            "summary 段仍按快照恢复（限制范围≠拒绝恢复）",
        )
        payload = self._restore_event_payload(project_id)
        self.assertIn("datasets", payload["skipped_sections"])


class TestDeleteServiceDirect(ProjectManageBase):
    """服务层直接调用：ProjectDeleteNotAllowed 异常类型契约。"""

    def test_service_raises_typed_error_for_project_with_running_job(self):
        self.login_as_admin()
        project_id = self._create_project("服务层类型")
        self._add_running_job(project_id)
        with self.assertRaises(ProjectDeleteNotAllowed):
            delete_project(project_id)

    def test_storage_restored_when_commit_fails(self):
        """P2-2（2026-10-24 审查）：目录先移入 trash、DB 软删提交失败时必须把
        目录移回原位——否则项目在列表里活着、数据却进了回收站（半删除态）。"""
        from unittest.mock import patch

        self.login_as_admin()
        project_id = self._create_project("提交失败回滚")
        project_dir = self._make_project_dir(project_id)
        self._archive(project_id)

        with patch(
            "applications.project_hub.service.db.session.commit",
            side_effect=RuntimeError("db down"),
        ):
            response = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 500)

        self.assertTrue(project_dir.exists(), "目录必须回到 projects/ 原位")
        self.assertTrue((project_dir / "marker.txt").is_file())
        self.assertEqual(
            list((self.storage_root / "trash").glob(f"{project_id}_*")),
            [], "trash 不得残留半删除目录",
        )
        self.assertIsNone(db.session.get(Project, project_id).deleted_at)


class TestTimestampSerialization(ProjectManageBase):
    """快照/导出/最新解译时间必须显式带 UTC 标记，与 timeline 口径一致。

    回归背景：DB 为 UTC，此前 backups/exports 经 marshmallow naive dump 丢失时区，
    前端按本地时间解析导致显示早 8 小时（docs/gui-full-audit-20260927.md #1）。
    """

    def test_backup_create_time_matches_timeline_instant(self):
        self.login_as_admin()
        project_id = self._create_project("时间口径回归")
        self._make_project_dir(project_id)
        response = self.client.post(
            f"/api/projects/{project_id}/backups",
            json={"scope": "metadata_index"},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        backup_id = response.get_json()["data"]["id"]

        backups = self.client.get(f"/api/projects/{project_id}/backups").get_json()["data"]["items"]
        item = next(b for b in backups if b["id"] == backup_id)
        self.assertTrue(str(item["create_time"]).endswith("Z"), item["create_time"])

        timeline_body = self.client.get(f"/api/projects/{project_id}/timeline").get_json()["data"]
        timeline = timeline_body.get("items", timeline_body) if isinstance(timeline_body, dict) else timeline_body
        snapshot_event = next(a for a in timeline if a.get("action_code") == "SNAPSHOT_CREATED")
        from datetime import datetime

        backup_at = datetime.fromisoformat(str(item["create_time"]).replace("Z", "+00:00"))
        event_at = datetime.fromisoformat(str(snapshot_event["created_at"]).replace("Z", "+00:00"))
        # 两条记录分别取 utcnow()，允许毫秒级写入间隔，但不允许 8 小时口径漂移
        self.assertLess(abs((backup_at - event_at).total_seconds()), 5)

    def test_export_and_inference_schemas_append_z(self):
        from datetime import datetime

        from applications.schemas.project import (
            ProjectExportRecordSchema,
            ProjectLatestInferenceSchema,
        )

        class _ExportRow:
            id = 1
            format = "geojson"
            status = "succeeded"
            file_path = "projects/9/exports/1/artifact.geojson"
            create_time = datetime(2026, 9, 25, 14, 53, 19)
            update_time = datetime(2026, 9, 25, 14, 53, 20)

        dumped = ProjectExportRecordSchema().dump(_ExportRow())
        self.assertEqual(dumped["create_time"], "2026-09-25T14:53:19Z")
        self.assertEqual(dumped["update_time"], "2026-09-25T14:53:20Z")

        class _InferenceRow:
            job_id = "job-1"
            status = "succeeded"
            create_time = datetime(2026, 9, 25, 14, 53, 19)

        self.assertEqual(
            ProjectLatestInferenceSchema().dump(_InferenceRow())["create_time"],
            "2026-09-25T14:53:19Z",
        )

    def test_utc_datetime_keeps_aware_non_utc_offset_without_z(self):
        # 数据流遍 Low：感知型非 UTC 值须保留原偏移，不得叠加成非法 "...+08:00Z"
        from datetime import datetime, timezone, timedelta

        from applications.schemas.project import ProjectLatestInferenceSchema

        class _Row:
            job_id = "job-2"
            status = "running"
            create_time = datetime(2026, 9, 22, 20, 0, 0, tzinfo=timezone(timedelta(hours=8)))

        dumped = ProjectLatestInferenceSchema().dump(_Row())["create_time"]
        self.assertEqual(dumped, "2026-09-22T20:00:00+08:00")
        self.assertFalse(dumped.endswith("Z"))


if __name__ == "__main__":
    unittest.main()
