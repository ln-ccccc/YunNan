import json
import logging
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from applications.extensions import db
from applications.models.classification_result import (
    ClassificationEditAudit,
    ClassificationResult,
    ClassificationRevision,
)
from applications.models.inference_job import InferenceJob
from applications.models.project import (
    Project,
    ProjectActivityLog,
    ProjectBackupRecord,
    ProjectDataset,
    ProjectExportRecord,
    ProjectMineBinding,
)
from applications.models.project_spatial import ProjectSpatialJob, ProjectSpatialResource
from applications.schemas.project import (
    ProjectActivityLogSchema,
    ProjectAssetViewSchema,
    ProjectBackupRecordSchema,
    ProjectDatasetSchema,
    ProjectExportRecordSchema,
    ProjectMineBindingSchema,
    ProjectOverviewViewSchema,
)
from applications.project_hub.assets import list_project_assets
from applications.project_hub.project_map import has_active_basemap_tiles
from applications.project_hub.project_storage import ProjectStorageValidationError
from applications.project_hub.readiness import (
    build_capabilities,
    build_next_actions,
    build_readiness,
)
from applications.project_hub.spatial_storage import (
    get_storage_root,
    resolve_storage_path,
    resolve_stored_file,
)
from applications.project_hub.snapshots import (
    create_backup,
    import_backup_manifest,
    list_backups,
    resolve_project_backup_manifest,
    restore_backup,
)
from applications.project_hub.overview import (
    ACTION_CODE_BY_EVENT_TYPE,
    _build_project_counts,
    _is_unsafe_activity_value,
    _serialize_overview_activity,
    _serialize_overview_activity_list,
    _serialize_overview_summary,
    _serialize_summary,
)
from applications.project_hub.exports import (
    ALLOWED_EXPORT_FORMATS,
    create_export,
    list_exports,
    resolve_project_export_artifact,
)
from applications.project_hub._foundation import (
    ProjectNotFoundError,
    _append_activity,
    _cleanup_storage_directory,
    _export_directory,
    _file_checksum,
    _get_project_or_404,
    _json_dump,
    _json_load,
    _log_storage_cleanup_failure,
    _mark_backup_failed,
    _mark_export_failed,
    _parse_iso_datetime,
    _rollback_after_storage_failure,
    _snapshot_directory,
    _storage_key,
    _utc_timestamp,
    _validate_incoming_tiff_storage_key,
    validate_mine_bindings,
    validate_monitor_year,
    validate_project_name,
    validate_project_text_lengths,
    dataset_ids_referenced_by_inference_jobs,
    _write_artifact_atomic,
    _write_xlsx,
    record_inference_failure,
)
from applications.project_hub.spatial_state import serialize_project_spatial_state


ALLOWED_PROJECT_STATUSES = {"draft", "active", "completed", "archived"}
ALLOWED_DATASET_KINDS = {"imagery", "inference_result", "report", "export_package", "mine_indices"}
LOGGER = logging.getLogger(__name__)


def _project_list_features():
    """项目 → 图斑要素数（M1 看板）：每 (fid, year) 取最新一条成果（同年多任务
    不重复计数），合计其 feature_count 冗余列。"""
    from applications.models.classification_result import ClassificationResult

    rows = (
        db.session.query(
            ClassificationResult.project_id,
            ClassificationResult.mine_fid,
            ClassificationResult.year,
            ClassificationResult.id,
            ClassificationResult.feature_count,
        )
        .order_by(ClassificationResult.id.desc())
        .all()
    )
    latest = {}
    for project_id, mine_fid, year, result_id, feature_count in rows:
        key = (project_id, mine_fid, year)
        if key not in latest:
            latest[key] = feature_count or 0
    totals = {}
    for (project_id, _fid, _year), count in latest.items():
        totals[project_id] = totals.get(project_id, 0) + count
    return totals


def _project_list_latest_inference():
    """项目 → 最近一次推理任务（状态/时间），供项目卡片"最新解译进度"。

    只查卡片所需 4 列：整行加载会连带拉出 result_json/request_payload_json
    等 MEDIUMTEXT 大字段（单任务实测 136KB+），2026-11-22 主环境 619 条任务
    把列表接口拖到 BFF 15 秒超时 502（AGENTS §10 无界全量加载）。
    """
    rows = (
        db.session.query(
            InferenceJob.project_id,
            InferenceJob.id,
            InferenceJob.status,
            InferenceJob.create_time,
        )
        .filter(InferenceJob.project_id.isnot(None))
        .order_by(InferenceJob.project_id, InferenceJob.create_time.desc())
        .all()
    )
    summary = {}
    for project_id, job_id, job_status, create_time in rows:
        if project_id not in summary:
            summary[project_id] = {
                "job_id": job_id,
                "status": job_status,
                "create_time": create_time,
            }
    return summary


