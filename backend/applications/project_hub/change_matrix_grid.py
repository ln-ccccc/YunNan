# -*- coding: utf-8 -*-
"""变化矩阵的统一比较网格（2026-11-28）。

问题：推理 label 按年份保留各自源影像的 CRS、范围和分辨率（同一矿山 2024 期 EPSG:3857、
2026 期 EPSG:4326 很常见，且都重采样为 512×512）。原推理矩阵用 cv2 读掩膜 PNG、按
行列下标逐像素对比；生产 61 座双期矿山里 53 座两期像元偏移超过 5 个像元（中位数 363），
矩阵比较的是不同地面位置。审校矩阵虽对齐到旧期网格，但旧期网格未必覆盖整个矿区。

做法：以矿区外包框建立 UTM 米制网格（像元面积即 res²，不受 Web Mercator 面积失真影响），
分辨率取两期原生分辨率中较粗者；两期 label 用最近邻重投影到同一网格，矿区边界栅格化为掩膜。
矩阵只统计「两期均为有效类别且位于矿区内」的像元，同时给出两期各自及共同有效面积与占比。
"""
import json
import math
import os
import uuid
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from rasterio.crs import CRS
from rasterio.features import rasterize
from rasterio.warp import Resampling, calculate_default_transform, reproject, transform_bounds, transform_geom

CLASS_COUNT = 6
NODATA = 255
GRID_SIDECAR = "change_matrix_grid.json"
_MAX_GRID_PIXELS = 4096 * 4096
_MIN_RESOLUTION_M = 0.3
COVERAGE_NOTE = "变化矩阵仅统计两期均有有效分类、且位于矿区边界内的区域，不代表整个矿区。"


