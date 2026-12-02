# -*- coding: utf-8 -*-
"""M3 图斑溯源聚合契约测试：历年条目/同年多任务去重/占比序列/修订时间线/
部分数据缺失降级/fid 归属/鉴权。"""
import json
import os
import sys
import unittest
import uuid
from datetime import datetime
from pathlib import Path

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications import create_app
from applications.extensions import db
from applications.models.classification_result import (
    ClassificationEditAudit,
    ClassificationResult,
)
from applications.models.project import Project, ProjectMineBinding
from test_project_api import TestProjectAPI


def _feature(class_code):
    return {
        "type": "Feature",
        "properties": {"class_code": class_code},
        "geometry": {"type": "Polygon", "coordinates": [[[100.0, 26.0], [100.01, 26.0], [100.01, 26.01], [100.0, 26.01], [100.0, 26.0]]]},
    }


class TraceabilityBase(TestProjectAPI):
    # 本文件只跑溯源用例：屏蔽继承来的父类用例（其 setUp 已被改写）
    def test_project_workflow_crud_binding_dataset_timeline_and_status(self):
        self.skipTest("parent-case not applicable under traceability fixture")
    def setUp(self):
        super().setUp()
        self.login_as_admin()
        self.project_id = self._create_project("溯源项目")
        db.session.add(ProjectMineBinding(project_id=self.project_id, mine_fid=713))
        db.session.commit()
        self.inference_root = self.storage_root / "projects" / str(self.project_id) / "outputs" / "inference" / "713"

    def _make_result(self, year, feature_count=3, job_suffix="a", revision_no=1):
        collection = {"type": "FeatureCollection", "features": [_feature(0)] * feature_count}
        result = ClassificationResult(
            project_id=self.project_id, mine_fid=713, year=year,
            inference_job_id=str(uuid.uuid4())[:35] + job_suffix,
            model_id="mmseg:test", mine_resource_id=1,
            current_feature_collection_json=json.dumps(collection),
            current_revision_no=revision_no, vector_status="ready",
            feature_count=feature_count,
            create_time=datetime(2026, 9, 1, 10, 0, 0),
        )
        db.session.add(result)
        db.session.flush()
        return result

    def _write_ratio(self, years, series):
        self.inference_root.mkdir(parents=True, exist_ok=True)
        (self.inference_root / "class_ratio_percent.json").write_text(
            json.dumps({
                "fid": "713", "class_names": ["grassland", "forest", "building", "road", "bareground", "water"],
                "years": years, "totals": [100] * len(years), "series_percent": series,
            }),
            encoding="utf-8",
        )

    def _get(self, fid=713):
        return self.client.get(f"/api/projects/{self.project_id}/mines/{fid}/traceability")