def list_projects(filters=None):
    query = Project.query.filter_by(deleted_at=None).order_by(Project.update_time.desc())
    filters = filters or {}
    if filters.get("name"):
        query = query.filter(Project.name.like(f"%{filters['name']}%"))
    if filters.get("region"):
        query = query.filter(Project.region.like(f"%{filters['region']}%"))
    if filters.get("status"):
        query = query.filter(Project.status == filters["status"])
    if filters.get("monitor_year"):
        year_value = int(filters["monitor_year"])
        query = query.filter(
            Project.monitor_start_year <= year_value,
            Project.monitor_end_year >= year_value,
        )
    projects = query.all()
    feature_totals = _project_list_features()
    latest_inference = _project_list_latest_inference()
    items = [
        _serialize_summary(
            project,
            feature_count=feature_totals.get(project.id, 0),
            latest_inference=latest_inference.get(project.id),
            include_card_fields=True,
        )
        for project in projects
    ]
    return {"items": items, "count": len(items)}


def _validate_monitor_years(start_year, end_year):
    start = validate_monitor_year("monitor_start_year", start_year)
    end = validate_monitor_year("monitor_end_year", end_year)
    if start is not None and end is not None and start > end:
        raise ValueError("开始年份不能晚于结束年份")
    return start, end


def create_project(payload, actor="system"):
    name = validate_project_name(payload.get("name"))
    status = str(payload.get("status") or "draft").strip()
    if status not in ALLOWED_PROJECT_STATUSES:
        raise ValueError("项目状态不合法")
    start_year, end_year = _validate_monitor_years(
        payload.get("monitor_start_year"), payload.get("monitor_end_year")
    )
    details = {field: str(payload.get(field) or "").strip() or None for field in ("region", "manager", "remark")}
    validate_project_text_lengths(details)
    project = Project(
        name=name,
        **details,
        status=status,
        monitor_start_year=start_year,
        monitor_end_year=end_year,
    )
    db.session.add(project)
    db.session.flush()
    _append_activity(
        project.id,
        "project_created",
        {"name": project.name},
        actor=actor,
        target={"type": "project", "id": str(project.id)},
    )
    db.session.commit()
    return _serialize_summary(project)


def update_project(project_id, payload, actor="system"):
    project = _get_project_or_404(project_id)
    # R08 EM-05：归档项目只读，与数据集登记/空间入口同语义
    if project.status == "archived":
        raise ProjectStorageValidationError("归档项目不允许修改项目信息，请先恢复项目")
    updates = {}
    # R08 EM-16：归档/恢复只能经 /archive、/restore（有写入保护与审计）；编辑表单仍可在
    # 草稿/进行中/已完成之间切换。原先 PATCH 带 status 可绕过归档服务、静默"反归档"
    if "status" in payload:
        status = str(payload.get("status") or "").strip()
        if status == "archived":
            raise ValueError("归档项目请使用工作台的归档操作")
        if status not in ALLOWED_PROJECT_STATUSES:
            raise ValueError("项目状态不合法")
        updates["status"] = status
    if "name" in payload:
        updates["name"] = validate_project_name(payload.get("name"))
    for field in ("region", "manager", "remark"):
        if field in payload:
            updates[field] = payload.get(field)
    validate_project_text_lengths(updates)
    start = payload.get("monitor_start_year", project.monitor_start_year)
    end = payload.get("monitor_end_year", project.monitor_end_year)
    if "monitor_start_year" in payload or "monitor_end_year" in payload:
        start, end = _validate_monitor_years(start, end)
        if "monitor_start_year" in payload:
            updates["monitor_start_year"] = start
        if "monitor_end_year" in payload:
            updates["monitor_end_year"] = end
    for field, value in updates.items():
        setattr(project, field, value)
    _append_activity(
        project.id,
        "project_updated",
        {"fields": sorted(payload.keys())},
        actor=actor,
        target={"type": "project", "id": str(project.id)},
    )
    db.session.commit()
    return _serialize_summary(project)


