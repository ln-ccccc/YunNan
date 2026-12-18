"""重叠切片融合（2026-12-03）：切片网格、中心权重、按行带融合，以及带重叠的整幅流程。

切片各自独立推理时，切片边界处缺少一侧的上下文，边界像元的类别与相邻片对不上。tile_overlap > 0 时相邻切片重叠、
最后一片贴影像边缘，各片的 logits 按中心权重加权后再取最大类。这里用合成的 logits（按位置给定的"真值"）
验证：网格铺满、起点是偶数、重叠区权重和为常数、行带之间交接不错行、失败的片只影响它独占的像元、奇数边长不出空洞。
"""

import functools
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
import rasterio
from rasterio.transform import from_origin

from applications.inference import standalone
from applications.inference.standalone import (
    NODATA_CLASS,
    BandBlender,
    blend_weights,
    plan_tiles,
)

CLASSES = len(standalone.PALETTE)


def truth_label(rows, columns, row0, column0):
    """按位置给定的"真值"类别：随行列变化，行带交接错一行就会露馅。"""
    grid = np.arange(row0, row0 + rows)[:, None] + 3 * np.arange(column0, column0 + columns)[None, :]
    return (grid % CLASSES).astype(np.uint8)


def one_hot(label):
    logits = np.zeros((CLASSES,) + label.shape, dtype=np.float32)
    logits[label, np.indices(label.shape)[0], np.indices(label.shape)[1]] = 8.0
    return logits


