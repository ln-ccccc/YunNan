import json
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications import create_app
from applications.extensions import db
from applications.models.classification_result import ClassificationResult
from applications.models.project import ProjectDataset, ProjectMineBinding
from applications.models.project_spatial import ProjectSpatialResource
from applications.project_hub.service import create_project


class TestProjectMapIsolation(unittest.TestCase):
    def setUp(self):
        self.app = create_app("testing")
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_geojson_and_manifest_use_only_requested_project(self):
        from applications.project_hub.project_map import get_project_geojson, get_project_map_manifest

        first = create_project({"name": "Dali", "region": "Dali"})
        second = create_project({"name": "Kunming", "region": "Kunming"})
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            try:
                for project, fid, longitude in ((first, 1, 100.0), (second, 2, 102.0)):
                    mine_dir = os.path.join(temp_dir, "projects", str(project["id"]), "mines", str(fid))
                    os.makedirs(mine_dir)
                    relative = f"projects/{project['id']}/mines/{fid}/mines.geojson"
                    with open(os.path.join(temp_dir, relative), "w", encoding="utf-8") as stream:
                        json.dump(
                            {
                                "type": "FeatureCollection",
                                "source_path": "projects/1/mines/1/mines.geojson",
                                "features": [
                                    {
                                        "type": "Feature",
                                        "output_dir": "D:/private/output",
                                        "properties": {
                                            "FID_1": fid,
                                            "file_path": "D:/private/mine.geojson",
                                            "metadata": {
                                                "source_path": "projects/1/mines/1/source.geojson",
                                                "label": "保留的公开属性",
                                            },
                                            "nested": [[{"tile_path": "projects/1/tiles/1", "label": "嵌套公开属性"}]],
                                        },
                                        "geometry": {
                                            "type": "Polygon",
                                            "coordinates": [[[longitude, 25], [longitude + 0.1, 25], [longitude, 25.1], [longitude, 25]]],
                                        },
                                    }
                                ],
                            },
                            stream,
                        )
                    db.session.add(
                        ProjectSpatialResource(
                            project_id=project["id"],
                            resource_type="mine_vector",
                            version=1,
                            status="active",
                            source_path=relative,
                            normalized_path=relative,
                            source_format="geojson",
                            bounds_json=json.dumps([longitude, 25, longitude + 0.1, 25.1]),
                        )
                    )
                    db.session.add(
                        ProjectSpatialResource(
                            project_id=project["id"],
                            resource_type="basemap",
                            version=1,
                            status="active",
                            source_path=f"projects/{project['id']}/basemaps/{fid}/source.tif",
                            tile_path=f"projects/{project['id']}/tiles/{fid}",
                            source_format="tif",
                            bounds_json=json.dumps([longitude, 25, longitude + 0.1, 25.1]),
                            min_zoom=8,
                            max_zoom=15,
                        )
                    )
                    tile_dir = Path(temp_dir) / f"projects/{project['id']}/tiles/{fid}/8/0"
                    tile_dir.mkdir(parents=True)
                    (tile_dir.parent.parent / ".active").write_text(str(fid), encoding="ascii")
                    (tile_dir / "0.png").write_bytes(b"png-tile")
                db.session.commit()

                first_geojson = get_project_geojson(first["id"])
                first_properties = first_geojson["features"][0]["properties"]
                self.assertNotIn("source_path", first_geojson)
                self.assertNotIn("output_dir", first_geojson["features"][0])
                self.assertEqual(first_properties["FID_1"], 1)
                self.assertNotIn("file_path", first_properties)
                self.assertEqual(first_properties["metadata"], {"label": "保留的公开属性"})
                self.assertEqual(first_properties["nested"], [[{"label": "嵌套公开属性"}]])
                self.assertEqual(get_project_geojson(second["id"])["features"][0]["properties"]["FID_1"], 2)
                manifest = get_project_map_manifest(second["id"])
                self.assertTrue(manifest["map_ready"])
                self.assertIn(f"/tiles/projects/{second['id']}/", manifest["tile_url"])
                self.assertIn(f"/api/projects/{second['id']}/", manifest["api_tile_url"])
                # 当前底图来源标识：地图页角标展示"这个项目的底图是哪张/第几版"，
                # 多项目激活同一张导入影像时不至于误会底图没跟项目切换（2026-12-03）
                self.assertEqual(manifest["basemap_name"], "source.tif")
                self.assertEqual(manifest["basemap_version"], 1)
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_manifest_omits_tile_templates_without_all_active_tile_artifacts(self):
        from applications.project_hub.project_map import get_project_map_manifest

        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            try:
                for suffix, tile_path_kind in (
                    ("no-path", "no-path"),
                    ("no-marker", "no-marker"),
                    ("no-png", "no-png"),
                ):
                    project = create_project({"name": suffix, "region": "Kunming"})
                    tile_path = None
                    if tile_path_kind != "no-path":
                        tile_path = f"projects/{project['id']}/tiles/1"
                    db.session.add(
                        ProjectSpatialResource(
                            project_id=project["id"],
                            resource_type="basemap",
                            version=1,
                            status="active",
                            source_path=f"projects/{project['id']}/basemaps/1/source.tif",
                            tile_path=tile_path,
                            source_format="tif",
                            bounds_json=json.dumps([100.0, 25.0, 100.1, 25.1]),
                            min_zoom=8,
                            max_zoom=15,
                        )
                    )
                    if tile_path_kind == "no-marker":
                        tile_file = Path(temp_dir) / tile_path / "8/0/0.png"
                        tile_file.parent.mkdir(parents=True)
                        tile_file.write_bytes(b"png-tile")
                    elif tile_path_kind == "no-png":
                        tile_dir = Path(temp_dir) / tile_path
                        tile_dir.mkdir(parents=True)
                        (tile_dir / ".active").write_text("1", encoding="ascii")
                    db.session.commit()

                    manifest = get_project_map_manifest(project["id"])

                    with self.subTest(tile_path_kind=tile_path_kind):
                        self.assertIsNone(manifest["tile_url"])
                        self.assertIsNone(manifest["api_tile_url"])
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_project_without_active_mines_does_not_fallback(self):
        from applications.project_hub.project_map import get_project_geojson

        project = create_project({"name": "Empty", "region": "Kunming"})
        with self.assertRaisesRegex(ValueError, "暂无项目数据"):
            get_project_geojson(project["id"])


