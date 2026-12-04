import json
import logging
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy.orm import load_only

from applications.models.inference_job import InferenceJob
from applications.models.project import Project, ProjectMineBinding
from applications.models.project_spatial import ProjectSpatialResource
from applications.project_hub.classification_stats import (
    DEFAULT_COVERAGE_WARN_RATIO,
    _overlap_path,
    _revision_stats_path,
    effective_result_refs_by_project,
    load_revision_stats_by_ref,
    overlap_cache_endpoints,
)
from applications.project_hub.index_series import INDEX_TYPES, ORIGIN_COMPUTED, missing_entry, read_mine_payload
from applications.project_hub.spatial_service import resolve_mine_name, sanitize_public_geojson_value
from applications.project_hub.spatial_state import serialize_project_spatial_state
from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path
from applications.common.utils.utc_time import to_utc_z


logger = logging.getLogger(__name__)

# 瓦片目录按 zoom/x/y 分层，正常树很小；探针挂概览热路径，"目录在但 PNG
# 全缺"时无界 rglob 会遍历整棵目录树——限额内未找到即判瓦片缺失
LOGGER = logging.getLogger(__name__)

_TILE_SCAN_MAX_ENTRIES = 2000

# stats 为纯读聚合（565 矿实测 8s，确定性优化后约 2s）。模块级短 TTL 缓存
# 让看板反复打开毫秒返回；跨进程失效不可行（gunicorn 多 worker + 推理
# worker 独立进程），故只做 TTL：矿山导入/推理发布后至多 _TTL 秒内看板
# 可能滞后，属可接受的有界陈旧（不做写失效钩子，避免跨进程假失效）
_STATS_CACHE_TTL_SECONDS = 120
_STATS_CACHE = {}


def invalidate_project_stats_cache(project_id=None):
    if project_id is None:
        _STATS_CACHE.clear()
    else:
        _STATS_CACHE.pop(project_id, None)


def _scan_tile_dir_for_png(tile_dir, max_entries=_TILE_SCAN_MAX_ENTRIES):
    scanned = 0
    for _root, dirs, files in os.walk(tile_dir):
        scanned += len(dirs) + len(files)
        if any(name.lower().endswith(".png") for name in files):
            return True
        if scanned > max_entries:
            break
    return False


def _project(project_id):
    project = Project.query.filter_by(id=project_id, deleted_at=None).first()
    if project is None:
        raise ValueError(f"项目不存在: {project_id}")
    return project


def _active_resource(project_id, resource_type):
    return (
        ProjectSpatialResource.query.filter_by(
            project_id=project_id,
            resource_type=resource_type,
            status="active",
        )
        .order_by(ProjectSpatialResource.version.desc())
        .first()
    )


def _has_available_basemap_tiles(resource):
    if resource is None or not resource.tile_path:
        return False
    try:
        tile_dir = resolve_storage_path(get_storage_root(), resource.tile_path)
        if not tile_dir.is_dir() or not (tile_dir / ".active").is_file():
            return False
        return _scan_tile_dir_for_png(tile_dir)
    except (OSError, ValueError) as error:
        # 瞬时 IO 故障（挂载抖动）与瓦片真实丢失都判"不可用"，但必须留
        # 日志区分二者：前者通常自愈，按后者排查会走重新切片的弯路
        logger.warning(
            "激活底图瓦片巡检异常（按瓦片缺失处理）: tile_path=%s error=%s",
            getattr(resource, "tile_path", None),
            error,
            exc_info=True,
        )
        return False


def has_active_basemap_tiles(project_id):
    """R3 数据级巡检入口：激活底图的磁盘瓦片是否可用（供 readiness 挂接）。

    存量瓦片可能被清理或丢失而切片任务记录仍为 succeeded（2026-11 验收
    项目 1 实例），记录级状态对此无感知；此探针按激活资源 tile_path 抽样
    校验 `.active` 标记与至少一张 PNG。
    """
    return _has_available_basemap_tiles(_active_resource(project_id, "basemap"))


def get_project_geojson_with_source(project_id):
    """项目 GeoJSON + 实际读取的矿山边界来源（F7，2026-11-14 验收返修，自 main 移植）。

    几何与来源在同一个资源解析中返回并冻结：导出流程在"构建几何"与
    "写 manifest"之间会提交中间事务（pending 记录），期间矿山边界可能被
    并发换版——manifest 必须标注实际构成几何的那一版，不得事后重读
    "当前激活"资源（否则出现几何 A / manifest B）。"""
    _project(project_id)
    resource = _active_resource(project_id, "mine_vector")
    if resource is None or not resource.normalized_path:
        raise ValueError("暂无项目数据：未配置矿山资源")
    path = resolve_storage_path(get_storage_root(), resource.normalized_path)
    if not path.is_file():
        raise ValueError("暂无项目数据：矿山资源文件不存在")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("项目矿山数据无法读取") from exc
    if payload.get("type") != "FeatureCollection" or not isinstance(payload.get("features"), list):
        raise ValueError("项目矿山数据格式错误")
    source = {"resource_id": resource.id, "version": resource.version}
    payload = sanitize_public_geojson_value(payload)
    _attach_mine_names(project_id, payload)
    return payload, source


def _feature_fid(properties):
    try:
        return int(properties.get("FID_1", properties.get("FID", properties.get("id"))))
    except (TypeError, ValueError):
        return None


