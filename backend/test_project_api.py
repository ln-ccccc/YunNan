import base64
import csv
import io
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import event
from sqlalchemy.exc import OperationalError

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications import create_app
from applications.extensions import db
from applications.models.inference_job import InferenceJob
from applications.models.classification_result import ClassificationResult, ClassificationRevision
from applications.models.project import Project, ProjectBackupRecord, ProjectDataset, ProjectExportRecord, ProjectMineBinding
from applications.models.project_spatial import ProjectSpatialResource


class TestProjectAPI(unittest.TestCase):
    def setUp(self):
        self.previous_storage_root = os.environ.get("PROJECT_STORAGE_ROOT")
        self.temp_dir = tempfile.TemporaryDirectory(prefix="project-api-")
        self.addCleanup(self.temp_dir.cleanup)
        self.storage_root = Path(self.temp_dir.name) / "project_storage"
        self.storage_root.mkdir()
        os.environ["PROJECT_STORAGE_ROOT"] = str(self.storage_root)
        self.addCleanup(self._restore_storage_root)
        self.app = create_app("testing")
        self.app.config["PROPAGATE_EXCEPTIONS"] = True
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)
        self.addCleanup(db.drop_all)
        self.addCleanup(db.session.remove)
        db.create_all()

    def _restore_storage_root(self):
        if self.previous_storage_root is None:
            os.environ.pop("PROJECT_STORAGE_ROOT", None)
        else:
            os.environ["PROJECT_STORAGE_ROOT"] = self.previous_storage_root

    def _json(self, response):
        return json.loads(response.data.decode("utf-8"))

    def _timeline_item(self, project_id, event_type):
        response = self.client.get(f"/api/projects/{project_id}/timeline")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        items = self._json(response)["data"]["items"]
        return next(item for item in items if item["event_type"] == event_type)

    def _assert_machine_readable_timeline_item(
        self,
        project_id,
        event_type,
        action_code,
        target_type,
        target_id,
    ):
        item = self._timeline_item(project_id, event_type)
        self.assertEqual(item["action_code"], action_code)
        self.assertEqual(item["actor"], "admin")
        self.assertEqual(
            item["target"],
            {"type": target_type, "id": str(target_id)},
        )
        self.assertEqual(item["result"], "success")
        self.assertIsInstance(item["payload"], dict)
        self.assertEqual(item["created_at"], item["timestamp"])
        return item

    def _create_incoming_tif(self, filename):
        storage_key = f"incoming/{filename}"
        source_path = self.storage_root / storage_key
        source_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_bytes(b"II*\x00")
        return storage_key

    def sync_admin(self, password="Secret123!"):
        os.environ["ADMIN_USERNAME"] = "admin"
        os.environ["ADMIN_PASSWORD"] = password
        self.app.config["ADMIN_USERNAME"] = "admin"
        self.app.config["ADMIN_PASSWORD"] = password
        from applications.auth.service import sync_admin_from_env

        return sync_admin_from_env()

    def login_as_admin(self, password="Secret123!"):
        self.sync_admin(password)
        response = self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": password},
        )
        self.assertEqual(response.status_code, 200)
        return response

    def _create_project(self, name="回归测试项目"):
        response = self.client.post(
            "/api/projects",
            json={
                "name": name,
                "region": "昆明市",
                "manager": "测试管理员",
                "monitor_start_year": 2024,
                "monitor_end_year": 2025,
            },
        )
        self.assertEqual(response.status_code, 200)
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        return body["data"]["id"]

    def _add_legacy_dataset(self, project_id, mine_fid=101, file_path=None):
        dataset = ProjectDataset(
            project_id=project_id,
            dataset_kind="imagery",
            display_name="历史绝对路径影像",
            file_path=file_path or r"C:\\legacy-private\\imagery.tif",
            source_format="tif",
            mine_fid=mine_fid,
            year_start=2024,
            year_end=2024,
            slice_config_json="{}",
        )
        db.session.add(dataset)
        db.session.commit()
        return dataset

    def _export_root(self, project_id, export_id):
        return self.storage_root / "projects" / str(project_id) / "exports" / str(export_id)

    def _read_export_manifest(self, project_id, export_id):
        with (self._export_root(project_id, export_id) / "manifest.json").open(
            "r", encoding="utf-8"
        ) as handle:
            return json.load(handle)

    def _create_project_sibling_link_or_skip(self, link_path, sibling_project_id, sentinel_name):
        sentinel_root = self.storage_root / "projects" / str(sibling_project_id) / sentinel_name
        sentinel_root.mkdir(parents=True, exist_ok=True)
        sentinel = sentinel_root / "sentinel.txt"
        sentinel.write_text("sibling sentinel", encoding="utf-8")
        link_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(sentinel_root, link_path, target_is_directory=True)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"当前 Windows 权限不支持目录 symlink: {exc}")
        self.assertTrue(link_path.is_symlink())
        return sentinel

    def _create_project_sibling_file_link_or_skip(self, link_path, sibling_project_id, sentinel_name):
        sentinel_root = self.storage_root / "projects" / str(sibling_project_id) / sentinel_name
        sentinel_root.mkdir(parents=True, exist_ok=True)
        sentinel = sentinel_root / "sentinel.json"
        sentinel.write_bytes(b"sibling manifest sentinel")
        link_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(sentinel, link_path)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"当前 Windows 权限不支持文件 symlink: {exc}")
        self.assertTrue(link_path.is_symlink())
        return sentinel

    def _add_backup_with_manifest(self, project_id, status, restorable, marker):
        backup = ProjectBackupRecord(
            project_id=project_id,
            scope="metadata_index",
            manifest_path="pending",
            status=status,
            restorable=restorable,
        )
        db.session.add(backup)
        db.session.flush()
        backup.manifest_path = f"projects/{project_id}/snapshots/{backup.id}/manifest.json"
        manifest_path = self.storage_root / Path(backup.manifest_path)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps(
                {
                    "marker": marker,
                    "summary": {"name": "不应恢复此快照", "status": "archived"},
                    "mines": [],
                    "datasets": [],
                    "exports": [],
                    "activities": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        db.session.commit()
        return backup

    def test_project_list_carries_lifecycle_status_alias(self):
        # AGENTS §4：列表 DTO 提供 lifecycle_status 语义化别名，与 status 同值
        self.login_as_admin()
        project_id = self._create_project("别名回归项目")
        response = self.client.get("/api/projects")
        items = self._json(response)["data"]["items"]
        item = next(i for i in items if i["id"] == project_id)
        self.assertIn(item["lifecycle_status"], ("draft", "active", "completed", "archived"))
        self.assertEqual(item["lifecycle_status"], item["status"])

    def test_dataset_registration_is_idempotent_for_same_storage_key(self):
        # 2026-11-13 风险复盘：验收实测脚本重跑同键登记产生重复记录且无删除接口，
        # 同键（含矿山/年份维度）重复登记必须返回既有记录而非新增
        self.login_as_admin()
        project_id = self._json(
            self.client.post(
                "/api/projects",
                json={"name": "登记幂等项目", "monitor_start_year": 2024, "monitor_end_year": 2025},
            )
        )["data"]["id"]
        storage_key = self._create_incoming_tif("idempotent.tif")
        payload = {"dataset_kind": "imagery", "display_name": "首次登记", "storage_key": storage_key}

        first = self._json(
            self.client.post(f"/api/projects/{project_id}/datasets", json=payload)
        )["data"]
        self.assertNotIn("already_registered", first)

        second = self._json(
            self.client.post(
                f"/api/projects/{project_id}/datasets",
                json={**payload, "display_name": "脚本重跑登记"},
            )
        )["data"]
        self.assertEqual(second["id"], first["id"])
        self.assertTrue(second["already_registered"])

        other_year = self._json(
            self.client.post(
                f"/api/projects/{project_id}/datasets",
                json={**payload, "year_start": 2023, "year_end": 2023},
            )
        )["data"]
        self.assertNotEqual(other_year["id"], first["id"])
        self.assertNotIn("already_registered", other_year)

    def test_dataset_delete_contract(self):
        """数据集删除契约四态（2026-11 验收遗留项）：
        成功（登记清除+物理文件保留+活动留痕）/ 无数据（404）/
        参数边界（成果目录 409、被推理任务引用 409、跨项目 404）。"""
        self.login_as_admin()
        project_id = self._create_project("数据集删除项目")
        storage_key = self._create_incoming_tif("deletable.tif")
        dataset_id = self._json(
            self.client.post(
                f"/api/projects/{project_id}/datasets",
                json={"dataset_kind": "imagery", "display_name": "待删影像", "storage_key": storage_key},
            )
        )["data"]["id"]
        # 同一物理文件的第二条登记（不同年份维度）：登记行不拥有文件，
        # 删除任意一条都不得影响另一条与物理文件本身
        shared_id = self._json(
            self.client.post(
                f"/api/projects/{project_id}/datasets",
                json={
                    "dataset_kind": "imagery",
                    "display_name": "共享同一物理文件",
                    "storage_key": storage_key,
                    "year_start": 2023,
                    "year_end": 2023,
                },
            )
        )["data"]["id"]

        # 成功：登记清除、物理文件保留、共享登记不受影响、活动可审计
        response = self.client.delete(f"/api/projects/{project_id}/datasets/{dataset_id}")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)["data"]
        self.assertTrue(body["deleted"])
        self.assertNotIn("file_removed", body)
        self.assertTrue((self.storage_root / storage_key).exists())
        detail = self._json(self.client.get(f"/api/projects/{project_id}"))["data"]
        dataset_ids = [item["id"] for item in detail["datasets"]]
        self.assertNotIn(dataset_id, dataset_ids)
        self.assertIn(shared_id, dataset_ids)
        item = self._timeline_item(project_id, "dataset_deleted")
        self.assertEqual(item["target"]["type"], "dataset")

        # 最后一条登记删除后文件仍保留：登记不等于文件所有权
        response = self.client.delete(f"/api/projects/{project_id}/datasets/{shared_id}")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertTrue((self.storage_root / storage_key).exists())

        # 无数据：重复删除 404
        response = self.client.delete(f"/api/projects/{project_id}/datasets/{dataset_id}")
        self.assertEqual(response.status_code, 404)

        # 参数边界：classification_dir 是推理成果注册形态，409 拒绝
        result_dataset = ProjectDataset(
            project_id=project_id,
            dataset_kind="classification_dir",
            display_name="成果目录",
            file_path="projects/1/outputs/demo",
            source_format="classification_dir",
            slice_config_json="{}",
        )
        db.session.add(result_dataset)
        db.session.commit()
        response = self.client.delete(
            f"/api/projects/{project_id}/datasets/{result_dataset.id}"
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("成果", self._json(response)["msg"])

        # 参数边界：被推理任务引用的影像 409（保留复现与重试输入）
        storage_key2 = self._create_incoming_tif("referenced.tif")
        referenced_id = self._json(
            self.client.post(
                f"/api/projects/{project_id}/datasets",
                json={"dataset_kind": "imagery", "display_name": "被引用影像", "storage_key": storage_key2},
            )
        )["data"]["id"]
        db.session.add(
            InferenceJob(
                id="job-ref-1",
                project_id=project_id,
                request_payload_json=json.dumps({"project_id": project_id, "dataset_id": referenced_id}),
            )
        )
        db.session.commit()
        response = self.client.delete(f"/api/projects/{project_id}/datasets/{referenced_id}")
        self.assertEqual(response.status_code, 409)
        self.assertIn("推理任务", self._json(response)["msg"])

        # 参数边界：不属于该项目的数据集 404
        other_project_id = self._create_project("另一个项目")
        response = self.client.delete(f"/api/projects/{other_project_id}/datasets/{referenced_id}")
        self.assertEqual(response.status_code, 404)

    def test_project_undelete_contract(self):
        """项目恢复契约四态（2026-11 验收遗留：trash 恢复此前只能人工移目录+改库）：
        成功（目录移回+软删位清除+状态保持 archived）/ 无数据（404）/
        参数边界（未删除 409、回收站无目录 409）。"""
        self.login_as_admin()
        project_id = self._create_project("恢复删除项目")
        project_dir = self.storage_root / "projects" / str(project_id)
        project_dir.mkdir(parents=True)
        (project_dir / "datasets").mkdir()
        self.assertEqual(
            self.client.post(f"/api/projects/{project_id}/archive", json={}).status_code, 200
        )
        response = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 200)
        trash_name = self._json(response)["data"]["trash_target"]
        self.assertIsNotNone(trash_name)
        trash_dir = self.storage_root / "trash" / trash_name
        self.assertTrue(trash_dir.exists())
        # 软删后详情 404（deleted_at 过滤）
        self.assertEqual(self.client.get(f"/api/projects/{project_id}").status_code, 404)

        # 成功：undelete 后目录移回、详情可见、生命周期保持 archived
        response = self.client.post(f"/api/projects/{project_id}/undelete", json={})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertTrue(self._json(response)["data"]["restored"])
        self.assertTrue(project_dir.exists())
        self.assertFalse(trash_dir.exists())
        detail = self._json(self.client.get(f"/api/projects/{project_id}"))["data"]
        self.assertEqual(detail["summary"]["status"], "archived")
        self._timeline_item(project_id, "project_undeleted")

        # 参数边界：未删除的项目 undelete 409
        response = self.client.post(f"/api/projects/{project_id}/undelete", json={})
        self.assertEqual(response.status_code, 409)

        # 无数据：不存在的项目 404
        response = self.client.post("/api/projects/999999/undelete", json={})
        self.assertEqual(response.status_code, 404)

        # 参数边界：软删但回收站目录丢失 409（不能只翻 DB 造成半恢复态）
        self.assertEqual(
            self.client.post(f"/api/projects/{project_id}/archive", json={}).status_code, 200
        )
        response = self.client.delete(f"/api/projects/{project_id}")
        self.assertEqual(response.status_code, 200)
        trash_name2 = self._json(response)["data"]["trash_target"]
        (self.storage_root / "trash" / trash_name2).rename(self.storage_root / "trash_moved_aside")
        try:
            response = self.client.post(f"/api/projects/{project_id}/undelete", json={})
            self.assertEqual(response.status_code, 409)
            self.assertIn("回收站", self._json(response)["msg"])
        finally:
            (self.storage_root / "trash_moved_aside").rename(self.storage_root / "trash" / trash_name2)

    def test_project_monitor_years_validate_effective_interval(self):
        self.login_as_admin()
        create = self.client.post("/api/projects", json={
            "name": "倒置年份", "monitor_start_year": 2024, "monitor_end_year": 2023,
        })
        self.assertEqual(create.status_code, 400, create.get_data(as_text=True))
        self.assertIn("开始年份", create.get_json()["msg"])
        self.assertIsNone(Project.query.filter_by(name="倒置年份").first())

        valid = self.client.post("/api/projects", json={
            "name": "同年项目", "monitor_start_year": 2024, "monitor_end_year": 2024,
        })
        self.assertEqual(valid.status_code, 200)
        project_id = valid.get_json()["data"]["id"]
        path = f"/api/projects/{project_id}"
        failed = self.client.patch(path, json={"monitor_end_year": 2023, "remark": "不能部分写入"})
        self.assertEqual(failed.status_code, 400)
        project = db.session.get(Project, project_id)
        self.assertEqual((project.monitor_end_year, project.remark), (2024, None))
        self.assertFalse(any(a.event_type == "project_updated" for a in project.activities))
        self.assertEqual(self.client.patch(path, json={"monitor_end_year": None}).status_code, 200)
        self.assertEqual(self.client.patch(path, json={"monitor_start_year": None}).status_code, 200)

        project.monitor_start_year, project.monitor_end_year = 2024, 2023
        db.session.commit()
        self.assertEqual(self.client.patch(path, json={"remark": "旧项目可维护"}).status_code, 200)
        self.assertEqual(self.client.patch(path, json={"monitor_start_year": 2025}).status_code, 400)
        self.assertEqual(self.client.patch(path, json={"monitor_start_year": 2023}).status_code, 200)

    def test_dataset_registration_requires_safe_incoming_tiff_storage_key(self):
        self.login_as_admin()
        response = self.client.post(
            "/api/projects",
            json={
                "name": "安全数据集项目",
                "monitor_start_year": 2024,
                "monitor_end_year": 2025,
            },
        )
        project_id = self._json(response)["data"]["id"]

        legacy_file_path = self.client.post(
            f"/api/projects/{project_id}/datasets",
            json={
                "dataset_kind": "imagery",
                "display_name": "旧路径影像",
                "file_path": "incoming/legacy.tif",
            },
        )
        self.assertEqual(legacy_file_path.status_code, 422)
        legacy_file_path_body = self._json(legacy_file_path)
        self.assertEqual(legacy_file_path_body["code"], 1)
        self.assertEqual(legacy_file_path_body["msg"], "请使用 storage_key 登记数据文件")

        invalid_payloads = [
            {"storage_key": str(self.storage_root / "incoming" / "absolute.tif")},
            {"storage_key": "../incoming/escape.tif"},
            {"storage_key": "uploads/not-incoming.tif"},
            {"storage_key": "incoming/not-supported.png"},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                response = self.client.post(
                    f"/api/projects/{project_id}/datasets",
                    json={
                        "dataset_kind": "imagery",
                        "display_name": "非法影像",
                        **payload,
                    },
                )
                self.assertEqual(response.status_code, 422)

        storage_key = self._create_incoming_tif("valid-imagery.tif")
        response = self.client.post(
            f"/api/projects/{project_id}/datasets",
            json={
                "dataset_kind": "imagery",
                "display_name": "合法影像",
                "storage_key": storage_key,
            },
        )
        self.assertEqual(response.status_code, 200)
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        registration = body["data"]
        self.assertEqual(registration["asset_id"], f"imagery:{registration['id']}")
        self.assertEqual(registration["status"], "registered")
        self.assertNotIn("file_path", registration)

    def test_dataset_registration_accepts_supported_raster_formats(self):
        self.login_as_admin()
        response = self.client.post(
            "/api/projects",
            json={"name": "多格式影像项目", "monitor_start_year": 2024, "monitor_end_year": 2025},
        )
        project_id = self._json(response)["data"]["id"]

        for filename in ("multi-format.img", "multi-format.jp2", "multi-format.TIFF"):
            with self.subTest(filename=filename):
                storage_key = self._create_incoming_tif(filename)
                response = self.client.post(
                    f"/api/projects/{project_id}/datasets",
                    json={
                        "dataset_kind": "imagery",
                        "display_name": f"多格式影像 {filename}",
                        "storage_key": storage_key,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self._json(response)["code"], 0)

        rejected = self.client.post(
            f"/api/projects/{project_id}/datasets",
            json={
                "dataset_kind": "imagery",
                "display_name": "不支持格式",
                "storage_key": self._create_incoming_tif("multi-format.png"),
            },
        )
        self.assertEqual(rejected.status_code, 422)

    def test_export_and_snapshot_reject_unsupported_request_fields(self):
        self.login_as_admin()
        project_id = self._create_project("请求字段白名单项目")

        cases = (
            (
                f"/api/projects/{project_id}/exports",
                {"format": "csv", "file_path": "D:/private/export.csv"},
                "导出请求包含不支持字段",
            ),
            (
                f"/api/projects/{project_id}/backups",
                {"scope": "metadata_index", "file_path": "D:/private/snapshot.json"},
                "项目配置快照请求包含不支持字段",
            ),
            (
                f"/api/projects/{project_id}/backups",
                {"scope": "full"},
                "当前仅支持 metadata_index 项目配置快照",
            ),
        )
        for path, payload, message in cases:
            with self.subTest(path=path, payload=payload):
                response = self.client.post(path, json=payload)
                body = self._json(response)
                self.assertEqual(response.status_code, 422)
                self.assertFalse(body["success"])
                self.assertEqual(body["msg"], message)

    def test_export_and_snapshot_malformed_body_returns_client_error(self):
        # 2026-10-31 审计 P2：request.json 解析异常不得被 except Exception 吞成
        # 500。按 415/400/422 显式分型（见 project.py _json_object_payload），
        # 且持久层零调用；合法空对象作为对照应到达服务层。
        self.login_as_admin()
        project_id = self._create_project("非法请求体矩阵项目")
        paths = (
            f"/api/projects/{project_id}/exports",
            f"/api/projects/{project_id}/backups",
        )
        cases = (
            ("", "application/json", 400, "带 JSON 头的空 body"),
            ("{", "application/json", 400, "非法 JSON"),
            ("null", "application/json", 422, "JSON null 非对象"),
            ("[1,2]", "application/json", 422, "数组非对象"),
            ('"text"', "application/json", 422, "标量非对象"),
        )
        with patch("applications.api.project.create_export") as export_service, \
                patch("applications.api.project.create_backup") as backup_service:
            for path in paths:
                for raw, content_type, expected_status, description in cases:
                    with self.subTest(path=path, raw=raw, description=description):
                        response = self.client.post(path, data=raw, content_type=content_type)
                        body = self._json(response)
                        self.assertEqual(response.status_code, expected_status)
                        self.assertFalse(body["success"])
                # 非 JSON 媒体类型 → 415
                response = self.client.post(path, data="{}", content_type="text/plain")
                self.assertEqual(response.status_code, 415)
                self.assertFalse(self._json(response)["success"])
            export_service.assert_not_called()
            backup_service.assert_not_called()

            # 对照：合法 JSON 对象应到达服务层（这里 mock 服务返回值）
            export_service.return_value = {"id": 1, "status": "queued"}
            ok = self.client.post(paths[0], json={})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(self._json(ok)["code"], 0)
            export_service.assert_called_once()

    def test_revision_recomputes_revised_stats_and_imagery_roots(self):
        # 2026-10-31 方案 b：保存人工修订后按审校矢量重算占比（球面鞋带）与变化
        # 矩阵（矢量栅格化）回写发布产物；溯源/矩阵接口消费审校口径。同用例覆盖
        # 原始影像受控根并集（incoming/ 命中）与预览字段。
        import numpy as np
        import rasterio
        from rasterio.transform import from_origin

        self.login_as_admin()
        project_id = self._create_project("审校统计口径项目")
        db.session.add(ProjectMineBinding(project_id=project_id, mine_fid=713))
        db.session.commit()

        storage_root = Path(os.environ["PROJECT_STORAGE_ROOT"])
        fid_dir = storage_root / "projects" / str(project_id) / "outputs" / "inference" / "713"
        fid_dir.mkdir(parents=True)
        (fid_dir / "class_ratio_percent.json").write_text(json.dumps({
            "fid": "713",
            "class_names": ["grassland", "forest", "building", "road", "bareground", "water"],
            "years": [2023, 2024],
            "totals": [100, 100],
            "series_percent": {
                "grassland": [30.0, 40.0], "forest": [20.0, 20.0], "building": [10.0, 10.0],
                "road": [5.0, 5.0], "bareground": [15.0, 15.0], "water": [20.0, 10.0],
            },
        }, ensure_ascii=False), encoding="utf-8")
        for year in (2023, 2024):
            data = np.full((10, 10), 255, dtype=np.uint8)
            data[:, :5] = 1  # 林地
            data[:, 5:] = 0  # 草地
            with rasterio.open(
                fid_dir / f"713+{year}_label.tif", "w", driver="GTiff",
                height=10, width=10, count=1, dtype="uint8",
                crs="EPSG:4326", transform=from_origin(100.0, 26.0, 0.001, 0.001), nodata=255,
            ) as dataset:
                dataset.write(data, 1)

        def _fc(first_class):
            return {"type": "FeatureCollection", "features": [
                {"type": "Feature", "properties": {"class_code": first_class, "feature_id": f"auto-1-{first_class}-1"},
                 "geometry": {"type": "Polygon", "coordinates": [[[100.0, 26.0], [100.005, 26.0], [100.005, 25.99], [100.0, 25.99], [100.0, 26.0]]]}},
                {"type": "Feature", "properties": {"class_code": 4, "feature_id": "auto-1-4-1"},
                 "geometry": {"type": "Polygon", "coordinates": [[[100.005, 26.0], [100.01, 26.0], [100.01, 25.99], [100.005, 25.99], [100.005, 26.0]]]}},
            ]}

        roi_geometry = {"type": "Polygon", "coordinates": [
            [[99.9, 25.9], [100.1, 25.9], [100.1, 26.1], [99.9, 26.1], [99.9, 25.9]],
        ]}
        fc_json = json.dumps(_fc(0), ensure_ascii=False)
        for year in (2023, 2024):
            db.session.add(ClassificationResult(
                project_id=project_id, mine_fid=713, year=year,
                inference_job_id=f"job-stats-{year}", model_id="cc-ln/CUGRS", mine_resource_id=1,
                roi_geometry_json=json.dumps(roi_geometry),
                current_feature_collection_json=fc_json,
                auto_feature_collection_json=fc_json,
                current_revision_no=0, feature_count=2, vector_status="ready",
            ))
        db.session.commit()
        # 乐观锁按 v0 基准修订校验 feature_id 归属——自动基线行必须存在
        for result in ClassificationResult.query.filter_by(project_id=project_id).all():
            db.session.add(ClassificationRevision(
                result_id=result.id, revision_no=0, source="auto", author="system",
                feature_count=2, snapshot_path=f"classification-results/{result.id}/auto.geojson",
                feature_collection_json=fc_json,
            ))
        db.session.commit()
        result_2024 = ClassificationResult.query.filter_by(project_id=project_id, year=2024).first()

        # 保存修订：林地左半改为建筑 → 审校栅格与占比随之变化
        revised_fc = _fc(2)
        revised_fc["features"][0]["properties"]["feature_id"] = "auto-1-0-1"
        response = self.client.post(
            f"/api/projects/{project_id}/classification-results/{result_2024.id}/revisions",
            json={"base_revision_no": 0, "feature_collection": revised_fc},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))

        # 推理占比文件不被保存改写（它只有推理发布一个主人）；修订占比存放在修订
        # 自己的 sidecar 里，按 (成果, 版本号) 寻址（2026-11-24 派生统计重构）
        ratio = json.loads((fid_dir / "class_ratio_percent.json").read_text(encoding="utf-8"))
        self.assertNotIn("revised", ratio)
        self.assertAlmostEqual(ratio["series_percent"]["grassland"][1], 40.0, places=1)
        from applications.project_hub.classification_stats import read_revision_stats

        stored = read_revision_stats(project_id, result_2024.id, 1)
        self.assertEqual((stored["result_id"], stored["revision_no"]), (result_2024.id, 1))
        # 两块等面积：建筑/裸地各 50%
        self.assertAlmostEqual(stored["percent"]["building"], 50.0, places=1)
        self.assertAlmostEqual(stored["percent"]["grassland"], 0.0, places=1)

        response = self.client.get(f"/api/projects/{project_id}/mines/713/traceability")
        payload = self._json(response)["data"]
        years = payload["years"]
        year_2024 = next(entry for entry in years if entry["year"] == 2024)
        self.assertAlmostEqual(year_2024["class_ratio_percent"]["building"], 50.0, places=1)
        self.assertEqual(year_2024["class_ratio_area_source"], "vector_shoelace")
        year_2023 = next(entry for entry in years if entry["year"] == 2023)
        # 未修订年份取自动版本（版本 0）的矢量统计（左草右裸各一半），不是掩膜占比文件里的 30%
        self.assertEqual(year_2023["class_ratio_area_source"], "vector_auto")
        self.assertAlmostEqual(year_2023["class_ratio_percent"]["grassland"], 50.0, places=1)
        self.assertEqual(payload["change_matrix_state"], "revised")

        response = self.client.get(f"/api/projects/{project_id}/mines/change-matrix?fid=713")
        matrix = self._json(response)["data"]
        self.assertEqual(matrix["basis"], "revised_vector")
        self.assertTrue(matrix["has_change_matrix"])
        self.assertEqual(matrix["old_year"], 2023)
        self.assertEqual(matrix["new_year"], 2024)
        # 2023 矢量口径（auto，左草右裸）→ 2024 审校（左建筑右裸地）：
        # 草地行 100% 转入建筑列（掩膜口径下这里本是对角 100%，修订被矩阵反映）
        grassland_row = next(row for row in matrix["matrix"] if row["label"] == "grassland")
        self.assertAlmostEqual(grassland_row["values"][matrix["headers"].index("building")], 100.0, places=1)
        bareground_row = next(row for row in matrix["matrix"] if row["label"] == "bareground")
        self.assertAlmostEqual(bareground_row["values"][matrix["headers"].index("bareground")], 100.0, places=1)

        # 原始影像：incoming/ 根命中（方案 A）+ 预览字段（方案 a）
        incoming = storage_root / "incoming"
        incoming.mkdir(exist_ok=True)
        imagery_tif = incoming / "drill_2023.tif"
        imagery_tif.write_bytes(b"II*\x00fake-tiff")
        (fid_dir / "713+2023_src.png").write_bytes(b"\x89PNG-fake")
        job_id = "job-imagery-incoming"
        db.session.add(InferenceJob(
            id=job_id, project_id=project_id, status="succeeded",
            request_payload_json=json.dumps({
                "new_tif_path": str(imagery_tif), "old_tif_path": str(imagery_tif),
                "year": "2023", "mine_fids": [713],
            }),
        ))
        db.session.commit()
        response = self.client.get(f"/api/projects/{project_id}/mines/original-imagery?fid=713")
        items = self._json(response)["data"]["items"]
        self.assertTrue(items, "incoming/ 路径的推理任务应命中原始影像列表")
        entry = next(item for item in items if item["job_id"] == job_id)
        self.assertTrue(entry["file_exists"])
        self.assertTrue(entry["has_preview"])
        self.assertIn("713+2023_src.png", entry["preview_url"])
        response = self.client.get(
            f"/api/projects/{project_id}/mines/original-imagery/{job_id}/download"
        )
        self.assertEqual(response.status_code, 200)

    def test_duplicate_basemap_consumes_upload_stream_without_overwriting(self):
        self.login_as_admin()
        project_id = self._create_project()
        original = self.storage_root / self._create_incoming_tif("duplicate.tif")
        before = original.read_bytes()
        stream = io.BytesIO(b"x" * (1024 * 1024 + 13))
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload?filename=duplicate.tif",
            input_stream=stream, content_type="application/octet-stream",
        )
        self.assertEqual(response.status_code, 409)
        self.assertIn("已存在同名底图", self._json(response)["msg"])
        self.assertEqual(stream.tell(), stream.getbuffer().nbytes)
        self.assertEqual(original.read_bytes(), before)
        self.assertFalse(original.with_suffix(".tif.staging").exists())

    def test_basemap_web_upload_to_candidates(self):
        # 底图网页上传（2026-10-31 方案 A）：octet-stream 流式落盘 incoming/，
        # 即成底图候选（受控存储接口归后端，BFF 仅流式转发）。重名 409、
        # 坏扩展名/路径穿越 400、未登录 401。
        self.login_as_admin()
        project_id = self._create_project("底图上传项目")
        # 合法的小 GeoTIFF（候选注册要过 GDAL 元数据校验，损坏文件会被跳过）
        import io

        import numpy as np
        import rasterio
        from rasterio.transform import from_origin as _from_origin
        buffer = io.BytesIO()
        with rasterio.open(
            buffer, "w", driver="GTiff", height=8, width=8, count=1, dtype="uint8",
            crs="EPSG:4326", transform=_from_origin(100.0, 26.0, 0.001, 0.001),
        ) as dataset:
            dataset.write(np.zeros((8, 8), dtype=np.uint8), 1)
        tif_bytes = buffer.getvalue()

        def upload(name):
            return self.client.post(
                f"/api/projects/{project_id}/spatial/basemap-upload?filename={name}",
                data=tif_bytes,
                headers={"Content-Type": "application/octet-stream"},
            )

        response = upload("my-basemap_2024.tif")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        storage_root = Path(os.environ["PROJECT_STORAGE_ROOT"])
        self.assertTrue((storage_root / "incoming" / "my-basemap_2024.tif").is_file())

        response = self.client.get(f"/api/projects/{project_id}/spatial/basemap-candidates")
        items = self._json(response)["data"]["items"]
        self.assertTrue(any(item["filename"] == "my-basemap_2024.tif" for item in items))

        response = upload("my-basemap_2024.tif")
        self.assertEqual(response.status_code, 409, "重名应返回 409 Conflict")
        # 2026-12-01 界面验收：409 的原因要回显给用户，不能换成“请求数据不合法，请提交正确的 JSON”
        self.assertIn("已存在同名底图", self._json(response)["msg"])
        # 项目 API 惯例：ValueError 走 fail_api 信封
        response = upload("map.exe")
        body = self._json(response)
        self.assertFalse(body["success"])
        self.assertIn("不支持的底图格式", body["msg"])
        response = upload("../../escape.tif")
        body = self._json(response)
        self.assertFalse(body["success"])
        self.assertIn("文件名非法", body["msg"])

        anonymous = self.app.test_client()
        logged_out = anonymous.post(
            f"/api/projects/{project_id}/spatial/basemap-upload?filename=anon.tif",
            data=b"x", headers={"Content-Type": "application/octet-stream"},
        )
        self.assertIn(logged_out.status_code, (301, 302, 401), "未登录不得上传")

    def test_http_exception_reasons_are_passed_through(self):
        """空间/项目接口的 HTTPException 收口：服务层写明的原因回显，其余用统一文案。"""
        from werkzeug.exceptions import BadRequest, Conflict, NotFound, RequestEntityTooLarge, UnsupportedMediaType

        from applications.api.project import _project_hub_failure_response, _spatial_failure_response

        generic = "请求数据不合法，请提交正确的 JSON"
        specific = [
            (Conflict("incoming/ 已存在同名底图，请重命名后重试"), 409, "已存在同名底图"),
            (RequestEntityTooLarge("底图文件超过 15GB 上限"), 413, "底图文件超过 15GB 上限"),
        ]
        for error, status, text in specific:
            for failure_response in (_spatial_failure_response, _project_hub_failure_response):
                with self.subTest(mapper=failure_response.__name__, status=status):
                    response, code = failure_response(error, "底图上传失败", 1)
                    self.assertEqual(code, status)
                    self.assertEqual(self._json(response)["msg"], error.description)
                    self.assertIn(text, error.description)
        # 请求体解析问题与框架默认描述不回显
        for error, status in ((BadRequest(), 400), (UnsupportedMediaType(), 415), (NotFound(), 404)):
            with self.subTest(mapper="spatial", status=status):
                response, code = _spatial_failure_response(error, "x", 1)
                self.assertEqual(code, status)
                self.assertEqual(self._json(response)["msg"], generic)

    def test_project_workflow_crud_binding_dataset_timeline_and_status(self):
        self.login_as_admin()
        response = self.client.post(
            "/api/projects",
            json={
                "name": "大理一期监测",
                "region": "大理州",
                "manager": "张三",
                "remark": "一期项目",
                "monitor_start_year": 2024,
                "monitor_end_year": 2025,
            },
        )
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        project_id = body["data"]["id"]

        response = self.client.get("/api/projects")
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        self.assertEqual(len(body["data"]["items"]), 1)
        self.assertEqual(body["data"]["items"][0]["mine_count"], 0)
        self.assertEqual(body["data"]["items"][0]["dataset_count"], 0)

        response = self.client.put(
            f"/api/projects/{project_id}/mines",
            json={
                "mines": [
                    {
                        "mine_fid": 101,
                        "mine_name_snapshot": "大理矿山A",
                        "city_snapshot": "大理市",
                        "area_snapshot": 12.5,
                        "status_snapshot": "待治理",
                        "sort_order": 1,
                    },
                    {
                        "mine_fid": 102,
                        "mine_name_snapshot": "大理矿山B",
                        "city_snapshot": "祥云县",
                        "area_snapshot": 9.8,
                        "status_snapshot": "已治理",
                        "sort_order": 2,
                    },
                ]
            },
        )
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["data"]["mine_count"], 2)

        response = self.client.post(
            f"/api/projects/{project_id}/datasets",
            json={
                "dataset_kind": "imagery",
                "display_name": "2024年春季影像",
                "storage_key": self._create_incoming_tif("workflow-imagery-2024.tif"),
                "mine_fid": 101,
                "year_start": 2024,
                "year_end": 2024,
                "slice_config_json": {"slice_size": 1024, "padding": 64},
            },
        )
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        dataset_id = body["data"]["id"]

        response = self.client.get(f"/api/projects/{project_id}")
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        detail = body["data"]
        self.assertEqual(detail["summary"]["id"], project_id)
        self.assertEqual(detail["summary"]["mine_count"], 2)
        self.assertEqual(detail["summary"]["dataset_count"], 1)
        self.assertEqual(len(detail["mines"]), 2)
        self.assertEqual(len(detail["datasets"]), 1)
        self.assertEqual(detail["datasets"][0]["id"], dataset_id)
        self.assertIn("recent_activity", detail)
        self.assertGreaterEqual(len(detail["recent_activity"]), 3)

        response = self.client.get(f"/api/projects/{project_id}/timeline")
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        timeline = body["data"]["items"]
        self.assertGreaterEqual(len(timeline), 3)
        self.assertIn("dataset_created", {item["event_type"] for item in timeline})

        response = self.client.post(f"/api/projects/{project_id}/archive", json={})
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["data"]["status"], "archived")
        response = self.client.get(f"/api/projects/{project_id}")
        self.assertEqual(self._json(response)["data"]["summary"]["status"], "archived")

        response = self.client.post(f"/api/projects/{project_id}/restore", json={})
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["data"]["status"], "active")
        response = self.client.get(f"/api/projects/{project_id}")
        self.assertEqual(self._json(response)["data"]["summary"]["status"], "active")

    def test_timeline_normalizes_project_data_export_and_snapshot_activities(self):
        self.login_as_admin()
        project_id = self._create_project("审计活动项目")

        response = self.client.patch(
            f"/api/projects/{project_id}",
            json={"remark": "更新后的审计说明"},
        )
        self.assertEqual(response.status_code, 200)

        response = self.client.post(
            f"/api/projects/{project_id}/datasets",
            json={
                "dataset_kind": "imagery",
                "display_name": "审计影像",
                "storage_key": self._create_incoming_tif("audit-imagery.tif"),
            },
        )
        self.assertEqual(response.status_code, 200)
        dataset_id = self._json(response)["data"]["id"]

        response = self.client.post(
            f"/api/projects/{project_id}/exports",
            json={"format": "csv"},
        )
        self.assertEqual(response.status_code, 200)
        export_id = self._json(response)["data"]["id"]

        response = self.client.post(
            f"/api/projects/{project_id}/backups",
            json={"scope": "metadata_index"},
        )
        self.assertEqual(response.status_code, 200)
        backup_id = self._json(response)["data"]["id"]

        for event_type, action_code, target_type, target_id in (
            ("project_created", "PROJECT_CREATED", "project", project_id),
            ("project_updated", "PROJECT_UPDATED", "project", project_id),
            ("dataset_created", "DATASET_REGISTERED", "dataset", dataset_id),
            ("export_created", "EXPORT_CREATED", "export", export_id),
            ("backup_created", "SNAPSHOT_CREATED", "snapshot", backup_id),
        ):
            with self.subTest(event_type=event_type):
                self._assert_machine_readable_timeline_item(
                    project_id,
                    event_type,
                    action_code,
                    target_type,
                    target_id,
                )

        response = self.client.post(
            f"/api/projects/{project_id}/backups/{backup_id}/restore",
            json={},
        )
        self.assertEqual(response.status_code, 200)
        self._assert_machine_readable_timeline_item(
            project_id,
            "backup_restored",
            "SNAPSHOT_RESTORED",
            "snapshot",
            backup_id,
        )

    def test_spatial_register_route_forwards_session_actor(self):
        self.login_as_admin()
        project_id = self._create_project("空间活动操作者项目")

        with patch(
            "applications.api.project.register_basemap",
            return_value={"resource": {"id": 1}, "job": {"id": "job-1"}},
        ) as register_basemap_mock:
            response = self.client.post(
                f"/api/projects/{project_id}/spatial/basemaps",
                json={"candidate": "incoming/audit-basemap.tif"},
            )

        self.assertEqual(response.status_code, 200)
        # max_zoom 不传时转发 None：由服务层按影像原生分辨率决定（2026-12-01，原先写死 15 级）
        register_basemap_mock.assert_called_once_with(
            project_id,
            "incoming/audit-basemap.tif",
            8,
            None,
            actor="admin",
        )

        with patch(
            "applications.api.project.register_basemap",
            return_value={"resource": {"id": 2}, "job": {"id": "job-2"}},
        ) as register_basemap_mock:
            explicit = self.client.post(
                f"/api/projects/{project_id}/spatial/basemaps",
                json={"candidate": "incoming/audit-basemap.tif", "min_zoom": 10, "max_zoom": 17},
            )
            rejected = self.client.post(
                f"/api/projects/{project_id}/spatial/basemaps",
                json={"candidate": "incoming/audit-basemap.tif", "max_zoom": "17"},
            )

        self.assertEqual(explicit.status_code, 200)
        register_basemap_mock.assert_called_once_with(
            project_id, "incoming/audit-basemap.tif", 10, 17, actor="admin",
        )
        self.assertEqual(rejected.status_code, 422, "max_zoom 不是整数应被拒绝")

    def _seed_spatial_job(self, project_id, status):
        """造一个带资源的空间任务，用于 retry/cancel 契约测试。"""
        import uuid as uuid_module

        from applications.models.project_spatial import ProjectSpatialJob, ProjectSpatialResource

        resource = ProjectSpatialResource(
            project_id=project_id,
            resource_type="basemap",
            # (project_id, resource_type, version) 有唯一约束，多次造数递增版本
            version=ProjectSpatialResource.query.filter_by(
                project_id=project_id, resource_type="basemap"
            ).count()
            + 1,
            status="failed" if status == "failed" else "pending",
            source_path=f"projects/{project_id}/basemap/base.tif",
            source_format="tif",
        )
        db.session.add(resource)
        db.session.flush()
        job = ProjectSpatialJob(
            id=str(uuid_module.uuid4()),
            project_id=project_id,
            resource_id=resource.id,
            job_type="basemap_tiles",
            status=status,
            stage="queued",
        )
        db.session.add(job)
        db.session.commit()
        return job

    def test_spatial_job_retry_contract_four_states(self):
        """契约四态：成功（failed 任务重入队）/ 无数据（任务不存在）/ 失败（服务异常脱敏）。"""
        self.login_as_admin()
        project_id = self._create_project("空间任务重试契约项目")

        # 成功：失败任务重试后回到 queued
        job = self._seed_spatial_job(project_id, "failed")
        response = self.client.post(f"/api/projects/{project_id}/spatial/jobs/{job.id}/retry")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)
        self.assertTrue(body["success"])
        self.assertEqual(body["data"]["status"], "queued")

        # 无数据：不存在的任务返回业务失败文案
        response = self.client.post(f"/api/projects/{project_id}/spatial/jobs/missing-job-id/retry")
        body = self._json(response)
        self.assertFalse(body["success"])
        self.assertIn("空间处理任务不存在", body["msg"])

        # 参数语义错误：非终态任务不允许重试
        running_job = self._seed_spatial_job(project_id, "queued")
        response = self.client.post(f"/api/projects/{project_id}/spatial/jobs/{running_job.id}/retry")
        body = self._json(response)
        self.assertFalse(body["success"])
        self.assertIn("只有失败或已取消的任务可以重试", body["msg"])

        # 失败：服务内部异常不回显物理路径
        private_path = self.storage_root / "private" / "tiles"
        with patch(
            "applications.api.project.retry_spatial_job",
            side_effect=PermissionError(f"无法读取 {private_path}"),
        ):
            response = self.client.post(f"/api/projects/{project_id}/spatial/jobs/{job.id}/retry")
        body = self._json(response)
        self.assertEqual(response.status_code, 500)
        self.assertFalse(body["success"])
        self.assertNotIn(str(self.storage_root), body["msg"])

    def test_spatial_job_cancel_contract_four_states(self):
        self.login_as_admin()
        project_id = self._create_project("空间任务取消契约项目")

        # 成功：queued 任务直接置为 cancelled
        job = self._seed_spatial_job(project_id, "queued")
        response = self.client.post(f"/api/projects/{project_id}/spatial/jobs/{job.id}/cancel")
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)
        self.assertTrue(body["success"])
        self.assertEqual(body["data"]["status"], "cancelled")

        # 无数据：不存在的任务
        response = self.client.post(f"/api/projects/{project_id}/spatial/jobs/missing-job-id/cancel")
        body = self._json(response)
        self.assertFalse(body["success"])
        self.assertIn("空间处理任务不存在", body["msg"])

        # 语义错误：已终态任务不能再取消（幂等边界）
        response = self.client.post(f"/api/projects/{project_id}/spatial/jobs/{job.id}/cancel")
        body = self._json(response)
        self.assertFalse(body["success"])
        self.assertIn("任务已经结束", body["msg"])

        # 失败：服务异常脱敏
        with patch(
            "applications.api.project.cancel_spatial_job",
            side_effect=PermissionError("disk error /secret/path"),
        ):
            response = self.client.post(f"/api/projects/{project_id}/spatial/jobs/{job.id}/cancel")
        body = self._json(response)
        self.assertEqual(response.status_code, 500)
        self.assertFalse(body["success"])
        self.assertNotIn("/secret/path", body["msg"])

    def test_spatial_route_hides_unexpected_storage_error(self):
        self.login_as_admin()
        project_id = self._create_project("空间异常脱敏项目")
        private_path = self.storage_root / "private" / "candidate.tif"

        with patch(
            "applications.api.project.list_basemap_candidates",
            side_effect=PermissionError(f"无法读取 {private_path}"),
        ):
            response = self.client.get(
                f"/api/projects/{project_id}/spatial/basemap-candidates"
            )

        body = self._json(response)
        self.assertEqual(response.status_code, 500)
        self.assertFalse(body["success"])
        self.assertEqual(body["msg"], "底图候选读取失败，请检查服务日志")
        self.assertNotIn(str(self.storage_root), body["msg"])

    def test_project_update_hides_unexpected_storage_error(self):
        self.login_as_admin()
        project_id = self._create_project("项目更新异常脱敏项目")
        private_path = self.storage_root / "private" / "project.json"

        with patch(
            "applications.api.project.update_project",
            side_effect=PermissionError(f"无法写入 {private_path}"),
        ):
            response = self.client.patch(
                f"/api/projects/{project_id}", json={"name": "不会保存"}
            )

        body = self._json(response)
        self.assertEqual(response.status_code, 500)
        self.assertFalse(body["success"])
        self.assertEqual(body["msg"], "项目更新失败，请检查服务日志")
        self.assertNotIn(str(self.storage_root), body["msg"])

    def test_project_export_and_backup_restore(self):
        self.login_as_admin()
        response = self.client.post(
            "/api/projects",
            json={
                "name": "曲靖项目",
                "region": "曲靖市",
                "manager": "李四",
                "monitor_start_year": 2023,
                "monitor_end_year": 2025,
            },
        )
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        project_id = body["data"]["id"]

        self.client.put(
            f"/api/projects/{project_id}/mines",
            json={
                "mines": [
                    {
                        "mine_fid": 201,
                        "mine_name_snapshot": "曲靖矿山A",
                        "city_snapshot": "麒麟区",
                        "area_snapshot": 4.2,
                        "status_snapshot": "待治理",
                        "sort_order": 1,
                    }
                ]
            },
        )

        response = self.client.post(
            f"/api/projects/{project_id}/datasets",
            json={
                "dataset_kind": "imagery",
                "display_name": "2025年遥感影像",
                "storage_key": self._create_incoming_tif("export-imagery-2025.tif"),
                "mine_fid": 201,
                "year_start": 2024,
                "year_end": 2025,
                "slice_config_json": {},
            },
        )
        body = self._json(response)
        dataset_id = body["data"]["id"]

        mine_resource_path = f"projects/{project_id}/mines/1/mines.geojson"
        normalized_mine_path = self.storage_root / mine_resource_path
        normalized_mine_path.parent.mkdir(parents=True, exist_ok=True)
        normalized_mine_path.write_text(
            json.dumps(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [[[100.0, 25.0], [100.1, 25.0], [100.1, 25.1], [100.0, 25.1], [100.0, 25.0]]],
                            },
                            "properties": {"OBJECTID": 201, "name": "曲靖矿山A"},
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        db.session.add(
            ProjectSpatialResource(
                project_id=project_id,
                resource_type="mine_vector",
                version=1,
                status="active",
                source_path=mine_resource_path,
                normalized_path=mine_resource_path,
                source_format="geojson",
            )
        )
        db.session.commit()

        response = self.client.post(
            f"/api/projects/{project_id}/exports",
            json={"format": "geojson"},
        )
        self.assertEqual(response.status_code, 200)
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        geojson_export = body["data"]
        geojson_export_id = geojson_export["id"]
        self.assertIn("artifact_name", geojson_export)
        self.assertNotIn("file_path", geojson_export)
        self.assertNotIn("output_dir", geojson_export)
        geojson_export_root = (
            self.storage_root
            / "projects"
            / str(project_id)
            / "exports"
            / str(geojson_export_id)
        )
        self.assertEqual(Path(geojson_export["artifact_name"]).name, geojson_export["artifact_name"])
        self.assertTrue((geojson_export_root / geojson_export["artifact_name"]).is_file())
        self.assertTrue((geojson_export_root / "manifest.json").is_file())
        with (geojson_export_root / geojson_export["artifact_name"]).open("r", encoding="utf-8") as handle:
            automatic_geojson = json.load(handle)
        automatic_properties = automatic_geojson["features"][0]["properties"]
        self.assertEqual(automatic_properties["project_id"], project_id)
        self.assertEqual(automatic_properties["mine_fid"], 201)
        self.assertEqual(automatic_properties["mine_name"], "曲靖矿山A")
        self.assertEqual(automatic_properties["dataset_id"], dataset_id)
        self.assertEqual(automatic_properties["result_type"], "imagery")
        self.assertEqual(automatic_properties["year_start"], 2024)
        self.assertEqual(automatic_properties["year_end"], 2025)

        response = self.client.post(
            f"/api/projects/{project_id}/exports",
            json={"format": "csv"},
        )
        self.assertEqual(response.status_code, 200)
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        csv_export = body["data"]
        csv_export_id = csv_export["id"]
        self.assertIn("artifact_name", csv_export)
        self.assertNotIn("file_path", csv_export)
        self.assertNotIn("output_dir", csv_export)
        csv_export_root = (
            self.storage_root
            / "projects"
            / str(project_id)
            / "exports"
            / str(csv_export_id)
        )
        self.assertEqual(Path(csv_export["artifact_name"]).name, csv_export["artifact_name"])
        self.assertTrue((csv_export_root / csv_export["artifact_name"]).is_file())
        self.assertTrue((csv_export_root / "manifest.json").is_file())

        rejected_export = self.client.post(
            f"/api/projects/{project_id}/exports",
            json={"format": "csv", "output_dir": str(Path(self.temp_dir.name) / "caller-selected")},
        )
        self.assertEqual(rejected_export.status_code, 422)
        rejected_export_body = self._json(rejected_export)
        self.assertEqual(rejected_export_body["code"], 1)
        self.assertEqual(rejected_export_body["msg"], "不支持指定服务端输出目录，请移除 output_dir")

        response = self.client.get(f"/api/projects/{project_id}/exports")
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        self.assertEqual(len(body["data"]["items"]), 2)
        for item in body["data"]["items"]:
            self.assertIn("artifact_name", item)
            self.assertNotIn("file_path", item)
            self.assertNotIn("output_dir", item)

        response = self.client.post(
            f"/api/projects/{project_id}/backups",
            json={"scope": "metadata_index"},
        )
        self.assertEqual(response.status_code, 200)
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        backup = body["data"]
        backup_id = backup["id"]
        self.assertEqual(backup["snapshot_name"], "项目配置快照")
        self.assertNotIn("manifest_path", backup)
        self.assertTrue(
            (
                self.storage_root
                / "projects"
                / str(project_id)
                / "snapshots"
                / str(backup_id)
                / "manifest.json"
            ).is_file()
        )

        rejected_backup = self.client.post(
            f"/api/projects/{project_id}/backups",
            json={"scope": "metadata_index", "output_dir": str(Path(self.temp_dir.name) / "caller-selected")},
        )
        self.assertEqual(rejected_backup.status_code, 422)
        rejected_backup_body = self._json(rejected_backup)
        self.assertEqual(rejected_backup_body["code"], 1)
        self.assertEqual(rejected_backup_body["msg"], "不支持指定服务端输出目录，请移除 output_dir")

        response = self.client.get(f"/api/projects/{project_id}/backups")
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        self.assertEqual(len(body["data"]["items"]), 1)
        self.assertEqual(body["data"]["items"][0]["snapshot_name"], "项目配置快照")
        self.assertNotIn("manifest_path", body["data"]["items"][0])

        response = self.client.patch(
            f"/api/projects/{project_id}",
            json={"name": "曲靖项目-已改名", "remark": "restore-target"},
        )
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["data"]["name"], "曲靖项目-已改名")

        response = self.client.post(f"/api/projects/{project_id}/archive", json={})
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["data"]["status"], "archived")

        response = self.client.post(f"/api/projects/{project_id}/backups/{backup_id}/restore", json={})
        body = self._json(response)
        self.assertEqual(body["code"], 0)
        restored = body["data"]
        self.assertEqual(restored["project_id"], project_id)
        self.assertEqual(restored["summary"]["name"], "曲靖项目")
        self.assertEqual(restored["lifecycle_status"], "active")
        self.assertNotIn("datasets", restored)
        self.assertNotIn("exports", restored)
        self.assertNotIn("backups", restored)
        self.assertNotIn("file_path", json.dumps(restored, ensure_ascii=False))
        self.assertNotIn(str(self.storage_root), json.dumps(restored, ensure_ascii=False))

    def test_dataset_registration_rejects_normalized_or_windows_escape_storage_key(self):
        self.login_as_admin()
        project_id = self._create_project("数据集路径校验项目")
        self._create_incoming_tif("valid.tif")

        for storage_key in (
            "incoming/sub/../valid.tif",
            r"incoming\sub\..\valid.tif",
        ):
            with self.subTest(storage_key=storage_key):
                response = self.client.post(
                    f"/api/projects/{project_id}/datasets",
                    json={
                        "dataset_kind": "imagery",
                        "display_name": "越界影像",
                        "storage_key": storage_key,
                    },
                )
                self.assertEqual(response.status_code, 422)
                body = self._json(response)
                self.assertFalse(body["success"])
                self.assertEqual(body["code"], 1)

    def test_xlsx_export_builds_project_ledger_workbook(self):
        self.login_as_admin()
        project_id = self._create_project("台账导出项目")

        response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "xlsx"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["code"], 0)
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="xlsx").one()
        artifact_path = self.storage_root / Path(record.file_path)
        self.assertTrue(artifact_path.is_file())
        self.assertEqual(artifact_path.read_bytes()[:2], b"PK")
        manifest = self._read_export_manifest(project_id, record.id)
        self.assertEqual(manifest["format"], "xlsx")
        self.assertEqual(record.status, "completed")

        from openpyxl import load_workbook

        workbook = load_workbook(artifact_path)
        header = [cell.value for cell in workbook["推理成果台账"][1]]
        self.assertIn("推理耗时(秒)", header)
        self.assertIn("总耗时(秒)", header)
        # 台账时间口径：UTC 统一转北京时间并标注列头，与平台页面显示无 8 小时差
        self.assertIn("生成时间(北京时间)", header)
        # 值级断言：固定 seed 的 create_time（UTC naive）+8h 后的字符串必须逐字一致
        from datetime import datetime as _dt

        from applications.models.classification_result import ClassificationResult as _CR

        seeded = _CR(
            project_id=project_id, mine_fid=313, year=2024,
            inference_job_id="job-ledger-time", model_id="cc-ln/CUGRS",
            mine_resource_id=1, current_feature_collection_json=None,
            vector_status="ready", feature_count=0,
            create_time=_dt(2026, 9, 1, 0, 30, 0),  # UTC naive
        )
        db.session.add(seeded)
        db.session.commit()
        self.client.post(f"/api/projects/{project_id}/exports", json={"format": "xlsx"})
        from openpyxl import load_workbook as _load

        record2 = ProjectExportRecord.query.filter_by(project_id=project_id, format="xlsx").order_by(ProjectExportRecord.id.desc()).first()
        wb2 = _load(self.storage_root / Path(record2.file_path))
        times = {
            row[6]
            for row in wb2["推理成果台账"].iter_rows(min_row=2, values_only=True)
            if row[1] == 313
        }
        self.assertIn("2026-09-01 08:30:00", times)  # UTC 00:30 → 北京 08:30

    def test_xlsx_export_tolerates_vector_failed_result_with_null_collection(self):
        """回归：vector_failed 成果的 current_feature_collection_json 为 NULL，
        台账导出曾因 json.loads("null")->None.get(...) 抛 AttributeError 整单失败。"""
        self.login_as_admin()
        project_id = self._create_project("台账含矢量化失败成果项目")
        from applications.models.classification_result import ClassificationResult

        db.session.add(
            ClassificationResult(
                project_id=project_id,
                mine_fid=101,
                year=2024,
                inference_job_id="job-ledger-null",
                model_id="cc-ln/CUGRS",
                mine_resource_id=1,
                current_feature_collection_json=None,
                vector_status="vector_failed",
                vector_error="auto vectorization failed",
            )
        )
        db.session.commit()

        response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "xlsx"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(self._json(response)["code"], 0)
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="xlsx").one()
        self.assertEqual(record.status, "completed")

        from openpyxl import load_workbook

        workbook = load_workbook(self.storage_root / Path(record.file_path))
        statuses = [row[3] for row in workbook["推理成果台账"].iter_rows(min_row=2, values_only=True)]
        self.assertIn("矢量失败", statuses)

    def test_csv_export_roundtrip_keeps_project_wide_and_unbound_datasets(self):
        self.login_as_admin()
        for with_mines in (False, True):
            with self.subTest(with_mines=with_mines):
                project_id = self._create_project("CSV 年度台账")
                if with_mines:
                    for fid in (101, 102):
                        db.session.add(ProjectMineBinding(project_id=project_id, mine_fid=fid))
                rows = [(None, 2024)] + ([(101, 2023), (999, 2022)] if with_mines else [])
                datasets = [
                    ProjectDataset(
                        project_id=project_id, dataset_kind="imagery", display_name=f"影像 {year}",
                        mine_fid=fid, year_start=year, year_end=year, file_path=f"incoming/{year}.tif",
                    )
                    for fid, year in rows
                ]
                db.session.add_all(datasets)
                db.session.commit()
                reply = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})
                self.assertEqual(reply.status_code, 200)
                record = ProjectExportRecord.query.filter_by(project_id=project_id, format="csv").one()
                content = (self.storage_root / record.file_path).read_bytes()
                self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
                written = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
                data_rows = [row for row in written if row["dataset_id"]]
                self.assertCountEqual(
                    [(row["dataset_id"], row["mine_fid"], row["year_start"]) for row in data_rows],
                    [(str(dataset.id), "" if fid is None else str(fid), str(year)) for dataset, (fid, year) in zip(datasets, rows)],
                )
                if with_mines:
                    self.assertIn(("102", ""), [(row["mine_fid"], row["dataset_id"]) for row in written])
                manifest = self._read_export_manifest(project_id, record.id)
                self.assertCountEqual(manifest["source_asset_ids"], [f'imagery:{r["dataset_id"]}' for r in data_rows])

    def test_csv_export_never_contains_legacy_dataset_file_path(self):
        self.login_as_admin()
        project_id = self._create_project("CSV 隐私回归项目")
        self.client.put(
            f"/api/projects/{project_id}/mines",
            json={"mines": [{"mine_fid": 101, "mine_name_snapshot": "矿山 A", "sort_order": 0}]},
        )
        legacy_dataset = self._add_legacy_dataset(project_id)

        response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["code"], 0)
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="csv").one()
        csv_content = (self.storage_root / Path(record.file_path)).read_text(encoding="utf-8-sig")
        self.assertNotIn("file_path", csv_content)
        self.assertNotIn(legacy_dataset.file_path, csv_content)

    def test_csv_export_manifest_tracks_project_dataset_with_stable_asset_id(self):
        self.login_as_admin()
        project_id = self._create_project("CSV 追溯回归项目")
        dataset = self._add_legacy_dataset(project_id)

        response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["code"], 0)
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="csv").one()
        manifest = self._read_export_manifest(project_id, record.id)
        asset_id = f"imagery:{dataset.id}"
        self.assertEqual(manifest["source_asset_ids"], [asset_id])
        self.assertEqual(manifest["source_versions"], {asset_id: 1})

    def test_geojson_export_does_not_trace_foreign_project_dataset(self):
        self.login_as_admin()
        project_id = self._create_project("本项目")
        foreign_project_id = self._create_project("其他项目")
        foreign_dataset = self._add_legacy_dataset(foreign_project_id)
        feature = {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[100.0, 25.0], [100.1, 25.0], [100.1, 25.1], [100.0, 25.1], [100.0, 25.0]]],
            },
            "properties": {
                "project_id": foreign_project_id,
                "dataset_id": foreign_dataset.id,
                "file_path": "D:/private/foreign.tif",
                "metadata": [[{"manifest_path": "D:/private/manifest.json", "label": "保留"}]],
                "custom_label": "保留的业务属性",
            },
        }

        response = self.client.post(
            f"/api/projects/{project_id}/exports",
            json={"format": "geojson", "features": [feature]},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["code"], 0)
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="geojson").one()
        manifest = self._read_export_manifest(project_id, record.id)
        self.assertEqual(manifest["source_asset_ids"], [])
        self.assertEqual(manifest["source_versions"], {})
        with (self._export_root(project_id, record.id) / "artifact.geojson").open("r", encoding="utf-8") as handle:
            artifact = json.load(handle)
        artifact_properties = artifact["features"][0]["properties"]
        self.assertEqual(artifact_properties["project_id"], project_id)
        self.assertIsNone(artifact_properties["dataset_id"])
        self.assertEqual(artifact_properties["custom_label"], "保留的业务属性")
        self.assertEqual(artifact_properties["metadata"], [[{"label": "保留"}]])
        self.assertNotIn("file_path", json.dumps(artifact, ensure_ascii=False))
        self.assertNotIn("manifest_path", json.dumps(artifact, ensure_ascii=False))

    def test_restore_rejects_nonrestorable_and_incomplete_backup_records(self):
        self.login_as_admin()
        project_id = self._create_project("不可恢复快照项目")
        backups = [
            self._add_backup_with_manifest(project_id, "completed", False, "not-restorable"),
            self._add_backup_with_manifest(project_id, "failed", True, "not-completed"),
        ]

        for backup in backups:
            with self.subTest(backup_id=backup.id):
                response = self.client.post(
                    f"/api/projects/{project_id}/backups/{backup.id}/restore", json={}
                )
                self.assertEqual(response.status_code, 422)
                body = self._json(response)
                self.assertFalse(body["success"])
                self.assertEqual(body["code"], 1)

    def test_restore_rejects_manifest_belonging_to_another_backup(self):
        self.login_as_admin()
        project_id = self._create_project("快照归属校验项目")
        first_response = self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        )
        second_response = self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        )
        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        first_id = self._json(first_response)["data"]["id"]
        second_id = self._json(second_response)["data"]["id"]
        first = ProjectBackupRecord.query.get(first_id)
        second = ProjectBackupRecord.query.get(second_id)
        first.manifest_path = second.manifest_path
        db.session.commit()

        response = self.client.post(f"/api/projects/{project_id}/backups/{first_id}/restore", json={})
        self.assertEqual(response.status_code, 422)
        body = self._json(response)
        self.assertFalse(body["success"])
        self.assertEqual(body["code"], 1)

    def test_export_artifact_write_failure_cleans_only_its_export_directory(self):
        self.login_as_admin()
        project_id = self._create_project("导出写入失败项目")

        with patch(
            "applications.project_hub.exports._write_csv",
            side_effect=RuntimeError("模拟 CSV 写入失败"),
        ):
            response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})

        self.assertFalse(self._json(response)["success"])
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="csv").one()
        self.assertEqual(record.status, "failed")
        self.assertFalse(self._export_root(project_id, record.id).exists())

    def test_export_write_failure_does_not_expose_storage_path(self):
        self.login_as_admin()
        project_id = self._create_project("导出错误脱敏项目")
        private_path = self.storage_root / "private" / "artifact.csv"

        with patch(
            "applications.project_hub.exports._write_csv",
            side_effect=PermissionError(f"无法写入 {private_path}"),
        ):
            response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})

        body = self._json(response)
        self.assertEqual(response.status_code, 500)
        self.assertFalse(body["success"])
        self.assertEqual(body["msg"], "项目导出失败，请检查服务日志")
        self.assertNotIn(str(self.storage_root), body["msg"])

    def test_export_manifest_write_failure_cleans_only_its_export_directory(self):
        self.login_as_admin()
        project_id = self._create_project("导出清单失败项目")

        with patch(
            "applications.project_hub.exports.write_json_atomic",
            side_effect=RuntimeError("模拟 manifest 写入失败"),
        ):
            response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})

        self.assertFalse(self._json(response)["success"])
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="csv").one()
        self.assertEqual(record.status, "failed")
        self.assertFalse(self._export_root(project_id, record.id).exists())

    def test_snapshot_manifest_write_failure_cleans_only_its_snapshot_directory(self):
        self.login_as_admin()
        project_id = self._create_project("快照清单失败项目")

        with patch(
            "applications.project_hub.snapshots.write_json_atomic",
            side_effect=RuntimeError("模拟 snapshot manifest 写入失败"),
        ):
            response = self.client.post(
                f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
            )

        self.assertFalse(self._json(response)["success"])
        record = ProjectBackupRecord.query.filter_by(project_id=project_id).one()
        self.assertEqual(record.status, "failed")
        self.assertFalse(record.restorable)
        snapshot_root = self.storage_root / "projects" / str(project_id) / "snapshots" / str(record.id)
        self.assertFalse(snapshot_root.exists())

    def test_export_rejects_project_sibling_symlink_without_touching_sentinel(self):
        self.login_as_admin()
        project_id = self._create_project("导出 symlink 项目")
        sibling_project_id = self._create_project("导出 symlink 兄弟项目")
        expected_export_id = 1
        sentinel = self._create_project_sibling_link_or_skip(
            self._export_root(project_id, expected_export_id),
            sibling_project_id,
            "export-sentinel",
        )

        response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})

        self.assertFalse(self._json(response)["success"])
        record = ProjectExportRecord.query.filter_by(project_id=project_id).one()
        self.assertEqual(record.id, expected_export_id)
        self.assertEqual(record.status, "failed")
        self.assertTrue(sentinel.is_file())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "sibling sentinel")
        self.assertEqual({item.name for item in sentinel.parent.iterdir()}, {"sentinel.txt"})

    def test_backup_rejects_project_sibling_symlink_without_touching_sentinel(self):
        self.login_as_admin()
        project_id = self._create_project("快照 symlink 项目")
        sibling_project_id = self._create_project("快照 symlink 兄弟项目")
        expected_backup_id = 1
        sentinel = self._create_project_sibling_link_or_skip(
            self.storage_root / "projects" / str(project_id) / "snapshots" / str(expected_backup_id),
            sibling_project_id,
            "snapshot-sentinel",
        )

        response = self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        )

        self.assertFalse(self._json(response)["success"])
        record = ProjectBackupRecord.query.filter_by(project_id=project_id).one()
        self.assertEqual(record.id, expected_backup_id)
        self.assertEqual(record.status, "failed")
        self.assertFalse(record.restorable)
        self.assertTrue(sentinel.is_file())
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "sibling sentinel")
        self.assertEqual({item.name for item in sentinel.parent.iterdir()}, {"sentinel.txt"})

    def test_export_rejects_manifest_file_symlink_without_touching_sibling_file(self):
        self.login_as_admin()
        project_id = self._create_project("导出文件 symlink 项目")
        sibling_project_id = self._create_project("导出文件 symlink 兄弟项目")
        expected_export_id = 1
        export_root = self._export_root(project_id, expected_export_id)
        sentinel = self._create_project_sibling_file_link_or_skip(
            export_root / "manifest.json",
            sibling_project_id,
            "export-manifest-sentinel",
        )
        sentinel_bytes = sentinel.read_bytes()

        response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})

        self.assertFalse(self._json(response)["success"])
        record = ProjectExportRecord.query.filter_by(project_id=project_id).one()
        self.assertEqual(record.id, expected_export_id)
        self.assertEqual(record.status, "failed")
        self.assertEqual(sentinel.read_bytes(), sentinel_bytes)
        self.assertFalse(export_root.exists())

    def test_restore_rejects_manifest_file_symlink_without_touching_sibling_file(self):
        self.login_as_admin()
        project_id = self._create_project("恢复文件 symlink 项目")
        sibling_project_id = self._create_project("恢复文件 symlink 兄弟项目")
        created = self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        )
        self.assertEqual(created.status_code, 200)
        backup_id = self._json(created)["data"]["id"]
        own_manifest = self.storage_root / "projects" / str(project_id) / "snapshots" / str(backup_id) / "manifest.json"
        sentinel_root = self.storage_root / "projects" / str(sibling_project_id) / "restore-manifest-sentinel"
        sentinel_root.mkdir(parents=True, exist_ok=True)
        sentinel = sentinel_root / "sentinel.json"
        sentinel.write_bytes(own_manifest.read_bytes())
        own_manifest.unlink()
        try:
            os.symlink(sentinel, own_manifest)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f"当前 Windows 权限不支持文件 symlink: {exc}")
        sentinel_bytes = sentinel.read_bytes()
        self.client.patch(f"/api/projects/{project_id}", json={"name": "恢复前不变名称"})

        response = self.client.post(f"/api/projects/{project_id}/backups/{backup_id}/restore", json={})

        self.assertEqual(response.status_code, 422)
        self.assertFalse(self._json(response)["success"])
        self.assertEqual(sentinel.read_bytes(), sentinel_bytes)
        self.assertEqual(Project.query.get(project_id).name, "恢复前不变名称")

    def test_project_storage_rejects_windows_reparse_metadata_for_directory_and_file(self):
        from applications.project_hub import project_storage
        from applications.project_hub.project_storage import (
            ProjectStorageValidationError,
            resolve_project_record_file,
            resolve_project_record_root,
        )

        project_id = 7
        export_id = 11
        record_root = self.storage_root / "projects" / str(project_id) / "exports" / str(export_id)
        record_root.mkdir(parents=True)
        manifest_path = record_root / "manifest.json"
        manifest_path.write_text("{}", encoding="utf-8")
        original_lstat = project_storage.os.lstat
        directory_metadata = original_lstat(record_root)
        file_metadata = original_lstat(manifest_path)

        def directory_reparse_lstat(path):
            if Path(path) == record_root:
                return SimpleNamespace(
                    st_mode=directory_metadata.st_mode,
                    st_file_attributes=0x0400,
                )
            return original_lstat(path)

        with patch(
            "applications.project_hub.project_storage.os.lstat",
            side_effect=directory_reparse_lstat,
        ):
            with self.assertRaises(ProjectStorageValidationError):
                resolve_project_record_root(project_id, "exports", export_id, create=False)

        def file_reparse_lstat(path):
            if Path(path) == manifest_path:
                return SimpleNamespace(
                    st_mode=file_metadata.st_mode,
                    st_file_attributes=0x0400,
                )
            return original_lstat(path)

        with patch(
            "applications.project_hub.project_storage.os.lstat",
            side_effect=file_reparse_lstat,
        ):
            with self.assertRaises(ProjectStorageValidationError):
                resolve_project_record_file(
                    project_id,
                    "exports",
                    export_id,
                    "manifest.json",
                    require_exists=True,
                )

    def test_restore_rejects_swapped_manifest_content_without_changing_project(self):
        self.login_as_admin()
        project_id = self._create_project("快照 A 原始项目")
        first_response = self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        )
        self.assertEqual(first_response.status_code, 200)
        first_id = self._json(first_response)["data"]["id"]
        self.client.patch(f"/api/projects/{project_id}", json={"name": "快照 B 内容"})
        second_response = self.client.post(
            f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
        )
        self.assertEqual(second_response.status_code, 200)
        second_id = self._json(second_response)["data"]["id"]
        self.client.patch(f"/api/projects/{project_id}", json={"name": "恢复前项目名称"})
        first_manifest = self.storage_root / "projects" / str(project_id) / "snapshots" / str(first_id) / "manifest.json"
        second_manifest = self.storage_root / "projects" / str(project_id) / "snapshots" / str(second_id) / "manifest.json"
        first_manifest.write_bytes(second_manifest.read_bytes())

        response = self.client.post(f"/api/projects/{project_id}/backups/{first_id}/restore", json={})

        self.assertEqual(response.status_code, 422)
        self.assertFalse(self._json(response)["success"])
        project = Project.query.get(project_id)
        self.assertEqual(project.name, "恢复前项目名称")

    def test_shp_export_uses_stable_artifact_member_names(self):
        self.login_as_admin()
        project_id = self._create_project("SHP 导出项目")
        feature = {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[[100.0, 25.0], [100.1, 25.0], [100.1, 25.1], [100.0, 25.1], [100.0, 25.0]]],
            },
            "properties": {},
        }

        response = self.client.post(
            f"/api/projects/{project_id}/exports",
            json={"format": "shp", "features": [feature]},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["code"], 0)
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="shp").one()
        with zipfile.ZipFile(self.storage_root / Path(record.file_path)) as archive:
            members = set(archive.namelist())
        self.assertEqual(members, {"artifact.shp", "artifact.shx", "artifact.dbf", "artifact.prj"})
        self.assertFalse(any(".tmp" in member or "uuid" in member for member in members))

    def test_initial_export_commit_failure_leaves_current_session_queryable(self):
        self.login_as_admin()
        project_id = self._create_project("初始提交失败项目")

        def fail_pending_commit(connection):
            raise OperationalError("COMMIT", {}, RuntimeError("模拟 pending commit 失败"))

        event.listen(db.engine, "commit", fail_pending_commit)
        try:
            response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})
        finally:
            event.remove(db.engine, "commit", fail_pending_commit)

        self.assertFalse(self._json(response)["success"])
        self.assertEqual(ProjectExportRecord.query.filter_by(project_id=project_id).count(), 0)
        self.assertFalse(self._export_root(project_id, 1).exists())
        self.assertEqual(Project.query.filter_by(id=project_id).one().id, project_id)

    def test_initial_backup_commit_failure_leaves_no_record_or_snapshot_and_session_queryable(self):
        self.login_as_admin()
        project_id = self._create_project("初始快照提交失败项目")

        def fail_pending_commit(connection):
            raise OperationalError("COMMIT", {}, RuntimeError("模拟 backup pending commit 失败"))

        event.listen(db.engine, "commit", fail_pending_commit)
        try:
            response = self.client.post(
                f"/api/projects/{project_id}/backups", json={"scope": "metadata_index"}
            )
        finally:
            event.remove(db.engine, "commit", fail_pending_commit)

        self.assertFalse(self._json(response)["success"])
        self.assertEqual(ProjectBackupRecord.query.filter_by(project_id=project_id).count(), 0)
        snapshot_root = self.storage_root / "projects" / str(project_id) / "snapshots" / "1"
        self.assertFalse(snapshot_root.exists())
        self.assertEqual(Project.query.filter_by(id=project_id).one().id, project_id)

    def test_final_export_commit_failure_marks_record_failed_and_keeps_session_queryable(self):
        self.login_as_admin()
        project_id = self._create_project("最终提交失败项目")
        commit_count = {"value": 0}

        def fail_final_commit(connection):
            commit_count["value"] += 1
            if commit_count["value"] == 2:
                raise OperationalError("COMMIT", {}, RuntimeError("模拟 final commit 失败"))

        event.listen(db.engine, "commit", fail_final_commit)
        try:
            response = self.client.post(f"/api/projects/{project_id}/exports", json={"format": "csv"})
        finally:
            event.remove(db.engine, "commit", fail_final_commit)

        self.assertFalse(self._json(response)["success"])
        record = ProjectExportRecord.query.filter_by(project_id=project_id, format="csv").one()
        self.assertEqual(record.status, "failed")
        self.assertFalse(self._export_root(project_id, record.id).exists())
        self.assertEqual(Project.query.filter_by(id=project_id).one().id, project_id)

    def test_basemap_chunked_upload_flow(self):
        # 底图分片上传（2026-11-01 后续项①）：init 预检 → chunk → complete 合并
        # 落盘 incoming/ 即成候选；重名 init 409；越界分块索引 400。
        import hashlib
        import io

        import numpy as np
        import rasterio
        from rasterio.transform import from_origin as _chunk_origin

        self.login_as_admin()
        project_id = self._create_project("底图分片上传项目")
        # 合法小 GeoTIFF：候选注册要过 GDAL 元数据校验，损坏文件会被跳过
        buffer = io.BytesIO()
        with rasterio.open(
            buffer, "w", driver="GTiff", height=32, width=32, count=1, dtype="uint8",
            crs="EPSG:4326", transform=_chunk_origin(100.7, 26.1, 0.001, 0.001),
        ) as dataset:
            dataset.write(np.zeros((32, 32), dtype=np.uint8), 1)
        payload_bytes = buffer.getvalue()

        def init_session(filename, total):
            # upload_key 混入时间戳：确定性 key 会命中 .chunks 的历史 done 会话
            # （幂等返回构造 candidate 而不落盘），测试需要每次全新会话
            return self.client.post(
                f"/api/projects/{project_id}/spatial/basemap-upload/init",
                json={
                    "upload_key": hashlib.sha256(f"{filename}:{total}:{time.time()}".encode()).hexdigest(),
                    "filename": filename,
                    "total_size": total,
                    "mime": "application/octet-stream",
                    "chunk_size": 1024 * 1024,
                },
            )

        response = init_session("chunked-basemap.tif", len(payload_bytes))
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        state = self._json(response)["data"]
        session_id = state["session_id"]
        chunk_size = state["chunk_size"]

        for index, start in enumerate(range(0, len(payload_bytes), chunk_size)):
            blob = payload_bytes[start:start + chunk_size]
            sha = hashlib.sha256(blob).hexdigest()
            response = self.client.post(
                f"/api/projects/{project_id}/spatial/basemap-upload/chunk/{session_id}/{index}",
                data=blob,
                headers={
                    "Content-Type": "application/octet-stream",
                    "X-Chunk-Sha256": sha,
                },
            )
            self.assertEqual(response.status_code, 200)

        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/complete/{session_id}",
            json={"filename": "chunked-basemap.tif"},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)["data"]
        self.assertEqual(body["candidate"], "incoming/chunked-basemap.tif")
        storage_root = Path(os.environ["PROJECT_STORAGE_ROOT"])
        self.assertTrue((storage_root / "incoming" / "chunked-basemap.tif").is_file())

        response = self.client.get(f"/api/projects/{project_id}/spatial/basemap-candidates")
        items = self._json(response)["data"]["items"]
        self.assertTrue(any(
            item["type"] == "raster" and item["filename"] == "chunked-basemap.tif"
            for item in items
        ))

        # 重名：init 预检直接 409
        response = init_session("chunked-basemap.tif", len(payload_bytes))
        self.assertEqual(response.status_code, 409)

        # 越界分块索引 → 400
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/chunk/{session_id}/99",
            data=b"\x00", headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(response.status_code, 400)

    def test_basemap_tileset_direct_registration(self):
        # 瓦片集直挂（2026-11-01 后续项③）：incoming/ 下 XYZ 瓦片目录 → 探测 →
        # 原子拷贝到规范 tile_path → 直接 active（跳过切片）→ 瓦片路由/候选。
        import io
        import math

        import numpy as np
        import rasterio
        from rasterio.warp import transform as warp_transform
        from rasterio.transform import from_origin as _from_origin

        self.login_as_admin()
        project_id = self._create_project("瓦片集直挂项目")
        db.session.add(ProjectMineBinding(project_id=project_id, mine_fid=713))
        # mine_vector 激活资源（map_ready 前置：矿山矢量已导入的语义）
        db.session.add(ProjectSpatialResource(
            project_id=project_id, resource_type="mine_vector", status="active",
            version=1, source_path="projects/x/source.kml", source_format="kml",
            normalized_path="projects/x/mines/source.kml",
        ))
        db.session.commit()

        # 构造 XYZ 瓦片目录 fixture（z12 两块，覆盖矿山 713 附近）；
        # 2024 label 用 3857 网格（warp.transform 精确对齐 4326 同一地理范围）
        incoming = Path(os.environ["PROJECT_STORAGE_ROOT"]) / "incoming" / "dali-tiles"
        zoom = 12
        n = 2 ** zoom
        center_x = int((100.7671 + 180.0) / 360.0 * n)
        center_y = int((1 - math.log(math.tan(math.radians(26.1283)) + 1 / math.cos(math.radians(26.1283))) / math.pi) / 2 * n)
        buffer = io.BytesIO()
        with rasterio.open(
            buffer, "w", driver="PNG", height=256, width=256, count=3, dtype="uint8"
        ) as dataset:
            for band in range(3):
                dataset.write(np.full((256, 256), 90 + band * 40, dtype=np.uint8), band + 1)
        png_bytes = buffer.getvalue()
        for dx in (0, 1):
            tile_dir = incoming / str(zoom) / str(center_x + dx)
            tile_dir.mkdir(parents=True, exist_ok=True)
            (tile_dir / f"{center_y}.png").write_bytes(png_bytes)

        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-tileset-register",
            json={"candidate": "incoming/dali-tiles"},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)["data"]
        self.assertEqual(body["min_zoom"], zoom)
        self.assertEqual(body["max_zoom"], zoom)
        resource_id = body["resource_id"]
        # 纬度反算公式回归（2026-11-01 审查 P1）：bounds 必须按 Web Mercator
        # 标准 atan(sinh(…)) 反算——fixture 瓦片在 26.1°N 附近，误用 sin 会
        # 系统性低算到 ~24.5°，前端按 bounds 裁剪会滤掉有效瓦片
        north, south = body["bounds"][3], body["bounds"][1]
        self.assertTrue(26.1 < north < 26.4, f"north={north} 不在 26.1~26.4（sin/sinh 回归）")
        self.assertTrue(26.0 < south < 26.2, f"south={south} 不在 26.0~26.2（sin/sinh 回归）")

        response = self.client.get(f"/api/projects/{project_id}/spatial")
        spatial = self._json(response)["data"]
        self.assertTrue(spatial.get("map_ready"), "直挂激活后 map_ready 应为 true")
        response = self.client.get(
            f"/api/projects/{project_id}/map-resources/{resource_id}/tiles/{zoom}/{center_x}/{center_y}.png"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Content-Type"], "image/png")

        # 非 XYZ 目录拒绝
        bad_dir = Path(os.environ["PROJECT_STORAGE_ROOT"]) / "incoming" / "not-a-tileset"
        bad_dir.mkdir(parents=True, exist_ok=True)
        (bad_dir / "readme.txt").write_text("no tiles here", encoding="utf-8")
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-tileset-register",
            json={"candidate": "incoming/not-a-tileset"},
        )
        # 业务校验失败按 P2-2 契约返回 400（不再 HTTP 200 + msg）
        self.assertEqual(response.status_code, 400)
        self.assertIn("不是可识别的 XYZ 瓦片集", self._json(response)["msg"])

    def test_basemap_chunked_upload_owner_and_rename_guards(self):
        # 2026-11-01 审查修复回归：complete 属主校验（他人拿到 session_id 也不得
        # 抢先完成）；错误摘要 400（内容校验真实生效）；done 幂等改名重试 409
        # （此前会返回指向不存在文件的 candidate）
        import hashlib

        self.login_as_admin()
        project_id = self._create_project("底图分片边界项目")
        payload_bytes = b"x" * (1024 * 1024)  # 恰好 1MB = 单块
        # upload_key 混入时间戳：避免命中 .chunks 的历史 done 会话（与上方
        # chunked flow 测试同款处理）
        upload_key = hashlib.sha256(
            f"owner-guard:{time.time()}".encode()
        ).hexdigest()
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/init",
            json={
                "upload_key": upload_key,
                "filename": "owner-guard.tif",
                "total_size": len(payload_bytes),
                "mime": "application/octet-stream",
                "chunk_size": 1024 * 1024,
            },
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        session_id = self._json(response)["data"]["session_id"]

        # 他人身份抢先 complete：400 拒绝且不落盘（属主校验先于合并）
        with self.client.session_transaction() as http_session:
            http_session["admin_username"] = "other-admin"
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/complete/{session_id}",
            json={"filename": "owner-guard.tif"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("无权操作", self._json(response)["msg"])
        storage_root = Path(os.environ["PROJECT_STORAGE_ROOT"])
        self.assertFalse((storage_root / "incoming" / "owner-guard.tif").exists())

        # 切回属主：错误摘要的分块必须被拒（BFF 透传 X-Chunk-Sha256 后校验生效）
        with self.client.session_transaction() as http_session:
            http_session["admin_username"] = "admin"
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/chunk/{session_id}/0",
            data=payload_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Chunk-Sha256": "0" * 64,
            },
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("校验和不匹配", self._json(response)["msg"])

        # 正确摘要 → complete 成功
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/chunk/{session_id}/0",
            data=payload_bytes,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Chunk-Sha256": hashlib.sha256(payload_bytes).hexdigest(),
            },
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/complete/{session_id}",
            json={"filename": "owner-guard.tif"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["data"]["candidate"], "incoming/owner-guard.tif")

        # done 幂等 + 改名重试：同一会话换文件名 complete → 409（不得返回指向
        # 不存在文件的 candidate）；同名重试 → 幂等返回上次落盘结果
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/complete/{session_id}",
            json={"filename": "renamed.tif"},
        )
        self.assertEqual(response.status_code, 409)
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-upload/complete/{session_id}",
            json={"filename": "owner-guard.tif"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["data"]["candidate"], "incoming/owner-guard.tif")
        self.assertFalse((storage_root / "incoming" / "renamed.tif").exists())

    def test_basemap_tileset_version_and_archive_guards(self):
        # 2026-11-01 审查修复回归：版本号取 func.max(version)+1——删除历史记录后
        # 登记不得复用已有版本号（count 会回退）；归档项目拒绝直挂登记
        import io
        import math

        import numpy as np
        import rasterio

        self.login_as_admin()
        project_id = self._create_project("瓦片集版本边界项目")
        db.session.add(ProjectMineBinding(project_id=project_id, mine_fid=713))
        db.session.add(ProjectSpatialResource(
            project_id=project_id, resource_type="mine_vector", status="active",
            version=1, source_path="projects/x/source.kml", source_format="kml",
            normalized_path="projects/x/mines/source.kml",
        ))
        db.session.commit()

        def make_tileset(name):
            incoming = Path(os.environ["PROJECT_STORAGE_ROOT"]) / "incoming" / name
            zoom = 12
            n = 2 ** zoom
            center_x = int((100.7671 + 180.0) / 360.0 * n)
            center_y = int((1 - math.log(math.tan(math.radians(26.1283)) + 1 / math.cos(math.radians(26.1283))) / math.pi) / 2 * n)
            buffer = io.BytesIO()
            with rasterio.open(
                buffer, "w", driver="PNG", height=8, width=8, count=1, dtype="uint8"
            ) as dataset:
                dataset.write(np.zeros((8, 8), dtype=np.uint8), 1)
            for dx in (0, 1):
                tile_dir = incoming / str(zoom) / str(center_x + dx)
                tile_dir.mkdir(parents=True, exist_ok=True)
                (tile_dir / f"{center_y}.png").write_bytes(buffer.getvalue())
            return f"incoming/{name}"

        # 第一次直挂 → v1（走完整 API 路径）
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-tileset-register",
            json={"candidate": make_tileset("tiles-a")},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        first_id = self._json(response)["data"]["resource_id"]
        self.assertEqual(
            ProjectSpatialResource.query.filter_by(id=first_id).one().version, 1
        )

        # 手动补 v2/v3 历史记录（retained，保留策略 2 份内不会被清理），再删除
        # 中间的 v2 —— 该场景区分 count 与 func.max：count+1=3 会与现存 v3 撞号，
        # func.max+1=4 才正确（version 列无唯一约束，撞号不会报错而是静默重复）
        for extra_version in (2, 3):
            db.session.add(ProjectSpatialResource(
                project_id=project_id, resource_type="basemap",
                version=extra_version, status="retained",
                source_path=f"incoming/hist-v{extra_version}",
                source_format="xyz_tiles", crs="EPSG:3857", bounds_json="[]",
                min_zoom=12, max_zoom=12,
            ))
        db.session.commit()
        middle = ProjectSpatialResource.query.filter_by(
            project_id=project_id, resource_type="basemap", version=2
        ).one()
        db.session.delete(middle)
        db.session.commit()

        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-tileset-register",
            json={"candidate": make_tileset("tiles-b")},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        second_id = self._json(response)["data"]["resource_id"]
        self.assertEqual(
            ProjectSpatialResource.query.filter_by(id=second_id).one().version, 4,
            "删除中间版本后登记必须取 func.max+1（count+1 会复用现存 v3 的版本号）"
        )
        versions = [
            row.version for row in ProjectSpatialResource.query.filter_by(
                project_id=project_id, resource_type="basemap"
            ).all()
        ]
        self.assertEqual(len(versions), len(set(versions)), f"版本号不得重复: {versions}")

        # 归档项目拒绝直挂登记（与切片通道 _editable_project 同口径）
        project = Project.query.filter_by(id=project_id).one()
        project.status = "archived"
        db.session.commit()
        response = self.client.post(
            f"/api/projects/{project_id}/spatial/basemap-tileset-register",
            json={"candidate": make_tileset("tiles-c")},
        )
        # 归档项目拒绝直挂登记：业务拒绝按 P2-2 契约返回 400
        self.assertEqual(response.status_code, 400)
        self.assertIn("归档项目", self._json(response)["msg"])

    def test_original_imagery_hd_preview_from_incoming(self):
        # 高保真预览（2026-11-01 后续项③方案 b）：_resolve_source 受控根并集
        # 放行 incoming/ ——preview 端点实时降采样 tif 原件为 PNG base64。
        import io

        import numpy as np
        import rasterio
        from rasterio.transform import from_origin as _from_origin

        self.login_as_admin()
        project_id = self._create_project("高清预览项目")
        db.session.add(ProjectMineBinding(project_id=project_id, mine_fid=713))
        incoming_dir = Path(os.environ["PROJECT_STORAGE_ROOT"]) / "incoming"
        incoming_dir.mkdir(parents=True, exist_ok=True)
        buffer = io.BytesIO()
        with rasterio.open(
            buffer, "w", driver="GTiff", height=64, width=64, count=3, dtype="uint8",
            crs="EPSG:4326", transform=_from_origin(100.7, 26.1, 0.001, 0.001),
        ) as dataset:
            for band in range(3):
                dataset.write(np.full((64, 64), 60 + band * 50, dtype=np.uint8), band + 1)
        tif_bytes = buffer.getvalue()

        job_id = "job-hd-preview"
        imagery_path = incoming_dir / "hd-preview.tif"
        imagery_path.write_bytes(tif_bytes)
        db.session.add(InferenceJob(
            id=job_id, project_id=project_id, status="succeeded",
            request_payload_json=json.dumps({
                "new_tif_path": str(imagery_path),
                "old_tif_path": str(imagery_path),
                "year": "2024", "mine_fids": [713],
            }),
        ))
        db.session.commit()

        source_key = imagery_path.relative_to(Path(os.environ["PROJECT_STORAGE_ROOT"])).as_posix()
        response = self.client.get(
            f"/api/projects/{project_id}/imagery/preview?source={source_key}&max_size=512"
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        body = self._json(response)["data"]
        self.assertIn("png_base64", body)
        self.assertGreater(len(body["png_base64"]), 100)
        self.assertEqual(body["source_width"], 64)

    def test_kmz_preview_import_and_rejection_preserve_active_mines(self):
        self.login_as_admin()
        project_id = self._create_project()
        url = f"/api/projects/{project_id}/spatial/mines"
        kml = """<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
          <Placemark><name>123</name><Polygon><outerBoundaryIs><LinearRing><coordinates>
          102,25 103,25 103,26 102,26 102,25
          </coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></Document></kml>"""

        def pack(*names):
            output = io.BytesIO()
            with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for name in names:
                    archive.writestr(name, kml)
            return base64.b64encode(output.getvalue()).decode("ascii")

        payload = {"filename": "sample.KMZ", "content": pack("maps/doc.kml", "image.png")}
        preview = self.client.post(url + "/preview", json=payload)
        self.assertEqual(preview.status_code, 200, preview.data)
        data = self._json(preview)["data"]
        self.assertEqual((data["source_format"], data["feature_count"]), ("kmz", 1))
        plain = {"filename": "sample.kml", "content": kml}
        plain_preview = self.client.post(url + "/preview", json=plain)
        self.assertEqual(plain_preview.status_code, 200, plain_preview.data)
        plain_data = self._json(plain_preview)["data"]
        for key in ("feature_count", "crs", "bounds", "sample"):
            self.assertEqual(data[key], plain_data[key])

        field = next(key for key in data["field_names"] if key.lower() == "name")
        payload["field_mapping"] = {"fid": field}
        response = self.client.post(url, json=payload)
        self.assertEqual(response.status_code, 200, response.data)
        active = ProjectSpatialResource.query.filter_by(status="active").one()
        self.assertEqual(active.source_format, "kmz")
        self.assertEqual((self.storage_root / active.source_path).read_bytes(),
                         base64.b64decode(payload["content"]))
        self.assertEqual(ProjectMineBinding.query.one().mine_fid, 123)

        for invalid in ("", "!", "YWJj", pack(), pack("a.kml", "b.kml")):
            response = self.client.post(url, json={**payload, "content": invalid})
            self.assertEqual(response.status_code, 400, response.data)
        with patch("applications.project_hub.spatial_service.MAX_KMZ_BYTES", 10):
            self.assertEqual(self.client.post(url, json=payload).status_code, 400)
        with patch("applications.project_hub.spatial_service.MAX_MINE_VECTOR_BYTES", 10):
            self.assertEqual(self.client.post(url, json=payload).status_code, 400)
        self.assertEqual(ProjectSpatialResource.query.one().status, "active")
        self.assertEqual(ProjectMineBinding.query.one().mine_fid, 123)
        plain["field_mapping"] = payload["field_mapping"]
        response = self.client.post(url, json=plain)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(ProjectSpatialResource.query.filter_by(status="active").one().source_format, "kml")
        self.assertEqual(ProjectMineBinding.query.one().mine_fid, 123)

    def test_replace_mines_rejects_malformed_payload_with_400(self):
        """矿山绑定入参形状校验（2026-11-22 回归 P3-1）。

        裸数组/非对象载荷此前在 .get("mines") 上抛 AttributeError 落 500，
        必须按 400 客户端错误收口；mines 非数组同理。
        """
        self.login_as_admin()
        project_id = self._create_project("绑定入参校验项目")

        response = self.client.put(
            f"/api/projects/{project_id}/mines",
            json=[{"mine_fid": 101}],
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("mines", self._json(response)["msg"])

        response = self.client.put(
            f"/api/projects/{project_id}/mines",
            json={"mines": {"mine_fid": 101}},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("数组", self._json(response)["msg"])

        # 空对象等价于清空绑定，仍走正常路径
        response = self.client.put(f"/api/projects/{project_id}/mines", json={})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["data"]["mine_count"], 0)


if __name__ == "__main__":
    unittest.main()
