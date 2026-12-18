"""变化矩阵统一比较网格回归（2026-11-28）。

生产实测：同一矿山两期 label 的 CRS/范围/分辨率不同（EPSG:4326 与 EPSG:3857 混用、
均重采样为 512×512），原实现按行列下标逐像素比较，比较的是不同地面位置。
这里用同一块地面、两种网格构造两期 label，断言矩阵只反映真实的地类转移。
"""
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_bounds
from rasterio.warp import transform_bounds

from applications.project_hub._geometry import geometry_area_m2
from applications.project_hub.change_matrix_grid import (
    GRID_SIDECAR,
    aligned_label_matrix,
    read_grid_sidecar,
    write_aligned_matrix_files,
)
from applications.kml_roi.change_matrix import CLASS_NAMES

# 云南大理附近一块约 400 m × 330 m 的矿区
WEST, SOUTH, EAST, NORTH = 100.3396, 25.6406, 100.3436, 25.6436
ROI = {
    "type": "Polygon",
    "coordinates": [[[WEST, SOUTH], [EAST, SOUTH], [EAST, NORTH], [WEST, NORTH], [WEST, SOUTH]]],
}
MID_LON = (WEST + EAST) / 2.0


def _write_label(path, crs, bounds, width, height, classify):
    """按地面经度给每个像元赋类别：classify(lon) -> class code。"""
    transform = from_bounds(*bounds, width, height)
    data = np.full((height, width), 255, dtype=np.uint8)
    for col in range(width):
        x, _y = transform * (col + 0.5, 0.5)
        if crs == "EPSG:3857":
            lon = math.degrees(x / 6378137.0)
        else:
            lon = x
        data[:, col] = classify(lon)
    with rasterio.open(
        path, "w", driver="GTiff", height=height, width=width, count=1, dtype="uint8",
        nodata=255, crs=crs, transform=transform,
    ) as dataset:
        dataset.write(data, 1)