def replace_project_mines(project_id, mines, actor="system"):
    project = _get_project_or_404(project_id)
    if project.status == "archived":
        raise ProjectStorageValidationError("归档项目不允许修改矿山绑定，请先恢复项目")
    mines = mines or []
    validate_mine_bindings(mines)
    project.mines[:] = []
    db.session.flush()
    for item in mines:
        project.mines.append(
            ProjectMineBinding(
                mine_fid=int(item["mine_fid"]),
                mine_name_snapshot=str(item.get("mine_name_snapshot") or "").strip() or None,
                city_snapshot=str(item.get("city_snapshot") or "").strip() or None,
                area_snapshot=item.get("area_snapshot"),
                status_snapshot=str(item.get("status_snapshot") or "").strip() or None,
                sort_order=int(item.get("sort_order") or 0),
            )
        )
    _append_activity(
        project.id,
        "mine_binding_replaced",
        {"mine_count": len(mines)},
        actor=actor,
        target={"type": "project", "id": str(project.id)},
    )
    db.session.commit()
    return {"mine_count": len(project.mines), "items": ProjectMineBindingSchema(many=True).dump(project.mines)}


def create_dataset(project_id, payload, actor="system"):
    project = _get_project_or_404(project_id)
    if project.status == "archived":
        # 归档写守卫（2026-11-18 验收 D-04，自 main 的 7993429 移植）：与空间入口
        # （_editable_project）同语义——归档项目不允许新增数据集登记，且不产生部分写入
        raise ProjectStorageValidationError("归档项目不允许登记数据集")
    if "file_path" in payload:
        raise ProjectStorageValidationError("请使用 storage_key 登记数据文件")
    dataset_kind = str(payload.get("dataset_kind") or "").strip()
    if dataset_kind != "imagery":
        raise ProjectStorageValidationError("当前接口仅支持登记影像数据集")
    display_name = str(payload.get("display_name") or "").strip()
    if not display_name:
        raise ValueError("数据集名称不能为空")
    storage_key, source_format = _validate_incoming_tiff_storage_key(payload.get("storage_key"))
    mine_fid = payload.get("mine_fid")
    year_start = payload.get("year_start")
    year_end = payload.get("year_end")
    # 登记幂等（2026-11-13 风险复盘）：验收实测脚本重跑同一 storage_key 会重复
    # 建记录且无删除接口。同键（含矿山/年份维度）重复登记直接返回既有记录。
    existing = ProjectDataset.query.filter_by(
        project_id=project.id,
        dataset_kind=dataset_kind,
        file_path=storage_key,
        mine_fid=mine_fid,
        year_start=year_start,
        year_end=year_end,
    ).first()
    if existing is not None:
        return {
            "id": existing.id,
            "asset_id": f"imagery:{existing.id}",
            "status": "registered",
            "already_registered": True,
        }
    dataset = ProjectDataset(
        project_id=project.id,
        dataset_kind=dataset_kind,
        display_name=display_name,
        file_path=storage_key,
        source_format=source_format,
        mine_fid=mine_fid,
        year_start=year_start,
        year_end=year_end,
        slice_config_json=_json_dump(payload.get("slice_config_json")),
    )
    db.session.add(dataset)
    db.session.flush()
    _append_activity(
        project.id,
        "dataset_created",
        {
            "dataset_id": dataset.id,
            "dataset_kind": dataset.dataset_kind,
            "display_name": dataset.display_name,
        },
        actor=actor,
        target={"type": "dataset", "id": str(dataset.id)},
    )
    if project.status == "draft":
        project.status = "active"
    db.session.commit()
    return {
        "id": dataset.id,
        "asset_id": f"imagery:{dataset.id}",
        "status": "registered",
    }


class DatasetDeleteNotAllowed(ValueError):
    """数据集被引用或非影像登记，不可经此接口删除——携带 409 语义。"""


