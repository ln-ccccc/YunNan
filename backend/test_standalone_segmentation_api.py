import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications import create_app
from applications.extensions import db
from applications.inference.jobs import (
    STANDALONE_JOB_KIND,
    create_job,
    normalize_standalone_request,
    serialize_job,
)
from applications.interface.standalone_results import publish_standalone_results
from applications.models.analysis import Analysis
from applications.models.inference_job import InferenceJob


def _write_png(path: Path) -> None:
    import cv2
    import numpy as np

    image = np.zeros((64, 48, 3), dtype=np.uint8)
    image[:, :, 1] = 200
    cv2.imwrite(str(path), image)


class TestStandaloneSegmentationAPI(unittest.TestCase):
    """解译平台「独立地物分类」：接口只创建任务，成果经历史记录提供，删除历史时清理文件。"""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.upload_root = self.root / "uploads"
        self.upload_root.mkdir()
        self.picture = self.upload_root / f"{uuid.uuid4()}.png"
        _write_png(self.picture)
        self.out_root = self.root / "standalone_out"
        self.previous_storage_root = os.environ.get("PROJECT_STORAGE_ROOT")
        os.environ["PROJECT_STORAGE_ROOT"] = str(self.root / "project_storage")

        self.app = create_app("testing")
        self.app.config.update(
            UPLOADED_PHOTOS_DEST=str(self.upload_root),
            STANDALONE_OUTPUT_ROOT=str(self.out_root),
            PROPAGATE_EXCEPTIONS=True,
        )
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        self._login()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()
        if self.previous_storage_root is None:
            os.environ.pop("PROJECT_STORAGE_ROOT", None)
        else:
            os.environ["PROJECT_STORAGE_ROOT"] = self.previous_storage_root
        self.temp_dir.cleanup()

    def _login(self):
        from applications.auth.service import sync_admin_from_env

        self.app.config["ADMIN_USERNAME"] = "admin"
        self.app.config["ADMIN_PASSWORD"] = "Secret123!"
        sync_admin_from_env()
        response = self.client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "Secret123!"},
        )
        self.assertEqual(response.status_code, 200)

    @staticmethod
    def _json(response):
        return json.loads(response.data.decode("utf-8"))

    @staticmethod
    def _payload(**overrides):
        payload = {
            "model_path": "mmseg:cc-ln/CUGRS",
            "list": [],
            "prehandle": 0,
            "denoise": 0,
        }
        payload.update(overrides)
        return payload

    # ---------- 接口：创建任务 ----------

    def test_picture_list_creates_standalone_job(self):
        response = self.client.post(
            "/api/analysis/semantic_segmentation",
            json=self._payload(
                list=[f"/_uploads/photos/{self.picture.name}"],
                prehandle=2,
                denoise=5,
            ),
        )

        self.assertEqual(response.status_code, 201)
        data = self._json(response)["data"]
        self.assertEqual(data["mode"], "standalone")
        job = data["job"]
        self.assertEqual(job["status"], "queued")
        self.assertIsNone(job["project_id"])
        self.assertEqual(job["request"]["job_kind"], STANDALONE_JOB_KIND)
        self.assertEqual(job["request"]["image_count"], 1)
        self.assertEqual(job["request"]["prehandle"], 2)
        self.assertEqual(job["request"]["denoise"], 5)
        self.assertEqual(job["request"]["display_names"], [self.picture.name])
        self.assertEqual(0.5, job["request"]["tile_overlap"], "请求没指定切片重叠率时用实验定下的默认值")
        self.assertNotIn("image_paths", job["request"])
        self.assertNotIn(str(self.upload_root), json.dumps(job))
        stored = json.loads(InferenceJob.query.one().request_payload_json)
        self.assertEqual(stored["image_paths"], [str(self.picture.resolve())])
        self.assertEqual(stored["output_root"], str(self.out_root.resolve()))

    def test_list_item_as_object_with_src_is_accepted(self):
        response = self.client.post(
            "/api/analysis/semantic_segmentation",
            json=self._payload(list=[{"src": f"/_uploads/photos/{self.picture.name}"}]),
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(self._json(response)["data"]["job"]["request"]["image_count"], 1)

    def test_rejects_unusable_images_without_creating_jobs(self):
        cases = [
            (self._payload(list=[]), "请上传图片"),
            (self._payload(list=["/_uploads/photos/missing.png"]), "不存在"),
            (self._payload(list=["/../etc/passwd"]), "不合法"),
            (self._payload(list=["notes.txt"]), "不合法"),
            (self._payload(list=[f"/_uploads/photos/{self.picture.name}"], prehandle=3), "参数异常"),
            (self._payload(list=[f"/_uploads/photos/{self.picture.name}"], denoise=2), "参数异常"),
            (self._payload(list=[f"/_uploads/photos/{self.picture.name}"], model_path="other"), "仅支持"),
        ]
        for payload, expected in cases:
            with self.subTest(expected=expected):
                response = self.client.post("/api/analysis/semantic_segmentation", json=payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn(expected, self._json(response)["msg"])
        self.assertEqual(InferenceJob.query.count(), 0)

    def test_tile_overlap_accepts_known_ratios_and_rejects_others(self):
        base = {"image_paths": [str(self.picture)]}
        for value, expected in ((None, 0.5), ("", 0.5), (0, 0.0), ("0.25", 0.25), (0.5, 0.5)):
            request = normalize_standalone_request({**base, "tile_overlap": value}, upload_root=self.upload_root, output_root=self.out_root)
            self.assertEqual(expected, request["tile_overlap"], repr(value))
        for value in (0.4, "abc", [0.5]):
            with self.assertRaises(ValueError, msg=repr(value)):
                normalize_standalone_request({**base, "tile_overlap": value}, upload_root=self.upload_root, output_root=self.out_root)

    def test_normalizer_rejects_paths_outside_upload_root(self):
        outside = self.root / "outside.png"
        _write_png(outside)
        with self.assertRaises(ValueError):
            normalize_standalone_request(
                {"image_paths": [str(outside)]},
                upload_root=self.upload_root,
                output_root=self.out_root,
            )
        with self.assertRaises(ValueError):
            normalize_standalone_request(
                {"image_paths": []}, upload_root=self.upload_root, output_root=self.out_root
            )

    # ---------- 发布：历史记录 + 成果文件 ----------

    def _publish(self, job_id=None, image_count=1, **payload_overrides):
        """模拟 Worker 流水线的产出：在暂存目录里放好成果文件，再走真实发布函数。"""
        job_id = job_id or str(uuid.uuid4())
        work = self.root / "work" / job_id
        images = []
        for index in range(image_count):
            out_dir = work / "out" / f"{index:03d}"
            out_dir.mkdir(parents=True)
            names = ["label.tif", "overlay.tif", "preview.jpg", "source.jpg", "result.json"]
            for name in names:
                (out_dir / name).write_bytes(f"{job_id}-{index}-{name}".encode("utf-8"))
            images.append(
                {
                    "key": out_dir.name,
                    "display_name": f"{uuid.uuid4()}.tif",
                    "kind": "raster",
                    "width": 2400,
                    "height": 1300,
                    "crs": "EPSG:4326",
                    "tiles": 6,
                    "failed_tiles": 0,
                    "output_dir": str(out_dir),
                    "files": names,
                    "class_ratio_percent": {"grassland": 50.0, "forest": 50.0},
                }
            )
        payload = {
            "job_kind": STANDALONE_JOB_KIND,
            "image_paths": [f"/uploads/{uuid.uuid4()}.tif" for _ in range(image_count)],
            "display_names": [f"大理影像-{index}.tif" for index in range(image_count)],
            "prehandle": 0,
            "denoise": 3,
            "requested_device": "auto",
        }
        payload.update(payload_overrides)
        summary = {
            "status": "completed",
            "job_kind": STANDALONE_JOB_KIND,
            "total_images": image_count,
            "total_tiles": 6 * image_count,
            "failed_tiles": 0,
            "tile_errors": {},
            "images": images,
        }
        publication = publish_standalone_results(
            job_id, payload, summary, effective_device="cuda:0", output_root=self.out_root
        )
        return job_id, publication

    def test_publish_registers_history_and_serves_files(self):
        job_id, publication = self._publish()

        self.assertEqual(publication["records"], 1)
        entry = publication["display_results"][0]
        self.assertEqual(entry["label_tif"], f"/api/analysis/standalone_output/{job_id}/000/label.tif")
        record = Analysis.query.one()
        self.assertEqual(record.type, 3)
        self.assertEqual(record.checked, "0,3")
        self.assertEqual(record.after_img, f"/api/analysis/standalone_output/{job_id}/000/preview.jpg")
        self.assertEqual(record.before_img, f"/api/analysis/standalone_output/{job_id}/000/source.jpg")
        data = json.loads(record.data)["standalone"]
        self.assertEqual(data["name"], "大理影像-0.tif")
        self.assertEqual(data["job_id"], job_id)
        self.assertEqual(data["device"], "cuda:0")
        self.assertEqual(data["files"]["label"], entry["label_tif"])
        self.assertEqual(data["class_ratio_percent"], {"grassland": 50.0, "forest": 50.0})
        self.assertLessEqual(len(record.data), 2048)

        # 文件可取回，且必须登录
        with self.client.get(entry["label_tif"]) as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, f"{job_id}-0-label.tif".encode("utf-8"))
        anonymous = self.app.test_client()
        self.assertEqual(anonymous.get(entry["label_tif"]).status_code, 401)

        # 历史列表能看到这条记录
        listing = self.client.get("/api/history/list?type=地物分类&page=1&limit=10")
        self.assertEqual(listing.status_code, 200)
        body = self._json(listing)
        self.assertEqual(body["count"], 1)
        self.assertEqual(body["data"][0]["after_img"], record.after_img)
        self.assertEqual(body["data"][0]["data"]["standalone"]["name"], "大理影像-0.tif")

    def test_output_route_rejects_bad_paths_and_missing_files(self):
        job_id, _ = self._publish()
        base = f"/api/analysis/standalone_output/{job_id}"
        self.assertEqual(self.client.get(f"{base}/000/nothing.png").status_code, 404)
        self.assertIn(self.client.get(f"{base}/000/..%2F000%2Fpreview.png").status_code, (400, 404))
        self.assertEqual(
            self.client.get(f"/api/analysis/standalone_output/not-a-uuid/000/preview.png").status_code, 400
        )
        self.assertIn(self.client.get(f"{base}/000/").status_code, (400, 404))
        # 其它任务的目录不能借本任务编号访问
        self.assertIn(self.client.get(f"{base}/.hidden/preview.png").status_code, (400, 404))

    def test_removing_history_deletes_outputs_once_no_record_references_them(self):
        job_id, _ = self._publish(image_count=2)
        self.assertTrue((self.out_root / job_id).is_dir())

        records = Analysis.query.order_by(Analysis.id).all()
        response = self.client.delete("/api/history/removeOne", json={"id": records[0].id})
        self.assertEqual(response.status_code, 200)
        # 同一任务的另一条记录还在，成果目录必须保留
        self.assertTrue((self.out_root / job_id).is_dir())

        self.client.delete("/api/history/removeOne", json={"id": records[1].id})
        self.assertFalse((self.out_root / job_id).exists())
        self.assertEqual(list(self.out_root.glob(f".{job_id}.*")), [], "暂存目录不得残留")

    def test_clear_by_type_removes_outputs(self):
        job_id, _ = self._publish()
        response = self.client.delete("/api/history/clearByType", json={"type": "地物分类"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._json(response)["data"]["removed"], 1)
        self.assertFalse((self.out_root / job_id).exists())

    def test_publisher_refuses_incomplete_results_and_leaves_no_final_dir(self):
        job_id = str(uuid.uuid4())
        with self.assertRaises(ValueError):
            publish_standalone_results(job_id, {"job_kind": "kml_roi"}, {"images": []}, output_root=self.out_root)

        work = self.root / "work" / job_id / "out" / "000"
        work.mkdir(parents=True)
        summary = {
            "images": [
                {"key": "000", "kind": "picture", "tiles": 1, "failed_tiles": 0, "output_dir": str(work), "files": ["preview.png"]}
            ]
        }
        payload = {"job_kind": STANDALONE_JOB_KIND, "image_paths": [str(self.picture)], "display_names": []}
        with self.assertRaises(FileNotFoundError):
            publish_standalone_results(job_id, payload, summary, output_root=self.out_root)
        self.assertEqual(list(self.out_root.iterdir()), [])
        self.assertEqual(Analysis.query.count(), 0)

    # ---------- 任务序列化：站内成果地址保留，物理路径不外泄 ----------

    def test_serialize_job_keeps_standalone_urls_but_drops_paths(self):
        job_id = str(uuid.uuid4())
        url = f"/api/analysis/standalone_output/{job_id}/000/label.tif"
        job = create_job(
            {
                "job_kind": STANDALONE_JOB_KIND,
                "image_paths": ["/app/backend/static/upload/x.tif"],
                "image_count": 1,
                "display_names": ["x.tif"],
                "prehandle": 4,
                "denoise": 0,
                "output_root": "/app/miner/change_matrix_outputs/standalone",
            }
        )
        job.result_json = json.dumps(
            {"display_results": [{"label_tif": url, "output_dir": "/runtime/x"}], "status": "completed"}
        )

        public = serialize_job(job)

        self.assertEqual(public["request"]["job_kind"], STANDALONE_JOB_KIND)
        self.assertEqual(public["request"]["display_names"], ["x.tif"])
        self.assertNotIn("image_paths", public["request"])
        self.assertNotIn("output_root", public["request"])
        self.assertEqual(public["result"]["display_results"][0]["label_tif"], url)
        self.assertNotIn("output_dir", public["result"]["display_results"][0])


if __name__ == "__main__":
    unittest.main()