class TestAlignedChangeMatrix(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="cm-grid-"))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_mixed_crs_same_ground_gives_pure_diagonal(self):
        # 两期地类完全相同：西半草地(0)、东半林地(1)。旧期 4326 粗网格，新期 3857 细网格且范围不同。
        same = lambda lon: 0 if lon < MID_LON else 1  # noqa: E731
        old = self.root / "old.tif"
        new = self.root / "new.tif"
        _write_label(old, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 512, 512, same)
        bounds_3857 = transform_bounds("EPSG:4326", "EPSG:3857", WEST, SOUTH, EAST + 0.002, NORTH)
        _write_label(new, "EPSG:3857", bounds_3857, 512, 300, same)

        pixels, _grid, coverage = aligned_label_matrix(old, new, ROI, 2022, 2025)
        off_diagonal = int(pixels.sum() - np.trace(pixels))
        # 最近邻重采样在地类分界处最多错一列像元
        self.assertLess(off_diagonal / pixels.sum(), 0.01)
        self.assertGreater(pixels[0, 0], 0)
        self.assertGreater(pixels[1, 1], 0)
        self.assertAlmostEqual(coverage["common_valid_ratio"], 1.0, delta=0.02)

    def test_real_change_detected_after_alignment(self):
        old = self.root / "old.tif"
        new = self.root / "new.tif"
        _write_label(old, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 400, 300, lambda lon: 1)  # 全林地
        _write_label(  # 新期东半变裸地(4)
            new, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 200, 150, lambda lon: 1 if lon < MID_LON else 4
        )
        pixels, _grid, _coverage = aligned_label_matrix(old, new, ROI, 2022, 2025)
        share_forest_to_bare = pixels[1, 4] / pixels[1].sum()
        self.assertAlmostEqual(share_forest_to_bare, 0.5, delta=0.02)

    def test_partial_overlap_coverage_and_areas(self):
        old = self.root / "old.tif"
        new = self.root / "new.tif"
        _write_label(old, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 400, 300, lambda lon: 0)
        # 新期影像只覆盖矿区西半
        _write_label(new, "EPSG:4326", (WEST, SOUTH, MID_LON, NORTH), 200, 300, lambda lon: 0)
        pixels, grid, coverage = aligned_label_matrix(old, new, ROI, 2022, 2025)

        roi_area = geometry_area_m2(ROI)
        self.assertAlmostEqual(coverage["roi_area_m2"] / roi_area, 1.0, delta=0.02)
        self.assertAlmostEqual(coverage["old_valid_ratio"], 1.0, delta=0.02)
        self.assertAlmostEqual(coverage["new_valid_ratio"], 0.5, delta=0.02)
        self.assertAlmostEqual(coverage["common_valid_ratio"], 0.5, delta=0.02)
        self.assertAlmostEqual(
            coverage["common_valid_area_m2"], pixels.sum() * grid["pixel_area_m2"], delta=1.0
        )
        self.assertTrue(coverage["grid_crs"].startswith("EPSG:326"))
        self.assertIn("不代表整个矿区", coverage["note"])

    def test_no_overlap_yields_empty_matrix(self):
        old = self.root / "old.tif"
        new = self.root / "new.tif"
        _write_label(old, "EPSG:4326", (WEST, SOUTH, MID_LON, NORTH), 200, 300, lambda lon: 0)
        _write_label(new, "EPSG:4326", (MID_LON, SOUTH, EAST, NORTH), 200, 300, lambda lon: 0)
        pixels, _grid, coverage = aligned_label_matrix(old, new, ROI, 2022, 2025)
        self.assertEqual(int(pixels.sum()), 0)
        self.assertEqual(coverage["common_valid_area_m2"], 0)

    def test_without_roi_ratios_are_null(self):
        old = self.root / "old.tif"
        new = self.root / "new.tif"
        _write_label(old, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 100, 100, lambda lon: 0)
        _write_label(new, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 100, 100, lambda lon: 0)
        _pixels, _grid, coverage = aligned_label_matrix(old, new, None, 2022, 2025)
        self.assertIsNone(coverage["roi_area_m2"])
        self.assertIsNone(coverage["common_valid_ratio"])
        self.assertGreater(coverage["common_valid_area_m2"], 0)

    def test_files_keep_legacy_csv_format_and_sidecar(self):
        old = self.root / "old.tif"
        new = self.root / "new.tif"
        _write_label(old, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 100, 100, lambda lon: 0)
        _write_label(new, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 100, 100, lambda lon: 1)
        pixels, grid, coverage = aligned_label_matrix(old, new, ROI, 2022, 2025)
        out = self.root / "out"
        write_aligned_matrix_files(out, CLASS_NAMES, pixels, grid, coverage)
        header = (out / "change_matrix_pixels.csv").read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(header, "class," + ",".join(CLASS_NAMES))
        sidecar = read_grid_sidecar(out)
        self.assertAlmostEqual(sidecar["pixel_area_m2"], grid["pixel_area_m2"])
        self.assertAlmostEqual(sum(map(sum, sidecar["area_m2"])), coverage["common_valid_area_m2"], delta=1.0)
        self.assertTrue((out / GRID_SIDECAR).is_file())


class TestStatsPixelArea(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="cm-area-"))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_sidecar_pixel_area_wins(self):
        from applications.api.stats import _pixel_area_m2

        (self.root / GRID_SIDECAR).write_text(json.dumps({"pixel_area_m2": 0.81}), encoding="utf-8")
        self.assertAlmostEqual(_pixel_area_m2(self.root), 0.81)

    def test_legacy_3857_label_area_is_true_metres(self):
        """后端审查 BR-02：旧实现把 3857 米制坐标当纬度取 cos²，面积可只剩真值 22%。"""
        from applications.api.stats import _pixel_area_m2

        bounds = transform_bounds("EPSG:4326", "EPSG:3857", WEST, SOUTH, EAST, NORTH)
        _write_label(self.root / "1+2024_label.tif", "EPSG:3857", bounds, 100, 100, lambda lon: 0)
        area = _pixel_area_m2(self.root)
        expected = geometry_area_m2(ROI) / (100 * 100)
        self.assertAlmostEqual(area / expected, 1.0, delta=0.02)


if __name__ == "__main__":
    unittest.main()
