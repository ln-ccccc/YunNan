import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

import numpy as np
import rasterio
from openpyxl import load_workbook
from rasterio.transform import from_origin

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications import create_app
from applications.common.path_global import generate_url, up_url
from applications.extensions import db
from applications.interface.spectral_history import MAX_RECORD_DATA_CHARS, spectral_record_data
from applications.kml_roi.index_sync import sync_miner_index_rows
from applications.models.analysis import Analysis
from applications.models.project import ProjectMineBinding
from applications.models.project_spatial import ProjectSpatialResource
from applications.project_hub.legacy_migration import _sync_analysis_workbooks
from applications.project_hub.service import create_project


def normalize_contract(value):
    """去掉随运行变化的字段，让真实响应能与共用契约样例逐字段比对：
    时间戳、随机文件名里的 12 位编号、浮点末位。"""
    if isinstance(value, dict):
        return {
            key: normalize_contract(item)
            for key, item in value.items()
            if key != "create_time"
        }
    if isinstance(value, list):
        return [normalize_contract(item) for item in value]
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, str):
        return re.sub(r"[0-9a-f]{12}(?=\.)", "0" * 12, value)
    return value


class TestSpectralIndicesAPI(unittest.TestCase):
    def setUp(self):
        self.app = create_app("testing")
        self.app.config["PROPAGATE_EXCEPTIONS"] = True
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self.login_as_admin()

        # 测试隔离（AGENTS §8）：上传/生成目录指向临时目录，不写真实仓库
        # static/upload/；范式与 test_large_tiff_upload 一致
        from applications.extensions.flask_uploads import UploadConfiguration
        from applications.extensions.init_upload import IMAGES_WITH_TIFF

        self.upload_tmp = tempfile.mkdtemp(prefix="spectral-isolated-")
        self.up_dir = self.upload_tmp
        self.generate_dir = os.path.join(self.upload_tmp, "res")
        os.makedirs(self.generate_dir, exist_ok=True)
        self.app.config["UPLOADED_PHOTOS_DEST"] = self.upload_tmp
        self.app.upload_set_config["photos"] = UploadConfiguration(
            self.upload_tmp, None, IMAGES_WITH_TIFF, ()
        )
        from applications.api import analysis as analysis_module

        for target, value in (
            ("up_dir", self.up_dir),
            ("generate_dir", self.generate_dir),
        ):
            patcher = patch.object(analysis_module, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.upload_tmp, ignore_errors=True)

        self.created_upload_files = []
        self.created_result_files = []
        self.temp_dirs = []

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

        for fpath in self.created_upload_files:
            if os.path.exists(fpath):
                os.remove(fpath)

        for fpath in self.created_result_files:
            if os.path.exists(fpath):
                os.remove(fpath)

        for dpath in self.temp_dirs:
            if os.path.exists(dpath):
                shutil.rmtree(dpath)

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

    def _make_tif(self, band_count, basename_prefix="spec"):
        fname = f"{basename_prefix}_{uuid.uuid4().hex[:8]}.tif"
        fpath = os.path.join(self.up_dir, fname)
        height, width = 16, 16
        transform = from_origin(0, 0, 1, 1)

        base = np.linspace(10, 200, num=height * width, dtype=np.float32).reshape(height, width)
        bands = []
        for i in range(band_count):
            bands.append(base + (i * 3))

        arr = np.stack(bands, axis=0)
        with rasterio.open(
            fpath,
            "w",
            driver="GTiff",
            height=height,
            width=width,
            count=band_count,
            dtype=np.float32,
            transform=transform,
        ) as dst:
            for i in range(band_count):
                dst.write(arr[i], i + 1)

        self.created_upload_files.append(fpath)
        return fname

    def _make_constant_geo_tif(self, basename_prefix="geo"):
        fname = f"{basename_prefix}_{uuid.uuid4().hex[:8]}.tif"
        fpath = os.path.join(self.up_dir, fname)
        height, width = 4, 4
        transform = from_origin(100, 21, 1, 1)
        arr = np.zeros((4, height, width), dtype=np.float32)
        arr[0] = 1
        arr[1] = 1
        arr[2] = 1
        arr[3] = 3

        with rasterio.open(
            fpath,
            "w",
            driver="GTiff",
            height=height,
            width=width,
            count=4,
            dtype=np.float32,
            transform=transform,
            crs="EPSG:4326",
        ) as dst:
            for i in range(4):
                dst.write(arr[i], i + 1)

        self.created_upload_files.append(fpath)
        return fname

    def _post_spectral(self, payload):
        resp = self.client.post("/api/analysis/spectral_indices", json=payload)
        data = json.loads(resp.data)
        return resp.status_code, data

    def _record_result_files(self, result_payload):
        result_urls = result_payload.get("urls", []) if isinstance(result_payload, dict) else result_payload
        for url in result_urls:
            if isinstance(url, str) and url.startswith(generate_url):
                relative = url[len(generate_url):]
                local = os.path.join(self.generate_dir, relative)
                self.created_result_files.append(local)

        latest = Analysis.query.filter_by(type=8).order_by(Analysis.id.desc()).first()
        if latest and latest.before_img and latest.before_img.startswith(generate_url):
            relative = latest.before_img[len(generate_url):]
            local = os.path.join(self.generate_dir, relative)
            self.created_result_files.append(local)

    def _spectral_detail(self, record_id):
        resp = self.client.get(f"/api/history/spectral_stats/{record_id}")
        self.assertEqual(resp.status_code, 200, msg=resp.data)
        return json.loads(resp.data)["data"]

    def _make_project_mines(self, mines, name=None):
        """mines 座矿山的项目：每座矿占一个像元，NIR 逐格变化让均值是真实的长浮点。"""
        side = int(mines ** 0.5) + 2
        fname = f"mines_{mines}_{uuid.uuid4().hex[:8]}.tif"
        fpath = os.path.join(self.up_dir, fname)
        rows, cols = np.indices((side, side))
        nir = (3 + ((rows + cols) % 5) * 2).astype(np.float32)
        stack = np.stack([np.ones_like(nir), np.ones_like(nir), np.ones_like(nir), nir])
        with rasterio.open(
            fpath, "w", driver="GTiff", height=side, width=side, count=4,
            dtype=np.float32, transform=from_origin(100, 21, 0.1, 0.1), crs="EPSG:4326",
        ) as dst:
            dst.write(stack)
        self.created_upload_files.append(fpath)

        project_id = create_project({"name": name or f"矿山上限 {mines}", "region": "样例"})["id"]
        features = []
        for index in range(mines):
            row, col = divmod(index, side)
            west, south = 100 + col * 0.1, 21 - (row + 1) * 0.1
            east, north = west + 0.1, south + 0.1
            fid = 530102 + index
            db.session.add(ProjectMineBinding(project_id=project_id, mine_fid=fid, sort_order=index))
            features.append({
                "type": "Feature",
                "properties": {"FID_1": fid},
                "geometry": {"type": "Polygon", "coordinates": [[
                    [west, south], [east, south], [east, north], [west, north], [west, south]]]},
            })
        storage_root = Path(tempfile.mkdtemp())
        self.temp_dirs.append(str(storage_root))
        relative = f"projects/{project_id}/mines/1/mines.geojson"
        vector_path = storage_root / relative
        vector_path.parent.mkdir(parents=True)
        vector_path.write_text(
            json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8"
        )
        db.session.add(
            ProjectSpatialResource(
                project_id=project_id,
                resource_type="mine_vector",
                version=1,
                status="active",
                source_path=relative,
                normalized_path=relative,
                source_format="geojson",
            )
        )
        db.session.commit()
        env = patch.dict(os.environ, {"PROJECT_STORAGE_ROOT": str(storage_root)})
        env.start()
        self.addCleanup(env.stop)
        return project_id, {"src": up_url + fname, "raw_tiff_path": fpath}

    def test_ndvi_success_and_persisted_metadata(self):
        tif = self._make_tif(4, "ndvi")
        status, body = self._post_spectral(
            {
                "list": [up_url + tif],
                "index_type": "NDVI",
                "year": "2024",
                "band_map": {"nir": 4, "red": 3},
            }
        )

        self.assertEqual(status, 200)
        self.assertEqual(body["code"], 0)
        self.assertEqual(len(body["data"]["urls"]), 1)
        self._record_result_files(body["data"])
        self.assertTrue(os.path.exists(self.created_result_files[0]))

        latest = Analysis.query.filter_by(type=8).order_by(Analysis.id.desc()).first()
        self.assertIsNotNone(latest)
        meta = json.loads(latest.data)
        self.assertEqual(meta["index_type"], "NDVI")
        self.assertEqual(meta["year"], "2024")
        self.assertIn("min", meta)
        self.assertIn("max", meta)
        self.assertIn("mean", meta)

    def test_standalone_index_does_not_load_default_mines_or_sync_global_workbooks(self):
        tif = self._make_constant_geo_tif("standalone")
        with (
            patch(
                "applications.interface.analysis._default_kml_path",
                side_effect=AssertionError("standalone must not load default mines"),
            ),
            patch("applications.interface.analysis.sync_miner_index_rows") as sync_global,
        ):
            status, body = self._post_spectral(
                {
                    "list": [up_url + tif],
                    "index_type": "NDVI",
                    "year": "2024",
                    "band_map": {"nir": 4, "red": 3},
                }
            )

        self.assertEqual(status, 200)
        self.assertEqual(body["code"], 0)
        sync_global.assert_not_called()
        self._record_result_files(body["data"])
        latest = Analysis.query.filter_by(type=8).order_by(Analysis.id.desc()).first()
        meta = json.loads(latest.data)
        self.assertEqual(meta["mean_scope"], "image")
        self.assertEqual(meta["fid_count"], 0)
        self.assertEqual(self._spectral_detail(latest.id)["matched_fid_list"], [])

    def test_all_supported_indices(self):
        tif = self._make_tif(7, "allidx")
        for index_type, band_map in (
            ("NDVI", {"nir": 4, "red": 3}),
            ("NDWI", {"green": 2, "nir": 4}),
            ("NDBI", {"swir": 6, "nir": 4}),
            ("NDSI", {"green": 2, "swir": 6}),
        ):
            status, body = self._post_spectral(
                {
                    "list": [up_url + tif],
                    "index_type": index_type,
                    "band_map": band_map,
                }
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["code"], 0, msg=f"{index_type} should succeed")
            self.assertTrue(body["data"]["urls"])
            self._record_result_files(body["data"])

    def test_five_band_defaults_cover_swir_indices(self):
        tif = self._make_tif(5, "fiveband")
        for index_type in ("NDBI", "NDSI"):
            status, body = self._post_spectral(
                {
                    "list": [up_url + tif],
                    "index_type": index_type,
                }
            )
            self.assertEqual(status, 200)
            self.assertEqual(body["code"], 0, msg=f"{index_type} should succeed with 5-band defaults")
            self.assertTrue(body["data"]["urls"])
            self._record_result_files(body["data"])

    def test_invalid_index_type(self):
        tif = self._make_tif(4, "invalid")
        status, body = self._post_spectral(
            {
                "list": [up_url + tif],
                "index_type": "ABC",
            }
        )
        # 参数校验失败按 P2-2 契约返回 400（不再 HTTP 200 + code=1）
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], 1)
        self.assertIn("不支持的指数类型", body["msg"])

    def test_missing_required_band_mapping(self):
        tif = self._make_tif(4, "missingmap")
        status, body = self._post_spectral(
            {
                "list": [up_url + tif],
                "index_type": "NDBI",
                "band_map": {"nir": 4},
            }
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], 1)
        self.assertIn("波段映射缺失", body["msg"])

    def test_band_index_out_of_range(self):
        tif = self._make_tif(4, "range")
        status, body = self._post_spectral(
            {
                "list": [up_url + tif],
                "index_type": "NDVI",
                "band_map": {"nir": 99, "red": 3},
            }
        )
        self.assertEqual(status, 400)
        self.assertEqual(body["code"], 1)
        self.assertIn("波段序号超出范围", body["msg"])

    def test_sync_miner_index_rows_upserts_year_column(self):
        tmp = tempfile.mkdtemp()
        self.temp_dirs.append(tmp)
        sync_miner_index_rows("NDVI", "2024", [{"fid": 9001, "mean": 0.5}], miner_dir=Path(tmp))
        sync_miner_index_rows("NDVI", "2024", [{"fid": 9001, "mean": 0.6}], miner_dir=Path(tmp))

        wb = load_workbook(os.path.join(tmp, "NDVI_2year.xlsx"), data_only=True)
        ws = wb[wb.sheetnames[0]]
        headers = [cell.value for cell in ws[1]]
        year_col = headers.index("2024") + 1
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 9001)
        self.assertAlmostEqual(ws.cell(row=2, column=year_col).value, 0.6)

    def test_sync_miner_index_rows_can_preserve_existing_cells(self):
        tmp = tempfile.mkdtemp()
        self.temp_dirs.append(tmp)
        sync_miner_index_rows("NDVI", "2024", [{"fid": 9001, "mean": 0.5}], miner_dir=Path(tmp))
        result = sync_miner_index_rows(
            "NDVI",
            "2024",
            [{"fid": 9001, "mean": 0.6}],
            miner_dir=Path(tmp),
            overwrite_existing=False,
        )

        wb = load_workbook(os.path.join(tmp, "NDVI_2year.xlsx"), data_only=True)
        ws = wb[wb.sheetnames[0]]
        headers = [cell.value for cell in ws[1]]
        year_col = headers.index("2024") + 1
        rows = list(ws.iter_rows(min_row=2, values_only=True))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], 9001)
        self.assertAlmostEqual(ws.cell(row=2, column=year_col).value, 0.5)
        self.assertEqual(result["skipped_existing"], 1)

    def test_ndvi_mean_uses_matching_kml_polygon_fid(self):
        tif = self._make_constant_geo_tif("ndvi_poly")
        # kml_path 只接受受控 vector 根（miner/）内的 basename 矢量文件
        miner_root = Path(__file__).resolve().parents[1] / "miner"
        kml_name = f"mine_test_{uuid.uuid4().hex[:8]}.kml"
        kml_path = miner_root / kml_name
        with open(kml_path, "w", encoding="utf-8") as f:
            f.write(
                """<?xml version="1.0" encoding="UTF-8"?><kml xmlns="http://www.opengis.net/kml/2.2"><Document>
                <Placemark><name>9002</name><Polygon><outerBoundaryIs><LinearRing><coordinates>
                100,17,0 104,17,0 104,21,0 100,21,0 100,17,0
                </coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>
                </Document></kml>"""
            )
        self.created_upload_files.append(str(kml_path))

        status, body = self._post_spectral(
            {
                "list": [up_url + tif],
                "index_type": "NDVI",
                "band_map": {"nir": 4, "red": 3},
                "kml_path": kml_name,
            }
        )

        self.assertEqual(status, 200)
        self.assertEqual(body["code"], 0)
        self._record_result_files(body["data"])
        latest = Analysis.query.filter_by(type=8).order_by(Analysis.id.desc()).first()
        meta = json.loads(latest.data)
        detail = self._spectral_detail(latest.id)
        self.assertEqual(detail["matched_fid_list"], [9002])
        self.assertAlmostEqual(meta["mean"], 0.5)
        self.assertEqual(meta["fid_count"], 1)
        self.assertEqual(detail["fid_stats"][0]["pixel_count"], 16)

    def test_ndvi_distinguishes_mines_years_and_excludes_invalid_pixels(self):
        kml_path = Path(self.upload_tmp) / "two.kml"
        polygons = []
        for fid, x in ((901, 100), (902, 102)):
            polygons.append(
                f"<Placemark><name>{fid}</name><Polygon><outerBoundaryIs><LinearRing><coordinates>"
                f"{x},17 {x+2},17 {x+2},21 {x},21 {x},17"
                "</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>"
            )
        kml_path.write_text(
            '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            + "".join(polygons) + "</Document></kml>", encoding="utf-8",
        )
        for year, nir, expected in (("2023", 3, 0.5), ("2024", 1, 0.0)):
            tif = self._make_constant_geo_tif()
            with rasterio.open(os.path.join(self.up_dir, tif), "r+") as dst:
                dst.nodata = -9999
                red = np.ones((4, 4), dtype=np.float32)
                red[:, 2:] = 3
                infrared = np.ones_like(red)
                infrared[:, :2] = nir
                infrared[:, 0] = [-9999, -1, 10, np.nan]
                valid = np.full((4, 4), 255, dtype=np.uint8)
                valid[2, 0] = 0
                dst.write(infrared, 4)
                dst.write(red, 3)
                dst.write_mask(valid)

            with patch("applications.api.analysis.spectral_vector_root", Path(self.upload_tmp)):
                status, body = self._post_spectral({
                    "list": [up_url + tif], "year": year, "index_type": "NDVI",
                    "band_map": {"NIR": 4, "RED": 3}, "kml_path": kml_path.name,
                })
            self.assertEqual(status, 200)
            stats = [
                {"fid": 901, "pixel_count": 4, "mean": expected},
                {"fid": 902, "pixel_count": 8, "mean": -0.5},
            ]
            self.assertEqual(body["data"]["records"][0]["fid_stats"], stats)
            latest = Analysis.query.filter_by(type=8).order_by(Analysis.id.desc()).first()
            meta = json.loads(latest.data)
            self.assertEqual(meta["year"], year)
            self.assertEqual(self._spectral_detail(latest.id)["fid_stats"], stats)
            self.assertEqual((meta["min"], meta["max"]), (-0.5, expected))
            self.assertAlmostEqual(meta["mean"], (4 * expected - 4) / 12)

    def test_ndvi_unions_overlapping_parts_of_one_mine_once(self):
        tif = self._make_constant_geo_tif()
        path = Path(self.upload_tmp) / tif
        from applications.interface.analysis import _mine_boundary_stats

        parts = [
            ("901", {"type": "Polygon", "coordinates": [
                [[x, 17], [x+2, 17], [x+2, 21], [x, 21], [x, 17]]
            ]})
            for x in (100, 101)
        ]
        values = np.full((4, 4), 0.5, dtype=np.float32)
        valid = np.ones_like(values, dtype=bool)
        with rasterio.open(path) as src, patch(
            "applications.interface.analysis.load_vector_features", return_value=parts
        ):
            result, status, count, stats = _mine_boundary_stats(src, path, values, valid, path)
            self.assertEqual((result.size, status, count), (12, "ok", 2))
            self.assertEqual(stats, [{"fid": 901, "pixel_count": 12, "mean": 0.5}])
            valid[:, :3] = False
            result, status, count, stats = _mine_boundary_stats(src, path, values, valid, path)
            self.assertEqual((result.size, status, count, stats), (0, "no_valid_pixels", 2, []))

    def test_spectral_history_filters_before_pagination_and_preserves_legacy(self):
        a = create_project({"name": "A", "region": "A"})["id"]
        b = create_project({"name": "B", "region": "B"})["id"]
        empty = create_project({"name": "C", "region": "C"})["id"]
        for meta in ({"project_id": a}, {}, {"project_id": b}):
            db.session.add(Analysis(type=8, data=json.dumps(meta)))
        db.session.commit()

        def history(**params):
            return self.client.get("/api/history/list", query_string={
                "type": "光谱指数计算", "page": 1, "limit": 1, **params,
            })

        self.assertEqual(history().get_json()["count"], 3)
        result = history(project_id=a).get_json()
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["data"][0]["data"]["project_id"], a)
        self.assertEqual(history(project_id=empty).get_json()["data"], [])
        self.assertEqual(history(project_id="bad").status_code, 400)
        self.assertEqual(history(project_id=999999).status_code, 404)

    def test_many_mines_keep_history_record_bounded_and_detail_readable(self):
        """Analysis.data 列长 2048：SQLite 不拦截超长，MySQL 严格模式直接 1406（实测 26 座即超限）。"""
        mines = 300
        project_id, item = self._make_project_mines(mines)
        status, body = self._post_spectral(
            {
                "project_id": project_id,
                "list": [item],
                "index_type": "NDVI",
                "year": "2024",
                "band_map": {"nir": 4, "red": 3},
            }
        )
        self.assertEqual((status, body["code"]), (200, 0))
        self._record_result_files(body["data"])

        latest = Analysis.query.filter_by(type=8).order_by(Analysis.id.desc()).first()
        meta = json.loads(latest.data)
        self.assertLessEqual(len(latest.data), MAX_RECORD_DATA_CHARS)
        self.assertNotIn("fid_stats", meta)
        self.assertNotIn("matched_fid_list", meta)
        self.assertEqual(meta["fid_count"], mines)

        detail = self._spectral_detail(latest.id)
        self.assertEqual(len(detail["fid_stats"]), mines)
        self.assertEqual([row["fid"] for row in detail["fid_stats"]], detail["matched_fid_list"])
        self.assertEqual([row["pixel_count"] for row in detail["fid_stats"]], [1] * mines)
        self.assertAlmostEqual(detail["fid_stats"][1]["mean"], 2 / 3, places=6)

        # 历史列表只带摘要，体积不随矿山数增长
        listing = self.client.get("/api/history/list", query_string={
            "type": "光谱指数计算", "project_id": project_id, "page": 1, "limit": 20,
        }).get_json()
        self.assertEqual((listing["count"], listing["data"][0]["data"]["fid_count"]), (1, mines))
        self.assertLess(len(json.dumps(listing)), 2000)

        # 旧数据迁移脚本同样经存储契约读取明细
        workbook_dir = Path(tempfile.mkdtemp(prefix="workbook-"))
        with patch("applications.project_hub.legacy_migration.generate_dir", self.generate_dir):
            summary = _sync_analysis_workbooks([latest], workbook_dir)
        self.assertEqual((summary["synced_rows"], summary["warnings"]), (mines, []))
        sheet = load_workbook(workbook_dir / "NDVI_2year.xlsx", data_only=True).active
        self.assertEqual(sheet.max_row - 1, mines)

    def test_spectral_record_summary_refuses_to_grow_past_column(self):
        with self.assertRaises(ValueError):
            spectral_record_data({"sync_warning": "x" * 3000}, [])

    def test_detail_file_write_failure_leaves_no_history_record(self):
        """明细写不进磁盘时不留历史记录，按统一失败收口，不出现有摘要无明细的半截记录。"""
        tif = self._make_constant_geo_tif("detail_fail")
        with patch("applications.interface.spectral_history.os.replace", side_effect=OSError("disk full")):
            status, body = self._post_spectral(
                {"list": [up_url + tif], "index_type": "NDVI", "band_map": {"nir": 4, "red": 3}}
            )
        self.assertEqual((status, body["code"]), (500, 1))
        self.assertEqual(Analysis.query.filter_by(type=8).count(), 0)

    def test_spectral_detail_reads_legacy_inline_and_tolerates_missing_file(self):
        corrupt = os.path.join(self.generate_dir, "spectral_ndvi_aaaaaaaaaaaa.stats.json")
        Path(corrupt).write_text("not json", encoding="utf-8")
        rows = [
            Analysis(type=8, data=json.dumps({
                "index_type": "NDVI", "matched_fid_list": [7],
                "fid_stats": [{"fid": 7, "mean": 0.25, "pixel_count": 4}],
            })),
            Analysis(type=8, data=json.dumps({
                "fid_count": 2, "fid_stats_file": "spectral_ndvi_0123456789ab.stats.json",
            })),
            Analysis(type=8, data=json.dumps({
                "fid_count": 1, "fid_stats_file": "spectral_ndvi_aaaaaaaaaaaa.stats.json",
            })),
            Analysis(type=8, data=json.dumps({"fid_count": 1, "fid_stats_file": "../../miner/yunnan.kml"})),
            Analysis(type=8, data="not json"),
            Analysis(type=1, data=json.dumps({"fid_stats": [{"fid": 1}]})),
        ]
        db.session.add_all(rows)
        db.session.commit()

        # 旧记录：明细内联在 data 里
        self.assertEqual(
            self._spectral_detail(rows[0].id),
            {"matched_fid_list": [7], "fid_stats": [{"fid": 7, "mean": 0.25, "pixel_count": 4}]},
        )
        # 明细文件丢失、损坏、文件名被改写、记录不是 JSON：一律空明细，不拼路径去读
        empty = {"matched_fid_list": [], "fid_stats": []}
        for row in rows[1:5]:
            self.assertEqual(self._spectral_detail(row.id), empty, msg=row.data)
        for invalid in (123, "bad", {"fid": 7}, [None], [{}], [{"fid": 7, "mean": "bad"}]):
            with self.subTest(invalid=invalid):
                Path(corrupt).write_text(json.dumps({"fid_stats": invalid}), encoding="utf-8")
                self.assertEqual(self._spectral_detail(rows[2].id), empty)
        # 别的类型的历史记录与不存在的记录号
        for record_id in (rows[5].id, 999999):
            resp = self.client.get(f"/api/history/spectral_stats/{record_id}")
            self.assertEqual((resp.status_code, resp.get_json()["code"]), (404, 1))

    FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "project-hub-v1"

    def _spectral_history_contract_scenario(self):
        """前后端共用的契约场景：项目 A 两座矿、无项目的独立计算、三种旧记录、空项目。"""
        a, item = self._make_project_mines(2, name="光谱历史示例项目 A")
        create_project({"name": "光谱历史示例项目 B", "region": "大理州"})
        empty = create_project({"name": "光谱历史示例项目 C", "region": "玉溪市"})["id"]
        for payload in (
            {"project_id": a, "list": [item], "index_type": "NDVI", "year": "2024", "band_map": {"nir": 4, "red": 3}},
            {"list": [up_url + self._make_constant_geo_tif("contract_standalone")],
             "index_type": "NDVI", "band_map": {"nir": 4, "red": 3}},
        ):
            status, body = self._post_spectral(payload)
            self.assertEqual((status, body["code"]), (200, 0))
            self._record_result_files(body["data"])
        for raw in ("{}", "not json", ""):
            db.session.add(Analysis(type=8, data=raw))
        db.session.commit()
        record = Analysis.query.filter_by(type=8).order_by(Analysis.id).first()

        listing = "/api/history/list?type=%s&page=1&limit=20" % quote("光谱指数计算")
        return {
            "spectral-history-project": self.client.get(f"{listing}&project_id={a}").get_json(),
            "spectral-history-empty": self.client.get(f"{listing}&project_id={empty}").get_json(),
            "spectral-history-invalid-project": self.client.get(f"{listing}&project_id=abc").get_json(),
            "spectral-history-missing-project": self.client.get(f"{listing}&project_id=999999").get_json(),
            "spectral-history-all": self.client.get(listing).get_json(),
            "spectral-detail": self.client.get(f"/api/history/spectral_stats/{record.id}").get_json(),
            "spectral-detail-missing": self.client.get("/api/history/spectral_stats/999999").get_json(),
        }

    def test_spectral_history_contract_matches_shared_fixtures(self):
        """前后端共用的契约样例：真实响应须与 tests/fixtures/project-hub-v1 逐字段一致。"""
        responses = self._spectral_history_contract_scenario()
        for name, response in responses.items():
            path = self.FIXTURE_DIR / f"{name}.json"
            self.assertTrue(path.exists(), msg=f"缺少契约样例 {path}")
            self.assertEqual(
                normalize_contract(response),
                json.loads(path.read_text(encoding="utf-8")),
                msg=name,
            )

    def test_project_index_uses_only_active_project_vector_and_writes_matching_fid(self):
        tif = self._make_constant_geo_tif("project_ndvi")
        project = create_project({"name": "Dali", "region": "Dali"})
        db.session.add(
            ProjectMineBinding(
                project_id=project["id"],
                mine_fid=9002,
                sort_order=0,
            )
        )
        storage_root = Path(tempfile.mkdtemp())
        self.temp_dirs.append(str(storage_root))
        relative = f"projects/{project['id']}/mines/1/mines.geojson"
        vector_path = storage_root / relative
        vector_path.parent.mkdir(parents=True)
        vector_path.write_text(
            json.dumps(
                {
                    "type": "FeatureCollection",
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {"FID_1": 9002},
                            "geometry": {
                                "type": "Polygon",
                                "coordinates": [[[100, 17], [104, 17], [104, 21], [100, 21], [100, 17]]],
                            },
                        }
                    ],
                }
            ),
            encoding="utf-8",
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
            )
        )
        db.session.commit()
        previous_root = os.environ.get("PROJECT_STORAGE_ROOT")
        os.environ["PROJECT_STORAGE_ROOT"] = str(storage_root)
        try:
            status, body = self._post_spectral(
                {
                    "project_id": project["id"],
                    "list": [{
                        "src": up_url + tif,
                        "raw_tiff_path": os.path.join(self.up_dir, tif),
                    }],
                    "index_type": "NDVI",
                    "year": "2024",
                    "band_map": {"nir": 4, "red": 3},
                }
            )
        finally:
            if previous_root is None:
                os.environ.pop("PROJECT_STORAGE_ROOT", None)
            else:
                os.environ["PROJECT_STORAGE_ROOT"] = previous_root

        self.assertEqual(status, 200)
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["data"]["routing"]["synced_fids"], [9002])
        latest = Analysis.query.filter_by(type=8).order_by(Analysis.id.desc()).first()
        self.assertEqual(json.loads(latest.data)["project_id"], project["id"])
        output = storage_root / f"projects/{project['id']}/outputs/indices/9002.json"
        payload = json.loads(output.read_text(encoding="utf-8"))
        # 系统计算的点带来源与周期（2026-12-02 指数序列口径，见 index_series）
        self.assertEqual(
            payload["ndvi"]["data"],
            [{"year": 2024, "year_end": 2024, "value": 0.5, "origin": "computed", "label": "2024"}],
        )


if __name__ == "__main__":
    unittest.main()
