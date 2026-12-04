# -*- coding: utf-8 -*-
"""M1 主控台看板：跨项目统计聚合 + 项目列表卡片增强字段的契约测试。

覆盖：空库概览、项目计数分组、图斑要素数（同年多任务去重）、最近推理进度、
地类面积占比（球面面积聚合）、新增修复面积与疑似异常矿山（变化矩阵净转移口径）、
归档项目不入统计、鉴权。
"""
import json
import math
import os
import sys
import unittest
import uuid
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications import create_app
from applications.extensions import db
from applications.models.classification_result import ClassificationResult
from applications.models.inference_job import InferenceJob
from applications.models.project import Project, ProjectMineBinding
from applications.api import stats as stats_module
from applications.api.stats import _change_metrics, _spherical_ring_area_m2
from applications.project_hub import derived_cache


def _write_tif(path: Path, width=4, height=4, pixel_deg=0.0001):
    import numpy as np
    import rasterio

    path.parent.mkdir(parents=True, exist_ok=True)
    profile = {
        "driver": "GTiff",
        "height": height,
        "width": width,
        "count": 1,
        "dtype": "uint8",
        "crs": "EPSG:4326",
        "transform": rasterio.transform.from_origin(100.0, 26.0, pixel_deg, pixel_deg),
    }
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(np.zeros((1, height, width), dtype=np.uint8))


class StatsOverviewBase(unittest.TestCase):
    def setUp(self):
        self.previous_storage_root = os.environ.get("PROJECT_STORAGE_ROOT")
        import tempfile

        self.temp_dir = tempfile.TemporaryDirectory(prefix="stats-overview-")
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
        self.login_as_admin()

    def _restore_storage_root(self):
        if self.previous_storage_root is None:
            os.environ.pop("PROJECT_STORAGE_ROOT", None)
        else:
            os.environ["PROJECT_STORAGE_ROOT"] = self.previous_storage_root

    def login_as_admin(self, password="Secret123!"):
        os.environ["ADMIN_USERNAME"] = "admin"
        os.environ["ADMIN_PASSWORD"] = password
        self.app.config["ADMIN_USERNAME"] = "admin"
        self.app.config["ADMIN_PASSWORD"] = password
        from applications.auth.service import sync_admin_from_env

        sync_admin_from_env()
        response = self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": password},
        )
        self.assertEqual(response.status_code, 200)

    def _create_project(self, name, status="active"):
        project = Project(
            name=name, region="昆明", status=status,
            monitor_start_year=2024, monitor_end_year=2025,
        )
        db.session.add(project)
        db.session.flush()
        return project

    def _make_result(self, project_id, fid, year, features, job_suffix="a"):
        collection = {"type": "FeatureCollection", "features": features}
        result = ClassificationResult(
            project_id=project_id, mine_fid=fid, year=year,
            inference_job_id=str(uuid.uuid4())[:36] + job_suffix,
            model_id="mmseg:test", mine_resource_id=1,
            current_feature_collection_json=json.dumps(collection),
            current_revision_no=0,
            vector_status="ready",
            feature_count=len(features),
        )
        db.session.add(result)
        return result


def _feature(class_code, ring):
    return {
        "type": "Feature",
        "properties": {"class_code": class_code},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }


# 约 0.01°×0.01° 的正方形（昆明纬度约 26°，面积 ~1.0 km² 量级）
_SQUARE = [
    [100.0, 26.0], [100.01, 26.0], [100.01, 26.01], [100.0, 26.01], [100.0, 26.0],
]


