import os
import re
import shutil
import sys
import tempfile
import unittest
import json
import datetime
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import inspect
from osgeo import gdal, osr

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications import create_app
from applications.extensions import db
from applications.models.project import Project
from applications.models.project_spatial import ProjectSpatialResource
from applications.project_hub.service import create_project
from applications.project_hub.spatial_worker import _estimate_xyz_tile_count


class TestProjectSpatialState(unittest.TestCase):
    def setUp(self):
        self.app = create_app("testing")
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_new_project_summary_requires_mines_and_basemap(self):
        summary = create_project({"name": "昆明项目", "region": "昆明市"})

        self.assertEqual(summary.get("map_ready"), False)
        self.assertEqual(summary.get("spatial_status"), "unconfigured")
        self.assertEqual(summary.get("missing_resources"), ["mine_vector", "basemap"])

    def test_spatial_resource_and_job_tables_are_registered(self):
        table_names = set(inspect(db.engine).get_table_names())

        self.assertIn("project_spatial_resource", table_names)
        self.assertIn("project_spatial_job", table_names)

    def test_xyz_tile_estimate_uses_bounds_and_zoom_range(self):
        self.assertEqual(_estimate_xyz_tile_count([-180, -85, 180, 85], 0, 0), 1)
        self.assertEqual(
            _estimate_xyz_tile_count(
                [98.86330604553225, 24.664490407124255, 101.04241847991946, 26.699458952576304],
                8,
                15,
            ),
            55405,
        )

    def test_project_is_map_ready_only_with_both_active_resources(self):
        created = create_project({"name": "昆明项目", "region": "昆明市"})
        project = Project.query.get(created["id"])
        project.spatial_resources.append(
            ProjectSpatialResource(
                resource_type="mine_vector",
                version=1,
                status="active",
                source_path="projects/1/mines/1/source.geojson",
                normalized_path="projects/1/mines/1/mines.geojson",
                source_format="geojson",
            )
        )
        db.session.commit()

        from applications.project_hub.service import _serialize_summary

        summary = _serialize_summary(project)
        self.assertFalse(summary["map_ready"])
        self.assertEqual(summary["spatial_status"], "unconfigured")
        self.assertEqual(summary["missing_resources"], ["basemap"])

        project.spatial_resources.append(
            ProjectSpatialResource(
                resource_type="basemap",
                version=1,
                status="active",
                source_path="projects/1/basemaps/2/source.tif",
                tile_path="projects/1/tiles/2",
                source_format="tif",
            )
        )
        db.session.commit()

        summary = _serialize_summary(project)
        self.assertTrue(summary["map_ready"])
        self.assertEqual(summary["spatial_status"], "ready")
        self.assertEqual(summary["missing_resources"], [])

    def test_storage_paths_cannot_escape_project_storage_root(self):
        try:
            from applications.project_hub.spatial_storage import resolve_storage_path
        except ModuleNotFoundError:
            self.fail("spatial_storage 模块尚未实现")

        with tempfile.TemporaryDirectory() as temp_dir:
            resolved = resolve_storage_path(temp_dir, "projects/7/mines/2/source.geojson")
            self.assertTrue(str(resolved).startswith(temp_dir))
            with self.assertRaisesRegex(ValueError, "路径越界"):
                resolve_storage_path(temp_dir, "../outside.tif")
            with self.assertRaisesRegex(ValueError, "必须使用相对路径"):
                resolve_storage_path(temp_dir, os.path.abspath("outside.tif"))

    def test_resolve_stored_file_rejects_empty_and_malformed_home_prefix(self):
        """契约 B：非法输入统一抛 ValueError——空键不得静默返回 storage 根
        （后续拼接会作用于整个 project_storage），'~0' 等畸形家目录前缀的
        pathlib RuntimeError 也要转为 ValueError（property-based 实验发现）。"""
        from applications.project_hub.spatial_storage import resolve_stored_file

        with tempfile.TemporaryDirectory() as temp_dir:
            for malformed in ("", "   ", None):
                with self.subTest(malformed=malformed):
                    with self.assertRaises(ValueError):
                        resolve_stored_file(temp_dir, malformed)
            with self.assertRaises(ValueError):
                resolve_stored_file(temp_dir, "~0")
            resolved = resolve_stored_file(temp_dir, "projects/a.tif")
            self.assertEqual(resolved, Path(temp_dir, "projects", "a.tif"))

    def test_geojson_preview_detects_fields_and_reports_invalid_suggested_fid(self):
        from applications.project_hub.spatial_service import (
            preview_mine_vector,
            sanitize_public_geojson_properties,
        )

        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {
                        "FID_1": 7,
                        "name": "Mine A",
                        "city": "Kunming",
                        "FILE_PATH": "D:/private/mine.geojson",
                        "source_path": "projects/1/mines/1/source.geojson",
                        "normalized_path": "projects/1/mines/1/mines.geojson",
                        "tile_path": "projects/1/tiles/1",
                        "manifest_path": "projects/1/manifest.json",
                        "output_dir": "D:/private/output",
                    },
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[102.0, 25.0], [102.1, 25.0], [102.1, 25.1], [102.0, 25.0]]],
                    },
                },
                {
                    "type": "Feature",
                    "properties": {"FID_1": 8, "name": "Mine B", "city": "Kunming"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[102.2, 25.2], [102.3, 25.2], [102.3, 25.3], [102.2, 25.2]]],
                    },
                },
            ],
        }

        preview = preview_mine_vector("kunming.geojson", json.dumps(payload))
        self.assertEqual(preview["feature_count"], 2)
        self.assertEqual(preview["suggested_mapping"]["fid"], "FID_1")
        self.assertEqual(preview["suggested_mapping"]["name"], "name")
        self.assertEqual(preview["suggested_fid_validation"], {"status": "valid", "message": None})
        self.assertEqual(preview["crs"], "EPSG:4326")
        reserved_keys = {"file_path", "source_path", "normalized_path", "tile_path", "manifest_path", "output_dir"}
        self.assertFalse(reserved_keys & {field.casefold() for field in preview["field_names"]})
        self.assertFalse(reserved_keys & {field.casefold() for field in preview["sample"][0]})
        self.assertEqual(
            sanitize_public_geojson_properties(
                {"metadata": [[{"manifest_path": "D:/private/manifest.json", "label": "保留"}]]}
            ),
            {"metadata": [[{"label": "保留"}]]},
        )

        payload["features"][1]["properties"]["FID_1"] = 7
        preview = preview_mine_vector("kunming.geojson", json.dumps(payload))
        self.assertEqual(
            preview["suggested_fid_validation"],
            {"status": "invalid", "message": "FID duplicate：FID 必须唯一"},
        )

    def test_geojson_preview_keeps_custom_fid_available_for_manual_selection(self):
        from applications.project_hub.spatial_service import preview_mine_vector

        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"mine_code": 301, "name": "自定义编码矿山"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[102.0, 25.0], [102.1, 25.0], [102.1, 25.1], [102.0, 25.0]]],
                    },
                }
            ],
        }

        preview = preview_mine_vector("custom-fid.geojson", json.dumps(payload))

        self.assertIn("mine_code", preview["field_names"])
        self.assertIsNone(preview["suggested_mapping"]["fid"])
        self.assertEqual(
            preview["suggested_fid_validation"],
            {"status": "needs_selection", "message": "未识别到唯一 FID 字段，请手动选择"},
        )

    def test_fractional_fid_is_invalid_in_preview_and_import(self):
        from applications.project_hub.spatial_service import import_mine_vector, preview_mine_vector

        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"FID_1": 1.5, "name": "小数 FID 矿山"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[102.0, 25.0], [102.1, 25.0], [102.1, 25.1], [102.0, 25.0]]],
                    },
                }
            ],
        }

        preview = preview_mine_vector("fractional-fid.geojson", json.dumps(payload))
        self.assertEqual(preview["suggested_fid_validation"]["status"], "invalid")
        self.assertEqual(preview["suggested_fid_validation"]["message"], "FID 必须是整数")

        created = create_project({"name": "小数 FID 项目", "region": "昆明"})
        with self.assertRaisesRegex(ValueError, "FID 必须是整数"):
            import_mine_vector(
                created["id"],
                "fractional-fid.geojson",
                json.dumps(payload),
                {"fid": "FID_1", "name": "name"},
            )
        self.assertEqual(len(Project.query.get(created["id"]).mines), 0)

    def test_import_mines_keeps_duplicate_fid_validation_strict(self):
        from applications.project_hub.spatial_service import import_mine_vector

        created = create_project({"name": "重复 FID 项目", "region": "昆明"})
        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"mine_code": 301},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[102.0, 25.0], [102.1, 25.0], [102.1, 25.1], [102.0, 25.0]]],
                    },
                },
                {
                    "type": "Feature",
                    "properties": {"mine_code": 301},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[102.2, 25.2], [102.3, 25.2], [102.3, 25.3], [102.2, 25.2]]],
                    },
                },
            ],
        }

        with self.assertRaisesRegex(ValueError, "FID.*duplicate"):
            import_mine_vector(
                created["id"],
                "duplicate-fid.geojson",
                json.dumps(payload),
                {"fid": "mine_code"},
            )

    def test_import_mines_activates_project_resource_and_replaces_bindings(self):
        from applications.project_hub.spatial_service import import_mine_vector

        created = create_project({"name": "Kunming", "region": "Kunming"})
        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"OBJECTID": 101, "name": "Mine A", "city": "Kunming", "area": 12.5},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[102.0, 25.0], [102.1, 25.0], [102.1, 25.1], [102.0, 25.0]]],
                    },
                }
            ],
        }
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            try:
                result = import_mine_vector(
                    created["id"],
                    "kunming.geojson",
                    json.dumps(payload),
                    {"fid": "OBJECTID", "name": "name", "region": "city", "area": "area"},
                )
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

            project = Project.query.get(created["id"])
            resource = ProjectSpatialResource.query.get(result["resource"]["id"])
            self.assertEqual(resource.status, "active")
            self.assertEqual(resource.version, 1)
            self.assertEqual(resource.feature_count, 1)
            self.assertEqual(project.mines[0].mine_fid, 101)
            self.assertEqual(project.mines[0].mine_name_snapshot, "Mine A")
            self.assertTrue(os.path.isfile(os.path.join(temp_dir, resource.normalized_path)))

    def test_mine_name_comes_from_the_first_field_that_has_a_value(self):
        """2026-12-01 真实数据：UI 导入的矿山文件 Name 列为空、名称在 GGKSMC——登记快照
        与页面上的 mine_name 都是空的，全项目的矿山都叫「矿山 424」，按名称也搜不到。"""
        from applications.project_hub.parcel_summary import build_parcel_summary
        from applications.project_hub.project_map import get_project_geojson, search_project_mines
        from applications.project_hub.spatial_service import (
            import_mine_vector,
            preview_mine_vector,
            resolve_mine_name,
        )

        payload = {
            "type": "FeatureCollection",
            "features": [{
                "type": "Feature",
                "properties": {"FID_1": 424, "Name": None, "GGKSMC": "大理市某石灰岩矿", "SBKSMC": "某公司"},
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[[102.0, 25.0], [102.1, 25.0], [102.1, 25.1], [102.0, 25.0]]],
                },
            }],
        }
        preview = preview_mine_vector("dali.geojson", json.dumps(payload))
        self.assertEqual(preview["suggested_mapping"]["name"], "GGKSMC")
        # 给定的值（字段映射或登记快照）优先，其次按候选字段顺序取第一个非空值；不区分大小写
        self.assertEqual(resolve_mine_name({"Name": None, "GGKSMC": "甲矿", "mine_name": "乙矿"}), "乙矿")
        self.assertEqual(resolve_mine_name({"Name": None, "GGKSMC": "甲矿"}, "快照名"), "快照名")
        self.assertEqual(resolve_mine_name({"name": None, "NAME": "丙矿"}), "丙矿")
        self.assertIsNone(resolve_mine_name({"Name": None, "GGKSMC": ""}))

        created = create_project({"name": "Dali", "region": "大理州"})
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            try:
                import_mine_vector(created["id"], "dali.geojson", json.dumps(payload))
                project = Project.query.get(created["id"])
                self.assertEqual(project.mines[0].mine_name_snapshot, "大理市某石灰岩矿")

                # 存量项目：登记时的快照就是空的，读矿山要素时补齐，不必重新导入
                project.mines[0].mine_name_snapshot = None
                db.session.commit()
                feature = get_project_geojson(created["id"])["features"][0]
                self.assertEqual(feature["properties"]["mine_name"], "大理市某石灰岩矿")
                found = search_project_mines(created["id"], "石灰岩")
                self.assertEqual(found["properties"]["FID_1"], 424)
                self.assertEqual(
                    build_parcel_summary(created["id"])["items"][0]["mine_name"], "大理市某石灰岩矿"
                )
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_custom_mine_fid_mapping_is_available_to_automatic_export(self):
        from applications.project_hub.service import create_export
        from applications.project_hub.spatial_service import import_mine_vector

        created = create_project({"name": "自定义 FID 项目", "region": "昆明"})
        payload = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"mine_code": 301, "name": "自定义编码矿山"},
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[[102.0, 25.0], [102.1, 25.0], [102.1, 25.1], [102.0, 25.0]]],
                    },
                }
            ],
        }
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            try:
                imported = import_mine_vector(
                    created["id"],
                    "custom-fid.geojson",
                    json.dumps(payload),
                    {"fid": "mine_code", "name": "name"},
                )
                resource = ProjectSpatialResource.query.get(imported["resource"]["id"])
                with (Path(temp_dir) / resource.normalized_path).open("r", encoding="utf-8") as handle:
                    normalized_geojson = json.load(handle)
                self.assertEqual(normalized_geojson["features"][0]["properties"]["FID_1"], 301)
                exported = create_export(created["id"], {"format": "geojson"})
                artifact_path = Path(temp_dir) / "projects" / str(created["id"]) / "exports" / str(exported["id"]) / "artifact.geojson"
                with artifact_path.open("r", encoding="utf-8") as handle:
                    exported_geojson = json.load(handle)
                self.assertEqual(exported_geojson["features"][0]["properties"]["mine_fid"], 301)
                self.assertEqual(exported_geojson["features"][0]["properties"]["mine_name"], "自定义编码矿山")
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_active_basemap_replacement_overrides_failed_history(self):
        created = create_project({"name": "底图恢复项目", "region": "昆明"})
        project = Project.query.get(created["id"])
        project.spatial_resources.extend(
            [
                ProjectSpatialResource(
                    resource_type="mine_vector",
                    version=1,
                    status="active",
                    source_path="projects/1/mines/1/source.geojson",
                    normalized_path="projects/1/mines/1/mines.geojson",
                    source_format="geojson",
                ),
                ProjectSpatialResource(
                    resource_type="basemap",
                    version=1,
                    status="failed",
                    source_path="incoming/failed.tif",
                    source_format="tif",
                    error_message="切片失败",
                ),
                ProjectSpatialResource(
                    resource_type="basemap",
                    version=2,
                    status="active",
                    source_path="incoming/replacement.tif",
                    tile_path="projects/1/tiles/3",
                    source_format="tif",
                ),
            ]
        )
        db.session.commit()

        from applications.project_hub.service import _serialize_summary

        summary = _serialize_summary(project)
        self.assertEqual(summary["spatial_status"], "ready")
        self.assertTrue(summary["map_ready"])
        self.assertEqual(summary["missing_resources"], [])

    def test_failed_basemap_remains_failed_while_no_active_replacement_exists(self):
        created = create_project({"name": "失败底图项目", "region": "昆明"})
        project = Project.query.get(created["id"])
        project.spatial_resources.extend(
            [
                ProjectSpatialResource(
                    resource_type="mine_vector",
                    version=1,
                    status="active",
                    source_path="projects/1/mines/1/source.geojson",
                    normalized_path="projects/1/mines/1/mines.geojson",
                    source_format="geojson",
                ),
                ProjectSpatialResource(
                    resource_type="basemap",
                    version=1,
                    status="failed",
                    source_path="incoming/failed.tif",
                    source_format="tif",
                    error_message="切片失败",
                ),
            ]
        )
        db.session.commit()

        from applications.project_hub.service import _serialize_summary

        summary = _serialize_summary(project)
        self.assertEqual(summary["spatial_status"], "failed")
        self.assertFalse(summary["map_ready"])
        self.assertEqual(summary["missing_resources"], ["basemap"])

    def test_pending_or_processing_resource_takes_precedence_over_failed_state(self):
        from applications.project_hub.spatial_state import serialize_project_spatial_state

        for status in ("pending", "processing"):
            with self.subTest(status=status):
                state = serialize_project_spatial_state(
                    SimpleNamespace(
                        spatial_resources=[
                            SimpleNamespace(resource_type="mine_vector", status="active"),
                            SimpleNamespace(resource_type="basemap", status="active"),
                            SimpleNamespace(resource_type="basemap", status="failed"),
                            SimpleNamespace(resource_type="basemap", status=status),
                        ]
                    )
                )

                self.assertEqual(state["spatial_status"], "processing")
                self.assertTrue(state["map_ready"])
                self.assertEqual(state["missing_resources"], [])

    def test_get_project_spatial_orders_jobs_newest_first_for_terminal_recovery(self):
        from applications.models.project_spatial import ProjectSpatialJob
        from applications.project_hub.spatial_service import get_project_spatial

        created = create_project({"name": "任务恢复排序项目", "region": "昆明"})
        resource = ProjectSpatialResource(
            project_id=created["id"],
            resource_type="basemap",
            version=1,
            status="failed",
            source_path="incoming/failed.tif",
            source_format="tif",
        )
        db.session.add(resource)
        db.session.flush()
        db.session.add_all(
            [
                ProjectSpatialJob(
                    id="job-older",
                    project_id=created["id"],
                    resource_id=resource.id,
                    job_type="basemap_tiles",
                    status="failed",
                    stage="failed",
                    create_time=datetime.datetime(2026, 1, 1, 10, 0, 0),
                ),
                ProjectSpatialJob(
                    id="job-newer",
                    project_id=created["id"],
                    resource_id=resource.id,
                    job_type="basemap_tiles",
                    status="cancelled",
                    stage="cancelled",
                    create_time=datetime.datetime(2026, 1, 1, 11, 0, 0),
                ),
            ]
        )
        db.session.commit()

        spatial = get_project_spatial(created["id"])
        self.assertEqual([job["id"] for job in spatial["jobs"]], ["job-newer", "job-older"])

    def test_cancel_queued_tiling_marks_resource_failed_not_retained(self):
        """后端审查 BR-04：排队中取消的切片若标 retained，会占掉"保留最近 2 份"名额，
        下次激活时把真正可回切的历史底图删掉。必须与 worker 侧取消一致落 failed。"""
        from applications.models.project_spatial import ProjectSpatialJob
        from applications.project_hub.spatial_service import cancel_spatial_job
        from applications.project_hub.spatial_worker import CANCELLED_TILING_MESSAGE

        created = create_project({"name": "排队取消项目", "region": "昆明"})
        resource = ProjectSpatialResource(
            project_id=created["id"], resource_type="basemap", version=3, status="pending",
            source_path="incoming/queued.tif", source_format="tif",
        )
        db.session.add(resource)
        db.session.flush()
        db.session.add(ProjectSpatialJob(
            id="job-queued", project_id=created["id"], resource_id=resource.id,
            job_type="basemap_tiles", status="queued", stage="queued",
        ))
        db.session.commit()

        cancel_spatial_job(created["id"], "job-queued")

        refreshed = ProjectSpatialResource.query.get(resource.id)
        self.assertEqual(refreshed.status, "failed")
        self.assertEqual(refreshed.error_message, CANCELLED_TILING_MESSAGE)
        self.assertEqual(ProjectSpatialJob.query.get("job-queued").status, "cancelled")

    def test_basemap_candidate_is_scoped_to_incoming_and_queues_job(self):
        from applications.project_hub.spatial_service import list_basemap_candidates, register_basemap

        created = create_project({"name": "Kunming", "region": "Kunming"})
        project = Project.query.get(created["id"])
        project.spatial_resources.append(
            ProjectSpatialResource(
                resource_type="mine_vector",
                version=1,
                status="active",
                source_path=f"projects/{project.id}/mines/1/source.geojson",
                normalized_path=f"projects/{project.id}/mines/1/mines.geojson",
                source_format="geojson",
                bounds_json=json.dumps([102.0, 25.0, 102.5, 25.5]),
            )
        )
        db.session.commit()

        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            incoming = os.path.join(temp_dir, "incoming")
            os.makedirs(incoming)
            tif_path = os.path.join(incoming, "kunming.tif")
            driver = gdal.GetDriverByName("GTiff")
            dataset = driver.Create(tif_path, 10, 10, 1, gdal.GDT_Byte)
            dataset.SetGeoTransform([102.0, 0.05, 0.0, 25.5, 0.0, -0.05])
            crs = osr.SpatialReference()
            crs.ImportFromEPSG(4326)
            dataset.SetProjection(crs.ExportToWkt())
            dataset = None
            try:
                candidates = list_basemap_candidates(project.id)
                self.assertEqual([item["candidate"] for item in candidates], ["incoming/kunming.tif"])
                self.assertTrue(candidates[0]["intersects_mines"])
                result = register_basemap(project.id, "incoming/kunming.tif", 8, 15)
                self.assertEqual(result["resource"]["status"], "pending")
                self.assertEqual(result["job"]["status"], "queued")
                # 候选带地面分辨率与原生层级（10×10 像素覆盖 0.5°，约 5 公里/像素 → 5 级）
                self.assertGreater(candidates[0]["ground_resolution_m"], 4000)
                self.assertEqual(candidates[0]["native_zoom"], 5)
                # 不传 max_zoom：按原生分辨率切，且不低于 min_zoom（原先写死 15 级）
                native = register_basemap(project.id, "incoming/kunming.tif", 8)
                self.assertEqual(native["resource"]["max_zoom"], 8)
                with self.assertRaises(ValueError):
                    register_basemap(project.id, "incoming/kunming.tif", 12, 8)
                with self.assertRaisesRegex(ValueError, "incoming"):
                    register_basemap(project.id, "../outside.tif", 8, 15)
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_tile_zoom_follows_native_resolution(self):
        """2026-12-01 使用人视角审视：切片层级按影像原生分辨率决定。

        原先前端与接口都写死切到 15 级（约 4.8 米/像素）：生产的 Level 15 底图刚好够，
        但换成 0.5 米正射影像，高清就被直接丢掉。"""
        import math

        from applications.project_hub.spatial_service import ground_resolution_m, native_tile_zoom

        latitude = 25.6415
        scale = math.cos(math.radians(latitude))
        # 生产 Level 15 底图：Web 墨卡托 4.777 米/像素（bounds 已统一成经纬度）
        level15 = {
            "crs": "EPSG:3857", "geographic": False, "pixel_size": 4.77731427,
            "bounds": [100.3396, 25.6406, 100.3438, 25.6430],
        }
        self.assertEqual(native_tile_zoom(level15), 15, "恰为 15 级的影像不得因浮点误差进位到 16")
        self.assertAlmostEqual(ground_resolution_m(level15), 4.77731427 * scale, places=2)
        # 0.5 米正射：原生 18 级
        ortho = {**level15, "pixel_size": 0.5972}
        self.assertEqual(native_tile_zoom(ortho), 18)
        # 经纬度影像：度按纬度换算成米（r02 验收用的 1.08 米登记影像 → 17 级）
        wgs84 = {
            "crs": "EPSG:4326", "geographic": True, "pixel_size": 1.073e-05,
            "bounds": [100.337088, 25.638344, 100.346304, 25.645232],
        }
        self.assertAlmostEqual(ground_resolution_m(wgs84), 1.077, places=2)
        self.assertEqual(native_tile_zoom(wgs84), 17)
        # 识别不出分辨率时不编造
        self.assertIsNone(native_tile_zoom({"bounds": [1.0, 2.0, 3.0, 4.0], "pixel_size": None}))
        self.assertIsNone(ground_resolution_m({"crs": "EPSG:4326"}))

    def test_basemap_scan_skips_in_progress_copies(self):
        """甲方建议 2026-09-03：.staging/.part 命名的半文件不得进入候选列表，
        也不得被登记（复制完成后才改回正式名）。"""
        from applications.project_hub.spatial_service import list_basemap_candidates, register_basemap

        created = create_project({"name": "半文件项目", "region": "Kunming"})
        project = Project.query.get(created["id"])
        project.spatial_resources.append(
            ProjectSpatialResource(
                resource_type="mine_vector",
                version=1,
                status="active",
                source_path=f"projects/{project.id}/mines/1/source.geojson",
                normalized_path=f"projects/{project.id}/mines/1/mines.geojson",
                source_format="geojson",
                bounds_json=json.dumps([102.0, 25.0, 102.5, 25.5]),
            )
        )
        db.session.commit()

        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            incoming = os.path.join(temp_dir, "incoming")
            os.makedirs(incoming)
            tif_path = os.path.join(incoming, "kunming.tif")
            driver = gdal.GetDriverByName("GTiff")
            dataset = driver.Create(tif_path, 10, 10, 1, gdal.GDT_Byte)
            dataset.SetGeoTransform([102.0, 0.05, 0.0, 25.5, 0.0, -0.05])
            crs = osr.SpatialReference()
            crs.ImportFromEPSG(4326)
            dataset.SetProjection(crs.ExportToWkt())
            dataset = None
            # 复制中的两种命名形态：后缀缀尾（.tif.part 不匹配 tif 后缀，天然排除）
            # 与中间插段（base.staging.tif 会匹配 .tif 后缀，必须显式过滤）
            with open(os.path.join(incoming, "kunming.tif.part"), "wb") as fh:
                fh.write(b"\x00" * 16)
            shutil.copy(tif_path, os.path.join(incoming, "base.staging.tif"))
            try:
                candidates = list_basemap_candidates(project.id)
                self.assertEqual(
                    [item["candidate"] for item in candidates],
                    ["incoming/kunming.tif"],
                    "半文件（.staging/.part 命名）不得出现在候选列表",
                )
                with self.assertRaisesRegex(ValueError, "复制中"):
                    register_basemap(project.id, "incoming/base.staging.tif", 8, 15)
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_worker_copy_recovers_from_interrupted_partial_copy(self):
        """甲方建议 2026-09-03：源文件复制必须原子；中断留下的半文件在重跑时
        被完整副本替换（曾经 target.exists() 即跳过导致切片读坏文件），并写 .ready。"""
        from applications.project_hub.spatial_worker import _copy_source_to_project

        created = create_project({"name": "原子复制项目", "region": "Kunming"})
        project = Project.query.get(created["id"])
        resource = ProjectSpatialResource(
            project_id=project.id,
            resource_type="basemap",
            version=1,
            status="pending",
            source_path="incoming/dali.tif",
            source_format="tif",
        )
        db.session.add(resource)
        db.session.flush()

        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            incoming = os.path.join(temp_dir, "incoming")
            os.makedirs(incoming)
            source = os.path.join(incoming, "dali.tif")
            with open(source, "wb") as fh:
                fh.write(b"\x7f" * 4096)
            with open(os.path.join(incoming, "dali.tfw"), "w", encoding="utf-8") as fh:
                fh.write("1.0\n0\n0\n-1.0\n0\n0\n")
            # 模拟上次复制中断：目标目录里已有半文件（字节数不足、无 .ready）
            target_dir = (
                Path(temp_dir) / "projects" / str(project.id) / "basemaps" / str(resource.id)
            )
            target_dir.mkdir(parents=True)
            partial = target_dir / "dali.tif"
            partial.write_bytes(b"\x7f" * 100)
            try:
                target = _copy_source_to_project(resource, Path(temp_dir))

                self.assertEqual(target.stat().st_size, 4096, "半文件必须被完整副本替换")
                self.assertTrue(
                    (target_dir / "dali.tif.ready").is_file(),
                    "复制完成必须写 .ready 完成标记",
                )
                self.assertEqual((target_dir / "dali.tfw").read_text(encoding="utf-8")[:3], "1.0")

                # 幂等：再次运行（模拟 worker 重启续跑）不重复制、不报错
                target_again = _copy_source_to_project(resource, Path(temp_dir))
                self.assertEqual(target_again, target)
                self.assertEqual(target.stat().st_size, 4096)
                self.assertEqual(
                    resource.source_path,
                    f"projects/{project.id}/basemaps/{resource.id}/dali.tif",
                )
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_worker_requeues_running_jobs_after_restart(self):
        from applications.models.project_spatial import ProjectSpatialJob
        from applications.project_hub.spatial_worker import recover_running_jobs

        created = create_project({"name": "Kunming", "region": "Kunming"})
        resource = ProjectSpatialResource(
            project_id=created["id"],
            resource_type="basemap",
            version=1,
            status="processing",
            source_path="incoming/kunming.tif",
            source_format="tif",
        )
        db.session.add(resource)
        db.session.flush()
        db.session.add(
            ProjectSpatialJob(
                id="job-running",
                project_id=created["id"],
                resource_id=resource.id,
                job_type="basemap_tiles",
                status="running",
                stage="tiling",
                progress=40,
                worker_id="old-worker",
            )
        )
        db.session.commit()

        self.assertEqual(recover_running_jobs(), 1)
        job = ProjectSpatialJob.query.get("job-running")
        self.assertEqual(job.status, "queued")
        self.assertEqual(job.stage, "queued")
        self.assertIsNone(job.worker_id)

    def test_run_forever_isolates_job_with_missing_resource_and_keeps_serving(self):
        from applications.models.project_spatial import ProjectSpatialJob
        from applications.project_hub import spatial_worker as worker_module

        created = create_project({"name": "Isolate Test", "region": "昆明"})
        db.session.add(
            ProjectSpatialJob(
                id="job-orphan",
                project_id=created["id"],
                resource_id=999999,
                job_type="basemap_tiles",
                status="queued",
                stage="queued",
            )
        )
        db.session.commit()

        worker = worker_module.SpatialWorker(worker_id="test-worker", poll_seconds=0.001)
        claims = {"count": 0}
        original_claim = worker_module.claim_next_job

        def counting_claim(worker_id):
            claims["count"] += 1
            return original_claim(worker_id)

        with patch.object(worker_module, "claim_next_job", side_effect=counting_claim):
            worker.run_forever(should_stop=lambda: claims["count"] >= 2)

        fresh = ProjectSpatialJob.query.get("job-orphan")
        self.assertEqual(fresh.status, "failed")
        self.assertIn("隔离", fresh.error_message)

    def test_activating_basemap_keeps_two_most_recent_retained_resources(self):
        import tempfile

        from applications.models.project_spatial import ProjectSpatialJob
        from applications.project_hub.spatial_worker import _activate_basemap

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        storage_root = Path(temp_dir.name)
        created = create_project({"name": "保留保护项目", "region": "洱源"})
        db.session.add(
            ProjectSpatialResource(
                project_id=created["id"],
                resource_type="mine_vector",
                version=1,
                status="active",
                source_path=f"projects/{created['id']}/mines/1/source.geojson",
                source_format="geojson",
            )
        )
        db.session.flush()

        resources = {}
        for version in (1, 2, 3):
            resource = ProjectSpatialResource(
                project_id=created["id"],
                resource_type="basemap",
                version=version,
                status="retained",
                source_path=f"projects/{created['id']}/basemaps/{{resource.id}}/source.tif",
                tile_path=f"projects/{created['id']}/tiles/{{resource.id}}",
                source_format="tif",
                min_zoom=8,
                max_zoom=15,
            )
            db.session.add(resource)
            db.session.flush()
            resources[version] = resource
            resource.tile_path = f"projects/{created['id']}/tiles/{resource.id}"
            resource.source_path = f"projects/{created['id']}/basemaps/{resource.id}/source.tif"
            tile_dir = storage_root / resource.tile_path
            (tile_dir / "9" / "500").mkdir(parents=True, exist_ok=True)
            (tile_dir / "9" / "500" / "300.png").write_bytes(b"png")
            source_dir = storage_root / "projects" / str(created["id"]) / "basemaps" / str(resource.id)
            source_dir.mkdir(parents=True, exist_ok=True)
            (source_dir / "source.tif").write_bytes(b"II*")

        new_resource = ProjectSpatialResource(
            project_id=created["id"],
            resource_type="basemap",
            version=4,
            status="processing",
            source_path="projects/kept/basemaps/kept/source.tif",
            tile_path="projects/kept/tiles/kept",
            source_format="tif",
            min_zoom=8,
            max_zoom=15,
        )
        db.session.add(new_resource)
        db.session.flush()
        kept_tile_dir = storage_root / "projects" / "kept" / "tiles" / "kept"
        kept_tile_dir.mkdir(parents=True, exist_ok=True)
        job = ProjectSpatialJob(
            id="job-keep-two",
            project_id=created["id"],
            resource_id=new_resource.id,
            job_type="basemap_tiles",
            status="running",
            stage="tiling",
        )
        db.session.add(job)
        db.session.commit()

        _activate_basemap(job, new_resource, storage_root)

        self.assertEqual(new_resource.status, "active")
        self.assertEqual(resources[3].status, "retained")
        self.assertEqual(resources[2].status, "retained")
        self.assertIsNone(
            ProjectSpatialResource.query.get(resources[1].id),
            "仅最旧的历史底图应被清理，最近两个必须保留",
        )
        self.assertFalse((storage_root / resources[1].tile_path).exists())
        self.assertTrue((storage_root / resources[2].tile_path).exists())
        self.assertTrue((storage_root / resources[3].tile_path).exists())

    def test_worker_generates_xyz_tile_and_activates_basemap(self):
        from applications.project_hub.spatial_service import register_basemap
        from applications.project_hub.spatial_worker import claim_next_job, process_job

        created = create_project({"name": "Tile Test", "region": "昆明"})
        db.session.add(
            ProjectSpatialResource(
                project_id=created["id"],
                resource_type="mine_vector",
                version=1,
                status="active",
                source_path=f"projects/{created['id']}/mines/1/source.geojson",
                normalized_path=f"projects/{created['id']}/mines/1/mines.geojson",
                source_format="geojson",
                bounds_json=json.dumps([102.0, 25.0, 102.5, 25.5]),
            )
        )
        db.session.commit()
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            incoming = os.path.join(temp_dir, "incoming")
            os.makedirs(incoming)
            tif_path = os.path.join(incoming, "small.tif")
            dataset = gdal.GetDriverByName("GTiff").Create(tif_path, 10, 10, 1, gdal.GDT_Byte)
            dataset.SetGeoTransform([102.0, 0.05, 0.0, 25.5, 0.0, -0.05])
            crs = osr.SpatialReference()
            crs.ImportFromEPSG(4326)
            dataset.SetProjection(crs.ExportToWkt())
            dataset.GetRasterBand(1).Fill(100)
            dataset = None
            try:
                queued = register_basemap(created["id"], "incoming/small.tif", 0, 0)
                job = claim_next_job("test-worker")
                process_job(job, poll_seconds=0.01)
                resource = ProjectSpatialResource.query.get(queued["resource"]["id"])
                self.assertEqual(resource.status, "active")
                self.assertEqual(job.status, "succeeded")
                self.assertTrue(any(Path(os.path.join(temp_dir, resource.tile_path)).rglob("*.png")))
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root


