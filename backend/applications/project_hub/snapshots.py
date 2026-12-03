# -*- coding: utf-8 -*-
"""项目配置快照域（H3 拆分，2026-10-01）：快照创建/清单/恢复与跨环境导入。
契约不变——service 层 re-export 保持既有 import 兼容。快照是元数据+索引打包，
不是完整备份（AGENTS §6 命名约束）。"""
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path, PureWindowsPath

from applications.extensions import db
from applications.models.project import (
    Project,
    ProjectActivityLog,
    ProjectBackupRecord,
    ProjectDataset,
    ProjectExportRecord,
    ProjectMineBinding,
)
from applications.schemas.project import (
    ProjectBackupRecordSchema,
    ProjectMineBindingSchema,
)
from applications.project_hub._foundation import (
    _append_activity,
    _cleanup_storage_directory,
    _get_project_or_404,
    _json_dump,
    _json_load,
    _log_storage_cleanup_failure,
    _mark_backup_failed,
    _rollback_after_storage_failure,
    _snapshot_directory,
    _storage_key,
    _utc_timestamp,
    _write_artifact_atomic,
    dataset_ids_referenced_by_inference_jobs,
    validate_mine_bindings,
    validate_monitor_year,
    validate_project_name,
    validate_project_text_lengths,
)
from applications.project_hub.assets import imagery_has_supported_format
from applications.project_hub.index_series import INDEX_TYPES, export_for_snapshot, merge_from_snapshot
from applications.project_hub.project_storage import (
    ProjectStorageValidationError,
    resolve_project_record_file,
    snapshot_root,
    write_json_atomic,
)
from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path

LOGGER = logging.getLogger(__name__)

# 快照内容摘要（矿山数、数据登记数、指数数据…）与清单放在同一目录，列表里逐条显示给使用人：
# 迁移或恢复前就能看出这份快照带没带指数数据，不用等导进去才发现少了一块
SNAPSHOT_CONTENT_FILE = "content.json"


def _relative_storage_key(raw):
    """manifest 对外只输出 storage 相对键（契约 B）：legacy 绝对路径在根内
    则收敛为相对键（消除内部物理路径随快照下载外泄），根外异常值原样保留
    由迁移脚本报告处置。"""
    text = str(raw or "").strip()
    if not text or not Path(text).expanduser().is_absolute():
        return raw
    try:
        return Path(text).expanduser().resolve().relative_to(get_storage_root()).as_posix()
    except ValueError:
        return raw


def _serialize_internal_dataset(dataset):
    return {
        "id": dataset.id,
        "dataset_kind": dataset.dataset_kind,
        "display_name": dataset.display_name,
        "file_path": _relative_storage_key(dataset.file_path),
        "source_format": dataset.source_format,
        "mine_fid": dataset.mine_fid,
        "year_start": dataset.year_start,
        "year_end": dataset.year_end,
        "slice_config_json": _json_load(dataset.slice_config_json, {}),
    }

def _serialize_internal_export(record):
    return {
        "id": record.id,
        "format": record.format,
        "file_path": _relative_storage_key(record.file_path),
        "status": record.status,
        "request_params": _json_load(record.request_params_json, {}),
    }

def _serialize_internal_activity(activity):
    return {
        "id": activity.id,
        "event_type": activity.event_type,
        "actor": activity.actor,
        "payload": _json_load(activity.payload_json, {}),
        # 审计时间线的主数据：恢复时回写原始时间，避免整段历史被压缩到恢复时刻
        "created_at": activity.create_time.isoformat() if activity.create_time else None,
    }

def _project_manifest(project, backup_id):
    return {
        "snapshot_version": 1,
        "project_id": project.id,
        "backup_id": backup_id,
        "summary": {
            "name": project.name,
            "region": project.region,
            "manager": project.manager,
            "remark": project.remark,
            "status": project.status,
            "monitor_start_year": project.monitor_start_year,
            "monitor_end_year": project.monitor_end_year,
        },
        "mines": ProjectMineBindingSchema(many=True).dump(project.mines),
        "datasets": [_serialize_internal_dataset(dataset) for dataset in project.datasets],
        "exports": [_serialize_internal_export(record) for record in project.exports],
        "activities": [_serialize_internal_activity(activity) for activity in project.activities],
        # 光谱指数序列与来源表（2026-12-02）：它们是体积很小的业务数据，不随快照走的话
        # 迁移或恢复到别的项目后曲线会悄悄消失，只剩几条指向不存在文件的登记
        "indices": export_for_snapshot(project.id),
    }