def _attach_mine_names(project_id, payload):
    """给每个矿山要素补上 mine_name：登记时的名称快照优先，其次按属性里的名称字段解析。

    界面、搜索、趋势表、导出都从 mine_name 取名。UI 导入的矿山文件 Name 列为空时，
    快照与 mine_name 都是空的，全项目的矿山只剩「矿山 424」这样的编号——这里在
    读出矿山要素时统一补齐，存量项目不必重新导入。"""
    snapshots = {
        fid: name
        for fid, name in ProjectMineBinding.query.filter_by(project_id=project_id)
        .with_entities(ProjectMineBinding.mine_fid, ProjectMineBinding.mine_name_snapshot)
        .all()
        if name
    }
    for feature in payload.get("features") or []:
        properties = feature.get("properties")
        if not isinstance(properties, dict):
            continue
        name = resolve_mine_name(properties, snapshots.get(_feature_fid(properties)))
        if name:
            properties["mine_name"] = name


def unresolved_mine_names(project_id, fids):
    """给名称快照为空的矿山补名称（{mine_fid: 名称}）：从矿山要素属性里解析。"""
    wanted = set(fids)
    if not wanted:
        return {}
    try:
        features = get_project_geojson(project_id).get("features") or []
    except ValueError:
        return {}
    names = {}
    for feature in features:
        properties = feature.get("properties") or {}
        if _feature_fid(properties) in wanted:
            name = resolve_mine_name(properties)
            if name:
                names[_feature_fid(properties)] = name
    return names


def get_project_geojson(project_id):
    return get_project_geojson_with_source(project_id)[0]


def get_project_map_manifest(project_id):
    project = _project(project_id)
    state = serialize_project_spatial_state(project)
    mines = _active_resource(project_id, "mine_vector")
    basemap = _active_resource(project_id, "basemap")
    tile_url = None
    api_tile_url = None
    if _has_available_basemap_tiles(basemap):
        tile_url = f"/tiles/projects/{project_id}/{basemap.id}/{{z}}/{{x}}/{{y}}.png"
        api_tile_url = f"/api/projects/{project_id}/map-resources/{basemap.id}/tiles/{{z}}/{{x}}/{{y}}.png"
    return {
        "project_id": project_id,
        **state,
        "bounds": json.loads((basemap or mines).bounds_json or "null") if (basemap or mines) else None,
        "mine_resource_id": mines.id if mines else None,
        "basemap_resource_id": basemap.id if basemap else None,
        # 当前激活底图的来源文件名与版本：矿山地图角标展示"这个项目的底图是哪张"，
        # 多项目激活了同一张导入影像时不再误会是底图没跟项目切换（2026-12-03 使用人反馈）
        "basemap_name": Path(basemap.source_path).name if basemap else None,
        "basemap_version": basemap.version if basemap else None,
        "tile_url": tile_url,
        "api_tile_url": api_tile_url,
        "min_zoom": basemap.min_zoom if basemap else None,
        "max_zoom": basemap.max_zoom if basemap else None,
        "tile_scheme": "xyz" if basemap else None,
    }


def _aggregate_project_indices(project_id, fids):
    """项目级光谱指数聚合：逐矿 indices 产物求均值/趋势分布（M5 后数据完善）。

    数据源是 outputs/indices/<fid>.json（来自 NDVI/NDBI 等 xlsx 的逐矿序列）；
    unavailable 的矿山按"缺失"计数，不进均值。返回 ndviStats 与趋势分布。
    """
    summary_years = {}
    summary_labels = {}
    means = []
    trend_counter = {
        "upward": 0, "downward": 0, "stable": 0, "insufficient_data": 0, "no_data": 0,
    }
    available = 0
    # 逐 fid 走 _read_project_output 会每文件重查项目行（565 次 DB 查询）+
    # 整路径 resolve（bind mount 上 lstat 慢，实测 8s 中 5s+ 花在此）：
    # 归属校验与目录解析各做一次，文件级只 stat+read
    _project(project_id)
    try:
        indices_dir = resolve_storage_path(
            get_storage_root(), Path("projects") / str(project_id) / "outputs" / "indices"
        )
    except ValueError:
        indices_dir = None
    for fid in fids:
        try:
            fid_value = int(fid)
        except (TypeError, ValueError):
            continue
        # 读出口径见 index_series：点带来源（历史导入 / 系统计算）与统计周期
        payload = read_mine_payload(project_id, fid_value) if indices_dir is not None else None
        payload = payload or {}
        ndvi = payload.get("ndvi") or {}
        if not ndvi.get("available"):
            trend_counter["no_data"] += 1
            continue
        valid_points = []
        by_year = {}
        by_year_label = {}
        for point in ndvi.get("data") or []:
            try:
                year = int(point.get("year"))
                value = float(point.get("value"))
            except (TypeError, ValueError):
                continue
            if not math.isfinite(value):
                continue
            # 历史导入的两年均值按起始年归桶；同一年又有系统计算值时用系统计算值，不重复计一期
            if year not in by_year or point.get("origin") == ORIGIN_COMPUTED:
                by_year[year] = value
                by_year_label[year] = str(point.get("label") or year)
        valid_points = sorted(by_year.items())
        if not valid_points:
            trend_counter["no_data"] += 1
            continue
        available += 1
        try:
            stored_mean = float(ndvi.get("mean"))
        except (TypeError, ValueError):
            stored_mean = math.nan
        means.append(
            stored_mean if math.isfinite(stored_mean)
            else sum(value for _year, value in valid_points) / len(valid_points)
        )
        mk = str(ndvi.get("mk_trend") or "no_data")
        if len({year for year, _value in valid_points}) < 2:
            # 旧产物单期时 mk_trend 可能写成 stable，按实际期数归类
            mk = "insufficient_data"
        if mk in trend_counter:
            trend_counter[mk] += 1
        for year, value in valid_points:
            summary_years.setdefault(year, []).append(value)
            # 一期的标注（"2017–2018" 两年均值 / "2024" 单年），同一期各矿山的标注一致，取先遇到的
            summary_labels.setdefault(year, by_year_label[year])

    yearly = [
        {
            "year": year,
            "label": summary_labels[year],
            "mean": round(sum(values) / len(values), 4),
            "sample_count": len(values),
        }
        for year, values in sorted(summary_years.items(), key=lambda item: item[0])
    ]
    # 缺失 ≠ 0：无数据时均值/趋势为 None；单期只给均值；多期按年份先后取首末差
    overall_mean = round(sum(means) / len(means), 4) if means else None
    if len(yearly) >= 2:
        trend = round(yearly[-1]["mean"] - yearly[0]["mean"], 4)
        status = "ok"
    else:
        trend = None
        status = "single_period" if yearly else "no_data"
    return {
        "ndviStats": {
            "mean": overall_mean,
            "trend": trend,
            "status": status,
            "trend_years": [yearly[0]["year"], yearly[-1]["year"]] if len(yearly) >= 2 else [],
            # 首末两期的周期标注：历史导入的两年均值写成 "2017–2018"，不只是起始年
            "trend_periods": [yearly[0]["label"], yearly[-1]["label"]] if len(yearly) >= 2 else [],
            "available_mine_count": available,
            "mk_trend_counter": trend_counter,
            "yearly": yearly,
        },
    }