class TestProjectInferenceOutputFiles(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        os.environ["PROJECT_STORAGE_ROOT"] = self.temp_dir.name
        self.app = create_app("testing")
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        from applications.auth.service import sync_admin_from_env

        self.app.config["ADMIN_USERNAME"] = "admin"
        self.app.config["ADMIN_PASSWORD"] = "Secret123!"
        sync_admin_from_env()
        response = self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "Secret123!"},
        )
        self.assertEqual(response.status_code, 200)

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()
        if self.previous_root is None:
            os.environ.pop("PROJECT_STORAGE_ROOT", None)
        else:
            os.environ["PROJECT_STORAGE_ROOT"] = self.previous_root
        self.temp_dir.cleanup()

    def test_bound_project_output_image_is_served(self):
        project = create_project({"name": "Dali", "region": "Dali"})
        db.session.add(
            ProjectMineBinding(
                project_id=project["id"],
                mine_fid=101,
                sort_order=0,
            )
        )
        db.session.commit()
        output = (
            Path(self.temp_dir.name)
            / f"projects/{project['id']}/outputs/inference/101/101+2022.png"
        )
        output.parent.mkdir(parents=True)
        output.write_bytes(b"project-image")

        response = self.client.get(
            f"/api/projects/{project['id']}/outputs/inference/101/101+2022.png"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b"project-image")
        self.assertEqual(response.mimetype, "image/png")
        response.close()

    def test_bound_project_output_label_geotiff_is_served_as_binary(self):
        project = create_project({"name": "Dali", "region": "Dali"})
        db.session.add(
            ProjectMineBinding(
                project_id=project["id"],
                mine_fid=101,
                sort_order=0,
            )
        )
        db.session.commit()
        label_bytes = b"II*\x00georeferenced-label"
        output = (
            Path(self.temp_dir.name)
            / f"projects/{project['id']}/outputs/inference/101/101+2022_label.tif"
        )
        output.parent.mkdir(parents=True)
        output.write_bytes(label_bytes)

        response = self.client.get(
            f"/api/projects/{project['id']}/outputs/inference/101/101+2022_label.tif"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, label_bytes)
        response.close()

    def test_bound_project_output_rejects_non_label_geotiff(self):
        project = create_project({"name": "Dali", "region": "Dali"})
        db.session.add(
            ProjectMineBinding(
                project_id=project["id"],
                mine_fid=101,
                sort_order=0,
            )
        )
        db.session.commit()
        output = (
            Path(self.temp_dir.name)
            / f"projects/{project['id']}/outputs/inference/101/101+2022.tif"
        )
        output.parent.mkdir(parents=True)
        output.write_bytes(b"unexpected-tiff")

        response = self.client.get(
            f"/api/projects/{project['id']}/outputs/inference/101/101+2022.tif"
        )

        self.assertEqual(response.status_code, 400)
        response.close()

    def test_project_output_rejects_unbound_fid_and_requires_login(self):
        project = create_project({"name": "Dali", "region": "Dali"})
        db.session.add(
            ProjectMineBinding(
                project_id=project["id"],
                mine_fid=101,
                sort_order=0,
            )
        )
        db.session.commit()
        path = f"/api/projects/{project['id']}/outputs/inference/202/202+2022.png"

        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.app.test_client().get(path).status_code, 401)

    def test_interpretation_history_lists_only_requested_project_outputs(self):
        first = create_project({"name": "Dali", "region": "Dali"})
        second = create_project({"name": "Kunming", "region": "Kunming"})
        for project, fid in ((first, 101), (second, 202)):
            db.session.add(
                ProjectMineBinding(
                    project_id=project["id"],
                    mine_fid=fid,
                    sort_order=0,
                )
            )
            output = (
                Path(self.temp_dir.name)
                / f"projects/{project['id']}/outputs/inference/{fid}/{fid}+2022.png"
            )
            output.parent.mkdir(parents=True)
            output.write_bytes(b"project-image")
        db.session.commit()

        response = self.client.get(
            f"/api/analysis/kml_roi_history?project_id={first['id']}"
        )

        self.assertEqual(response.status_code, 200)
        payload = json.loads(response.data.decode("utf-8"))
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["data"][0]["data"]["fid"], 101)
        self.assertIsNone(payload["data"][0]["data"]["result_id"])
        self.assertIsNone(payload["data"][0]["data"]["vector_status"])
        self.assertIsNone(payload["data"][0]["data"]["vector_error"])
        self.assertIn(f"/api/projects/{first['id']}/", payload["data"][0]["after_img"])
        self.assertNotIn("202+2022.png", payload["data"][0]["after_img"])

    def test_interpretation_history_includes_persisted_classification_result_link(self):
        project = create_project({"name": "Dali", "region": "Dali"})
        db.session.add(ProjectMineBinding(project_id=project["id"], mine_fid=101, sort_order=0))
        output = (
            Path(self.temp_dir.name)
            / f"projects/{project['id']}/outputs/inference/101/101+2024.png"
        )
        output.parent.mkdir(parents=True)
        output.write_bytes(b"project-image")
        result = ClassificationResult(
            project_id=project["id"],
            mine_fid=101,
            year=2024,
            inference_job_id="job-history-link",
            model_id="cc-ln/CUGRS",
            mine_resource_id=1,
            vector_status="vector_failed",
            vector_error="label_missing",
        )
        db.session.add(result)
        db.session.flush()
        db.session.add(
            ProjectDataset(
                project_id=project["id"],
                dataset_kind="inference_result",
                display_name="地物分类 FID 101 2024",
                file_path=str(output.parent),
                source_format="classification_dir",
                mine_fid=101,
                year_start=2024,
                year_end=2024,
                slice_config_json=json.dumps(
                    {"classification_result_id": result.id},
                    ensure_ascii=False,
                ),
            )
        )
        db.session.commit()

        response = self.client.get(
            f"/api/analysis/kml_roi_history?project_id={project['id']}"
        )

        self.assertEqual(response.status_code, 200)
        data = response.get_json()["data"][0]["data"]
        self.assertEqual(data["result_id"], result.id)
        self.assertEqual(data["vector_status"], "vector_failed")
        self.assertEqual(data["vector_error"], "label_missing")