def manifest_content_summary(manifest):
    """快照里有什么：各部分的条数；指数数据单列有数据的矿山数、指数种类和来源表份数。"""
    manifest = manifest if isinstance(manifest, dict) else {}
    indices = manifest.get("indices") if isinstance(manifest.get("indices"), dict) else {}
    index_mines = indices.get("mines") if isinstance(indices.get("mines"), dict) else {}
    present = set()
    for payload in index_mines.values():
        for key, entry in (payload.items() if isinstance(payload, dict) else []):
            if isinstance(entry, dict) and entry.get("available"):
                present.add(key)
    return {
        "mines": len(manifest.get("mines") or []),
        "datasets": len(manifest.get("datasets") or []),
        "exports": len(manifest.get("exports") or []),
        "activities": len(manifest.get("activities") or []),
        "indices": {
            "mines": len(index_mines),
            "types": [key for key in INDEX_TYPES if key in present],
            "sources": len(indices.get("sources") or []),
        },
    }


def _backup_content(record):
    """快照内容摘要：读同目录的 content.json。这项功能上线前生成的快照没有这个文件，
    按清单补算一份并落盘（只补这一次），补不出来就返回 None，不影响列表。"""
    if record.status != "completed":
        return None
    try:
        content_path = resolve_project_record_file(
            record.project_id, "snapshots", record.id, SNAPSHOT_CONTENT_FILE
        )
        if content_path.is_file():
            return json.loads(content_path.read_text(encoding="utf-8"))
        manifest_path = resolve_project_record_file(
            record.project_id, "snapshots", record.id, "manifest.json", require_exists=True
        )
        content = manifest_content_summary(json.loads(manifest_path.read_text(encoding="utf-8")))
        write_json_atomic(
            content_path, content, area="snapshots", project_id=record.project_id, record_id=record.id
        )
        return content
    except (ProjectStorageValidationError, ValueError, OSError) as exc:
        LOGGER.warning("快照内容摘要读取失败 project_id=%s backup_id=%s: %s", record.project_id, record.id, exc)
        return None


def resolve_project_backup_manifest(project_id, backup_id):
    """配置快照清单下载解析：校验记录归属与完成态，返回 (record, 落盘路径)。"""
    record = ProjectBackupRecord.query.get(backup_id)
    if record is None or record.project_id != project_id:
        raise ProjectStorageValidationError("项目配置快照不存在")
    if record.status != "completed":
        raise ValueError("快照尚未完成，无法下载")
    path = resolve_project_record_file(
        project_id, "snapshots", backup_id, "manifest.json", require_exists=True
    )
    return record, path

