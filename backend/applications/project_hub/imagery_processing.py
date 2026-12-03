"""影像裁剪与切片（S3，2026-09-22）。

- clip：按 GeoJSON 多边形（EPSG:4326）或矿山边界 + 外扩（米）窗口裁剪，
  产物落 projects/<id>/inputs/imagery/ 并登记 ProjectDataset；
- slice：按固定像素 / 固定面积（m²）网格实体切片，逐片登记数据集，
  过小边片丢弃并报告，总量上限防误操作；
- candidates：可操作影像清单（数据集 imagery + 推理输入）。

口径：外扩距离（米）按影像中心纬度换算为度，再换算像素窗口外扩。
"""
import base64
import contextlib
import io
import logging
import math
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import numpy as np
import rasterio
from PIL import Image
from rasterio.warp import transform_bounds, transform_geom
from rasterio.windows import Window, from_bounds

from applications.extensions import db
from applications.models.project import Project, ProjectDataset
from applications.project_hub.spatial_storage import (
    get_storage_root,
    resolve_storage_path,
    resolve_stored_file,
)

LOGGER = logging.getLogger(__name__)

# 切片默认与硬上限（防误操作产生数万小文件）
DEFAULT_SLICE_LIMIT = 64
MAX_SLICE_LIMIT = 256
# 边片不足标准尺寸该比例时丢弃（太小无分析价值）
MIN_TILE_RATIO = 0.2

_METERS_PER_DEG_LAT = 111320.0


class ImageryProcessingError(ValueError):
    """面向客户端的裁剪/切片错误（400 语义）。"""


# 重计算资源槽位（2026-11-24 自 main 分支移植，统计链移植的一部分）：设施本体在
# applications/common/utils/resource_slots.py（容器级跨进程文件锁信号量，满载排队、
# 超时拒绝）。这里保留兼容包装——超时翻译为 400 语义的 ImageryProcessingError。
# 当前消费者是审校矩阵栅格化（classification_stats.compute_revised_change_matrix）；
# clip/slice 入槽与预览/分析两池随 main 分支合并一并到位，不在本次移植范围。
from applications.common.utils.resource_slots import (  # noqa: E401
    _RECOMPUTE_QUEUE_TIMEOUT_SECONDS,
    SlotTimeoutError,
    recompute_budget_slot,
)


@contextlib.contextmanager
def _recompute_budget_slot(timeout=_RECOMPUTE_QUEUE_TIMEOUT_SECONDS):
    """重计算池兼容包装：超时翻译为 400 语义的 ImageryProcessingError。"""
    try:
        with recompute_budget_slot(timeout):
            yield
    except SlotTimeoutError as exc:
        raise ImageryProcessingError(str(exc)) from None


def _project_or_404(project_id):
    project = Project.query.filter_by(id=project_id, deleted_at=None).first()
    if project is None:
        raise ImageryProcessingError(f"项目不存在: {project_id}")
    return project


