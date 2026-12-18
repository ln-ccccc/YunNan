"""独立地物分类的推理流水线（解译平台「地物分类」，在推理 Worker 内运行）。

与项目智能解译共用同一个模型、同一份推理函数（run_inference_with_model）和同一个
推理 Worker；两者的区别只在业务层——这里不依赖矿山边界，对整幅影像或图片按固定网格
切片，保留旧版可选的增强/降噪，成果是临时结果（预览图 + 带坐标的 GeoTIFF），不进
项目成果。

预处理口径沿用旧同步通道（原 interface/analysis.py terrain_classification，已由本模块取代）：
  影像 → RGB（extract_rgb_from_multiband）→ 2%/98% 百分位拉伸 → 无效像元置白
       → 1024×1024 切片 → 每片缩到 512×512（resize mode=2）
       → 可选 CLAHE/锐化 → 可选 平滑/滤波 → 模型
旧版把整幅影像读进内存；这里改成按窗口读取，大影像不会撑爆内存。与旧版的两处有意差别：
  1. 百分位端点只在有效像元上统计（旧版把 nodata/黑边也算进去，带黑边的影像对比度被压低）；
     整数型影像用直方图求分位数，与对整幅数组做 np.percentile 的结果相同。
  2. 影像既没有 nodata 也没有掩膜时，旧版把"与影像边缘连通的纯黑区域"当作无效区；这里在
     1/8 分辨率的掩膜上做同样的判断（大影像不能整幅建全分辨率掩膜）。
成果是原影像的 1/2 分辨率（1024 像元的切片对应 512 像元的模型输出），这是旧版就有的口径。

重叠切片融合（2026-12-03）：切片各自独立推理时，切片边界处缺少一侧的上下文，边界像元的类别与相邻片对不上
（真实影像实测边界处相邻像元类别不同约 30%，切片内部约 2%）。tile_overlap > 0 时相邻切片重叠、最后一片贴着
影像边缘，各片的 logits 按中心权重（中心 1、边缘趋近 0，两方向线性相乘）加权求和后再取最大类——相邻两片
重叠区的权重之和是常数，拼接处不再有台阶。

重叠率怎么选（2026-12-03 真实 GPU 实验，6144×6144 宾川影像，无标注、只看稳定性；数据见验收目录
standalone-gpu/overlap-20261203/out/metrics.md）：
  - 接缝与矩形伪影：12.5% 起就基本消失（切片线上类别变化率 30.5% → 2.1%，贴线矩形图斑 4.4‰ → 0）
  - 换切片起点后整幅一致率（4 个错开起点）：不重叠 86.7%；12.5% 平均 90.1%、最差 88.2%；25% 平均 91.1%、最差 88.2%；
    50% 平均 93.8%、最差 89.8%。前三种在离切片线约 128 个成果像元以内仍有 10% 上下不一致（切片边缘缺上下文），50% 时每个像元
    都落在某一片的中心区域，这部分才消掉。一致率随错开量起伏（50% 在 89.8% ~ 96.1% 之间），只测一个起点会高估或低估
  - 代价：片数 36 → 49 / 64 / 121，GPU 前向 14 → 19 / 24 / 46 秒，显存不变
  - 各类面积占比：各档之间相差 ≤ 1 个百分点，同一档换起点 ≤ 1.6 个百分点（面积统计对重叠率不敏感）
所以请求未指定时默认 50%（DEFAULT_TILE_OVERLAP）；要复现旧成果选 0。

自定义解译区域（2026-12-03）：页面在地图上框选一块（WGS84 外包框），这里按空间坐标从原始影像上取像元窗口，
只对这块做切片推理；成果的坐标范围就是这块窗口（仍是 1/2 分辨率）。拉伸端点仍按整幅影像统计。融合时推理范围
比区域往外扩半个切片（context_window）：区域边缘的像元也落在完整切片里，成果与整幅解译更接近。不框选时整幅推理（默认）。
"""

import json
import math
import shutil
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import cv2
import numpy as np
import rasterio
from affine import Affine
from rasterio.transform import array_bounds
from rasterio.warp import transform_bounds
from rasterio.windows import Window, from_bounds

from applications.common.path_global import fun_type_2, fun_type_3, fun_type_4, fun_type_5
from applications.common.utils.raster_formats import is_supported_raster
from applications.common.utils.tiff_processor import SLICE_SIZE, extract_rgb_from_multiband
from applications.image_processing.CLAHE import CLAHE
from applications.image_processing.gaussian_blur import gaussian_blur
from applications.image_processing.median_blur import median_blur
from applications.image_processing.resize import resize
from applications.image_processing.sharpen import sharpen

MODEL_ID = "cc-ln/CUGRS"
MODEL_INPUT_SIZE = 512          # 旧版 resize(mode=2)：地物分类固定输入
STATS_WINDOW_SIZE = 2048        # 统计百分位时的读取窗口
ZERO_MASK_SHRINK = 8            # 黑边判断用的降采样倍数
PREHANDLE_CHOICES = {0, fun_type_2, fun_type_4}   # 0 不处理 / 2 CLAHE / 4 锐化
DENOISE_CHOICES = {0, fun_type_3, fun_type_5}     # 0 不处理 / 3 平滑（中值）/ 5 滤波（高斯）
PREVIEW_MAX_SIDE = 2048         # 历史卡片里的预览图长边上限
PREVIEW_JPEG_QUALITY = 88       # 预览图存 JPEG 的质量（只在列表里看个大概；精确结果在 label.tif / overlay.tif）
MAX_TILES_PER_IMAGE = 2500      # 单幅影像的切片上限（每片的中间文件约 0.5~1 MB，防止撑满磁盘）
OVERLAP_CHOICES = (0.0, 0.125, 0.25, 0.5)   # 相邻切片的重叠比例（占切片边长）
DEFAULT_TILE_OVERLAP = 0.5        # 请求没指定时的取值；流水线函数自己的默认值仍是 0（旧调用方只有 tile_runner）
MIN_ROI_PIXELS = 32              # 自定义解译区域每边至少这么多个源像元
ROI_CONTEXT_MARGIN = SLICE_SIZE // 2   # 框选区域往外扩这么多源像元再切片（半个切片：区域边缘的像元也落在完整切片的中心一带）
PICTURE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}
NODATA_CLASS = 255
HISTOGRAM_DTYPES = {np.dtype("uint8"), np.dtype("uint16"), np.dtype("int16")}
STRETCH_PERCENTILES = (0.02, 0.98)   # tiff_processor.NORMALIZE_PERCENTILE