def create_backup(project_id, payload, actor="system"):
    if not isinstance(payload, dict):
        raise ProjectStorageValidationError("项目配置快照请求格式不合法")
    if "output_dir" in payload:
        raise ProjectStorageValidationError("不支持指定服务端输出目录，请移除 output_dir")
    if set(payload).difference({"scope"}):
        raise ProjectStorageValidationError("项目配置快照请求包含不支持字段")
    project = _get_project_or_404(project_id)
    scope = str(payload.get("scope") or "metadata_index").strip() or "metadata_index"
    if scope != "metadata_index":
        raise ProjectStorageValidationError("当前仅支持 metadata_index 项目配置快照")
    backup = ProjectBackupRecord(
        project_id=project.id,
        scope=scope,
        manifest_path="",
        status="pending",
        restorable=False,
    )
    project_identifier = project.id
    backup_id = None
    try:
        db.session.add(backup)
        db.session.flush()
        backup_id = backup.id
        manifest_key = _storage_key("projects", str(project_identifier), "snapshots", str(backup_id), "manifest.json")
        backup.manifest_path = manifest_key
        db.session.commit()
    except Exception:
        _rollback_after_storage_failure(
            "snapshots",
            project_identifier,
            backup_id,
            "initial_pending_rollback",
        )
        raise
    try:
        snapshot_root(project_identifier, backup_id)
        manifest_path = resolve_project_record_file(
            project_identifier,
            "snapshots",
            backup_id,
            "manifest.json",
        )
        manifest = _project_manifest(project, backup_id)
        write_json_atomic(
            manifest_path,
            manifest,
            area="snapshots",
            project_id=project_identifier,
            record_id=backup_id,
        )
        write_json_atomic(
            resolve_project_record_file(project_identifier, "snapshots", backup_id, SNAPSHOT_CONTENT_FILE),
            manifest_content_summary(manifest),
            area="snapshots",
            project_id=project_identifier,
            record_id=backup_id,
        )
        backup.status = "completed"
        backup.restorable = True
        _append_activity(
            project_identifier,
            "backup_created",
            {"backup_id": backup_id, "scope": scope},
            actor=actor,
            target={"type": "snapshot", "id": str(backup_id)},
        )
        db.session.commit()
    except Exception:
        _rollback_after_storage_failure(
            "snapshots",
            project_identifier,
            backup_id,
            "final_snapshot_rollback",
        )
        _cleanup_storage_directory(project_identifier, "snapshots", backup_id)
        _mark_backup_failed(project_identifier, backup_id)
        raise
    return ProjectBackupRecordSchema().dump(backup)

def list_backups(project_id):
    project = _get_project_or_404(project_id)
    records = list(project.backups)
    items = ProjectBackupRecordSchema(many=True).dump(records)
    for item, record in zip(items, records):
        item["content"] = _backup_content(record)
    return {"items": items, "count": len(records)}

def _snapshot_manifest_path(project_id, backup_id, manifest_key):
    raw_key = str(manifest_key or "").strip()
    expected_key = _storage_key(
        "projects",
        str(project_id),
        "snapshots",
        str(backup_id),
        "manifest.json",
    )
    windows_path = PureWindowsPath(raw_key)
    if (
        not raw_key
        or raw_key != expected_key
        or Path(raw_key).is_absolute()
        or windows_path.is_absolute()
        or windows_path.drive
    ):
        raise ProjectStorageValidationError("配置快照路径不合法")
    return resolve_project_record_file(
        project_id,
        "snapshots",
        backup_id,
        "manifest.json",
        require_exists=True,
    )

def _validate_backup_manifest(manifest, project_id, backup_id):
    if (
        not isinstance(manifest, dict)
        or manifest.get("snapshot_version") != 1
        or isinstance(manifest.get("project_id"), bool)
        or not isinstance(manifest.get("project_id"), int)
        or manifest.get("project_id") != project_id
        or isinstance(manifest.get("backup_id"), bool)
        or not isinstance(manifest.get("backup_id"), int)
        or manifest.get("backup_id") != backup_id
        or not isinstance(manifest.get("summary"), dict)
    ):
        raise ProjectStorageValidationError("配置快照内容不合法")
    required_fields = {
        "mines": ("mine_fid",),
        "datasets": ("dataset_kind", "display_name", "file_path"),
        "exports": ("format",),
        "activities": ("event_type",),
    }
    for section, fields in required_fields.items():
        items = manifest.get(section)
        if not isinstance(items, list):
            raise ProjectStorageValidationError("配置快照内容不合法")
        for item in items:
            if not isinstance(item, dict) or any(field not in item for field in fields):
                raise ProjectStorageValidationError("配置快照内容不合法")
    _validate_indices_section(manifest)
    try:
        validate_project_text_lengths(manifest["summary"])
    except ValueError as exc:
        raise ProjectStorageValidationError(f"配置快照内容不合法: {exc}") from exc
    return manifest

def _validate_indices_section(manifest):
    indices = manifest.get("indices")
    if indices is None:
        return
    sources = indices.get("sources") if isinstance(indices, dict) else None
    if (
        not isinstance(indices, dict)
        or not isinstance(indices.get("mines"), dict)
        or any(not isinstance(payload, dict) for payload in indices["mines"].values())
        or not isinstance(sources, list)
        or any(not isinstance(item, dict) for item in sources)
    ):
        raise ProjectStorageValidationError("配置快照内容不合法")