def utm_crs_for(lon, lat):
    zone = min(60, max(1, int((float(lon) + 180.0) // 6.0) + 1))
    return CRS.from_epsg((32600 if lat >= 0 else 32700) + zone)


def _label_bounds_4326(path):
    with rasterio.open(path) as dataset:
        return transform_bounds(dataset.crs, "EPSG:4326", *dataset.bounds, densify_pts=21)


def _native_resolution_m(path, dst_crs):
    with rasterio.open(path) as dataset:
        transform, _w, _h = calculate_default_transform(
            dataset.crs, dst_crs, dataset.width, dataset.height, *dataset.bounds
        )
    return max(abs(transform.a), abs(transform.e))


def build_comparison_grid(label_paths, roi_geometry_4326=None):
    """返回 dict(crs, transform, shape, resolution_m, pixel_area_m2, roi_geometry)。

    范围：有矿区边界时取边界外包框，否则取各期 label 外包框的并集。"""
    if roi_geometry_4326:
        from shapely.geometry import shape

        west, south, east, north = shape(roi_geometry_4326).bounds
    else:
        boxes = [_label_bounds_4326(path) for path in label_paths]
        west = min(box[0] for box in boxes)
        south = min(box[1] for box in boxes)
        east = max(box[2] for box in boxes)
        north = max(box[3] for box in boxes)
    crs = utm_crs_for((west + east) / 2.0, (south + north) / 2.0)
    minx, miny, maxx, maxy = transform_bounds("EPSG:4326", crs, west, south, east, north, densify_pts=21)
    resolution = max([_MIN_RESOLUTION_M] + [_native_resolution_m(path, crs) for path in label_paths])
    while True:
        width = max(1, int(math.ceil((maxx - minx) / resolution)))
        height = max(1, int(math.ceil((maxy - miny) / resolution)))
        if width * height <= _MAX_GRID_PIXELS:
            break
        resolution *= 1.25
    return {
        "crs": crs,
        "transform": Affine(resolution, 0.0, minx, 0.0, -resolution, maxy),
        "shape": (height, width),
        "resolution_m": resolution,
        "pixel_area_m2": resolution * resolution,
        "roi_geometry": roi_geometry_4326,
    }


def warp_label(path, grid):
    """label 最近邻重投影到比较网格；源范围外与无效类别统一为 NODATA。"""
    destination = np.full(grid["shape"], NODATA, dtype=np.uint8)
    with rasterio.open(path) as dataset:
        source_nodata = dataset.nodata if dataset.nodata is not None else NODATA
        reproject(
            source=rasterio.band(dataset, 1),
            destination=destination,
            src_nodata=source_nodata,
            dst_nodata=NODATA,
            dst_transform=grid["transform"],
            dst_crs=grid["crs"],
            resampling=Resampling.nearest,
        )
    destination[destination >= CLASS_COUNT] = NODATA
    return destination


def roi_mask(grid):
    roi = grid.get("roi_geometry")
    if not roi:
        return None
    projected = transform_geom("EPSG:4326", grid["crs"], roi)
    return rasterize(
        [(projected, 1)], out_shape=grid["shape"], transform=grid["transform"], fill=0, dtype="uint8"
    ).astype(bool)


def coverage_summary(grid, roi_pixels, old_pixels, new_pixels, common_pixels, old_year, new_year):
    area = grid["pixel_area_m2"]

    def ratio(value):
        return round(value / roi_pixels, 4) if roi_pixels else None

    return {
        "old_year": old_year,
        "new_year": new_year,
        "grid_crs": grid["crs"].to_string(),
        "pixel_size_m": round(grid["resolution_m"], 4),
        "roi_area_m2": round(roi_pixels * area, 1) if roi_pixels is not None else None,
        "old_valid_area_m2": round(old_pixels * area, 1),
        "new_valid_area_m2": round(new_pixels * area, 1),
        "common_valid_area_m2": round(common_pixels * area, 1),
        "old_valid_ratio": ratio(old_pixels),
        "new_valid_ratio": ratio(new_pixels),
        "common_valid_ratio": ratio(common_pixels),
        "note": COVERAGE_NOTE,
    }


def aligned_label_matrix(old_label, new_label, roi_geometry_4326, old_year, new_year):
    """两期 label 在统一网格上的转移像元矩阵与覆盖统计。返回 (pixels[6x6] int64, grid, coverage)。"""
    grid = build_comparison_grid([old_label, new_label], roi_geometry_4326)
    old = warp_label(old_label, grid)
    new = warp_label(new_label, grid)
    old_valid = old < CLASS_COUNT
    new_valid = new < CLASS_COUNT
    mask = roi_mask(grid)
    roi_pixels = None
    if mask is not None:
        old_valid &= mask
        new_valid &= mask
        roi_pixels = int(mask.sum())
    common = old_valid & new_valid
    index = old[common].astype(np.int64) * CLASS_COUNT + new[common].astype(np.int64)
    pixels = np.bincount(index, minlength=CLASS_COUNT * CLASS_COUNT).reshape(CLASS_COUNT, CLASS_COUNT)
    coverage = coverage_summary(
        grid, roi_pixels, int(old_valid.sum()), int(new_valid.sum()), int(common.sum()), old_year, new_year
    )
    return pixels.astype(np.int64), grid, coverage


def row_percent(pixels):
    row_totals = pixels.sum(axis=1, keepdims=True)
    return np.divide(
        pixels.astype(np.float64), row_totals,
        out=np.zeros(pixels.shape, dtype=np.float64), where=row_totals > 0,
    ) * 100.0


def write_aligned_matrix_files(out_dir, class_names, pixels, grid, coverage):
    """写出与旧格式兼容的两份 CSV，外加记录像元面积与覆盖率的网格侧车文件（原子替换）。"""
    import csv

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    percent = row_percent(pixels)
    tables = {
        "change_matrix_pixels.csv": [[name] + pixels[i].tolist() for i, name in enumerate(class_names)],
        "change_matrix_percent_rownorm.csv": [
            [name] + [f"{value:.2f}" for value in percent[i].tolist()] for i, name in enumerate(class_names)
        ],
    }
    for filename, rows in tables.items():
        temporary = out_dir / f".{uuid.uuid4().hex}.csv.tmp"
        with temporary.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["class"] + list(class_names))
            writer.writerows(rows)
        os.replace(temporary, out_dir / filename)
    sidecar = {
        "pixel_area_m2": grid["pixel_area_m2"],
        "coverage": coverage,
        "area_m2": [[round(float(v) * grid["pixel_area_m2"], 1) for v in row] for row in pixels.tolist()],
    }
    temporary = out_dir / f".{uuid.uuid4().hex}.json.tmp"
    temporary.write_text(json.dumps(sidecar, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, out_dir / GRID_SIDECAR)
    return sidecar


def read_grid_sidecar(fid_dir):
    path = Path(fid_dir) / GRID_SIDECAR
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def remove_matrix_files(out_dir):
    for name in ("change_matrix_pixels.csv", "change_matrix_percent_rownorm.csv", GRID_SIDECAR):
        try:
            (Path(out_dir) / name).unlink()
        except FileNotFoundError:
            pass