PALETTE = [
    [0, 255, 0],      # 0 草地
    [0, 128, 0],      # 1 林地
    [255, 0, 0],      # 2 建筑
    [255, 255, 0],    # 3 道路
    [255, 0, 255],    # 4 裸地
    [0, 191, 255],    # 5 水体
]
CLASS_NAMES_CN = ["草地", "林地", "建筑", "道路", "裸地", "水体"]
CLASS_NAMES_EN = ["grassland", "forest", "building", "road", "bareground", "water"]


@dataclass(frozen=True)
class Tile:
    row: int
    col: int
    row_off: int
    col_off: int
    height: int
    width: int


@dataclass(frozen=True)
class Stretch:
    low: Tuple[float, float, float]
    high: Tuple[float, float, float]


def plan_tiles(width: int, height: int, slice_size: int = SLICE_SIZE, overlap: float = 0.0, shift: int = 0) -> List[Tile]:
    """切片网格。overlap=0 且不平移时与 tiff_processor.slice_image 相同：从左上角起、按行优先、不重叠。

    overlap>0（见 OVERLAP_CHOICES）：相邻片重叠 overlap×slice_size，最后一片贴影像边缘，整片都有完整的上下文；
    shift 把中间各片的起点整体错开（做"不同切片起点"的对照），0 与贴边那一片不动。
    起点都取偶数：成果是 1/2 分辨率，奇数起点会错开半个成果像元。"""
    if overlap not in OVERLAP_CHOICES:
        raise ValueError(f"切片重叠比例只支持 {OVERLAP_CHOICES}")
    if overlap == 0 and shift == 0:
        tiles = []
        for row in range(math.ceil(height / slice_size)):
            for col in range(math.ceil(width / slice_size)):
                row_off = row * slice_size
                col_off = col * slice_size
                tiles.append(
                    Tile(
                        row=row,
                        col=col,
                        row_off=row_off,
                        col_off=col_off,
                        height=min(slice_size, height - row_off),
                        width=min(slice_size, width - col_off),
                    )
                )
        return tiles
    stride = slice_size - round(slice_size * overlap)
    row_starts = _overlapping_starts(height, slice_size, stride, shift)
    col_starts = _overlapping_starts(width, slice_size, stride, shift)
    return [
        Tile(row=row, col=col, row_off=row_off, col_off=col_off,
             height=min(slice_size, height - row_off), width=min(slice_size, width - col_off))
        for row, row_off in enumerate(row_starts)
        for col, col_off in enumerate(col_starts)
    ]


def _overlapping_starts(size: int, slice_size: int, stride: int, shift: int) -> List[int]:
    """一个方向上各片的起点：0、按步长（可整体错开 shift）、贴边的最后一片，去重后升序。"""
    if size <= slice_size:
        return [0]
    last = size - slice_size
    last -= last % 2
    starts = {0, last}
    starts.update(start for start in range(shift, last + 1, stride) if start <= last)
    return sorted(starts)


def blend_weights(height: int, width: int) -> np.ndarray:
    """一片成果里各像元的中心权重：中心 1、边缘趋近 0（不为 0，免得影像边缘处的像元没有归属），
    两个方向上线性，相乘。相邻两片重叠区的权重之和是常数，加权平均在拼接处连续。"""
    def ramp(count):
        positions = np.arange(count, dtype=np.float32)
        return np.minimum(positions + 1.0, count - positions) / (count / 2.0)

    return ramp(height)[:, None] * ramp(width)[None, :]


class BandBlender:
    """按行带融合重叠切片的 logits。

    一条带 = 起始行相同的那几片。每带的各片按中心权重累加；带与带之间重叠的行先留着，
    与下一条带一起算完再交出去。内存只与一条带有关，影像再大也只占几倍的 6×512×影像宽。
    推理失败的片不参与（由相邻片的重叠部分补上）；没有任何片覆盖到的像元是无数据。

    origin 是成果左上角在源影像里的 (行, 列)：自定义解译区域时切片起点是影像里的绝对行列，成果行列为相对值。
    """

    def __init__(self, tiles: Sequence[Tile], out_width: int, out_height: int, classes: int, origin: Tuple[int, int] = (0, 0)):
        self.out_width = out_width
        self.out_height = out_height
        self.classes = classes
        self.origin_row, self.origin_col = int(origin[0]), int(origin[1])
        self.bands: List[List[Tile]] = []
        for tile in tiles:          # plan_tiles 按行优先给出，同一行起始的片连在一起
            if not self.bands or self.bands[-1][0].row_off != tile.row_off:
                self.bands.append([])
            self.bands[-1].append(tile)
        self._carry = None          # (起始输出行, logits 加权和, 权重和)

    def finish_band(self, band, logits_list, invalid_list, source_list, next_row_off=None):
        """算完一条带，交出已经定稿的行：(起始输出行, 类别, 叠加图, 原图, 无效区)。next_row_off 是下一条带的起始行。"""
        top = (band[0].row_off - self.origin_row) // 2
        height = math.ceil(band[0].height / 2)
        weighted = np.zeros((self.classes, height, self.out_width), dtype=np.float32)
        weights = np.zeros((height, self.out_width), dtype=np.float32)
        invalid = np.zeros((height, self.out_width), dtype=bool)
        source = np.zeros((height, self.out_width, 3), dtype=np.uint8)
        for tile, logits, tile_invalid, tile_source in zip(band, logits_list, invalid_list, source_list):
            row = (tile.row_off - self.origin_row) // 2 - top
            column = (tile.col_off - self.origin_col) // 2
            tile_height, tile_width = tile_invalid.shape
            if logits is not None:
                weight = blend_weights(tile_height, tile_width)
                weighted[:, row:row + tile_height, column:column + tile_width] += logits * weight
                weights[row:row + tile_height, column:column + tile_width] += weight
            invalid[row:row + tile_height, column:column + tile_width] |= tile_invalid
            source[row:row + tile_height, column:column + tile_width] = tile_source
        if self._carry is not None:
            carry_top, carry_weighted, carry_weights = self._carry
            rows = carry_weighted.shape[1]
            offset = carry_top - top
            weighted[:, offset:offset + rows] += carry_weighted
            weights[offset:offset + rows] += carry_weights
        next_top = None if next_row_off is None else (next_row_off - self.origin_row) // 2
        tail = 0 if next_top is None else max(0, top + height - next_top)
        keep = height - tail
        self._carry = None
        if tail:
            self._carry = (next_top, weighted[:, keep:].copy(), weights[keep:].copy())
        source_keep, invalid_keep = source[:keep], invalid[:keep]
        label, overlay = self._materialize(weighted[:, :keep], weights[:keep], invalid_keep, source_keep)
        if self.out_width >= 2 and not weights[:keep, -1].any():
            # 源影像宽度是奇数时最后一列成果像元没有任何片覆盖：沿用左边一列
            label[:, -1] = label[:, -2]
            overlay[:, -1] = overlay[:, -2]
            source_keep[:, -1] = source_keep[:, -2]
            invalid_keep[:, -1] = invalid_keep[:, -2]
        if next_row_off is None:
            # 最后一条带：源影像高度是奇数时最后一行成果像元没有任何片覆盖，沿用上一行
            pad = self.out_height - (top + keep)
            if pad > 0:
                label = np.vstack([label, np.repeat(label[-1:], pad, axis=0)])
                overlay = np.vstack([overlay, np.repeat(overlay[-1:], pad, axis=0)])
                source_keep = np.vstack([source_keep, np.repeat(source_keep[-1:], pad, axis=0)])
                invalid_keep = np.vstack([invalid_keep, np.repeat(invalid_keep[-1:], pad, axis=0)])
        return top, label, overlay, source_keep, invalid_keep

    @staticmethod
    def _materialize(weighted, weights, invalid, source):
        label = weighted.argmax(axis=0).astype(np.uint8)
        label[weights <= 0] = NODATA_CLASS
        label[invalid] = NODATA_CLASS
        colors = np.zeros(label.shape + (3,), dtype=np.uint8)
        for index, color in enumerate(PALETTE):
            colors[label == index] = color
        # 与 run_inference_with_model 的叠加图同一口径：原图 0.3、类别色 0.7
        overlay = cv2.addWeighted(source, 0.3, colors, 0.7, 0)
        overlay[invalid] = source[invalid]
        return label, overlay


