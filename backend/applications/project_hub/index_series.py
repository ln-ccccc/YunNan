# -*- coding: utf-8 -*-
"""项目内的光谱指数序列（逐矿山、逐指数）：读写口径、来源标注、历史 Excel 导入、随配置快照携带。

一、数据在哪、长什么样
    projects/<project_id>/outputs/indices/<fid>.json
    {"fid": 696,
     "ndvi": {"data": [{"year": 2017, "year_end": 2018, "value": 0.19, "origin": "imported", "label": "2017–2018"}, ...],
              "mean": …, "trend": …, "mk_trend": …, "available": true, "origin": "imported",
              "source_file": "NDVI_2year.xlsx", "sources": [...], "reason": null, "message": ""},
     "ndbi": {"available": false, "origin": "missing", "message": "暂无真实的 NDBI 数据…", ...}}
    每个点 = 一个统计周期的一个值。year 是周期起始年（时间轴用），year_end 是结束年，
    单年数据两者相同。label 是给人看的周期（"2017–2018" 或 "2024"）。

二、来源只有两种，必须分得清（2026-12-02 负责人决定）
    imported 历史 Excel 导入（项目工作台「指数数据」）。多为一期两年的均值，周期随点保存。
    computed 系统计算（解译平台「光谱指数计算」：矿山边界内有效像元的均值，单年）。
    同一周期两种来源都有时都保留、图上都画；均值与趋势只用系统计算值。
    旧文件里的点没有 origin：按条目的 source_file 判断——project_inference 是系统计算，
    其余（Excel 文件名）是 2026-07 迁移进来的历史数据；那时的迁移只留了周期起始年，
    读出来标成 legacy，界面据此说明"原始周期未记录"。

三、写入规则：谁都不覆盖谁
    导入：同一周期、同为导入的值相同不算改动；不同要明确勾选「覆盖」才替换；
          同一周期已有系统计算值时保留系统值并计为冲突。
    系统计算：只替换同一年的系统计算点，不动导入点。
    重跑同一份文件结果不变（幂等）；导入不会改动 Excel 本身。

四、指数定义与代码里实际计算的一致（interface/analysis.py）：(甲 − 乙) ÷ (甲 + 乙)
    NDVI 近红外/红光，NDBI 短波红外/近红外，NDWI 绿光/近红外，NDSI 绿光/短波红外。
    trend 是最小二乘斜率（每年），mk_trend 只是斜率的正负号，不是 Mann-Kendall 检验。
"""
import base64
import hashlib
import io
import json
import logging
import math
import os
import re
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from applications.models.project import ProjectDataset

from applications.project_hub.project_storage import ProjectStorageValidationError
from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path

LOGGER = logging.getLogger(__name__)

INDEX_TYPES = ("ndvi", "ndbi", "ndwi", "ndsi")
ORIGIN_IMPORTED = "imported"
ORIGIN_COMPUTED = "computed"
ORIGIN_MISSING = "missing"
COMPUTED_SOURCE_FILE = "project_inference"
COMPUTED_SOURCE_NOTE = "系统计算：解译平台「光谱指数计算」，取矿山边界内有效像元的均值（单年）"
IMPORTED_SOURCE_NOTE = "历史导入：每个点是导入表格中该统计周期的值；原始影像、波段与计算脚本未随表留档"
LEGACY_MIGRATION_NOTE = "历史迁移数据（2026-07 由启动迁移装入）：只保留了统计周期的起始年份，原始周期未记录"
MAX_WORKBOOK_BYTES = 20 * 1024 * 1024
MAX_PERIOD_SPAN_YEARS = 10
MAX_LISTED_SAMPLES = 20
PREVIEW_ROWS = 8
YEAR_RANGE = (1900, 2100)

INDEX_DEFINITIONS = {
    "ndvi": {
        "code": "NDVI", "name": "归一化植被指数", "bands": ("近红外", "红光"),
        "formula": "(近红外 − 红光) ÷ (近红外 + 红光)", "reading": "取值 −1～1，越高植被越密",
    },
    "ndbi": {
        "code": "NDBI", "name": "归一化建筑指数", "bands": ("短波红外", "近红外"),
        "formula": "(短波红外 − 近红外) ÷ (短波红外 + 近红外)", "reading": "取值 −1～1，越高越偏建筑与裸露地表",
    },
    "ndwi": {
        "code": "NDWI", "name": "归一化水体指数", "bands": ("绿光", "近红外"),
        "formula": "(绿光 − 近红外) ÷ (绿光 + 近红外)", "reading": "取值 −1～1，越高越偏水体",
    },
    "ndsi": {
        "code": "NDSI", "name": "绿光与短波红外的归一化差值指数", "bands": ("绿光", "短波红外"),
        "formula": "(绿光 − 短波红外) ÷ (绿光 + 短波红外)",
        # 这条公式与通用的归一化雪被指数（NDSI）相同；它在矿山业务里代表什么，代码和文档都没有说明，
        # 不替业务下结论（2026-12-02 负责人要求：核实原始定义，避免错误的业务解释）
        "reading": "取值 −1～1；这条公式与通用的归一化雪被指数相同，用于矿山时的业务含义需与数据提供方核对",
    },
}

