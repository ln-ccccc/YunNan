"""推理 Worker 对「独立地物分类」任务的分发：走独立流水线、发布到历史、清理暂存目录；
项目推理任务不受影响。Worker 模块按既有测试的做法当独立脚本加载，存储与模型全部用假件。"""

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


def load_worker_module():
    module_path = Path(__file__).parent / "applications" / "inference" / "worker.py"
    spec = importlib.util.spec_from_file_location("inference_worker_standalone_test", module_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def standalone_payload(**overrides):
    payload = {
        "job_kind": "standalone_segmentation",
        "image_paths": ["/app/backend/static/upload/a.tif"],
        "image_count": 1,
        "display_names": ["a.tif"],
        "prehandle": 0,
        "denoise": 0,
        "requested_device": "auto",
    }
    payload.update(overrides)
    return payload


def completed_summary():
    return {
        "status": "completed",
        "job_kind": "standalone_segmentation",
        "total_images": 1,
        "total_tiles": 3,
        "failed_tiles": 0,
        "tile_errors": {},
        "images": [{"key": "000", "kind": "raster", "tiles": 3, "failed_tiles": 0,
                    "output_dir": "/runtime/x/out/000", "files": ["label.tif"]}],
    }


class TestWorkerStandaloneJobs(unittest.TestCase):
    def setUp(self):
        self.module = load_worker_module()
        self.resolution = types.SimpleNamespace(requested="auto", effective="cuda:0", fallback_reason=None, warnings=())
        self.resolver = Mock()
        self.resolver.resolve.return_value = self.resolution

    def _worker(self, temp_dir, **kwargs):
        worker = self.module.InferenceWorker(
            device_resolver=self.resolver,
            model_loader=Mock(return_value=object()),
            inference_fn=Mock(),
            pipeline_runner=Mock(return_value={"status": "completed"}),
            job_store=Mock(),
            runtime_root=Path(temp_dir),
            **kwargs,
        )
        worker.initialize()
        return worker

    @staticmethod
    def _job(payload, job_id="job-standalone-1", cancel_requested=False):
        return types.SimpleNamespace(
            id=job_id,
            status="running",
            cancel_requested=cancel_requested,
            request_payload_json=json.dumps(payload),
        )

    def test_standalone_job_runs_standalone_pipeline_publishes_and_cleans(self):
        runner = Mock(return_value=completed_summary())
        publisher = Mock(return_value={"records": 1, "display_results": [{"label_tif": "/api/x"}]})
        payload = standalone_payload(prehandle=4, denoise=3)
        with tempfile.TemporaryDirectory() as temp_dir:
            worker = self._worker(temp_dir, standalone_runner=runner, standalone_result_publisher=publisher)

            worker.run_job(self._job(payload))

        runner.assert_called_once()
        call = runner.call_args.kwargs
        self.assertEqual(call["payload"], payload)
        self.assertEqual(call["tile_runner"], worker._tile_runner)
        self.assertFalse(call["work_dir"].exists(), "发布完成后暂存目录清理")
        publisher.assert_called_once_with("job-standalone-1", payload, runner.return_value, effective_device="cuda:0")
        worker.pipeline_runner.assert_not_called()
        finish = worker.job_store.finish_job
        finish.assert_called_once()
        kwargs = finish.call_args.kwargs
        self.assertEqual(kwargs["status"], "succeeded")
        self.assertEqual(kwargs["effective_device"], "cuda:0")
        self.assertEqual(kwargs["result"]["display_results"], [{"label_tif": "/api/x"}])
        self.assertEqual(kwargs["result"]["records"], 1)

    def test_partial_failure_is_published_with_its_own_status(self):
        summary = completed_summary()
        summary.update(status="partial_failed", failed_tiles=1)
        runner = Mock(return_value=summary)
        publisher = Mock(return_value={"records": 1, "display_results": []})
        with tempfile.TemporaryDirectory() as temp_dir:
            worker = self._worker(temp_dir, standalone_runner=runner, standalone_result_publisher=publisher)

            worker.run_job(self._job(standalone_payload()))

        publisher.assert_called_once()
        self.assertEqual(worker.job_store.finish_job.call_args.kwargs["status"], "partial_failed")

    def test_failed_pipeline_is_not_published_and_reports_error(self):
        runner = Mock(side_effect=RuntimeError("切片读取失败"))
        publisher = Mock()
        with tempfile.TemporaryDirectory() as temp_dir:
            worker = self._worker(temp_dir, standalone_runner=runner, standalone_result_publisher=publisher, keep_failed_workdir=False)

            worker.run_job(self._job(standalone_payload()))

        publisher.assert_not_called()
        kwargs = worker.job_store.finish_job.call_args.kwargs
        self.assertEqual(kwargs["status"], "failed")
        self.assertIn("切片读取失败", kwargs["error_message"])
        self.assertNotIn("project", kwargs["result"] if kwargs.get("result") else {})

    def test_cancelled_before_publish_does_not_write_history(self):
        runner = Mock(return_value=completed_summary())
        publisher = Mock()
        job = self._job(standalone_payload())
        with tempfile.TemporaryDirectory() as temp_dir:
            worker = self._worker(temp_dir, standalone_runner=runner, standalone_result_publisher=publisher)

            def mark_cancelled(_job):
                job.cancel_requested = True

            worker.job_store.refresh_job.side_effect = mark_cancelled
            worker.run_job(job)

        publisher.assert_not_called()
        self.assertEqual(worker.job_store.finish_job.call_args.kwargs["status"], "cancelled")

    def test_project_job_never_touches_standalone_runner(self):
        runner = Mock()
        publisher = Mock()
        payload = {"old_tif_path": "old.tif", "new_tif_path": "new.tif", "kml_path": "roi.kml",
                   "output_root": "outputs", "project_id": 7, "mine_fids": [1]}
        with tempfile.TemporaryDirectory() as temp_dir:
            worker = self._worker(temp_dir, standalone_runner=runner, standalone_result_publisher=publisher)

            worker.run_job(self._job(payload, job_id="job-project-1"))

        runner.assert_not_called()
        publisher.assert_not_called()
        worker.pipeline_runner.assert_called_once()

    def test_default_runner_passes_payload_fields_to_pipeline(self):
        payload = standalone_payload(prehandle=2, denoise=5)
        with tempfile.TemporaryDirectory() as temp_dir, patch(
            "applications.inference.standalone.run_standalone_segmentation", return_value=completed_summary()
        ) as pipeline:
            worker = self._worker(temp_dir, standalone_result_publisher=Mock(return_value={"records": 1, "display_results": []}))

            worker.run_job(self._job(payload))

        pipeline.assert_called_once()
        kwargs = pipeline.call_args.kwargs
        self.assertEqual(kwargs["image_paths"], payload["image_paths"])
        self.assertEqual((kwargs["prehandle"], kwargs["denoise"]), (2, 5))
        self.assertEqual(kwargs["device"], "auto")
        self.assertFalse(Path(kwargs["work_dir"]).exists(), "发布完成后暂存目录清理")


if __name__ == "__main__":
    unittest.main()