@unittest.skipIf(os.name == "nt", "进程组终止行为依赖 POSIX（标准跑法为 Linux 容器）")
class TestSpatialTerminateKillsWholeProcessGroup(unittest.TestCase):
    """取消终止必须整组杀（2026-11-05 迁移审查 P1-3，江西 4.4 同款）。

    gdal2tiles --processes=N 的 multiprocessing 池子进程不在 _terminate 的
    单点 terminate 范围内——孤儿池会继续切瓦片占 CPU/写盘。江西教训：取消
    链路不能只靠 mock 单测（曾有取消入参 TypeError 被 mock 静默吞掉），
    本用例用真实三进程组验证 killpg 行为。

    职责边界（2026-11-24）：这里只验证代码职责——整组杀、不留还在跑的孤儿。
    "被杀子进程的僵尸条目被收尸"是 PID 1 的职责，部署上由 compose 的 init: true
    保证（见 TestSpatialWorkerRunsUnderInitReaper 的静态断言）。此前把僵尸条目
    也算作"存活"，在没配 init 的一次性测试容器里必然假红。
    """

    PARENT_SCRIPT = (
        "import os, subprocess, sys\n"
        "children = [subprocess.Popen(['sleep', '300']) for _ in range(2)]\n"
        "print(f\"{os.getpid()},{children[0].pid},{children[1].pid}\", flush=True)\n"
        "for child in children:\n"
        "    child.wait()\n"
    )

    @staticmethod
    def _is_zombie(pid):
        """Linux：/proc/<pid>/stat 第 3 个字段为 Z 即已退出待收尸。无 /proc 的平台一律不是。"""
        try:
            with open(f"/proc/{int(pid)}/stat", "r", encoding="utf-8") as handle:
                fields = handle.read().rsplit(")", 1)[-1].split()
            return bool(fields) and fields[0] == "Z"
        except (OSError, ValueError, IndexError):
            return False

    @classmethod
    def _alive(cls, pid):
        """进程是否仍在运行。已退出、只剩待收尸的僵尸条目不算运行。"""
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True  # 存在但属他人
        return not cls._is_zombie(pid)

    def test_terminate_kills_parent_and_pool_children(self):
        import subprocess as sp
        import time

        from applications.project_hub.spatial_worker import _terminate

        parent_pid = child_a = child_b = -1
        parent = sp.Popen(
            [sys.executable, "-c", self.PARENT_SCRIPT],
            stdout=sp.PIPE, text=True, start_new_session=True,
        )
        try:
            first_line = parent.stdout.readline().strip()
            parent_pid, child_a, child_b = (int(part) for part in first_line.split(","))
            deadline = time.time() + 10
            while time.time() < deadline and not (self._alive(child_a) and self._alive(child_b)):
                time.sleep(0.05)
            self.assertTrue(self._alive(parent_pid) and self._alive(child_a) and self._alive(child_b),
                            "前置条件：父进程与两个池子进程应均在运行")

            _terminate(parent)

            deadline = time.time() + 10
            while time.time() < deadline and (self._alive(child_a) or self._alive(child_b)):
                time.sleep(0.05)
            self.assertFalse(self._alive(child_a) or self._alive(child_b),
                             "killpg 应整组回收 gdal2tiles 式 multiprocessing 池子进程，"
                             "不得留孤儿继续切瓦片")
            self.assertNotEqual(parent.poll(), None, "父进程应收口退出")
        finally:
            if parent.poll() is None:
                parent.kill()
            for pid in (parent_pid, child_a, child_b):
                try:
                    os.killpg(os.getpgid(int(pid)), 9)
                except (ProcessLookupError, PermissionError, OSError):
                    pass


