# -*- coding: utf-8 -*-
"""项目内光谱指数：历史 Excel 导入、来源与周期口径、随配置快照携带（2026-12-02 负责人决定 1–7）。

覆盖：
- Excel 解析与字段校验（编号列、统计期列、非法值、越界、重复行、识别不出指数类型）；
- 预览不写文件；dry-run 与正式导入同一套差异统计；重复导入幂等；
- 写入规则：导入不覆盖系统计算值；同周期不同的导入值不勾选覆盖就保留原值；
- 系统计算（upsert_project_index_results）不覆盖导入点，条目来源标成 mixed；
- 读出口径：旧文件补齐来源与周期；没有指数文件的矿山返回「暂无真实数据」说明；
- 配置快照带上指数序列与来源表，导入到别的项目后曲线还在。
"""

import base64
import hashlib
import io
import json
from pathlib import Path

from openpyxl import Workbook

from test_project_api import TestProjectAPI


def build_workbook(rows, headers, sheet="NDVI_2year"):
    """rows 不含表头；headers 第一列是矿山编号列。"""
    workbook = Workbook()
    sheet_ = workbook.active
    sheet_.title = sheet
    sheet_.append(headers)
    for row in rows:
        sheet_.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def upload_payload(content, filename="NDVI_2year.xlsx", **extra):
    return {"filename": filename, "content_b64": base64.b64encode(content).decode("ascii"), **extra}


HEADERS = ["FID_1", "2017-2018", "2019-2020", "2021-2022", "2023-2024", "2025-2025", "2022"]


class IndexSeriesBase(TestProjectAPI):
    def setUp(self):
        super().setUp()
        self.login_as_admin()

    def _create_project_with_mines(self, name, fids):
        from applications.extensions import db
        from applications.models.project import ProjectMineBinding

        project_id = self._create_project(name)
        for order, fid in enumerate(fids):
            db.session.add(ProjectMineBinding(project_id=project_id, mine_fid=fid, sort_order=order, mine_name_snapshot=f"矿山{name}{fid}"))
        db.session.commit()
        return project_id

    def _indices_path(self, project_id, fid):
        return Path(self.storage_root) / "projects" / str(project_id) / "outputs" / "indices" / f"{fid}.json"


