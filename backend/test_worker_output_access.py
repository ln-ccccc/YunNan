"""推理 Worker 以非 root 运行时，项目的输出目录必须先由后端放开（2026-12-03 生产实测的第二个缺陷）。

发布 7839647 后在生产用真实 GPU 验证：模型跑完了，发布阶段 PUBLISH_DIR_NOT_WRITABLE——解译平台的项目路径
建任务时没有放开输出目录（只有 Miner 的数据集流程有），而且只放开 outputs 与 outputs/inference 两级
对成熟项目不够：它们的 change_matrix、classification-results 等子目录是 Worker 改成非 root 之前
留下的 root 属主目录，发布同样要写。

这组用例断言的是 Unix 权限位，要在 Linux 容器里跑（Windows 上 chmod 只能切只读位）。
"""

import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from applications.inference import interpretation
from applications.project_hub import worker_output_access
from applications.project_hub.worker_output_access import ensure_worker_writable_output_dirs


def mode(path):
    return path.stat().st_mode & 0o777


def close_up(path):
    """把目录或文件还原成 root 建出来的默认样子（目录 755、文件 644）。"""
    os.chmod(path, 0o755 if path.is_dir() else 0o644)


class EnsureWorkerWritableOutputDirsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="worker-output-access-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_new_project_gets_prepared_dirs_and_nothing_else(self):
        project_root = self.root / "projects" / "9"
        self.assertTrue(ensure_worker_writable_output_dirs(project_root))
        outputs = project_root / "outputs"
        self.assertEqual(mode(outputs), 0o777)
        self.assertEqual(mode(outputs / "inference"), 0o777)
        self.assertEqual(mode(outputs / "change_matrix"), 0o777)
        # 其余子目录由 Worker 自己建（outputs 已放开），这里不预建
        self.assertEqual(["change_matrix", "inference"], sorted(item.name for item in outputs.iterdir()))

    def test_existing_dirs_left_by_a_root_worker_are_opened(self):
        project_root = self.root / "projects" / "10"
        outputs = project_root / "outputs"
        names = ("inference", "change_matrix", "classification-results", "overlap", "stats", "indices")
        for name in names:
            (outputs / name).mkdir(parents=True)
            close_up(outputs / name)
        close_up(outputs)
        self.assertTrue(ensure_worker_writable_output_dirs(project_root))
        for name in names[:-1]:
            self.assertEqual(mode(outputs / name), 0o777, name)
        self.assertEqual(mode(outputs / "indices"), 0o755, "光谱指数目录不是 Worker 写的，不动")

    def test_mine_directories_of_this_job_are_opened_including_files(self):
        project_root = self.root / "projects" / "10"
        outputs = project_root / "outputs"
        fid_dir = outputs / "inference" / "696"
        revisions = fid_dir / "revisions"
        revisions.mkdir(parents=True)
        label = fid_dir / "696+2023_label.tif"
        label.write_bytes(b"label")
        stats = revisions / "0.stats.json"
        stats.write_text("{}", encoding="utf-8")
        other = outputs / "inference" / "713"
        other.mkdir()
        untouched = outputs / "inference" / "555"
        untouched.mkdir()
        for path in (outputs, outputs / "inference", fid_dir, revisions, other, untouched, label, stats):
            close_up(path)

        ensure_worker_writable_output_dirs(project_root, fids=[696, "713", 999])

        # 旧成果目录与文件都要能被 Worker 删掉、替换掉：发布时把旧目录改名备份，成功后删除
        self.assertEqual((mode(fid_dir), mode(revisions), mode(label), mode(stats)), (0o777, 0o777, 0o666, 0o666))
        self.assertEqual(mode(other), 0o777)
        self.assertEqual(mode(untouched), 0o755, "没点名的矿山不动")

    def test_chmod_failure_is_reported_not_raised(self):
        project_root = self.root / "projects" / "9"
        keep = project_root / "outputs" / "inference" / "keep.txt"
        keep.parent.mkdir(parents=True)
        keep.write_text("x", encoding="utf-8")
        with mock.patch("os.chmod", side_effect=OSError(errno.EPERM, "denied")):
            # 不抛异常：预备失败不阻塞任务创建，发布期由 PUBLISH_DIR_NOT_WRITABLE 给出明确错误
            self.assertFalse(ensure_worker_writable_output_dirs(project_root))
        self.assertTrue(keep.exists())


