"""自定义解译区域（2026-12-03）：经纬度框 → 像元窗口 → 只对这块切片推理 → 成果坐标范围 = 窗口。

核对：窗口向外取整到偶数且不出影像；重叠融合与逐片拼接两条路径的成果定位都对，切片读的是窗口里的像元；
全是无数据的区域报错；请求里的 roi_bbox 校验；匹配到矿山时提示不生效；框选用的影像概览接口
（渲染、只用缓存键引用图片、无坐标系、越界路径）。
"""

import json
import math
import os
from dataclasses import replace
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import rasterio
from affine import Affine
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds
from rasterio.windows import Window

from applications.inference import standalone
from applications.inference.jobs import normalize_roi_bbox, normalize_standalone_request
from applications.inference.standalone import (
    NODATA_CLASS,
    RasterOutputs,
    compute_stretch,
    context_window,
    plan_tiles,
    read_tile_rgb,
    roi_window,
    run_standalone_segmentation,
)
from test_standalone_overlap import truth_label, one_hot

ORIGIN = (11218000.0, 3005000.0)     # EPSG:3857
PIXEL = 4.8
CLASSES = len(standalone.PALETTE)


def write_raster(path, *, width, height, crs="EPSG:3857", nodata=None, black_box=None, transform=None, seed=5):
    """随机 RGB 影像；black_box=(行起, 行止, 列起, 列止) 的范围写成 nodata。"""
    rng = np.random.default_rng(seed)
    data = rng.integers(30, 230, size=(3, height, width), dtype=np.uint8)
    if black_box:
        row0, row1, col0, col1 = black_box
        data[:, row0:row1, col0:col1] = nodata
    profile = dict(driver="GTiff", width=width, height=height, count=3, dtype="uint8", crs=crs,
                   transform=transform or from_origin(*ORIGIN, PIXEL, PIXEL))
    if nodata is not None:
        profile["nodata"] = nodata
    with rasterio.open(path, "w", **profile) as dst:
        dst.write(data)
    return data


def bbox_of(col_a, col_b, row_a, row_b):
    """像元坐标范围（先列后行）→ WGS84 外包框 [西, 南, 东, 北]（与页面从地图上框出来的同一种坐标）。"""
    left = ORIGIN[0] + col_a * PIXEL
    right = ORIGIN[0] + col_b * PIXEL
    top = ORIGIN[1] - row_a * PIXEL
    bottom = ORIGIN[1] - row_b * PIXEL
    return list(transform_bounds("EPSG:3857", "EPSG:4326", left, bottom, right, top))


ROI_COLS, ROI_ROWS = (503.2, 1899.9), (700.9, 1599.9)    # 像元坐标：小数点落在像元中间


def constant_logits_runner(*, model_dir, names, progress_offset=0, progress_total=None):
    """顶替常驻模型的 logits 通道：每片都给全 0 类别（固定形状，流水线会按这片应有的成果尺寸重采样）。"""
    for name in names:
        yield name, one_hot(np.zeros((256, 256), np.uint8))


class FakeDataset:
    """RasterOutputs 只用到 crs 与窗口坐标换算。"""

    crs = rasterio.crs.CRS.from_string("EPSG:3857")
    transform = from_origin(*ORIGIN, PIXEL, PIXEL)

    def window_transform(self, window):
        return self.transform * Affine.translation(window.col_off, window.row_off)


def constant_runner(*, model_id, data_path, out_dir, file_names, device, **_):
    """顶替常驻模型：每片都给一份全 0 类别与黑叠加图（只看流程，不看内容）。"""
    for name in file_names:
        stem = Path(name).stem
        cv2.imwrite(os.path.join(out_dir, f"mask_{stem}.png"), np.zeros((512, 512), np.uint8))
        cv2.imwrite(os.path.join(out_dir, f"pred_{stem}.png"), np.zeros((512, 512, 3), np.uint8))
    return [], {}
EXPECTED_WINDOW = Window(502, 700, 1398, 900)            # 起点向外落到偶数，终点向外取整


class RoiWindowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "scene.tif"
        write_raster(self.path, width=2600, height=1900)
        self.src = rasterio.open(self.path)
        self.bbox = bbox_of(*ROI_COLS, *ROI_ROWS)

    def tearDown(self):
        self.src.close()
        self.temp.cleanup()

    def test_window_is_floored_to_even_pixels(self):
        window = roi_window(self.src, self.bbox)
        self.assertEqual(EXPECTED_WINDOW, window)
        self.assertEqual((0, 0), (window.col_off % 2, window.row_off % 2))

    def test_bbox_partly_outside_is_clipped_to_the_raster(self):
        window = roi_window(self.src, bbox_of(-500.3, 300.4, -300.7, 200.6))
        self.assertEqual(Window(0, 0, 301, 201), window)

    def test_bbox_outside_or_too_small_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "不在影像范围内"):
            roi_window(self.src, bbox_of(3000, 3500, 500, 600))
        with self.assertRaisesRegex(ValueError, "太小"):
            roi_window(self.src, bbox_of(100.1, 110.9, 100.1, 110.9))

    def test_raster_without_crs_or_with_rotation_is_rejected(self):
        plain = Path(self.temp.name) / "plain.tif"
        write_raster(plain, width=400, height=300, crs=None)
        with rasterio.open(plain) as src:
            with self.assertRaisesRegex(ValueError, "坐标系"):
                roi_window(src, self.bbox)
        turned = Path(self.temp.name) / "turned.tif"
        write_raster(turned, width=400, height=300, transform=Affine.rotation(3) * Affine.translation(*ORIGIN))
        with rasterio.open(turned) as src:
            with self.assertRaisesRegex(ValueError, "旋转"):
                roi_window(src, self.bbox)


class FakeSource:
    """context_window 只用到影像的宽高。"""

    def __init__(self, width, height):
        self.width, self.height = width, height


class RoiContextWindowTest(unittest.TestCase):
    def test_context_window_extends_by_margin_and_stays_inside_the_image(self):
        image = FakeSource(2600, 1900)
        # 左、上被影像边缘截住，右、下各扩 512
        self.assertEqual(Window(0, 188, 2412, 1712), context_window(image, Window(502, 700, 1398, 900), 512))
        # 区域四周都够得着：四边各扩 512
        self.assertEqual(Window(388, 8, 1824, 1824), context_window(image, Window(900, 520, 800, 800), 512))
        # 影像比"区域 + 上下文"还小：就是整幅
        self.assertEqual(Window(0, 0, 2600, 1900), context_window(image, Window(0, 0, 2600, 1900), 512))