def _resolve_source(project, source_key):
    """数据源解析：优先按 dataset_id（正整数），否则按相对 storage_key。

    越界/非法路径一律 400（ImageryProcessingError），不回显服务器物理路径
    （收官审查 P2-1：裸 relative_to 的 ValueError 原文曾被 200 回显）。
    """
    text = str(source_key or "").strip()
    if text.isascii() and text.isdigit():
        dataset = ProjectDataset.query.filter_by(id=int(text), project_id=project.id).first()
        if dataset is None:
            raise ImageryProcessingError(f"数据集不存在: {text}")
        if not dataset.file_path:
            raise ImageryProcessingError("数据集未登记文件路径")
        # 统一双形态解析（契约 B）：相对键拼 storage 根，legacy 绝对路径仅在
        # 根内兼容——替代按进程 cwd 的 Path().resolve()（隐式环境耦合）
        try:
            path = resolve_stored_file(get_storage_root(), dataset.file_path)
        except ValueError:
            raise ImageryProcessingError("数据集影像路径不合法") from None
    else:
        if not text:
            raise ImageryProcessingError("缺少影像来源")
        storage_root = get_storage_root()
        # 受控根并集（2026-11-01 后续项③）：本项目沙箱（projects/<本项目id>/...）
        # 或全局投递区 incoming/（原始影像溯源同款并集，fix-plan 批次 3）——
        # 他项目 key / 绝对路径 / 目录遍历一律 400，浏览器不得提交服务器物理路径（AGENTS §6/§9）
        allowed_roots = [
            storage_root / "projects" / str(project.id),
            storage_root / "incoming",
        ]
        matched = None
        for root in allowed_roots:
            try:
                path = resolve_storage_path(storage_root, Path(text))
                path.relative_to(root)
                matched = path
                break
            except ValueError:
                continue
        if matched is None:
            raise ImageryProcessingError("影像来源路径不合法")
        path = matched
        if not path.is_file():
            raise ImageryProcessingError("影像文件不存在")
    return path


def list_imagery_candidates(project_id):
    # 延迟导入：service 依赖面大（assets/snapshots/exports…），模块级互引容易成环
    from applications.project_hub.service import dataset_owned_file

    project = _project_or_404(project_id)
    # 串行收集（DB 查询 + 目录列举），栅格头读取（is_file/open/stat/resolve，
    # 9p 挂载单文件 ~20ms）放线程池：项目 10 实测 581 个候选串行 11.5s，
    # 把影像候选清单拖过 BFF 15 秒超时线（2026-11-22，同 assets.py 修法）
    dataset_entries = []
    for dataset in ProjectDataset.query.filter_by(project_id=project.id, dataset_kind="imagery"):
        path = None
        if dataset.file_path:
            try:
                path = resolve_stored_file(get_storage_root(), dataset.file_path)
            except ValueError:
                path = None
        # 删除登记时是否连带删文件（裁剪/切片产物）：与 service.delete_dataset 同一判定，
        # 界面据此写确认文案（非 clip/slice 登记只解析一个 JSON，不查库不碰盘）
        dataset_entries.append((dataset, path, dataset_owned_file(project, dataset) is not None))
    input_entries = []
    # 项目影像输入目录（裁剪/切片产物与登记影像）：与 interpretation 输入同级
    for sub in ("imagery", "interpretation"):
        input_entries.extend(_iter_input_candidates(project.id, sub))

    def dataset_item(entry):
        dataset, path, deletes_file = entry
        summary = _raster_summary(path)
        return {
            "dataset_id": dataset.id,
            "display_name": dataset.display_name,
            "year": dataset.year_start,
            "deletes_file": deletes_file,
            **(summary or {"width": None, "height": None, "count": None, "crs": None, "size_bytes": None}),
        }

    def input_item(entry):
        raster, year = entry
        summary = _raster_summary(raster)
        if summary is None:
            return None
        return {
            "dataset_id": None,
            "display_name": raster.name,
            "deletes_file": None,
            # 相对 storage 根的 key（不向浏览器下发服务器绝对路径，AGENTS §6）
            "storage_key": _storage_key(raster),
            "year": year,
            **summary,
        }

    # 独立文件、独立 dataset 句柄的栅格头读取，GDAL 线程安全
    with ThreadPoolExecutor(max_workers=12) as pool:
        items = list(pool.map(dataset_item, dataset_entries))
        items += [item for item in pool.map(input_item, input_entries) if item is not None]
    return {"items": items, "count": len(items)}


