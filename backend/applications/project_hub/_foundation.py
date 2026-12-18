# -*- coding: utf-8 -*-
"""项目域共享基础工具（H3 拆分，2026-10-01）：service.py god-module 的无内部
横向依赖段下沉——JSON/时间序列化、storage key、活动写入、目录解析与原子写、
校验与清理回滚。exports/snapshots/overview/service 均从这里取用，
本模块不得 import 项目域其它业务模块（防止循环）。"""
import hashlib
import json
import logging
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path, PureWindowsPath

from applications.common.utils.utc_time import to_utc_z
from applications.extensions import db
from applications.models.project import (
    Project,
    ProjectActivityLog,
    ProjectBackupRecord,
    ProjectExportRecord,
)
from applications.project_hub.project_storage import (
    ProjectStorageValidationError,
    get_storage_root,
    resolve_project_record_root,
    resolve_storage_path,
)
from applications.project_hub.spatial_storage import SUPPORTED_INCOMING_RASTER_FORMATS

LOGGER = logging.getLogger(__name__)


class ProjectNotFoundError(ValueError):
    """项目不存在/已软删——携带 404 语义（继承 ValueError 保持既有
    except ValueError 分支兼容）。"""


def _log_storage_cleanup_failure(area, project_id, record_id, stage, exc):
    LOGGER.warning(
        "项目存储清理失败 area=%s project_id=%s record_id=%s stage=%s",
        area,
        project_id,
        record_id,
        stage,
        exc_info=(type(exc), exc, exc.__traceback__),
    )

def _rollback_after_storage_failure(area, project_id, record_id, stage):
    try:
        db.session.rollback()
    except Exception as rollback_exc:
        _log_storage_cleanup_failure(area, project_id, record_id, stage, rollback_exc)

def _json_dump(value):
    return json.dumps(value or {}, ensure_ascii=False)

def _json_load(value, default):
    if value in (None, ""):
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default

def dataset_ids_referenced_by_inference_jobs():
    """被推理任务请求载荷引用的数据集 ID 集合。

    数据集删除、配置快照导入/恢复的引用保护共用（同一口径，改一处即可）。

    只取 id + request_payload_json 两列：InferenceJob 整行含 result_json 大字段
    （生产项目 10 单条均值 2.4MB、585 个任务共 1.4GB），此前 `query(...).all()`
    整实体加载会把这批大字段全部拉进内存——删除一条影像登记就要等 GB 级传输，
    BFF 15s 先超时回 502，而后端仍继续执行（2026-11-24 回收/超时审查）。
    载荷 JSON 只有 KB 级，整批取回后在进程内解析。
    """
    from applications.models.inference_job import InferenceJob

    rows = (
        db.session.query(InferenceJob.id, InferenceJob.request_payload_json)
        .filter(InferenceJob.request_payload_json.like('%"dataset_id"%'))
        .all()
    )
    referenced = set()
    for _job_id, payload_json in rows:
        payload = _json_load(payload_json, {})
        dataset_id = payload.get("dataset_id") if isinstance(payload, dict) else None
        if isinstance(dataset_id, int) and not isinstance(dataset_id, bool):
            referenced.add(dataset_id)
    return referenced

def _parse_iso_datetime(value):
    """快照 manifest 里的 ISO 时间串回 datetime；非法/缺失返回 None。"""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None

def _validate_incoming_tiff_storage_key(value):
    storage_key = str(value or "").strip()
    path = Path(storage_key)
    windows_path = PureWindowsPath(storage_key)
    if (
        not storage_key
        or ".." in path.parts
        or ".." in windows_path.parts
        or path.is_absolute()
        or windows_path.is_absolute()
        or windows_path.drive
    ):
        raise ProjectStorageValidationError("storage_key 必须是 incoming/ 下的相对 TIFF 文件")
    storage_root = get_storage_root()
    try:
        source_path = resolve_storage_path(storage_root, storage_key)
        incoming_root = resolve_storage_path(storage_root, "incoming")
        source_path.relative_to(incoming_root)
    except ValueError as exc:
        raise ProjectStorageValidationError("storage_key 必须位于 incoming/ 目录") from exc
    source_format = source_path.suffix.lower().lstrip(".")
    if source_format not in SUPPORTED_INCOMING_RASTER_FORMATS:
        raise ProjectStorageValidationError(
            "storage_key 必须是受支持的栅格格式（tif/tiff/img/jp2）"
        )
    if not source_path.is_file():
        raise ProjectStorageValidationError("storage_key 指向的文件不存在")
    return source_path.relative_to(storage_root).as_posix(), source_format

