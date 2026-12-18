"""R08 第一轮验收缺陷回归：批量 ID、PATCH 生命周期、归档只读、字段校验、快照导入、CSV 公式注入。"""
import csv
import json
import os
import sys
import unittest

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

import test_project_api
from applications.extensions import db
from applications.models.project import Project, ProjectActivityLog, ProjectBackupRecord, ProjectMineBinding


class TestR08ProjectValidation(test_project_api.TestProjectAPI):
    """复用 TestProjectAPI 的夹具（临时存储、登录），基类用例在文件末尾置空不重复执行。"""

    def setUp(self):
        super().setUp()
        self.login_as_admin()

    def _make(self, name="R08项目", **extra):
        response = self.client.post("/api/projects", json={"name": name, **extra})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        return response.get_json()["data"]["id"]

    def _status(self, project_id):
        db.session.expire_all()
        return db.session.get(Project, project_id).status

    # EM-04
    def test_batch_ids_reject_non_integers_without_side_effects(self):
        pid = self._make()
        for path in ("archive", "delete"):
            for bad in (1.5, True, str(pid), -1, 0, None):
                response = self.client.post(
                    f"/api/projects/batch/{path}", json={"project_ids": [pid, bad]}
                )
                self.assertEqual(response.status_code, 400, (path, bad))
                self.assertIn("project_ids", response.get_json()["msg"])
        self.assertEqual(self._status(pid), "draft")
        ok = self.client.post("/api/projects/batch/archive", json={"project_ids": [pid]})
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self._status(pid), "archived")

    # EM-06
    def test_boundary_with_projected_coordinates_is_rejected(self):
        from applications.project_hub.spatial_service import _extract_vector

        def geojson(x, y, d=0.004):
            ring = [[x, y], [x + d, y], [x + d, y + d], [x, y + d], [x, y]]
            return json.dumps({"type": "FeatureCollection", "features": [{
                "type": "Feature", "properties": {"FID": 1},
                "geometry": {"type": "Polygon", "coordinates": [ring]}}]}).encode("utf-8")

        for x, y in ((537000.0, 2836000.0), (100.0, 95.0), (999.0, 25.0)):
            with self.assertRaises(ValueError, msg=(x, y)) as caught:
                _extract_vector("mine.geojson", geojson(x, y))
            self.assertIn("经纬度范围", str(caught.exception))
        ok = _extract_vector("mine.geojson", geojson(100.34, 25.64))
        self.assertEqual(len(ok["features"]), 1)
        invalid = json.loads(geojson(100.34, 25.64))
        invalid["features"][0]["geometry"]["coordinates"][0][2][0] = float("nan")
        with self.assertRaises(ValueError):
            _extract_vector("mine.geojson", json.dumps(invalid))
        projected = json.loads(geojson(537000.0, 2836000.0, 100.0))
        projected["crs"] = {"type": "name", "properties": {"name": "EPSG:32647"}}
        normalized = _extract_vector("mine.geojson", json.dumps(projected))
        west, south, east, north = normalized["bounds"]
        self.assertTrue(99 < west < east < 100 and 25 < south < north < 26)

    # EM-16
    def test_patch_status_cannot_change_lifecycle(self):
        pid = self._make()
        self.client.post(f"/api/projects/{pid}/archive", json={})
        response = self.client.patch(f"/api/projects/{pid}", json={"status": "active"})
        self.assertEqual(response.status_code, 400)  # 归档项目只读
        self.assertEqual(self._status(pid), "archived")
        pid2 = self._make("活动项目")
        # 编辑表单改成"已归档"：明确拒绝，不绕过归档服务，也不部分写入
        response = self.client.patch(
            f"/api/projects/{pid2}", json={"status": "archived", "remark": "编辑表单回传"}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self._status(pid2), "draft")
        self.assertNotEqual(db.session.get(Project, pid2).remark, "编辑表单回传")
        # 草稿/进行中/已完成之间仍可在编辑表单里切换
        response = self.client.patch(f"/api/projects/{pid2}", json={"status": "active"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._status(pid2), "active")

    # EM-05
    def test_archived_project_rejects_rename_and_mines(self):
        pid = self._make()
        self.client.put(f"/api/projects/{pid}/mines", json={"mines": [{"mine_fid": 1}]})
        self.client.post(f"/api/projects/{pid}/archive", json={})
        self.assertEqual(
            self.client.patch(f"/api/projects/{pid}", json={"name": "改名"}).status_code, 400
        )
        response = self.client.put(f"/api/projects/{pid}/mines", json={"mines": [{"mine_fid": 2}]})
        self.assertEqual(response.status_code, 400)
        self.assertIn("归档", response.get_json()["msg"])
        db.session.expire_all()
        self.assertEqual(db.session.get(Project, pid).name, "R08项目")
        self.assertEqual([m.mine_fid for m in db.session.get(Project, pid).mines], [1])

    # EM-01
    def test_patch_rejects_blank_name(self):
        pid = self._make()
        for bad in ("", "   ", None):
            response = self.client.patch(f"/api/projects/{pid}", json={"name": bad})
            self.assertEqual(response.status_code, 400, bad)
        self.assertEqual(db.session.get(Project, pid).name, "R08项目")

    # EM-02 / EM-03
    def test_name_length_and_year_validation(self):
        pid = self._make()
        cases = [
            {"name": "长" * 256},
            {"name": "x", "monitor_start_year": "abc"},
            {"name": "x", "monitor_start_year": 1969},
            {"name": "x", "monitor_end_year": 2101},
            {"name": "x", "monitor_start_year": 1.5},
            {"name": "x", "monitor_start_year": True},
        ]
        for body in cases:
            self.assertEqual(self.client.post("/api/projects", json=body).status_code, 400, body)
            self.assertEqual(
                self.client.patch(f"/api/projects/{pid}", json=body).status_code, 400, body
            )
        self.assertEqual(
            self.client.patch(f"/api/projects/{pid}", json={"name": "长" * 255}).status_code, 200
        )
        ok = self.client.patch(
            f"/api/projects/{pid}", json={"monitor_start_year": "2020", "monitor_end_year": 2024}
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(db.session.get(Project, pid).monitor_start_year, 2020)
        bad_order = self.client.patch(f"/api/projects/{pid}", json={"monitor_start_year": 2030})
        self.assertEqual(bad_order.status_code, 400)

    def test_project_detail_text_limits_apply_before_any_write(self):
        region = "滇" * 255
        manager = "𠮷" * 255
        remark = "云" * 21845  # 65,535 个 UTF-8 字节
        pid = self._make(region=region, manager=manager, remark=remark)
        url = f"/api/projects/{pid}"
        baseline = (Project.query.count(), ProjectActivityLog.query.count())
        for field, value, message in (
            ("region", region + "市", "区域"),
            ("manager", manager + "人", "负责人"),
            ("remark", remark + "a", "备注"),
        ):
            with self.subTest(field=field):
                for response in (
                    self.client.post("/api/projects", json={"name": "超长", field: value}),
                    self.client.patch(url, json={"name": "不得部分写入", field: value}),
                ):
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(message, response.get_json()["msg"])
                self.assertEqual((Project.query.count(), ProjectActivityLog.query.count()), baseline)
                db.session.expire_all()
                row = db.session.get(Project, pid)
                self.assertEqual((row.name, row.region, row.manager, row.remark), ("R08项目", region, manager, remark))
        cleared = self.client.patch(url, json={"manager": None, "region": "", "remark": None})
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.get_json()["data"]["region"], "")
        self.assertIsNone(cleared.get_json()["data"]["manager"])
        self.assertIsNone(cleared.get_json()["data"]["remark"])

    def test_mines_put_validates_fids(self):
        pid = self._make()
        for mines in (
            [{"mine_fid": "x"}], [{"mine_fid": 1}, {"mine_fid": 1}],
            [{"mine_fid": 1.5}], [{"mine_fid": True}], [{"mine_fid": 0}],
            [{"mine_fid": 1, "mine_name_snapshot": "n" * 256}], ["bad"],
        ):
            response = self.client.put(f"/api/projects/{pid}/mines", json={"mines": mines})
            self.assertEqual(response.status_code, 400, mines)
        self.assertEqual(ProjectMineBinding.query.filter_by(project_id=pid).count(), 0)

    # EM-08
    def _manifest(self, name="导入项目", mines=None, **summary):
        return {
            "snapshot_version": 1,
            "summary": {"name": name, **summary},
            "mines": mines if mines is not None else [{"mine_fid": 1}],
            "datasets": [], "exports": [], "activities": [],
        }

    def test_snapshot_import_validation(self):
        pid = self._make()
        bad = [
            self._manifest(name="n" * 1000),
            self._manifest(region="区" * 256),
            self._manifest(manager="人" * 256),
            self._manifest(remark="云" * 21846),
            self._manifest(mines=[{"mine_fid": "x"}]),
            self._manifest(mines=[{"mine_fid": 1}, {"mine_fid": 1}]),
            self._manifest(monitor_start_year="abc"),
            self._manifest(monitor_start_year=2030, monitor_end_year=2020),
        ]
        for manifest in bad:
            response = self.client.post(
                f"/api/projects/{pid}/backups/import", json={"manifest": manifest}
            )
            # 沿用导入接口既有契约：内容不合法为 422（客户端错误，非 500）
            self.assertEqual(response.status_code, 422, manifest)
        db.session.expire_all()
        self.assertEqual(db.session.get(Project, pid).name, "R08项目")
        self.assertEqual(ProjectMineBinding.query.filter_by(project_id=pid).count(), 0)
        ok = self.client.post(
            f"/api/projects/{pid}/backups/import", json={"manifest": self._manifest()}
        )
        self.assertEqual(ok.status_code, 200, ok.get_data(as_text=True))

    def test_restore_rejects_oversized_project_details_before_applying_snapshot(self):
        pid = self._make(region="原区域")
        response = self.client.post(f"/api/projects/{pid}/backups", json={"scope": "metadata_index"})
        self.assertEqual(response.status_code, 200)
        backup_id = response.get_json()["data"]["id"]
        backup = db.session.get(ProjectBackupRecord, backup_id)
        path = self.storage_root / backup.manifest_path
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["summary"]["region"] = "区" * 256
        path.write_text(json.dumps(manifest), encoding="utf-8")
        before = ProjectActivityLog.query.count()
        response = self.client.post(f"/api/projects/{pid}/backups/{backup_id}/restore", json={})
        self.assertEqual(response.status_code, 422)
        self.assertIn("区域", response.get_json()["msg"])
        db.session.expire_all()
        self.assertEqual(db.session.get(Project, pid).region, "原区域")
        self.assertEqual(ProjectActivityLog.query.count(), before)

    # EM-07
    def test_csv_export_neutralizes_formulas(self):
        pid = self._make("=项目")
        names = ["=1+1", "@SUM(A1)", "+1", "-1", "普通"]
        self.client.put(
            f"/api/projects/{pid}/mines",
            json={"mines": [
                {"mine_fid": i + 1, "mine_name_snapshot": n} for i, n in enumerate(names)
            ]},
        )
        response = self.client.post(f"/api/projects/{pid}/exports", json={"format": "csv"})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        export_id = response.get_json()["data"]["id"]
        files = list(self._export_root(pid, export_id).rglob("*.csv"))
        self.assertEqual(len(files), 1)
        with open(files[0], encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.reader(handle))
        self.assertEqual([r[3] for r in rows[1:]], ["'" + n if n != "普通" else n for n in names])
        self.assertEqual(rows[1][1], "'=项目")
        self.assertEqual(rows[1][2], "1")  # 数字列不受影响

    def test_csv_safe_cell_handles_control_prefixes_and_numbers(self):
        from applications.project_hub.exports import _csv_safe_cell

        self.assertEqual(_csv_safe_cell("\tx"), "'\tx")
        self.assertEqual(_csv_safe_cell("\rx"), "'\rx")
        self.assertEqual(_csv_safe_cell(-5), -5)
        self.assertEqual(_csv_safe_cell(2024), 2024)
        self.assertEqual(_csv_safe_cell(""), "")
        self.assertIsNone(_csv_safe_cell(None))


for _name in dir(test_project_api.TestProjectAPI):
    if _name.startswith("test_") and _name not in vars(TestR08ProjectValidation):
        setattr(TestR08ProjectValidation, _name, None)

if __name__ == "__main__":
    unittest.main()