def _iter_input_candidates(project_id, subdir):
    """扫描 inputs/<subdir>/ 下各年份目录的栅格文件（.hdr 伴生跳过）。

    imagery 子目录（裁剪/切片产物）无年份分层，文件直接平铺——两种布局都认。
    """
    inputs_root = resolve_storage_path(
        get_storage_root(), Path("projects") / str(project_id) / "inputs" / subdir
    )
    if not inputs_root.is_dir():
        return []
    # 布局 A：年份子目录（interpretation）
    year_dirs = [d for d in inputs_root.iterdir() if d.is_dir() and d.name.isdigit()]
    if year_dirs:
        return [
            (raster, int(year_dir.name))
            for year_dir in sorted(year_dirs, reverse=True)
            for raster in sorted(year_dir.iterdir())
            if raster.suffix.lstrip(".").lower() != "hdr"
        ]
    # 布局 B：平铺（imagery 裁剪/切片产物）
    return [
        (raster, None)
        for raster in sorted(inputs_root.iterdir())
        if raster.is_file() and raster.suffix.lstrip(".").lower() != "hdr"
    ]


def _storage_key(path):
    try:
        return Path(path).resolve().relative_to(get_storage_root()).as_posix()
    except ValueError:
        return None


def _dataset_key(out_path):
    """登记库 file_path 的唯一规范形态：storage 根相对键（契约 B）。
    绝对路径会让推理输入校验（仅认受控相对键）与跨环境快照导入同时死路
    （2026-10-24 审查 P1-1 的写入端病根）。"""
    key = _storage_key(out_path)
    if key is None:
        raise ImageryProcessingError("裁剪产物未落在受控项目存储内")
    return key


def _raster_summary(path):
    if path is None or not path.is_file():
        return None
    try:
        with rasterio.open(path) as src:
            return {
                "width": src.width,
                "height": src.height,
                "count": src.count,
                "crs": str(src.crs) if src.crs else None,
                "size_bytes": path.stat().st_size,
            }
    except Exception:
        return None


def preview_imagery(project_id, source_key, max_size=None):
    """降采样 RGB 预览 + EPSG:4326 bounds（2026-10-24 审查 P1-8：影像上手绘底图）。

    手绘多边形必须叠在所选影像本身上（真实地理绑定），替代前端按假想 bbox 换算的
    归一化坐标。仅受控来源（_resolve_source），长边 ≤2048 px 的 PNG（base64），
    降采样读不整读源影像；nodata/掩膜透传为 alpha，无效区不伪装成真实地物（P1-4 口径）。
    """
    project = _project_or_404(project_id)
    source_path = _resolve_source(project, source_key)
    try:
        max_px = int(max_size or 2048)
    except (TypeError, ValueError):
        max_px = 2048
    max_px = max(256, min(max_px, 2048))

    from applications.common.utils.tiff_processor import extract_rgb_from_multiband, normalize_array

    with rasterio.open(source_path) as src:
        if src.crs is None:
            raise ImageryProcessingError("影像缺少坐标系，无法生成地理绑定预览")
        band_count = src.count
        source_width, source_height = src.width, src.height
        scale = min(1.0, max_px / max(src.width, src.height))
        out_w = max(1, round(src.width * scale))
        out_h = max(1, round(src.height * scale))
        # decimated read：带 overview 的源由 GDAL 自动走金字塔，GB 级影像不整读
        data = src.read(out_shape=(src.count, out_h, out_w))
        masks = src.read_masks(out_shape=(src.count, out_h, out_w))
        west, south, east, north = transform_bounds(
            src.crs, "EPSG:4326", *src.bounds, densify_pts=21
        )

    rgb = extract_rgb_from_multiband(np.transpose(data, (1, 2, 0)), band_count)
    if np.issubdtype(rgb.dtype, np.floating):
        rgb = np.nan_to_num(rgb, nan=0.0, posinf=0.0, neginf=0.0)
    if rgb.dtype != np.uint8:
        rgb = normalize_array(rgb)
    if masks.size and not bool(np.all(masks > 0)):
        valid = np.all(masks > 0, axis=0)
        alpha = np.where(valid, 255, 0).astype(np.uint8)
    else:
        alpha = np.full((out_h, out_w), 255, dtype=np.uint8)
    buffer = io.BytesIO()
    Image.fromarray(np.dstack([rgb, alpha]), mode="RGBA").save(buffer, format="PNG", optimize=True)
    return {
        "bounds": {"west": west, "south": south, "east": east, "north": north},
        "width": out_w,
        "height": out_h,
        "source_width": source_width,
        "source_height": source_height,
        "png_base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
    }