class TestSphericalArea(unittest.TestCase):
    def test_known_square_area_magnitude(self):
        area = _spherical_ring_area_m2([_SQUARE])
        # 0.01° 纬向 ~1113m，经向在 26° 纬度 ~1000m → ~1.1e6 m²；取量级校验
        self.assertGreater(area, 0.9e6)
        self.assertLess(area, 1.3e6)
        # 退化输入安全
        self.assertEqual(_spherical_ring_area_m2([[]]), 0.0)
        self.assertEqual(_spherical_ring_area_m2([]), 0.0)

    def test_overview_matches_vector_stats_for_holes_and_multipolygons(self):
        from applications.project_hub.classification_stats import compute_vector_class_areas

        hole1 = [[100.001, 26.001], [100.003, 26.001], [100.003, 26.003], [100.001, 26.003], [100.001, 26.001]]
        hole2 = [[100.006, 26.006], [100.008, 26.006], [100.008, 26.008], [100.006, 26.008], [100.006, 26.006]]
        other = [[100.02, 26.0], [100.03, 26.0], [100.03, 26.01], [100.02, 26.01], [100.02, 26.0]]
        cases = [
            {"type": "Polygon", "coordinates": [_SQUARE]},
            {"type": "Polygon", "coordinates": [_SQUARE, hole1]},
            {"type": "Polygon", "coordinates": [_SQUARE, hole1, hole2]},
            {"type": "MultiPolygon", "coordinates": [[_SQUARE], [other]]},
            {"type": "MultiPolygon", "coordinates": [[_SQUARE, hole1, hole2], [other]]},
        ]
        def rectangle(x0, y0, x1, y1):
            return 6371008.8 ** 2 * abs(math.radians(x1 - x0) * (math.sin(math.radians(y1)) - math.sin(math.radians(y0))))

        outer = rectangle(100.0, 26.0, 100.01, 26.01)
        first_hole = rectangle(100.001, 26.001, 100.003, 26.003)
        second_hole = rectangle(100.006, 26.006, 100.008, 26.008)
        second_polygon = rectangle(100.02, 26.0, 100.03, 26.01)
        expected_areas = [outer, outer - first_hole, outer - first_hole - second_hole,
                          outer + second_polygon, outer - first_hole - second_hole + second_polygon]
        for geometry, expected in zip(cases, expected_areas):
            with self.subTest(geometry=geometry):
                fc = {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"class_code": 1}, "geometry": geometry}]}
                detailed = compute_vector_class_areas(fc)["forest"]
                overview = stats_module._feature_collection_class_areas(json.dumps(fc))["forest"]
                self.assertAlmostEqual(overview, detailed, places=6)
                self.assertAlmostEqual(overview, expected, delta=0.001)


