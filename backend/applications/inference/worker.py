"""持久化推理任务 Worker。"""

import errno
import gc
import json
import logging
import os
import shutil
import socket
import time
from pathlib import Path
from types import SimpleNamespace


logger = logging.getLogger(__name__)

# SIGKILL/断电下任务暂存目录不会被正常清理（run_job 的成功清理与失败
# keep_failed_workdir 都走不到），单任务可达 GB 级；江西 3e82f47 同款：
# worker 启动时按目录 mtime 清扫超龄残留。24h 阈值保证不影响活跃任务
# （长任务超时上限 1h + 余量）。
STALE_WORKDIR_MAX_AGE_SECONDS = 24 * 3600


# 发布目录权限类失败的 errno 集合（2026-11-18 验收 D-02）
_PUBLISH_PERM_ERRNOS = frozenset({errno.EACCES, errno.EPERM, errno.EROFS})


def _classify_publish_error(error):
    """发布阶段权限类失败单列错误码（2026-11-18 验收 D-02）：此前权限失败落入
    GPU_INFERENCE_FAILED，误导为模型/GPU 故障。返回 None 交回原分类。"""
    if isinstance(error, PermissionError):
        return "PUBLISH_DIR_NOT_WRITABLE"
    if isinstance(error, OSError) and getattr(error, "errno", None) in _PUBLISH_PERM_ERRNOS:
        return "PUBLISH_DIR_NOT_WRITABLE"
    return None


def sweep_stale_workdirs(runtime_root, max_age_seconds=STALE_WORKDIR_MAX_AGE_SECONDS):
    """删除 runtime_root 下 mtime 超龄的暂存目录，返回被删除的目录名列表。"""
    root = Path(runtime_root)
    if not root.is_dir():
        return []
    removed = []
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        try:
            age = time.time() - entry.stat().st_mtime
        except OSError:
            continue
        if age >= max_age_seconds:
            shutil.rmtree(entry, ignore_errors=True)
            removed.append(entry.name)
    return removed


def _default_model_forward_runner(model):
    import numpy as np
    from mmseg.apis import inference_model

    sample = np.zeros((512, 512, 3), dtype=np.uint8)
    result = inference_model(model, sample)
    mask = result.pred_sem_seg.data
    if tuple(mask.shape[-2:]) != (512, 512):
        raise RuntimeError(f"模型 smoke 输出尺寸异常: {tuple(mask.shape)}")


def run_model_forward_smoke_test(model, *, inference_runner=None):
    runner = inference_runner or _default_model_forward_runner
    try:
        runner(model)
    except Exception as error:
        raise RuntimeError(f"model forward smoke failed: {error}") from error


def _real_cpu_memory_guard(device):
    from applications.inference.device import ensure_host_memory_for_cpu_model

    ensure_host_memory_for_cpu_model()


def _default_model_loader(device):
    from applications.interface.mmseg_inference_caller import get_model_paths
    from applications.interface.mmseg_segmentation import load_model

    config_path, checkpoint_path = get_model_paths(
        "cc-ln/CUGRS",
        require_inference_checkpoint=True,
    )
    return load_model(config_path, checkpoint_path, device=device)


def _default_inference_fn(
    model,
    *,
    input_dir,
    output_dir,
    file_names,
    progress_callback=None,
    should_cancel=None,
    batch_size=1,
):
    from applications.interface.mmseg_segmentation import run_inference_with_model

    return run_inference_with_model(
        model,
        input_dir=input_dir,
        output_dir=output_dir,
        file_names=file_names,
        progress_callback=progress_callback,
        should_cancel=should_cancel,
        batch_size=batch_size,
    )


def _default_standalone_runner(*, payload, work_dir, tile_runner, logits_runner=None):
    from applications.inference.standalone import DEFAULT_TILE_OVERLAP, run_standalone_segmentation

    return run_standalone_segmentation(
        image_paths=payload["image_paths"],
        prehandle=payload.get("prehandle", 0),
        denoise=payload.get("denoise", 0),
        device=payload.get("device") or "auto",
        work_dir=work_dir,
        tile_runner=tile_runner,
        tile_overlap=float(payload["tile_overlap"]) if payload.get("tile_overlap") is not None else DEFAULT_TILE_OVERLAP,
        logits_runner=logits_runner,
        roi_bbox=payload.get("roi_bbox"),
    )