class TestProjectStatsAreaAggregation(unittest.TestCase):
    """面积聚合必须以矢量属性（m²）优先，绑定快照仅兜底（gui-audit #2）。

    背景：project 1 绑定导入曾把 area 映射到 SHAPE_Area（平方度量纲），
    聚合优先取快照导致 mineAreaTotal≈0.0007，前端按 m²÷10000 显示公顷得 0.00。
    """

    def setUp(self):
        # stats 结果带模块级 TTL 缓存，同进程先跑的其他测试会用同名 project id 污染缓存
        from applications.project_hub.project_map import invalidate_project_stats_cache

        invalidate_project_stats_cache()
        self.app = create_app("testing")
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def test_property_area_wins_over_miscaled_binding_snapshot(self):
        from applications.project_hub.project_map import get_project_stats

        project = create_project({"name": "面积口径", "region": "大理"})
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            try:
                features = []
                # 两座带官方图斑面积（m²）的矿山 + 快照被平方度量纲污染的绑定
                for fid, tbty in ((601, 9375.71), (602, 1_500_000)):
                    features.append(
                        {
                            "type": "Feature",
                            "properties": {"FID_1": fid, "TBTYMJ": str(tbty), "HFZLQK": "未治理"},
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [[[100.0, 25.0], [100.01, 25.0], [100.0, 25.01], [100.0, 25.0]]],
                            },
                        }
                    )
                # 第五座：area 属性为真值非数字，必须级联回落 TBTYMJ_1 而非丢面积（数据流遍 Low）
                features.append(
                    {
                        "type": "Feature",
                        "properties": {"FID_1": 605, "area": "待定", "TBTYMJ_1": 500_000},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[102.0, 25.0], [102.01, 25.0], [102.0, 25.01], [102.0, 25.0]]],
                        },
                    }
                )
                # 第四座：官方面积字段名为 TBTYMJ_1 变体（三调合并 shapefile 命名，审查 P2-2）
                features.append(
                    {
                        "type": "Feature",
                        "properties": {"FID_1": 604, "TBTYMJ_1": 2_400_000, "HFZLQK": "已治理"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[101.5, 25.0], [101.51, 25.0], [101.5, 25.01], [101.5, 25.0]]],
                        },
                    }
                )
                # 第三座无任何面积属性，仅绑定快照（按 m² 兜底口径 800000）
                features.append(
                    {
                        "type": "Feature",
                        "properties": {"FID_1": 603, "HFZLQK": "已治理"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[101.0, 25.0], [101.01, 25.0], [101.0, 25.01], [101.0, 25.0]]],
                        },
                    }
                )
                mine_dir = os.path.join(temp_dir, "projects", str(project["id"]), "mines", "1")
                os.makedirs(mine_dir)
                with open(os.path.join(mine_dir, "mines.geojson"), "w", encoding="utf-8") as stream:
                    json.dump({"type": "FeatureCollection", "features": features}, stream)
                db.session.add(
                    ProjectSpatialResource(
                        project_id=project["id"],
                        resource_type="mine_vector",
                        version=1,
                        status="active",
                        source_path=f"projects/{project['id']}/mines/1/mines.geojson",
                        normalized_path=f"projects/{project['id']}/mines/1/mines.geojson",
                        source_format="geojson",
                        bounds_json=json.dumps([100.0, 25.0, 101.01, 25.01]),
                    )
                )
                # 601/602 快照为平方度量纲的假值（1e-7 量级），必须被属性覆盖；603 快照为 m² 兜底值
                for fid, snapshot in ((601, 8.4559e-07), (602, 1.2e-06), (603, 800_000.0)):
                    db.session.add(
                        ProjectMineBinding(
                            project_id=project["id"],
                            mine_fid=fid,
                            area_snapshot=snapshot,
                            status_snapshot="未治理" if fid != 603 else "已治理",
                            sort_order=fid,
                        )
                    )
                db.session.commit()

                stats = get_project_stats(project["id"])
                self.assertAlmostEqual(stats["mineAreaTotal"], 9375.71 + 1_500_000 + 2_400_000 + 800_000 + 500_000, places=2)
                self.assertEqual(stats["areaStats"], {"small": 3, "medium": 1, "large": 1})  # 605 级联成功入small；604=2.4M²>2M 为 large
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_trend_report_summary_aggregates_class_ratio_files(self):
        """趋势报告曾为死接口（trend_reports/ 无生成方）。2026-10-27 起汇总模式
        现场聚合推理产物的 class_ratio_percent.json：首末年占比、方向计数、过滤。"""
        from applications.project_hub.project_map import get_project_trend_report

        project = create_project({"name": "趋势聚合", "region": "大理"})
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            try:
                pid = project["id"]
                features = []
                for fid, area in ((801, 1_000_000.0), (802, 2_000_000.0), (803, 500_000.0)):
                    features.append(
                        {
                            "type": "Feature",
                            "properties": {"FID_1": fid, "Name": f"矿山{fid}", "TBTYMJ": area},
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [[[100.0, 25.0], [100.01, 25.0], [100.0, 25.01], [100.0, 25.0]]],
                            },
                        }
                    )
                mine_dir = os.path.join(temp_dir, "projects", str(pid), "mines", "1")
                os.makedirs(mine_dir)
                with open(os.path.join(mine_dir, "mines.geojson"), "w", encoding="utf-8") as stream:
                    json.dump({"type": "FeatureCollection", "features": features}, stream)
                db.session.add(
                    ProjectSpatialResource(
                        project_id=pid,
                        resource_type="mine_vector",
                        version=1,
                        status="active",
                        source_path=f"projects/{pid}/mines/1/mines.geojson",
                        normalized_path=f"projects/{pid}/mines/1/mines.geojson",
                        source_format="geojson",
                        bounds_json=json.dumps([100.0, 25.0, 100.01, 25.01]),
                    )
                )
                for fid in (801, 802, 803):
                    db.session.add(ProjectMineBinding(project_id=pid, mine_fid=fid, sort_order=fid))
                db.session.commit()

                def write_ratio(fid, years, percents, totals=None):
                    target = os.path.join(temp_dir, "projects", str(pid), "outputs", "inference", str(fid))
                    os.makedirs(target, exist_ok=True)
                    with open(os.path.join(target, "class_ratio_percent.json"), "w", encoding="utf-8") as stream:
                        json.dump(
                            {
                                "fid": str(fid),
                                "class_names": ["grassland", "bareground"],
                                "years": years,
                                "totals": totals if totals is not None else [100, 100],
                                "series_percent": {"grassland": percents, "bareground": percents},
                            },
                            stream,
                        )

                write_ratio(801, [2020, 2024], [10.0, 25.0])  # +15 上升
                write_ratio(802, [2020, 2024], [40.0, 20.0])  # -20 下降
                # 两期解译范围的空间交集（推理发布时随矩阵写出的覆盖统计）：升降只统计可比矿山
                for fid in (801, 802, 803):
                    matrix_dir = os.path.join(temp_dir, "projects", str(pid), "outputs", "change_matrix")
                    os.makedirs(matrix_dir, exist_ok=True)
                    with open(os.path.join(matrix_dir, f"{fid}.json"), "w", encoding="utf-8") as stream:
                        json.dump({
                            "has_change_matrix": True, "old_year": 2020, "new_year": 2024,
                            "coverage": {"old_year": 2020, "new_year": 2024, "common_valid_ratio": 0.96},
                        }, stream)
                # 803 无 ratio 文件 → missing

                # 可比性只在配了提醒值时才判；801/802/803 的矩阵覆盖统计里共同有效范围都是 96% → 可比
                def trend(direction="all"):
                    with patch.dict(os.environ, {"CHANGE_MATRIX_COVERAGE_WARN_RATIO": "0.8"}):
                        return get_project_trend_report(pid, None, class_name="bareground", direction=direction)

                report = trend()
                self.assertTrue(report["available"])
                self.assertEqual(report["mine_total"], 3)
                self.assertEqual(
                    report["coverage"],
                    {
                        "matrix_ready_count": 2,
                        "matrix_missing_count": 1,
                        "comparable_count": 2,
                        "incomparable_count": 0,
                        "comparability_unknown_count": 0,
                    },
                )
                self.assertEqual(
                    report["class_trends"]["selected_class"],
                    {"upward_count": 1, "downward_count": 1, "stable_count": 0},
                )
                rows = report["tables"]["selected_class_rows"]
                self.assertEqual([row["fid"] for row in rows], [801, 802])  # delta 降序
                first = rows[0]
                self.assertEqual(first["start_year"], 2020)
                self.assertAlmostEqual(first["delta_percent"], 15.0, places=3)
                self.assertAlmostEqual(first["start_area_km2"], 0.1, places=3)  # 1e6m²×10%
                self.assertAlmostEqual(first["delta_area_km2"], 0.15, places=3)

                up_only = trend("up")
                self.assertEqual([row["fid"] for row in up_only["tables"]["selected_class_rows"]], [801])

                for direction, ids in (("upward", [801]), ("downward", [802]), ("down", [802]), ("stable", [])):
                    with self.subTest(direction=direction):
                        filtered = trend(direction)
                        self.assertEqual([row["fid"] for row in filtered["tables"]["selected_class_rows"]], ids)
                self.assertEqual(first["mine_area_m2"], 1_000_000.0)
                write_ratio(803, [2020, 2024], [40, 40.5])
                stable = trend("stable")
                self.assertEqual([row["fid"] for row in stable["tables"]["selected_class_rows"]], [803])
                write_ratio(803, [2020, 2024], [40, None])
                missing = trend()
                self.assertEqual(missing["coverage"]["matrix_ready_count"], 2)

                write_ratio(803, [2020, 2024], [0, 0], totals=[0, 100])
                no_pixels = trend("stable")
                self.assertEqual(no_pixels["tables"]["selected_class_rows"], [])
                self.assertEqual(no_pixels["coverage"]["matrix_ready_count"], 2)

                empty = create_project({"name": "无成果趋势"})
                empty_report = get_project_trend_report(empty["id"], None, class_name="bareground", direction="all")
                self.assertFalse(empty_report["available"])
                self.assertIn("暂无", empty_report["message"])
            finally:
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root

    def test_stats_indices_aggregation_and_short_ttl_cache(self):
        from applications.project_hub.project_map import get_project_stats, invalidate_project_stats_cache

        project = create_project({"name": "指数聚合", "region": "大理"})
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        invalidate_project_stats_cache()
        with tempfile.TemporaryDirectory() as temp_dir:
            os.environ["PROJECT_STORAGE_ROOT"] = temp_dir
            try:
                pid = project["id"]
                features = [
                    {
                        "type": "Feature",
                        "properties": {"FID_1": 701, "HFZLQK": "已治理"},
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[[100.0, 25.0], [100.01, 25.0], [100.0, 25.01], [100.0, 25.0]]],
                        },
                    }
                ]
                mine_dir = os.path.join(temp_dir, "projects", str(pid), "mines", "1")
                os.makedirs(mine_dir)
                with open(os.path.join(mine_dir, "mines.geojson"), "w", encoding="utf-8") as stream:
                    json.dump({"type": "FeatureCollection", "features": features}, stream)
                db.session.add(
                    ProjectSpatialResource(
                        project_id=pid,
                        resource_type="mine_vector",
                        version=1,
                        status="active",
                        source_path=f"projects/{pid}/mines/1/mines.geojson",
                        normalized_path=f"projects/{pid}/mines/1/mines.geojson",
                        source_format="geojson",
                        bounds_json=json.dumps([100.0, 25.0, 100.01, 25.01]),
                    )
                )
                db.session.add(ProjectMineBinding(project_id=pid, mine_fid=701, sort_order=0))
                db.session.commit()

                indices_dir = os.path.join(temp_dir, "projects", str(pid), "outputs", "indices")
                os.makedirs(indices_dir)

                def write_indices(mean, trend):
                    with open(os.path.join(indices_dir, "701.json"), "w", encoding="utf-8") as stream:
                        json.dump(
                            {
                                "ndvi": {
                                    "available": True,
                                    "mean": mean,
                                    "mk_trend": trend,
                                    "data": [{"year": 2023, "value": mean - 0.1}, {"year": 2024, "value": mean}],
                                }
                            },
                            stream,
                        )

                write_indices(0.42, "upward")
                first = get_project_stats(pid)
                self.assertEqual(first["ndviStats"]["available_mine_count"], 1)
                self.assertAlmostEqual(first["ndviStats"]["mean"], 0.42, places=4)
                self.assertEqual(first["ndviStats"]["mk_trend_counter"]["upward"], 1)
                self.assertEqual(first["ndviStats"]["yearly"][0]["year"], 2023)

                # TTL 内重复读取命中缓存：磁盘改值不生效，失效后恢复
                write_indices(0.9, "downward")
                cached = get_project_stats(pid)
                self.assertAlmostEqual(cached["ndviStats"]["mean"], 0.42, places=4)
                invalidate_project_stats_cache(pid)
                fresh = get_project_stats(pid)
                self.assertAlmostEqual(fresh["ndviStats"]["mean"], 0.9, places=4)
                self.assertEqual(fresh["ndviStats"]["mk_trend_counter"]["downward"], 1)
            finally:
                invalidate_project_stats_cache()
                if previous_root is None:
                    os.environ.pop("PROJECT_STORAGE_ROOT", None)
                else:
                    os.environ["PROJECT_STORAGE_ROOT"] = previous_root