def _validate_import_manifest(manifest):
    """导入校验：结构同 _validate_backup_manifest，但不要求 project_id/backup_id 匹配
    （跨环境迁移时 ID 必然不同）。"""
    if (
        not isinstance(manifest, dict)
        or manifest.get("snapshot_version") != 1
        or not isinstance(manifest.get("summary"), dict)
    ):
        raise ProjectStorageValidationError("导入的配置快照内容不合法")
    required_fields = {
        "mines": ("mine_fid",),
        "datasets": ("dataset_kind", "display_name", "file_path"),
        "exports": ("format",),
        "activities": ("event_type",),
    }
    for section, fields in required_fields.items():
        items = manifest.get(section)
        if not isinstance(items, list):
            raise ProjectStorageValidationError("导入的配置快照内容不合法")
        for item in items:
            if not isinstance(item, dict) or any(field not in item for field in fields):
                raise ProjectStorageValidationError("导入的配置快照内容不合法")
    # R08 EM-08：字段值校验（名称长度、mine_fid 类型/重复、年份），失败 400 且不写库
    try:
        summary = manifest["summary"]
        validate_project_text_lengths(summary)
        if summary.get("name") is not None:
            validate_project_name(summary.get("name"))
        start = validate_monitor_year("monitor_start_year", summary.get("monitor_start_year"))
        end = validate_monitor_year("monitor_end_year", summary.get("monitor_end_year"))
        if start is not None and end is not None and start > end:
            raise ValueError("开始年份不能晚于结束年份")
        validate_mine_bindings(manifest["mines"])
    except ValueError as exc:
        raise ProjectStorageValidationError(f"导入的配置快照内容不合法: {exc}") from exc
    _validate_indices_section(manifest)
    return manifest

def _dataset_ids_referenced_by_jobs():
    """任务载荷引用的数据集 ID 集合（引用保护，与数据集删除接口同口径）。

    实现下沉到 _foundation（只取任务载荷两列）：此前这里整实体加载 InferenceJob，
    会把 result_json 大字段（生产 1.4GB）一并拉进内存，快照导入/恢复必然超时。"""
    return dataset_ids_referenced_by_inference_jobs()

def _is_local_snapshot(project_id, manifest):
    backup_id = manifest.get("backup_id")
    if manifest.get("project_id") != project_id or type(backup_id) is not int:
        return False
    try:
        _, path = resolve_project_backup_manifest(project_id, backup_id)
        return json.loads(path.read_text(encoding="utf-8")) == manifest
    except (OSError, ValueError):
        # 环境间项目和快照编号可能重复。找不到本地同内容清单时按迁移导入校验。
        return False


def _rebase_import_dataset_key(project_id, raw, storage_root):
    text = str(raw or "").strip()
    if not text:
        raise ProjectStorageValidationError("导入的数据集缺少路径")
    try:
        candidate = Path(text).expanduser()
        windows = PureWindowsPath(text)
        if ".." in candidate.parts or ".." in windows.parts:
            raise ProjectStorageValidationError("导入的数据集路径不合法")
        if candidate.is_absolute():
            candidate = candidate.resolve().relative_to(storage_root)
        elif windows.is_absolute() or windows.drive:
            raise ValueError("foreign absolute path")
    except ProjectStorageValidationError:
        raise
    except (RuntimeError, ValueError):
        raise ProjectStorageValidationError("导入的数据集路径不在本项目存储内，已拒绝") from None

    project_key = Path("projects") / str(project_id)
    parts = candidate.parts
    if parts[:1] == ("incoming",) and len(parts) >= 2:
        rebased = project_key / "inputs" / "imagery" / candidate.name
    elif parts[:1] == ("projects",) and len(parts) >= 3:
        rebased = project_key / Path(*parts[2:])
    else:
        raise ProjectStorageValidationError("导入的数据集路径不在本项目存储内，已拒绝")
    try:
        resolved = resolve_storage_path(storage_root, rebased)
        resolved.relative_to(storage_root / project_key)
    except ValueError:
        raise ProjectStorageValidationError("导入的数据集路径不合法") from None
    return rebased.as_posix()


