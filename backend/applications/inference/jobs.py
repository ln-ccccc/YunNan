"""推理任务请求、持久化和状态更新。"""

import datetime
import json
import math
import re
import uuid
from pathlib import Path
from applications.common.utils.utc_time import to_utc_z
from applications.inference.paths import ensure_shared_output_directory


STANDALONE_JOB_KIND = "standalone_segmentation"   # 解译平台「独立地物分类」任务；没有 job_kind 的都是项目推理
MAX_STANDALONE_IMAGES = 20                         # 一次独立分类任务最多处理的图片数
STANDALONE_PREHANDLE_CHOICES = (0, 2, 4)           # 0 不处理 / 2 CLAHE / 4 锐化
STANDALONE_DENOISE_CHOICES = (0, 3, 5)             # 0 不处理 / 3 平滑 / 5 滤波
STANDALONE_OVERLAP_CHOICES = (0.0, 0.125, 0.25, 0.5)   # 切片重叠比例：0 与此前相同；>0 走 logits 中心加权融合
DEFAULT_TILE_OVERLAP = 0.5        # 请求没指定时的取值；与 inference.standalone.OVERLAP_CHOICES 保持一致（有测试对照）
_PUBLIC_REQUEST_FIELDS = (
    "project_id",
    "dataset_id",
    "mine_resource_id",
    "mine_fids",
    "year",
    "old_year",
    "new_year",
    "requested_device",
    "limit",
    "job_kind",
    "image_count",
    "display_names",
    "prehandle",
    "denoise",
    "tile_overlap",
    "roi_bbox",
)
_PRIVATE_PATH_FIELDS = {
    "file_path",
    "source_path",
    "normalized_path",
    "tile_path",
    "manifest_path",
    "output_dir",
    "output_root",
    "work_dir",
    "kml_path",
    "old_tif_path",
    "new_tif_path",
    "storage_key",
}
_DROP_PUBLIC_VALUE = object()
_URL_VALUE = re.compile(r"(?i)\b(?:https?|ftp)://[^\s]+")
_ABSOLUTE_PATH_VALUE = re.compile(r"(?<![A-Za-z0-9+.\-])(?:[A-Za-z]:[\\/]|[\\/]{1,2})")
# 可以对外返回的站内结果地址：项目推理成果图、独立地物分类成果（均为后端受登录保护的下载路由）
_PUBLIC_RESULT_URL = re.compile(
    r"^/api/(?:projects/[1-9]\d*/outputs/inference/[1-9]\d*/[A-Za-z0-9._+\-]+"
    r"|analysis/standalone_output/[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}/[A-Za-z0-9_\-]+(?:/[A-Za-z0-9._+\-]+)?)$"
)


def _is_within(path_obj, root_obj):
    try:
        path_obj.relative_to(root_obj)
        return True
    except ValueError:
        return False


def _resolve_existing_input(value, allowed_roots, field_name):
    if not value:
        raise ValueError(f"缺少 {field_name}")
    path_obj = Path(value).expanduser().resolve()
    if not path_obj.exists():
        raise FileNotFoundError(f"{field_name} 不存在: {path_obj}")
    roots = [Path(root).expanduser().resolve() for root in allowed_roots]
    if not any(_is_within(path_obj, root) for root in roots):
        raise ValueError(f"{field_name} 不在允许目录中: {path_obj}")
    return str(path_obj)


def _normalize_requested_device(value):
    requested = str(value or "auto").strip().lower()
    if requested == "cpu":
        return "cpu"
    if requested in {"auto", "cuda"} or requested.startswith("cuda:"):
        return "auto"
    raise ValueError(f"不支持的推理设备: {value}")