def clip_imagery(project_id, payload):
    """按多边形/矿山边界 + 外扩（米）裁剪。返回新数据集摘要。"""
    project = _project_or_404(project_id)
    source_path = _resolve_source(project, payload.get("source"))
    geometry = payload.get("geometry")
    mine_fid = payload.get("mine_fid")
    buffer_meters = float(payload.get("buffer_meters") or 0)
    if buffer_meters < 0 or buffer_meters > 5000:
        raise ImageryProcessingError("外扩距离须在 0~5000 米之间")

    with rasterio.open(source_path) as src:
        if src.crs is None:
            raise ImageryProcessingError("影像缺少坐标系，无法按地理范围裁剪")
        if geometry is None and mine_fid is not None:
            geometry = _mine_geometry(project, mine_fid)
        if not isinstance(geometry, dict) or geometry.get("type") not in ("Polygon", "MultiPolygon"):
            raise ImageryProcessingError("裁剪范围必须是 Polygon/MultiPolygon GeoJSON")

        geom_src = transform_geom("EPSG:4326", src.crs, geometry, precision=6)
        minx, miny, maxx, maxy = _geom_bounds(geom_src)
        if minx >= maxx or miny >= maxy:
            raise ImageryProcessingError("裁剪范围无效（零面积）")

        # 外扩按 src.crs 单位换算：地理系（度）按中心纬度米→度；投影系（米）直接加
        # （收官审查 C2：投影系曾按度加导致外扩静默失效）
        if src.crs.is_geographic:
            center_lat = math.radians((src.bounds.top + src.bounds.bottom) / 2.0)
            buffer_x = buffer_meters / (_METERS_PER_DEG_LAT * max(math.cos(center_lat), 1e-6))
            buffer_y = buffer_meters / _METERS_PER_DEG_LAT
        else:
            buffer_x = buffer_meters
            buffer_y = buffer_meters
        minx -= buffer_x
        maxx += buffer_x
        miny -= buffer_y
        maxy += buffer_y

        try:
            window = from_bounds(minx, miny, maxx, maxy, src.transform)
            window = window.intersection(Window(0, 0, src.width, src.height)).round_offsets().round_lengths()
        except Exception:
            raise ImageryProcessingError("裁剪范围与影像无有效重叠") from None
        _guard_window_bytes(src, window)
        if window.width < 8 or window.height < 8:
            raise ImageryProcessingError("裁剪范围与影像无有效重叠（结果小于 8×8 像素）")

        data = src.read(window=window)
        masks = src.read_masks(window=window)
        out_transform = src.window_transform(window)
        out_profile = src.profile.copy()

    target_dir = _imagery_output_dir(project.id)
    out_name = f"clip_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.tif"
    out_path = target_dir / out_name
    out_profile.update(
        driver="GTiff", height=int(window.height), width=int(window.width),
        transform=out_transform, compress="lzw",
    )
    with rasterio.open(out_path, "w", **out_profile) as dst:
        dst.write(data)
        _copy_valid_mask(dst, masks)

    dataset = ProjectDataset(
        project_id=project.id,
        dataset_kind="imagery",
        display_name=f"裁剪 {payload.get('display_name') or source_path.name} (+{buffer_meters:g}m)",
        file_path=_dataset_key(out_path),
        source_format="tif",
        slice_config_json='{"origin":"clip"}',
    )
    db.session.add(dataset)
    db.session.commit()
    return {
        "dataset_id": dataset.id,
        "display_name": dataset.display_name,
        "storage_key": _storage_key(out_path),
        "width": int(window.width),
        "height": int(window.height),
        "buffer_meters": buffer_meters,
    }


