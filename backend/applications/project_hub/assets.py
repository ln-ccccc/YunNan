import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timezone
from pathlib import Path

from sqlalchemy.orm import load_only

from applications.models.classification_result import (
    ClassificationResult,
    ClassificationRevision,
)
from applications.models.project import (
    ProjectBackupRecord,
    ProjectDataset,
    ProjectExportRecord,
)
from applications.models.project_spatial import ProjectSpatialResource
from applications.project_hub.classification_stats import select_effective_result_refs
from applications.project_hub.spatial_storage import (
    SUPPORTED_INCOMING_RASTER_FORMATS,
    get_storage_root,
    resolve_storage_path,
)

VALID_ASSET_TYPES = (
    "mine_boundary",
    "basemap",
    "imagery",
    "index_source",
    "inference_result",
    "vector_revision",
    "report",
    "export",
    "backup_snapshot",
)
VALID_ASSET_STATUSES = (
    "registered",
    "processing",
    "ready",
    "failed",
    "superseded",
)
SPATIAL_STATUS_MAP = {
    "pending": "registered",
    "processing": "processing",
    "active": "ready",
    "failed": "failed",
    "retained": "superseded",
}

_ASSET_TYPE_ORDER = {asset_type: index for index, asset_type in enumerate(VALID_ASSET_TYPES)}
_DOWNLOADABLE_TYPES = {"export", "report"}
_PREVIEWABLE_TYPES = {
    "mine_boundary",
    "basemap",
    "imagery",
    "inference_result",
    "vector_revision",
    "report",
    "backup_snapshot",
}


class ProjectAssetFilterError(ValueError):
    pass


def _timestamp(value):
    if value is None:
        return None
    if hasattr(value, "tzinfo"):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat().replace("+00:00", "Z")
    return str(value)


def _public_format(value, fallback="unknown"):
    text = str(value or "").strip().lower().lstrip(".")
    if not text or "/" in text or "\\" in text:
        return fallback
    return text


def _asset_time_label(value):
    """资产名里的时间（服务器本地时间，与列表里其他时间同一口径）；没有时间就不带。"""
    if not value:
        return ""
    try:
        return " · " + value.strftime("%Y-%m-%d %H:%M")
    except (AttributeError, TypeError, ValueError):
        return ""


def _public_name(value, fallback):
    text = str(value or "").strip()
    if not text or "/" in text.replace("\\", "/"):
        return fallback
    return text


def _public_crs(value):
    text = str(value or "").strip()
    if not text or "/" in text.replace("\\", "/"):
        return None
    return text


def _spatial_metadata(resource):
    try:
        bbox = json.loads(resource.bounds_json or "null")
    except (TypeError, ValueError, json.JSONDecodeError):
        bbox = None
    if (
        not isinstance(bbox, list)
        or len(bbox) != 4
        or any(
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(value)
            for value in bbox
        )
        or bbox[0] > bbox[2]
        or bbox[1] > bbox[3]
    ):
        bbox = None
    return {"crs": _public_crs(resource.crs), "bbox": bbox}