def tile_window(tile: Tile) -> Window:
    return Window(tile.col_off, tile.row_off, tile.width, tile.height)


def mosaic_tile_shape(tile: Tile) -> Tuple[int, int]:
    """切片在成果里的 (高, 宽)：成果是原影像的 1/2 分辨率。"""
    return math.ceil(tile.height / 2), math.ceil(tile.width / 2)


def roi_window(src, bbox_4326) -> Window:
    """自定义解译区域（WGS84 外包框 [西经, 南纬, 东经, 北纬]）→ 影像上的像元窗口（绝对行列）。

    只取落在影像范围内的部分；起点向外落到偶数（成果是 1/2 分辨率，奇数起点会错开半个成果像元），终点向外取整。
    影像没有坐标系、带旋转、区域不在影像内或太小时报 ValueError。
    """
    west, south, east, north = (float(value) for value in bbox_4326)
    if src.crs is None:
        raise ValueError("影像缺少坐标系，无法按经纬度框选区域")
    if src.transform.b != 0 or src.transform.d != 0:
        raise ValueError("带旋转的影像暂不支持按经纬度框选区域")
    minx, miny, maxx, maxy = transform_bounds("EPSG:4326", src.crs, west, south, east, north, densify_pts=21)
    minx, miny = max(minx, src.bounds.left), max(miny, src.bounds.bottom)
    maxx, maxy = min(maxx, src.bounds.right), min(maxy, src.bounds.top)
    if maxx <= minx or maxy <= miny:
        raise ValueError("所选区域不在影像范围内")
    window = from_bounds(minx, miny, maxx, maxy, transform=src.transform)
    col_off = math.floor(window.col_off)
    row_off = math.floor(window.row_off)
    col_off -= col_off % 2
    row_off -= row_off % 2
    col_end = min(math.ceil(window.col_off + window.width), src.width)
    row_end = min(math.ceil(window.row_off + window.height), src.height)
    col_off, row_off = max(col_off, 0), max(row_off, 0)
    if col_end - col_off < MIN_ROI_PIXELS or row_end - row_off < MIN_ROI_PIXELS:
        raise ValueError(f"所选区域太小（不足 {MIN_ROI_PIXELS} 像元见方），请框选更大的范围")
    return Window(col_off, row_off, col_end - col_off, row_end - row_off)


def context_window(src, window: Window, margin: int) -> Window:
    """自定义解译区域的推理范围：像元窗口往外扩 margin 个源像元，不出影像。

    切片从区域左上角排起时，区域右边、下边的切片会被截短（1024×428 也被拉成正方形送进模型），边缘像元又缺外侧的
    上下文，成果与整幅解译对不上（2026-12-03 真实 GPU 实测：同一区域逐像元一致率只有 83.5%）。往外扩半个切片后，
    与区域相交的切片都是完整的，成果仍只写区域本身。
    """
    top = max(0, int(window.row_off) - margin)
    left = max(0, int(window.col_off) - margin)
    bottom = min(src.height, int(window.row_off) + int(window.height) + margin)
    right = min(src.width, int(window.col_off) + int(window.width) + margin)
    return Window(left, top, right - left, bottom - top)


def _roi_all_invalid(tiles: Sequence[Tile], tile_names: Sequence[str], invalid_by_name: Dict[str, np.ndarray], window: Window) -> bool:
    """框选的区域里是否没有任何有效像元：只看与区域相交的切片落在区域内的那部分（区域外扩出来的上下文不算）。"""
    row_end = int(window.row_off) + int(window.height)
    col_end = int(window.col_off) + int(window.width)
    for tile, name in zip(tiles, tile_names):
        top, bottom = max(int(window.row_off), tile.row_off), min(row_end, tile.row_off + tile.height)
        left, right = max(int(window.col_off), tile.col_off), min(col_end, tile.col_off + tile.width)
        if top >= bottom or left >= right:
            continue
        invalid = invalid_by_name[name]
        part = invalid[top - tile.row_off:bottom - tile.row_off, left - tile.col_off:right - tile.col_off]
        if not part.all():
            return False
    return True


def _iter_windows(width: int, height: int, size: int):
    for row_off in range(0, height, size):
        for col_off in range(0, width, size):
            yield Window(col_off, row_off, min(size, width - col_off), min(size, height - row_off))


