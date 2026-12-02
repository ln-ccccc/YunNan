"""独立地物分类流水线的单元测试：预处理口径与旧版一致、成果几何正确、失败片落无数据。

推理用假的 tile_runner 顶替常驻模型（按横向位置分 6 条类别带写掩膜），
影像是现场合成的小 GeoTIFF，不依赖任何真实数据。
"""

import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import rasterio
from affine import Affine

sys.path.append(os.path.join(os.path.dirname(__file__), "."))

from applications.common.utils import tiff_processor
from applications.inference import standalone
from applications.inference.paths import ensure_shared_output_directory
from applications.inference.standalone import (
    MODEL_ID,
    Stretch,
    _border_connected,
    compute_stretch,
    plan_tiles,
    prepare_model_inputs,
    preview_geometry,
    quantile_from_histogram,
    run_standalone_segmentation,
    stretch_rgb,
)

ORIGIN = (500000.0, 2900000.0, 10.0, 10.0)   # UTM 48N，10 米


def write_raster(path, *, width, height, bands=4, nodata=0, black_left=0, seed=1):
    rng = np.random.default_rng(seed)
    data = rng.integers(2000, 6000, size=(bands, height, width)).astype("uint16")
    if black_left:
        data[:, :, :black_left] = 0
    profile = dict(
        driver="GTiff", width=width, height=height, count=bands, dtype="uint16",
        crs="EPSG:32648", transform=rasterio.transform.from_origin(*ORIGIN), nodata=nodata,
    )
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data)
    return data


