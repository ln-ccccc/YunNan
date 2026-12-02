import os
import shutil
import uuid
from pathlib import Path

from flask import current_app

from applications.inference.jobs import create_job, normalize_job_request, normalize_standalone_request
from applications.inference.paths import get_standalone_output_root
from applications.inference.routing import resolve_interpretation_scope
from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path
from applications.project_hub.worker_output_access import ensure_worker_writable_output_dirs


def resolve_uploaded_tiff(value):
    """推理输入解析（S1 泛化）：受支持地理栅格均可；ENVI 需 .hdr 同目录。"""
    from applications.common.utils.raster_formats import (
        RasterFormatError,
        SUPPORTED_RASTER_EXTENSIONS,
        ENVI_DATA_EXTENSIONS,
        validate_raster,
    )

    if not value:
        raise ValueError("缺少 new_tif_path")
    upload_root = Path(current_app.config["UPLOADED_PHOTOS_DEST"]).expanduser().resolve()
    tif_path = Path(value).expanduser().resolve()
    try:
        tif_path.relative_to(upload_root)
    except ValueError as exc:
        raise ValueError("影像路径不在上传目录中") from exc
    if not tif_path.is_file():
        raise FileNotFoundError("影像文件不存在")
    ext = tif_path.suffix.lstrip(".").lower()
    if ext not in (SUPPORTED_RASTER_EXTENSIONS | ENVI_DATA_EXTENSIONS):
        raise ValueError("地物分类仅支持 tif/tiff/img/jp2 或 ENVI(.dat/.bin+.hdr) 影像")
    try:
        validate_raster(tif_path)
    except RasterFormatError as exc:
        raise ValueError(str(exc)) from exc
    return tif_path


# S1 泛化别名
resolve_uploaded_raster = resolve_uploaded_tiff


def _upload_root():
    return Path(current_app.config["UPLOADED_PHOTOS_DEST"]).expanduser().resolve()


PICTURE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}


def resolve_uploaded_image(value):
    """普通图片（裁剪框裁出来的 PNG 等）：只认上传目录里的文件名。

    列表项可以是地址字符串，也可以是带 src/url 的对象（旧同步接口两种都收过）。
    """
    if isinstance(value, dict):
        value = value.get("src") or value.get("url")
    text = str(value or "").strip()
    if not text:
        raise ValueError("图片地址为空")
    name = Path(text.replace("\\", "/")).name
    if not name or name in {".", ".."} or Path(name).suffix.lower() not in PICTURE_SUFFIXES:
        raise ValueError("图片地址不合法")
    path = _upload_root() / name
    if not path.is_file():
        raise FileNotFoundError("图片文件不存在")
    return path


def create_standalone_job(source, paths):
    """独立地物分类：不进项目，交给推理 Worker 按固定网格切片推理（见 inference/standalone.py）。"""
    normalized = normalize_standalone_request(
        {**source, "image_paths": [str(path) for path in paths]},
        upload_root=_upload_root(),
        output_root=get_standalone_output_root(),
    )
    return create_job(normalized)


def _parse_year(value):
    text = str(value or "").strip()
    if len(text) != 4 or not text.isdigit():
        raise ValueError("年份必须是四位整数")
    year = int(text)
    if year < 1800 or year > 2200:
        raise ValueError("年份超出有效范围")
    return year


def _publish_project_input(project_id, tif_path, year):
    storage_root = get_storage_root()
    relative_dir = Path("projects") / str(project_id) / "inputs" / "interpretation" / str(year)
    target_dir = resolve_storage_path(storage_root, relative_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / tif_path.name
    temporary = target_dir / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        shutil.copy2(tif_path, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    # ENVI 数据文件的 .hdr 伴生必须同拷（同词干），否则项目输入侧 rasterio 找不到头
    # （2026-09-22 收官审查 P1：单发通道共享词干落盘正确，发布拷贝段曾把头留在 static/upload）
    if tif_path.suffix.lstrip(".").lower() in ("dat", "bin"):
        header = tif_path.with_suffix(".hdr")
        if header.is_file():
            shutil.copy2(header, target_dir / header.name)
    return target


def prepare_geoview_interpretation(payload):
    source = dict(payload or {})
    tif_path = resolve_uploaded_tiff(source.get("new_tif_path") or source.get("old_tif_path"))
    scope = resolve_interpretation_scope(source.get("project_id"), tif_path)
    if scope["mode"] != "standalone" and source.pop("roi_bbox", None):
        # 匹配到矿山时范围由矿山边界决定，页面上框选的自定义区域不生效：说明白，不悄悄丢掉
        scope["warnings"] = [*(scope.get("warnings") or []), "已匹配到矿山，按矿山范围解译，所选自定义区域不生效"]
    if scope["mode"] == "standalone":
        # 没有匹配到矿山：整幅影像（或框选的自定义区域）做独立分类，同样走推理 Worker（旧版这里返回 job=None，
        # 前端转而调同步接口——那条路在后端镜像里因 mmcv 版本不兼容早已跑不通）
        return {**scope, "job": create_standalone_job(source, [tif_path])}

    project_id = scope["project_id"]
    year = _parse_year(source.get("year"))
    storage_root = get_storage_root()
    project_root = resolve_storage_path(storage_root, Path("projects") / str(project_id))
    project_input = _publish_project_input(project_id, tif_path, year)
    # Worker 以非 root 运行，发布成果时要写 outputs 下的几个目录；成熟项目里那些目录是 root 属主的
    # （2026-12-03 生产实测：项目 10 的任务全部 PUBLISH_DIR_NOT_WRITABLE）。与 Miner 的建任务路径同样先放开
    ensure_worker_writable_output_dirs(project_root, scope["matched_fids"])
    output_root = project_root / "outputs" / "inference"
    normalized = normalize_job_request(
        {
            **source,
            "project_id": project_id,
            "mine_resource_id": scope["mine_resource_id"],
            "mine_fids": scope["matched_fids"],
            "old_tif_path": str(project_input),
            "new_tif_path": str(project_input),
            "kml_path": scope["vector_path"],
            "output_root": str(output_root),
            "year": str(year),
        },
        allowed_roots=[project_root],
        allowed_output_roots=[project_root / "outputs"],
    )
    return {**scope, "job": create_job(normalized)}