def _write_xlsx(path, project, results=None, project_id=None, record_id=None):
    from flask import current_app

    from applications.project_hub.ledger import build_project_ledger_workbook

    # 抽取结果走项目派生缓存；测试环境与概览的 TTL 缓存一样旁路，用例之间不共享
    path.write_bytes(
        build_project_ledger_workbook(project, results, use_cache=not current_app.config.get("TESTING")).read()
    )

def _storage_key(*parts):
    return Path(*parts).as_posix()

def _utc_timestamp(value):
    return to_utc_z(value)

def _append_activity(
    project_id,
    event_type,
    payload=None,
    actor="system",
    target=None,
    result="success",
):
    event_payload = dict(payload or {})
    event_payload.setdefault("target", target or {})
    event_payload.setdefault("result", result)
    row = ProjectActivityLog(
        project_id=project_id,
        event_type=event_type,
        actor=actor or "system",
        payload_json=_json_dump(event_payload),
    )
    db.session.add(row)
    return row

def _get_project_or_404(project_id):
    project = Project.query.filter_by(id=project_id, deleted_at=None).first()
    if not project:
        raise ProjectNotFoundError(f"项目不存在: {project_id}")
    return project

def _lock_project_row(project_id):
    """SELECT ... FOR UPDATE 锁定项目行，删除、任务创建与统计发布共享同一行锁序列化
    （MySQL InnoDB 真互斥；SQLite 忽略 FOR UPDATE，由测试接缝覆盖逻辑）。
    项目不存在时返回 None——调用方自行决定 404 或拒绝。"""
    return (
        db.session.query(Project.id)
        .filter_by(id=project_id, deleted_at=None)
        .with_for_update()
        .first()
    )

def record_inference_failure(project_id, payload=None, actor="system"):
    """推理任务失败的审计事件（推理 worker 失败路径经此公共服务函数写入，
    推理运行时模块自身不直接操作项目域表）。项目不存在时静默跳过。

    必须留在 _foundation（无项目域横向依赖）：inference worker 进程直连此
    函数，若绕道 service 顶层 import 会拉起 schemas/exports/osgeo 全依赖图
    ——worker 镜像无这些包，审计写入会 ModuleNotFoundError 静默丢失。"""
    try:
        project = _get_project_or_404(project_id)
    except ValueError:
        return None
    _append_activity(
        project.id,
        "inference_failed",
        payload=payload,
        actor=actor,
        result="failure",
    )
    db.session.commit()
    return True

def _write_artifact_atomic(target_path, writer, *args, project_id=None, record_id=None):
    temporary_path = target_path.parent / f".{target_path.name}.{uuid.uuid4().hex}.tmp"
    try:
        writer(temporary_path, *args)
        os.replace(temporary_path, target_path)
    except Exception:
        if temporary_path.exists():
            try:
                temporary_path.unlink()
            except OSError as cleanup_exc:
                _log_storage_cleanup_failure(
                    "exports",
                    project_id,
                    record_id,
                    "artifact_temp_cleanup",
                    cleanup_exc,
                )
        raise

def _export_directory(project_id, export_id):
    return resolve_project_record_root(project_id, "exports", export_id, create=False)

def _snapshot_directory(project_id, backup_id):
    return resolve_project_record_root(project_id, "snapshots", backup_id, create=False)

def _cleanup_storage_directory(project_id, area, record_id):
    try:
        if area == "exports":
            path_obj = _export_directory(project_id, record_id)
        else:
            path_obj = _snapshot_directory(project_id, record_id)
        shutil.rmtree(path_obj)
    except (OSError, ProjectStorageValidationError) as cleanup_exc:
        _log_storage_cleanup_failure(
            area,
            project_id,
            record_id,
            "record_directory_cleanup",
            cleanup_exc,
        )
        return