class TestIndexWorkbookParsing(IndexSeriesBase):
    def test_parses_periods_cells_and_skips_bad_values(self):
        from applications.project_hub.index_series import parse_index_workbook

        content = build_workbook([
            [101, 0.20, "0.31", None, 0.45, 1.5, 0.9],
            [102, -0.5, 0, 0.7, 0.8, 0.9, None],
            ["103", 0.1, 0.2, 0.3, 0.4, 0.5, None],
            ["abc", 0.1, 0.2, 0.3, 0.4, 0.5, None],
        ], HEADERS)
        parsed = parse_index_workbook(content, "NDVI_2year.xlsx")
        self.assertEqual(parsed["index_type"], "ndvi")
        self.assertEqual(parsed["fid_column"], "FID_1")
        self.assertEqual([period["label"] for period in parsed["periods"]], ["2017–2018", "2019–2020", "2021–2022", "2023–2024", "2025", "2022"])
        # 越界（1.5）与空单元格不进数据；文本形式的数字可以读
        self.assertEqual(parsed["mines"][101], {(2017, 2018): 0.2, (2019, 2020): 0.31, (2023, 2024): 0.45, (2022, 2022): 0.9})
        self.assertEqual(len(parsed["mines"][103]), 5)   # 文本形式的编号也能读成矿山 103
        self.assertEqual(parsed["issue_counts"].get("out_of_range"), 1)
        self.assertEqual(parsed["issue_counts"].get("bad_fid"), 1)
        self.assertEqual(parsed["cells"], {"valid": 14, "blank": 3, "invalid": 1})
        self.assertEqual(parsed["ignored_columns"], [])

    def test_duplicate_rows_are_merged_or_flagged(self):
        from applications.project_hub.index_series import parse_index_workbook

        content = build_workbook([
            [101, 0.2, 0.3, 0.4, 0.5, 0.6, None],
            [101, 0.2, 0.3, 0.4, 0.5, 0.6, None],
            [102, 0.2, 0.3, 0.4, 0.5, 0.6, None],
            [102, 0.9, 0.3, 0.4, 0.5, 0.6, None],
        ], HEADERS)
        parsed = parse_index_workbook(content, "NDVI_2year.xlsx")
        self.assertEqual(sorted(parsed["mines"]), [101, 102])
        self.assertEqual(parsed["issue_counts"].get("duplicate_merged"), 1)
        self.assertEqual(parsed["issue_counts"].get("duplicate_conflict"), 1)
        # 数值不同的重复行保留先出现的那条
        self.assertEqual(parsed["mines"][102][(2017, 2018)], 0.2)

    def test_rejects_unusable_workbooks(self):
        from applications.project_hub.index_series import parse_index_workbook
        from applications.project_hub.project_storage import ProjectStorageValidationError

        with self.assertRaisesRegex(ProjectStorageValidationError, "只支持 .xlsx"):
            parse_index_workbook(b"x", "indices.xls")
        with self.assertRaisesRegex(ProjectStorageValidationError, "不是可读取的 Excel"):
            parse_index_workbook(b"not an excel file", "NDVI_2year.xlsx")
        with self.assertRaisesRegex(ProjectStorageValidationError, "矿山编号列"):
            parse_index_workbook(build_workbook([[1, 0.2]], ["编号", "2020"]), "NDVI_2year.xlsx")
        with self.assertRaisesRegex(ProjectStorageValidationError, "统计期列"):
            parse_index_workbook(build_workbook([[1, 0.2, 0.3]], ["FID_1", "均值", "备注"]), "NDVI_2year.xlsx")
        with self.assertRaisesRegex(ProjectStorageValidationError, "无法从文件名或工作表名识别指数类型"):
            parse_index_workbook(build_workbook([[1, 0.2]], ["FID_1", "2020"], sheet="Sheet1"), "历史数据.xlsx")
        self.assertEqual(parse_index_workbook(build_workbook([[1, 0.2]], ["FID_1", "2020"], sheet="Sheet1"), "历史数据.xlsx", "ndwi")["index_type"], "ndwi")

    def test_real_workbook_shape(self):
        """仓库里那两份历史表的形状：FID_1 + 五个两年期 + 一列系统写入的单年列；FID 1 那行只有单年列有值。"""
        from applications.project_hub.index_series import parse_index_workbook

        source = Path(__file__).resolve().parents[1] / "miner" / "NDVI_2year.xlsx"
        if not source.is_file():
            self.skipTest("历史指数表不在本工作树里")
        parsed = parse_index_workbook(source.read_bytes(), source.name)
        self.assertEqual(parsed["index_type"], "ndvi")
        self.assertEqual(len(parsed["mines"]), 566)
        self.assertEqual(parsed["mines"][1], {(2022, 2022): parsed["mines"][1][(2022, 2022)]})
        self.assertEqual(len(parsed["mines"][696]), 5)