def stretch_rgb(rgb: np.ndarray, stretch: Stretch) -> np.ndarray:
    """tiff_processor.normalize_array 的同一公式，拉伸端点由调用方给定（不在本片内重算）。"""
    out = np.empty(rgb.shape[:2] + (3,), dtype=np.uint8)
    for channel in range(3):
        low, high = stretch.low[channel], stretch.high[channel]
        values = rgb[:, :, channel]
        if high - low < 1e-6:
            if high > 0:
                out[:, :, channel] = (values / high * 255).astype(np.uint8)
            else:
                out[:, :, channel] = 0
            continue
        clipped = np.clip(values, low, high)
        out[:, :, channel] = ((clipped - low) / (high - low) * 255).astype(np.uint8)
    return out


def quantile_from_histogram(histogram: np.ndarray, fraction: float, offset: int) -> float:
    """直方图上的线性插值分位数：整数数组的 np.percentile(..., method='linear') 的同值结果。"""
    total = int(histogram.sum())
    if total == 0:
        return float(offset)
    rank = fraction * (total - 1)
    lower_index = int(math.floor(rank))
    upper_index = min(lower_index + 1, total - 1)
    cumulative = np.cumsum(histogram)
    lower_value = int(np.searchsorted(cumulative, lower_index, side="right"))
    upper_value = int(np.searchsorted(cumulative, upper_index, side="right"))
    return float(offset + lower_value + (rank - lower_index) * (upper_value - lower_value))


def _has_explicit_validity(src) -> bool:
    if src.nodata is not None:
        return True
    try:
        flags = src.mask_flag_enums[0]
    except (IndexError, AttributeError):
        return False
    return any(flag.name != "all_valid" for flag in flags)


def _window_invalid(src, window: Window, data: np.ndarray) -> np.ndarray:
    """窗口内的无效像元：栅格掩膜为 0，或所有波段都等于 nodata（同 tiff_processor 的口径）。"""
    invalid = src.read_masks(1, window=window) == 0
    if src.nodata is not None:
        invalid |= np.all(data == src.nodata, axis=0)
    return invalid


def _border_connected(zero_mask: np.ndarray) -> np.ndarray:
    """与影像边缘连通的区域（4 邻域），语义同 tiff_processor._border_connected_zero_mask。

    这里用 OpenCV 洪水填充：旧版的逐格队列在大掩膜上是纯 Python 循环，慢到不可用。
    """
    height, width = zero_mask.shape
    if height == 0 or width == 0 or not zero_mask.any():
        return np.zeros_like(zero_mask)
    fill = zero_mask.astype(np.uint8)
    guard = np.zeros((height + 2, width + 2), np.uint8)
    seeds = [(x, 0) for x in range(width)] + [(x, height - 1) for x in range(width)]
    seeds += [(0, y) for y in range(height)] + [(width - 1, y) for y in range(height)]
    for x, y in seeds:
        if fill[y, x] == 1:
            cv2.floodFill(fill, guard, (x, y), 2)
    return fill == 2


