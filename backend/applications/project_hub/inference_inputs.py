"""Resolve browser-safe project inference references into private worker inputs."""

from collections.abc import Mapping
import re
from pathlib import Path, PurePosixPath, PureWindowsPath

from rasterio.errors import RasterioError

from applications.models.project import Project, ProjectDataset
from applications.models.project_spatial import ProjectSpatialResource
from applications.project_hub.service import get_project_overview
from applications.project_hub.spatial_storage import (
    SUPPORTED_INCOMING_RASTER_FORMATS,
    get_storage_root,
    resolve_storage_path,
)

class ProjectInferenceInputError(ValueError):
    """Raised when a project reference cannot safely start an inference job.

    details（可选）携带结构化缺项（如 readiness 失败检查码），供 API 层
    透传给前端做具体文案，而不是让用户面对一句笼统的"不满足条件"。"""

    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details


_YEAR_VALUE = re.compile(r"^\d{4}$")


def _positive_integer(value, field_name):
    if isinstance(value, bool):
        raise ProjectInferenceInputError(f"{field_name} 必须是正整数")
    if isinstance(value, int):
        result = value
    elif isinstance(value, str) and value.strip().isdigit():
        result = int(value.strip())
    else:
        raise ProjectInferenceInputError(f"{field_name} 必须是正整数")
    if result <= 0:
        raise ProjectInferenceInputError(f"{field_name} 必须是正整数")
    return result


def _resolve_registered_tif(storage_root, file_path, project_id):
    """受控相对键校验（契约 B）：incoming/ 上传件或本项目
    projects/<id>/inputs/imagery/ 裁剪/切片产物；绝对路径一律拒绝。"""
    storage_key = str(file_path or "").strip()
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
        raise ProjectInferenceInputError("数据集影像路径必须是受控的相对栅格文件")
    posix_parts = PurePosixPath(storage_key).parts
    allowed_prefix = (
        posix_parts[:1] == ("incoming",)
        or posix_parts[:4] == ("projects", str(project_id), "inputs", "imagery")
    )
    if not allowed_prefix:
        raise ProjectInferenceInputError(
            "数据集影像路径必须位于 incoming/ 或本项目 inputs/imagery/ 目录"
        )
    try:
        tif_path = resolve_storage_path(storage_root, storage_key)
        tif_path.relative_to(storage_root)
    except ValueError as exc:
        raise ProjectInferenceInputError("数据集影像路径不合法") from exc
    if tif_path.suffix.lower().lstrip(".") not in SUPPORTED_INCOMING_RASTER_FORMATS:
        raise ProjectInferenceInputError(
            "数据集影像必须是受支持的栅格格式（tif/tiff/img/jp2）"
        )
    if not tif_path.is_file():
        raise ProjectInferenceInputError("数据集影像文件不存在或不是普通文件")
    return tif_path


def _resolve_inference_year(value, dataset):
    candidate = value
    if candidate is None or (isinstance(candidate, str) and not candidate.strip()):
        candidate = dataset.year_end if dataset.year_end not in (None, "") else dataset.year_start
    if isinstance(candidate, bool) or not _YEAR_VALUE.fullmatch(str(candidate or "").strip()):
        raise ProjectInferenceInputError("year 必须是四位年份，或数据集必须登记年份")
    return str(candidate).strip()


def _normalize_fids(values, field_name):
    if not isinstance(values, (list, tuple, set)):
        raise ProjectInferenceInputError(f"{field_name} 必须是非空正整数列表")
    normalized = sorted({_positive_integer(value, field_name) for value in values})
    if not normalized:
        raise ProjectInferenceInputError(f"{field_name} 必须是非空正整数列表")
    return normalized


def _resolve_scope(scope_resolver, project_id, tif_path):
    if scope_resolver is None:
        from applications.inference.routing import resolve_interpretation_scope

        scope_resolver = resolve_interpretation_scope
    try:
        scope = scope_resolver(project_id, tif_path)
    except (OSError, RasterioError, ValueError) as exc:
        raise ProjectInferenceInputError(
            "无法解析项目影像空间范围，请检查 TIFF 与活动矿山资源"
        ) from exc
    if not isinstance(scope, Mapping) or scope.get("mode") != "project":
        raise ProjectInferenceInputError("影像未与项目已绑定矿山空间相交，无法启动项目推理")
    matched_fids = _normalize_fids(scope.get("matched_fids"), "可用矿山 FID")
    mine_resource_id = _positive_integer(scope.get("mine_resource_id"), "矿山资源")
    vector_path = Path(str(scope.get("vector_path") or "")).expanduser().resolve()
    if not vector_path.is_file():
        raise ProjectInferenceInputError("项目活动矿山资源文件不存在")
    return mine_resource_id, vector_path, matched_fids