_UNKNOWN_LAND_PATTERN = re.compile(r"未知|未标注|暂无")
_LAND_SEPARATOR_PATTERN = re.compile(r"[,，、;；/]+|\s+")


def aggregate_land_type_list(items):
    """修复方式看板的地类归类聚合（原 BFF dashboardStats 塑形层下沉）：
    组合串（如"林地,草地"）拆分后逐一计数（同组合去重），未知/未标注/暂无
    合并进"未知"桶，按数值降序、名称升序，"未知"垫底。"""
    class_counts = {}
    unknown_count = 0
    for item in items or []:
        try:
            value = float(item.get("value"))
        except (TypeError, ValueError):
            continue
        if value <= 0:
            continue
        name = str(item.get("name") or "").strip()
        if not name or _UNKNOWN_LAND_PATTERN.search(name):
            unknown_count += value
            continue
        classes = [part.strip() for part in _LAND_SEPARATOR_PATTERN.split(name) if part.strip()]
        if not classes:
            unknown_count += value
            continue
        for land_class in dict.fromkeys(classes):  # 同组合去重（如"林地,林地"）
            class_counts[land_class] = class_counts.get(land_class, 0) + value
    def _plain(value):
        # 计数为整数时输出 int，保持与历史 BFF 口径一致的 JSON 形状（5 而非 5.0）
        return int(value) if float(value).is_integer() else value

    rows = [{"name": key, "value": _plain(value)} for key, value in class_counts.items()]
    rows.sort(key=lambda row: (-row["value"], row["name"]))
    if unknown_count > 0:
        rows.append({"name": "未知", "value": _plain(unknown_count)})
    return rows


def get_project_stats(project_id):
    now = time.monotonic()
    cached = _STATS_CACHE.get(project_id)
    if cached is not None and now < cached[0]:
        return cached[1]
    geojson = get_project_geojson(project_id)
    features = geojson["features"]
    project = _project(project_id)
    binding_by_fid = {row.mine_fid: row for row in project.mines}
    total_area = 0.0
    small_mines = 0
    medium_mines = 0
    large_mines = 0
    treated = 0
    untreated = 0
    mining_methods = {}
    restoration_methods = {}
    land_types = {}
    for feature in features:
        properties = feature.get("properties") or {}
        fid = properties.get("FID_1", properties.get("FID", properties.get("OBJECTID", properties.get("id"))))
        try:
            binding = binding_by_fid.get(int(fid))
        except (TypeError, ValueError):
            binding = None
        # 面积取值优先级：矢量属性 area/TBTYMJ_1/TBTYMJ（官方图斑面积别名，m²，
        # 与 spatial_service 字段别名表口径一致）优先；
        # binding.area_snapshot 是导入映射的原始值，量纲随源数据（历史项目曾误映射
        # 到 SHAPE_Area 平方度），仅作无属性时的兜底，避免污染 m² 口径汇总。
        # 候选逐个尝试解析：真值非数字（如 "待定"）时回落下一来源，而非整矿丢面积。
        area_candidates = (
            properties.get("area"),
            properties.get("TBTYMJ_1"),
            properties.get("TBTYMJ"),
            binding.area_snapshot if binding else None,
        )
        numeric_area = None
        for candidate in area_candidates:
            if candidate in (None, ""):
                continue
            try:
                numeric_area = float(candidate)
                break
            except (TypeError, ValueError):
                continue
        if numeric_area is not None:
            total_area += numeric_area
            if numeric_area < 1_000_000:
                small_mines += 1
            elif numeric_area <= 2_000_000:
                medium_mines += 1
            else:
                large_mines += 1
        status = str((binding.status_snapshot if binding else None) or properties.get("HFZLQK") or properties.get("status") or "")
        if any(word in status for word in ("已", "治理", "恢复", "复垦")) and "未" not in status:
            treated += 1
        else:
            untreated += 1
        method = str(properties.get("KCFS") or "未知").strip()
        mining_methods[method] = mining_methods.get(method, 0) + 1
        restoration = str(properties.get("NXFFS") or "未知").strip()
        restoration_methods[restoration] = restoration_methods.get(restoration, 0) + 1
        land = str(properties.get("NXFFX") or "未知").strip()
        land_types[land] = land_types.get(land, 0) + 1
    stats = {
        "mineTotal": len(features),
        "mineAreaTotal": total_area,
        "treatedCount": treated,
        "untreatedCount": untreated,
        "areaStats": {"small": small_mines, "medium": medium_mines, "large": large_mines},
        "miningMethodList": [{"name": key, "value": value} for key, value in mining_methods.items()],
        "restorationMethodList": [{"name": key, "count": value} for key, value in restoration_methods.items()],
        "landTypeList": aggregate_land_type_list(
            [{"name": key, "value": value} for key, value in land_types.items()]
        ),
        "closingYearList": [],
        **_aggregate_project_indices(project_id, binding_by_fid.keys()),
        "changeAreaStats": {
            "total_changed_km2": 0,
            "valid_mine_count": 0,
            "missing_mine_count": len(features),
            "coverage_ratio": 0,
        },
        "mineChangeAreaList": [],
    }
    _STATS_CACHE[project_id] = (now + _STATS_CACHE_TTL_SECONDS, stats)
    return stats