def _block_max(mask: np.ndarray, shrink: int) -> np.ndarray:
    """整幅掩膜按 shrink×shrink 分块取最大值（块内有一个就算有）。"""
    height, width = mask.shape
    pad_h = (-height) % shrink
    pad_w = (-width) % shrink
    if pad_h or pad_w:
        mask = np.pad(mask, ((0, pad_h), (0, pad_w)), mode="constant", constant_values=False)
    return mask.reshape(mask.shape[0] // shrink, shrink, mask.shape[1] // shrink, shrink).max(axis=(1, 3))


def _rgb_from_window(src, window: Window) -> Tuple[np.ndarray, np.ndarray]:
    data = src.read(window=window)
    rgb = extract_rgb_from_multiband(np.transpose(data, (1, 2, 0)), src.count)
    return np.ascontiguousarray(rgb), data


def compute_stretch(src) -> Tuple[Stretch, Optional[np.ndarray]]:
    """整幅影像的 2%/98% 拉伸端点（只统计有效像元）。

    整数型影像按窗口累加直方图后求分位数，与整幅 np.percentile 结果相同；
    浮点等不适合建直方表的类型退回抽样。返回值第二项是 1/8 分辨率的"边缘连通黑区"掩膜，
    仅在影像没有 nodata/掩膜元数据时给出（否则为 None）。
    """
    dtype = np.dtype(src.dtypes[0])
    use_histogram = dtype in HISTOGRAM_DTYPES
    offset = int(np.iinfo(dtype).min) if use_histogram else 0
    histograms = np.zeros((3, int(np.iinfo(dtype).max) - offset + 1), dtype=np.int64) if use_histogram else None
    samples: List[List[np.ndarray]] = [[], [], []]
    zero_small = (
        np.zeros((math.ceil(src.height / ZERO_MASK_SHRINK), math.ceil(src.width / ZERO_MASK_SHRINK)), dtype=bool)
        if not _has_explicit_validity(src)
        else None
    )
    for window in _iter_windows(src.width, src.height, STATS_WINDOW_SIZE):
        rgb, data = _rgb_from_window(src, window)
        valid = ~_window_invalid(src, window, data)
        for channel in range(3):
            values = rgb[:, :, channel][valid]
            if use_histogram:
                if values.size:
                    histograms[channel] += np.bincount(values.astype(np.int64) - offset, minlength=histograms.shape[1])
            else:
                # 抽样：每个窗口每个通道最多留 20 万个有效像元，足够稳定地估 2%/98% 分位
                stride = max(1, math.ceil(values.size / 200_000))
                samples[channel].append(values[::stride])
        if zero_small is not None:
            zero = np.all(rgb == 0, axis=2)
            small = _block_max(zero, ZERO_MASK_SHRINK)
            r0, c0 = int(window.row_off) // ZERO_MASK_SHRINK, int(window.col_off) // ZERO_MASK_SHRINK
            zero_small[r0 : r0 + small.shape[0], c0 : c0 + small.shape[1]] |= small
    if use_histogram:
        low = tuple(quantile_from_histogram(histograms[c], STRETCH_PERCENTILES[0], offset) for c in range(3))
        high = tuple(quantile_from_histogram(histograms[c], STRETCH_PERCENTILES[1], offset) for c in range(3))
    else:
        merged = [np.concatenate(channel) if channel else np.array([0.0]) for channel in samples]
        low = tuple(float(np.percentile(channel, 2)) for channel in merged)
        high = tuple(float(np.percentile(channel, 98)) for channel in merged)
    fallback_mask = _border_connected(zero_small) if zero_small is not None else None
    return Stretch(low=low, high=high), fallback_mask


def read_tile_rgb(src, tile: Tile, stretch: Stretch, fallback_mask: Optional[np.ndarray]) -> Tuple[np.ndarray, np.ndarray]:
    """读一个切片并做旧版同样的处理；返回 (拉伸后的 RGB, 无效像元掩膜)。"""
    window = tile_window(tile)
    rgb, data = _rgb_from_window(src, window)
    invalid = _window_invalid(src, window, data)
    if fallback_mask is not None:
        r0, c0 = tile.row_off // ZERO_MASK_SHRINK, tile.col_off // ZERO_MASK_SHRINK
        r1 = math.ceil((tile.row_off + tile.height) / ZERO_MASK_SHRINK)
        c1 = math.ceil((tile.col_off + tile.width) / ZERO_MASK_SHRINK)
        region = fallback_mask[r0:r1, c0:c1]
        if region.any():
            invalid |= cv2.resize(region.astype(np.uint8), (tile.width, tile.height), interpolation=cv2.INTER_NEAREST) > 0
    stretched = stretch_rgb(rgb, stretch)
    stretched[invalid] = 255
    return stretched, invalid


def _enhance(fun_type: int, names: Sequence[str], directory: Path) -> List[str]:
    """与 interface.analysis.handle 相同的分发。这里直接调用各图像处理模块：analysis 会连带导入
    上传、数据访问等 Web 端模块（最终落到 marshmallow），而推理 Worker 镜像里没有这些依赖。"""
    if fun_type == fun_type_2:
        return CLAHE(str(directory), str(directory), list(names))
    if fun_type == fun_type_3:
        return median_blur(str(directory), str(directory), list(names))
    if fun_type == fun_type_4:
        return sharpen(str(directory), str(directory), list(names))
    if fun_type == fun_type_5:
        return gaussian_blur(str(directory), str(directory), list(names))
    return []


def prepare_model_inputs(source_dir: Path, model_dir: Path, names: Sequence[str], prehandle: int, denoise: int) -> List[str]:
    """旧版顺序：缩放到 512×512 → 增强（CLAHE/锐化）→ 降噪（平滑/滤波）。返回送进模型的文件名。"""
    prepared = list(resize(str(source_dir), str(model_dir), list(names), mode=2))
    if prehandle:
        prepared = _enhance(prehandle, prepared, model_dir)
    if denoise:
        prepared = _enhance(denoise, prepared, model_dir)
    return prepared


def preview_geometry(width: int, height: int, max_side: int = PREVIEW_MAX_SIDE) -> Tuple[int, int, int]:
    """预览图的 (宽, 高, 相对成果的降采样倍数)。"""
    factor = max(1, math.ceil(max(width, height) / max_side))
    return math.ceil(width / factor), math.ceil(height / factor), factor


def _place_preview(canvas: np.ndarray, patch: np.ndarray, row0: int, col0: int, factor: int) -> None:
    """把一片成果缩放后放进预览图：起止按整除/上取整，相邻片正好接上。"""
    patch_h, patch_w = patch.shape[:2]
    start_row, start_col = min(row0 // factor, canvas.shape[0]), min(col0 // factor, canvas.shape[1])
    end_row = min(math.ceil((row0 + patch_h) / factor), canvas.shape[0])
    end_col = min(math.ceil((col0 + patch_w) / factor), canvas.shape[1])
    if end_row <= start_row or end_col <= start_col:
        return
    canvas[start_row:end_row, start_col:end_col] = cv2.resize(
        patch, (end_col - start_col, end_row - start_row), interpolation=cv2.INTER_AREA,
    )


class RasterOutputs:
    """一幅影像的成果：分类栅格与叠加图按切片逐块写出（不在内存里攒整幅），外加两张预览。

    网格覆盖整幅影像（或自定义解译区域），每片恰好写一次（推理失败的片写无数据 + 原图），所以文件里没有未写的块。
    window 给出时成果只覆盖这块像元窗口（自定义解译区域），坐标从窗口左上角起算。
    """

    def __init__(self, out_dir: Path, src, window: Optional[Window] = None):
        self.out_dir = out_dir
        source_width = int(window.width) if window is not None else src.width
        source_height = int(window.height) if window is not None else src.height
        base_transform = src.window_transform(window) if window is not None else src.transform
        self.transform = base_transform * Affine.scale(2, 2)
        self.width = math.ceil(source_width / 2)
        self.height = math.ceil(source_height / 2)
        self.crs = src.crs
        self.preview_w, self.preview_h, self.preview_factor = preview_geometry(self.width, self.height)
        self.preview = np.zeros((self.preview_h, self.preview_w, 3), dtype=np.uint8)
        self.source_preview = np.zeros_like(self.preview)
        self.class_counts = np.zeros(len(PALETTE), dtype=np.int64)
        profile = dict(
            driver="GTiff", width=self.width, height=self.height, crs=self.crs,
            transform=self.transform, compress="deflate",
        )
        if self.width >= MODEL_INPUT_SIZE and self.height >= MODEL_INPUT_SIZE:
            # 分块与成果网格对齐（每片 512×512），逐片写入正好落在整数个块上
            profile.update(tiled=True, blockxsize=MODEL_INPUT_SIZE, blockysize=MODEL_INPUT_SIZE)
        self._label = rasterio.open(out_dir / "label.tif", "w", count=1, dtype="uint8", nodata=NODATA_CLASS, **profile)
        colormap = {index: tuple(color) + (255,) for index, color in enumerate(PALETTE)}
        colormap[NODATA_CLASS] = (0, 0, 0, 0)   # 无数据值透明（GDAL 默认把没写的表项配成不透明黑）
        self._label.write_colormap(1, colormap)
        self._label.set_band_description(1, "地物分类类别编号（255 为无数据）")
        self._overlay = rasterio.open(out_dir / "overlay.tif", "w", count=3, dtype="uint8", **profile)

    def write_tile(self, tile: Tile, mask: Optional[np.ndarray], overlay_rgb: np.ndarray, source_rgb: np.ndarray, invalid: np.ndarray) -> None:
        mosaic_h, mosaic_w = mosaic_tile_shape(tile)
        row0, col0 = tile.row * MODEL_INPUT_SIZE, tile.col * MODEL_INPUT_SIZE
        invalid_small = cv2.resize(invalid.astype(np.uint8), (mosaic_w, mosaic_h), interpolation=cv2.INTER_NEAREST) > 0
        if mask is not None:
            label = cv2.resize(mask.astype(np.uint8), (mosaic_w, mosaic_h), interpolation=cv2.INTER_NEAREST)
        else:
            label = np.full((mosaic_h, mosaic_w), NODATA_CLASS, dtype=np.uint8)
        label[invalid_small] = NODATA_CLASS
        overlay_tile = cv2.resize(overlay_rgb, (mosaic_w, mosaic_h), interpolation=cv2.INTER_LINEAR)
        source_small = cv2.resize(source_rgb, (mosaic_w, mosaic_h), interpolation=cv2.INTER_LINEAR)
        overlay_tile[invalid_small] = source_small[invalid_small]
        self.write_block(row0, col0, label, overlay_tile, source_small, invalid_small)

    def write_block(self, row0: int, col0: int, label: np.ndarray, overlay_rgb: np.ndarray, source_small: np.ndarray, invalid_small: np.ndarray) -> None:
        """写一块成果（一片，或融合后的一整行带）：类别、叠加图、两张预览与类别计数。

        row0 / col0 是这块在成果网格里的位置，可以在网格外（自定义解译区域的推理范围比成果大一圈）：只写落在网格里的部分，
        整块都在外面就不写。
        """
        mosaic_h, mosaic_w = label.shape
        top, left = max(0, -row0), max(0, -col0)
        bottom, right = min(mosaic_h, self.height - row0), min(mosaic_w, self.width - col0)
        if top >= bottom or left >= right:
            return
        if (top, left, bottom, right) != (0, 0, mosaic_h, mosaic_w):
            row0, col0 = row0 + top, col0 + left
            label = label[top:bottom, left:right]
            overlay_rgb = overlay_rgb[top:bottom, left:right]
            source_small = source_small[top:bottom, left:right]
            invalid_small = invalid_small[top:bottom, left:right]
            mosaic_h, mosaic_w = bottom - top, right - left
        self._label.write(label, 1, window=Window(col0, row0, mosaic_w, mosaic_h))
        self._overlay.write(np.ascontiguousarray(np.transpose(overlay_rgb, (2, 0, 1))), window=Window(col0, row0, mosaic_w, mosaic_h))
        _place_preview(self.preview, overlay_rgb, row0, col0, self.preview_factor)
        _place_preview(self.source_preview, source_small, row0, col0, self.preview_factor)
        counted = label[(~invalid_small) & (label < len(PALETTE))]
        self.class_counts += np.bincount(counted.ravel(), minlength=len(PALETTE))

    def close(self) -> None:
        for name in ("_label", "_overlay"):
            handle = getattr(self, name, None)
            if handle is not None:
                handle.close()
                setattr(self, name, None)

    def finish(self) -> List[str]:
        self._label.update_tags(
            CLASSES="; ".join(f"{i}:{CLASS_NAMES_CN[i]}({CLASS_NAMES_EN[i]})" for i in range(len(PALETTE))),
            NODATA=str(NODATA_CLASS),
            SOURCE="YunNan 独立地物分类",
        )
        self.close()
        # 两张预览图（原图、叠加了类别的预测图）在历史列表里每条记录都会加载，都是照片性质的内容，
        # PNG 压不下去（2048×2048 实测各 5–6 MB），存成 JPEG
        for name, canvas in (("preview.jpg", self.preview), ("source.jpg", self.source_preview)):
            cv2.imwrite(str(self.out_dir / name), np.ascontiguousarray(canvas[:, :, ::-1]), [cv2.IMWRITE_JPEG_QUALITY, PREVIEW_JPEG_QUALITY])
        return ["label.tif", "overlay.tif", "preview.jpg", "source.jpg"]


def _run_inference(tile_runner: Callable, model_dir: Path, mmseg_out_dir: Path, model_names: Sequence[str], device: str):
    return tile_runner(
        model_id=MODEL_ID, data_path=str(model_dir), out_dir=str(mmseg_out_dir),
        file_names=list(model_names), device=device,
    )


def _resize_logits(logits: np.ndarray, height: int, width: int) -> np.ndarray:
    """把一片的 logits 按类线性重采样到成果网格（与逐片拼接时掩膜的最近邻重采样同一个目的：对齐网格）。"""
    return np.stack([cv2.resize(channel, (width, height), interpolation=cv2.INTER_LINEAR) for channel in logits])


def _blend_tiles(logits_runner, model_dir: Path, tiles: Sequence[Tile], tile_names: Sequence[str], model_names: Sequence[str],
                 tiles_dir: Path, invalid_by_name: Dict[str, np.ndarray], outputs: "RasterOutputs", window: Optional[Window] = None,
                 output_window: Optional[Window] = None):
    """重叠切片融合：逐行带取 logits、加权融合、写出。返回 (失败的模型输入名, {名: 原因})。

    window 是切片排布的范围（整幅时为 None），行带的行列从它的左上角起算；output_window 给出时成果只覆盖它
    （自定义解译区域往外扩了上下文再切片，行带比成果大一圈，由 RasterOutputs.write_block 只写落在成果里的部分）。
    """
    if logits_runner is None:
        raise ValueError("重叠切片融合需要推理 Worker 提供 logits")
    name_of = {id(tile): tile_name for tile, tile_name in zip(tiles, tile_names)}
    model_name_of = dict(zip(tile_names, model_names))
    origin = (int(window.row_off), int(window.col_off)) if window is not None else (0, 0)
    frame_width = outputs.width if window is None else math.ceil(window.width / 2)
    frame_height = outputs.height if window is None else math.ceil(window.height / 2)
    # 成果左上角在行带里的位置（成果行列）
    row_shift = (int(output_window.row_off) - origin[0]) // 2 if output_window is not None else 0
    col_shift = (int(output_window.col_off) - origin[1]) // 2 if output_window is not None else 0
    blender = BandBlender(tiles, frame_width, frame_height, len(PALETTE), origin=origin)
    failed: List[str] = []
    tile_errors: Dict[str, str] = {}
    done = 0
    for index, band in enumerate(blender.bands):
        band_names = [name_of[id(tile)] for tile in band]
        band_model_names = [model_name_of[tile_name] for tile_name in band_names]   # 模型输入在 resize 之后改了名
        logits_by_name = dict(logits_runner(model_dir=model_dir, names=band_model_names, progress_offset=done, progress_total=len(tiles)))
        done += len(band)
        logits_list, invalid_list, source_list = [], [], []
        for tile, tile_name in zip(band, band_names):
            model_name = model_name_of[tile_name]
            logits = logits_by_name.get(model_name)
            block_w, block_h = math.ceil(tile.width / 2), math.ceil(tile.height / 2)
            if logits is None:
                failed.append(model_name)
                tile_errors[model_name] = "推理 Worker 未返回该切片的 logits"
            elif logits.shape[-2:] != (block_h, block_w):
                # 模型输出不在成果网格上（每片都被拉成正方形送进模型）：先对齐到这片应有的成果尺寸
                logits = _resize_logits(np.asarray(logits, dtype=np.float32), block_h, block_w)
            logits_list.append(logits)
            invalid_list.append(cv2.resize(invalid_by_name[tile_name].astype(np.uint8), (block_w, block_h), interpolation=cv2.INTER_NEAREST) > 0)
            source = cv2.cvtColor(cv2.imread(str(tiles_dir / tile_name)), cv2.COLOR_BGR2RGB)
            source_list.append(cv2.resize(source, (block_w, block_h), interpolation=cv2.INTER_LINEAR))
        next_row_off = blender.bands[index + 1][0].row_off if index + 1 < len(blender.bands) else None
        row0, label, overlay, source_block, invalid_block = blender.finish_band(band, logits_list, invalid_list, source_list, next_row_off)
        outputs.write_block(row0 - row_shift, -col_shift, label, overlay, source_block, invalid_block)
    return failed, tile_errors


def _classify_raster(*, image_path: Path, out_dir: Path, work_dir: Path, tile_runner, prehandle: int, denoise: int, device: str,
                     overlap: float = 0.0, logits_runner=None, roi_bbox=None) -> dict:
    """roi_bbox（WGS84 外包框）给出时只解译这块自定义区域，见 roi_window；不给就是整幅。"""
    tiles_dir = work_dir / "tiles"
    model_dir = work_dir / "model"
    mmseg_out_dir = work_dir / "mmseg_out"
    for directory in (tiles_dir, model_dir, mmseg_out_dir, out_dir):
        directory.mkdir(parents=True, exist_ok=True)
    with rasterio.open(image_path) as src:
        window = roi_window(src, roi_bbox) if roi_bbox is not None else None
        # 框选的区域往外扩半个切片（不出影像）作为推理范围，见 context_window；成果仍只覆盖区域本身。
        # 不重叠时没有融合，沿用旧做法：切片从区域左上角排起
        context = context_window(src, window, ROI_CONTEXT_MARGIN) if window is not None and overlap else None
        frame = context if context is not None else window
        source_width = int(frame.width) if frame is not None else src.width
        source_height = int(frame.height) if frame is not None else src.height
        tiles = plan_tiles(source_width, source_height, overlap=overlap)
        if len(tiles) > MAX_TILES_PER_IMAGE:
            raise ValueError(
                f"影像 {source_width}×{source_height} 像元需切 {len(tiles)} 片，超过单幅上限 {MAX_TILES_PER_IMAGE} 片，请先裁剪后再分类"
            )
        if frame is not None:
            # 切片起点换成影像里的绝对行列：读片、查黑边掩膜都按绝对位置；成果里的行列由 BandBlender 的 origin 换算
            tiles = [replace(tile, row_off=tile.row_off + int(frame.row_off), col_off=tile.col_off + int(frame.col_off))
                     for tile in tiles]
        stretch, fallback_mask = compute_stretch(src)
        tile_names = [f"tile_{tile.row:05d}_{tile.col:05d}.png" for tile in tiles]
        invalid_by_name = {}
        for tile, name in zip(tiles, tile_names):
            rgb, invalid = read_tile_rgb(src, tile, stretch, fallback_mask)
            cv2.imwrite(str(tiles_dir / name), np.ascontiguousarray(rgb[:, :, ::-1]))
            invalid_by_name[name] = invalid
        if window is not None and _roi_all_invalid(tiles, tile_names, invalid_by_name, window):
            # 框到了黑边/掩膜里：读片时就拦下，不白跑一遍模型，也不留空的成果文件
            raise ValueError("所选区域全是无数据（黑边或掩膜），请重新框选")
        outputs = RasterOutputs(out_dir, src, window=window)
        crs_text = str(src.crs) if src.crs is not None else None
        raster_size = (int(window.width), int(window.height)) if window is not None else (src.width, src.height)
    try:
        model_names = prepare_model_inputs(tiles_dir, model_dir, tile_names, prehandle, denoise)
        if overlap:
            failed, tile_errors = _blend_tiles(
                logits_runner, model_dir, tiles, tile_names, model_names, tiles_dir, invalid_by_name, outputs, frame, window)
        else:
            failed, tile_errors = _run_inference(tile_runner, model_dir, mmseg_out_dir, model_names, device)
            failed_set = set(failed)
            for tile, tile_name, model_name in zip(tiles, tile_names, model_names):
                source_rgb = cv2.cvtColor(cv2.imread(str(tiles_dir / tile_name)), cv2.COLOR_BGR2RGB)
                stem = Path(model_name).stem
                mask_path = mmseg_out_dir / f"mask_{stem}.png"
                overlay_path = mmseg_out_dir / f"pred_{stem}.png"
                if model_name in failed_set or not mask_path.is_file() or not overlay_path.is_file():
                    outputs.write_tile(tile, None, source_rgb, source_rgb, invalid_by_name[tile_name])
                    continue
                mask = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
                overlay_rgb = cv2.cvtColor(cv2.imread(str(overlay_path)), cv2.COLOR_BGR2RGB)
                outputs.write_tile(tile, mask, overlay_rgb, source_rgb, invalid_by_name[tile_name])
        files = outputs.finish()
    finally:
        outputs.close()
    valid_total = int(outputs.class_counts.sum())
    class_ratio = {
        CLASS_NAMES_EN[i]: (round(float(outputs.class_counts[i]) * 100 / valid_total, 2) if valid_total else 0.0)
        for i in range(len(PALETTE))
    }
    roi = None if window is None else {
        "row_off": int(window.row_off), "col_off": int(window.col_off), "height": int(window.height), "width": int(window.width),
    }
    # 实际切片推理的范围（框选区域往外扩了半个切片，不出影像）；整幅或不重叠时就是成果自己的范围
    inference = None if context is None else {
        "row_off": int(context.row_off), "col_off": int(context.col_off), "height": int(context.height), "width": int(context.width),
    }
    metadata = {
        "kind": "raster",
        "width": raster_size[0], "height": raster_size[1], "crs": crs_text,
        "resolution_ratio": 0.5, "tiles": len(tiles), "failed_tiles": len(failed),
        "tile_overlap": overlap,
        # 自定义解译区域：所框的经纬度范围与影像上实际取的像元窗口（向外取整到偶数）；成果范围 = bounds（影像坐标系）
        "roi_bbox": None if roi_bbox is None else [float(value) for value in roi_bbox],
        "roi_window": roi,
        "roi_inference_window": inference,
        "bounds": [round(float(value), 6) for value in array_bounds(outputs.height, outputs.width, outputs.transform)],
        "stretch": {"low": [float(v) for v in stretch.low], "high": [float(v) for v in stretch.high]},
        "prehandle": prehandle, "denoise": denoise, "model": MODEL_ID,
        "class_counts": {CLASS_NAMES_EN[i]: int(outputs.class_counts[i]) for i in range(len(PALETTE))},
        "class_ratio_percent": class_ratio,
    }
    (out_dir / "result.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=1), encoding="utf-8")
    shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "key": out_dir.name,
        "display_name": image_path.name,
        "kind": "raster",
        "width": raster_size[0], "height": raster_size[1], "crs": crs_text,
        "tiles": len(tiles), "failed_tiles": len(failed),
        "tile_errors": {str(name): str(message)[:300] for name, message in list(tile_errors.items())[:5]},
        "output_dir": str(out_dir),
        "files": files + ["result.json"],
        "class_ratio_percent": class_ratio,
        "roi_bbox": None if roi_bbox is None else [float(value) for value in roi_bbox],
    }


def _classify_picture(*, image_path: Path, out_dir: Path, work_dir: Path, tile_runner, prehandle: int, denoise: int, device: str) -> dict:
    model_dir = work_dir / "model"
    mmseg_out_dir = work_dir / "mmseg_out"
    for directory in (model_dir, mmseg_out_dir, out_dir):
        directory.mkdir(parents=True, exist_ok=True)
    model_names = prepare_model_inputs(image_path.parent, model_dir, [image_path.name], prehandle, denoise)
    failed, tile_errors = _run_inference(tile_runner, model_dir, mmseg_out_dir, model_names, device)
    if failed:
        raise RuntimeError(f"图片推理失败：{tile_errors.get(failed[0], '未知错误')}")
    stem = Path(model_names[0]).stem
    files = []
    for kind in ("pred", "mask"):
        target = out_dir / f"{kind}.png"
        shutil.copy2(mmseg_out_dir / f"{kind}_{stem}.png", target)
        files.append(target.name)
    shutil.copy2(mmseg_out_dir / f"pred_{stem}.png", out_dir / "preview.png")
    files.append("preview.png")
    shutil.rmtree(work_dir, ignore_errors=True)
    return {
        "key": out_dir.name,
        "display_name": image_path.name,
        "kind": "picture",
        "width": None, "height": None, "crs": None,
        "tiles": 1, "failed_tiles": 0, "tile_errors": {},
        "output_dir": str(out_dir),
        "files": files,
    }


def run_standalone_segmentation(
    *,
    image_paths: Sequence[str],
    prehandle: int = 0,
    denoise: int = 0,
    device: str = "auto",
    work_dir: Path,
    tile_runner: Callable,
    tile_overlap: float = 0.0,
    logits_runner: Optional[Callable] = None,
    roi_bbox: Optional[Sequence[float]] = None,
) -> dict:
    """独立地物分类流水线入口：逐幅准备模型输入 → 推理 → 拼成果。不碰数据库，不碰项目存储。

    tile_overlap>0 时走重叠切片融合，要有 logits_runner（推理 Worker 提供，逐片给出 softmax 前的输出）。
    roi_bbox（WGS84 外包框 [西经, 南纬, 东经, 北纬]）给出时只解译这块自定义区域：仅限单幅带坐标的影像。"""
    if prehandle not in PREHANDLE_CHOICES or denoise not in DENOISE_CHOICES:
        raise ValueError("增强/降噪参数只支持 0、2、4 与 0、3、5")
    if tile_overlap not in OVERLAP_CHOICES:
        raise ValueError(f"切片重叠比例只支持 {OVERLAP_CHOICES}")
    if not image_paths:
        raise ValueError("缺少影像")
    if roi_bbox is not None:
        single = Path(image_paths[0])
        if len(image_paths) != 1:
            raise ValueError("自定义解译区域只支持单幅影像")
        if not is_supported_raster(single.name):
            raise ValueError("自定义解译区域只适用于带坐标的 tif/tiff 影像")
    images: List[dict] = []
    errors: Dict[str, str] = {}
    for index, raw_path in enumerate(image_paths):
        image_path = Path(raw_path)
        if not image_path.is_file():
            raise FileNotFoundError(f"影像不存在: {image_path.name}")
        suffix = image_path.suffix.lower()
        if not is_supported_raster(image_path.name) and suffix not in PICTURE_EXTENSIONS:
            raise ValueError(f"不支持的影像类型：{image_path.name}")
        common = dict(
            out_dir=work_dir / "out" / f"{index:03d}",
            work_dir=work_dir / "images" / f"{index:03d}",
            tile_runner=tile_runner, prehandle=prehandle, denoise=denoise, device=device,
        )
        if suffix in PICTURE_EXTENSIONS and not is_supported_raster(image_path.name):
            result = _classify_picture(image_path=image_path, **common)
        else:
            result = _classify_raster(
                image_path=image_path, overlap=tile_overlap, logits_runner=logits_runner, roi_bbox=roi_bbox, **common)
        errors.update(result.pop("tile_errors"))
        images.append(result)
    images_root = work_dir / "images"
    if images_root.is_dir() and not any(images_root.iterdir()):
        images_root.rmdir()
    failed_total = sum(image["failed_tiles"] for image in images)
    if failed_total == 0:
        status = "completed"
    elif any(image["failed_tiles"] < image["tiles"] for image in images):
        status = "partial_failed"
    else:
        status = "failed"
    return {
        "status": status,
        "job_kind": "standalone_segmentation",
        "total_images": len(images),
        "total_tiles": sum(image["tiles"] for image in images),
        "failed_tiles": failed_total,
        "tile_errors": errors,
        "images": images,
    }