class TestIndexImport(IndexSeriesBase):
    def _content(self, rows=None):
        return build_workbook(rows or [
            [1, 0.221, None, None, None, None, 0.221],     # 不在任何项目里的编号：跳过
            [101, 0.20, 0.30, 0.40, 0.50, 0.60, None],
            [102, 0.10, 0.20, 0.30, 0.40, 0.50, None],
        ], HEADERS)

    def test_preview_reports_matching_conflicts_and_writes_nothing(self):
        project_id = self._create_project_with_mines("指数预览项目", [101, 102, 103])
        # 101 已有一条同周期的导入值（相同）与一条系统计算值
        self._indices_path(project_id, 101).parent.mkdir(parents=True, exist_ok=True)
        self._indices_path(project_id, 101).write_text(json.dumps({
            "fid": 101,
            "ndvi": {
                "data": [{"year": 2017, "year_end": 2018, "value": 0.20, "origin": "imported", "label": "2017–2018"},
                         {"year": 2022, "year_end": 2022, "value": 0.33, "origin": "computed", "label": "2022"}],
                "available": True, "source_file": "旧表.xlsx", "origin": "mixed", "sources": [],
            },
        }), encoding="utf-8")
        response = self.client.post(f"/api/projects/{project_id}/indices/preview", json=upload_payload(self._content()))
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        plan = response.get_json()["data"]
        self.assertEqual((plan["index_type"], plan["rows_total"], plan["mines_matched"], plan["mines_unbound"]), ("ndvi", 3, 2, 1))
        self.assertEqual(plan["unbound_samples"], [1])
        self.assertEqual(plan["points"], {"to_add": 9, "unchanged": 1, "to_overwrite": 0, "kept_existing": 0, "kept_computed": 0, "relabeled": 0})
        self.assertEqual(plan["conflict_total"], 0)
        self.assertEqual([row["fid"] for row in plan["preview_rows"]], [101, 102, 1])
        self.assertFalse(plan["preview_rows"][2]["bound"])
        self.assertFalse((Path(self.storage_root) / "projects" / str(project_id) / "outputs" / "indices" / "102.json").exists())

    def test_import_is_dry_run_by_default_then_idempotent(self):
        project_id = self._create_project_with_mines("指数导入项目", [101, 102])
        payload = upload_payload(self._content())
        dry = self.client.post(f"/api/projects/{project_id}/indices/import", json=payload).get_json()["data"]
        self.assertTrue(dry["dry_run"])
        self.assertEqual((dry["points"]["to_add"], dry["mines_to_write"]), (10, 2))
        self.assertFalse((Path(self.storage_root) / "projects" / str(project_id) / "outputs" / "indices").exists())

        done = self.client.post(f"/api/projects/{project_id}/indices/import", json={**payload, "dry_run": False}).get_json()["data"]
        self.assertTrue(done["applied"] and done["changed"])
        stored = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))
        ndvi = stored["ndvi"]
        self.assertEqual(ndvi["origin"], "imported")
        self.assertEqual([point["label"] for point in ndvi["data"]], ["2017–2018", "2019–2020", "2021–2022", "2023–2024", "2025"])
        self.assertEqual(ndvi["data"][0], {"year": 2017, "year_end": 2018, "value": 0.2, "origin": "imported", "label": "2017–2018"})
        self.assertAlmostEqual(ndvi["mean"], 0.4)
        self.assertGreater(ndvi["trend"], 0)
        self.assertEqual(ndvi["source_file"], "NDVI_2year.xlsx")
        self.assertEqual(ndvi["sources"][0]["origin"], "imported")
        self.assertEqual(ndvi["sources"][0]["sha256"], done["sha256"])
        # 没有真实数据的指数明确写「暂无真实数据」，不用样例或其他指数填充
        self.assertFalse(stored["ndbi"]["available"])
        self.assertIn("暂无真实的 NDBI 数据", stored["ndbi"]["message"])
        self.assertEqual(stored["ndbi"]["data"], [])

        # 来源表原样存进项目并登记为 mine_indices 数据集；活动里有一条导入记录
        source_dir = Path(self.storage_root) / "projects" / str(project_id) / "outputs" / "index_sources"
        self.assertTrue((source_dir / "NDVI_2year.xlsx").is_file())
        registered = self.client.get(f"/api/projects/{project_id}").get_json()["data"]["datasets"]
        index_rows = [item for item in registered if item["dataset_kind"] == "mine_indices"]
        self.assertEqual(len(index_rows), 1)
        self.assertEqual(index_rows[0]["display_name"], "NDVI_2year.xlsx")
        timeline = self.client.get(f"/api/projects/{project_id}/timeline").get_json()["data"]["items"]
        imported_events = [item for item in timeline if item.get("event_type") == "indices_imported"]
        self.assertEqual(len(imported_events), 1)
        self.assertEqual(imported_events[0]["action_code"], "INDICES_IMPORTED")
        # 同一份表再导一次：没有任何改动，不新增数据集与来源记录
        again = self.client.post(f"/api/projects/{project_id}/indices/import", json={**payload, "dry_run": False}).get_json()["data"]
        self.assertFalse(again["changed"])
        self.assertEqual(again["points"]["unchanged"], 10)
        self.assertEqual(again["points"]["to_add"], 0)
        stored_again = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))
        self.assertEqual(len(stored_again["ndvi"]["sources"]), 1)

    def test_import_keeps_computed_values_and_existing_imports_unless_overwrite(self):
        project_id = self._create_project_with_mines("指数冲突项目", [101])
        from applications.project_hub.inference_results import upsert_project_index_results

        payload = upload_payload(self._content())
        self.client.post(f"/api/projects/{project_id}/indices/import", json={**payload, "dry_run": False})
        # 2025–2025 是单年周期：系统计算的同一年值与导入值同周期
        upsert_project_index_results(project_id, "NDVI", 2025, [{"fid": 101, "mean": 0.91}])
        upsert_project_index_results(project_id, "NDVI", 2024, [{"fid": 101, "mean": 0.88}])
        entry = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))["ndvi"]
        self.assertEqual(entry["origin"], "mixed")
        by_label = {(point["label"], point["origin"]): point["value"] for point in entry["data"]}
        self.assertEqual(by_label[("2025", "imported")], 0.6)   # 导入点没被系统计算覆盖
        self.assertEqual(by_label[("2025", "computed")], 0.91)  # 同周期两种来源都保留
        self.assertEqual(by_label[("2024", "computed")], 0.88)
        # 均值只用系统计算值算 2025 那一期，不重复计
        self.assertAlmostEqual(entry["mean"], (0.2 + 0.3 + 0.4 + 0.5 + 0.91 + 0.88) / 6)

        # 改了值的同一份表：不勾选覆盖 → 保留原导入值并报冲突；勾选覆盖 → 替换导入值，系统计算值仍在
        changed = build_workbook([[101, 0.25, 0.30, 0.40, 0.50, 0.70, None]], HEADERS)
        # 预览与导入用同一套选项：不勾选覆盖时没有可写入的变化，勾选后预览就显示"将覆盖 2 个"
        preview_kept = self.client.post(f"/api/projects/{project_id}/indices/preview", json=upload_payload(changed)).get_json()["data"]
        self.assertEqual((preview_kept["points"]["to_add"], preview_kept["points"]["kept_existing"]), (0, 2))
        preview_overwrite = self.client.post(f"/api/projects/{project_id}/indices/preview", json=upload_payload(changed, overwrite=True)).get_json()["data"]
        self.assertEqual((preview_overwrite["points"]["to_overwrite"], preview_overwrite["points"]["kept_existing"]), (2, 0))
        kept = self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(changed, dry_run=False)).get_json()["data"]
        self.assertEqual((kept["points"]["kept_existing"], kept["points"]["kept_computed"], kept["points"]["kept_existing"] + kept["points"]["kept_computed"]), (2, 1, 3))
        self.assertEqual({(c["fid"], c["kind"]) for c in kept["conflicts"]}, {(101, "imported_differs"), (101, "imported_differs"), (101, "kept_computed")})
        entry = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))["ndvi"]
        self.assertEqual([point["value"] for point in entry["data"] if point["label"] == "2017–2018"][0], 0.2)

        replaced = self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(changed, dry_run=False, overwrite=True)).get_json()["data"]
        self.assertEqual(replaced["points"]["to_overwrite"], 2)
        entry = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))["ndvi"]
        values = {(point["label"], point["origin"]): point["value"] for point in entry["data"]}
        self.assertEqual(values[("2017–2018", "imported")], 0.25)
        self.assertEqual(values[("2025", "imported")], 0.7)   # 覆盖只换导入值
        self.assertEqual(values[("2025", "computed")], 0.91)  # 系统计算值不动

    def test_source_records_only_count_imported_periods_and_merge_repeated_files(self):
        project_id = self._create_project_with_mines("指数来源记录项目", [101, 102])
        # 编号 1 不属于本项目：只有它有值的 2022 列不是导入进去的周期
        content = build_workbook([[1, None, None, None, None, None, 0.9], [101, 0.2, 0.3, 0.4, 0.5, 0.6, None], [102, 0.2, 0.3, 0.4, 0.5, 0.6, None]], HEADERS)
        imported = self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(content, dry_run=False)).get_json()["data"]
        self.assertEqual([period["label"] for period in imported["periods_written"]], ["2017–2018", "2019–2020", "2021–2022", "2023–2024", "2025"])
        source = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))["ndvi"]["sources"][0]
        self.assertEqual(source["periods"], ["2017–2018", "2019–2020", "2021–2022", "2023–2024", "2025"])
        self.assertEqual(source["period_type"], "mixed")   # 四个两年周期 + 一个单年（2025）

        # 改了值的表覆盖 101，再用原表把 101 换回来：原表导入过两次，矿山里的来源记录不越积越多，项目级清单只列一条
        changed = build_workbook([[101, 0.25, 0.3, 0.4, 0.5, 0.6, None]], HEADERS)
        self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(changed, dry_run=False, overwrite=True))
        self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(content, dry_run=False, overwrite=True))
        mine_sources = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))["ndvi"]["sources"]
        renamed = f"NDVI_2year-{hashlib.sha256(changed).hexdigest()[:8]}.xlsx"
        self.assertEqual([item["file"] for item in mine_sources], [renamed, "NDVI_2year.xlsx"])
        summary = self.client.get(f"/api/projects/{project_id}/indices").get_json()["data"]
        self.assertEqual({item["file"]: item["mines"] for item in summary["sources"]}, {"NDVI_2year.xlsx": 2, renamed: 1})

    def test_import_rejects_archived_project_and_bad_payloads(self):
        project_id = self._create_project_with_mines("指数归档项目", [101])
        self.client.post(f"/api/projects/{project_id}/archive", json={})
        response = self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(self._content(), dry_run=False))
        self.assertEqual(response.status_code, 400)
        self.assertIn("已归档", response.get_json()["msg"])

        active = self._create_project_with_mines("指数坏请求项目", [101])
        self.assertEqual(self.client.post(f"/api/projects/{active}/indices/preview", json={"filename": "a.xlsx"}).status_code, 400)
        self.assertEqual(self.client.post(f"/api/projects/{active}/indices/preview", json=upload_payload(self._content(), index_type="foo")).status_code, 400)
        self.assertEqual(self.client.post(f"/api/projects/{active}/indices/import", json=upload_payload(self._content(), dry_run="no")).status_code, 400)
        # 一座矿山都对不上：拒绝导入
        other = self._create_project_with_mines("指数无关项目", [999])
        response = self.client.post(f"/api/projects/{other}/indices/import", json=upload_payload(self._content(), dry_run=False))
        self.assertEqual(response.status_code, 400)
        self.assertIn("没有本项目的矿山", response.get_json()["msg"])

    def test_import_requires_login(self):
        project_id = self._create_project_with_mines("指数鉴权项目", [101])
        fresh = self.app.test_client()
        self.assertEqual(fresh.get(f"/api/projects/{project_id}/indices").status_code, 401)
        self.assertEqual(fresh.post(f"/api/projects/{project_id}/indices/preview", json=upload_payload(self._content())).status_code, 401)

    def test_project_summary_and_per_mine_read(self):
        project_id = self._create_project_with_mines("指数现状项目", [101, 102])
        payload = upload_payload(self._content())
        self.client.post(f"/api/projects/{project_id}/indices/import", json={**payload, "dry_run": False})
        self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(self._content(), "NDWI_by_fid_2year_avg.xlsx", dry_run=False))
        summary = self.client.get(f"/api/projects/{project_id}/indices").get_json()["data"]
        self.assertEqual(summary["mine_total"], 2)
        ndvi = summary["indices"]["ndvi"]
        self.assertEqual((ndvi["mines_with_data"], ndvi["mines_missing"], ndvi["points_imported"], ndvi["points_computed"]), (2, 0, 10, 0))
        self.assertEqual(ndvi["periods"], ["2017–2018", "2019–2020", "2021–2022", "2023–2024", "2025"])
        self.assertEqual(summary["indices"]["ndbi"]["mines_with_data"], 0)
        self.assertEqual(len(summary["sources"]), 2)
        self.assertEqual(ndvi["formula"], "(近红外 − 红光) ÷ (近红外 + 红光)")

        mine = self.client.get(f"/api/projects/{project_id}/mines/indices?fid=101").get_json()["data"]
        self.assertEqual(mine["ndvi"]["origin"], "imported")
        self.assertEqual(mine["ndvi"]["data"][0]["label"], "2017–2018")
        self.assertEqual(mine["ndwi"]["origin"], "imported")
        self.assertIn("暂无真实的 NDSI 数据", mine["ndsi"]["message"])

        # 还没有任何指数文件的矿山：四种指数都给「暂无真实数据」的说明
        empty_project = self._create_project_with_mines("指数空白项目", [301])
        mine = self.client.get(f"/api/projects/{empty_project}/mines/indices?fid=301").get_json()["data"]
        self.assertEqual([mine[key]["available"] for key in ("ndvi", "ndbi", "ndwi", "ndsi")], [False] * 4)
        self.assertIn("暂无真实的 NDVI 数据", mine["ndvi"]["message"])

    def test_legacy_files_gain_origin_and_period_on_read(self):
        project_id = self._create_project_with_mines("指数旧文件项目", [401])
        self._indices_path(project_id, 401).parent.mkdir(parents=True, exist_ok=True)
        self._indices_path(project_id, 401).write_text(json.dumps({
            "fid": 401,
            "ndvi": {"data": [{"year": 2017, "value": 0.4}, {"year": 2019, "value": 0.5}], "mean": 0.45, "trend": 0.05,
                     "mk_trend": "upward", "available": True, "source_file": "NDVI_2year.xlsx"},
        }), encoding="utf-8")
        mine = self.client.get(f"/api/projects/{project_id}/mines/indices?fid=401").get_json()["data"]
        ndvi = mine["ndvi"]
        self.assertEqual(ndvi["origin"], "imported")
        self.assertEqual(ndvi["data"][0], {"year": 2017, "year_end": 2017, "value": 0.4, "origin": "imported", "label": "2017"})
        self.assertTrue(ndvi["sources"][0]["legacy"])
        self.assertIn("原始周期未记录", ndvi["sources"][0]["note"])
        self.assertAlmostEqual(ndvi["mean"], 0.45)

    def test_importing_into_a_legacy_project_completes_periods_without_duplicating_values(self):
        """2026-07 迁移进来的旧数据只有周期起始年：再导入同一份表时按起始年对上，不把同一个值存成两个周期。"""
        project_id = self._create_project_with_mines("指数旧数据再导入项目", [101])
        content = self._content()
        legacy_values = {(2017, 0.2), (2019, 0.3), (2021, 0.4), (2023, 0.5), (2025, 0.6)}
        self._indices_path(project_id, 101).parent.mkdir(parents=True, exist_ok=True)
        self._indices_path(project_id, 101).write_text(json.dumps({
            "fid": 101,
            "ndvi": {"data": [{"year": year, "value": value} for year, value in sorted(legacy_values)],
                     "mean": 0.4, "trend": 0.05, "mk_trend": "upward", "available": True, "source_file": "NDVI_2year.xlsx"},
        }), encoding="utf-8")
        preview = self.client.post(f"/api/projects/{project_id}/indices/preview", json=upload_payload(content)).get_json()["data"]
        self.assertEqual((preview["points"]["to_add"], preview["points"]["unchanged"], preview["points"]["relabeled"]), (0, 5, 5))

        done = self.client.post(f"/api/projects/{project_id}/indices/import", json={**upload_payload(content), "dry_run": False}).get_json()["data"]
        self.assertTrue(done["changed"])
        stored = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))["ndvi"]
        self.assertEqual([(point["label"], point["value"]) for point in stored["data"]], [("2017–2018", 0.2), ("2019–2020", 0.3), ("2021–2022", 0.4), ("2023–2024", 0.5), ("2025", 0.6)])
        self.assertTrue(all(set(point) == {"year", "year_end", "value", "origin", "label"} for point in stored["data"]))   # 内部标记不落盘
        self.assertEqual(stored["sources"][0]["file"], "NDVI_2year.xlsx")
        self.assertFalse(stored["sources"][0].get("legacy"))   # 周期都对上了，"原始周期未记录"的说明去掉
        served = self.client.get(f"/api/projects/{project_id}/mines/indices?fid=101").get_json()["data"]["ndvi"]
        self.assertEqual([point["label"] for point in served["data"]][0], "2017–2018")
        self.assertNotIn("_legacy", served["data"][0])
        # 再导一次：没有任何改动
        again = self.client.post(f"/api/projects/{project_id}/indices/import", json={**upload_payload(content), "dry_run": False}).get_json()["data"]
        self.assertEqual((again["points"]["to_add"], again["points"]["relabeled"], again["changed"]), (0, 0, False))

        # 旧数据与表里的值不同：不勾选覆盖保留旧值，勾选后换成表里的值并带上周期
        changed = build_workbook([[101, 0.25, 0.3, 0.4, 0.5, 0.6, None]], HEADERS)
        kept = self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(changed, dry_run=False)).get_json()["data"]
        self.assertEqual((kept["points"]["kept_existing"], kept["points"]["relabeled"], kept["changed"]), (1, 0, False))   # 周期上一步已补全，这里没有任何改动
        replaced = self.client.post(f"/api/projects/{project_id}/indices/import", json=upload_payload(changed, dry_run=False, overwrite=True)).get_json()["data"]
        self.assertEqual(replaced["points"]["to_overwrite"], 1)
        stored = json.loads(self._indices_path(project_id, 101).read_text(encoding="utf-8"))["ndvi"]
        self.assertEqual([(point["label"], point["value"]) for point in stored["data"]][0], ("2017–2018", 0.25))

    def test_reading_never_rewrites_a_stored_mean(self):
        """旧文件只存了均值、没存趋势：均值原样沿用（读一次不改业务数据）；缺的均值、趋势才按各期的值现算。"""
        project_id = self._create_project_with_mines("指数旧文件缺趋势项目", [402, 403])
        self._indices_path(project_id, 402).parent.mkdir(parents=True, exist_ok=True)
        self._indices_path(project_id, 402).write_text(json.dumps({
            "fid": 402,
            "ndvi": {"data": [{"year": 2023, "value": 0.32}, {"year": 2024, "value": 0.42}], "mean": 0.42,
                     "mk_trend": "upward", "available": True},
        }), encoding="utf-8")
        self._indices_path(project_id, 403).write_text(json.dumps({
            "fid": 403,
            "ndvi": {"data": [{"year": 2023, "value": 0.3}, {"year": 2024, "value": 0.5}], "available": True},
        }), encoding="utf-8")

        def mean_of(fid):
            return self.client.get(f"/api/projects/{project_id}/mines/indices?fid={fid}").get_json()["data"]["ndvi"]

        kept = mean_of(402)
        self.assertAlmostEqual(kept["mean"], 0.42)
        self.assertAlmostEqual(kept["trend"], 0.1)
        self.assertEqual(kept["mk_trend"], "upward")
        computed = mean_of(403)
        self.assertAlmostEqual(computed["mean"], 0.4)
        self.assertAlmostEqual(computed["trend"], 0.2)

    def test_aggregate_prefers_computed_value_for_the_same_year(self):
        project_id = self._create_project_with_mines("指数聚合项目", [501])
        from applications.project_hub.inference_results import upsert_project_index_results
        from applications.project_hub.project_map import _aggregate_project_indices

        self._indices_path(project_id, 501).parent.mkdir(parents=True, exist_ok=True)
        self._indices_path(project_id, 501).write_text(json.dumps({
            "fid": 501,
            "ndvi": {"data": [{"year": 2017, "year_end": 2018, "value": 0.2, "origin": "imported", "label": "2017–2018"},
                              {"year": 2019, "year_end": 2020, "value": 0.3, "origin": "imported", "label": "2019–2020"}],
                     "available": True, "source_file": "NDVI_2year.xlsx", "origin": "imported", "sources": []},
        }), encoding="utf-8")
        upsert_project_index_results(project_id, "NDVI", 2017, [{"fid": 501, "mean": 0.9}])
        stats = _aggregate_project_indices(project_id, [501])["ndviStats"]
        self.assertEqual([(row["year"], row["mean"], row["sample_count"]) for row in stats["yearly"]], [(2017, 0.9, 1), (2019, 0.3, 1)])
        # 条目均值按周期算：导入的 2017–2018 与系统计算的 2017 是两个周期，各算一期
        self.assertAlmostEqual(stats["mean"], (0.2 + 0.3 + 0.9) / 3, places=3)
        # 每一期带上周期标注，首末差值写明首末两期（地图右侧 "2017→2019–2020 首末差值"）
        self.assertEqual([row["label"] for row in stats["yearly"]], ["2017", "2019–2020"])
        self.assertEqual(stats["trend_periods"], ["2017", "2019–2020"])
        self.assertEqual(stats["trend_years"], [2017, 2019])