if __name__ == "__main__":
    unittest.main()


class TestAggregateLandTypeList(unittest.TestCase):
    """M3 塑形收口：地类归类聚合自 BFF dashboardStats 下沉（组合串拆分/同组合
    去重/未知桶/排序契约），BFF 回归纯转发。"""

    def _agg(self, items):
        from applications.project_hub.project_map import aggregate_land_type_list

        return aggregate_land_type_list(items)

    def test_splits_combinations_and_dedupes_within(self):
        rows = self._agg([{"name": "林地,草地", "value": 3}, {"name": "林地，林地", "value": 1}])
        self.assertEqual(rows, [{"name": "林地", "value": 4}, {"name": "草地", "value": 3}])

    def test_unknown_bucket_merges_and_sinks_to_tail(self):
        rows = self._agg([
            {"name": "未标注", "value": 2},
            {"name": "水体", "value": 5},
            {"name": "暂无", "value": 1},
            {"name": "", "value": 4},
        ])
        self.assertEqual(rows, [{"name": "水体", "value": 5}, {"name": "未知", "value": 7}])

    def test_sorts_by_value_desc_then_name_asc(self):
        rows = self._agg([{"name": "草地", "value": 2}, {"name": "水体", "value": 2}, {"name": "林地", "value": 9}])
        self.assertEqual([r["name"] for r in rows], ["林地", "水体", "草地"])

    def test_skips_non_positive_and_invalid_values(self):
        rows = self._agg([{"name": "草地", "value": 0}, {"name": "水体", "value": -3},
                          {"name": "林地", "value": "abc"}, {"name": "裸地", "value": "7"}])
        self.assertEqual(rows, [{"name": "裸地", "value": 7}])

    def test_handles_empty_and_non_list(self):
        self.assertEqual(self._agg([]), [])
        self.assertEqual(self._agg(None), [])

    def test_integer_values_stay_int_in_output(self):
        rows = self._agg([{"name": "草地", "value": 3}])
        self.assertIs(rows[0]["value"], int(rows[0]["value"]))