def _is_standalone_job(payload):
    # 本模块按约定不顶层导入 applications 包（既有测试把它当独立脚本加载）
    if not payload or payload.get("job_kind") is None:
        return False
    from applications.inference.jobs import STANDALONE_JOB_KIND

    return payload.get("job_kind") == STANDALONE_JOB_KIND


def run_loaded_mmseg_tiles(
    *,
    model,
    inference_fn,
    data_path,
    out_dir,
    file_names,
    progress_callback=None,
    should_cancel=None,
    batch_size=1,
    **_,
):
    details = inference_fn(
        model,
        input_dir=data_path,
        output_dir=out_dir,
        file_names=file_names,
        progress_callback=progress_callback,
        should_cancel=should_cancel,
        batch_size=batch_size,
    )
    results = {item.get("input_name"): item for item in details.get("results", [])}
    failed_tiles = []
    tile_errors = {}
    for tile_name in file_names:
        item = results.get(tile_name)
        if item is None:
            failed_tiles.append(tile_name)
            tile_errors[tile_name] = "推理 Worker 未返回该瓦片结果"
        elif item.get("status") != "success":
            failed_tiles.append(tile_name)
            tile_errors[tile_name] = item.get("error") or "未知推理错误"
    return failed_tiles, tile_errors


def estimate_inference_timeout_seconds(base_seconds, tiles):
    """512 网格切片数 → 任务超时秒数（移植江西 2026-09-19 口径）。

    切片数 × 单片 3 秒 × 2 倍裕量（图斑模式实际瓦片数是网格子集，此值为
    上界，宁高估不误杀），夹在配置基线与 4 小时之间——只增不减：运维经
    INFERENCE_JOB_TIMEOUT_SECONDS 抬高基线始终生效。
    """
    if base_seconds <= 0:
        return base_seconds
    return max(int(base_seconds), min(14400, int(tiles) * 2 * 3))