def dataset_owned_file(project, dataset):
    """裁剪/切片产物的物理文件：登记行独有，登记删除时一并删；其它登记返回 None。

    只认 slice_config_json 里 origin 为 clip/slice、且文件落在本项目 inputs/imagery/ 里的登记
    （影像管理页每裁剪/切片一次就多一个文件，界面上没有清理入口时只会在存储里越积越多）。
    同一文件还有别的登记引用时不删。
    """
    config = _json_load(dataset.slice_config_json, None)
    if not isinstance(config, dict) or config.get("origin") not in ("clip", "slice") or not dataset.file_path:
        return None
    try:
        path = resolve_stored_file(get_storage_root(), dataset.file_path)
        owned_root = resolve_storage_path(
            get_storage_root(), Path("projects") / str(project.id) / "inputs" / "imagery"
        )
    except ValueError:
        return None
    if owned_root not in path.parents:
        return None
    shared = ProjectDataset.query.filter(
        ProjectDataset.id != dataset.id, ProjectDataset.file_path == dataset.file_path
    ).first()
    return None if shared is not None else path


def delete_dataset(project_id, dataset_id, actor="system"):
    """删除影像登记（2026-11 验收遗留：重复/误登记此前无删除通道）。

    - 仅 imagery 登记可删：classification_dir 行是推理成果的注册形态，
      生命周期归成果/版本模块管，不经数据集通道删；
    - 被 InferenceJob 引用（任意状态）的影像拒绝删除——任务复现与重试
      依赖原始输入；
    - 一般登记只删登记、不动物理文件：incoming 原始影像可能被多条登记（不同
      年份/矿山维度）共享，登记行不拥有文件所有权；
    - 裁剪/切片产物（origin 为 clip/slice、文件在本项目 inputs/imagery/ 里）是登记行
      独有的，删除登记时把文件一并删掉（2026-12-03 负责人反馈：裁剪几次就多几条
      登记且清不掉）。文件删除失败不影响登记删除，结果里如实报 file_removed。
    """
    project = _get_project_or_404(project_id)
    dataset = ProjectDataset.query.filter_by(
        id=dataset_id, project_id=project.id
    ).first()
    if dataset is None:
        raise ValueError("数据集不存在或不属于该项目")
    if dataset.dataset_kind != "imagery":
        raise DatasetDeleteNotAllowed(
            "仅支持删除影像登记记录；分类成果目录请在成果模块中处理"
        )
    # 引用判定只取任务载荷两列（勿退回整实体加载，原因见 helper 注释）
    if dataset.id in dataset_ids_referenced_by_inference_jobs():
        raise DatasetDeleteNotAllowed(
            "该影像已被推理任务引用，不能删除（任务复现与重试依赖原始输入）"
        )
    owned_file = dataset_owned_file(project, dataset)
    db.session.delete(dataset)
    payload = {
        "dataset_id": dataset.id,
        "display_name": dataset.display_name,
    }
    outcome = {"id": dataset.id, "deleted": True}
    if owned_file is not None:
        # 先删文件再提交：提交失败时留下的是一条指向缺失文件的登记（列表里看得到、可以再删一次），
        # 反过来做会留下谁也找不到的孤儿文件
        file_removed = True
        try:
            owned_file.unlink(missing_ok=True)
        except OSError as exc:
            file_removed = False
            LOGGER.warning("影像登记 %s 已删除，但裁剪/切片产物文件未能删除：%s", dataset.id, exc)
        payload["file_removed"] = file_removed
        outcome["file_removed"] = file_removed
    _append_activity(
        project.id,
        "dataset_deleted",
        payload,
        actor=actor,
        target={"type": "dataset", "id": str(dataset.id)},
    )
    db.session.commit()
    return outcome


def get_project_detail(project_id):
    project = _get_project_or_404(project_id)
    return {
        "summary": _serialize_summary(project),
        "mines": ProjectMineBindingSchema(many=True).dump(project.mines),
        "datasets": ProjectDatasetSchema(many=True).dump(project.datasets),
        "recent_activity": ProjectActivityLogSchema(many=True).dump(project.activities[:20]),
        "timeline": get_project_timeline(project_id)["items"],
        "exports": ProjectExportRecordSchema(many=True, context={"project": project}).dump(project.exports),
        "backups": ProjectBackupRecordSchema(many=True).dump(project.backups),
    }


def get_project_assets(project_id, filters=None):
    project = _get_project_or_404(project_id)
    filters = filters or {}
    items = list_project_assets(
        project,
        asset_type=filters.get("asset_type"),
        status=filters.get("status"),
    )
    return {
        "items": ProjectAssetViewSchema(many=True).dump(items),
        "count": len(items),
    }