class TestStatsOverview(StatsOverviewBase):
    def test_empty_database_overview(self):
        body = self.client.get("/api/stats/overview").get_json()
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertEqual(data["project_total"], 0)
        self.assertEqual(data["feature_total"], 0)
        self.assertEqual(data["class_area"]["percent"]["grassland"], 0.0)
        self.assertEqual(data["restored_area_m2"], 0.0)
        self.assertEqual(data["suspect_mine_count"], 0)

    def test_project_counts_and_feature_dedup(self):
        project = self._create_project("统计项目A", status="active")
        self._create_project("草稿项目B", status="draft")
        self._create_project("归档项目C", status="archived")
        db.session.add(ProjectMineBinding(project_id=project.id, mine_fid=1))
        # 同年同 fid 两条成果（同年多任务）：只计最新一条（id 更大）的 5 个要素
        older = self._make_result(project.id, 1, 2024, [_feature(0, _SQUARE)] * 2, job_suffix="old")
        db.session.flush()
        newer = self._make_result(project.id, 1, 2024, [_feature(1, _SQUARE)] * 5, job_suffix="new")
        db.session.flush()
        # 旧记录在先创建 → id 更小；让 older.id < newer.id 成立
        self.assertLess(older.id, newer.id)
        db.session.commit()

        body = self.client.get("/api/stats/overview").get_json()["data"]
        self.assertEqual(body["project_counts"], {"draft": 1, "active": 1, "completed": 0, "archived": 1})
        self.assertEqual(body["project_total"], 3)
        # 归档项目不入活跃统计
        self.assertEqual(body["mine_total"], 1)
        self.assertEqual(body["feature_total"], 5)

    def test_class_area_percent_aggregates_by_class_code(self):
        project = self._create_project("地类占比项目")
        features = [_feature(0, _SQUARE), _feature(1, _SQUARE)]  # 草地/林地各 1 个等大面积
        self._make_result(project.id, 1, 2024, features)
        db.session.commit()

        data = self.client.get("/api/stats/overview").get_json()["data"]
        percent = data["class_area"]["percent"]
        self.assertAlmostEqual(percent["grassland"], 50.0, places=1)
        self.assertAlmostEqual(percent["forest"], 50.0, places=1)
        self.assertEqual(percent["water"], 0.0)
        self.assertGreater(data["class_area"]["total_area_m2"], 1.8e6)

    def test_restored_area_and_suspect_mines_from_change_matrix(self):
        project = self._create_project("变化项目")
        db.session.add(ProjectMineBinding(project_id=project.id, mine_fid=77))
        db.session.commit()

        fid_dir = self.storage_root / "projects" / str(project.id) / "outputs" / "inference" / "77"
        fid_dir.mkdir(parents=True)
        _write_tif(fid_dir / "77+2024_label.tif", width=4, height=4, pixel_deg=0.0001)
        # 变化矩阵：草地 90 像素→裸地（异常矿山：90/100=90%≥10%）；林地 10→草地（修复 10）
        (fid_dir / "change_matrix_pixels.csv").write_text(
            "class,grassland,forest,building,road,bareground,water\n"
            "grassland,10,0,0,0,90,0\n"
            "forest,10,0,0,0,0,0\n"
            "building,0,0,0,0,0,0\n"
            "road,0,0,0,0,0,0\n"
            "bareground,0,0,0,0,0,0\n"
            "water,0,0,0,0,0,0\n",
            encoding="utf-8",
        )

        data = self.client.get("/api/stats/overview").get_json()["data"]
        self.assertEqual(data["suspect_mine_count"], 1)
        # 净修复 = (0+10 获得) - (90 草地流失) = -80 像素 → 负贡献钳为 0（该矿山净损毁不计入修复面积）
        self.assertEqual(data["restored_area_m2"], 0.0)

    def test_metrics_unit_without_files(self):
        empty_root = self.storage_root / "projects" / "999" / "outputs" / "inference"
        metrics = _change_metrics(empty_root.parent)
        self.assertEqual(metrics, {"restored_area_m2": 0.0, "suspect_mine_count": 0, "suspect_fids": []})

    def test_requires_login(self):
        fresh = self.app.test_client()
        response = fresh.get("/api/stats/overview")
        self.assertEqual(response.status_code, 401)