class TestIndexSnapshotCarry(IndexSeriesBase):
    def test_snapshot_carries_series_and_sources_to_another_project(self):
        source = self._create_project_with_mines("指数快照源项目", [101, 102])
        self.client.post(f"/api/projects/{source}/indices/import", json=upload_payload(build_workbook([
            [101, 0.2, 0.3, 0.4, 0.5, 0.6, None],
            [102, 0.1, 0.2, 0.3, 0.4, 0.5, None],
        ], HEADERS), dry_run=False))
        backup_id = self.client.post(f"/api/projects/{source}/backups", json={}).get_json()["data"]["id"]
        manifest = self.client.get(f"/api/projects/{source}/backups/{backup_id}/manifest").get_json()
        self.assertEqual(manifest["indices"]["version"], 1)
        # 列表里每条快照写明带了什么：指数数据有没有、几座矿山、几份来源表
        content = self.client.get(f"/api/projects/{source}/backups").get_json()["data"]["items"][0]["content"]
        self.assertEqual(content, {"mines": 2, "datasets": 1, "exports": 0, "activities": 2,   # 导入、生成快照各一条活动
                                   "indices": {"mines": 2, "types": ["ndvi"], "sources": 1}})
        # 这项功能上线前的快照没有内容摘要文件：按清单补算一份并落盘，之后的列表直接读它
        content_path = Path(self.storage_root) / "projects" / str(source) / "snapshots" / str(backup_id) / "content.json"
        content_path.unlink()
        again = self.client.get(f"/api/projects/{source}/backups").get_json()["data"]["items"][0]["content"]
        self.assertEqual(again, content)
        self.assertTrue(content_path.is_file())
        self.assertEqual(sorted(manifest["indices"]["mines"]), ["101", "102"])
        self.assertEqual(manifest["indices"]["sources"][0]["file"], "NDVI_2year.xlsx")
        self.assertIn("content_b64", manifest["indices"]["sources"][0])

        target = self._create_project_with_mines("指数快照目标项目", [101, 102, 103])
        response = self.client.post(f"/api/projects/{target}/backups/import", json={"manifest": manifest})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        stored = json.loads(self._indices_path(target, 101).read_text(encoding="utf-8"))
        self.assertEqual([point["label"] for point in stored["ndvi"]["data"]][:2], ["2017–2018", "2019–2020"])
        self.assertTrue((Path(self.storage_root) / "projects" / str(target) / "outputs" / "index_sources" / "NDVI_2year.xlsx").is_file())
        # mine_indices 数据集登记的路径在目标项目里是真实存在的文件
        detail = self.client.get(f"/api/projects/{target}").get_json()["data"]
        registered = [item for item in detail.get("datasets", []) if item.get("dataset_kind") == "mine_indices"]
        self.assertEqual(len(registered), 1)
        self.assertTrue((Path(self.storage_root) / registered[0]["file_path"]).is_file())
        # 再导一次：已有的点不重复、不改动
        twice = self.client.post(f"/api/projects/{target}/backups/import", json={"manifest": manifest}).get_json()
        self.assertEqual(twice["code"], 0)
        stored_again = json.loads(self._indices_path(target, 101).read_text(encoding="utf-8"))
        self.assertEqual(len(stored_again["ndvi"]["data"]), 5)

    def test_snapshot_without_index_data_says_so(self):
        project_id = self._create_project_with_mines("指数空快照项目", [101])
        self.client.post(f"/api/projects/{project_id}/backups", json={})
        content = self.client.get(f"/api/projects/{project_id}/backups").get_json()["data"]["items"][0]["content"]
        self.assertEqual(content["indices"], {"mines": 0, "types": [], "sources": 0})

    def test_legacy_series_survive_snapshot_round_trip_as_legacy(self):
        """旧数据（只有周期起始年）经快照搬到新项目后仍是旧写法：之后再导入原表能对上，不重复存。"""
        target = self._create_project_with_mines("指数旧数据快照目标项目", [101])
        manifest = {
            "snapshot_version": 1, "project_id": 999, "backup_id": 1,
            "summary": {"name": "旧数据快照", "monitor_start_year": 2017, "monitor_end_year": 2025},
            "mines": [{"mine_fid": 101}], "datasets": [], "exports": [], "activities": [],
            "indices": {"version": 1, "sources": [], "mines": {"101": {"fid": 101, "ndvi": {
                "data": [{"year": 2017, "value": 0.2}, {"year": 2019, "value": 0.3}], "available": True, "source_file": "NDVI_2year.xlsx",
            }}}},
        }
        response = self.client.post(f"/api/projects/{target}/backups/import", json={"manifest": manifest})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        stored = json.loads(self._indices_path(target, 101).read_text(encoding="utf-8"))["ndvi"]
        self.assertEqual(stored["data"], [{"year": 2017, "value": 0.2}, {"year": 2019, "value": 0.3}])   # 还是旧写法
        served = self.client.get(f"/api/projects/{target}/mines/indices?fid=101").get_json()["data"]["ndvi"]
        self.assertEqual([point["label"] for point in served["data"]], ["2017", "2019"])
        self.assertTrue(served["sources"][0]["legacy"])

        workbook = upload_payload(build_workbook([[101, 0.20, 0.30, 0.40, 0.50, 0.60, None]], HEADERS))
        preview = self.client.post(f"/api/projects/{target}/indices/preview", json=workbook).get_json()["data"]
        self.assertEqual((preview["points"]["to_add"], preview["points"]["relabeled"]), (3, 2))   # 2021、2023、2025 三期是新增，前两期补上周期

        # 目标里是旧数据、快照里带着完整周期且数值相同：补上周期，不重复计
        complete = {**manifest, "indices": {"version": 1, "sources": [], "mines": {"101": {"fid": 101, "ndvi": {
            "data": [{"year": 2017, "year_end": 2018, "value": 0.2, "origin": "imported", "label": "2017–2018"}], "available": True,
        }}}}}
        merged = self.client.post(f"/api/projects/{target}/backups/import", json={"manifest": complete}).get_json()
        self.assertEqual(merged["code"], 0)
        stored = json.loads(self._indices_path(target, 101).read_text(encoding="utf-8"))["ndvi"]
        self.assertEqual([(point.get("label"), point["value"]) for point in stored["data"]], [("2017–2018", 0.2), (None, 0.3)])

    def test_old_manifest_without_indices_still_imports(self):
        target = self._create_project_with_mines("指数旧快照项目", [101])
        manifest = {
            "snapshot_version": 1, "project_id": 999, "backup_id": 1,
            "summary": {"name": "旧快照", "monitor_start_year": 2020, "monitor_end_year": 2024},
            "mines": [{"mine_fid": 101}], "datasets": [], "exports": [], "activities": [],
        }
        response = self.client.post(f"/api/projects/{target}/backups/import", json={"manifest": manifest})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        bad = self.client.post(f"/api/projects/{target}/backups/import", json={"manifest": {**manifest, "indices": {"mines": []}}})
        self.assertEqual(bad.status_code, 422)


if __name__ == "__main__":
    import unittest

    unittest.main()