def _is_ready_imagery(kind, source_format, key, storage_root):
    if not imagery_has_supported_format(kind, source_format, key):
        return False
    try:
        return resolve_storage_path(storage_root, key).is_file()
    except (OSError, ValueError):
        return False


def _dataset_import_plan(project_id, items, existing, referenced_ids, storage_root):
    planned = [(item, _rebase_import_dataset_key(project_id, item["file_path"], storage_root)) for item in items]
    replacement_keys = {
        (key, item.get("mine_fid"), item.get("year_start"), item.get("year_end"))
        for item, key in planned
        if _is_ready_imagery(item["dataset_kind"], item.get("source_format"), key, storage_root)
    }
    for row in existing:
        if row.id in referenced_ids or not _is_ready_imagery(
            row.dataset_kind, row.source_format, row.file_path, storage_root
        ):
            continue
        replacement_key = _rebase_import_dataset_key(project_id, row.file_path, storage_root)
        if (replacement_key, row.mine_fid, row.year_start, row.year_end) not in replacement_keys:
            raise ProjectStorageValidationError(
                "导入会使现有就绪影像不可用。请先准备目标影像文件并核对清单关联的矿山和年份"
            )
    return planned


def import_backup_manifest(project_id, manifest, actor="system"):
    """跨环境快照导入（M2 计划 §3）：上传 manifest JSON 应用到目标项目。

    与 restore_backup 的差异：ID 不匹配场景合法（只校验结构）；不覆盖目标项目
    的活动时间线（导入记一条 project_imported 事件，原 activities 仅存档不重放）；
    mines 覆盖式重建；datasets 重建为新身份并显式记录 源ID→新ID 映射（问题3：
    旧环境的引用不得视为新环境有效引用，映射随事件与导入存档可查），被任务引用
    的目标登记不随导入删除（引用保护）；exports 忽略（跨环境路径无意义）。

    项目名称保留目标项目自己的：导入是在用户新建的项目上进行的，用快照里的旧名覆盖会出现
    同名项目（2026-12-02 使用方反馈）。地区、负责人、备注、监测年份属于快照内容，照常恢复。
    """
    manifest = _validate_import_manifest(manifest)
    project = _get_project_or_404(project_id)
    if _is_local_snapshot(project.id, manifest):
        raise ProjectStorageValidationError("这是本项目的配置快照，请在快照列表选择「恢复配置」")
    storage_root = get_storage_root()
    existing = ProjectDataset.query.filter_by(project_id=project.id).all()
    referenced_dataset_ids = _dataset_ids_referenced_by_jobs()
    planned = _dataset_import_plan(
        project.id, manifest["datasets"], existing, referenced_dataset_ids, storage_root
    )
    try:
        summary = manifest["summary"]
        project.region = summary.get("region")
        project.manager = summary.get("manager")
        project.remark = summary.get("remark")
        project.monitor_start_year = summary.get("monitor_start_year")
        project.monitor_end_year = summary.get("monitor_end_year")

        # 引用保护（与数据集删除接口同口径）：目标项目被任务引用的登记不随导入删除
        retained_dataset_ids = []
        for row in existing:
            if row.id in referenced_dataset_ids:
                retained_dataset_ids.append(row.id)
            else:
                db.session.delete(row)
        ProjectMineBinding.query.filter_by(project_id=project.id).delete()
        db.session.flush()

        for item in manifest["mines"]:
            db.session.add(
                ProjectMineBinding(
                    project_id=project.id,
                    mine_fid=item["mine_fid"],
                    mine_name_snapshot=item.get("mine_name_snapshot"),
                    city_snapshot=item.get("city_snapshot"),
                    area_snapshot=item.get("area_snapshot"),
                    status_snapshot=item.get("status_snapshot"),
                    sort_order=item.get("sort_order") or 0,
                )
            )
        dataset_id_map = {}
        for item, rebased_key in planned:
            row = ProjectDataset(
                project_id=project.id,
                dataset_kind=item["dataset_kind"],
                display_name=item["display_name"],
                file_path=rebased_key,
                source_format=item.get("source_format"),
                mine_fid=item.get("mine_fid"),
                year_start=item.get("year_start"),
                year_end=item.get("year_end"),
                slice_config_json=_json_dump(item.get("slice_config_json")),
            )
            db.session.add(row)
            db.session.flush()
            source_id = item.get("id")
            if isinstance(source_id, int) and not isinstance(source_id, bool):
                dataset_id_map[str(source_id)] = row.id

        # 快照里的光谱指数序列与来源表一并带过来（只补目标项目里没有的点，不改已有的）
        indices_result = merge_from_snapshot(project.id, manifest.get("indices"))

        # 导入的 manifest 原样存档（追溯导入来源），活动只记一条事件
        import_dir = resolve_storage_path(
            storage_root, Path("projects") / str(project.id) / "imports"
        )
        import_dir.mkdir(parents=True, exist_ok=True)
        import_path = import_dir / f"manifest_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.json"
        write_json_atomic(import_path, {
            **manifest,
            "import_result": {
                "target_project_id": project.id,
                "imported_at": datetime.now().isoformat(),
                "dataset_id_map": dataset_id_map,
                "retained_dataset_ids": sorted(retained_dataset_ids),
                "indices": indices_result,
            },
        })

        _append_activity(
            project.id,
            "project_imported",
            {
                "source_project_id": manifest.get("project_id"),
                "source_backup_id": manifest.get("backup_id"),
                "mines": len(manifest["mines"]),
                "datasets": len(manifest["datasets"]),
                "dataset_id_map": dataset_id_map,
                "retained_dataset_ids": sorted(retained_dataset_ids),
                "indices": indices_result,
            },
            actor=actor,
            target={"type": "project", "id": str(project.id)},
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    # overview 装配在 service 层；延迟 import 避免循环（H3 拆分边界）
    from applications.project_hub.service import get_project_overview

    return get_project_overview(project.id)

def _restore_reconcile_mines(project, manifest_mines):
    """矿山绑定按稳定身份对齐：先按快照 id，再按 mine_fid 兜底，未列出的删除。"""
    live_bindings = {binding.id: binding for binding in project.mines}
    by_fid = {binding.mine_fid: binding for binding in project.mines}
    matched_ids = set()
    for item in manifest_mines:
        binding = None
        raw_id = item.get("id")
        if isinstance(raw_id, int) and not isinstance(raw_id, bool):
            candidate = live_bindings.get(raw_id)
            if candidate is not None:
                binding = candidate
        if binding is None:
            binding = by_fid.get(item["mine_fid"])
        if binding is None:
            binding = ProjectMineBinding(project_id=project.id)
            db.session.add(binding)
            by_fid[item["mine_fid"]] = binding
        binding.mine_fid = item["mine_fid"]
        binding.mine_name_snapshot = item.get("mine_name_snapshot")
        binding.city_snapshot = item.get("city_snapshot")
        binding.area_snapshot = item.get("area_snapshot")
        binding.status_snapshot = item.get("status_snapshot")
        binding.sort_order = item.get("sort_order") or 0
        if binding.id is not None:
            matched_ids.add(binding.id)
    for binding in live_bindings.values():
        if binding.id not in matched_ids:
            db.session.delete(binding)
    return len(manifest_mines)

def _restore_reconcile_datasets(project, manifest_datasets):
    """数据集按快照身份原位恢复；快照后被删的按原身份重建；快照后新增且未被
    任务引用的登记移除，被引用的保留（引用保护，与删除接口同口径）。"""
    referenced_dataset_ids = _dataset_ids_referenced_by_jobs()
    live_ids = {
        row_id
        for (row_id,) in db.session.query(ProjectDataset.id).filter_by(
            project_id=project.id
        )
    }
    restored_ids = set()
    for item in manifest_datasets:
        dataset_id = item["id"]
        dataset = db.session.get(ProjectDataset, dataset_id)
        if dataset is not None and dataset.project_id != project.id:
            raise ProjectStorageValidationError(
                "配置快照数据集身份与其他项目冲突，已拒绝恢复"
            )
        if dataset is None:
            dataset = ProjectDataset(id=dataset_id, project_id=project.id)
            db.session.add(dataset)
        dataset.dataset_kind = item["dataset_kind"]
        dataset.display_name = item["display_name"]
        dataset.file_path = item["file_path"]
        dataset.source_format = item.get("source_format")
        dataset.mine_fid = item.get("mine_fid")
        dataset.year_start = item.get("year_start")
        dataset.year_end = item.get("year_end")
        dataset.slice_config_json = _json_dump(item.get("slice_config_json"))
        restored_ids.add(dataset_id)
    retained_referenced = []
    for dataset_id in sorted(live_ids - restored_ids):
        if dataset_id in referenced_dataset_ids:
            retained_referenced.append(dataset_id)
        else:
            db.session.delete(db.session.get(ProjectDataset, dataset_id))
    return restored_ids, retained_referenced

def restore_backup(project_id, backup_id, actor="system"):
    """同项目配置快照恢复：按记录身份原位更新，不删表重建（问题3——重建会改变
    自增 ID，任务载荷引用与 exports/<id>/ 物理目录全部断链）。快照后新增且未被
    任务引用的数据集登记按恢复语义移除，被引用的保留；导出记录与活动时间线是
    不可变历史，恢复只追加 backup_restored 事件（问题4）。"""
    project = _get_project_or_404(project_id)
    backup = ProjectBackupRecord.query.filter_by(id=backup_id, project_id=project.id).first()
    if not backup:
        raise ValueError(f"备份不存在: {backup_id}")
    if backup.status != "completed" or not backup.restorable:
        raise ProjectStorageValidationError("配置快照不可恢复")
    try:
        manifest_path = _snapshot_manifest_path(project.id, backup.id, backup.manifest_path)
        with open(manifest_path, "r", encoding="utf-8") as handle:
            manifest = _validate_backup_manifest(json.load(handle), project.id, backup.id)
    except (OSError, json.JSONDecodeError) as exc:
        raise ProjectStorageValidationError("配置快照内容不合法") from exc

    try:
        summary = manifest["summary"]
        project.name = summary.get("name") or project.name
        project.region = summary.get("region")
        project.manager = summary.get("manager")
        project.remark = summary.get("remark")
        project.status = "active"
        project.monitor_start_year = summary.get("monitor_start_year")
        project.monitor_end_year = summary.get("monitor_end_year")
        project.deleted_at = None

        mine_count = _restore_reconcile_mines(project, manifest["mines"])

        # 旧版快照未记录数据集身份：禁止猜测关联，跳过该段（限制恢复范围）
        dataset_items = manifest["datasets"]
        has_dataset_identity = all(
            isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool)
            for item in dataset_items
        )
        skipped_sections = []
        restored_dataset_count = 0
        retained_referenced = []
        if has_dataset_identity:
            restored_ids, retained_referenced = _restore_reconcile_datasets(
                project, dataset_items
            )
            restored_dataset_count = len(restored_ids)
        elif dataset_items:
            skipped_sections.append("datasets")

        # 导出历史是不可变记录：重建会使 exports/<id>/ 物理目录与下载引用断链，
        # 恢复一律不触碰 ProjectExportRecord；审计只追加：快照内活动本就留在
        # 库中，不删除也不重放

        # 快照时有的光谱指数点，恢复后快照之后被删掉的补回来；已有的不动（口径见 index_series）
        indices_result = merge_from_snapshot(project.id, manifest.get("indices"))

        _append_activity(
            project.id,
            "backup_restored",
            {
                "backup_id": backup.id,
                "restored": {"mines": mine_count, "datasets": restored_dataset_count},
                "retained_referenced_datasets": sorted(retained_referenced),
                "skipped_sections": skipped_sections,
                "indices": indices_result,
            },
            actor=actor,
            target={"type": "snapshot", "id": str(backup.id)},
        )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    # overview 装配在 service 层；延迟 import 避免循环（H3 拆分边界）
    from applications.project_hub.service import get_project_overview

    return get_project_overview(project.id)