class InferenceWorker:
    def __init__(
        self,
        *,
        device_resolver=None,
        model_loader=None,
        model_smoke_test=None,
        inference_fn=None,
        pipeline_runner=None,
        project_result_publisher=None,
        job_store=None,
        runtime_root=None,
        requested_device="auto",
        gpu_device=0,
        allow_cpu_fallback=True,
        keep_failed_workdir=True,
        job_timeout_seconds=3600,
        poll_interval=1.0,
        worker_id=None,
        inference_batch_size=1,
        cpu_model_memory_guard=None,
        standalone_runner=None,
        standalone_result_publisher=None,
    ):
        if job_store is None:
            from applications.inference import jobs as job_store
        if pipeline_runner is None:
            from applications.kml_roi.pipeline import run_kml_roi_pipeline as pipeline_runner

        self.device_resolver = device_resolver
        # 独立地物分类（解译平台）：与项目推理共用同一个常驻模型和 tile_runner
        self.standalone_runner = standalone_runner or _default_standalone_runner
        self.standalone_result_publisher = standalone_result_publisher
        # CPU 加载前宿主内存预检（可注入便于测试；真实实现见 device 模块）
        self.cpu_model_memory_guard = cpu_model_memory_guard or _real_cpu_memory_guard
        self.model_loader = model_loader or _default_model_loader
        self.model_smoke_test = model_smoke_test or run_model_forward_smoke_test
        self.inference_fn = inference_fn or _default_inference_fn
        self.pipeline_runner = pipeline_runner
        self.project_result_publisher = project_result_publisher
        self.job_store = job_store
        self.runtime_root = Path(runtime_root or Path.cwd() / "runtime" / "inference_jobs").resolve()
        self.requested_device = requested_device
        self.gpu_device = int(gpu_device)
        self.allow_cpu_fallback = bool(allow_cpu_fallback)
        self.keep_failed_workdir = bool(keep_failed_workdir)
        self.job_timeout_seconds = max(0, int(job_timeout_seconds or 0))
        self.poll_interval = float(poll_interval)
        try:
            self.inference_batch_size = max(1, int(inference_batch_size or 1))
        except (TypeError, ValueError):
            self.inference_batch_size = 1
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}"
        self.resolution = None
        self.model = None
        self.cpu_model = None
        self.active_job = None
        self.job_deadline = None
        self._effective_job_timeout_seconds = 0

    def initialize(self):
        if self.model is not None:
            return self.resolution

        if self.device_resolver is None:
            from applications.inference.device import DeviceResolver, run_mmcv_cuda_smoke_test

            loaded = {}

            def load_smoke_test(device):
                run_mmcv_cuda_smoke_test(device)
                model = self.model_loader(device)
                self.model_smoke_test(model)
                loaded["model"] = model

            resolver = DeviceResolver(smoke_test=load_smoke_test)
            self.resolution = resolver.resolve(
                requested=self.requested_device,
                gpu_device=self.gpu_device,
                allow_cpu_fallback=self.allow_cpu_fallback,
            )
            self.model = loaded.get("model")
            if self.model is None:
                self._guard_cpu_model_memory(self.resolution.effective)
                self.model = self.model_loader(self.resolution.effective)
                self.model_smoke_test(self.model)
        else:
            self.resolution = self.device_resolver.resolve(
                requested=self.requested_device,
                gpu_device=self.gpu_device,
                allow_cpu_fallback=self.allow_cpu_fallback,
            )
            self._guard_cpu_model_memory(self.resolution.effective)
            self.model = self.model_loader(self.resolution.effective)
        if self.resolution.effective == "cpu":
            self.cpu_model = self.model
        if hasattr(self.job_store, "publish_worker_capability"):
            self.job_store.publish_worker_capability(self.worker_id, self.resolution)
        return self.resolution

    def _tile_runner(self, **kwargs):
        total = len(kwargs.get("file_names") or [])
        if hasattr(self.job_store, "publish_worker_capability"):
            self.job_store.publish_worker_capability(self.worker_id, self.resolution)
        if hasattr(self.job_store, "update_job_progress"):
            self.job_store.update_job_progress(self.active_job, 0, total)

        def progress_callback(current, progress_total):
            if hasattr(self.job_store, "update_job_progress"):
                self.job_store.update_job_progress(self.active_job, current, progress_total)
            if hasattr(self.job_store, "publish_worker_capability"):
                self.job_store.publish_worker_capability(self.worker_id, self.resolution)

        def should_cancel():
            if self.job_deadline is not None and time.monotonic() >= self.job_deadline:
                raise RuntimeError("INFERENCE_TIMEOUT")
            if hasattr(self.job_store, "refresh_job"):
                self.job_store.refresh_job(self.active_job)
            return bool(self.active_job.cancel_requested)

        return run_loaded_mmseg_tiles(
            model=self.model,
            inference_fn=self.inference_fn,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
            batch_size=self.inference_batch_size,
            **kwargs,
        )

    def _logits_runner(self, *, model_dir, names, progress_offset=0, progress_total=None):
        """独立地物分类的重叠切片融合用：逐片给出 logits（同一个常驻模型、同一套加载与前向）。
        进度按整幅影像计：每条行带调用一次，progress_offset 是此前已完成的片数。"""
        from applications.interface.mmseg_segmentation import run_logits_with_model

        total = progress_total if progress_total is not None else len(names)
        if hasattr(self.job_store, "publish_worker_capability"):
            self.job_store.publish_worker_capability(self.worker_id, self.resolution)
        if hasattr(self.job_store, "update_job_progress"):
            self.job_store.update_job_progress(self.active_job, progress_offset, total)

        def progress_callback(current, _band_total):
            if hasattr(self.job_store, "update_job_progress"):
                self.job_store.update_job_progress(self.active_job, progress_offset + current, total)
            if hasattr(self.job_store, "publish_worker_capability"):
                self.job_store.publish_worker_capability(self.worker_id, self.resolution)

        def should_cancel():
            if self.job_deadline is not None and time.monotonic() >= self.job_deadline:
                raise RuntimeError("INFERENCE_TIMEOUT")
            if hasattr(self.job_store, "refresh_job"):
                self.job_store.refresh_job(self.active_job)
            return bool(self.active_job.cancel_requested)

        return run_logits_with_model(
            model=self.model,
            input_dir=str(model_dir),
            file_names=list(names),
            should_cancel=should_cancel,
            progress_callback=progress_callback,
        )

    def _cancel_requested_now(self, job):
        """跨进程读最新取消标志：刷新 ORM 对象后读取（与 should_cancel 同模式）。"""
        if hasattr(self.job_store, "refresh_job"):
            self.job_store.refresh_job(job)
        return bool(job.cancel_requested)

    def _guard_cpu_model_memory(self, device):
        """CPU 模型加载前置校验宿主可用内存（8GB 宿主 GPU 常驻时实测必败，
        前置拒绝省去整段冷加载时长；详见 device.ensure_host_memory_for_cpu_model）"""
        if not str(device).startswith("cpu"):
            return
        self.cpu_model_memory_guard(device)

    @staticmethod
    def _is_cuda_oom_summary(summary):
        errors = (summary or {}).get("tile_errors") or {}
        return any("out of memory" in str(message).lower() for message in errors.values())

    def _switch_to_cpu_after_oom(self):
        self.model = None
        # 先替换 resolution 再加载 CPU 模型：若加载本身因宿主内存耗尽失败，
        # 归因与能力上报不能仍停留在 cuda（否则失败被误记 GPU 问题）
        warning = "CUDA 显存不足，已回退 CPU 并重试当前任务"
        self.resolution = SimpleNamespace(
            requested=self.resolution.requested,
            effective="cpu",
            fallback_reason="CUDA_OUT_OF_MEMORY",
            warnings=tuple(self.resolution.warnings) + (warning,),
        )
        if hasattr(self.job_store, "publish_worker_capability"):
            self.job_store.publish_worker_capability(self.worker_id, self.resolution)
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError as error:
            logger.debug("当前进程无 Torch，跳过 CUDA 缓存清理: %s", error)
        except Exception as error:
            logger.warning("CUDA 缓存清理失败，继续加载 CPU 模型: %s", error)
        if self.cpu_model is None:
            self._guard_cpu_model_memory("cpu")
            self.cpu_model = self.model_loader("cpu")
        self.model = self.cpu_model

    def _record_project_failure_audit(self, payload, job, error_code, error_message):
        """项目任务失败的审计事件（走项目域公共服务函数；审计故障不影响失败终态）。"""
        project_id = payload.get("project_id")
        if project_id in (None, ""):
            return
        try:
            from applications.project_hub._foundation import record_inference_failure

            record_inference_failure(
                project_id,
                payload={
                    "inference_job_id": str(job.id),
                    "mine_fids": payload.get("mine_fids") or [],
                    "year": payload.get("year"),
                    "error_code": error_code,
                    "error_message": str(error_message or "")[:200],
                },
            )
        except Exception:
            logger.warning(
                "推理失败审计事件写入失败（不影响任务终态）: job=%s",
                job.id,
                exc_info=True,
            )

    def _run_pipeline(self, payload, work_dir):
        if _is_standalone_job(payload):
            return self.standalone_runner(
                payload=payload, work_dir=work_dir, tile_runner=self._tile_runner, logits_runner=self._logits_runner)
        is_project_job = payload.get("project_id") not in (None, "")
        return self.pipeline_runner(
            old_tif=Path(payload["old_tif_path"]),
            new_tif=Path(payload["new_tif_path"]),
            kml_path=Path(payload["kml_path"]),
            output_root=(work_dir / "staged_outputs") if is_project_job else Path(payload["output_root"]),
            work_dir=work_dir,
            model_id="cc-ln/CUGRS",
            device=self.resolution.effective,
            limit=payload.get("limit", 0),
            keep_workdir=is_project_job,
            year=payload.get("year") or None,
            old_year=payload.get("old_year") or None,
            new_year=payload.get("new_year") or None,
            selected_fids=payload.get("mine_fids") or None,
            tile_runner=self._tile_runner,
        )

    def _job_timeout_for(self, payload):
        """任务级超时按影像规模放宽（移植江西 2026-09-19）。

        GB 级影像的图斑裁剪+推理远超 1 小时兜底时限，曾被 deadline 误杀。
        影像读不出（损坏/占位）时回落配置值，由推理本身给出更准确的错误。
        """
        base = self.job_timeout_seconds
        if base <= 0:
            return base
        try:
            import rasterio

            with rasterio.open(payload.get("old_tif_path")) as src:
                tiles = ((src.height + 511) // 512) * ((src.width + 511) // 512)
            return estimate_inference_timeout_seconds(base, tiles)
        except Exception:
            return base

    def run_job(self, job):
        if self.model is None:
            try:
                self.initialize()
            except Exception as error:
                # 预检类异常（如 INSUFFICIENT_HOST_MEMORY_FOR_CPU）带语义码，
                # 直接落任务失败终态；其余初始化异常维持原上抛语义
                if getattr(error, "code", None):
                    return self.job_store.finish_job(
                        job,
                        status="failed",
                        error_code=error.code,
                        error_message=str(error),
                    )
                raise
        if job.cancel_requested:
            return self.job_store.finish_job(job, status="cancelled")

        try:
            payload = json.loads(job.request_payload_json)
        except (TypeError, ValueError) as exc:
            return self.job_store.finish_job(
                job,
                status="failed",
                error_code="PAYLOAD_INVALID",
                error_message=f"任务载荷不是合法 JSON：{exc}",
            )
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        work_dir = self.runtime_root / str(job.id)
        try:
            work_dir.mkdir(exist_ok=False)
        except FileExistsError:
            # 保守拒绝：残留目录可能来自上次异常退出，也可能是活跃任务的运行目录；
            # 不做静默清理，交由人工排查，worker 本身继续服务后续任务
            return self.job_store.finish_job(
                job,
                status="failed",
                error_code="WORKDIR_CONFLICT",
                error_message=f"任务运行目录已存在：{work_dir}",
            )
        if hasattr(self.job_store, "set_job_workdir"):
            self.job_store.set_job_workdir(job, work_dir)

        self.active_job = job
        process_resolution = self.resolution
        process_model = self.model
        restore_process_device = False
        effective_job_timeout = self._job_timeout_for(payload) if self.job_timeout_seconds > 0 else 0
        self.job_deadline = (
            time.monotonic() + effective_job_timeout
            if self.job_timeout_seconds > 0
            else None
        )
        # 报文用有效死线（瓦片估算可抬高到基线之上），避免"配置 3600 实跑 7200"的误导
        self._effective_job_timeout_seconds = effective_job_timeout
        try:
            is_project_job = payload.get("project_id") not in (None, "")
            is_standalone_job = _is_standalone_job(payload)
            if payload.get("requested_device") == "cpu" and self.resolution.effective != "cpu":
                restore_process_device = True
                self.resolution = SimpleNamespace(
                    requested="cpu",
                    effective="cpu",
                    fallback_reason=None,
                    warnings=(),
                )
                if self.cpu_model is None:
                    self._guard_cpu_model_memory("cpu")
                    self.cpu_model = self.model_loader("cpu")
                self.model = self.cpu_model
            summary = self._run_pipeline(payload, work_dir)
            if (
                self.resolution.effective.startswith("cuda")
                and self.allow_cpu_fallback
                and self._is_cuda_oom_summary(summary)
            ):
                self._switch_to_cpu_after_oom()
                fallback_work_dir = self.runtime_root / f"{job.id}-cpu-fallback"
                fallback_work_dir.mkdir(exist_ok=False)
                if hasattr(self.job_store, "set_job_workdir"):
                    self.job_store.set_job_workdir(job, fallback_work_dir)
                summary = self._run_pipeline(payload, fallback_work_dir)
            if (
                is_project_job
                and summary.get("written_fid_list")
                and summary.get("status") in {"completed", "succeeded", "partial_failed"}
            ):
                # 发布段前复查取消：推理段粒度是逐瓦片，快任务在 GPU 常驻下
                # 秒级完成，用户取消可能落在推理结束后——此时不应再把成果
                # 写入正式分类成果（2026-10-27 实测 8fid 全量发布后才发现）
                if self._cancel_requested_now(job):
                    return self.job_store.finish_job(job, status="cancelled")
                publisher = self.project_result_publisher
                if publisher is None:
                    from applications.project_hub.inference_results import (
                        publish_project_inference_result,
                    )

                    publisher = publish_project_inference_result
                publication_payload = dict(payload)
                publication_payload["inference_job_id"] = str(job.id)
                publication_payload["model_id"] = "cc-ln/CUGRS"
                publication = publisher(payload["project_id"], publication_payload, summary)
                summary["routing"] = {
                    "mode": "project",
                    "project_id": payload["project_id"],
                    "matched_fids": payload.get("mine_fids") or [],
                    "synced_fids": publication["synced_fids"],
                }
                summary["display_results"] = publication["display_results"]
                summary["classification_results"] = publication["classification_results"]
            if is_standalone_job and summary.get("status") in {"completed", "partial_failed"}:
                if self._cancel_requested_now(job):
                    return self.job_store.finish_job(job, status="cancelled")
                publisher = self.standalone_result_publisher
                if publisher is None:
                    from applications.interface.standalone_results import publish_standalone_results

                    publisher = publish_standalone_results
                publication = publisher(
                    str(job.id), payload, summary, effective_device=self.resolution.effective
                )
                summary["display_results"] = publication["display_results"]
                summary["records"] = publication["records"]
            if is_project_job or is_standalone_job:
                # 项目任务/独立分类任务的暂存目录（瓦片 TIFF、mmseg 输出，GB 级）在发布完成后
                # 使命结束——发布方已把成果复制到最终位置；不清理会导致
                # runtime/inference_jobs 无界增长。失败路径仍受 keep_failed_workdir 控制
                shutil.rmtree(work_dir, ignore_errors=True)
                shutil.rmtree(self.runtime_root / f"{job.id}-cpu-fallback", ignore_errors=True)
            status = summary.get("status", "failed")
            if status in {"completed", "no_features"}:
                status = "succeeded"
            if status == "succeeded" and self.resolution.fallback_reason:
                status = "succeeded_with_fallback"
            return self.job_store.finish_job(
                job,
                status=status,
                result=summary,
                effective_device=self.resolution.effective,
                fallback_reason=self.resolution.fallback_reason,
                warnings=self.resolution.warnings,
            )
        except Exception as error:
            if not self.keep_failed_workdir:
                shutil.rmtree(work_dir, ignore_errors=True)
                # OOM 回退二次执行的暂存目录同样按失败策略清理，避免泄漏
                shutil.rmtree(self.runtime_root / f"{job.id}-cpu-fallback", ignore_errors=True)
            if str(error) == "INFERENCE_CANCELLED":
                return self.job_store.finish_job(
                    job,
                    status="cancelled",
                    effective_device=self.resolution.effective,
                    fallback_reason=self.resolution.fallback_reason,
                    warnings=self.resolution.warnings,
                )
            if str(error) == "INFERENCE_TIMEOUT":
                error_code = "JOB_TIMEOUT"
            else:
                from applications.inference.device import classify_runtime_error

                # 预检类异常自带语义码（如 INSUFFICIENT_HOST_MEMORY_FOR_CPU）
                # 优先透传，避免落入消息模式分类
                explicit_code = getattr(error, "code", None)
                # 运行期同样可能宿主内存耗尽（Errno 12 / DefaultCPUAllocator
                # "can't allocate memory"），不能只按设备前缀二分误归 GPU 失败
                host_code = classify_runtime_error(error)
                if explicit_code:
                    error_code = explicit_code
                elif host_code:
                    error_code = host_code
                else:
                    publish_code = _classify_publish_error(error)
                    if publish_code:
                        error_code = publish_code
                    else:
                        error_code = (
                            "GPU_INFERENCE_FAILED"
                            if self.resolution.effective.startswith("cuda")
                            else "INFERENCE_FAILED"
                        )
            error_message = (
                f"推理任务超过 {self._effective_job_timeout_seconds} 秒时限"
                if str(error) == "INFERENCE_TIMEOUT"
                else str(error)
            )
            logger.exception(
                "推理任务 %s 失败（error_code=%s，effective_device=%s）",
                getattr(job, "id", "?"),
                error_code,
                self.resolution.effective,
            )
            self._record_project_failure_audit(payload, job, error_code, error_message)
            return self.job_store.finish_job(
                job,
                status="failed",
                effective_device=self.resolution.effective,
                fallback_reason=self.resolution.fallback_reason,
                warnings=self.resolution.warnings,
                error_code=error_code,
                error_message=error_message,
            )
        finally:
            if restore_process_device:
                self.model = process_model
                self.resolution = process_resolution
                if self.cpu_model is not None:
                    # 显式 cpu 任务按需加载的 CPU 模型（GB 级）任务结束同样
                    # 卸载：与宿主内存回退同款挤压问题，常驻会让后续 GPU 任务
                    # 加载内存不足；下个显式 cpu 任务按需重载
                    logger.warning("显式 CPU 任务结束，卸载按需加载的 CPU 模型")
                    self.cpu_model = None
                    gc.collect()
                if hasattr(self.job_store, "publish_worker_capability"):
                    self.job_store.publish_worker_capability(self.worker_id, self.resolution)
            if (
                self.model is not None
                and self.resolution.effective == "cpu"
                and self.resolution.fallback_reason == "HOST_MEMORY_EXHAUSTED"
            ):
                # 宿主内存耗尽回退后 CPU 模型常驻（GB 级）会持续挤压下次 GPU
                # 加载所需内存，形成"回退一次永远 CPU"的恶性循环；任务结束即
                # 卸载，下个任务 initialize 重新探测 GPU——宿主内存释放后自愈
                logger.warning(
                    "宿主内存耗尽回退的任务结束，卸载常驻 CPU 模型以便下个任务重试 GPU"
                )
                self.model = None
                self.cpu_model = None
                process_model = None
                gc.collect()
            self.active_job = None
            self.job_deadline = None

    def _isolate_failed_job(self, job):
        # 常驻 worker 不得被单个任务杀死（江西 EPIPE 修复的同类缺陷）：
        # 尽力把任务落为 failed 终态后继续服务，异常与堆栈完整记日志
        logger.exception("任务 %s 处理出现未捕获异常，已隔离该任务", getattr(job, "id", "?"))
        try:
            self.job_store.finish_job(
                job,
                status="failed",
                effective_device=getattr(self.resolution, "effective", None),
                error_code="WORKER_ISOLATED",
                error_message="任务在流水线之外抛出未捕获异常，已被 worker 隔离",
            )
        except Exception:
            logger.exception("隔离任务 %s 时写入终态失败", getattr(job, "id", "?"))

    def run_forever(self, should_stop=lambda: False):
        self.initialize()
        if hasattr(self.job_store, "recover_abandoned_jobs"):
            worker_host = self.worker_id.rsplit(":", 1)[0]
            recovered = self.job_store.recover_abandoned_jobs(worker_host, self.worker_id)
            if recovered:
                logger.warning("已将 %s 个上一个 Worker 进程遗留的任务标记为失败", recovered)
        removed = sweep_stale_workdirs(self.runtime_root)
        if removed:
            logger.warning("启动清扫 %s 个超龄(>24h)任务暂存目录: %s", len(removed), removed)
        last_heartbeat = 0.0
        while not should_stop():
            now = time.monotonic()
            if now - last_heartbeat >= 30:
                if hasattr(self.job_store, "publish_worker_capability"):
                    self.job_store.publish_worker_capability(self.worker_id, self.resolution)
                last_heartbeat = now
            job = self.job_store.claim_next_job(self.worker_id)
            if job is None:
                time.sleep(self.poll_interval)
                continue
            try:
                self.run_job(job)
            except Exception:
                self._isolate_failed_job(job)