def _valid_year(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        year = value
    elif isinstance(value, str) and value.strip().isdigit():
        year = int(value.strip())
    else:
        return None
    return year if 1 <= year <= 9999 else None


def _temporal_metadata(year_start, year_end):
    start_year = _valid_year(year_start)
    end_year = _valid_year(year_end)
    if start_year is None and end_year is None:
        return None
    if start_year is None:
        start_year = end_year
    if end_year is None:
        end_year = start_year
    if start_year > end_year:
        return None
    return {
        "start": f"{start_year:04d}-01-01",
        "end": f"{end_year:04d}-12-31",
    }


def _capabilities(asset_type, asset_status):
    preview = asset_type in _PREVIEWABLE_TYPES and (
        asset_status == "ready"
        or (asset_type == "basemap" and asset_status == "superseded")
    )
    return {
        "preview": preview,
        "download": asset_status == "ready" and asset_type in _DOWNLOADABLE_TYPES,
        "activate": asset_status == "ready" and asset_type == "basemap",
        "retry": asset_status == "failed",
    }


def _safe_error_message(value, fallback):
    text = str(value or "").strip()
    normalized = text.replace("\\", "/")
    if not text or "/" in normalized or get_storage_root().as_posix() in normalized:
        return fallback
    return text


def _error(asset_status, code, message):
    if asset_status == "failed":
        return {
            "code": code or "ASSET_FAILED",
            "message": _safe_error_message(message, "资产处理失败"),
        }
    return {"code": None, "message": None}


def _asset(
    *,
    asset_id,
    source_type,
    source_id,
    asset_type,
    name,
    asset_format,
    asset_status,
    version,
    created_at,
    updated_at,
    spatial=None,
    temporal=None,
    provenance_source,
    parent_asset_ids=None,
    error_code=None,
    error_message=None,
    raw_status=None,
):
    provenance = {
        "source": provenance_source,
        "parent_asset_ids": parent_asset_ids or [],
    }
    if raw_status is not None:
        provenance["raw_status"] = raw_status
    return {
        "id": asset_id,
        "source_type": source_type,
        "source_id": int(source_id),
        "asset_type": asset_type,
        "name": name,
        "format": asset_format,
        "status": asset_status,
        "version": int(version or 1),
        "created_at": _timestamp(created_at),
        "updated_at": _timestamp(updated_at),
        "spatial": spatial,
        "temporal": temporal,
        "provenance": provenance,
        "error": _error(asset_status, error_code, error_message),
        "capabilities": _capabilities(asset_type, asset_status),
    }


def _probe_dataset_paths(storage_root, datasets):
    """并发探测数据集登记路径，返回 {dataset.id: (is_file, is_dir)}。

    存在性 stat 是 ready/registered 的判定依据，不能省；但生产存储
    /project_storage 是宿主 D 盘经 9p/drvfs 挂载（单次 stat 实测 ~8ms），
    641 条数据集串行要 5s+，把概览/资产拖过 BFF 15 秒超时线（2026-11-22）。
    只读探测用线程池并发，判定语义与逐条 is_file()/is_dir() 一致。
    """

    def probe(dataset):
        raw_value = str(dataset.file_path or "").strip()
        if not raw_value:
            return dataset.id, (False, False)
        try:
            candidate = resolve_storage_path(storage_root, raw_value)
        except ValueError:
            return dataset.id, (False, False)
        try:
            return dataset.id, (candidate.is_file(), candidate.is_dir())
        except OSError:
            return dataset.id, (False, False)

    with ThreadPoolExecutor(max_workers=16) as pool:
        return dict(pool.map(probe, datasets))


def _dataset_config(dataset):
    try:
        payload = json.loads(dataset.slice_config_json or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


# 指数来源表的指数类型：新登记行在 slice_config_json.index_type 里；
# 2026-07 旧迁移的登记行没有配置（{}），只能从文件名前缀认
_INDEX_TYPE_PREFIXES = ("ndvi", "ndbi", "ndwi", "ndsi")


def _index_source_type(dataset):
    config = _dataset_config(dataset)
    value = str(config.get("index_type") or "").strip().lower()
    if value:
        return value
    stem = Path(str(dataset.file_path or "")).name.lower()
    return next((prefix for prefix in _INDEX_TYPE_PREFIXES if stem.startswith(prefix)), "")


def _index_source_period(config):
    """统计周期（"2017–2018"、"2025"）折成起止年份，放进资产条目的时间范围。"""
    years = []
    for period in config.get("periods") or []:
        found = re.findall(r"\d{4}", str(period))
        years.extend(int(text) for text in found)
    if not years:
        return None
    return _temporal_metadata(min(years), max(years))


def _superseded_index_source_ids(datasets):
    """同一指数类型登记了多份来源表时，只有最新登记的那份是现行来源，其余在资产清单里标为已取代。
    只影响展示：旧表文件与登记行都不动（追溯要用）。"""
    latest = {}
    for dataset in datasets:
        if str(dataset.dataset_kind or "").strip().lower() != "mine_indices":
            continue
        index_type = _index_source_type(dataset)
        current = latest.get(index_type)
        if current is None or ((dataset.create_time, dataset.id) > (current.create_time, current.id)):
            latest[index_type] = dataset
    return {
        dataset.id
        for dataset in datasets
        if str(dataset.dataset_kind or "").strip().lower() == "mine_indices"
        and latest.get(_index_source_type(dataset)) is not dataset
    }


def _configured_result_id(dataset):
    try:
        payload = json.loads(dataset.slice_config_json or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    value = payload.get("classification_result_id")
    if isinstance(value, bool):
        return None
    try:
        result_id = int(value)
    except (TypeError, ValueError):
        return None
    return result_id if result_id > 0 else None


def _dataset_matches_result(dataset, result_identities):
    if isinstance(dataset.mine_fid, bool):
        return False
    return (dataset.mine_fid, _valid_year(dataset.year_start)) in result_identities


def imagery_has_supported_format(kind, source_format, file_path):
    return (
        str(kind or "").strip().lower() == "imagery"
        and Path(str(file_path or "")).suffix.lower().lstrip(".") in SUPPORTED_INCOMING_RASTER_FORMATS
        and _public_format(source_format) in SUPPORTED_INCOMING_RASTER_FORMATS
    )


def _dataset_asset(dataset, path_probe, result_ids, result_identities, superseded_index_ids=frozenset()):
    dataset_kind = str(dataset.dataset_kind or "").strip().lower()
    source_format = _public_format(dataset.source_format)
    is_file, is_dir = path_probe
    temporal = _temporal_metadata(dataset.year_start, dataset.year_end)

    if dataset_kind == "mine_indices":
        config = _dataset_config(dataset)
        index_type = _index_source_type(dataset).upper()
        file_name = Path(str(dataset.file_path or "")).name
        if dataset.id in superseded_index_ids:
            asset_status = "superseded"
        else:
            asset_status = "ready" if is_file else "registered"
        return _asset(
            asset_id=f"index_source:{dataset.id}",
            source_type="dataset",
            source_id=dataset.id,
            asset_type="index_source",
            name=_public_name(f"{index_type} 指数来源表 · {file_name}", f"指数来源表 {dataset.id}"),
            asset_format=source_format,
            asset_status=asset_status,
            version=1,
            created_at=dataset.create_time,
            updated_at=dataset.update_time,
            temporal=_index_source_period(config) or temporal,
            provenance_source="index_source_registration",
        )

    if dataset_kind == "imagery":
        is_ready = is_file and imagery_has_supported_format(dataset_kind, source_format, dataset.file_path)
        asset_status = "ready" if is_ready else "registered"
        return _asset(
            asset_id=f"imagery:{dataset.id}",
            source_type="dataset",
            source_id=dataset.id,
            asset_type="imagery",
            name=_public_name(dataset.display_name, f"遥感影像 {dataset.id}"),
            asset_format=source_format,
            asset_status=asset_status,
            version=1,
            created_at=dataset.create_time,
            updated_at=dataset.update_time,
            temporal=temporal,
            provenance_source="dataset_registration",
        )

    if dataset_kind == "report":
        asset_status = "ready" if is_file else "registered"
        return _asset(
            asset_id=f"report:{dataset.id}",
            source_type="project_report",
            source_id=dataset.id,
            asset_type="report",
            name=_public_name(dataset.display_name, f"项目报告 {dataset.id}"),
            asset_format=source_format,
            asset_status=asset_status,
            version=1,
            created_at=dataset.create_time,
            updated_at=dataset.update_time,
            temporal=temporal,
            provenance_source="dataset_registration",
        )

    if dataset_kind != "inference_result":
        return None
    if (
        _configured_result_id(dataset) in result_ids
        or _dataset_matches_result(dataset, result_identities)
    ):
        return None
    # classification_dir 类成果的 file_path 指向目录而非文件
    asset_status = "ready" if (is_file or is_dir) else "registered"
    return _asset(
        asset_id=f"inference_dataset:{dataset.id}",
        source_type="dataset_inference_result",
        source_id=dataset.id,
        asset_type="inference_result",
        name=_public_name(dataset.display_name, f"推理成果 {dataset.id}"),
        asset_format=source_format,
        asset_status=asset_status,
        version=1,
        created_at=dataset.create_time,
        updated_at=dataset.update_time,
        temporal=temporal,
        provenance_source="dataset_registration",
    )


def _record_status(status):
    raw_status = str(status or "").strip().lower()
    if raw_status == "completed":
        return "ready"
    if raw_status == "failed":
        return "failed"
    if raw_status in {"pending", "processing", "queued", "running"}:
        return "processing"
    return "registered"


def _validate_filter(value, valid_values, error_message):
    if value is None:
        return None
    normalized = str(value).strip()
    if not normalized:
        return None
    if normalized not in valid_values:
        raise ProjectAssetFilterError(error_message)
    return normalized


def _imagery_parent_index(datasets):
    """imagery 数据集按 mine_fid 预建 (年份区间, asset_id) 索引。

    此前每条成果全量遍历数据集找父资产（O(成果×数据集)，项目 10 实测
    2979×641≈190 万次比较），概览/资产热路径被拖慢（AGENTS §10 重复计算）。
    """
    index = {}
    for dataset in datasets:
        if str(dataset.dataset_kind or "").strip().lower() != "imagery":
            continue
        start_year = _valid_year(dataset.year_start)
        end_year = _valid_year(dataset.year_end)
        if start_year is None and end_year is None:
            continue
        if start_year is None:
            start_year = end_year
        if end_year is None:
            end_year = start_year
        index.setdefault(dataset.mine_fid, []).append(
            (start_year, end_year, f"imagery:{dataset.id}")
        )
    return index


def _result_parent_asset_ids(result, imagery_parents):
    parent_asset_ids = []
    for start_year, end_year, asset_id in imagery_parents.get(result.mine_fid, ()):
        if start_year <= result.year <= end_year:
            parent_asset_ids.append(asset_id)
    if result.mine_resource_id is not None:
        parent_asset_ids.append(f"mine_boundary:{result.mine_resource_id}")
    return parent_asset_ids


def list_project_assets(project, asset_type=None, status=None):
    asset_type = _validate_filter(asset_type, VALID_ASSET_TYPES, "资产类型不合法")
    status = _validate_filter(status, VALID_ASSET_STATUSES, "资产状态不合法")
    project_id = int(project.id)
    storage_root = get_storage_root()
    assets = []

    spatial_resources = ProjectSpatialResource.query.filter_by(project_id=project_id).all()
    for resource in spatial_resources:
        source_type = str(resource.resource_type or "").strip().lower()
        if source_type == "mine_vector":
            public_type = "mine_boundary"
        elif source_type == "basemap":
            public_type = "basemap"
        else:
            continue
        raw_status = str(resource.status or "").lower()
        public_status = SPATIAL_STATUS_MAP.get(raw_status, "registered")
        assets.append(
            _asset(
                asset_id=f"{public_type}:{resource.id}",
                source_type="spatial_resource",
                source_id=resource.id,
                asset_type=public_type,
                name="矿山边界" if public_type == "mine_boundary" else f"项目底图 {resource.id}",
                asset_format=_public_format(resource.source_format),
                asset_status=public_status,
                version=resource.version,
                created_at=resource.create_time,
                updated_at=resource.update_time,
                spatial=_spatial_metadata(resource),
                provenance_source="spatial_registration",
                raw_status=raw_status if raw_status in SPATIAL_STATUS_MAP else "pending",
                error_code="SPATIAL_RESOURCE_FAILED",
                error_message=resource.error_message,
            )
        )

    # 只取资产 DTO 所需轻量列：整行加载会连带拉出 roi_geometry_json 与
    # auto/current_feature_collection_json 三个 MEDIUMTEXT 大字段（单成果矢量
    # 64KB+），项目 10 实测 2979 条成果把概览/资产拖到 BFF 15 秒超时 502
    # （与下方 revisions 的 load_only 同因，2026-11-22）
    results = (
        ClassificationResult.query.filter_by(project_id=project_id)
        .options(
            load_only(
                ClassificationResult.id,
                ClassificationResult.mine_fid,
                ClassificationResult.year,
                ClassificationResult.mine_resource_id,
                ClassificationResult.current_revision_no,
                ClassificationResult.vector_status,
                ClassificationResult.vector_error,
                ClassificationResult.create_time,
                ClassificationResult.update_time,
            )
        )
        .all()
    )
    result_identities = {(result.mine_fid, result.year) for result in results}
    result_ids = {result.id for result in results}
    datasets = ProjectDataset.query.filter_by(project_id=project_id).all()
    path_probes = _probe_dataset_paths(storage_root, datasets)
    imagery_parents = _imagery_parent_index(datasets)
    superseded_index_ids = _superseded_index_source_ids(datasets)
    for dataset in datasets:
        asset = _dataset_asset(
            dataset, path_probes[dataset.id], result_ids, result_identities, superseded_index_ids
        )
        if asset is not None:
            assets.append(asset)

    # 同矿山同年只认一条有效成果（规则与统计、矩阵、溯源同一个函数）：被更新成果取代的
    # 成果不再参与任何统计，资产清单里标成「已替代」；历史修订也不再逐条列出
    effective_refs = select_effective_result_refs(
        sorted(
            (
                (result.id, result.year, result.vector_status, result.current_revision_no)
                for result in results
            ),
            key=lambda row: row[0],
            reverse=True,
        )
    )
    effective_result_ids = {result_id for result_id, _revision in effective_refs.values()}
    current_revisions = {
        (result_id, int(revision or 0)) for result_id, revision in effective_refs.values()
    }
    results_by_id = {result.id: result for result in results}
    for result in results:
        vector_status = str(result.vector_status or "").lower()
        if vector_status in {"ready", "ready_empty"}:
            public_status = "ready"
        elif vector_status == "vector_failed":
            public_status = "failed"
        else:
            public_status = "processing"
        if public_status == "ready" and result.id not in effective_result_ids:
            public_status = "superseded"
        assets.append(
            _asset(
                asset_id=f"inference_result:{result.id}",
                source_type="classification_result",
                source_id=result.id,
                asset_type="inference_result",
                name=f"地物分类成果 · 矿山 {result.mine_fid} · {result.year} 年",
                asset_format="classification_dir",
                asset_status=public_status,
                version=result.current_revision_no or 1,
                created_at=result.create_time,
                updated_at=result.update_time,
                temporal=_temporal_metadata(result.year, result.year),
                provenance_source="model_inference",
                parent_asset_ids=_result_parent_asset_ids(result, imagery_parents),
                error_code="CLASSIFICATION_RESULT_FAILED",
                error_message=result.vector_error,
            )
        )

    revisions = (
        ClassificationRevision.query.join(
            ClassificationResult,
            ClassificationRevision.result_id == ClassificationResult.id,
        )
        .filter(ClassificationResult.project_id == project_id)
        # 只取渲染所需的轻量列：整行加载会连带拉出 MEDIUMTEXT 的
        # feature_collection_json（单成果矢量 64KB+，随人工保存无上限增长），
        # 概览/资产是热路径，属无界全量加载（AGENTS §10）
        .options(
            load_only(
                ClassificationRevision.id,
                ClassificationRevision.result_id,
                ClassificationRevision.revision_no,
                ClassificationRevision.create_time,
            )
        )
        .all()
    )
    for revision in revisions:
        result = results_by_id.get(revision.result_id)
        # 每条有效成果只列当前版本的图斑；此前的版本是修订历史，在矿山详情的修订时间线里看
        if result is None or (revision.result_id, revision.revision_no) not in current_revisions:
            continue
        how = "自动生成" if revision.revision_no == 0 else f"人工修订 {revision.revision_no} 次"
        assets.append(
            _asset(
                asset_id=f"vector_revision:{revision.id}",
                source_type="classification_revision",
                source_id=revision.id,
                asset_type="vector_revision",
                name=f"地物分类图斑（{how}）· 矿山 {result.mine_fid} · {result.year} 年",
                asset_format="geojson",
                asset_status="ready",
                version=revision.revision_no,
                created_at=revision.create_time,
                updated_at=revision.create_time,
                temporal=_temporal_metadata(result.year, result.year),
                provenance_source="classification_revision",
                parent_asset_ids=[f"inference_result:{revision.result_id}"],
            )
        )

    for export in ProjectExportRecord.query.filter_by(project_id=project_id).all():
        public_status = _record_status(export.status)
        export_format = _public_format(export.format).upper()
        assets.append(
            _asset(
                asset_id=f"export:{export.id}",
                source_type="project_export",
                source_id=export.id,
                asset_type="export",
                name=f"导出成果（{export_format}）{_asset_time_label(export.create_time)}",
                asset_format=_public_format(export.format),
                asset_status=public_status,
                version=1,
                created_at=export.create_time,
                updated_at=export.update_time,
                provenance_source="project_export",
                error_code="EXPORT_FAILED",
                error_message="项目导出失败",
            )
        )

    for backup in ProjectBackupRecord.query.filter_by(project_id=project_id).all():
        public_status = _record_status(backup.status)
        assets.append(
            _asset(
                asset_id=f"backup_snapshot:{backup.id}",
                source_type="project_backup",
                source_id=backup.id,
                asset_type="backup_snapshot",
                name=f"项目配置快照{_asset_time_label(backup.create_time)}",
                asset_format="json",
                asset_status=public_status,
                version=1,
                created_at=backup.create_time,
                updated_at=backup.update_time,
                provenance_source="project_backup",
                error_code="BACKUP_SNAPSHOT_FAILED",
                error_message="项目配置快照失败",
            )
        )

    if asset_type is not None:
        assets = [asset for asset in assets if asset["asset_type"] == asset_type]
    if status is not None:
        assets = [asset for asset in assets if asset["status"] == status]
    return sorted(
        assets,
        key=lambda asset: (
            _ASSET_TYPE_ORDER[asset["asset_type"]],
            asset["source_id"],
            asset["id"],
        ),
    )


__all__ = [
    "ProjectAssetFilterError",
    "SPATIAL_STATUS_MAP",
    "VALID_ASSET_STATUSES",
    "VALID_ASSET_TYPES",
    "list_project_assets",
]