class RoiPipelineTest(unittest.TestCase):
    """整幅流程里只解译框选的区域：两条推理路径的成果定位与内容。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.raster = self.root / "scene.tif"
        write_raster(self.raster, width=2600, height=1900)
        self.bbox = bbox_of(*ROI_COLS, *ROI_ROWS)

    def tearDown(self):
        self.temp.cleanup()

    def _tiles(self, overlap):
        # 流水线先按推理范围的大小排网格，再把起点换成影像里的绝对行列；这里照样算一遍。
        # 融合时推理范围 = 窗口往外扩半个切片（不出影像）：Window(0, 188, 2412, 1712)；不重叠时就是窗口本身
        frame = context_window(FakeSource(2600, 1900), EXPECTED_WINDOW, standalone.ROI_CONTEXT_MARGIN) if overlap else EXPECTED_WINDOW
        tiles = plan_tiles(int(frame.width), int(frame.height), overlap=overlap)
        return [replace(tile, row_off=tile.row_off + int(frame.row_off), col_off=tile.col_off + int(frame.col_off)) for tile in tiles]

    def test_blended_roi_run_is_georeferenced_to_the_window(self):
        tiles = self._tiles(overlap=0.125)
        tile_by_name = {f"tile_{tile.row:05d}_{tile.col:05d}.png": tile for tile in tiles}

        def logits_runner(*, model_dir, names, progress_offset=0, progress_total=None):
            for name in names:
                tile = tile_by_name[name.split("_", 1)[1]]
                block_h, block_w = math.ceil(tile.height / 2), math.ceil(tile.width / 2)
                yield name, one_hot(truth_label(block_h, block_w, tile.row_off // 2, tile.col_off // 2))

        out_dir = self.root / "out"
        result = standalone._classify_raster(
            image_path=self.raster, out_dir=out_dir, work_dir=self.root / "work", tile_runner=None,
            prehandle=0, denoise=0, device="cpu", overlap=0.125, logits_runner=logits_runner, roi_bbox=self.bbox)
        self.assertEqual(len(tiles), result["tiles"])
        self.assertEqual(self.bbox, result["roi_bbox"])
        with rasterio.open(self.raster) as src:
            expected_transform = src.window_transform(EXPECTED_WINDOW) * Affine.scale(2, 2)
        with rasterio.open(out_dir / "label.tif") as label:
            self.assertEqual((450, 699), (label.height, label.width))
            self.assertEqual(expected_transform, label.transform)
            self.assertEqual("EPSG:3857", label.crs.to_string())
            # 类别按像元在影像里的绝对位置给定：窗口起点 (700, 502) 的成果行列是 (350, 251)
            np.testing.assert_array_equal(truth_label(450, 699, 350, 251), label.read(1))
            label_bounds = tuple(label.bounds)
        metadata = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual({"row_off": 700, "col_off": 502, "height": 900, "width": 1398}, metadata["roi_window"])
        self.assertEqual(self.bbox, metadata["roi_bbox"])
        self.assertEqual([round(v, 6) for v in label_bounds], metadata["bounds"])
        self.assertEqual(1398, metadata["width"])
        self.assertEqual(450 * 699, sum(metadata["class_counts"].values()))

    def test_legacy_roi_tiles_are_read_from_the_window(self):
        captured = []

        def tile_runner(*, model_id, data_path, out_dir, file_names, device, **_):
            failed = []
            for order, name in enumerate(file_names):
                image = cv2.imread(os.path.join(data_path, name))
                captured.append((order, image))
                stem = Path(name).stem
                mask = (image[:, :, 1].astype(np.int32) // 43 % CLASSES).astype(np.uint8)
                cv2.imwrite(os.path.join(out_dir, f"mask_{stem}.png"), mask)
                cv2.imwrite(os.path.join(out_dir, f"pred_{stem}.png"), image)
            return failed, {}

        out_dir = self.root / "out-legacy"
        result = standalone._classify_raster(
            image_path=self.raster, out_dir=out_dir, work_dir=self.root / "work-legacy", tile_runner=tile_runner,
            prehandle=0, denoise=0, device="cpu", roi_bbox=self.bbox)
        tiles = self._tiles(overlap=0.0)
        self.assertEqual(len(tiles), result["tiles"])
        self.assertEqual(len(tiles), len(captured))
        # 每片送进模型的 512×512 输入 = 影像里同一绝对位置那片的缩放结果（与流水线同一套读片与拉伸）
        with rasterio.open(self.raster) as src:
            stretch, fallback = compute_stretch(src)
            for order, image in captured:
                rgb, _ = read_tile_rgb(src, tiles[order], stretch, fallback)
                expected = cv2.resize(np.ascontiguousarray(rgb[:, :, ::-1]), (512, 512))
                np.testing.assert_array_equal(expected, image)
        with rasterio.open(out_dir / "label.tif") as label, rasterio.open(self.raster) as src:
            self.assertEqual((450, 699), (label.height, label.width))
            self.assertEqual(src.window_transform(EXPECTED_WINDOW) * Affine.scale(2, 2), label.transform)
            self.assertNotEqual(NODATA_CLASS, int(label.read(1).max()))

    def test_roi_covered_by_nodata_is_rejected(self):
        black = self.root / "black.tif"
        write_raster(black, width=2600, height=1900, nodata=255, black_box=(700, 1600, 502, 1900))
        bbox = bbox_of(*ROI_COLS, *ROI_ROWS)
        with self.assertRaisesRegex(ValueError, "全是无数据"):
            # tile_runner 为 None：区域在推理前就被拦下，不该走到模型
            standalone._classify_raster(
                image_path=black, out_dir=self.root / "out", work_dir=self.root / "work", tile_runner=None,
                prehandle=0, denoise=0, device="cpu", roi_bbox=bbox)
        self.assertFalse((self.root / "out" / "label.tif").exists(), "没出成果文件")
        # 窗口里只有一部分被 nodata 盖住时照常出成果（被盖住的像元是无数据）
        result = standalone._classify_raster(
            image_path=black, out_dir=self.root / "out-partial", work_dir=self.root / "work-partial",
            tile_runner=constant_runner, prehandle=0, denoise=0, device="cpu", roi_bbox=bbox_of(100.2, 900.9, 100.2, 900.9))
        self.assertEqual(0, result["failed_tiles"])
        with rasterio.open(self.root / "out-partial" / "label.tif") as label:
            classes = label.read(1)
        self.assertEqual(NODATA_CLASS, int(classes[350, 350]))          # 影像 (800, 800) 在黑块里
        self.assertNotEqual(NODATA_CLASS, int(classes[100, 100]))       # 影像 (300, 300) 在黑块外

    def test_blended_roi_with_context_equals_the_whole_run_on_the_same_grid(self):
        """外扩后的切片网格与整幅推理的网格相同时，区域内的成果必须逐像元相同。

        每片的 logits 只跟"这是哪一片"有关（与像元位置无关），融合结果取决于各片的中心权重——
        推理范围、裁剪或偏移算错，都会让区域边缘的像元取到别的片的值。
        区域取影像 (96, 200) 起 928×824 像元：外扩 512 后左、上被影像边缘截住，推理范围是 (0, 0) 起的 1536×1536，
        切片起点 0、512，与整幅推理的网格重合。
        """
        def tile_class(tile):
            return (tile.row * 7 + tile.col * 3) % CLASSES

        def runner_of(tiles):
            tile_by_name = {f"tile_{tile.row:05d}_{tile.col:05d}.png": tile for tile in tiles}

            def logits_runner(*, model_dir, names, progress_offset=0, progress_total=None):
                for name in names:
                    tile = tile_by_name[name.split("_", 1)[1]]
                    block_h, block_w = math.ceil(tile.height / 2), math.ceil(tile.width / 2)
                    yield name, one_hot(np.full((block_h, block_w), tile_class(tile), np.uint8))
            return logits_runner

        def run(roi_bbox):
            label_name = "out-whole" if roi_bbox is None else "out-roi"
            result = standalone._classify_raster(
                image_path=self.raster, out_dir=self.root / label_name, work_dir=self.root / ("work-" + label_name),
                tile_runner=None, prehandle=0, denoise=0, device="cpu", overlap=0.5,
                logits_runner=runner_of(plan_tiles(2600, 1900, overlap=0.5)), roi_bbox=roi_bbox)
            with rasterio.open(self.root / label_name / "label.tif") as label:
                return result, label.read(1)

        whole_result, whole = run(None)
        roi_bbox = bbox_of(200.4, 1023.6, 96.4, 1023.6)
        roi_result, roi = run(roi_bbox)
        self.assertEqual((464, 412), roi.shape, "成果只覆盖区域：928×824 源像元的 1/2")
        np.testing.assert_array_equal(whole[48:512, 100:512], roi)
        self.assertGreater(roi_result["tiles"], 1, "推理范围比区域大，切片不止一片")
        metadata = json.loads((self.root / "out-roi" / "result.json").read_text(encoding="utf-8"))
        self.assertEqual({"row_off": 96, "col_off": 200, "height": 928, "width": 824}, metadata["roi_window"])
        self.assertEqual({"row_off": 0, "col_off": 0, "height": 1536, "width": 1536}, metadata["roi_inference_window"])
        self.assertEqual(464 * 412, sum(metadata["class_counts"].values()), "类别计数只数区域内的像元")

    def test_all_invalid_check_only_looks_inside_the_roi(self):
        # 黑块只盖住区域外扩出来的左上角那一块、区域本身是好的：照常出成果，区域里没有无数据
        black = self.root / "black-context.tif"
        write_raster(black, width=2600, height=1900, nodata=255, black_box=(188, 700, 0, 502))
        result = standalone._classify_raster(
            image_path=black, out_dir=self.root / "out-context-black", work_dir=self.root / "work-context-black",
            tile_runner=None, prehandle=0, denoise=0, device="cpu", overlap=0.5, logits_runner=constant_logits_runner, roi_bbox=self.bbox)
        self.assertEqual(0, result["failed_tiles"])
        with rasterio.open(self.root / "out-context-black" / "label.tif") as label:
            classes = label.read(1)
        self.assertEqual(0, int((classes == NODATA_CLASS).sum()), "区域外扩部分的无数据不该进入成果")

    def test_write_block_only_writes_the_part_inside_the_output_grid(self):
        (self.root / "blocks").mkdir()
        outputs = RasterOutputs(self.root / "blocks", FakeDataset(), window=EXPECTED_WINDOW)
        empty_rgb = np.zeros((40, 60, 3), np.uint8)
        empty_invalid = np.zeros((40, 60), bool)
        # 行带比成果大一圈：左上角各超出 10 个成果像元，只有右下 30×50 落在成果里
        outputs.write_block(-10, -10, np.full((40, 60), 3, np.uint8), empty_rgb, empty_rgb, empty_invalid)
        # 整块都在成果右下方之外：不写
        outputs.write_block(outputs.height + 5, outputs.width + 5, np.full((40, 60), 4, np.uint8), empty_rgb, empty_rgb, empty_invalid)
        self.assertIn("label.tif", outputs.finish())
        with rasterio.open(self.root / "blocks" / "label.tif") as label:
            classes = label.read(1)
        self.assertEqual((450, 699), classes.shape)
        np.testing.assert_array_equal(np.full((30, 50), 3, np.uint8), classes[:30, :50])
        self.assertEqual(30 * 50, int((classes == 3).sum()))
        self.assertEqual(0, int(outputs.class_counts[4]), "成果外的块不计入类别计数")

    def test_roi_only_applies_to_a_single_georeferenced_raster(self):
        second = self.root / "second.tif"
        write_raster(second, width=200, height=200)
        picture = self.root / "picture.png"
        cv2.imwrite(str(picture), np.zeros((64, 64, 3), np.uint8))
        common = dict(work_dir=self.root / "work", tile_runner=lambda **_: ([], {}), roi_bbox=self.bbox)
        with self.assertRaisesRegex(ValueError, "单幅"):
            run_standalone_segmentation(image_paths=[str(self.raster), str(second)], **common)
        with self.assertRaisesRegex(ValueError, "带坐标"):
            run_standalone_segmentation(image_paths=[str(picture)], **common)


class RoiRequestTest(unittest.TestCase):
    def test_bbox_is_normalized_or_rejected(self):
        self.assertIsNone(normalize_roi_bbox(None))
        self.assertIsNone(normalize_roi_bbox([]))
        self.assertEqual([100.1234567, 25.5, 100.2, 25.6], normalize_roi_bbox([100.12345671, 25.5, 100.2, 25.6]))
        for bad in ("100,25,101,26", {"west": 1}, [1, 2, 3], [True, 25, 101, 26], ["a", 25, 101, 26],
                    [float("nan"), 25, 101, 26], [101, 25, 100, 26], [100, 26, 101, 25], [-200, 25, 101, 26],
                    [100, 25, 101, 91]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                normalize_roi_bbox(bad)

    def test_standalone_request_carries_the_bbox(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first, second = root / "a.tif", root / "b.tif"
            for path in (first, second):
                write_raster(path, width=200, height=200)
            request = normalize_standalone_request(
                {"image_paths": [str(first)], "roi_bbox": [100.1, 25.1, 100.2, 25.2]},
                upload_root=root, output_root=root / "out")
            self.assertEqual([100.1, 25.1, 100.2, 25.2], request["roi_bbox"])
            self.assertIsNone(normalize_standalone_request(
                {"image_paths": [str(first)]}, upload_root=root, output_root=root / "out")["roi_bbox"])
            with self.assertRaisesRegex(ValueError, "单幅"):
                normalize_standalone_request(
                    {"image_paths": [str(first), str(second)], "roi_bbox": [100.1, 25.1, 100.2, 25.2]},
                    upload_root=root, output_root=root / "out")


class InterpretationRoiWarningTest(unittest.TestCase):
    def test_project_routing_says_the_custom_region_is_ignored(self):
        from applications.inference import interpretation

        scope = {"mode": "project", "project_id": 10, "matched_fids": [696], "mine_resource_id": 17,
                 "vector_path": "/x/mines.geojson", "warnings": ["已有提示"]}
        with mock.patch.object(interpretation, "resolve_uploaded_tiff", return_value=Path("/x/a.tif")), \
                mock.patch.object(interpretation, "resolve_interpretation_scope", return_value=dict(scope)), \
                mock.patch.object(interpretation, "get_storage_root", return_value=Path("/x")), \
                mock.patch.object(interpretation, "resolve_storage_path", side_effect=lambda root, rel: Path(root) / rel), \
                mock.patch.object(interpretation, "_publish_project_input", return_value=Path("/x/a.tif")), \
                mock.patch.object(interpretation, "normalize_job_request", return_value={"k": 1}) as normalize, \
                mock.patch.object(interpretation, "create_job", return_value={"id": "job"}), \
                mock.patch.object(interpretation, "ensure_worker_writable_output_dirs", return_value=True):
            result = interpretation.prepare_geoview_interpretation(
                {"new_tif_path": "/x/a.tif", "year": "2023", "roi_bbox": [100.1, 25.1, 100.2, 25.2]})
        self.assertEqual("project", result["mode"])
        self.assertEqual(["已有提示", "已匹配到矿山，按矿山范围解译，所选自定义区域不生效"], result["warnings"])
        self.assertNotIn("roi_bbox", normalize.call_args[0][0])


class StandaloneOverviewAPITest(unittest.TestCase):
    """框选用的影像概览：渲染一次、按缓存键引用图片、地址里不带服务器路径。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.upload_root = self.root / "uploads"
        self.upload_root.mkdir()
        self.scene = self.upload_root / f"{uuid.uuid4()}.tif"
        write_raster(self.scene, width=300, height=200)
        self.plain = self.upload_root / f"{uuid.uuid4()}.tif"
        write_raster(self.plain, width=300, height=200, crs=None)
        self.previous = os.environ.get("PROJECT_STORAGE_ROOT")
        os.environ["PROJECT_STORAGE_ROOT"] = str(self.root / "project_storage")
        from applications import create_app
        from applications.extensions import db

        self.db = db
        self.app = create_app("testing")
        self.app.config.update(UPLOADED_PHOTOS_DEST=str(self.upload_root),
                               STANDALONE_OUTPUT_ROOT=str(self.root / "out"), PROPAGATE_EXCEPTIONS=True)
        self.client = self.app.test_client()
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        from applications.auth.service import sync_admin_from_env

        self.app.config["ADMIN_USERNAME"] = "admin"
        self.app.config["ADMIN_PASSWORD"] = "Secret123!"
        sync_admin_from_env()
        self.assertEqual(200, self.client.post("/api/auth/login", json={"username": "admin", "password": "Secret123!"}).status_code)

    def tearDown(self):
        self.db.session.remove()
        self.db.drop_all()
        self.ctx.pop()
        if self.previous is None:
            os.environ.pop("PROJECT_STORAGE_ROOT", None)
        else:
            os.environ["PROJECT_STORAGE_ROOT"] = self.previous
        self.temp.cleanup()

    def test_overview_is_rendered_once_and_served_by_key(self):
        response = self.client.get("/api/analysis/standalone_overview", query_string={"path": str(self.scene)})
        self.assertEqual(200, response.status_code, response.data[:300])
        data = response.get_json()["data"]
        self.assertTrue(data["available"])
        self.assertEqual(4, len(data["coordinates"]))
        lons = [point[0] for point in data["coordinates"]]
        lats = [point[1] for point in data["coordinates"]]
        self.assertGreater(lats[0], lats[2], "四角顺序：左上、右上、右下、左下")
        self.assertGreater(lons[2], lons[3])
        self.assertTrue(all(99 < lon < 101 for lon in lons), lons)
        self.assertTrue(all(24 < lat < 27 for lat in lats), lats)
        self.assertAlmostEqual(300, data["width"], delta=2)
        self.assertAlmostEqual(200, data["height"], delta=2)
        self.assertNotIn(str(self.scene), response.get_data(as_text=True), "地址里不带服务器路径")
        self.assertEqual(f"/api/analysis/standalone_overview/{data['cache_key']}.png", data["image_url"])
        cache_dir = self.upload_root / ".standalone_overview"
        rendered = sorted(path.name for path in cache_dir.iterdir())
        self.assertEqual([f"{data['cache_key']}.json", f"{data['cache_key']}.png"], rendered)

        image = self.client.get(data["image_url"])
        self.assertEqual(200, image.status_code)
        self.assertEqual("image/png", image.mimetype)
        self.assertTrue(image.data.startswith(b"\x89PNG"), "按缓存键能取回 PNG")
        again = self.client.get("/api/analysis/standalone_overview", query_string={"path": str(self.scene)}).get_json()["data"]
        self.assertEqual(data["cache_key"], again["cache_key"])
        self.assertEqual(rendered, sorted(path.name for path in cache_dir.iterdir()), "第二次读缓存，不重新渲染")
        # 概览描述里不给服务器路径，登录之外的访问一律拒绝
        self.assertNotIn(str(self.upload_root), json.dumps(again))

    def test_unauthenticated_requests_are_rejected(self):
        self.client = self.app.test_client()
        self.assertIn(self.client.get("/api/analysis/standalone_overview", query_string={"path": str(self.scene)}).status_code, (302, 401, 403))

    def test_raster_without_crs_is_rejected_with_the_reason(self):
        response = self.client.get("/api/analysis/standalone_overview", query_string={"path": str(self.plain)})
        self.assertEqual(400, response.status_code)
        self.assertIn("坐标系", response.get_data(as_text=True))

    def test_render_failure_reports_unavailable_with_the_reason(self):
        from applications.project_hub.editor_imagery import EditorImageryUnavailable

        with mock.patch("applications.project_hub.editor_imagery.render_raster_overview",
                        side_effect=EditorImageryUnavailable("影像文件损坏，读不出")):
            response = self.client.get("/api/analysis/standalone_overview", query_string={"path": str(self.scene)})
        self.assertEqual(200, response.status_code)
        data = response.get_json()["data"]
        self.assertEqual({"available": False, "reason": "影像文件损坏，读不出"}, data)
        self.assertFalse((self.upload_root / ".standalone_overview").exists(), "渲染失败不留缓存")

    def test_paths_outside_the_upload_dir_and_unknown_keys_are_rejected(self):
        outside = self.root / "outside.tif"
        write_raster(outside, width=100, height=100)
        self.assertEqual(400, self.client.get("/api/analysis/standalone_overview", query_string={"path": str(outside)}).status_code)
        self.assertEqual(400, self.client.get("/api/analysis/standalone_overview").status_code)
        self.assertEqual(404, self.client.get("/api/analysis/standalone_overview/" + "0" * 24 + ".png").status_code)
        self.assertEqual(404, self.client.get("/api/analysis/standalone_overview/..%2Fsecret.png").status_code)


if __name__ == "__main__":
    unittest.main()