def normalize_job_request(payload, *, allowed_roots, allowed_output_roots=None):
    source = dict(payload or {})
    old_tif_path = _resolve_existing_input(source.get("old_tif_path"), allowed_roots, "old_tif_path")
    new_tif_path = _resolve_existing_input(
        source.get("new_tif_path") or old_tif_path,
        allowed_roots,
        "new_tif_path",
    )
    result = {
        "old_tif_path": old_tif_path,
        "new_tif_path": new_tif_path,
        "requested_device": _normalize_requested_device(source.get("device") or source.get("requested_device")),
        "limit": max(0, int(source.get("limit") or 0)),
        "year": str(source.get("year") or ""),
        "old_year": str(source.get("old_year") or ""),
        "new_year": str(source.get("new_year") or ""),
    }
    if source.get("project_id") not in (None, ""):
        result["project_id"] = int(source["project_id"])
    if source.get("dataset_id") not in (None, ""):
        dataset_id = int(source["dataset_id"])
        if dataset_id <= 0:
            raise ValueError("dataset_id 必须是正整数")
        result["dataset_id"] = dataset_id
    if source.get("mine_resource_id") not in (None, ""):
        result["mine_resource_id"] = int(source["mine_resource_id"])
    if source.get("mine_fids") is not None:
        try:
            mine_fids = sorted({int(fid) for fid in source.get("mine_fids") or []})
        except (TypeError, ValueError) as exc:
            raise ValueError("mine_fids 必须是正整数列表") from exc
        if any(fid <= 0 for fid in mine_fids):
            raise ValueError("mine_fids 必须是正整数")
        result["mine_fids"] = mine_fids
    if source.get("kml_path"):
        result["kml_path"] = _resolve_existing_input(source["kml_path"], allowed_roots, "kml_path")
    if source.get("output_root"):
        output_path = Path(source["output_root"]).expanduser().resolve()
        output_roots = [
            Path(root).expanduser().resolve()
            for root in (allowed_output_roots if allowed_output_roots is not None else allowed_roots)
        ]
        if not any(_is_within(output_path, root) for root in output_roots):
            raise ValueError(f"output_root 不在允许目录中: {output_path}")
        result["output_root"] = str(output_path)
    return result


def _display_name(value, fallback):
    """历史记录里显示的名字：只取文件名部分，去掉控制字符，限长。"""
    from pathlib import Path as _Path

    text = str(value or "").replace("\\", "/").rsplit("/", 1)[-1]
    text = "".join(ch for ch in text if ch.isprintable()).strip()
    return (text or fallback)[:120]