_PERIOD_RE = re.compile(r"^\s*((?:19|20)\d{2})\s*[-–—~～至到]\s*((?:19|20)\d{2})\s*$")
_YEAR_RE = re.compile(r"^\s*((?:19|20)\d{2})\s*$")
_FID_HEADERS = ("fid", "fid_1")
_VALUE_TOLERANCE = 1e-9


def index_definitions():
    """给接口用的指数定义（公式、波段、怎么读）。"""
    return {key: {**meta, "bands": list(meta["bands"])} for key, meta in INDEX_DEFINITIONS.items()}


def missing_message(index_key):
    meta = INDEX_DEFINITIONS[index_key]
    bands = "、".join(meta["bands"])
    return (
        f"暂无真实的 {meta['code']} 数据：这个项目既没有导入过历史数据，也没有系统计算结果。"
        f"需要有含{bands}波段的多光谱影像来计算，或在项目工作台「指数数据」里导入历史 Excel。"
    )


# ---------------------------------------------------------------------------
# 读写与规范化
# ---------------------------------------------------------------------------

# 生产后端跑在 Docker Desktop 的宿主目录挂载上：解析一次路径、打开一个文件各约 10 毫秒。
# 565 座矿山逐个串行读一遍要 10 秒以上，会撞上 BFF 的请求超时（2026-12-02 隔离演练实测：
# 导入 17 秒 → 502，而后端其实已经写完）。目录只解析一次，文件读写都放进线程池。
_READ_WORKERS = 16


@lru_cache(maxsize=1024)
def _indices_dir_cached(storage_root, project_id):
    return resolve_storage_path(storage_root, Path("projects") / str(project_id) / "outputs" / "indices")


def _indices_dir(project_id):
    return _indices_dir_cached(str(get_storage_root()), int(project_id))


def _read_many(project_id, fids):
    """并发读取一组矿山的指数文件：{fid: payload 或 None}。"""
    directory = _indices_dir(project_id)
    wanted = [directory / f"{fid}.json" for fid in fids]
    if not wanted:
        return {}
    with ThreadPoolExecutor(max_workers=_READ_WORKERS) as pool:
        payloads = list(pool.map(_read_json, wanted))
    return dict(zip(fids, payloads))


