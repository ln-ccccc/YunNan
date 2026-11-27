# -*- coding: utf-8 -*-
"""编辑器近距离底图：成果当年的原始影像（2026-11-28）。

验收复审：项目底图约 4.3 m/像元且只切到 Z15/Z16，编辑器按图斑放大后一个底图像元被拉到
约 27 个屏幕像素；而同矿当年推理用的原始影像约 1.1 m/像元。这里把该原始影像在矿区外包框
（外扩一圈）内的窗口重投影到 EPSG:3857，输出一张带四角坐标的 PNG，编辑器以 image source
叠在项目底图之上。3857 下图像四角与 MapLibre 的线性映射一致，配准无近似误差。

- 只读矿区窗口（WarpedVRT 按窗口取数），不整读县域大图；长边封顶 _MAX_EDGE_PX
- 结果按（源文件路径/大小/修改时间、ROI、参数版本）缓存到项目派生目录，重复打开直接读盘
- 影像来源与成果严格对应：优先成果自己的推理任务，否则同年份最近一次推理输入
"""
import hashlib
import io
import math
import json
import os
import uuid
from pathlib import Path

import numpy as np
import rasterio
from affine import Affine
from PIL import Image
from rasterio.enums import Resampling
from rasterio.vrt import WarpedVRT
from rasterio.warp import calculate_default_transform, transform_bounds

from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path

_MAX_EDGE_PX = 4096
_MARGIN_RATIO = 0.15
_CACHE_VERSION = 2


class EditorImageryUnavailable(Exception):
    """没有可用的当年原始影像（不是错误：编辑器退回项目底图并提示）。"""


def _pick_source(project_id, result):
    from applications.project_hub.project_map import list_project_original_imagery

    listing = list_project_original_imagery(project_id, result.mine_fid)
    candidates = [item for item in listing.get("items") or [] if item.get("file_exists")]
    own = [item for item in candidates if str(item.get("job_id")) == str(result.inference_job_id)]
    same_year = [item for item in candidates if item.get("year") == int(result.year)]
    chosen = (own or same_year or [None])[0]
    if chosen is None:
        raise EditorImageryUnavailable(f"{result.year} 年原始影像不存在或已被清理")
    path = resolve_storage_path(get_storage_root(), chosen["storage_key"])
    if not path.is_file():
        raise EditorImageryUnavailable(f"{result.year} 年原始影像文件缺失")
    return chosen, path


def _roi_bounds_4326(result):
    from shapely.geometry import shape

    try:
        geometry = json.loads(result.roi_geometry_json or "null")
    except (TypeError, ValueError):
        geometry = None
    if not isinstance(geometry, dict):
        raise EditorImageryUnavailable("成果缺少矿区边界，无法确定影像范围")
    west, south, east, north = shape(geometry).bounds
    pad_x = (east - west) * _MARGIN_RATIO or 0.0005
    pad_y = (north - south) * _MARGIN_RATIO or 0.0005
    return west - pad_x, south - pad_y, east + pad_x, north + pad_y


def _cache_dir(project_id):
    return resolve_storage_path(
        # 与其他派生缓存同在 outputs/ 下：可随时删除，下次打开编辑器重新生成
        get_storage_root(), Path("projects") / str(int(project_id)) / "outputs" / "editor-imagery"
    )


