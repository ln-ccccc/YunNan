"""编辑器近距离底图回归（2026-11-28）：窗口读取、分辨率、四角配准。"""
import io
import math
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.transform import from_bounds
from rasterio.warp import transform as warp_points
from rasterio.warp import transform_bounds

from applications.project_hub.editor_imagery import EditorImageryUnavailable, _render

# 约 1.1 m/像元的县域影像中，矿区只占一小块
WEST, SOUTH, EAST, NORTH = 100.30, 25.60, 100.40, 25.70
MINE = (100.3396, 25.6406, 100.3436, 25.6436)
MARKER = (100.3416, 25.6421)  # 矿区中心附近的一个标记点


def _write_rgb(path, crs, bounds_4326, width, height, marker=None):
    bounds = transform_bounds("EPSG:4326", crs, *bounds_4326) if crs != "EPSG:4326" else bounds_4326
    transform = from_bounds(*bounds, width, height)
    data = np.full((3, height, width), 60, dtype=np.uint8)
    if marker is not None:
        xs, ys = warp_points("EPSG:4326", crs, [marker[0]], [marker[1]])
        col, row = ~transform * (xs[0], ys[0])
        data[:, int(row) - 2:int(row) + 3, int(col) - 2:int(col) + 3] = 255
    with rasterio.open(path, "w", driver="GTiff", height=height, width=width, count=3,
                       dtype="uint8", crs=crs, transform=transform) as dataset:
        dataset.write(data)


def _mercator(lon, lat):
    return 6378137.0 * math.radians(lon), 6378137.0 * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


class TestEditorImageryRender(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="editor-imagery-"))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def _assert_marker_registered(self, png_bytes, meta):
        image = np.asarray(Image.open(io.BytesIO(png_bytes)))
        bright = np.argwhere(image[:, :, 0] > 200)
        self.assertTrue(len(bright), "标记点应出现在输出影像里")
        row, col = bright.mean(axis=0)
        # 按 image source 四角（3857 下线性）把像素位置换回经纬度，与标记点比较
        (lon0, lat0), (lon1, _), (_, lat2), _ = meta["coordinates"]
        x0, y0 = _mercator(lon0, lat0)
        x1, _ = _mercator(lon1, lat0)
        _, y2 = _mercator(lon0, lat2)
        x = x0 + (col + 0.5) / meta["width"] * (x1 - x0)
        y = y0 + (row + 0.5) / meta["height"] * (y2 - y0)
        mx, my = _mercator(*MARKER)
        error_m = math.hypot(x - mx, y - my) * math.cos(math.radians(MARKER[1]))
        self.assertLess(error_m, 3.0, f"配准误差 {error_m:.2f} m")

    def test_utm_source_reprojected_window_at_native_resolution(self):
        source = self.root / "utm.tif"
        # UTM 47N，约 1.1 m/像元（10 km × 11 km）
        _write_rgb(source, "EPSG:32647", (WEST, SOUTH, EAST, NORTH), 9100, 10100, marker=MARKER)
        png, meta = _render(source, MINE)
        self.assertLess(meta["native_resolution_m"], 1.25)
        self.assertLessEqual(max(meta["width"], meta["height"]), 4096)
        # 只读矿区窗口：输出远小于整幅
        self.assertLess(meta["width"], 1000)
        self._assert_marker_registered(png, meta)

    def test_geographic_source_registered(self):
        source = self.root / "wgs84.tif"
        _write_rgb(source, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 9000, 10000, marker=MARKER)
        png, meta = _render(source, MINE)
        self._assert_marker_registered(png, meta)

    def test_huge_window_is_capped(self):
        source = self.root / "big.tif"
        _write_rgb(source, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 12000, 12000)
        _png, meta = _render(source, (WEST, SOUTH, EAST, NORTH))
        self.assertLessEqual(max(meta["width"], meta["height"]), 4096)
        self.assertGreater(meta["display_resolution_m"], meta["native_resolution_m"])

    def test_source_not_covering_mine_is_reported(self):
        source = self.root / "elsewhere.tif"
        _write_rgb(source, "EPSG:4326", (101.0, 26.0, 101.1, 26.1), 100, 100)
        with self.assertRaises(EditorImageryUnavailable):
            _render(source, MINE)

    def test_coverage_ratio_reports_how_much_of_the_mine_has_imagery(self):
        """影像只盖住矿区一部分时 coverage_ratio 如实反映；不传矿区边界则不计算。"""
        mine_polygon = {
            "type": "Polygon",
            "coordinates": [[
                [MINE[0], MINE[1]], [MINE[2], MINE[1]], [MINE[2], MINE[3]],
                [MINE[0], MINE[3]], [MINE[0], MINE[1]],
            ]],
        }
        half = self.root / "west-half.tif"
        # 影像东边界止于矿区中线：矿区西半边有影像、东半边没有
        _write_rgb(half, "EPSG:4326", (WEST, SOUTH, (MINE[0] + MINE[2]) / 2, NORTH), 9000, 10000)
        _png, meta = _render(half, MINE, mine_polygon)
        # 窗口已裁到影像幅面内：不能数窗口里的有效像元（那会得到 100%），要按矿区与幅面求交
        self.assertAlmostEqual(meta["coverage_ratio"], 0.5, delta=0.01)
        full = self.root / "full.tif"
        _write_rgb(full, "EPSG:4326", (WEST, SOUTH, EAST, NORTH), 9000, 10000)
        _png, meta = _render(full, MINE, mine_polygon)
        self.assertEqual(meta["coverage_ratio"], 1.0)
        _png, meta = _render(full, MINE)
        self.assertIsNone(meta["coverage_ratio"])


if __name__ == "__main__":
    unittest.main()