def search_project_mines(project_id, query):
    text = str(query or "").strip().casefold()
    if not text:
        raise ValueError("缺少搜索条件 q")
    for feature in get_project_geojson(project_id)["features"]:
        properties = feature.get("properties") or {}
        fid = properties.get("FID_1", properties.get("FID", properties.get("OBJECTID", properties.get("id", ""))))
        name = properties.get("mine_name") or properties.get("name") or ""
        if str(fid).casefold() == text or text in str(name).casefold():
            return feature
    raise ValueError("项目中未找到该矿山")


def _read_project_output(project_id, category, filename):
    _project(project_id)
    relative = Path("projects") / str(project_id) / "outputs" / category / filename
    path = resolve_storage_path(get_storage_root(), relative)
    if not path.is_file():
        return {"available": False, "message": "暂无项目数据"}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("项目输出数据无法读取") from exc


def get_project_mine_indices(project_id, fid):
    try:
        fid_value = int(fid)
    except (TypeError, ValueError) as exc:
        raise ValueError("FID 必须是整数") from exc
    project = _project(project_id)
    if not any(binding.mine_fid == fid_value for binding in project.mines):
        raise ValueError("矿山不属于当前项目")
    # 读出口径统一走 index_series（补齐旧文件缺的来源与周期字段）。
    # 文件还没生成：四种指数都给「暂无真实数据」的说明，而不是一句泛泛的"暂无项目数据"（2026-12-02）
    path = resolve_storage_path(get_storage_root(), Path("projects") / str(project_id) / "outputs" / "indices" / f"{fid_value}.json")
    if not path.is_file():
        return {"fid": fid_value, **{key: missing_entry(key) for key in INDEX_TYPES}}
    payload = read_mine_payload(project_id, fid_value)
    if payload is None:
        raise ValueError("项目输出数据无法读取")
    return payload