class TestBasemapTileProbe(unittest.TestCase):
    """激活底图瓦片巡检探针：限额早停与正常/缺失判定（挂概览热路径）。"""

    def setUp(self):
        from applications.project_hub.project_map import _has_available_basemap_tiles

        self._probe = _has_available_basemap_tiles
        self._previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        self._temp = tempfile.TemporaryDirectory()
        os.environ["PROJECT_STORAGE_ROOT"] = self._temp.name
        self._resource = types.SimpleNamespace(tile_path="projects/1/tiles/1")

    def tearDown(self):
        if self._previous_root is None:
            os.environ.pop("PROJECT_STORAGE_ROOT", None)
        else:
            os.environ["PROJECT_STORAGE_ROOT"] = self._previous_root
        self._temp.cleanup()

    def _make_tile_dir(self):
        tile_dir = Path(self._temp.name, "projects", "1", "tiles", "1")
        tile_dir.mkdir(parents=True, exist_ok=True)
        (tile_dir / ".active").write_text("1", encoding="ascii")
        return tile_dir

    def test_probe_true_when_png_present(self):
        tile_dir = self._make_tile_dir()
        (tile_dir / "8" / "0").mkdir(parents=True)
        (tile_dir / "8" / "0" / "0.png").write_bytes(b"png")

        self.assertTrue(self._probe(self._resource))

    def test_probe_false_when_tiles_missing(self):
        self._make_tile_dir()

        self.assertFalse(self._probe(self._resource))
        self.assertFalse(self._probe(types.SimpleNamespace(tile_path=None)))
        self.assertFalse(self._probe(None))

    def test_scan_stops_at_entry_budget_without_unbounded_walk(self):
        """目录在但 PNG 全缺时不得无界遍历整棵树——超限额即判缺失。"""
        from applications.project_hub.project_map import (
            _TILE_SCAN_MAX_ENTRIES,
            _scan_tile_dir_for_png,
        )

        tile_dir = self._make_tile_dir()
        # 造超过限额的非 PNG 条目；若实现退化为无界 rglob，大目录会拖挂热路径
        bulk = tile_dir / "bulk"
        bulk.mkdir()
        for index in range(_TILE_SCAN_MAX_ENTRIES + 50):
            (bulk / f"f{index}.txt").write_bytes(b"x")

        self.assertFalse(_scan_tile_dir_for_png(tile_dir))