def slice_imagery(project_id, payload):
    """按固定像素/固定面积网格实体切片，逐片登记数据集。"""
    project = _project_or_404(project_id)
    source_path = _resolve_source(project, payload.get("source"))
    mode = str(payload.get("mode") or "").strip()
    tile_pixels = payload.get("tile_pixels")
    tile_area_m2 = payload.get("tile_area_m2")
    limit = max(1, min(int(payload.get("limit") or DEFAULT_SLICE_LIMIT), MAX_SLICE_LIMIT))

    with rasterio.open(source_path) as src:
        if mode == "grid_pixels":
            tile_w = int(tile_pixels or 0)
            tile_h = tile_w
            if tile_w < 64 or tile_w > 32768:
                raise ImageryProcessingError("切片像素须在 64~32768 之间")
        elif mode == "grid_area":
            area = float(tile_area_m2 or 0)
            if area <= 0:
                raise ImageryProcessingError("固定面积必须大于 0")
            pixel_area_m2 = _pixel_area_m2(src)
            if pixel_area_m2 is None or pixel_area_m2 <= 0:
                raise ImageryProcessingError("影像缺少有效地理参考，无法按面积切片")
            side = max(1, int(round(math.sqrt(area / pixel_area_m2))))
            tile_w, tile_h = side, side
        else:
            raise ImageryProcessingError("mode 必须是 grid_pixels 或 grid_area")

        cols = math.ceil(src.width / tile_w)
        rows = math.ceil(src.height / tile_h)
        total = cols * rows
        if total > limit:
            raise ImageryProcessingError(
                f"按当前参数将产生 {total} 片，超过上限 {limit}；请增大切片尺寸或提高上限（≤{MAX_SLICE_LIMIT}）"
            )

        out_profile = src.profile.copy()
        out_profile.update(driver="GTiff", compress="lzw")

        target_dir = _imagery_output_dir(project.id)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        items = []
        skipped = []
        for row in range(rows):
            for col in range(cols):
                window = Window(col * tile_w, row * tile_h, tile_w, tile_h)
                window = window.intersection(Window(0, 0, src.width, src.height))
                if window.width < max(8, tile_w * MIN_TILE_RATIO) or window.height < max(8, tile_h * MIN_TILE_RATIO):
                    skipped.append({"row": row, "col": col, "reason": "边片过小"})
                    continue
                _guard_window_bytes(src, window)
                data = src.read(window=window)
                masks = src.read_masks(window=window)
                transform = src.window_transform(window)
                out_name = f"slice_{stamp}_{uuid.uuid4().hex[:6]}_r{row}c{col}.tif"
                out_path = target_dir / out_name
                profile = dict(out_profile, height=int(window.height), width=int(window.width), transform=transform)
                with rasterio.open(out_path, "w", **profile) as dst:
                    dst.write(data)
                    _copy_valid_mask(dst, masks)
                dataset = ProjectDataset(
                    project_id=project.id,
                    dataset_kind="imagery",
                    display_name=f"切片 r{row}c{col} {window.width}×{window.height}",
                    file_path=_dataset_key(out_path),
                    source_format="tif",
                    slice_config_json='{"origin":"slice"}',
                )
                db.session.add(dataset)
                db.session.flush()
                items.append({
                    "dataset_id": dataset.id,
                    "row": row,
                    "col": col,
                    "width": int(window.width),
                    "height": int(window.height),
                    "storage_key": _storage_key(out_path),
                })
        db.session.commit()
    return {
        "grid": {"cols": cols, "rows": rows, "tile_w": tile_w, "tile_h": tile_h},
        "created": len(items),
        "skipped": skipped,
        "items": items,
    }


# 单窗读入字节上限（2GB）：clip/slice 都不允许一次把超大窗口整读进内存
MAX_WINDOW_BYTES = 2 * 1024 ** 3