def get_project_overview(project_id):
    project = _get_project_or_404(project_id)
    assets = list_project_assets(project)
    # R3 数据级巡检：激活底图记录 ready 但磁盘瓦片缺失时 ACTIVE_BASEMAP
    # 判 blocked（专属 reason_code），存量瓦片丢失不再无感知
    readiness, blockers = build_readiness(
        project,
        assets,
        active_basemap_tiles_present=has_active_basemap_tiles(project.id),
    )
    return ProjectOverviewViewSchema().dump(
        {
            "project_id": project.id,
            "lifecycle_status": project.status,
            "summary": _serialize_overview_summary(project, readiness, assets),
            "readiness": readiness,
            "capabilities": build_capabilities(project, assets, readiness),
            "blockers": blockers,
            "next_actions": [] if project.status == "archived" else build_next_actions(readiness),
            "counts": _build_project_counts(project, assets),
            "recent_activity": _serialize_overview_activity_list(project.activities[:20]),
        }
    )


def get_project_timeline(project_id):
    project = _get_project_or_404(project_id)
    storage_root = get_storage_root()
    items = []
    for activity in sorted(project.activities, key=lambda row: row.create_time, reverse=True):
        raw_payload = _json_load(activity.payload_json, {})
        if isinstance(raw_payload, dict):
            payload = dict(raw_payload)
            target = payload.pop("target", {})
            result = payload.pop("result", "success")
        else:
            payload = raw_payload
            target = {}
            result = "success"
        if not isinstance(target, dict) or _is_unsafe_activity_value(target, storage_root):
            target = {}
        if not isinstance(payload, dict) or _is_unsafe_activity_value(payload, storage_root):
            payload = {}
        if (
            not isinstance(result, str)
            or not result
            or _is_unsafe_activity_value(result, storage_root)
        ):
            result = "success"
        actor = activity.actor
        if not isinstance(actor, str) or not actor or _is_unsafe_activity_value(actor, storage_root):
            actor = "system"
        timestamp = _utc_timestamp(activity.create_time)
        items.append(
            {
                "id": activity.id,
                "event_type": activity.event_type,
                "action_code": ACTION_CODE_BY_EVENT_TYPE.get(
                    activity.event_type,
                    str(activity.event_type).upper(),
                ),
                "actor": actor,
                "target": target,
                "result": result,
                "payload": payload,
                "created_at": timestamp,
                "timestamp": timestamp,
            }
        )
    return {"items": items, "count": len(items)}


def archive_project(project_id, actor="system"):
    project = _get_project_or_404(project_id)
    project.status = "archived"
    _append_activity(
        project.id,
        "project_archived",
        actor=actor,
        target={"type": "project", "id": str(project.id)},
    )
    db.session.commit()
    return _serialize_summary(project)


class ProjectDeleteNotAllowed(ValueError):
    """项目当前不可删除（有进行中的任务）——携带 409 语义。"""


# 进行中的推理 / 切片任务（与 assets.py 的在途口径一致）
ACTIVE_JOB_STATUSES = ("queued", "running", "pending", "processing")


def _active_job_counts(project_id):
    """(进行中的推理任务数, 进行中的切片任务数)。"""
    inference = db.session.query(InferenceJob.id).filter(
        InferenceJob.project_id == project_id, InferenceJob.status.in_(ACTIVE_JOB_STATUSES)
    ).count()
    spatial = db.session.query(ProjectSpatialJob.id).filter(
        ProjectSpatialJob.project_id == project_id, ProjectSpatialJob.status.in_(ACTIVE_JOB_STATUSES)
    ).count()
    return inference, spatial