def _normalize_index_entry(entry):
    """历史产物（xlsx 迁移、旧推理）单期时写 trend=0/stable、无数据时写 mean=0，
    读出时按实际有效期数纠正，避免把缺失显示成真实零值。"""
    valid_years = set()
    for point in entry.get("data") or []:
        try:
            value = float(point.get("value"))
            year = int(point.get("year"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            valid_years.add(year)
    if not valid_years:
        return {**entry, "mean": None, "trend": None, "mk_trend": "no_data", "available": False}
    if len(valid_years) < 2:
        return {**entry, "trend": None, "mk_trend": "insufficient_data"}
    return entry


def get_project_trend_report(project_id, fid, class_name="bareground", direction="all"):
    if fid in (None, ""):
        return _build_trend_report_summary(
            project_id,
            class_name=str(class_name or "bareground"),
            direction=str(direction or "all"),
        )
    try:
        fid_value = int(fid)
    except (TypeError, ValueError) as exc:
        raise ValueError("FID 必须是整数") from exc
    project = _project(project_id)
    if not any(binding.mine_fid == fid_value for binding in project.mines):
        raise ValueError("矿山不属于当前项目")
    return _read_project_output(project_id, "trend_reports", f"{fid_value}.json")


    return _read_project_output(project_id, "trend_reports", f"{fid_value}.json")


def _build_trend_report_summary(project_id, class_name, direction):
    """趋势报告汇总（现场聚合）：每座矿山取首末两期的地类占比与变化。

    占比来源（2026-12-02 起）：有矢量成果的年份（修订或自动版本）用该版本自己的派生
    统计；只有推理占比文件、没有矢量统计时才退回 outputs/inference/<fid>/
    class_ratio_percent.json。那份占比由掩膜 PNG 算出，把瓦片补边上的预测也算了进去，
    与矢量成果对不上（生产 659 个矿-年里 405 个相差超过 5 个百分点）。
    历史死结：trend_reports/ 目录无任何生成方，接口长期恒不可用——
    2026-10-27 改为现场聚合后激活；若该目录存在 legacy 文件仍优先。"""
    legacy = _read_project_output(project_id, "trend_reports", "summary.json")
    if legacy.get("available") is not False:
        return legacy

    project = _project(project_id)
    fid_count = len(project.mines)
    binding_by_fid = {row.mine_fid: row for row in project.mines}

    mine_meta = {}
    try:
        geojson_features = get_project_geojson(project_id).get("features") or []
    except ValueError:
        geojson_features = []
    for feature in geojson_features:
        properties = feature.get("properties") or {}
        try:
            fid = int(properties.get("FID_1", properties.get("FID", properties.get("id"))))
        except (TypeError, ValueError):
            continue
        area = None
        for key in ("area", "TBTYMJ_1", "TBTYMJ"):
            try:
                area = float(properties.get(key))
                break
            except (TypeError, ValueError):
                continue
        binding = binding_by_fid.get(fid)
        if area is None and binding is not None and binding.area_snapshot:
            try:
                # 快照官方口径为 m²；历史脏数据曾为度²平方量级（<1e-3），
                # 与 stats 相同只信 >1e-3 的快照
                snapshot = float(binding.area_snapshot)
                if snapshot > 1e-3:
                    area = snapshot
            except (TypeError, ValueError):
                area = None
        mine_meta[fid] = {
            "name": str(properties.get("mine_name") or properties.get("Name") or f"FID {fid}"),
            "area_m2": area,
        }

    storage_root = get_storage_root()
    try:
        output_root = resolve_storage_path(storage_root, Path("projects") / str(project_id) / "outputs")
    except ValueError:
        output_root = None

    rows = []
    ready = 0
    incomparable = 0
    comparability_unknown = 0
    available_classes = set()
    counts = {"upward": 0, "downward": 0, "stable": 0}
    selected_direction = {"up": "upward", "down": "downward"}.get(direction, direction)
    coverage_warn_ratio = _coverage_warn_ratio()
    # 各矿山"同年有效成果"引用：一次轻量查询（五列），逐矿山判断端点年份是否修订过
    refs_by_fid = effective_result_refs_by_project(project_id)
    # 可比性看矩阵里的共同有效范围，所以每座矿山都读它的矩阵文件（并发读小文件；没有的矿读不到就是 None）。
    # 不能只按库里的成果行来定：只有推理占比文件、没有成果行的老数据也要能判
    matrix_paths = (
        {binding.mine_fid: output_root / "change_matrix" / f"{binding.mine_fid}.json" for binding in project.mines}
        if output_root is not None else {}
    )
    matrix_coverage = _read_matrix_coverage(matrix_paths)
    # 未修订年份的占比与解译范围都在自动版本（版本 0）的派生统计里：发布时写、历史数据由补算脚本写。
    # 与矩阵文件同样并发预读，汇总里不逐矿串行读盘
    baseline_stats = {
        int(result_id): payload
        for (result_id, _revision), payload in zip(
            ((result_id, revision) for by_year in refs_by_fid.values() for result_id, revision in by_year.values()
             if int(revision or 0) == 0),
            _read_json_files([
                _revision_stats_path(project_id, result_id, 0)
                for by_year in refs_by_fid.values() for result_id, revision in by_year.values()
                if int(revision or 0) == 0
            ]),
        )
        if payload is not None
    }
    # 旧版矩阵（2026-11-28 之前推理、没有覆盖统计）的矿山：两期空间交集取按矿山缓存的精确值
    overlap_paths = {
        binding.mine_fid: _overlap_path(project_id, binding.mine_fid) for binding in project.mines
    } if output_root is not None else {}
    overlap_items = list(overlap_paths.items())
    overlap_cache = {
        fid: payload
        for (fid, _path), payload in zip(overlap_items, _read_json_files([path for _fid, path in overlap_items]))
        if payload is not None
    }
    for binding in project.mines:
        fid = binding.mine_fid
        doc = None
        if output_root is not None:
            try:
                doc = json.loads(
                    (output_root / "inference" / str(fid) / "class_ratio_percent.json").read_text(
                        encoding="utf-8"
                    )
                )
            except (OSError, json.JSONDecodeError, ValueError):
                doc = None
        if not doc or len(doc.get("years") or []) < 2:
            continue
        years = [int(value) for value in doc["years"]]
        start_year, end_year = years[0], years[-1]
        meta = mine_meta.get(fid) or {"name": f"FID {fid}", "area_m2": None}
        mine_area_m2 = meta.get("area_m2")

        def estimated_area_km2(percent):
            # 只有掩膜占比的年份：面积估计 = 占比 × 矿山面积；矿界面积缺失时不出面积
            if not mine_area_m2 or percent is None:
                return None
            return mine_area_m2 * percent / 100.0 / 1e6

        # 逐端点取值（2026-11-24 审计，面积分母口径）。此前一律"占比序列 × 整矿面积"：
        # 审校占比的分母是"已绘图斑面积"，图斑不铺满矿界时会把整矿算成某个地类
        # （删到只剩一个小水体面 → 整矿皆水）。
        # - 有矢量统计的年份（修订或自动版本）：该版本自己的占比 + 图斑绝对面积；
        # - 只有掩膜占比的年份（矢量化失败、库里没有成果行）：占比 × 矿山面积。
        # 第三个元素是该端点的版本统计（没有矢量统计时为 None），用来给出解译范围
        endpoints = []
        mine_refs = refs_by_fid.get(fid) or {}
        for year in (start_year, end_year):
            ref = mine_refs.get(year)
            index = years.index(year)
            auto_stats = baseline_stats.get(int(ref[0])) if ref else None
            if ref is not None and int(ref[1] or 0) > 0:
                stats = load_revision_stats_by_ref(project_id, ref)
                if stats is None:
                    # 汇总期间这条成果被删/被替换：本次跳过该矿山，下一次汇总自然恢复
                    break
                endpoints.append((
                    float((stats.get("percent") or {}).get(class_name, 0.0)),
                    float((stats.get("area_m2") or {}).get(class_name, 0.0)) / 1e6,
                    stats,
                ))
                continue
            if auto_stats is not None:
                # 自动版本（未修订）的矢量统计：与修订年份同一种算法。掩膜占比把补边上的预测
                # 也算进了分母，只在没有矢量统计时才退回它
                endpoints.append((
                    float((auto_stats.get("percent") or {}).get(class_name, 0.0)),
                    float((auto_stats.get("area_m2") or {}).get(class_name, 0.0)) / 1e6,
                    auto_stats,
                ))
                continue
            totals = doc.get("totals")
            if totals is not None and (index >= len(totals) or not totals[index]):
                break
            raw_series = (doc.get("series_percent") or {}).get(class_name) or []
            try:
                percent = float(raw_series[index])
            except (IndexError, ValueError, TypeError):
                break
            if not math.isfinite(percent) or not 0 <= percent <= 100:
                break
            # 只有掩膜占比、没有矢量统计：解译范围留空
            endpoints.append((percent, estimated_area_km2(percent), None))
        available_classes.update(doc.get("class_names") or [])
        if len(endpoints) < 2:
            continue
        ready += 1
        start_percent, start_area, start_stats = endpoints[0]
        end_percent, end_area, end_stats = endpoints[1]
        # 解译范围：某一期影像只盖住矿区一角时，两期占比各自描述的是不同范围的
        # 地物，升降没有意义——把两端盖住矿区的比例给出来，让表里看得见
        coverage = matrix_coverage.get(fid) or {}
        start_coverage = _endpoint_coverage_ratio(start_year, start_stats, coverage)
        end_coverage = _endpoint_coverage_ratio(end_year, end_stats, coverage)
        # 可比性只看两期解译范围的空间交集（共同有效范围）占矿区的比例。两期各自盖住了
        # 九成但不是同一片，交集照样可能很小——所以不能用两期覆盖率里较小的那个代替。
        # 交集先取矩阵的覆盖统计；旧版矩阵没有时取按矿山缓存的精确值（端点须与当前两期一致）；
        # 都没有就不判，不猜。提醒值总有（未配置用默认 0.8）
        common_ratio = _finite_or_none(coverage.get("common_valid_ratio"))
        common_area = coverage.get("common_valid_area_m2")
        endpoints_now = {
            year: (int(ref[0]), int(ref[1] or 0))
            for year, ref in mine_refs.items() if year in (start_year, end_year)
        }
        if common_ratio is None and len(endpoints_now) == 2 and fid in overlap_cache:
            cached = overlap_cache[fid]
            if cached.get("endpoints") == overlap_cache_endpoints(endpoints_now) and isinstance(
                cached.get("common_valid_ratio"), (int, float)
            ) and 0 <= cached["common_valid_ratio"] <= 1:
                common_ratio = float(cached["common_valid_ratio"])
                common_area = round(common_ratio * float(cached.get("mine_area_m2") or 0.0), 1)
        if common_ratio is None:
            comparable = None
        else:
            comparable = common_ratio >= coverage_warn_ratio
        delta_percent = end_percent - start_percent
        if delta_percent > 0.5:
            trend = "upward"
        elif delta_percent < -0.5:
            trend = "downward"
        else:
            trend = "stable"
        # 升降只统计可比矿山：解译范围不重叠（或重叠不足）的两期，占比之差没有含义
        if comparable is None:
            comparability_unknown += 1
        elif not comparable:
            incomparable += 1
        else:
            counts[trend] += 1
        # 按方向筛选时只留可比矿山（不可比的矿山没有升降可言）；「全部」里保留它们并标出来
        if selected_direction in counts and (comparable is not True or trend != selected_direction):
            continue
        rows.append(
            {
                "fid": fid,
                "mine_name": meta["name"],
                "mine_area_m2": mine_area_m2,
                "start_year": start_year,
                "end_year": end_year,
                "start_percent": round(start_percent, 4),
                "end_percent": round(end_percent, 4),
                "delta_percent": round(delta_percent, 4),
                "start_area_km2": round(start_area, 6) if start_area is not None else None,
                "end_area_km2": round(end_area, 6) if end_area is not None else None,
                "delta_area_km2": (
                    round(end_area - start_area, 6)
                    if start_area is not None and end_area is not None
                    else None
                ),
                "start_coverage_ratio": start_coverage,
                "end_coverage_ratio": end_coverage,
                # 两期解译范围的空间交集（共同有效范围）占矿区的比例与面积；算不出来为 None
                "common_valid_ratio": common_ratio,
                "common_valid_area_m2": common_area,
                # True 可比 / False 不可比（交集占矿区低于提醒值）/ None 无从判断
                "comparable": comparable,
                "trend": trend,
            }
        )

    # 可比矿山按占比变化降序排在前面；不可比与无从判断的排在后面
    rows.sort(key=lambda row: (row["comparable"] is not True, -row["delta_percent"]))
    comparable_count = sum(counts.values())
    return {
        "available": ready > 0,
        "message": None if ready > 0 else "暂无首末两期均有有效分类占比的矿山，无法统计该地类趋势",
        "mine_total": fid_count,
        "coverage": {
            "matrix_ready_count": ready,
            "matrix_missing_count": fid_count - ready,
            "comparable_count": comparable_count,
            "incomparable_count": incomparable,
            "comparability_unknown_count": comparability_unknown,
        },
        "coverage_warn_ratio": coverage_warn_ratio,
        "class_trends": {
            # 只含可比矿山；不可比矿山单独计数（coverage.incomparable_count）
            "selected_class": {f"{trend}_count": count for trend, count in counts.items()}
        },
        "available_classes": sorted(available_classes),
        "filters": {"class_name": class_name, "direction": direction},
        "tables": {"selected_class_rows": rows},
    }


def _read_json_files(paths):
    """并发读取一组小 JSON 文件，返回与 paths 等长的列表（读不到或不是对象的位置为 None）。

    每个文件只有一两 KB，但生产后端跑在 Docker Desktop 的宿主目录挂载上，串行打开一个
    约 11 毫秒，565 座矿要 6 秒；读文件不占 GIL，放进线程池并发即可。
    """
    if not paths:
        return []

    def load(path):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    with ThreadPoolExecutor(max_workers=16) as pool:
        return list(pool.map(load, paths))


def _read_matrix_coverage(paths_by_fid):
    """各矿变化矩阵文件里的覆盖统计（{fid: coverage 或 None}）。"""
    items = list(paths_by_fid.items())
    return {
        fid: (payload.get("coverage") if isinstance((payload or {}).get("coverage"), dict) else None)
        for (fid, _path), payload in zip(items, _read_json_files([path for _fid, path in items]))
    }


def _finite_or_none(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _endpoint_coverage_ratio(year, stats, coverage):
    """趋势表端点年份的解译范围（图斑盖住矿区的比例）；给不出时为 None，不估算。

    优先取该版本自己的派生统计（精确叠加，保存/发布时算好），其次取该矿变化矩阵的
    覆盖统计里对应年份的数（与矿山详情「变化矩阵」页签同一个数）。
    """
    stored = (stats or {}).get("coverage")
    ratio = _finite_or_none(stored.get("interpreted_ratio")) if isinstance(stored, dict) else None
    if ratio is not None:
        return ratio
    coverage = coverage or {}
    for prefix in ("old", "new"):
        if coverage.get(f"{prefix}_year") == year:
            return _finite_or_none(coverage.get(f"{prefix}_valid_ratio"))
    return None


def get_project_change_matrix(project_id, fid):
    try:
        fid_value = int(fid)
    except (TypeError, ValueError) as exc:
        raise ValueError("FID 必须是整数") from exc
    project = _project(project_id)
    if not any(binding.mine_fid == fid_value for binding in project.mines):
        raise ValueError("矿山不属于当前项目")
    payload = _read_project_output(project_id, "change_matrix", f"{fid_value}.json")
    if payload.get("available") is False:
        return {
            "fid": fid_value,
            "headers": [],
            "matrix": [],
            "images": {"old": None, "new": None},
            "has_change_matrix": False,
            "data_source": "none",
            "message": "暂无项目数据",
        }
    if payload.get("has_change_matrix") and not payload.get("coverage"):
        # 2026-11-28 前的矩阵两期未做空间对齐（按行列下标逐像素比较），需重算
        payload["alignment"] = "legacy_unaligned"
    payload["coverage_warn_ratio"] = _coverage_warn_ratio()
    return payload


def _coverage_warn_ratio():
    """共同有效范围提醒值（0~1）：部署可用 CHANGE_MATRIX_COVERAGE_WARN_RATIO 覆盖，没配就用默认 0.8。

    2026-12-01 之前「未配置时不提醒」；现在它决定可比性，未配置如果不判定，趋势表的升降会
    整个项目变成「可比性未判定」——生产的后端容器实际就没有配置这个变量（发布目录是
11-25 的版本），所以不能再依赖环境变量。配置值不合法时同样回到默认值并记告警。"""
    raw = os.environ.get("CHANGE_MATRIX_COVERAGE_WARN_RATIO", "").strip()
    if not raw:
        return DEFAULT_COVERAGE_WARN_RATIO
    try:
        value = float(raw)
    except ValueError:
        LOGGER.warning("CHANGE_MATRIX_COVERAGE_WARN_RATIO 不是数字，按默认值 %s 处理: %r", DEFAULT_COVERAGE_WARN_RATIO, raw)
        return DEFAULT_COVERAGE_WARN_RATIO
    if not 0 < value <= 1:
        LOGGER.warning("CHANGE_MATRIX_COVERAGE_WARN_RATIO 超出 0~1，按默认值 %s 处理: %r", DEFAULT_COVERAGE_WARN_RATIO, raw)
        return DEFAULT_COVERAGE_WARN_RATIO
    return value


def _payload_dict(raw):
    try:
        payload = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _path_within(path, roots):
    """受控根包含性判断：任一根命中即放行（路径已 resolve，逐根 relative_to）。"""
    for root in roots:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _inference_dir(project_id, fid, filename=None):
    directory = resolve_storage_path(
        get_storage_root(),
        Path("projects") / str(project_id) / "outputs" / "inference" / str(fid),
    )
    return directory / filename if filename else directory


def list_project_original_imagery(project_id, fid, item_limit=50):
    """矿山维度列出地物分类推理所用的原始影像（溯源，2026-09-22）。

    数据源是 InferenceJob.request_payload_json——归一化后的 new_tif_path 指向
    项目 inputs 目录中的拷贝；按 (输入路径, 年份) 去重。路径只做服务端解析、
    存储根包含性检查与存在性标注，物理路径不出现在返回 DTO 里。
    """
    try:
        fid_value = int(fid)
    except (TypeError, ValueError) as exc:
        raise ValueError("FID 必须是整数") from exc
    project = _project(project_id)
    if not any(binding.mine_fid == fid_value for binding in project.mines):
        raise ValueError("矿山不属于当前项目")

    items = []
    seen = set()
    # 列表与下载同门槛：受控根并集 = 本项目 inputs 根 ∪ 全局 incoming/。
    # 2026-10-31 审查 P2：M5.2 项目推理通道直接引用 dataset 登记路径（登记在
    # incoming/ 的影像推理后 payload 指向 incoming），旧的单 inputs 根校验会把
    # 整个 job 过滤成空列表（矿山 11195 实证）；解译平台收编拷贝（inputs/
    # interpretation/）不受影响
    input_roots = [
        resolve_storage_path(get_storage_root(), Path("projects") / str(project.id) / "inputs"),
        resolve_storage_path(get_storage_root(), Path("incoming")),
    ]
    storage_root_for_keys = get_storage_root()
    jobs = (
        InferenceJob.query.filter_by(project_id=project.id)
        # 只取溯源所需 4 列：整行加载连带 result_json 等 MEDIUMTEXT 大字段
        # （同 assets.py 2026-11-22 修法），项目 10 实测 400 条 17.5s，
        # request_payload_json 本身才 0.2MB
        .options(
            load_only(
                InferenceJob.id,
                InferenceJob.status,
                InferenceJob.request_payload_json,
                InferenceJob.create_time,
            )
        )
        .order_by(InferenceJob.create_time.desc())
        .limit(400)
    )
    for job in jobs:
        payload = _payload_dict(job.request_payload_json)
        mine_fids = {str(entry) for entry in (payload.get("mine_fids") or [])}
        if str(fid_value) not in mine_fids:
            continue
        input_text = str(payload.get("new_tif_path") or payload.get("old_tif_path") or "")
        if not input_text:
            continue
        try:
            input_path = Path(input_text).expanduser().resolve()
        except (ValueError, OSError):
            continue
        if not _path_within(input_path, input_roots):
            continue
        year_text = str(payload.get("year") or "").strip()
        key = (str(input_path), year_text)
        if key in seen:
            continue
        seen.add(key)
        size_bytes = None
        file_exists = False
        try:
            # stat 与 is_file 之间的清理竞态不放大成整列表 404（审查 P3）
            if input_path.is_file():
                size_bytes = input_path.stat().st_size
                file_exists = True
        except OSError:
            size_bytes, file_exists = None, False
        year_value = int(year_text) if year_text.isdigit() and len(year_text) == 4 else None
        # 预览（2026-10-31 方案 a）：推理发布已生成 ROI 原图截图 {fid}+{year}_src.png，
        # 复用受控 outputs 静态路由（解译历史缩略图同源），tif 原件仍走下载
        preview_src = f"{fid_value}+{year_text}_src.png" if year_text else None
        preview_exists = bool(
            preview_src
            and _inference_dir(project.id, fid_value, preview_src).is_file()
        )
        # 高保真预览（2026-11-01 后续项③方案 b）：imagery preview 端点实时降采样
        # tif 原件；source 传相对 storage_key（受控根并集见 _resolve_source）
        storage_key = input_path.relative_to(storage_root_for_keys).as_posix()
        items.append({
            "job_id": job.id,
            "year": year_value,
            "filename": input_path.name,
            "storage_key": storage_key,
            "size_bytes": size_bytes,
            "file_exists": file_exists,
            "job_status": job.status,
            "created_at": to_utc_z(job.create_time),
            "has_preview": preview_exists,
            "preview_url": (
                f"/api/projects/{project.id}/outputs/inference/{fid_value}/{preview_src}"
                if preview_exists
                else None
            ),
        })
        if len(items) >= item_limit:
            break
    return {"fid": fid_value, "project_id": project.id, "items": items}


def resolve_project_original_imagery_download(project_id, job_id):
    """溯源下载：按任务记录解析输入影像，受控根并集 = 本项目 inputs ∪ incoming/。

    与列表同门槛（2026-10-31 审查 P2 教训：列表放行而下载 404 会造成可点不可达）；
    M5.2 项目推理引用登记在 incoming/ 的影像，单 inputs 根会误拒。"""
    project = _project(project_id)
    job = InferenceJob.query.filter_by(id=str(job_id or ""), project_id=project.id).first()
    if job is None:
        raise FileNotFoundError("推理任务不存在")
    payload = _payload_dict(job.request_payload_json)
    input_text = str(payload.get("new_tif_path") or payload.get("old_tif_path") or "")
    if not input_text:
        raise FileNotFoundError("任务未记录原始影像")
    input_roots = [
        resolve_storage_path(get_storage_root(), Path("projects") / str(project.id) / "inputs"),
        resolve_storage_path(get_storage_root(), Path("incoming")),
    ]
    path = Path(input_text).expanduser().resolve()
    if not _path_within(path, input_roots):
        raise FileNotFoundError("原始影像不在受控输入目录中") from None
    if not path.is_file():
        raise FileNotFoundError("原始影像文件不存在")
    return path