def normalize_standalone_request(payload, *, upload_root, output_root):
    """独立地物分类任务的请求：只接受上传目录里的影像，参数只有增强/降噪两个开关。

    与项目推理（normalize_job_request）分开：这里没有矿山、KML 和年份，成果也不进项目存储。
    """
    source = dict(payload or {})
    raw_images = source.get("image_paths") or []
    if not isinstance(raw_images, list) or not raw_images:
        raise ValueError("缺少影像")
    if len(raw_images) > MAX_STANDALONE_IMAGES:
        raise ValueError(f"一次最多处理 {MAX_STANDALONE_IMAGES} 幅影像")
    upload_root = Path(upload_root).expanduser().resolve()
    image_paths = []
    for value in raw_images:
        if not value:
            raise ValueError("影像路径为空")
        path_obj = Path(str(value)).expanduser().resolve()
        if not path_obj.is_file():
            raise FileNotFoundError("影像文件不存在")
        if not _is_within(path_obj, upload_root):
            raise ValueError("影像路径不在上传目录中")
        image_paths.append(str(path_obj))
    prehandle = source.get("prehandle", 0)
    denoise = source.get("denoise", 0)
    if prehandle not in STANDALONE_PREHANDLE_CHOICES or denoise not in STANDALONE_DENOISE_CHOICES:
        raise ValueError("增强/降噪参数只支持 0、2、4 与 0、3、5")
    try:
        raw_overlap = source.get("tile_overlap")
        tile_overlap = float(DEFAULT_TILE_OVERLAP if raw_overlap in (None, "") else raw_overlap)
    except (TypeError, ValueError):
        tile_overlap = -1.0
    if tile_overlap not in STANDALONE_OVERLAP_CHOICES:
        raise ValueError(f"切片重叠比例只支持 {STANDALONE_OVERLAP_CHOICES}")
    roi_bbox = normalize_roi_bbox(source.get("roi_bbox"))
    if roi_bbox is not None and len(image_paths) != 1:
        raise ValueError("自定义解译区域只支持单幅影像")
    raw_names = source.get("display_names") or []
    if not isinstance(raw_names, list):
        raw_names = []
    display_names = [
        _display_name(raw_names[index] if index < len(raw_names) else None, Path(path).name)
        for index, path in enumerate(image_paths)
    ]
    # 后端先建成果根目录，之后由推理 Worker 往里写：属主必须对齐卷根（见 ensure_shared_output_directory）
    output_path = ensure_shared_output_directory(output_root)
    return {
        "job_kind": STANDALONE_JOB_KIND,
        "image_paths": image_paths,
        "image_count": len(image_paths),
        "display_names": display_names,
        "prehandle": int(prehandle),
        "denoise": int(denoise),
        "tile_overlap": tile_overlap,
        "roi_bbox": roi_bbox,
        "year": str(source.get("year") or ""),
        "requested_device": _normalize_requested_device(source.get("device") or source.get("requested_device")),
        "output_root": str(output_path),
        # 任务超时按影像规模估算时读的是 old_tif_path，这里指向第一幅影像
        "old_tif_path": image_paths[0],
        "new_tif_path": image_paths[0],
    }


def normalize_roi_bbox(value):
    """自定义解译区域：WGS84 外包框 [西经, 南纬, 东经, 北纬]。没给返回 None；格式或范围不对报 ValueError。"""
    bad = "自定义解译区域应为 [西经, 南纬, 东经, 北纬]"
    if value in (None, "", [], ()):
        return None
    if isinstance(value, (str, bytes, dict)) or not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError(bad)
    if any(isinstance(item, bool) for item in value):
        raise ValueError(bad)
    try:
        west, south, east, north = (float(item) for item in value)
    except (TypeError, ValueError):
        raise ValueError(bad) from None
    if not all(math.isfinite(item) for item in (west, south, east, north)):
        raise ValueError(bad)
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise ValueError("自定义解译区域的经纬度范围无效（需 西经<东经、南纬<北纬）")
    return [round(west, 7), round(south, 7), round(east, 7), round(north, 7)]


def _database_dependencies():
    from applications.extensions import db
    from applications.models.inference_job import InferenceJob

    return db, InferenceJob


def publish_worker_capability(worker_id, resolution):
    from applications.extensions import db
    from applications.models.inference_job import InferenceWorkerState

    state = InferenceWorkerState.query.filter_by(worker_id=str(worker_id)).first()
    if state is None:
        state = InferenceWorkerState(worker_id=str(worker_id))
        db.session.add(state)
    state.requested_device = resolution.requested
    state.effective_device = resolution.effective
    state.fallback_reason = resolution.fallback_reason
    state.warnings_json = json.dumps(list(resolution.warnings), ensure_ascii=False)
    state.gpu_name = getattr(resolution, "gpu_name", None)
    state.compute_capability = getattr(resolution, "compute_capability", None)
    state.update_time = datetime.datetime.now()
    db.session.commit()
    return state


def get_latest_worker_capability():
    from applications.models.inference_job import InferenceWorkerState

    return InferenceWorkerState.query.order_by(InferenceWorkerState.update_time.desc()).first()