def resolve_project_inference_inputs(
    *,
    project_id,
    dataset_id,
    year=None,
    mine_fids=None,
    device=None,
    scope_resolver=None,
):
    """Return private, canonical Worker inputs for an approved project dataset."""
    project_id = _positive_integer(project_id, "project_id")
    dataset_id = _positive_integer(dataset_id, "dataset_id")
    project = Project.query.filter_by(id=project_id, deleted_at=None).first()
    if project is None:
        raise ProjectInferenceInputError("项目不存在")
    dataset = ProjectDataset.query.filter_by(id=dataset_id, project_id=project.id).first()
    if dataset is None:
        raise ProjectInferenceInputError("数据集不存在或不属于当前项目")
    if str(dataset.dataset_kind or "").strip().lower() != "imagery":
        raise ProjectInferenceInputError("当前仅支持使用影像数据集启动推理")

    normalized_year = _resolve_inference_year(year, dataset)

    storage_root = get_storage_root()
    tif_path = _resolve_registered_tif(storage_root, dataset.file_path, project.id)
    overview = get_project_overview(project.id)
    if overview.get("lifecycle_status") == "archived":
        raise ProjectInferenceInputError("项目已归档，请恢复项目后再启动推理")
    if not bool((overview.get("capabilities") or {}).get("can_start_inference")):
        # 门槛四项（档案/矿山/底图/影像）缺哪项逐一带回：can_start_inference
        # 只由前四项决定，REVIEWABLE_RESULT 不拦推理，不计入
        checks = (overview.get("readiness") or {}).get("checks") or []
        failed_checks = [
            {"code": c.get("code"), "reason_code": c.get("reason_code")}
            for c in checks
            if c.get("code") != "REVIEWABLE_RESULT" and c.get("status") != "passed"
        ]
        raise ProjectInferenceInputError(
            "项目当前不满足启动推理条件",
            details={"failed_checks": failed_checks},
        )

    mine_resource_id, vector_path, matched_fids = _resolve_scope(
        scope_resolver,
        project.id,
        tif_path,
    )
    mine_resource = ProjectSpatialResource.query.filter_by(
        id=mine_resource_id,
        project_id=project.id,
        resource_type="mine_vector",
        status="active",
    ).first()
    if mine_resource is None or not mine_resource.normalized_path:
        raise ProjectInferenceInputError("项目尚未激活矿山资源")
    try:
        expected_vector_path = resolve_storage_path(storage_root, mine_resource.normalized_path)
        vector_path.relative_to(storage_root)
    except ValueError as exc:
        raise ProjectInferenceInputError("项目活动矿山资源路径不合法") from exc
    if vector_path != expected_vector_path:
        raise ProjectInferenceInputError("项目活动矿山资源路径不匹配")

    bound_fids = {
        _positive_integer(binding.mine_fid, "项目矿山 FID")
        for binding in project.mines
    }
    if not set(matched_fids).issubset(bound_fids):
        raise ProjectInferenceInputError("影像相交矿山不属于当前项目")
    selected_fids = matched_fids if mine_fids is None else _normalize_fids(mine_fids, "mine_fids")
    if not set(selected_fids).issubset(matched_fids):
        raise ProjectInferenceInputError("mine_fids 必须是影像相交矿山的非空正整数子集")

    output_root = resolve_storage_path(
        storage_root,
        f"projects/{project.id}/outputs/inference",
    )
    return {
        "project_id": project.id,
        "dataset_id": dataset.id,
        "mine_resource_id": mine_resource.id,
        "mine_fids": selected_fids,
        "old_tif_path": str(tif_path),
        "new_tif_path": str(tif_path),
        "kml_path": str(vector_path),
        "output_root": str(output_root),
        "year": normalized_year,
        "device": device,
    }