class TestSpatialWorkerRunsUnderInitReaper(unittest.TestCase):
    """部署半边的静态断言：切片 worker 的容器必须由 init（tini）任 PID 1。

    _terminate 整组杀 gdal2tiles 的 multiprocessing 池后，被杀子进程重挂到 PID 1；
    入口是 exec python，不 reap 孤儿，反复取消任务会积累 Z 状态进程（2026-11-13
    风险复盘）。进程组 terminate 的行为由上一个用例验证，这里锁定它的部署前提，
    避免 compose 改动把 init 悄悄拿掉。"""

    def test_spatial_worker_service_declares_init(self):
        compose_path = Path(__file__).resolve().parents[1] / "docker-compose.prod.yml"
        lines = compose_path.read_text(encoding="utf-8").splitlines()
        start = next(
            (index for index, line in enumerate(lines) if line.rstrip() == "  spatial-worker:"),
            None,
        )
        self.assertIsNotNone(start, "compose 里应有 spatial-worker 服务")
        block = []
        for line in lines[start + 1:]:
            if re.match(r"^  [A-Za-z0-9_-]+:\s*$", line):  # 下一个服务头
                break
            block.append(line)
        self.assertTrue(
            any(line.strip() == "init: true" for line in block),
            "spatial-worker 必须 init: true（tini 任 PID 1 负责收尸）",
        )