def delete_project(project_id, actor="system"):
    """删除项目：移入回收站。

    - DB 软删（deleted_at 置位，审计轨迹保留，列表默认过滤）；
    - project_storage/projects/<id>/ 整目录移入 trash/<id>_<时间戳>/（不物理清除，
      误删可在回收站恢复），生命周期状态原样保留，恢复后回到删除前的状态；
    - 2026-12-03 负责人决定：活动项目也可以直接删，不再要求先归档。原规则是 M2 计划 §3
      "仅归档项目可删"，界面上只能"先归档、再回列表勾选删除"，使用人反馈等于没有删除功能；
    - 有进行中的推理 / 切片任务时拒删：目录一移，任务就写不进去了。
    """
    project = Project.query.filter_by(id=project_id, deleted_at=None).populate_existing().with_for_update().first()
    if project is None:
        raise ProjectNotFoundError(f"项目不存在: {project_id}")
    running = _active_job_counts(project.id)
    if running != (0, 0):
        raise ProjectDeleteNotAllowed(
            "项目有进行中的任务（推理 %d 个、切片 %d 个），请等任务结束或取消后再删除" % running
        )

    from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path

    storage_root = get_storage_root()
    project_root = resolve_storage_path(storage_root, Path("projects") / str(project.id))
    trash_target = None
    if project_root.exists():
        trash_root = resolve_storage_path(storage_root, Path("trash"))
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        trash_target = trash_root / f"{project.id}_{timestamp}_{uuid.uuid4().hex[:8]}"
        trash_root.mkdir(parents=True, exist_ok=True)
        shutil.move(str(project_root), str(trash_target))

    try:
        project.deleted_at = datetime.now()
        _append_activity(
            project.id,
            "project_deleted",
            {
                "had_storage_directory": trash_target is not None,
                "trash_target": trash_target.name if trash_target else None,
                "lifecycle_status": project.status,
            },
            actor=actor,
            target={"type": "project", "id": str(project.id)},
        )
        db.session.commit()
    except Exception:
        # 目录已先移入 trash，DB 软删提交失败必须把目录移回原位——否则项目
        # 在列表里活着、数据却进了回收站（半删除态，2026-10-24 审查 P2-2；
        # 照 inference_results 发布的备份+回滚模式）
        db.session.rollback()
        if trash_target is not None and trash_target.exists():
            projects_root = resolve_storage_path(storage_root, Path("projects"))
            projects_root.mkdir(parents=True, exist_ok=True)
            shutil.move(str(trash_target), str(project_root))
        raise
    return {
        "id": project.id,
        "name": project.name,
        "deleted": True,
        "trash_target": trash_target.name if trash_target else None,
    }


class ProjectUndeleteNotAllowed(ValueError):
    """已删项目不可恢复（未删除/目录冲突/回收站无目录）——携带 409 语义。"""


def _deleted_storage_directory(project_id, storage_root):
    event = (
        ProjectActivityLog.query.filter_by(project_id=project_id, event_type="project_deleted")
        .order_by(ProjectActivityLog.id.desc())
        .first()
    )
    payload = _json_load(event.payload_json, None) if event else None
    if not isinstance(payload, dict) or "trash_target" not in payload:
        raise ProjectUndeleteNotAllowed("找不到删除记录，请核对回收站和项目审计")
    target = payload.get("target")
    if target != {"type": "project", "id": str(project_id)} or payload.get("result") != "success":
        raise ProjectUndeleteNotAllowed("删除记录与当前项目不一致，请核对项目审计")

    trash_name = payload["trash_target"]
    originally_had_directory = payload.get("had_storage_directory", trash_name is not None)
    if originally_had_directory is False and trash_name is None:
        return None
    if (
        originally_had_directory is not True
        or not isinstance(trash_name, str)
        or not re.fullmatch(rf"{project_id}_\d{{8}}_\d{{6}}_[0-9a-f]{{8}}", trash_name)
    ):
        raise ProjectUndeleteNotAllowed("删除记录的回收目录不合法，请核对项目审计")
    literal = storage_root / "trash" / trash_name
    try:
        resolved = resolve_storage_path(storage_root, Path("trash") / trash_name)
    except ValueError:
        raise ProjectUndeleteNotAllowed("回收站项目目录不合法，请人工核对") from None
    if resolved != literal or not literal.is_dir():
        raise ProjectUndeleteNotAllowed("回收站中未找到该项目目录，无法恢复")
    return literal


