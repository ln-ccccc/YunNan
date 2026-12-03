import json
import logging
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from applications.extensions import db
from applications.models.inference_job import InferenceJob
from applications.models.project import (
    Project,
    ProjectActivityLog,
    ProjectDataset,
    ProjectMineBinding,
)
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
from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path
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


def delete_dataset(project_id, dataset_id, actor="system"):
    """删除影像登记（2026-11 验收遗留：重复/误登记此前无删除通道）。

    - 仅 imagery 登记可删：classification_dir 行是推理成果的注册形态，
      生命周期归成果/版本模块管，不经数据集通道删；
    - 被 InferenceJob 引用（任意状态）的影像拒绝删除——任务复现与重试
      依赖原始输入；
    - 只删登记，不动物理文件：incoming 原始影像可能被多条登记（不同
      年份/矿山维度）共享，登记行不拥有文件所有权，文件清理归存储
      生命周期统一处理。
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
    db.session.delete(dataset)
    _append_activity(
        project.id,
        "dataset_deleted",
        {
            "dataset_id": dataset.id,
            "display_name": dataset.display_name,
        },
        actor=actor,
        target={"type": "dataset", "id": str(dataset.id)},
    )
    db.session.commit()
    return {"id": dataset.id, "deleted": True}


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
            "next_actions": build_next_actions(readiness),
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
    """活动项目不可直接删除（须先归档）——携带 409 语义。"""


def delete_project(project_id, actor="system"):
    """删除项目（M2 计划 §3：仅归档项目可删）。

    - DB 软删（deleted_at 置位，审计轨迹保留，列表默认过滤）；
    - project_storage/projects/<id>/ 整目录移入 trash/<id>_<时间戳>/（不物理清除，
      误删可人工移回恢复）；
    - 活动项目必须先归档，防止误删在建数据。
    """
    project = Project.query.filter_by(id=project_id, deleted_at=None).populate_existing().with_for_update().first()
    if project is None:
        raise ProjectNotFoundError(f"项目不存在: {project_id}")
    if project.status != "archived":
        raise ProjectDeleteNotAllowed("仅已归档项目可以删除，请先归档项目")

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
    - 恢复后生命周期仍为 archived（删除前置条件），需再归档恢复/激活由上层决定。
    - 与 restore_project（归档→active）是两条不同生命周期通道，勿混用。
    """
    project = Project.query.filter_by(id=project_id).populate_existing().with_for_update().first()
    if project is None:
        raise ValueError("项目不存在")
    if project.deleted_at is None:
        raise ProjectUndeleteNotAllowed("项目未处于删除状态，无需恢复")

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
    """批量删除：同批量归档（活动项目逐项报"须先归档"，其余照删）。"""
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