def _guard_window_bytes(src, window):
    estimated = int(window.width) * int(window.height) * max(src.count, 1) * _dtype_size(src.dtypes[0] if src.dtypes else None)
    if estimated > MAX_WINDOW_BYTES:
        raise ImageryProcessingError(
            f"单窗 {int(window.width)}×{int(window.height)}×{src.count} 波段超出内存上限（约 2GB），请缩小范围或切片尺寸"
        )


def _dtype_size(dtype_name):
    import numpy as np

    try:
        return int(np.dtype(dtype_name).itemsize)
    except (TypeError, ValueError):
        return 8


def _imagery_output_dir(project_id):
    target = resolve_storage_path(
        get_storage_root(), Path("projects") / str(project_id) / "inputs" / "imagery"
    )
    target.mkdir(parents=True, exist_ok=True)
    return target


def _copy_valid_mask(dst, masks):
    """nodata/内部掩膜透传（2026-10-24 审查 P1-4）：此前 profile.pop("nodata")
    且不带掩膜带，源影像的黑边/补零区在 clip/slice 产物中与有效像元不可区分，
    推理与预览会把它们当真实地物。产物保留 nodata 声明 + 写入有效掩膜带；
    全有效时不写（省一副带）。"""
    if masks is None or masks.size == 0:
        return
    valid = np.all(masks > 0, axis=0)
    if valid.all():
        return
    dst.write_mask(np.where(valid, 255, 0).astype("uint8"))


def _pixel_area_m2(src):
    # 按 CRS 换算（2026-10-31 数值审查）：地理坐标系用度公式；Web Mercator
    # 每轴失真 1/cos(lat) 需乘 cos² 修正；其他投影（米制）直接为 m²。
    # 原公式恒按度换算，对 EPSG:3857 源影像会得出天文数字。
    pixel_area = abs(src.transform.a) * abs(src.transform.e)
    center_lat = (src.bounds.top + src.bounds.bottom) / 2.0
    crs = src.crs
    if crs is None:
        return pixel_area * (_METERS_PER_DEG_LAT ** 2) * math.cos(math.radians(center_lat))
    if crs.is_geographic:
        return pixel_area * (_METERS_PER_DEG_LAT ** 2) * math.cos(math.radians(center_lat))
    if crs.to_epsg() == 3857:
        return pixel_area * (math.cos(math.radians(center_lat)) ** 2)
    return pixel_area


def _mine_geometry(project, mine_fid):
    from applications.kml_roi.kml import load_vector_features
    from applications.models.project_spatial import ProjectSpatialResource

    resource = (
        ProjectSpatialResource.query.filter_by(
            project_id=project.id, resource_type="mine_vector", status="active"
        )
        .order_by(ProjectSpatialResource.version.desc())
        .first()
    )
    if resource is None or not resource.normalized_path:
        raise ImageryProcessingError("项目尚未激活矿山资源，无法按矿山边界裁剪")
    vector_path = resolve_storage_path(get_storage_root(), resource.normalized_path)
    for fid, geometry in load_vector_features(vector_path):
        if str(fid) == str(mine_fid):
            return geometry
    raise ImageryProcessingError(f"矿山 {mine_fid} 不在项目边界数据中")


def _geom_bounds(geometry):
    gtype = geometry.get("type")
    coords = geometry.get("coordinates", [])
    xs, ys = [], []

    def walk(ring):
        for point in ring:
            if isinstance(point[0], list):
                walk(point)
            else:
                xs.append(float(point[0]))
                ys.append(float(point[1]))

    if gtype == "Polygon":
        for ring in coords:
            walk(ring)
    elif gtype == "MultiPolygon":
        for poly in coords:
            for ring in poly:
                walk(ring)
    if not xs:
        return 0.0, 0.0, 0.0, 0.0
    return min(xs), min(ys), max(xs), max(ys)