def serialize_worker_capability(state):
    if state is None:
        return {
            "worker_status": "unavailable",
            "requested_device": None,
            "effective_device": None,
            "fallback_reason": None,
            "warnings": ["推理 Worker 尚未报告运行时能力"],
            "gpu_name": None,
            "compute_capability": None,
            "updated_at": None,
        }
    warnings = _loads(state.warnings_json, [])
    worker_status = "ready"
    if state.update_time and (datetime.datetime.now() - state.update_time).total_seconds() > 90:
        worker_status = "stale"
        warnings.append("推理 Worker 心跳已超过 90 秒未更新")
    return {
        "worker_status": worker_status,
        "worker_id": state.worker_id,
        "requested_device": state.requested_device,
        "effective_device": state.effective_device,
        "fallback_reason": state.fallback_reason,
        "warnings": warnings,
        "gpu_name": state.gpu_name,
        "compute_capability": state.compute_capability,
        "updated_at": to_utc_z(state.update_time),
    }


def _loads(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _contains_absolute_path(value):
    if not isinstance(value, str):
        return False
    normalized = value.strip()
    if not normalized:
        return False
    if _PUBLIC_RESULT_URL.fullmatch(normalized):
        return False
    if _URL_VALUE.search(normalized):
        return True
    if "file:" in normalized.casefold():
        return True
    return bool(_ABSOLUTE_PATH_VALUE.search(normalized))


def _sanitize_public_value(value):
    if isinstance(value, dict):
        result = {}
        for key, nested_value in value.items():
            if str(key).strip().casefold() in _PRIVATE_PATH_FIELDS:
                continue
            sanitized = _sanitize_public_value(nested_value)
            if sanitized is not _DROP_PUBLIC_VALUE:
                result[key] = sanitized
        return result
    if isinstance(value, (list, tuple)):
        result = []
        for item in value:
            sanitized = _sanitize_public_value(item)
            if sanitized is not _DROP_PUBLIC_VALUE:
                result.append(sanitized)
        return result
    if _contains_absolute_path(value):
        return _DROP_PUBLIC_VALUE
    return value


def _serialize_public_request(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for field_name in _PUBLIC_REQUEST_FIELDS:
        if field_name not in value:
            continue
        sanitized = _sanitize_public_value(value[field_name])
        if sanitized is not _DROP_PUBLIC_VALUE:
            result[field_name] = sanitized
    return result


def _serialize_public_error(job):
    if not job.error_code and not job.error_message:
        return None
    code = _sanitize_public_value(job.error_code)
    message = _sanitize_public_value(job.error_message)
    if code is _DROP_PUBLIC_VALUE:
        code = "INFERENCE_FAILED"
    if message is _DROP_PUBLIC_VALUE:
        message = "推理任务执行失败，请查看服务端日志"
    return {"code": code, "message": message}


def serialize_job(job):
    warnings = _sanitize_public_value(_loads(job.warnings_json, []))
    result = _sanitize_public_value(_loads(job.result_json, None))
    return {
        "id": job.id,
        "project_id": job.project_id,
        "status": job.status,
        "requested_device": job.requested_device,
        "effective_device": job.effective_device,
        "fallback_reason": job.fallback_reason,
        "warnings": [] if warnings is _DROP_PUBLIC_VALUE else warnings,
        "progress": {"current": job.progress_current or 0, "total": job.progress_total or 0},
        "request": _serialize_public_request(_loads(job.request_payload_json, {})),
        "result": None if result is _DROP_PUBLIC_VALUE else result,
        "error": _serialize_public_error(job),
        "cancel_requested": bool(job.cancel_requested),
        "create_time": to_utc_z(job.create_time),
        "started_at": to_utc_z(job.started_at),
        "finished_at": to_utc_z(job.finished_at),
    }


def create_job(request_payload):
    db, InferenceJob = _database_dependencies()
    job = InferenceJob(
        id=str(uuid.uuid4()),
        project_id=request_payload.get("project_id"),
        status="queued",
        requested_device=request_payload.get("requested_device", "auto"),
        request_payload_json=json.dumps(request_payload, ensure_ascii=False),
    )
    db.session.add(job)
    db.session.commit()
    return job


def get_job(job_id):
    _, InferenceJob = _database_dependencies()
    return InferenceJob.query.filter_by(id=str(job_id)).first()


def request_job_cancel(job):
    db, _ = _database_dependencies()
    now = datetime.datetime.now()
    if job.status == "queued":
        job.status = "cancelled"
        job.cancel_requested = True
        job.finished_at = now
    elif job.status == "running":
        job.cancel_requested = True
    db.session.commit()
    return job


def claim_next_job(worker_id):
    db, InferenceJob = _database_dependencies()
    while True:
        candidate = InferenceJob.query.filter_by(status="queued").order_by(InferenceJob.create_time.asc()).first()
        if candidate is None:
            # REPEATABLE READ 下读事务不结束，新插入的 queued 行对当前快照不可见：
            # 空转轮询必须 rollback 释放快照，否则任务要等下一次 commit（30s 心跳）
            # 才被"看见"，端到端被抬高一个心跳周期
            db.session.rollback()
            return None
        now = datetime.datetime.now()
        changed = InferenceJob.query.filter_by(id=candidate.id, status="queued").update(
            {
                "status": "running",
                "worker_id": str(worker_id),
                "started_at": now,
                "update_time": now,
            },
            synchronize_session=False,
        )
        db.session.commit()
        if changed:
            return InferenceJob.query.filter_by(id=candidate.id).first()


def recover_abandoned_jobs(worker_host, current_worker_id):
    """将同一容器中上一个 Worker 进程遗留的运行任务置为可诊断失败。

    回收仅在进程启动、首次认领之前调用：此刻本进程名下不可能有 running 任务，
    同主机前缀（含与本进程同 id 的任务，worker 作为容器入口进程时 PID 恒为 1，
    重启前后 worker_id 完全相同）的 running 任务一律属于已死的前任进程。
    """
    db, InferenceJob = _database_dependencies()
    now = datetime.datetime.now()
    changed = InferenceJob.query.filter(
        InferenceJob.status == "running",
        InferenceJob.worker_id.like(f"{worker_host}:%"),
    ).update(
        {
            "status": "failed",
            "error_code": "WORKER_RESTARTED",
            "error_message": "推理 Worker 进程已重启，原运行任务无法安全续跑",
            "finished_at": now,
            "update_time": now,
        },
        synchronize_session=False,
    )
    db.session.commit()
    return changed


def update_job_progress(job, current, total):
    db, _ = _database_dependencies()
    job.progress_current = max(0, int(current or 0))
    job.progress_total = max(0, int(total or 0))
    db.session.commit()


def refresh_job(job):
    db, _ = _database_dependencies()
    # 与 claim_next_job 同理：refresh 的 SELECT 也发生在当前读事务内，
    # 旧快照下 cancel_requested 等外部更新不可见（取消延迟最多一个心跳周期），
    # 先 rollback 结束读事务再刷新
    db.session.rollback()
    db.session.refresh(job)
    return job


def set_job_workdir(job, work_dir):
    db, _ = _database_dependencies()
    job.work_dir = str(Path(work_dir).resolve())
    db.session.commit()


def finish_job(
    job,
    *,
    status,
    result=None,
    effective_device=None,
    fallback_reason=None,
    warnings=(),
    error_code=None,
    error_message=None,
):
    from applications.inference.status import validate_job_transition

    db, _ = _database_dependencies()
    validate_job_transition(job.status, status)
    job.status = status
    job.result_json = json.dumps(result, ensure_ascii=False) if result is not None else None
    job.effective_device = effective_device
    job.fallback_reason = fallback_reason
    job.warnings_json = json.dumps(list(warnings), ensure_ascii=False)
    job.error_code = error_code
    job.error_message = error_message
    job.finished_at = datetime.datetime.now()
    db.session.commit()
    return job