def _cache_key(path, bounds):
    stat = path.stat()
    raw = json.dumps(
        [_CACHE_VERSION, str(path), stat.st_size, int(stat.st_mtime), [round(v, 7) for v in bounds]]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _native_resolution_m(dataset):
    transform, _w, _h = calculate_default_transform(
        dataset.crs, "EPSG:3857", dataset.width, dataset.height, *dataset.bounds
    )
    return abs(transform.a)


def _render(path, bounds_4326):
    from applications.common.utils.tiff_processor import extract_rgb_from_multiband, normalize_array

    with rasterio.open(path) as src:
        if src.crs is None:
            raise EditorImageryUnavailable("原始影像缺少坐标系")
        src_bounds_4326 = transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=21)
        west = max(bounds_4326[0], src_bounds_4326[0])
        south = max(bounds_4326[1], src_bounds_4326[1])
        east = min(bounds_4326[2], src_bounds_4326[2])
        north = min(bounds_4326[3], src_bounds_4326[3])
        if west >= east or south >= north:
            raise EditorImageryUnavailable("原始影像不覆盖该矿区")
        minx, miny, maxx, maxy = transform_bounds("EPSG:4326", "EPSG:3857", west, south, east, north)
        native_m = _native_resolution_m(src)
        width = max(1, int(round((maxx - minx) / native_m)))
        height = max(1, int(round((maxy - miny) / native_m)))
        scale = min(1.0, _MAX_EDGE_PX / max(width, height))
        out_w, out_h = max(1, int(round(width * scale))), max(1, int(round(height * scale)))
        # 直接以输出网格建 VRT（变换与尺寸即目标 PNG），整读即可；GDAL 只取源影像对应区域
        target = Affine((maxx - minx) / out_w, 0.0, minx, 0.0, -(maxy - miny) / out_h, maxy)
        with WarpedVRT(
            src, crs="EPSG:3857", transform=target, width=out_w, height=out_h,
            resampling=Resampling.bilinear,
        ) as vrt:
            data = vrt.read()
            masks = vrt.read_masks()
        band_count = src.count
    rgb = extract_rgb_from_multiband(np.transpose(data, (1, 2, 0)), band_count)
    if np.issubdtype(rgb.dtype, np.floating):
        rgb = np.nan_to_num(rgb, nan=0.0, posinf=0.0, neginf=0.0)
    if rgb.dtype != np.uint8:
        rgb = normalize_array(rgb)
    alpha = np.where(np.all(masks > 0, axis=0), 255, 0).astype(np.uint8)
    buffer = io.BytesIO()
    Image.fromarray(np.dstack([rgb, alpha]), mode="RGBA").save(buffer, format="PNG", optimize=True)
    # 3857 外包框四角换回经纬度：MapLibre image source 的四角坐标（左上、右上、右下、左下）
    from rasterio.warp import transform as warp_points

    lons, lats = warp_points("EPSG:3857", "EPSG:4326", [minx, maxx, maxx, minx], [maxy, maxy, miny, miny])
    # 3857 米按 1/cos(纬度) 放大，给用户看的分辨率换成地面真米
    ground_scale = math.cos(math.radians((lats[0] + lats[2]) / 2.0))
    meta = {
        "coordinates": [[lons[i], lats[i]] for i in range(4)],
        "width": out_w,
        "height": out_h,
        "native_resolution_m": round(native_m * ground_scale, 3),
        "display_resolution_m": round((maxx - minx) / out_w * ground_scale, 3),
    }
    return buffer.getvalue(), meta


def _load_or_render(project_id, result):
    chosen, path = _pick_source(project_id, result)
    bounds = _roi_bounds_4326(result)
    cache_dir = _cache_dir(project_id)
    key = f"{int(result.id)}-{_cache_key(path, bounds)}"
    png_path = cache_dir / f"{key}.png"
    meta_path = cache_dir / f"{key}.json"
    if png_path.is_file() and meta_path.is_file():
        try:
            return json.loads(meta_path.read_text(encoding="utf-8")), png_path
        except (OSError, ValueError):
            pass
    png_bytes, meta = _render(path, bounds)
    meta.update({"year": int(result.year), "filename": chosen.get("filename"), "cache_key": key})
    cache_dir.mkdir(parents=True, exist_ok=True)
    for target, content in ((png_path, png_bytes), (meta_path, json.dumps(meta, ensure_ascii=False).encode("utf-8"))):
        temporary = cache_dir / f".{uuid.uuid4().hex}.tmp"
        temporary.write_bytes(content)
        os.replace(temporary, target)
    return meta, png_path


def get_result_source_imagery(project_id, result_id):
    """返回编辑器高清底图描述；没有可用影像时 available=False 并给出原因。"""
    from applications.project_hub.classification_results import _result_for_project

    result = _result_for_project(project_id, result_id)
    try:
        meta, _png = _load_or_render(project_id, result)
    except EditorImageryUnavailable as exc:
        return {"available": False, "year": int(result.year), "reason": str(exc)}
    return {
        **meta,
        "available": True,
        "image_url": (
            f"/api/projects/{int(project_id)}/classification-results/{int(result_id)}"
            f"/source-imagery.png?v={meta['cache_key']}"
        ),
    }


def get_result_source_imagery_png(project_id, result_id):
    from applications.project_hub.classification_results import _result_for_project

    result = _result_for_project(project_id, result_id)
    _meta, png_path = _load_or_render(project_id, result)
    return png_path