def band_inputs(tiles, drop=()):
    """给一条带的各片准备（logits、无效区、原图）；drop 里的片 logits 为 None（模拟推理失败）。"""
    logits_list, invalid_list, source_list = [], [], []
    for tile in tiles:
        block_h, block_w = math.ceil(tile.height / 2), math.ceil(tile.width / 2)
        label = truth_label(block_h, block_w, tile.row_off // 2, tile.col_off // 2)
        logits_list.append(None if tile in drop else one_hot(label))
        invalid_list.append(np.zeros((block_h, block_w), dtype=bool))
        source_list.append(np.full((block_h, block_w, 3), 200, dtype=np.uint8))
    return logits_list, invalid_list, source_list


def run_blender(tiles, out_width, out_height, drop=()):
    blender = BandBlender(tiles, out_width, out_height, CLASSES)
    blocks = []
    for index, band in enumerate(blender.bands):
        logits_list, invalid_list, source_list = band_inputs(band, drop)
        next_row_off = blender.bands[index + 1][0].row_off if index + 1 < len(blender.bands) else None
        blocks.append(blender.finish_band(band, logits_list, invalid_list, source_list, next_row_off))
    return blocks


class PlanTilesTest(unittest.TestCase):
    def test_zero_overlap_keeps_the_legacy_grid(self):
        tiles = plan_tiles(2500, 1100)
        self.assertEqual([(0, 0, 1024, 1024), (0, 1024, 1024, 1024), (0, 2048, 1024, 452),
                          (1024, 0, 76, 1024), (1024, 1024, 76, 1024), (1024, 2048, 76, 452)],
                         [(t.row_off, t.col_off, t.height, t.width) for t in tiles])
        self.assertEqual(tiles, plan_tiles(2500, 1100, overlap=0.0))

    def test_overlapping_grid_covers_everything_with_even_offsets(self):
        for overlap in (0.125, 0.25):
            for width, height in ((6144, 6144), (3000, 2048), (1024, 800), (1025, 1023), (900, 900)):
                tiles = plan_tiles(width, height, overlap=overlap)
                cover = np.zeros((height, width), dtype=np.int32)
                for tile in tiles:
                    self.assertEqual(0, tile.row_off % 2, (width, height, tile))
                    self.assertEqual(0, tile.col_off % 2, (width, height, tile))
                    cover[tile.row_off:tile.row_off + tile.height, tile.col_off:tile.col_off + tile.width] += 1
                # 边长是奇数时最外一行/列源像元没有片覆盖（成果里沿用邻行，见 BandBlender）
                interior = cover[:height - height % 2, :width - width % 2]
                self.assertGreaterEqual(int(interior.min()), 1, (overlap, width, height))
        self.assertEqual(36, len(plan_tiles(6144, 6144)))
        self.assertEqual(49, len(plan_tiles(6144, 6144, overlap=0.125)))
        self.assertEqual(64, len(plan_tiles(6144, 6144, overlap=0.25)))

    def test_last_tile_hugs_the_edge_and_shift_moves_interior_tiles(self):
        columns = sorted({tile.col_off for tile in plan_tiles(6144, 6144, overlap=0.125)})
        self.assertEqual([0, 896, 1792, 2688, 3584, 4480, 5120], columns)
        shifted = sorted({tile.col_off for tile in plan_tiles(6144, 6144, overlap=0.125, shift=448)})
        self.assertEqual([0, 448, 1344, 2240, 3136, 4032, 4928, 5120], shifted)

    def test_half_overlap_covers_every_pixel_with_a_tile_core(self):
        # 50%：步长 512，起点 0、512、…、5120，每个像元离某一片的边都至少 256 个源像元
        tiles = plan_tiles(6144, 6144, overlap=0.5)
        self.assertEqual(121, len(tiles))
        self.assertEqual(list(range(0, 5121, 512)), sorted({tile.col_off for tile in tiles}))
        self.assertEqual(0, tiles[-1].col_off + tiles[-1].width - 6144)
        self.assertEqual(standalone.DEFAULT_TILE_OVERLAP, 0.5)
        from applications.inference import jobs

        self.assertEqual(standalone.OVERLAP_CHOICES, jobs.STANDALONE_OVERLAP_CHOICES)
        self.assertEqual(jobs.DEFAULT_TILE_OVERLAP, standalone.DEFAULT_TILE_OVERLAP)

    def test_unknown_overlap_is_rejected(self):
        with self.assertRaises(ValueError):
            plan_tiles(100, 100, overlap=0.4)


class BlendWeightsTest(unittest.TestCase):
    def test_weights_peak_at_the_center_and_sum_to_a_constant_in_the_overlap(self):
        size = 16
        weights = blend_weights(size, size)
        self.assertAlmostEqual(1.0, float(weights[size // 2 - 1, size // 2 - 1]))
        self.assertGreater(float(weights[0, 0]), 0.0)
        overlap = 6
        left = weights[:, size - overlap:]      # 左边那片重叠区的权重
        right = weights[:, :overlap]            # 右边那片同一批像元的权重（行起点相同）
        totals = left + right
        self.assertTrue(np.allclose(totals, totals[:, :1]), "同一行里重叠区各列的权重之和是常数")
        share = left / (left + right)           # 左边那片在融合里占的份额
        self.assertTrue(np.allclose(share, share[:1, :]), "份额只取决于在重叠区里的位置，与行无关：加权平均在拼接处连续")


class BandBlenderTest(unittest.TestCase):
    def test_blended_labels_equal_the_truth_across_tile_and_band_seams(self):
        width, height = 40, 24
        tiles = plan_tiles(width, height, slice_size=8, overlap=0.25)
        out_width, out_height = math.ceil(width / 2), math.ceil(height / 2)
        expected = truth_label(out_height, out_width, 0, 0)
        blocks = run_blender(tiles, out_width, out_height)
        mosaic = np.full((out_height, out_width), NODATA_CLASS, dtype=np.uint8)
        for row0, label, overlay, source, invalid in blocks:
            self.assertEqual(row0, mosaic.shape[0] - (out_height - row0))     # 行带首尾相接
            self.assertFalse(invalid.any())
            self.assertEqual((label.shape[0], out_width, 3), overlay.shape)
            mosaic[row0:row0 + label.shape[0]] = label
        np.testing.assert_array_equal(expected, mosaic)

    def test_failed_tile_only_blanks_the_pixels_it_alone_covers(self):
        width, height = 40, 24
        tiles = plan_tiles(width, height, slice_size=8, overlap=0.25)
        out_width, out_height = math.ceil(width / 2), math.ceil(height / 2)
        expected = truth_label(out_height, out_width, 0, 0)
        def uniquely_covered(victim):
            alone = np.ones((out_height, out_width), dtype=bool)
            for tile in tiles:
                if tile is not victim:
                    alone[tile.row_off // 2:math.ceil((tile.row_off + tile.height) / 2),
                          tile.col_off // 2:math.ceil((tile.col_off + tile.width) / 2)] = False
            return alone

        victim = next(tile for tile in tiles if uniquely_covered(tile).any())   # 贴边那几片被邻居完全盖住，没有独占像元
        alone = uniquely_covered(victim)
        blocks = run_blender(tiles, out_width, out_height, drop=[victim])
        mosaic = np.full((out_height, out_width), NODATA_CLASS, dtype=np.uint8)
        for row0, label, *_ in blocks:
            mosaic[row0:row0 + label.shape[0]] = label
        alone = np.ones((out_height, out_width), dtype=bool)
        for tile in tiles:
            if tile is victim:
                continue
            alone[tile.row_off // 2:math.ceil((tile.row_off + tile.height) / 2),
                  tile.col_off // 2:math.ceil((tile.col_off + tile.width) / 2)] = False
        self.assertTrue((mosaic[alone] == NODATA_CLASS).all())
        keep = ~alone
        np.testing.assert_array_equal(expected[keep], mosaic[keep])

    def test_invalid_pixels_are_nodata_and_show_the_source(self):
        tiles = plan_tiles(16, 8, slice_size=8, overlap=0.25)
        blender = BandBlender(tiles, 8, 4, CLASSES)
        logits_list, invalid_list, source_list = band_inputs(blender.bands[0])
        invalid_list[0][1, 1] = True
        _, label, overlay, _, invalid = blender.finish_band(blender.bands[0], logits_list, invalid_list, source_list, None)
        self.assertEqual(NODATA_CLASS, label[1, 1])
        self.assertTrue(invalid[1, 1])
        self.assertEqual((200, 200, 200), tuple(int(v) for v in overlay[1, 1]))

    def test_odd_source_size_extends_the_last_row_and_column(self):
        width, height = 41, 25
        tiles = plan_tiles(width, height, slice_size=8, overlap=0.25)
        out_width, out_height = math.ceil(width / 2), math.ceil(height / 2)
        blocks = run_blender(tiles, out_width, out_height)
        mosaic = np.zeros((out_height, out_width), dtype=np.uint8)
        written = np.zeros((out_height, out_width), dtype=bool)
        for row0, label, *_ in blocks:
            mosaic[row0:row0 + label.shape[0]] = label
            written[row0:row0 + label.shape[0]] = True
        self.assertTrue(written.all())
        self.assertNotEqual(NODATA_CLASS, int(mosaic.max()))
        expected = truth_label(out_height, out_width, 0, 0)
        np.testing.assert_array_equal(expected[:-1, :-1], mosaic[:-1, :-1])
        np.testing.assert_array_equal(mosaic[-2, :-1], mosaic[-1, :-1])
        np.testing.assert_array_equal(mosaic[:, -2], mosaic[:, -1])


class BlendedRasterFlowTest(unittest.TestCase):
    """整幅流程：GeoTIFF → 切片 → 假的 logits → 融合 → 成果文件。"""

    def test_overlap_run_writes_the_truth_without_nodata(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image_path = root / "scene.tif"
            rows, columns = 1200, 1500
            grid = plan_tiles(columns, rows, overlap=0.125)
            # 模型输入是 resize 之后的文件：名字前多了一段随机 md5，去掉前缀就是切片名
            tile_by_name = {f"tile_{tile.row:05d}_{tile.col:05d}.png": tile for tile in grid}
            rng = np.random.default_rng(7)
            rgb = rng.integers(30, 230, size=(3, rows, columns), dtype=np.uint8)
            with rasterio.open(image_path, "w", driver="GTiff", width=columns, height=rows, count=3, dtype="uint8",
                               crs="EPSG:3857", transform=from_origin(11218000, 3005000, 4.8, 4.8)) as dst:
                dst.write(rgb)
            out_dir = root / "out"
            seen = []

            def logits_runner(*, model_dir, names, progress_offset=0, progress_total=None):
                for index, name in enumerate(names):
                    tile = tile_by_name[name.split("_", 1)[1]]
                    block_h, block_w = math.ceil(tile.height / 2), math.ceil(tile.width / 2)
                    seen.append((progress_offset + index + 1, progress_total))
                    yield name, one_hot(truth_label(block_h, block_w, tile.row_off // 2, tile.col_off // 2))

            result = standalone._classify_raster(
                image_path=image_path, out_dir=out_dir, work_dir=root / "work", tile_runner=None,
                prehandle=0, denoise=0, device="cpu", overlap=0.125, logits_runner=logits_runner,
            )
            self.assertEqual(0, result["failed_tiles"])
            self.assertEqual(len(grid), result["tiles"])
            self.assertEqual((len(grid), len(grid)), seen[-1], "进度按整幅影像计，最后一片做完等于总数")
            self.assertEqual({len(grid)}, {total for _, total in seen})
            expected = truth_label(math.ceil(rows / 2), math.ceil(columns / 2), 0, 0)
            with rasterio.open(out_dir / "label.tif") as label:
                self.assertEqual((math.ceil(rows / 2), math.ceil(columns / 2)), (label.height, label.width))
                self.assertEqual("EPSG:3857", label.crs.to_string())
                np.testing.assert_array_equal(expected, label.read(1))
            with rasterio.open(out_dir / "overlay.tif") as overlay:
                self.assertEqual((3, math.ceil(rows / 2), math.ceil(columns / 2)), overlay.read().shape)
                self.assertEqual("EPSG:3857", overlay.crs.to_string())
            metadata = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
            self.assertEqual(0.125, metadata["tile_overlap"])
            self.assertEqual(int(expected.size), sum(metadata["class_counts"].values()))
            for name in ("label.tif", "overlay.tif", "preview.jpg", "source.jpg"):
                self.assertTrue((out_dir / name).is_file(), name)

    def test_model_resolution_logits_are_aligned_to_the_output_grid(self):
        """模型输出是模型分辨率（每片都被拉成正方形送进模型），融合前要对齐到这片应有的成果尺寸。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image_path = root / "scene.tif"
            rows, columns = 448, 640                      # 各片起点在成果坐标里都是 8 的倍数，各片的模型网格彼此对齐
            grid = plan_tiles(columns, rows, slice_size=256, overlap=0.25)
            self.assertEqual(6, len(grid))
            tile_by_name = {f"tile_{tile.row:05d}_{tile.col:05d}.png": tile for tile in grid}
            expected = truth_label(math.ceil(rows / 2), math.ceil(columns / 2), 0, 0)
            rng = np.random.default_rng(3)
            rgb = rng.integers(30, 230, size=(3, rows, columns), dtype=np.uint8)
            with rasterio.open(image_path, "w", driver="GTiff", width=columns, height=rows, count=3, dtype="uint8",
                               crs="EPSG:3857", transform=from_origin(11218000, 3005000, 4.8, 4.8)) as dst:
                dst.write(rgb)

            def logits_runner(*, model_dir, names, progress_offset=0, progress_total=None):
                for name in names:
                    tile = tile_by_name[name.split("_", 1)[1]]
                    top, left = tile.row_off // 2, tile.col_off // 2
                    side = tile.height // 2 // 8              # 模型分辨率：比成果小 8 倍
                    # 模型像元 (i, j) 落在成果坐标 top+4+8i、left+4+8j 上（线性重采样 ×8 的格点）
                    label = expected[top + 4:top + 4 + 8 * side:8, left + 4:left + 4 + 8 * side:8]
                    yield name, one_hot(np.ascontiguousarray(label))

            with mock.patch.object(standalone, "plan_tiles", functools.partial(plan_tiles, slice_size=256)):
                result = standalone._classify_raster(
                    image_path=image_path, out_dir=root / "out", work_dir=root / "work", tile_runner=None,
                    prehandle=0, denoise=0, device="cpu", overlap=0.25, logits_runner=logits_runner)
            self.assertEqual(0, result["failed_tiles"])
            self.assertEqual(len(grid), result["tiles"])
            with rasterio.open(root / "out" / "label.tif") as label:
                mosaic = label.read(1)
            self.assertEqual(expected.shape, mosaic.shape)
            # 格点处的类别必须落对位置（两片重叠处两边给出同一类，权重不影响）；格点之间是插值，不要求
            np.testing.assert_array_equal(expected[4::8, 4::8], mosaic[4::8, 4::8])

    def test_overlap_needs_a_logits_runner_and_a_known_ratio(self):
        with self.assertRaises(ValueError):
            standalone.run_standalone_segmentation(
                image_paths=["x.tif"], work_dir=Path("w"), tile_runner=None, tile_overlap=0.4, logits_runner=lambda **_: ())
        with tempfile.TemporaryDirectory() as temp:
            image_path = Path(temp) / "small.tif"
            with rasterio.open(image_path, "w", driver="GTiff", width=64, height=48, count=3, dtype="uint8",
                               transform=from_origin(0, 48, 1, 1)) as dst:
                dst.write(np.full((3, 48, 64), 120, dtype=np.uint8))
            with self.assertRaisesRegex(ValueError, "logits"):
                standalone.run_standalone_segmentation(
                    image_paths=[str(image_path)], work_dir=Path(temp) / "work", tile_runner=None,
                    tile_overlap=0.25, logits_runner=None)


if __name__ == "__main__":
    unittest.main()