class TestMineTraceability(TraceabilityBase):
    def test_aggregates_years_with_ratio_and_image_urls(self):
        # 修订号 0 = 未人工修订 → 占比取自动版本自己的矢量统计（这里五个面全是草地 → 100%），
        # 不是掩膜占比文件里的 30%——那份占比把瓦片补边上的预测也算了进去（2026-12-02）
        self._make_result(2023, feature_count=2, revision_no=0)
        self._make_result(2024, feature_count=5, revision_no=0)
        self._write_ratio([2023, 2024], {"grassland": [50.0, 30.0], "water": [50.0, 70.0]})
        db.session.commit()

        body = self._get().get_json()
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertEqual([y["year"] for y in data["years"]], [2023, 2024])
        y2024 = data["years"][1]
        self.assertEqual(y2024["feature_count"], 5)
        self.assertIn(f"/api/projects/{self.project_id}/outputs/inference/713/713+2024.png", y2024["result_image_url"])
        self.assertEqual(y2024["class_ratio_percent"]["grassland"], 100.0)
        self.assertEqual(y2024["class_ratio_percent"]["water"], 0.0)
        self.assertEqual(y2024["class_ratio_area_source"], "vector_auto")
        # 多年序列的每一年都与逐年条目同值
        self.assertEqual(data["ratio_series"]["years"], [2023, 2024])
        self.assertEqual(data["ratio_series"]["series_percent"]["grassland"], [100.0, 100.0])
        self.assertEqual(data["ratio_series"]["series_percent"]["water"], [0.0, 0.0])
        self.assertEqual(data["ratio_series"]["area_source"], "vector_auto")
        # 文件缺失的维度降级为 None 而非报错
        self.assertIsNone(data["change_matrix"])
        self.assertIsNone(data["indices"])

    def test_vector_failed_year_falls_back_to_mask_ratio(self):
        # 矢量化失败的年份没有矢量统计：退回掩膜占比序列，并如实标注口径
        failed = self._make_result(2023, feature_count=0, revision_no=0)
        failed.vector_status = "vector_failed"
        failed.current_feature_collection_json = None
        self._write_ratio([2023], {"grassland": [30.0], "water": [70.0]})
        db.session.commit()

        data = self._get().get_json()["data"]
        self.assertEqual(data["years"][0]["class_ratio_percent"]["grassland"], 30.0)
        self.assertEqual(data["years"][0]["class_ratio_area_source"], "inference_mask")
        self.assertEqual(data["ratio_series"]["area_source"], "inference_mask")

    def test_baseline_year_preserves_same_ratio_precision_as_series(self):
        # 四个等大的面：三个草地、一个水体 → 水体 25%
        collection = {"type": "FeatureCollection", "features": [_feature(0)] * 3 + [_feature(5)]}
        result = ClassificationResult(
            project_id=self.project_id, mine_fid=713, year=2025,
            inference_job_id=str(uuid.uuid4())[:35] + "a", model_id="mmseg:test", mine_resource_id=1,
            current_feature_collection_json=json.dumps(collection),
            current_revision_no=0, vector_status="ready", feature_count=4,
            create_time=datetime(2026, 9, 1, 10, 0, 0),
        )
        db.session.add(result)
        # 掩膜占比文件里写的是另一个数（9.95%）：未修订年份不再采信它
        self._write_ratio([2025], {"water": [9.951237752205365]})
        db.session.commit()

        data = self._get().get_json()["data"]
        annual = data["years"][0]["class_ratio_percent"]["water"]
        series = data["ratio_series"]["series_percent"]["water"][0]
        self.assertEqual(series, 25.0)
        self.assertEqual(annual, series)

    def test_same_year_multi_job_takes_latest_result(self):
        older = self._make_result(2024, feature_count=1, job_suffix="o")
        db.session.flush()
        newer = self._make_result(2024, feature_count=9, job_suffix="n")
        db.session.commit()
        self.assertLess(older.id, newer.id)

        data = self._get().get_json()["data"]
        self.assertEqual(len(data["years"]), 1)
        self.assertEqual(data["years"][0]["feature_count"], 9)
        self.assertEqual(data["years"][0]["result_id"], newer.id)

    def test_revision_timeline_from_audit_table(self):
        result = self._make_result(2024)
        db.session.add(ClassificationEditAudit(
            result_id=result.id, base_revision_no=0, revision_no=1,
            actor="admin", action="manual_save", request_source="geoview_editor",
            details_json='{"feature_count": 3}',
        ))
        db.session.commit()
        data = self._get().get_json()["data"]
        revisions = data["years"][0]["revisions"]
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]["action"], "manual_save")
        self.assertEqual(revisions[0]["actor"], "admin")

    def test_original_imagery_section_reuses_existing_aggregate(self):
        self._make_result(2024)
        db.session.commit()
        data = self._get().get_json()["data"]
        self.assertIn("original_imagery", data)
        self.assertEqual(data["original_imagery"]["fid"], 713)

    def test_fid_must_belong_to_project(self):
        response = self._get(fid=8888)
        self.assertEqual(response.status_code, 404)

    def test_requires_login(self):
        self._make_result(2024)
        db.session.commit()
        fresh = self.app.test_client()
        response = fresh.get(f"/api/projects/{self.project_id}/mines/713/traceability")
        self.assertEqual(response.status_code, 401)

    def test_empty_mine_returns_empty_years(self):
        data = self._get().get_json()["data"]
        self.assertEqual(data["years"], [])
        self.assertIsNone(data["ratio_series"])


if __name__ == "__main__":
    unittest.main()