class TestAreaMemo(StatsOverviewBase):
    """逐成果地类面积的记忆（2026-11-24）：概览此前每次缓存过期都把全库矢量 JSON 从头解析一遍
    （约 9 秒）。成果没变就不再重算；面积函数不变，结果与逐条现算一致。"""

    def _memo_path(self, project_id):
        return self.storage_root / "projects" / str(project_id) / "outputs" / "stats" / stats_module._AREA_CACHE_FILE

    def _build(self):
        return stats_module.build_stats_overview(storage_root=self.storage_root, use_area_memo=True)

    def _count_recomputations(self):
        return mock.patch.object(
            stats_module, "_feature_collection_class_areas", wraps=stats_module._feature_collection_class_areas
        )

    def test_old_outer_ring_cache_is_recomputed_for_auto_and_revision(self):
        hole = [[100.002, 26.002], [100.008, 26.002], [100.008, 26.008], [100.002, 26.008], [100.002, 26.002]]
        project = self._create_project("带孔缓存")
        feature = _feature(1, _SQUARE)
        feature["geometry"]["coordinates"].append(hole)
        result = self._make_result(project.id, 1, 2024, [feature])
        db.session.commit()
        path = self._memo_path(project.id)
        path.parent.mkdir(parents=True)
        old_entry = {"signature": derived_cache.result_signature(result), "area_m2": {"forest": 9999999.0}}
        derived_cache.save_cache(path, {str(result.id): old_entry})
        with self._count_recomputations() as compute:
            auto = self._build()["class_area"]
            self.assertEqual(compute.call_count, 1, "旧外环缓存必须自动失效")
        from applications.project_hub.classification_stats import compute_vector_class_areas
        expected = compute_vector_class_areas(result.current_feature_collection_json)["forest"]
        self.assertAlmostEqual(auto["total_area_m2"], round(expected, 1))
        feature["properties"]["class_code"] = 2
        result.current_feature_collection_json = json.dumps({"type": "FeatureCollection", "features": [feature]})
        result.current_revision_no = 1
        db.session.commit()
        revised = self._build()["class_area"]
        self.assertAlmostEqual(revised["total_area_m2"], auto["total_area_m2"])
        self.assertEqual(revised["percent"]["forest"], 0.0)
        self.assertEqual(revised["percent"]["building"], 100.0)

    def test_unchanged_results_are_reused_and_only_changed_ones_are_recomputed(self):
        project = self._create_project("面积记忆项目")
        first = self._make_result(project.id, 1, 2024, [_feature(0, _SQUARE)])
        second = self._make_result(project.id, 2, 2024, [_feature(1, _SQUARE)] * 2)
        db.session.commit()

        with self._count_recomputations() as compute:
            cold = self._build()
            self.assertEqual(compute.call_count, 2, "首次没有记忆：两条成果都要算")
            warm = self._build()
            self.assertEqual(compute.call_count, 2, "成果没变：不得再取矢量 JSON 重算")
        self.assertEqual(warm, cold)

        # 第二条成果保存成新修订（图斑数变了）：只重算它，第一条继续用记忆
        second.current_feature_collection_json = json.dumps(
            {"type": "FeatureCollection", "features": [_feature(1, _SQUARE)] * 4}
        )
        second.current_revision_no = 1
        second.feature_count = 4
        db.session.commit()
        db.session.expire_all()
        with self._count_recomputations() as compute:
            refreshed = self._build()
            self.assertEqual(compute.call_count, 1, "只有变过的成果重算")
        self.assertEqual(refreshed["feature_total"], 5)
        self.assertAlmostEqual(refreshed["class_area"]["percent"]["forest"], 80.0, places=2)
        saved = json.loads(self._memo_path(project.id).read_text(encoding="utf-8"))
        self.assertEqual(saved["version"], derived_cache.CACHE_VERSION)
        self.assertEqual(sorted(saved["entries"]), [str(first.id), str(second.id)])
        self.assertEqual(saved["entries"][str(second.id)]["signature"].split("|")[:3], ["1", "4", "ready"])

    def test_signature_follows_every_production_write_path(self):
        project = self._create_project("签名项目")
        result = self._make_result(project.id, 3, 2024, [_feature(0, _SQUARE)])
        db.session.commit()

        def signature():
            # 每一步都重新取行并立刻算成字符串：expire 之后旧对象会按库里的最新状态刷新，不能拿它做"改前"的值
            db.session.expire_all()
            return derived_cache.result_signature(ClassificationResult.query.get(result.id))

        before = signature()
        # 发布：图斑数与状态变（ORM 赋值，行更新时间随之刷新）
        ClassificationResult.query.get(result.id).feature_count = 9
        db.session.commit()
        published = signature()
        self.assertNotEqual(published, before)
        # 保存修订：修订号变（CAS 批量更新，不依赖行更新时间）
        ClassificationResult.query.filter_by(id=result.id).update(
            {"current_revision_no": 2, "feature_count": 9}, synchronize_session=False
        )
        db.session.commit()
        revised = signature()
        self.assertNotEqual(revised, published)
        # 标记失败：矢量状态变（同样不依赖行更新时间）
        ClassificationResult.query.filter_by(id=result.id).update(
            {"vector_status": "vector_failed"}, synchronize_session=False
        )
        db.session.commit()
        failed = signature()
        self.assertNotEqual(failed, revised)

    def test_memo_result_equals_full_recomputation(self):
        project = self._create_project("一致性项目")
        other = self._create_project("一致性项目二")
        self._make_result(project.id, 1, 2024, [_feature(0, _SQUARE), _feature(2, _SQUARE)])
        self._make_result(project.id, 2, 2025, [_feature(0, _SQUARE)] * 3)
        self._make_result(other.id, 7, 2024, [_feature(5, _SQUARE), _feature(9, _SQUARE)])   # 9 是不认识的类别码
        db.session.commit()

        full = stats_module.build_stats_overview(storage_root=self.storage_root)["class_area"]
        self._build()
        from_memo = self._build()["class_area"]
        self.assertEqual(from_memo, full)

    def test_memo_keeps_only_results_that_are_still_effective(self):
        project = self._create_project("记忆清理项目")
        older = self._make_result(project.id, 1, 2024, [_feature(0, _SQUARE)])
        db.session.flush()
        self._build()
        self.assertEqual(list(json.loads(self._memo_path(project.id).read_text(encoding="utf-8"))["entries"]), [str(older.id)])
        # 同年同矿的新成果取代旧成果：旧成果的记忆条目随之清掉，文件不随历史增长
        newer = self._make_result(project.id, 1, 2024, [_feature(0, _SQUARE), _feature(1, _SQUARE)])
        db.session.commit()
        self._build()
        self.assertEqual(list(json.loads(self._memo_path(project.id).read_text(encoding="utf-8"))["entries"]), [str(newer.id)])

    def test_unreadable_or_foreign_memo_is_ignored_and_rewritten(self):
        project = self._create_project("坏记忆项目")
        self._make_result(project.id, 1, 2024, [_feature(0, _SQUARE)])
        db.session.commit()
        reference = stats_module.build_stats_overview(storage_root=self.storage_root)["class_area"]
        path = self._memo_path(project.id)
        path.parent.mkdir(parents=True)
        for content in ("not json", json.dumps({"version": 0, "entries": {"1": "x"}}), json.dumps([1, 2])):
            path.write_text(content, encoding="utf-8")
            with self._count_recomputations() as compute:
                self.assertEqual(self._build()["class_area"], reference)
            self.assertEqual(compute.call_count, 1, "读不懂的记忆当空，照常现算")
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["version"], derived_cache.CACHE_VERSION)

    def test_memo_write_failure_does_not_break_the_overview(self):
        project = self._create_project("记忆不可写项目")
        self._make_result(project.id, 1, 2024, [_feature(0, _SQUARE)])
        db.session.commit()
        reference = stats_module.build_stats_overview(storage_root=self.storage_root)["class_area"]
        # 让记忆目录的位置被一个文件占住：mkdir 失败属于 OSError，只记告警
        blocker = self.storage_root / "projects" / str(project.id) / "outputs" / "stats"
        blocker.parent.mkdir(parents=True)
        blocker.write_text("占位", encoding="utf-8")
        with self.assertLogs(derived_cache.LOGGER, level="WARNING") as logs:
            self.assertEqual(self._build()["class_area"], reference)
        self.assertTrue(any("派生缓存写入失败" in line for line in logs.output))