def undelete_project(project_id, actor="system"):
    """恢复已删除项目（delete_project 的受控逆操作，2026-11 验收遗留：
    此前 trash 恢复只能人工移目录+改库）。

    - 仅软删（deleted_at 置位）项目可恢复；
    - 有目录时按删除审计记录从回收站移回，原本无目录的项目仅恢复元数据；
    - 先移目录再提交 DB；提交失败把目录移回 trash，保持删除态一致
      （与 delete_project 的回滚方向对称）；
    - 恢复后回到删除前的生命周期状态（活动项目直接删除的恢复后仍是活动；归档后删除的仍是
      归档，需再"恢复项目"激活由上层决定）。
    - 已彻底删除（purge_project）的项目不能恢复。
    - 与 restore_project（归档→active）是两条不同生命周期通道，勿混用。
    """
    project = Project.query.filter_by(id=project_id).populate_existing().with_for_update().first()
    if project is None:
        raise ValueError("项目不存在")
    if project.deleted_at is None:
        raise ProjectUndeleteNotAllowed("项目未处于删除状态，无需恢复")
    if _is_purged(project.id):
        raise ProjectUndeleteNotAllowed("该项目已彻底删除，不能恢复")

    from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path

    storage_root = get_storage_root()
    project_root = resolve_storage_path(storage_root, Path("projects") / str(project.id))
    if project_root.exists():
        raise ProjectUndeleteNotAllowed(
            "项目目录已存在，请先排查同名残留目录后再恢复"
        )
    trash_target = _deleted_storage_directory(project.id, storage_root)
    if trash_target:
        project_root.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(trash_target), str(project_root))
    try:
        project.deleted_at = None
        _append_activity(
            project.id,
            "project_undeleted",
            {"trash_source": trash_target.name if trash_target else None},
            actor=actor,
            target={"type": "project", "id": str(project.id)},
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        if trash_target:
            shutil.move(str(project_root), str(trash_target))
        raise
    return {"id": project.id, "name": project.name, "restored": True}


PURGE_EVENT = "project_purged"


class ProjectPurgeNotAllowed(ValueError):
    """项目当前不可彻底删除（未删除/已彻底删除）——携带 409 语义。"""


# 彻底删除时清掉的业务数据（模型类 → 表名），按外键依赖排序：先子后父。
# 不在其中的两张表：project（项目行保留软删位）与 project_activity_log（活动记录保留）——
# 删除与彻底删除本身要留痕。新出现带 project_id 列的表时必须在这里归类，
# backend/test_project_management.py 的守护测试会在漏掉时报错。
PURGE_DEPENDENT_MODELS = (
    ClassificationEditAudit,   # result_id → classification_results
    ClassificationRevision,    # result_id → classification_results
    ClassificationResult,
    ProjectSpatialJob,         # resource_id → project_spatial_resource
    ProjectSpatialResource,
    ProjectDataset,
    ProjectExportRecord,
    ProjectBackupRecord,
    ProjectMineBinding,
    InferenceJob,
)
# 带 project_id 列、但彻底删除时保留的表
PURGE_KEPT_TABLES = ("project", "project_activity_log")


def _is_purged(project_id):
    return (
        ProjectActivityLog.query.filter_by(project_id=project_id, event_type=PURGE_EVENT).first()
        is not None
    )


def list_trash_projects(limit=200):
    """回收站清单：已删除且未彻底删除的项目，按删除时间倒序。

    has_storage_directory：回收站里还有它的目录。只剩记录的（目录已被人工清掉）恢复后是空项目。
    """
    storage_root = get_storage_root()
    projects = (
        Project.query.filter(Project.deleted_at.isnot(None))
        .order_by(Project.deleted_at.desc(), Project.id.desc())
        .limit(limit)
        .all()
    )
    purged_ids = {
        row[0]
        for row in db.session.query(ProjectActivityLog.project_id)
        .filter(ProjectActivityLog.event_type == PURGE_EVENT)
        .all()
    }
    items = []
    for project in projects:
        if project.id in purged_ids:
            continue
        try:
            has_directory = _deleted_storage_directory(project.id, storage_root) is not None
        except ProjectUndeleteNotAllowed:
            has_directory = False
        items.append(
            {
                "id": project.id,
                "name": project.name,
                "region": project.region,
                "status": project.status,
                "monitor_start_year": project.monitor_start_year,
                "monitor_end_year": project.monitor_end_year,
                "deleted_at": _utc_timestamp(project.deleted_at),
                "has_storage_directory": has_directory,
            }
        )
    return {"items": items, "count": len(items)}


def purge_project(project_id, actor="system"):
    """彻底删除回收站里的项目：清掉业务数据与回收站目录，只留项目行和活动记录。

    - 只对已删除（deleted_at 置位）且未彻底删除的项目执行；目录已不在回收站（被人工
      清掉）时照常清数据；
    - 先提交数据库、再删目录：删目录失败时记录已经清掉，结果里 storage_removed=False，
      目录留在回收站可以人工处理；反过来做会留下指向已删文件的记录；
    - 彻底删除后不能恢复，也不再出现在回收站清单里。
    """
    project = Project.query.filter_by(id=project_id).populate_existing().with_for_update().first()
    if project is None:
        raise ProjectNotFoundError(f"项目不存在: {project_id}")
    if project.deleted_at is None:
        raise ProjectPurgeNotAllowed("项目还在使用中，请先删除到回收站，再彻底删除")
    if _is_purged(project.id):
        raise ProjectPurgeNotAllowed("该项目已经彻底删除")

    removed = {}
    result_ids = [
        row[0] for row in db.session.query(ClassificationResult.id).filter_by(project_id=project.id).all()
    ]
    if result_ids:
        for model in (ClassificationEditAudit, ClassificationRevision):
            removed[model.__tablename__] = (
                model.query.filter(model.result_id.in_(result_ids)).delete(synchronize_session=False)
            )
    for model in PURGE_DEPENDENT_MODELS[2:]:
        removed[model.__tablename__] = (
            model.query.filter_by(project_id=project.id).delete(synchronize_session=False)
        )
    _append_activity(
        project.id,
        PURGE_EVENT,
        {"removed": removed},
        actor=actor,
        target={"type": "project", "id": str(project.id)},
    )
    db.session.commit()

    storage_removed = True
    storage_root = get_storage_root()
    try:
        trash_directory = _deleted_storage_directory(project.id, storage_root)
    except ProjectUndeleteNotAllowed:
        trash_directory = None
    directories = [trash_directory]
    try:
        directories.append(resolve_storage_path(storage_root, Path("projects") / str(project.id)))
    except ValueError:
        pass
    for directory in directories:
        if directory is None or not directory.exists():
            continue
        try:
            shutil.rmtree(directory)
        except OSError as exc:
            storage_removed = False
            LOGGER.warning("项目 %s 已彻底删除，但目录 %s 未能删除：%s", project.id, directory.name, exc)
    return {
        "id": project.id,
        "name": project.name,
        "purged": True,
        "removed": removed,
        "storage_removed": storage_removed,
    }


def _validate_batch_project_ids(project_ids):
    """批量操作 ID 只接受真正的正整数（R08 EM-04）：bool/小数/字符串不得被 int() 静默转成其它项目 ID。
    任一非法则整批拒绝，不产生部分写入。"""
    invalid = [
        raw for raw in project_ids or []
        if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0
    ]
    if invalid:
        raise ValueError(f"project_ids 必须是正整数，非法项: {json.dumps(invalid, ensure_ascii=False)}")


def batch_archive_projects(project_ids, actor="system"):
    """批量归档：逐项复用单项目服务，部分失败不影响其余项（逐项报告结果）。"""
    _validate_batch_project_ids(project_ids)
    results = []
    for raw_id in project_ids or []:
        try:
            project_id = int(raw_id)
        except (TypeError, ValueError):
            results.append({"project_id": raw_id, "ok": False, "msg": "项目 ID 不合法"})
            continue
        try:
            summary = archive_project(project_id, actor=actor)
            results.append({"project_id": project_id, "ok": True, "name": summary.get("name")})
        except ValueError as exc:
            results.append({"project_id": project_id, "ok": False, "msg": str(exc)})
    succeeded = sum(1 for item in results if item.get("ok"))
    return {"results": results, "succeeded": succeeded, "failed": len(results) - succeeded}


def batch_delete_projects(project_ids, actor="system"):
    """批量删除：同批量归档（有进行中任务的逐项报原因，其余照删，活动项目不需要先归档）。"""
    _validate_batch_project_ids(project_ids)
    results = []
    for raw_id in project_ids or []:
        try:
            project_id = int(raw_id)
        except (TypeError, ValueError):
            results.append({"project_id": raw_id, "ok": False, "msg": "项目 ID 不合法"})
            continue
        try:
            outcome = delete_project(project_id, actor=actor)
            results.append({
                "project_id": project_id,
                "ok": True,
                "name": outcome.get("name"),
                "trash_target": outcome.get("trash_target"),
            })
        except ProjectDeleteNotAllowed as exc:
            results.append({"project_id": project_id, "ok": False, "msg": str(exc)})
        except ValueError as exc:
            results.append({"project_id": project_id, "ok": False, "msg": str(exc)})
    succeeded = sum(1 for item in results if item.get("ok"))
    return {"results": results, "succeeded": succeeded, "failed": len(results) - succeeded}


def restore_project(project_id, actor="system"):
    project = _get_project_or_404(project_id)
    project.status = "active"
    project.deleted_at = None
    _append_activity(
        project.id,
        "project_restored",
        actor=actor,
        target={"type": "project", "id": str(project.id)},
    )
    db.session.commit()
    return _serialize_summary(project)

