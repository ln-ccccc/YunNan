"""独立地物分类成果的发布：把 Worker 拼好的成果拷进后端可提供的目录，并写进解译平台的历史记录。

旧同步通道把结果图写进 static/upload/res（generate_dir）并逐张登记 Analysis 行；
现在成果放 miner/change_matrix_outputs/standalone/<任务编号>/（命名卷 miner-outputs，
推理 worker 可写），每幅影像登记一条历史记录，经 /api/analysis/standalone_output 提供。
"""

import json
import os
import shutil
import uuid
from pathlib import Path

from applications.common.utils.type_utils import str_to_type
from applications.extensions import db
from applications.inference.jobs import STANDALONE_JOB_KIND
from applications.inference.paths import (
    ensure_shared_output_directory,
    get_standalone_output_root,
    standalone_output_url,
    validate_job_id,
)
from applications.models.analysis import Analysis

# Analysis.data 是 String(2048)：历史记录只放摘要，明细在成果目录的 result.json
MAX_RECORD_DATA_CHARS = 2000


def _record_data(job_id, image, display_name, payload, device):
    kind = image.get("kind")
    files = {}
    if kind == "raster":
        files["label"] = standalone_output_url(job_id, image["key"], "label.tif")
        files["overlay"] = standalone_output_url(job_id, image["key"], "overlay.tif")
    else:
        files["pred"] = standalone_output_url(job_id, image["key"], "pred.png")
        files["mask"] = standalone_output_url(job_id, image["key"], "mask.png")
    files["result"] = standalone_output_url(job_id, image["key"], "result.json") if "result.json" in image.get("files", []) else None
    data = {
        "standalone": {
            "job_id": job_id,
            "kind": kind,
            "name": display_name,
            "width": image.get("width"),
            "height": image.get("height"),
            "crs": image.get("crs"),
            "tiles": image.get("tiles"),
            "failed_tiles": image.get("failed_tiles"),
            # 切片重叠率与框选的自定义区域（[西, 南, 东, 北]；整幅时为 null）
            "tile_overlap": payload.get("tile_overlap", 0),
            "roi_bbox": image.get("roi_bbox"),
            "prehandle": payload.get("prehandle", 0),
            "denoise": payload.get("denoise", 0),
            "device": device,
            "model": "cc-ln/CUGRS",
            "class_ratio_percent": image.get("class_ratio_percent"),
            "files": {key: value for key, value in files.items() if value},
        }
    }
    text = json.dumps(data, ensure_ascii=False)
    if len(text) > MAX_RECORD_DATA_CHARS:
        data["standalone"].pop("class_ratio_percent", None)
        text = json.dumps(data, ensure_ascii=False)
    if len(text) > MAX_RECORD_DATA_CHARS:
        raise ValueError("历史记录摘要过长")
    return text


def publish_standalone_results(job_id, payload, summary, *, effective_device=None, output_root=None):
    """推理 Worker 在流水线成功后调用：拷贝成果 + 登记历史。返回可直接放进任务结果的展示信息。"""
    job_id = validate_job_id(job_id)
    if payload.get("job_kind") != STANDALONE_JOB_KIND:
        raise ValueError("不是独立地物分类任务")
    images = [image for image in summary.get("images") or [] if image.get("files") and image.get("output_dir")]
    if not images:
        raise ValueError("没有可发布的成果")
    root = ensure_shared_output_directory(output_root or get_standalone_output_root())
    final_dir = root / job_id
    staging = root / f".{job_id}.{uuid.uuid4().hex[:8]}.staging"
    display_names = list(payload.get("display_names") or [])
    device = effective_device or payload.get("requested_device") or "auto"
    try:
        staging.mkdir(parents=True, exist_ok=False)
        copied = []
        for index, image in enumerate(images):
            source_dir = Path(image["output_dir"])
            target_dir = staging / str(image["key"])
            target_dir.mkdir(parents=True, exist_ok=False)
            names = [name for name in image["files"] if (source_dir / name).is_file()]
            if not names:
                raise FileNotFoundError(f"成果文件不存在：{image.get('display_name')}")
            for name in names:
                shutil.copy2(source_dir / name, target_dir / name)
            copied.append((image, names))
        # 全部拷完再改名为正式目录：读到的目录一定是完整的（重试时先清掉上一次的）
        if final_dir.exists():
            shutil.rmtree(final_dir, ignore_errors=True)
        os.replace(staging, final_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    records = []
    for index, (image, names) in enumerate(copied):
        display_name = display_names[index] if index < len(display_names) else image.get("display_name")
        # 整幅影像的预览是 JPEG；裁剪图片沿用模型输出的调色板 PNG
        preview_name = "preview.jpg" if image.get("kind") == "raster" else "preview.png"
        if image.get("kind") == "raster":
            before_img = standalone_output_url(job_id, image["key"], "source.jpg")
        else:
            before_img = "/_uploads/photos/" + Path(payload["image_paths"][index]).name
        after_img = standalone_output_url(job_id, image["key"], preview_name)
        records.append(
            Analysis(
                type=str_to_type("地物分类"),
                before_img=before_img,
                after_img=after_img,
                data=_record_data(job_id, image, display_name, payload, device),
                checked=f"{payload.get('prehandle', 0)},{payload.get('denoise', 0)}",
            )
        )
    db.session.add_all(records)
    db.session.commit()

    display_results = []
    for image, names in copied:
        entry = {
            "key": image["key"],
            "kind": image.get("kind"),
            "tiles": image.get("tiles"),
            "failed_tiles": image.get("failed_tiles"),
            "roi_bbox": image.get("roi_bbox"),
            "tile_overlap": payload.get("tile_overlap", 0),
            "after_img": standalone_output_url(job_id, image["key"], "preview.jpg" if image.get("kind") == "raster" else "preview.png"),
        }
        if image.get("kind") == "raster":
            entry["before_img"] = standalone_output_url(job_id, image["key"], "source.jpg")
            entry["label_tif"] = standalone_output_url(job_id, image["key"], "label.tif")
            entry["overlay_tif"] = standalone_output_url(job_id, image["key"], "overlay.tif")
        display_results.append(entry)
    return {"records": len(records), "display_results": display_results}


def standalone_job_ids_in(records):
    """从历史记录里取独立分类任务编号（只认本模块写入的结构）。"""
    job_ids = set()
    for record in records:
        raw = getattr(record, "data", None)
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        job_id = (data.get("standalone") or {}).get("job_id") if isinstance(data, dict) else None
        if job_id:
            try:
                job_ids.add(validate_job_id(job_id))
            except ValueError:
                continue
    return job_ids


def purge_orphaned_standalone_outputs(job_ids, *, output_root=None):
    """历史记录删光之后，对应任务的成果目录一并删掉。仍被引用的任务目录保留。"""
    root = Path(output_root).expanduser().resolve() if output_root else get_standalone_output_root()
    removed = []
    for job_id in sorted(set(job_ids)):
        marker = f'%"job_id": "{job_id}"%'
        still_referenced = Analysis.query.filter(Analysis.data.like(marker)).count() > 0
        if still_referenced:
            continue
        target = root / job_id
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
            removed.append(job_id)
    return removed