class TestChangeMetricsParallelScan(unittest.TestCase):
    def test_parallel_scan_matches_sequential_reference(self):
        import tempfile

        with tempfile.TemporaryDirectory(prefix="stats-scan-") as temp:
            root = Path(temp)
            inference_root = root / "outputs" / "inference"
            # 10：疑似异常（草→裸 90/100，流失 90）；20：净修复（裸→草 150）；30：没有变化矩阵；另有杂散文件
            for fid, rows in (
                ("10", "class,grassland,forest,building,road,bareground,water\ngrassland,10,0,0,0,90,0\nforest,0,0,0,0,0,0\n"),
                ("20", "class,grassland,forest,building,road,bareground,water\nbareground,150,0,0,0,0,0\nforest,0,5,0,0,0,0\n"),
                ("30", None),
            ):
                fid_dir = inference_root / fid
                fid_dir.mkdir(parents=True)
                if rows:
                    _write_tif(fid_dir / f"{fid}+2024_label.tif")
                    (fid_dir / "change_matrix_pixels.csv").write_text(rows, encoding="utf-8")
            (inference_root / "notes.txt").write_text("杂散文件", encoding="utf-8")

            def sequential():
                restoration_m2 = 0.0
                suspect = []
                for name in sorted(item.name for item in inference_root.iterdir()):
                    item = stats_module._scan_change_dir(inference_root / name)
                    if item is None:
                        continue
                    gained, lost, to_disturbance, total_valid, pixel_area = item
                    if pixel_area:
                        restoration_m2 += (gained - lost) * pixel_area
                    if total_valid > 0 and to_disturbance / total_valid >= stats_module.SUSPECT_LOSS_RATIO:
                        suspect.append(name)
                return {
                    "restored_area_m2": round(max(restoration_m2, 0.0), 1),
                    "suspect_mine_count": len(suspect),
                    "suspect_fids": sorted(suspect, key=str),
                }

            result = _change_metrics(root)
            self.assertEqual(result, sequential())
            self.assertEqual(result["suspect_fids"], ["10"])
            self.assertGreater(result["restored_area_m2"], 0.0)