class TestSpatialJobDeadlineKillsHangingProcess(unittest.TestCase):
    """切片任务 deadline（2026-11-05 生产化检查）：gdal2tiles 卡死（非取消）时
    轮询循环仍会刷新心跳、任务永远 running——SPATIAL_JOB_TIMEOUT_SECONDS 超时后
    必须整组终止（复用 _terminate 的 killpg）并抛 TimeoutError 落 failed。
    真实三进程组验证（与 TestSpatialTerminateKillsWholeProcessGroup 同源教训：
    mock 测不准进程组行为）。
    """

    HANG_SCRIPT = (
        "import os, subprocess, sys\n"
        "children = [subprocess.Popen(['sleep', '300']) for _ in range(2)]\n"
        "print(f\"{os.getpid()},{children[0].pid},{children[1].pid}\", flush=True)\n"
        "for child in children:\n"
        "    child.wait()\n"
    )

    @staticmethod
    def _alive(pid):
        try:
            os.kill(int(pid), 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    def test_deadline_terminates_hanging_group_and_raises(self):
        import subprocess as sp
        import tempfile
        import time as time_mod
        import types
        import unittest.mock as mock

        from applications.project_hub import spatial_worker

        real_popen = sp.Popen
        spawned = []

        def _fake_popen(_command, env, start_new_session):
            handle = real_popen(
                [sys.executable, "-c", self.HANG_SCRIPT],
                stdout=sp.PIPE, text=True, start_new_session=True,
            )
            spawned.append(handle)
            return handle

        job_stub = types.SimpleNamespace(
            cancel_requested=False, heartbeat_at=None, progress=0.0,
        )
        resource_stub = types.SimpleNamespace(
            min_zoom=10, max_zoom=12, bounds_json="[[100.0, 25.0, 101.0, 26.0]]",
        )
        db_stub = types.SimpleNamespace(
            session=types.SimpleNamespace(expire=lambda *_: None, commit=lambda: None),
        )

        try:
            with mock.patch.dict(os.environ, {"SPATIAL_JOB_TIMEOUT_SECONDS": "1"}), \
                    mock.patch.object(spatial_worker.subprocess, "Popen", side_effect=_fake_popen), \
                    mock.patch.object(spatial_worker, "db", db_stub):
                started = time_mod.monotonic()
                with self.assertRaises(TimeoutError) as raised:
                    spatial_worker._run_gdal2tiles(
                        job_stub, resource_stub, Path("unused-source.tif"),
                        Path(tempfile.mkdtemp(prefix="deadline-tiles-")), poll_seconds=0.05,
                    )
                elapsed = time_mod.monotonic() - started
                self.assertIn("上限", str(raised.exception))
                self.assertLess(elapsed, 30, "1s deadline 应快速触发，而不是等满真实切片时长")
            self.assertTrue(spawned, "应真实拉起子进程（非 mock 空转）")
            self.assertNotEqual(spawned[0].poll(), None,
                                "deadline 路径必须经 _terminate 收口卡死进程（killpg 整组）")
        finally:
            for handle in spawned:
                if handle.poll() is None:
                    try:
                        os.killpg(os.getpgid(handle.pid), 9)
                    except (ProcessLookupError, PermissionError, OSError):
                        handle.kill()

    def test_deadline_env_floor_allows_one_second(self):
        """下限 1s：显式配置小值（测试/调试）不被 max(60) 钳住。"""
        import tempfile
        import types
        import unittest.mock as mock

        from applications.project_hub import spatial_worker

        job_stub = types.SimpleNamespace(
            cancel_requested=False, heartbeat_at=None, progress=0.0,
        )
        resource_stub = types.SimpleNamespace(
            min_zoom=10, max_zoom=12, bounds_json="[[100.0, 25.0, 101.0, 26.0]]",
        )
        db_stub = types.SimpleNamespace(
            session=types.SimpleNamespace(expire=lambda *_: None, commit=lambda: None),
        )
        import subprocess as sp
        real_popen = sp.Popen
        hang = real_popen(
            [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True,
        )
        try:
            def _fake_popen(_command, env, start_new_session):
                return hang

            with mock.patch.dict(os.environ, {"SPATIAL_JOB_TIMEOUT_SECONDS": "1"}), \
                    mock.patch.object(spatial_worker.subprocess, "Popen", side_effect=_fake_popen), \
                    mock.patch.object(spatial_worker, "db", db_stub):
                import time as time_mod
                started = time_mod.monotonic()
                with self.assertRaises(TimeoutError):
                    spatial_worker._run_gdal2tiles(
                        job_stub, resource_stub, Path("unused.tif"),
                        Path(tempfile.mkdtemp(prefix="deadline-floor-")), poll_seconds=0.05,
                    )
                self.assertLess(time_mod.monotonic() - started, 10)
        finally:
            try:
                os.killpg(os.getpgid(hang.pid), 9)
            except (ProcessLookupError, PermissionError, OSError):
                hang.kill()


if __name__ == "__main__":
    unittest.main()


class TestBasemapFormatExtension(unittest.TestCase):
    """优化建议二.1：底图格式扩充（IMG/JPG/PNG/ENVI）。

    底图切片链 metadata/tiling 均走 GDAL 通用驱动，扩格式只放宽投递白名单；
    推理输入固定 GeoTIFF 不受影响。JPG/PNG 无内嵌地理参考，必须同名世界文件+.prj；
    无 CRS 的文件在候选列表跳过、单独登记得到明确报错。
    """

    def setUp(self):
        self.app = create_app("testing")
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _project_with_mines(self, name):
        from applications.models.project import Project
        from applications.models.project_spatial import ProjectSpatialResource
        from applications.project_hub.service import create_project

        created = create_project({"name": name, "region": "Kunming"})
        project = Project.query.get(created["id"])
        project.spatial_resources.append(
            ProjectSpatialResource(
                resource_type="mine_vector",
                version=1,
                status="active",
                source_path=f"projects/{project.id}/mines/1/source.geojson",
                normalized_path=f"projects/{project.id}/mines/1/mines.geojson",
                source_format="geojson",
                bounds_json=json.dumps([102.0, 25.0, 102.5, 25.5]),
            )
        )
        db.session.commit()
        return project

    @staticmethod
    def _set_georeference(dataset):
        dataset.SetGeoTransform([102.0, 0.05, 0.0, 25.5, 0.0, -0.05])
        crs = osr.SpatialReference()
        crs.ImportFromEPSG(4326)
        dataset.SetProjection(crs.ExportToWkt())
        return None

    def _write_world_files(self, incoming, stem):
        # 世界文件给像元中心：顶左像元中心 = (102.025, 25.475)
        (Path(incoming) / f"{stem}.jgw").write_text(
            "0.05\n0.0\n0.0\n-0.05\n102.025\n25.475\n", encoding="utf-8"
        )
        crs = osr.SpatialReference()
        crs.ImportFromEPSG(4326)
        (Path(incoming) / f"{stem}.prj").write_text(crs.ExportToWkt(), encoding="utf-8")

    def test_img_jpg_png_envi_candidates_register_and_unreferenced_rejected(self):
        from applications.project_hub.spatial_service import (
            list_basemap_candidates,
            register_basemap,
        )

        project = self._project_with_mines("扩格式项目")
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            incoming = os.path.join(temp_dir, "incoming")
            os.makedirs(incoming)
            try:
                # IMG (Erdas HFA)：自带地理参考
                hfa = gdal.GetDriverByName("HFA")
                self.assertIsNotNone(hfa)
                ds = hfa.Create(os.path.join(incoming, "mine.img"), 10, 10, 1, gdal.GDT_Byte)
                self._set_georeference(ds)
                ds = None
                # JPG：无内嵌参考，配 .jgw+.prj
                mem = gdal.GetDriverByName("MEM").Create("", 10, 10, 1, gdal.GDT_Byte)
                self._set_georeference(mem)
                jpeg = gdal.GetDriverByName("JPEG")
                self.assertIsNotNone(jpeg)
                ds = jpeg.CreateCopy(os.path.join(incoming, "mine.jpg"), mem)
                ds = None
                mem = None
                self._write_world_files(incoming, "mine")
                # ENVI：<同名>.dat + <同名>.hdr 成对
                envi = gdal.GetDriverByName("ENVI")
                self.assertIsNotNone(envi)
                ds = envi.Create(os.path.join(incoming, "mine.dat"), 10, 10, 1, gdal.GDT_Byte)
                self._set_georeference(ds)
                ds = None
                # PNG：无世界文件 → 无 CRS
                png = gdal.GetDriverByName("PNG")
                ds = png.CreateCopy(
                    os.path.join(incoming, "unref.png"),
                    gdal.GetDriverByName("MEM").Create("", 10, 10, 1, gdal.GDT_Byte),
                )
                ds = None
                # 非白名单扩展名
                (Path(incoming) / "note.txt").write_text("x", encoding="utf-8")

                candidates = list_basemap_candidates(project.id)
                by_name = {
                    Path(item["candidate"]).name: item for item in candidates
                }
                self.assertIn("mine.img", by_name)
                self.assertIn("mine.jpg", by_name)
                self.assertIn("mine.dat", by_name)
                self.assertNotIn("unref.png", by_name)
                self.assertNotIn("note.txt", by_name)
                # JPG 的世界文件进入 sidecars 展示
                self.assertIn("mine.jgw", by_name["mine.jpg"]["sidecars"])
                self.assertIn("mine.prj", by_name["mine.jpg"]["sidecars"])

                # Erdas IMG 大文件的外部数据/金字塔也进入 sidecars 展示（拷贝随行）
                (Path(incoming) / "mine.ige").write_bytes(b"fake-ige")
                (Path(incoming) / "mine.rrd").write_bytes(b"fake-rrd")
                refreshed = {Path(item["candidate"]).name: item for item in list_basemap_candidates(project.id)}
                self.assertIn("mine.ige", refreshed["mine.img"]["sidecars"])
                self.assertIn("mine.rrd", refreshed["mine.img"]["sidecars"])

                # 各格式均能走完登记（排队切片任务）
                for candidate in ("incoming/mine.img", "incoming/mine.jpg", "incoming/mine.dat"):
                    result = register_basemap(project.id, candidate, 8, 15)
                    self.assertEqual(result["resource"]["status"], "pending")
                    self.assertEqual(result["job"]["status"], "queued")

                # 无 CRS 的 PNG 单独登记：明确报错而非静默
                with self.assertRaisesRegex(ValueError, "CRS"):
                    register_basemap(project.id, "incoming/unref.png", 8, 15)
                # 非白名单扩展名：格式提示
                with self.assertRaisesRegex(ValueError, "底图仅支持"):
                    register_basemap(project.id, "incoming/note.txt", 8, 15)
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root


class TestSpatialWorkerHeartbeat(unittest.TestCase):
    """容器判活心跳（2026-10-24 审查 P2-12）：DB heartbeat_at 仅任务运行中存在，
    空闲 worker 由 run_forever 每 30s、任务轮询每 poll touch 心跳文件。"""

    def test_touch_heartbeat_writes_file_and_swallows_os_errors(self):
        from applications.project_hub import spatial_worker

        with tempfile.TemporaryDirectory(prefix="spatial-hb-") as tmp:
            target = Path(tmp) / "hb"
            spatial_worker._touch_heartbeat(target)
            self.assertTrue(target.exists())
            # 只读目录等 OSError 不得冒泡杀死 worker 循环
            spatial_worker._touch_heartbeat(Path(tmp) / "no" / "such" / "dir" / "hb")

    def test_run_forever_touches_heartbeat_each_idle_cycle(self):
        import applications.project_hub.spatial_worker as sw

        heartbeat = Path(tempfile.mkdtemp(prefix="spatial-hb-run-")) / "heartbeat"
        original = sw.HEARTBEAT_FILE
        sw.HEARTBEAT_FILE = heartbeat
        # 默认参数在 def 时绑定，同步替换函数级默认以命中测试路径
        original_touch = sw._touch_heartbeat
        sw._touch_heartbeat = lambda path=None: original_touch(
            heartbeat if path in (None, original) else path
        )
        try:
            with patch.object(sw, "recover_running_jobs"), patch.object(
                sw, "claim_next_job", return_value=None
            ), patch.object(sw.time, "sleep"):
                stop_after_first = iter([False, True])

                def should_stop():
                    try:
                        return next(stop_after_first)
                    except StopIteration:
                        return True

                sw.SpatialWorker(poll_seconds=0).run_forever(should_stop)
            self.assertTrue(heartbeat.exists(), "空闲循环必须落心跳文件")
        finally:
            sw._touch_heartbeat = original_touch
            sw.HEARTBEAT_FILE = original
            shutil.rmtree(heartbeat.parent, ignore_errors=True)

    def test_heartbeat_wired_into_run_forever_and_job_poll_loop(self):
        source = Path(
            os.path.join(os.path.dirname(__file__), "applications/project_hub/spatial_worker.py")
        ).read_text(encoding="utf-8")
        run_forever = source[source.index("def run_forever"):]
        self.assertIn("_touch_heartbeat()", run_forever, "空闲循环必须周期 touch")
        self.assertIn("last_heartbeat", run_forever, "必须为 30s 节奏（非每 poll 一次）")
        poll = source[source.index("while process.poll() is None:"):]
        poll = poll[: poll.index("db.session.commit()")]
        self.assertIn(
            "_touch_heartbeat()",
            poll,
            "任务轮询必须随 heartbeat_at 同步 touch（长任务期间判活不失效）",
        )