class GeoViewInterpretationPreparesOutputDirsTest(unittest.TestCase):
    """解译平台"从项目进入地物分类"建任务时，也要放开输出目录（2026-12-03 生产实测漏掉的就是这条路径）。"""

    def test_geoview_project_path_opens_output_dirs_for_the_matched_mines(self):
        with tempfile.TemporaryDirectory(prefix="geoview-interpretation-") as temp:
            root = Path(temp)
            upload = root / "uploads" / "a.tif"
            upload.parent.mkdir()
            upload.write_bytes(b"tif")
            vector = root / "projects" / "10" / "mines" / "17" / "mines.geojson"
            vector.parent.mkdir(parents=True)
            vector.write_text("{}", encoding="utf-8")
            scope = {"mode": "project", "project_id": 10, "matched_fids": [696, 713],
                     "mine_resource_id": 17, "vector_path": str(vector), "warnings": []}
            real = worker_output_access.ensure_worker_writable_output_dirs
            with mock.patch.object(interpretation, "resolve_uploaded_tiff", return_value=upload), \
                    mock.patch.object(interpretation, "resolve_interpretation_scope", return_value=scope), \
                    mock.patch.object(interpretation, "get_storage_root", return_value=root), \
                    mock.patch.object(interpretation, "resolve_storage_path",
                                      side_effect=lambda storage_root, relative: Path(storage_root) / relative), \
                    mock.patch.object(interpretation, "create_job", return_value={"id": "job-1"}) as create_job, \
                    mock.patch.object(interpretation, "ensure_worker_writable_output_dirs", wraps=real) as ensure:
                result = interpretation.prepare_geoview_interpretation(
                    {"new_tif_path": str(upload), "year": "2023", "project_id": 10})

            project_root = root / "projects" / "10"
            ensure.assert_called_once_with(project_root, [696, 713])
            self.assertEqual({"id": "job-1"}, result["job"])
            self.assertEqual([696, 713], create_job.call_args[0][0]["mine_fids"])
            self.assertEqual(0o777, mode(project_root / "outputs" / "inference"))

    def test_standalone_routing_creates_a_standalone_job_and_touches_no_project(self):
        # 没匹配到矿山的影像不进任何项目：建的是独立分类任务，项目目录一律不碰
        with tempfile.TemporaryDirectory(prefix="geoview-interpretation-") as temp:
            root = Path(temp)
            upload = root / "uploads" / "a.tif"
            upload.parent.mkdir()
            upload.write_bytes(b"tif")
            scope = {"mode": "standalone", "project_id": 10, "matched_fids": [], "warnings": []}
            with mock.patch.object(interpretation, "resolve_uploaded_tiff", return_value=upload),                     mock.patch.object(interpretation, "resolve_interpretation_scope", return_value=scope),                     mock.patch.object(interpretation, "create_standalone_job",
                                      return_value={"id": "standalone-1"}) as standalone_job,                     mock.patch.object(interpretation, "create_job") as create_job,                     mock.patch.object(interpretation, "ensure_worker_writable_output_dirs") as ensure:
                result = interpretation.prepare_geoview_interpretation({"new_tif_path": str(upload)})
            standalone_job.assert_called_once()
            self.assertEqual([upload], standalone_job.call_args[0][1])
            self.assertEqual(str(upload), standalone_job.call_args[0][0]["new_tif_path"])
            ensure.assert_not_called()
            create_job.assert_not_called()
            self.assertEqual({"id": "standalone-1"}, result["job"])
            self.assertEqual("standalone", result["mode"])
            self.assertEqual([], list(root.glob("projects")))

if __name__ == "__main__":
    unittest.main()