class TestProjectListEnhancements(StatsOverviewBase):
    def test_list_returns_feature_count_and_latest_inference(self):
        project = self._create_project("列表增强项目")
        db.session.add(ProjectMineBinding(project_id=project.id, mine_fid=5))
        self._make_result(project.id, 5, 2024, [_feature(0, _SQUARE)] * 3)
        job = InferenceJob(
            id=str(uuid.uuid4()), project_id=project.id, status="succeeded_with_fallback",
            requested_device="auto",
            request_payload_json="{}",
            create_time=datetime(2026, 9, 22, 12, 0, 0),
        )
        db.session.add(job)
        db.session.commit()

        body = self.client.get("/api/projects").get_json()
        item = next(i for i in body["data"]["items"] if i["id"] == project.id)
        self.assertEqual(item["feature_count"], 3)
        self.assertEqual(item["latest_inference"]["status"], "succeeded_with_fallback")
        # A-1 时间口径：列表 DTO 的时间显式带 UTC 标记（gui-audit #1）
        self.assertEqual(item["latest_inference"]["create_time"], "2026-09-22T12:00:00Z")

    def test_list_project_without_results_has_zero_defaults(self):
        project = self._create_project("无成果项目")
        db.session.commit()
        body = self.client.get("/api/projects").get_json()
        item = next(i for i in body["data"]["items"] if i["id"] == project.id)
        self.assertEqual(item["feature_count"], 0)
        self.assertIsNone(item["latest_inference"])


class TestOverviewQueryShape(unittest.TestCase):
    """源码形状守护（沿 classificationEditorLifecycle 惯例）：看板去重查询
    必须保持 load_only 轻量列——整行加载会连带 MEDIUMTEXT 的
    current_feature_collection_json（单成果矢量 64KB+），去重后大部分行被
    丢弃仍白拉全量矢量，属热路径无界加载（2026-10-24 审查 P2-5）。"""

    def test_latest_results_dedup_uses_load_only(self):
        source = (Path(__file__).parent / "applications" / "api" / "stats.py").read_text(encoding="utf-8")
        start = source.index("def _latest_results_per_fid_year")
        body = source[start:source.index("def _class_area_share", start)]
        self.assertIn("load_only(", body, "去重查询必须 load_only 轻量列")
        self.assertIn("ClassificationResult.vector_status", body)
        self.assertIn("ClassificationResult.feature_count", body)
        options_span = body[body.index("load_only("):body.index(".order_by")]
        self.assertNotIn(
            "current_feature_collection_json", options_span,
            "load_only 不得包含 MEDIUMTEXT 重列",
        )

        share = source[source.index("def _class_area_share"):source.index("def _read_change_matrix_pixels")]
        # 矢量 JSON 只对去重后 id 按需加载
        self.assertIn(".in_(", share)
        self.assertIn("current_feature_collection_json", share)


if __name__ == "__main__":
    unittest.main()