def _read_json(path):
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_json(path, payload):
    """原子替换：读到的一定是完整的旧文件或完整的新文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def period_label(year, year_end):
    return f"{year}–{year_end}" if year_end != year else str(year)


def normalize_point(raw, legacy_origin):
    """一个点的规范形态；年份或数值不合法返回 None。旧文件的点缺 origin / year_end / label。"""
    try:
        year = int(raw["year"])
        value = float(raw["value"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(value) or not YEAR_RANGE[0] <= year <= YEAR_RANGE[1]:
        return None
    try:
        year_end = int(raw.get("year_end", year))
    except (TypeError, ValueError):
        year_end = year
    if year_end < year:
        year_end = year
    origin = raw.get("origin")
    if origin not in (ORIGIN_IMPORTED, ORIGIN_COMPUTED):
        origin = legacy_origin
    point = {"year": year, "year_end": year_end, "value": value, "origin": origin, "label": period_label(year, year_end)}
    # 2026-07 迁移进来的历史数据只留下了周期起始年（"2017" 实际是表里的 2017–2018）。
    # 记一个内部标记：再次导入同一份表时按起始年对上，不会把同一个值当成两个周期存两遍。
    if origin == ORIGIN_IMPORTED and raw.get("origin") is None and raw.get("year_end") is None:
        point["_legacy"] = True
    return point


def _public_point(point):
    """读出口径里的点：只留 year / year_end / value / origin / label。"""
    return {key: value for key, value in point.items() if not key.startswith("_")}


def _stored_point(point):
    """落盘的点：旧数据保持旧写法（只有 year / value）——它的周期结束年确实没留下来，
    写成规范形态反而会让下一次导入认不出它、把同一个值存成两个周期。"""
    if point.get("_legacy"):
        return {"year": point["year"], "value": point["value"]}
    return _public_point(point)


def _same_period(existing, incoming):
    """两个点是不是同一期。旧数据（_legacy）只有周期起始年：起始年相同就是同一期。"""
    if existing["year"] != incoming["year"]:
        return False
    return existing["year_end"] == incoming["year_end"] or existing.get("_legacy") or incoming.get("_legacy")


def _entry_origin(points):
    origins = {point["origin"] for point in points}
    if not origins:
        return ORIGIN_MISSING
    if len(origins) == 1:
        return origins.pop()
    return "mixed"


def _trend_key(point):
    # 两年均值落在周期中点上；全是等间隔周期时斜率与用起始年完全一样
    return (point["year"] + point["year_end"]) / 2.0


def _stats(points):
    """均值与最小二乘斜率。同一周期两种来源都有时只用系统计算值（不重复计一期）。"""
    by_period = {}
    for point in points:
        current = by_period.get((point["year"], point["year_end"]))
        if current is None or (current["origin"] != ORIGIN_COMPUTED and point["origin"] == ORIGIN_COMPUTED):
            by_period[(point["year"], point["year_end"])] = point
    chosen = sorted(by_period.values(), key=_trend_key)
    if not chosen:
        return None, None, "no_data"
    values = [point["value"] for point in chosen]
    mean = sum(values) / len(values)
    if len(chosen) < 2:
        return mean, None, "insufficient_data"
    xs = [_trend_key(point) for point in chosen]
    x_mean = sum(xs) / len(xs)
    denominator = sum((x - x_mean) ** 2 for x in xs)
    slope = sum((x - x_mean) * (v - mean) for x, v in zip(xs, values)) / denominator if denominator else 0.0
    direction = "upward" if slope > 1e-12 else ("downward" if slope < -1e-12 else "stable")
    return mean, slope, direction


def _definition(index_key):
    meta = INDEX_DEFINITIONS[index_key]
    return {"name": meta["name"], "formula": meta["formula"], "reading": meta["reading"]}


def make_entry(points, *, source_file, sources, empty_reason, empty_message, index_key=None):
    """由一组规范化的点生成一个指数条目。index_key 给了时随条目带上定义（界面直接展示，不另查）。"""
    points = sorted(points, key=lambda point: (point["year"], point["year_end"], point["origin"] != ORIGIN_COMPUTED))
    mean, trend, direction = _stats(points)
    available = bool(points)
    return {
        "data": points,
        "mean": mean,
        "trend": trend,
        "mk_trend": direction,
        "available": available,
        "origin": _entry_origin(points),
        "source_file": source_file,
        "sources": sources,
        "reason": None if available else empty_reason,
        "message": "" if available else empty_message,
        "definition": _definition(index_key) if index_key else None,
    }


def missing_entry(index_key):
    return make_entry(
        [], source_file=None, sources=[], empty_reason="no_data", empty_message=missing_message(index_key), index_key=index_key,
    )


def normalize_entry(entry, index_key):
    """读出来的条目：补齐旧文件缺的字段（点的来源、周期、标签），并按实际有效期数纠正统计。"""
    if not isinstance(entry, dict):
        return missing_entry(index_key)
    raws = [raw for raw in (entry.get("data") or []) if isinstance(raw, dict)]
    legacy_origin = ORIGIN_COMPUTED if entry.get("source_file") == COMPUTED_SOURCE_FILE else ORIGIN_IMPORTED
    points = []
    for raw in raws:
        point = normalize_point(raw, legacy_origin)
        if point is not None:
            points.append(point)
    sources = [dict(item) for item in (entry.get("sources") or []) if isinstance(item, dict)]
    # 2026-07 迁移进来的历史数据与旧版系统计算结果都没有来源记录：按条目的 source_file 补一条
    if points and not any(item.get("origin") == legacy_origin for item in sources):
        if legacy_origin == ORIGIN_IMPORTED:
            sources.append({
                "origin": ORIGIN_IMPORTED, "file": entry.get("source_file"), "legacy": True, "note": LEGACY_MIGRATION_NOTE,
            })
        else:
            sources.append({"origin": ORIGIN_COMPUTED, "note": COMPUTED_SOURCE_NOTE})
    normalized = make_entry(
        points,
        source_file=entry.get("source_file"),
        sources=sources,
        empty_reason=entry.get("reason") or "no_data",
        empty_message=entry.get("message") or missing_message(index_key),
        index_key=index_key,
    )
    # 有两期以上时，文件里存下来的均值、趋势只要各自是有效数字就原样沿用（项目级聚合也用这两个数），
    # 读一次不改动已有业务数据；缺的才按实际期数现算（趋势缺就置空，不把缺失显示成 0）。
    # 单期的条目均值就是那一期的值，不走存下来的数。
    if len({(point["year"], point["year_end"]) for point in points}) >= 2:
        stored_mean = _finite_number(entry.get("mean"))
        stored_trend = _finite_number(entry.get("trend"))
        if stored_mean is not None:
            normalized["mean"] = stored_mean
        if stored_trend is not None:
            normalized["trend"] = stored_trend
        if entry.get("mk_trend") in ("upward", "downward", "stable"):
            normalized["mk_trend"] = entry["mk_trend"]
    if not points:
        normalized["origin"] = ORIGIN_MISSING
    return normalized


def _finite_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def normalize_payload(payload):
    """整份逐矿指数文件读出口径（溯源、单矿接口共用）。"""
    if not isinstance(payload, dict):
        return payload
    normalized = {"fid": payload.get("fid"), **{key: normalize_entry(payload.get(key), key) for key in INDEX_TYPES if payload.get(key) is not None}}
    for entry in normalized.values():
        if isinstance(entry, dict) and isinstance(entry.get("data"), list):
            entry["data"] = [_public_point(point) if isinstance(point, dict) else point for point in entry["data"]]
    return normalized


def read_mine_payload(project_id, fid, *, normalized=True):
    payload = _read_json(_indices_dir(project_id) / f"{fid}.json")
    if payload is None:
        return None
    return normalize_payload(payload) if normalized else payload


def write_mine_payload(project_id, fid, payload):
    _write_json(_indices_dir(project_id) / f"{fid}.json", _without_private_points(payload))


def _without_private_points(payload):
    """落盘形态：点里只留 year / year_end / value / origin / label（旧数据只有 year / value），内部标记不进文件。"""
    if not isinstance(payload, dict):
        return payload
    stored = dict(payload)
    for key in INDEX_TYPES:
        entry = stored.get(key)
        if isinstance(entry, dict) and isinstance(entry.get("data"), list):
            stored[key] = {**entry, "data": [_stored_point(point) if isinstance(point, dict) else point for point in entry["data"]]}
    return stored


def put_entry(payload, fid, index_key, entry):
    """把一个指数条目放回整份文件（其余条目原样保留）。

    还没有任何数据的指数补一条「暂无真实数据」的条目：界面上四种指数都有明确说法，
    不会因为文件里没有这个键就显示一句泛泛的"暂无历史指标数据"。
    """
    merged = dict(payload or {})
    merged["fid"] = int(fid)
    merged[index_key] = entry
    for key in INDEX_TYPES:
        if key != index_key and not isinstance(merged.get(key), dict):
            merged[key] = missing_entry(key)
    return merged


def upsert_computed_entry(existing_entry, index_key, year, value):
    """系统计算结果并入：只替换同一年的系统计算点，导入点原样保留。"""
    entry = normalize_entry(existing_entry, index_key) if existing_entry is not None else missing_entry(index_key)
    points = [point for point in entry["data"] if not (point["origin"] == ORIGIN_COMPUTED and point["year"] == year)]
    points.append({"year": year, "year_end": year, "value": float(value), "origin": ORIGIN_COMPUTED, "label": period_label(year, year)})
    sources = [item for item in entry["sources"] if not (item.get("origin") == ORIGIN_COMPUTED and not item.get("file"))]
    sources.append({"origin": ORIGIN_COMPUTED, "note": COMPUTED_SOURCE_NOTE})
    imported_files = [item.get("file") for item in sources if item.get("origin") == ORIGIN_IMPORTED and item.get("file")]
    return make_entry(
        points, source_file=imported_files[-1] if imported_files else COMPUTED_SOURCE_FILE, sources=sources,
        empty_reason="no_valid_observation", empty_message="暂无有效观测", index_key=index_key,
    )


def merge_imported_entry(existing_entry, index_key, incoming, source_record, overwrite):
    """导入的历史数据并入一个指数条目。返回 (新条目或 None=无改动, 计数)。

    incoming 是规范化的导入点列表。计数键：added / unchanged / overwritten / kept_existing / kept_computed
    """
    entry = normalize_entry(existing_entry, index_key) if existing_entry is not None else missing_entry(index_key)
    points = list(entry["data"])
    counts = Counter()
    conflicts = []
    for new in incoming:
        # 旧数据的点只有起始年：起始年相同就是表里的这一期
        same_period = [point for point in points if _same_period(point, new)]
        imported = [point for point in same_period if point["origin"] == ORIGIN_IMPORTED]
        if any(point["origin"] == ORIGIN_COMPUTED for point in same_period):
            counts["kept_computed"] += 1
            conflicts.append({"year": new["label"], "kind": "kept_computed", "incoming": new["value"]})
        if not imported:
            points.append(new)
            counts["added"] += 1
            continue
        old = imported[0]
        if math.isclose(old["value"], new["value"], abs_tol=_VALUE_TOLERANCE):
            counts["unchanged"] += 1
            if old.get("_legacy"):
                # 同一个值：旧数据只是没留下周期结束年，用表里的周期信息替换它，数值不变
                points[points.index(old)] = new
                counts["relabeled"] += 1
        elif overwrite:
            points[points.index(old)] = new
            counts["overwritten"] += 1
            conflicts.append({"year": new["label"], "kind": "overwritten", "existing": old["value"], "incoming": new["value"]})
        else:
            counts["kept_existing"] += 1
            conflicts.append({"year": new["label"], "kind": "imported_differs", "existing": old["value"], "incoming": new["value"]})
    changed = counts["added"] + counts["overwritten"] + counts["relabeled"] > 0
    if not changed:
        return None, counts, conflicts[:MAX_LISTED_SAMPLES]
    # 同一份表（文件名 + 内容指纹）重复导入时替换旧的来源记录，不让它越积越多
    sources = [
        item for item in entry["sources"]
        if not (item.get("origin") == ORIGIN_IMPORTED and item.get("file") == source_record.get("file")
                and item.get("sha256") == source_record.get("sha256"))
    ]
    sources.append(source_record)
    # 旧数据的周期都对上了，"原始周期未记录"的说明就不成立了
    if counts["relabeled"] and not any(point.get("_legacy") for point in points):
        sources = [item for item in sources if not item.get("legacy")]
    files = [item.get("file") for item in sources if item.get("origin") == ORIGIN_IMPORTED and item.get("file")]
    new_entry = make_entry(
        points, source_file=files[-1] if files else entry.get("source_file"), sources=sources,
        empty_reason="no_valid_observation", empty_message="暂无有效观测", index_key=index_key,
    )
    return new_entry, counts, conflicts[:MAX_LISTED_SAMPLES]


# ---------------------------------------------------------------------------
# 历史 Excel：解析、预览、导入
# ---------------------------------------------------------------------------

def _detect_index_type(filename, sheet_title, explicit):
    if explicit:
        key = str(explicit).strip().lower()
        if key not in INDEX_TYPES:
            raise ProjectStorageValidationError("不支持的指数类型")
        return key
    for text in (Path(filename or "").stem, sheet_title or ""):
        lowered = str(text).lower()
        for key in INDEX_TYPES:
            if key in lowered:
                return key
    raise ProjectStorageValidationError("无法从文件名或工作表名识别指数类型，请选择是哪一种指数")


def _parse_fid_cell(cell):
    if isinstance(cell, bool) or cell is None:
        return None
    try:
        number = float(str(cell).strip())
    except ValueError:
        return None
    if not math.isfinite(number) or number != int(number):
        return None
    return int(number)


def parse_index_workbook(content, filename, index_type=None):
    """解析一份历史指数 Excel。只认第一张工作表；第一行是表头。

    表头：一列矿山编号（FID_1 或 FID），其余列是统计期——"2017-2018" 这样的区间或单个年份。
    读不出来、单元格不是数、超出 [−1, 1] 的值都记进 issues 并跳过，不中断整份表。
    """
    if not content:
        raise ProjectStorageValidationError("上传的文件是空的")
    if len(content) > MAX_WORKBOOK_BYTES:
        raise ProjectStorageValidationError("文件超过 20MB，无法导入")
    if not str(filename or "").lower().endswith(".xlsx"):
        raise ProjectStorageValidationError("只支持 .xlsx 格式的 Excel 文件")
    # openpyxl 只在读 Excel 时用，所以放在函数里导入：推理 Worker 镜像没有这个包，而发布推理成果的
    # 模块会导入本模块——放在模块顶层会让项目推理在发布阶段整任务失败（2026-12-02 隔离栈真实 GPU 验收发现）
    from openpyxl import load_workbook

    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 - 损坏/加密/改了扩展名的文件都走这里
        raise ProjectStorageValidationError("不是可读取的 Excel 文件") from exc
    sheet = workbook.worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = next(rows, None)
    if not header:
        raise ProjectStorageValidationError("工作表是空的")
    headers = [str(value).strip() if value is not None else "" for value in header]
    fid_column = next((index for index, value in enumerate(headers) if value.lower() in _FID_HEADERS), None)
    if fid_column is None:
        raise ProjectStorageValidationError("找不到矿山编号列：表头需要有一列叫 FID_1（或 FID）")
    periods = []
    ignored = []
    for index, value in enumerate(headers):
        if index == fid_column or not value:
            continue
        match = _PERIOD_RE.match(value)
        if match:
            start, end = int(match.group(1)), int(match.group(2))
            if start > end or end - start > MAX_PERIOD_SPAN_YEARS:
                ignored.append(value)
                continue
            periods.append({"column": index, "start": start, "end": end, "label": period_label(start, end)})
            continue
        match = _YEAR_RE.match(value)
        if match:
            year = int(match.group(1))
            periods.append({"column": index, "start": year, "end": year, "label": period_label(year, year)})
            continue
        ignored.append(value)
    if not periods:
        raise ProjectStorageValidationError(
            "找不到统计期列：表头应是年份（如 2024）或年份区间（如 2017-2018）。"
            + ("未识别的列：" + "、".join(ignored) if ignored else "")
        )
    index_key = _detect_index_type(filename, sheet.title, index_type)

    issues = []
    issue_counts = Counter()

    def note(kind, message, **detail):
        issue_counts[kind] += 1
        if len(issues) < MAX_LISTED_SAMPLES:
            issues.append({"kind": kind, "message": message, **detail})

    mines = {}
    cells = Counter()
    for row_number, row in enumerate(rows, start=2):
        if not row or all(cell is None or str(cell).strip() == "" for cell in row):
            continue
        fid = _parse_fid_cell(row[fid_column] if fid_column < len(row) else None)
        if fid is None or fid <= 0:
            note("bad_fid", f"第 {row_number} 行的矿山编号不是正整数，已跳过", row=row_number)
            continue
        values = {}
        for period in periods:
            cell = row[period["column"]] if period["column"] < len(row) else None
            if cell is None or (isinstance(cell, str) and not cell.strip()):
                cells["blank"] += 1
                continue
            try:
                value = float(cell)
            except (TypeError, ValueError):
                cells["invalid"] += 1
                note("invalid_value", f"矿山 {fid} 在「{period['label']}」的值不是数字，已忽略", fid=fid, column=period["label"])
                continue
            if not math.isfinite(value) or value < -1 or value > 1:
                cells["invalid"] += 1
                note("out_of_range", f"矿山 {fid} 在「{period['label']}」的值超出 −1～1，已忽略", fid=fid, column=period["label"])
                continue
            cells["valid"] += 1
            values[(period["start"], period["end"])] = value
        if fid in mines:
            if mines[fid] == values:
                note("duplicate_merged", f"矿山 {fid} 出现了两次且数值相同，已合并为一条", fid=fid)
            else:
                note("duplicate_conflict", f"矿山 {fid} 出现了两次且数值不同，保留了先出现的那条", fid=fid)
            continue
        mines[fid] = values
    return {
        "index_type": index_key,
        "sheet": sheet.title,
        "fid_column": headers[fid_column],
        "periods": [{key: period[key] for key in ("start", "end", "label")} for period in periods],
        "ignored_columns": ignored,
        "mines": mines,
        "cells": dict(cells),
        "issues": issues,
        "issue_counts": dict(issue_counts),
    }


def _source_record(index_key, filename, sha256, periods):
    spans = sorted({period["end"] - period["start"] for period in periods})
    return {
        "origin": ORIGIN_IMPORTED,
        "file": filename,
        "sha256": sha256,
        "index_type": index_key,
        "imported_at": datetime.now(timezone.utc).isoformat(),
        "periods": [period["label"] for period in periods],
        "period_type": "two_year_average" if spans == [1] else ("single_year" if spans == [0] else "mixed"),
        "note": IMPORTED_SOURCE_NOTE,
    }


def _incoming_points(values):
    return [
        {"year": start, "year_end": end, "value": value, "origin": ORIGIN_IMPORTED, "label": period_label(start, end)}
        for (start, end), value in sorted(values.items())
    ]


def plan_import(project, parsed, *, overwrite):
    """对照项目现有数据算出导入结果（不写任何文件）。预览与正式导入共用，保证"看到的 = 写进去的"。"""
    bound = {binding.mine_fid: binding for binding in project.mines}
    index_key = parsed["index_type"]
    unbound = sorted(fid for fid in parsed["mines"] if fid not in bound)
    totals = Counter()
    conflicts = []
    writes = []
    candidates = sorted(fid for fid, values in parsed["mines"].items() if fid in bound and values)
    # 这里要文件里的原始条目：旧数据的点只有起始年，先规范化就认不出来了
    existing_by_fid = _read_many(project.id, candidates)
    for fid in candidates:
        values = parsed["mines"][fid]
        existing = existing_by_fid.get(fid)
        entry, counts, found = merge_imported_entry(
            existing.get(index_key) if existing else None, index_key, _incoming_points(values), {}, overwrite,
        )
        totals.update(counts)
        conflicts.extend({"fid": fid, **item} for item in found)
        if entry is not None:
            writes.append((fid, existing, entry))
    matched = sum(1 for fid in parsed["mines"] if fid in bound and parsed["mines"][fid])
    # 表里识别出的列不等于实际导入的周期：只有不属于本项目的矿山有值的列（如只有编号 1 有值的 2022 列）不算
    written = sorted({period for fid in candidates for period in parsed["mines"][fid]})
    return {
        "index_type": index_key,
        "index_code": INDEX_DEFINITIONS[index_key]["code"],
        "sheet": parsed["sheet"],
        "fid_column": parsed["fid_column"],
        "periods": parsed["periods"],
        "periods_written": [{"start": start, "end": end, "label": period_label(start, end)} for start, end in written],
        "ignored_columns": parsed["ignored_columns"],
        "rows_total": len(parsed["mines"]),
        "mines_matched": matched,
        "mines_unbound": len(unbound),
        "unbound_samples": unbound[:MAX_LISTED_SAMPLES],
        "cells": parsed["cells"],
        "issues": parsed["issues"],
        "issue_counts": parsed["issue_counts"],
        "points": {
            "to_add": totals["added"],
            "unchanged": totals["unchanged"],
            "to_overwrite": totals["overwritten"],
            "kept_existing": totals["kept_existing"],
            "kept_computed": totals["kept_computed"],
            "relabeled": totals["relabeled"],
        },
        "conflicts": conflicts[:MAX_LISTED_SAMPLES],
        "conflict_total": len(conflicts),
        "mines_to_write": len(writes),
    }, writes


def _preview_rows(project, parsed):
    bound = {binding.mine_fid: getattr(binding, "mine_name_snapshot", None) for binding in project.mines}
    rows = []
    for fid, values in sorted(parsed["mines"].items(), key=lambda item: (item[0] not in bound, item[0])):
        if len(rows) >= PREVIEW_ROWS:
            break
        rows.append({
            "fid": fid,
            "mine_name": bound.get(fid) or f"矿山 {fid}",
            "bound": fid in bound,
            "values": {period_label(start, end): value for (start, end), value in sorted(values.items())},
        })
    return rows


def preview_import(project, content, filename, index_type=None, overwrite=False):
    """预览 = 带着同样选项的 dry-run：勾不勾「覆盖」看到的结论不同。"""
    parsed = parse_index_workbook(content, filename, index_type)
    plan, _writes = plan_import(project, parsed, overwrite=bool(overwrite))
    plan.update({
        "filename": filename,
        "sha256": hashlib.sha256(content).hexdigest(),
        "preview_rows": _preview_rows(project, parsed),
    })
    return plan


def _store_source(project, filename, content, sha256, config):
    """把导入的 Excel 原样存进项目（outputs/index_sources/），并登记为 mine_indices 数据集。

    同名同内容不重复存；同名但内容不同时换成带指纹后缀的名字，两次导入的来源都留得住。
    返回实际存下的文件名。
    """
    from applications.extensions import db

    directory = resolve_storage_path(
        get_storage_root(), Path("projects") / str(project.id) / "outputs" / "index_sources"
    )
    directory.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename or "indices.xlsx").name
    target = directory / safe_name
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() != sha256:
        target = directory / f"{Path(safe_name).stem}-{sha256[:8]}{Path(safe_name).suffix}"
    if not target.is_file():
        _write_bytes(target, content)
    key = _storage_key(target)
    dataset = ProjectDataset.query.filter_by(project_id=project.id, dataset_kind="mine_indices", file_path=key).first()
    if dataset is None:
        db.session.add(ProjectDataset(
            project_id=project.id,
            dataset_kind="mine_indices",
            display_name=target.name,
            file_path=key,
            source_format="xlsx",
            slice_config_json=json.dumps(
                {"legacy_source": "project_index_import", **config}, ensure_ascii=False
            ),
        ))
    return target.name


def _storage_key(path):
    return path.relative_to(get_storage_root().resolve()).as_posix()


def apply_import(project, content, filename, index_type=None, overwrite=False, dry_run=True, actor="system"):
    """导入历史指数 Excel。dry_run 只给差异统计；正式导入写文件、存来源表、登记数据集、记活动。

    与预览走同一个 plan_import，所以「预览看到的」就是「写进去的」；同一份表重复导入不再改动任何文件。
    """
    parsed = parse_index_workbook(content, filename, index_type)
    plan, writes = plan_import(project, parsed, overwrite=overwrite)
    sha256 = hashlib.sha256(content).hexdigest()
    index_key = parsed["index_type"]
    plan.update({"filename": filename, "sha256": sha256, "dry_run": bool(dry_run), "preview_rows": _preview_rows(project, parsed)})
    if dry_run:
        return plan
    if plan["mines_matched"] == 0:
        raise ProjectStorageValidationError("这份表里没有本项目的矿山（请核对矿山编号列），没有导入任何数据")
    from applications.extensions import db
    from applications.project_hub._foundation import _append_activity

    changed = plan["points"]["to_add"] + plan["points"]["to_overwrite"] + plan["points"]["relabeled"]
    if changed:
        stored_name = _store_source(project, filename, content, sha256, {
            "index_type": index_key, "sha256": sha256,
            "periods": [period["label"] for period in plan["periods_written"]],
            "mine_count": plan["mines_matched"],
        })
        record = _source_record(index_key, stored_name, sha256, plan["periods_written"])

        def write_one(item):
            fid, existing, _entry = item
            entry, _counts, _conflicts = merge_imported_entry(
                existing.get(index_key) if existing else None, index_key,
                _incoming_points(parsed["mines"][fid]), record, overwrite,
            )
            # 文件里其它指数的条目原样保留：旧数据保持旧写法，不能借这次写入变成"周期已知的单年值"
            write_mine_payload(project.id, fid, put_entry(dict(existing) if existing else {"fid": fid}, fid, index_key, entry))

        with ThreadPoolExecutor(max_workers=_READ_WORKERS) as pool:
            list(pool.map(write_one, writes))
    _append_activity(
        project.id, "indices_imported",
        {
            "index_type": index_key, "filename": stored_name if changed else filename, "sha256": sha256,
            "overwrite": bool(overwrite), **plan["points"], "mines_to_write": plan["mines_to_write"],
            "mines_unbound": plan["mines_unbound"], "conflict_total": plan["conflict_total"],
        },
        actor=actor, target={"type": "project", "id": str(project.id)},
    )
    db.session.commit()
    plan["applied"] = True
    plan["changed"] = bool(changed)
    return plan


# ---------------------------------------------------------------------------
# 项目现状（给导入面板看）与随配置快照携带
# ---------------------------------------------------------------------------

def project_index_summary(project):
    """项目里四种指数的现状：多少座矿山有数、来自哪里、有哪些周期和来源表。"""
    bound = [binding.mine_fid for binding in project.mines]
    counts = {key: Counter() for key in INDEX_TYPES}
    periods = {key: set() for key in INDEX_TYPES}
    sources = {}
    for fid, payload in _read_many(project.id, bound).items():
        payload = normalize_payload(payload) if payload else None
        if not payload:
            continue
        for key in INDEX_TYPES:
            entry = payload.get(key)
            if not entry or not entry.get("available"):
                continue
            counts[key]["mines"] += 1
            for point in entry["data"]:
                counts[key][point["origin"]] += 1
                periods[key].add(point["label"])
            for item in entry.get("sources") or []:
                # 同一份表（文件名 + 内容指纹）不论导入几次只列一条；时间取最近一次导入
                identity = (item.get("index_type"), item.get("origin"), item.get("file"), item.get("sha256"))
                record = sources.setdefault(identity, {**item, "mines": 0})
                record["mines"] += 1
                record["imported_at"] = max(record.get("imported_at") or "", item.get("imported_at") or "")
    return {
        "mine_total": len(bound),
        "definitions": index_definitions(),
        "indices": {
            key: {
                **INDEX_DEFINITIONS[key], "bands": list(INDEX_DEFINITIONS[key]["bands"]),
                "mines_with_data": counts[key]["mines"],
                "mines_missing": len(bound) - counts[key]["mines"],
                "points_imported": counts[key][ORIGIN_IMPORTED],
                "points_computed": counts[key][ORIGIN_COMPUTED],
                "periods": sorted(periods[key], key=lambda label: int(label[:4])),
            }
            for key in INDEX_TYPES
        },
        "sources": sorted(sources.values(), key=lambda item: (item.get("imported_at") or "", item.get("file") or "")),
    }


def export_for_snapshot(project_id):
    """配置快照用：全部逐矿指数序列 + 来源表原文（base64）。没有指数数据时返回 None。"""
    directory = _indices_dir(project_id)
    if not directory.is_dir():
        return None
    paths = sorted(path for path in directory.glob("*.json") if path.stem.isdigit())
    if not paths:
        return None
    with ThreadPoolExecutor(max_workers=_READ_WORKERS) as pool:
        mines = {path.stem: payload for path, payload in zip(paths, pool.map(_read_json, paths)) if payload is not None}
    if not mines:
        return None
    sources = []
    source_dir = directory.parent / "index_sources"
    for path in sorted(source_dir.glob("*.xlsx")) if source_dir.is_dir() else []:
        content = path.read_bytes()
        record = {"file": path.name, "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
        if len(content) <= MAX_WORKBOOK_BYTES:
            record["content_b64"] = base64.b64encode(content).decode("ascii")
        sources.append(record)
    return {"version": 1, "mines": mines, "sources": sources}


def merge_from_snapshot(project_id, section):
    """把配置快照里的指数序列并进目标项目：只补目标里没有的点，不改目标里已有的点。

    快照里不在目标项目的矿山跳过；来源表原文恢复到 outputs/index_sources/（同名同内容不重复写），
    这样快照里 mine_indices 数据集登记的路径在目标项目里是真实存在的。
    """
    from applications.project_hub._foundation import _get_project_or_404

    if not isinstance(section, dict) or not isinstance(section.get("mines"), dict):
        return {"mines": 0, "points_added": 0, "points_kept": 0, "points_completed": 0, "mines_skipped_unbound": 0, "files_restored": 0}
    project = _get_project_or_404(project_id)
    bound = {binding.mine_fid for binding in project.mines}
    incoming = {}
    for fid_text, payload in section["mines"].items():
        try:
            fid = int(fid_text)
        except (TypeError, ValueError):
            continue
        if fid in bound and isinstance(payload, dict):
            incoming[fid] = payload
    counts = Counter()
    counts["mines_skipped_unbound"] = len(section["mines"]) - len(incoming)
    existing_raw = _read_many(project_id, sorted(incoming))

    def merge_one(item):
        fid, snapshot_payload = item
        existing = existing_raw.get(fid)
        # 目标里已有的条目用内部形态：旧数据的点带 _legacy 标记，能按起始年对上快照里的两年周期
        entries = {key: normalize_entry(existing.get(key), key) for key in INDEX_TYPES if existing and existing.get(key) is not None}
        local = Counter()
        updated = {}
        for key in INDEX_TYPES:
            snapshot_entry = snapshot_payload.get(key)
            if not isinstance(snapshot_entry, dict):
                continue
            current = entries.get(key) or missing_entry(key)
            entry_touched = False
            legacy_origin = ORIGIN_COMPUTED if snapshot_entry.get("source_file") == COMPUTED_SOURCE_FILE else ORIGIN_IMPORTED
            for raw in snapshot_entry.get("data") or []:
                point = normalize_point(raw, legacy_origin)
                if point is None:
                    continue
                same = [old for old in current["data"] if _same_period(old, point)]
                if same:
                    local["points_kept"] += 1
                    old = same[0]
                    # 目标里是旧数据、快照里带着完整的周期、数值相同：补上周期信息，数值不变
                    if old.get("_legacy") and not point.get("_legacy") and math.isclose(old["value"], point["value"], abs_tol=_VALUE_TOLERANCE):
                        data = list(current["data"])
                        data[data.index(old)] = point
                        current = make_entry(
                            data, source_file=current.get("source_file"),
                            sources=[item for item in current.get("sources") or [] if not item.get("legacy")],
                            empty_reason="no_valid_observation", empty_message="暂无有效观测", index_key=key,
                        )
                        local["points_completed"] += 1
                        entry_touched = True
                    continue
                sources = [item for item in current.get("sources") or [] if not (item.get("origin") == ORIGIN_IMPORTED and item.get("legacy"))]
                incoming_sources = [dict(item) for item in snapshot_entry.get("sources") or [] if isinstance(item, dict)]
                seen = {(item.get("origin"), item.get("file"), item.get("sha256")) for item in sources}
                sources += [item for item in incoming_sources if (item.get("origin"), item.get("file"), item.get("sha256")) not in seen]
                files = [item.get("file") for item in sources if item.get("origin") == ORIGIN_IMPORTED and item.get("file")]
                current = make_entry(
                    current["data"] + [point], source_file=files[-1] if files else current.get("source_file"), sources=sources,
                    empty_reason="no_valid_observation", empty_message="暂无有效观测", index_key=key,
                )
                local["points_added"] += 1
                entry_touched = True
            if entry_touched:
                updated[key] = current
        if updated:
            # 没动过的条目按文件里原来的样子写回
            write_mine_payload(project_id, fid, {**(existing or {}), "fid": fid, **updated})
            local["mines"] += 1
        return local

    if incoming:
        with ThreadPoolExecutor(max_workers=_READ_WORKERS) as pool:
            for local in pool.map(merge_one, incoming.items()):
                counts.update(local)
    files_restored = 0
    for record in section.get("sources") or []:
        content_b64 = record.get("content_b64") if isinstance(record, dict) else None
        name = record.get("file") if isinstance(record, dict) else None
        if not content_b64 or not name or Path(name).name != name:
            continue
        target = resolve_storage_path(
            get_storage_root(), Path("projects") / str(project_id) / "outputs" / "index_sources" / name
        )
        content = base64.b64decode(content_b64)
        if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == record.get("sha256"):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_bytes(target, content)
        files_restored += 1
    return {
        "mines": counts["mines"], "points_added": counts["points_added"], "points_kept": counts["points_kept"],
        "points_completed": counts["points_completed"],
        "mines_skipped_unbound": counts["mines_skipped_unbound"], "files_restored": files_restored,
    }


def _write_bytes(path, content):
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    temporary.write_bytes(content)
    os.replace(temporary, path)