class FakeTileRunner:
    """顶替常驻模型：对每个送进来的 512×512 输入写一份"按横向位置分 6 条带"的类别掩膜和叠加图。"""

    def __init__(self, fail_orders=()):
        self.fail_orders = set(fail_orders)
        self.calls = []
        self.inputs = []

    def __call__(self, *, model_id, data_path, out_dir, file_names, device, **_):
        self.calls.append({"model_id": model_id, "file_names": list(file_names), "device": device})
        failed, errors = [], {}
        for order, name in enumerate(file_names):
            image = cv2.imread(os.path.join(data_path, name))
            self.inputs.append((name, image))
            stem = Path(name).stem
            if order in self.fail_orders:
                failed.append(name)
                errors[name] = "模拟的推理失败"
                continue
            height, width = image.shape[:2]
            mask = (np.arange(width) * len(standalone.PALETTE) // width)[None, :].repeat(height, axis=0).astype(np.uint8)
            cv2.imwrite(os.path.join(out_dir, f"mask_{stem}.png"), mask)
            cv2.imwrite(os.path.join(out_dir, f"pred_{stem}.png"), image)
        return failed, errors


def band_mask(width=512, height=512):
    return (np.arange(width) * 6 // width)[None, :].repeat(height, axis=0).astype(np.uint8)


class TestPreprocessingParity(unittest.TestCase):
    """与旧同步通道逐项对照：切片网格、拉伸公式、黑边判断、分位数。"""

    def test_plan_tiles_matches_legacy_slice_grid(self):
        image = np.zeros((1030, 2050, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as temp_dir:
            slices = tiff_processor.slice_image(image, temp_dir, "base")
            legacy = sorted(
                (int(item["filename"].split("_")[1]), int(item["filename"].split("_")[2].split(".")[0]))
                for item in slices
            )
        tiles = plan_tiles(2050, 1030)
        self.assertEqual(legacy, sorted((tile.row, tile.col) for tile in tiles))
        last = tiles[-1]
        self.assertEqual((last.row_off, last.col_off, last.height, last.width), (1024, 2048, 6, 2))
        self.assertEqual([tile.width for tile in tiles[:3]], [1024, 1024, 2])

    def test_quantile_from_histogram_equals_numpy_percentile(self):
        rng = np.random.default_rng(3)
        for dtype, offset in (("uint8", 0), ("uint16", 0), ("int16", -32768)):
            info = np.iinfo(dtype)
            values = rng.integers(info.min, info.max, size=5000).astype(dtype)
            histogram = np.bincount(values.astype(np.int64) - offset, minlength=int(info.max) - offset + 1)
            for percent in (0, 2, 50, 98, 100):
                with self.subTest(dtype=dtype, percent=percent):
                    self.assertEqual(
                        quantile_from_histogram(histogram.astype(np.int64), percent / 100, offset),
                        float(np.percentile(values, percent)),
                    )

    def test_stretch_matches_legacy_normalize_array(self):
        rng = np.random.default_rng(4)
        rgb = rng.integers(0, 65535, size=(40, 50, 3)).astype(np.uint16)
        low = tuple(float(np.percentile(rgb[:, :, channel], 2)) for channel in range(3))
        high = tuple(float(np.percentile(rgb[:, :, channel], 98)) for channel in range(3))

        result = stretch_rgb(rgb, Stretch(low=low, high=high))

        np.testing.assert_array_equal(result, tiff_processor.normalize_array(rgb))

    def test_stretch_handles_flat_channels_like_legacy(self):
        rgb = np.full((5, 5, 3), 7, dtype=np.uint16)
        stretch = Stretch(low=(7.0, 0.0, 0.0), high=(7.0, 0.0, 9.0))

        result = stretch_rgb(rgb, stretch)

        np.testing.assert_array_equal(result[:, :, 0], (rgb[:, :, 0] / 7.0 * 255).astype(np.uint8))
        self.assertTrue((result[:, :, 1] == 0).all())
        np.testing.assert_array_equal(result[:, :, 2], (np.clip(rgb[:, :, 2], 0, 9) / 9.0 * 255).astype(np.uint8))

    def test_border_connected_matches_legacy(self):
        rng = np.random.default_rng(5)
        for _ in range(20):
            mask = rng.random((37, 53)) < 0.45
            np.testing.assert_array_equal(_border_connected(mask), tiff_processor._border_connected_zero_mask(mask))
        self.assertFalse(_border_connected(np.zeros((4, 4), dtype=bool)).any())


class TestComputeStretch(unittest.TestCase):
    def test_uses_valid_pixels_only_and_matches_full_array_percentile(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "a.tif"
            data = write_raster(path, width=3000, height=1500, nodata=0, black_left=400)
            with rasterio.open(path) as src:
                stretch, fallback = compute_stretch(src)

        self.assertIsNone(fallback, "有 nodata 的影像不做黑边兜底")
        rgb = tiff_processor.extract_rgb_from_multiband(np.transpose(data, (1, 2, 0)), data.shape[0])
        valid = np.any(data != 0, axis=0)
        for channel in range(3):
            self.assertEqual(stretch.low[channel], float(np.percentile(rgb[:, :, channel][valid], 2)))
            self.assertEqual(stretch.high[channel], float(np.percentile(rgb[:, :, channel][valid], 98)))
        # 旧版把 nodata 也算进去：端点会被 0 拉低，这正是本模块改成只统计有效像元的原因
        self.assertGreater(stretch.low[0], float(np.percentile(rgb[:, :, 0], 2)))

    def test_float_raster_falls_back_to_sampling(self):
        rng = np.random.default_rng(9)
        path = Path(tempfile.mkdtemp()) / "f.tif"
        profile = dict(driver="GTiff", width=700, height=500, count=3, dtype="float32", crs="EPSG:4326",
                       transform=rasterio.transform.from_origin(100.0, 26.0, 0.001, 0.001))
        with rasterio.open(path, "w", **profile) as dst:
            dst.write(rng.random((3, 500, 700)).astype("float32") * 1000)
        with rasterio.open(path) as src:
            stretch, _ = compute_stretch(src)
            full = np.transpose(src.read(), (1, 2, 0))
        for channel in range(3):
            self.assertAlmostEqual(stretch.low[channel], float(np.percentile(full[:, :, channel], 2)), delta=5.0)
            self.assertAlmostEqual(stretch.high[channel], float(np.percentile(full[:, :, channel], 98)), delta=5.0)

    def test_without_nodata_border_connected_black_is_flagged(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "b.tif"
            write_raster(path, width=1000, height=600, black_left=300, nodata=None)
            with rasterio.open(path) as src:
                stretch, fallback = compute_stretch(src)
                rgb, invalid = standalone.read_tile_rgb(src, plan_tiles(1000, 600)[0], stretch, fallback)

        self.assertIsNotNone(fallback)
        self.assertEqual(fallback.shape, (math.ceil(600 / 8), math.ceil(1000 / 8)))
        self.assertTrue(invalid[:, :290].all())
        self.assertFalse(invalid[:, 320:].any())
        self.assertTrue((rgb[:, :290] == 255).all(), "无效像元置白（旧版口径）")
        self.assertFalse((rgb[:, 400:] == 255).all())


class TestRasterPipeline(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.raster = self.root / "scene.tif"
        write_raster(self.raster, width=2050, height=1030, nodata=0, black_left=100)

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_outputs_geometry_and_content(self):
        runner = FakeTileRunner()
        work = self.root / "work"

        summary = run_standalone_segmentation(image_paths=[str(self.raster)], work_dir=work, tile_runner=runner)

        self.assertEqual(summary["status"], "completed")
        self.assertEqual(summary["job_kind"], "standalone_segmentation")
        self.assertEqual(summary["total_tiles"], 6)
        image = summary["images"][0]
        self.assertEqual((image["kind"], image["tiles"], image["failed_tiles"]), ("raster", 6, 0))
        self.assertEqual((image["width"], image["height"]), (2050, 1030))
        self.assertEqual(image["crs"], "EPSG:32648")
        # 一幅影像只调一次推理；模型编号固定；中间文件清掉，成果目录里只有登记过的文件
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(runner.calls[0]["model_id"], MODEL_ID)
        self.assertEqual(len(runner.calls[0]["file_names"]), 6)
        self.assertFalse((work / "images").exists())
        out = Path(image["output_dir"])
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(image["files"]))

        with rasterio.open(out / "label.tif") as label:
            self.assertEqual((label.height, label.width), (515, 1025), "成果是原影像的 1/2 分辨率")
            self.assertEqual(label.dtypes, ("uint8",))
            self.assertEqual(label.nodata, 255)
            self.assertEqual(label.crs.to_epsg(), 32648)
            expected_transform = rasterio.transform.from_origin(*ORIGIN) * Affine.scale(2, 2)
            self.assertTrue(np.allclose(tuple(label.transform), tuple(expected_transform)))
            self.assertEqual(label.transform.a, 20.0, "像元是原来的两倍大")
            colormap = label.colormap(1)
            self.assertEqual([colormap[index] for index in range(6)], [tuple(color) + (255,) for color in standalone.PALETTE])
            self.assertEqual(colormap[255][3], 0, "无数据值不配色，GIS 里透明")
            self.assertIn("草地", label.tags().get("CLASSES", ""))
            self.assertIn("255", label.descriptions[0], "波段说明写明无数据值")
            self.assertIn("water", label.tags().get("CLASSES", ""))
            label_data = label.read(1)
        with rasterio.open(out / "overlay.tif") as overlay:
            self.assertEqual((overlay.count, overlay.height, overlay.width), (3, 515, 1025))
            overlay_data = overlay.read()
        # 两张预览图都是 JPEG（照片性质的内容，PNG 压不下去）；解码后尺寸与成果一致。
        # 不在这里断言体积：测试影像是随机噪声，任何压缩都压不动，真实影像的体积在 GPU 验收里量
        for name in ("preview.jpg", "source.jpg"):
            self.assertEqual((out / name).read_bytes()[:2], b"\xff\xd8", f"{name} 应是 JPEG")
            self.assertEqual(cv2.imread(str(out / name)).shape, (515, 1025, 3))
        self.assertFalse((out / "preview.png").exists())
        self.assertFalse((out / "source.png").exists())

        # 左侧 nodata 黑边：成果里是无数据，叠加图放原图
        self.assertTrue((label_data[:, :50] == 255).all())
        self.assertFalse((label_data[:, 60:] == 255).any())
        self.assertTrue((overlay_data[:, :, :50] == 255).all(), "叠加图在无效像元处放原图（无效区置白，与切片口径一致）")
        self.assertFalse((overlay_data[:, :, 60:] == 255).all())
        # 送进模型的第一个切片：左侧 nodata 置白，其余是拉伸后的影像
        first_input = runner.inputs[0][1]
        self.assertEqual(first_input.shape, (512, 512, 3))
        self.assertTrue((first_input[:, :45] == 255).all())
        self.assertFalse((first_input[:, 60:] == 255).all())

        # 类别条带与假模型写的一致；右下角的小片按真实比例放回（源 6×2 → 成果 3×1）
        expected = band_mask()
        np.testing.assert_array_equal(label_data[0:512, 50:512], expected[:, 50:])
        np.testing.assert_array_equal(
            label_data[512:515, 50:512], cv2.resize(expected, (512, 3), interpolation=cv2.INTER_NEAREST)[:, 50:]
        )
        np.testing.assert_array_equal(label_data[0:512, 1024:1025], cv2.resize(expected, (1, 512), interpolation=cv2.INTER_NEAREST))
        self.assertTrue((label_data[512:515, 1024:1025] == 0).all())

        metadata = json.loads((out / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["tiles"], 6)
        self.assertEqual(metadata["resolution_ratio"], 0.5)
        self.assertAlmostEqual(sum(metadata["class_ratio_percent"].values()), 100.0, delta=0.05)
        self.assertEqual(metadata["class_counts"]["water"], int((label_data == 5).sum()))
        self.assertEqual(image["class_ratio_percent"], metadata["class_ratio_percent"])

    def test_failed_tile_becomes_nodata_and_partial_status(self):
        runner = FakeTileRunner(fail_orders={1})

        summary = run_standalone_segmentation(image_paths=[str(self.raster)], work_dir=self.root / "work", tile_runner=runner)

        self.assertEqual(summary["status"], "partial_failed")
        self.assertEqual(summary["failed_tiles"], 1)
        self.assertEqual(len(summary["tile_errors"]), 1)
        with rasterio.open(Path(summary["images"][0]["output_dir"]) / "label.tif") as label:
            label_data = label.read(1)
        self.assertTrue((label_data[0:512, 512:1024] == 255).all(), "失败的片整片无数据")
        self.assertFalse((label_data[0:512, 60:512] == 255).any(), "其余片不受影响")

    def test_all_tiles_failed_is_failed_status_with_empty_label(self):
        runner = FakeTileRunner(fail_orders=set(range(6)))

        summary = run_standalone_segmentation(image_paths=[str(self.raster)], work_dir=self.root / "work", tile_runner=runner)

        self.assertEqual(summary["status"], "failed")
        with rasterio.open(Path(summary["images"][0]["output_dir"]) / "label.tif") as label:
            self.assertTrue((label.read(1) == 255).all())
        self.assertEqual(json.loads((Path(summary["images"][0]["output_dir"]) / "result.json").read_text(encoding="utf-8"))["class_counts"]["water"], 0)

    def test_rejects_bad_arguments(self):
        runner = FakeTileRunner()
        cases = [
            (dict(image_paths=[str(self.raster)], prehandle=1), ValueError),
            (dict(image_paths=[str(self.root / "missing.tif")]), FileNotFoundError),
            (dict(image_paths=[str(self.root / "notes.txt")]), ValueError),
            (dict(image_paths=[]), ValueError),
        ]
        for kwargs, error in cases:
            with self.subTest(kwargs=kwargs):
                (self.root / "notes.txt").write_text("x", encoding="utf-8")
                with self.assertRaises(error):
                    run_standalone_segmentation(work_dir=self.root / "work", tile_runner=runner, **kwargs)
        with patch.object(standalone, "MAX_TILES_PER_IMAGE", 2):
            with self.assertRaisesRegex(ValueError, "超过单幅上限"):
                run_standalone_segmentation(image_paths=[str(self.raster)], work_dir=self.root / "work2", tile_runner=runner)

    def test_preview_is_capped_for_large_images(self):
        self.assertEqual(preview_geometry(1025, 515), (1025, 515, 1))
        self.assertEqual(preview_geometry(10240, 5120), (2048, 1024, 5))
        self.assertEqual(preview_geometry(5001, 9000), (1001, 1800, 5))
        self.assertLessEqual(max(preview_geometry(30000, 7000)[:2]), 2048)


class TestPicturePipeline(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.picture = self.root / "crop.png"
        cv2.imwrite(str(self.picture), np.random.default_rng(7).integers(0, 255, (200, 300, 3)).astype(np.uint8))

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_picture_is_resized_to_model_input_and_published_as_png(self):
        runner = FakeTileRunner()

        summary = run_standalone_segmentation(image_paths=[str(self.picture)], work_dir=self.root / "work", tile_runner=runner)

        self.assertEqual(summary["status"], "completed")
        image = summary["images"][0]
        self.assertEqual(image["kind"], "picture")
        self.assertEqual(image["tiles"], 1)
        out = Path(image["output_dir"])
        self.assertEqual(sorted(image["files"]), ["mask.png", "pred.png", "preview.png"])
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(image["files"]))
        # 旧版口径：整张图缩到 512×512 再送模型
        self.assertEqual(runner.inputs[0][1].shape, (512, 512, 3))
        self.assertEqual(cv2.imread(str(out / "mask.png"), cv2.IMREAD_GRAYSCALE).shape, (512, 512))
        self.assertEqual(cv2.imread(str(out / "preview.png")).shape, (512, 512, 3))

    def test_picture_failure_raises_with_reason(self):
        runner = FakeTileRunner(fail_orders={0})

        with self.assertRaisesRegex(RuntimeError, "模拟的推理失败"):
            run_standalone_segmentation(image_paths=[str(self.picture)], work_dir=self.root / "work", tile_runner=runner)

    def test_multiple_images_are_classified_in_order(self):
        second = self.root / "second.jpg"
        cv2.imwrite(str(second), np.zeros((120, 90, 3), dtype=np.uint8))
        runner = FakeTileRunner()

        summary = run_standalone_segmentation(
            image_paths=[str(self.picture), str(second)], work_dir=self.root / "work", tile_runner=runner
        )

        self.assertEqual([image["key"] for image in summary["images"]], ["000", "001"])
        self.assertEqual(summary["total_images"], 2)
        self.assertEqual(len(runner.calls), 2)


class TestEnhancementOptions(unittest.TestCase):
    def test_resize_and_enhancement_match_legacy_function_chain(self):
        from applications.interface.analysis import handle
        from applications.image_processing.resize import resize

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            tiles = root / "tiles"
            model = root / "model"
            tiles.mkdir()
            model.mkdir()
            rgb = np.random.default_rng(6).integers(0, 255, (1024, 1024, 3)).astype(np.uint8)
            cv2.imwrite(str(tiles / "t.png"), rgb)

            plain = prepare_model_inputs(tiles, model, ["t.png"], 0, 0)
            enhanced = prepare_model_inputs(tiles, model, ["t.png"], 2, 5)
            # 旧版链路逐个函数调用：resize(mode=2) → CLAHE → 高斯滤波
            legacy = resize(str(tiles), str(model), ["t.png"], mode=2)
            legacy = handle(2, legacy, str(model), str(model))
            legacy = handle(5, legacy, str(model), str(model))

            plain_image = cv2.imread(str(model / plain[0]))
            enhanced_image = cv2.imread(str(model / enhanced[0]))
            self.assertEqual(plain_image.shape, (512, 512, 3))
            np.testing.assert_array_equal(plain_image, cv2.resize(cv2.imread(str(tiles / "t.png")), (512, 512)))
            np.testing.assert_array_equal(enhanced_image, cv2.imread(str(model / legacy[0])))
            self.assertFalse(np.array_equal(plain_image, enhanced_image))


@unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "改属主要 root，只在容器里跑")
class TestSharedOutputDirectory(unittest.TestCase):
    """成果根目录由后端（root）先建、推理 Worker（非 root）往里写：属主必须跟随上一级目录。

    2026-12-02 隔离栈真实 GPU 验收：后端先以 root 建了目录，Worker 发布成果时 Permission denied。
    """

    WORKER_UID = 10001   # 推理 Worker 镜像里的用户，不是当前进程的用户

    def test_directory_adopts_parent_owner_whether_new_or_existing(self):
        with tempfile.TemporaryDirectory() as tmp:
            volume_root = Path(tmp) / "outputs"
            volume_root.mkdir()
            os.chown(volume_root, self.WORKER_UID, self.WORKER_UID)
            target = volume_root / "standalone"
            # 目录不存在：建出来就是 Worker 的
            self.assertEqual(ensure_shared_output_directory(target), target)
            self.assertEqual(self._owner(target), (self.WORKER_UID, self.WORKER_UID))
            # 目录已存在但属主不对（修复前后端以 root 建的那种）：被纠正，内容保留
            (target / "keep.txt").write_text("x", encoding="utf-8")
            os.chown(target, 0, 0)
            ensure_shared_output_directory(target)
            self.assertEqual(self._owner(target), (self.WORKER_UID, self.WORKER_UID))
            self.assertTrue((target / "keep.txt").is_file())

    @staticmethod
    def _owner(path):
        stat = path.stat()
        return stat.st_uid, stat.st_gid


if __name__ == "__main__":
    unittest.main()