def _mark_export_failed(project_id, record_id):
    try:
        db.session.remove()
        record = ProjectExportRecord.query.get(record_id)
        if record is not None:
            record.status = "failed"
            db.session.commit()
    except Exception as update_exc:
        _rollback_after_storage_failure(
            "exports",
            project_id,
            record_id,
            "mark_failed_rollback",
        )
        _log_storage_cleanup_failure(
            "exports",
            project_id,
            record_id,
            "mark_failed_status",
            update_exc,
        )

def _mark_backup_failed(project_id, backup_id):
    try:
        db.session.remove()
        backup = ProjectBackupRecord.query.get(backup_id)
        if backup is not None:
            backup.status = "failed"
            backup.restorable = False
            db.session.commit()
    except Exception as update_exc:
        _rollback_after_storage_failure(
            "snapshots",
            project_id,
            backup_id,
            "mark_failed_rollback",
        )
        _log_storage_cleanup_failure(
            "snapshots",
            project_id,
            backup_id,
            "mark_failed_status",
            update_exc,
        )

def _file_checksum(path_obj):
    checksum = hashlib.sha256()
    with open(path_obj, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


# ---- 项目字段校验（R08 EM-01/02/03/04/08）：创建、更新、快照导入共用，失败一律抛 ValueError（API 层映射 400）----
PROJECT_TEXT_MAX_LENGTH = 255
PROJECT_REMARK_MAX_BYTES = 65_535
MONITOR_YEAR_MIN = 1970
MONITOR_YEAR_MAX = 2100


def validate_project_name(value):
    name = str(value or "").strip()
    if not name:
        raise ValueError("项目名称不能为空")
    if len(name) > PROJECT_TEXT_MAX_LENGTH:
        raise ValueError(f"项目名称不能超过 {PROJECT_TEXT_MAX_LENGTH} 个字符")
    return name


def validate_project_text_lengths(fields):
    for field, label in (("region", "区域"), ("manager", "负责人")):
        value = fields.get(field)
        if value is not None and len(str(value)) > PROJECT_TEXT_MAX_LENGTH:
            raise ValueError(f"{label}不能超过 {PROJECT_TEXT_MAX_LENGTH} 个字符")
    remark = fields.get("remark")
    if remark is not None and len(str(remark).encode("utf-8")) > PROJECT_REMARK_MAX_BYTES:
        raise ValueError(f"备注不能超过 {PROJECT_REMARK_MAX_BYTES} 个 UTF-8 字节")


def validate_monitor_year(field, value):
    """年份只接受 None/空串（视为未填）、整数或纯数字字符串；bool/小数/非数字一律拒绝。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} 必须为整数年份")
    if isinstance(value, int):
        year = value
    elif isinstance(value, str) and value.strip().isdigit():
        year = int(value.strip())
    else:
        raise ValueError(f"{field} 必须为整数年份")
    if not MONITOR_YEAR_MIN <= year <= MONITOR_YEAR_MAX:
        raise ValueError(f"{field} 必须在 {MONITOR_YEAR_MIN}-{MONITOR_YEAR_MAX} 之间")
    return year


def validate_mine_bindings(items):
    """矿山绑定入参校验：mine_fid 必须为正整数且不重复，快照文本不超过列长。"""
    if not isinstance(items, list):
        raise ValueError("mines 必须是数组")
    seen = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"mines[{index}] 必须是对象")
        fid = item.get("mine_fid")
        if isinstance(fid, bool) or not isinstance(fid, int) or fid <= 0:
            raise ValueError(f"mines[{index}].mine_fid 必须为正整数")
        if fid in seen:
            raise ValueError(f"mine_fid 重复: {fid}")
        seen.add(fid)
        for field in ("mine_name_snapshot", "city_snapshot", "status_snapshot"):
            text = item.get(field)
            if text is not None and len(str(text)) > PROJECT_TEXT_MAX_LENGTH:
                raise ValueError(f"mines[{index}].{field} 不能超过 {PROJECT_TEXT_MAX_LENGTH} 个字符")
        order = item.get("sort_order")
        if order is not None and (isinstance(order, bool) or not isinstance(order, int)):
            raise ValueError(f"mines[{index}].sort_order 必须为整数")
        area = item.get("area_snapshot")
        if area is not None and (isinstance(area, bool) or not isinstance(area, (int, float))):
            raise ValueError(f"mines[{index}].area_snapshot 必须为数字")
