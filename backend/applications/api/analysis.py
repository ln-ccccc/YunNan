import json
import logging
from pathlib import Path
from urllib.parse import unquote

from flask import Blueprint, request, send_from_directory
from rasterio.errors import RasterioError
from sqlalchemy import desc

from applications.api.error_responses import business_or_server_failure
from applications.auth.guard import ensure_logged_in
from applications.common.curd import model_to_dicts
from applications.common.path_global import generate_dir, generate_url, fun_type_2, fun_type_3, fun_type_4, fun_type_5, up_dir
from applications.common.utils import type_utils
from applications.common.utils.http import fail_api, success_api, table_api
from applications.common.utils.type_utils import items_handle
from applications.common.utils.upload import img_url_handle
from applications.interface.analysis import handle, spectral_index_calculation
from applications.inference.paths import (
    MINER_OUTPUT_ROOT,
    REPO_ROOT,
    resolve_output_file,
    resolve_standalone_output_file,
)
from applications.inference.interpretation import (
    create_standalone_job,
    prepare_geoview_interpretation,
    resolve_uploaded_image,
    resolve_uploaded_tiff,
)
from applications.inference.jobs import serialize_job
from applications.inference.routing import resolve_interpretation_scope
from applications.models.analysis import Analysis
from applications.models.classification_result import ClassificationResult
from applications.models.project import Project, ProjectDataset
from applications.project_hub.inference_results import upsert_project_index_results
from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path
from applications.schemas import AnalysisSchema

analysis_api = Blueprint('analysis_api', __name__, url_prefix='/api/analysis')
LOGGER = logging.getLogger(__name__)
repo_root = REPO_ROOT
miner_change_output_root = MINER_OUTPUT_ROOT

# standalone 光谱计算的受控 vector 根：默认矿山 KML（miner/yunnan.kml）所在目录。
spectral_vector_root = repo_root / 'miner'
# 矢量白名单不含 .json：受控根就是 miner/ 目录（内含 package.json 等 MB 级
# JSON），放行 .json 会允许把它们当矢量喂给解析器浪费 CPU
SPECTRAL_VECTOR_SUFFIXES = {'.kml', '.geojson'}

def _safe_int(value, default):
    """分页等数值查询参数容错：非数字/空值回退默认值，不进全局异常处理器。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _resolve_spectral_kml_path(kml_path):
    """非空 kml_path 仅接受受控 vector 根（miner/）内的 basename 矢量文件。

    请求体里的 kml_path 原样拼接会把任意 KML/GeoJSON 交给矢量读取，
    因此含分隔符（含反斜杠与 URL 编码）、越界或不支持的扩展名一律 ValueError。
    """
    text = str(kml_path or '').strip()
    if not text:
        return kml_path
    decoded = unquote(text).replace('\\', '/')
    if (
        not decoded
        or '/' in decoded
        or decoded in {'.', '..'}
        or Path(decoded).suffix.lower() not in SPECTRAL_VECTOR_SUFFIXES
    ):
        raise ValueError("KML 路径不合法")
    return str((spectral_vector_root / decoded).resolve())


@analysis_api.before_request
def require_analysis_auth():
    return ensure_logged_in()


def _iter_flash_records():
    records = []
    if not miner_change_output_root.exists():
        return records

    for fid_dir in miner_change_output_root.iterdir():
        if not fid_dir.is_dir():
            continue
        fid = fid_dir.name
        for p in fid_dir.glob("*.png"):
            name = p.name
            if "_mask" in name:
                continue
            if "+" not in name:
                continue
            # keep year-naming outputs, e.g. 11192+2024.png
            stem = p.stem
            parts = stem.split("+", 1)
            if len(parts) != 2 or not parts[1].isdigit():
                continue
            records.append({
                "record_id": f"{fid}|{name}",
                "fid": fid,
                "filename": name,
                "mtime": p.stat().st_mtime,
            })
    records.sort(key=lambda x: x["mtime"], reverse=True)
    return records


def _iter_project_records(project_id):
    try:
        project_id = int(project_id)
    except (TypeError, ValueError) as exc:
        raise ValueError("project_id 必须是正整数") from exc
    if project_id <= 0:
        raise ValueError("project_id 必须是正整数")
    project = Project.query.filter_by(id=project_id, deleted_at=None).first()
    if project is None:
        raise ValueError("项目不存在")

    output_root = resolve_storage_path(
        get_storage_root(),
        Path("projects") / str(project.id) / "outputs" / "inference",
    )
    records = []
    for fid in sorted({binding.mine_fid for binding in project.mines}):
        fid_dir = output_root / str(fid)
        if not fid_dir.is_dir():
            continue
        for result_path in fid_dir.glob(f"{fid}+*.png"):
            year_text = result_path.stem.split("+", 1)[-1]
            if not year_text.isdigit() or len(year_text) != 4:
                continue
            source_path = fid_dir / f"{fid}+{year_text}_src.png"
            records.append({
                "record_id": f"{project.id}|{fid}|{result_path.name}",
                "project_id": project.id,
                "fid": fid,
                "year": int(year_text),
                "filename": result_path.name,
                "source_filename": source_path.name if source_path.is_file() else None,
                "mtime": result_path.stat().st_mtime,
            })
    records.sort(key=lambda item: item["mtime"], reverse=True)
    return records


def _classification_history_metadata(project_id, fid, year):
    default = {
        "result_id": None,
        "vector_status": None,
        "vector_error": None,
    }
    dataset = ProjectDataset.query.filter_by(
        project_id=project_id,
        dataset_kind="inference_result",
        mine_fid=int(fid),
        year_start=int(year),
        year_end=int(year),
    ).first()
    if dataset is None:
        return default
    try:
        metadata = json.loads(dataset.slice_config_json or "{}")
        result_id = metadata.get("classification_result_id") if isinstance(metadata, dict) else None
        result_id = int(result_id)
    except (TypeError, ValueError):
        return default
    if result_id <= 0:
        return default
    result = ClassificationResult.query.filter_by(id=result_id, project_id=project_id).first()
    if result is None:
        return default
    return {
        "result_id": result.id,
        "vector_status": result.vector_status,
        "vector_error": result.vector_error,
    }


@analysis_api.get('/show/<analysis_type>')
def show_result(analysis_type):
    # 白名单校验：hasattr 会放行模块级任意属性（函数/列表等），导致 filter_by(type=<非标量>) 500
    analysis_type_value = getattr(type_utils, str(analysis_type), None)
    if not isinstance(analysis_type_value, int):
        return fail_api("当前类型暂未开放", status=400)

    page = _safe_int(request.args.get('page'), 1)
    # per_page 无上界会让单请求整表加载，与 kml_roi_history_list 一致钳制到 100
    limit = min(100, _safe_int(request.args.get('limit'), 10))
    query = Analysis.query.filter_by(type=analysis_type_value).order_by(desc(Analysis.create_time))

    pagination = query.paginate(page=page, per_page=limit, error_out=False)
    data = model_to_dicts(schema=AnalysisSchema, data=pagination.items)
    data = items_handle(data)

    return table_api(data=data, count=pagination.total)


@analysis_api.post('/semantic_segmentation')
def semantic_segmentation_api():
    """地物分类——普通图片（裁剪框裁出来的图等）：创建独立分类任务，由推理 Worker 执行。

    旧版在请求线程里同步起子进程推理：后端镜像环境（mmcv 2.2.0）与随库 mmseg（要求 <2.2.0）
    不兼容，一导入就断言失败，还会占满 gunicorn 线程池（2026-11-13 风险复盘）。现在与整幅
    影像走同一个推理 Worker：本接口只创建任务，前端轮询 /api/inference/jobs/<id>。
    """
    req_json = request.json or {}
    model_path = req_json.get("model_path") or "mmseg:cc-ln/CUGRS"
    if not str(model_path).startswith("mmseg:"):
        return fail_api("地物分类仅支持多要素模型 mmseg:cc-ln/CUGRS", status=400)

    img_list = req_json.get("list")
    if not img_list:
        return fail_api("请上传图片", status=400)

    step1_ = req_json.get("prehandle") or 0
    step2_ = req_json.get("denoise") or 0
    if step1_ not in (0, fun_type_2, fun_type_4) or step2_ not in (0, fun_type_3, fun_type_5):
        return fail_api("参数异常", status=400)

    try:
        paths = [resolve_uploaded_image(item) for item in img_list]
        job = create_standalone_job(
            {**req_json, "prehandle": step1_, "denoise": step2_}, paths,
        )
    except (ValueError, FileNotFoundError) as error:
        return fail_api(str(error)), 400
    except Exception as error:
        # 异常原文可能含服务器物理路径，不回显给客户端
        return business_or_server_failure(error, "创建分类任务失败", logger=LOGGER)
    return success_api(data={"mode": "standalone", "job": serialize_job(job)}), 201


@analysis_api.get('/standalone_overview')
def standalone_overview_api():
    """框选解译区域用的影像概览：图片地址（只用缓存键，不带服务器路径）+ 四角经纬度。

    影像渲染不出来（没有坐标系、文件损坏）时 available=False 并给出原因，页面提示后仍可整幅解译。
    """
    from applications.inference.interpretation import _upload_root
    from applications.inference.standalone_overview import StandaloneOverviewUnavailable, get_overview

    try:
        tif_path = resolve_uploaded_tiff(request.args.get("path"))
    except (ValueError, FileNotFoundError) as error:
        return fail_api(str(error)), 400
    try:
        return success_api(data=get_overview(tif_path, _upload_root()))
    except StandaloneOverviewUnavailable as error:
        return success_api(data={"available": False, "reason": str(error)})
    except (OSError, RasterioError) as error:
        # 异常原文可能含服务器物理路径，不回显给客户端
        return business_or_server_failure(error, "读取影像概览失败", logger=LOGGER)


@analysis_api.get('/standalone_overview/<key>.png')
def standalone_overview_png_api(key):
    from applications.inference.interpretation import _upload_root
    from applications.inference.standalone_overview import get_overview_png

    try:
        target = get_overview_png(key, _upload_root())
    except FileNotFoundError as error:
        return fail_api(str(error) or "概览图不存在", status=404)
    return send_from_directory(str(target.parent), target.name, mimetype="image/png", max_age=86400)


@analysis_api.get('/standalone_output/<job_id>/<key>/<filename>')
def standalone_output_file(job_id, key, filename):
    """独立地物分类的成果文件（预览图、分类栅格 GeoTIFF、叠加图 GeoTIFF、result.json）。"""
    try:
        target = resolve_standalone_output_file(job_id, key, filename)
    except ValueError as error:
        return fail_api(str(error)), 400
    if not target.is_file():
        return fail_api("结果文件不存在", status=404)
    return send_from_directory(str(target.parent), target.name)

@analysis_api.post('/image_pre')
def image_pre_api():
    req_json = request.json or {}
    img_list = req_json.get("list")
    step1_ = req_json.get("prehandle")
    type_ = req_json.get("type")

    if not img_list:
        return fail_api("请上传图片", status=400)
    if step1_ not in (fun_type_2, fun_type_4):
        return fail_api("请求参数异常", status=400)
    if type_ == 1:
        return fail_api("当前模式不支持", status=400)

    temps = [img_url_handle(u) for u in img_list]
    try:
        imgs = handle(step1_, temps, up_dir, generate_dir)
    except ValueError as error:
        # 预处理模块对缺文件/坏图抛带文件名的业务 ValueError，按业务失败返回而非 500
        return fail_api(str(error), status=400)
    for i, img in enumerate(imgs):
        imgs[i] = generate_url + img
    return success_api(data=imgs)


@analysis_api.post('/spectral_indices')
def spectral_indices_api():
    req_json = request.json or {}
    img_list = req_json.get("list")
    if not img_list:
        return fail_api("请上传图片", status=400)

    index_type = req_json.get("index_type", "NDVI")
    year = req_json.get("year", "")
    band_map = req_json.get("band_map", {})
    try:
        # kml_path 来自请求体，只允许受控 vector 根内的 basename，越界 400
        kml_path = _resolve_spectral_kml_path(req_json.get("kml_path"))
    except ValueError as error:
        return fail_api(str(error)), 400
    fid = req_json.get("fid")
    project_id = req_json.get("project_id")
    # 计算核心使用小写键（nir/red/green/swir），这里统一标准化避免前端大小写差异导致映射失效
    normalized_band_map = {str(k).lower(): v for k, v in (band_map or {}).items()}

    try:
        routing = {
            "mode": "standalone",
            "project_id": None,
            "matched_fids": [],
            "synced_fids": [],
            "warnings": [],
        }
        vector_path = kml_path
        allowed_fids = [fid] if fid not in (None, "") else None
        if project_id not in (None, ""):
            scopes = []
            for item in img_list:
                raw_path = item.get("raw_tiff_path") if isinstance(item, dict) else None
                tif_path = resolve_uploaded_tiff(raw_path)
                scopes.append(resolve_interpretation_scope(project_id, tif_path))
            matched_fids = sorted({
                mine_fid
                for scope in scopes
                for mine_fid in scope.get("matched_fids") or []
            })
            warnings = [
                warning
                for scope in scopes
                for warning in scope.get("warnings") or []
            ]
            project_id = int(project_id)
            vector_path = next(
                (scope.get("vector_path") for scope in scopes if scope.get("vector_path")),
                None,
            ) if matched_fids else None
            allowed_fids = matched_fids
            routing.update({
                "mode": "project" if matched_fids else "standalone",
                "project_id": project_id,
                "matched_fids": matched_fids,
                "warnings": warnings,
            })
        result = spectral_index_calculation(
            up_dir,
            generate_dir,
            img_list,
            index_type,
            year,
            normalized_band_map,
            type_=8,
            vector_path=vector_path,
            allowed_fids=allowed_fids,
            sync_global=False,
            project_id=routing["project_id"],
        )
        if routing["mode"] == "project":
            fid_stats = [
                row
                for record in result.get("records") or []
                for row in record.get("fid_stats") or []
            ]
            try:
                publication = upsert_project_index_results(
                    project_id,
                    index_type,
                    year,
                    fid_stats,
                )
                routing["synced_fids"] = publication["synced_fids"]
            except Exception:
                # 异常原文可能含服务器物理路径/内部状态，不得回显给客户端；
                # 固定文案下发，细节进服务端日志
                LOGGER.exception(
                    "项目指数同步失败 project_id=%s index_type=%s year=%s", project_id, index_type, year
                )
                routing["warnings"].append(f"项目指数同步失败: {index_type} {year}")
        result["routing"] = routing
        if routing["warnings"]:
            return success_api(msg="计算完成，项目同步部分失败", data=result)
        if routing["mode"] == "project":
            return success_api(
                msg=f"计算完成，已同步到当前项目 {len(routing['synced_fids'])} 个矿山",
                data=result,
            )
        if routing["project_id"]:
            return success_api(msg="未匹配当前项目矿山，结果仅在解译平台展示", data=result)
        return success_api(msg="计算完成，结果仅在解译平台展示", data=result)
    except Exception as e:
        return business_or_server_failure(e, "计算失败", logger=LOGGER)


# kml_roi_inference 响应白名单：scope 里还有 vector_path（服务器物理路径）、
# mine_resource_id 等私有字段，与 serialize_job 的 _PRIVATE_PATH_FIELDS 清洗标准
# 一致，不外泄（2026-09-22 契约审查 P2；前端只消费 mode/job）
_KML_ROI_PUBLIC_FIELDS = ('mode', 'project_id', 'matched_fids', 'warnings')


def _public_interpretation_payload(result):
    payload = {key: result[key] for key in _KML_ROI_PUBLIC_FIELDS if key in result}
    job = result.get('job')
    if job is not None:
        payload['job'] = serialize_job(job)
    else:
        payload['job'] = None
    return payload


@analysis_api.post('/kml_roi_inference')
def kml_roi_inference_api():
    try:
        result = prepare_geoview_interpretation(request.get_json(silent=True) or {})
        job = result.get('job')
        data = _public_interpretation_payload(result)
        if job is None:
            return success_api(data=data)
        return success_api(data=data), 201
    except (ValueError, FileNotFoundError) as error:
        return fail_api(str(error)), 400


@analysis_api.get('/kml_roi_output/<fid>/<filename>')
def kml_roi_output_file(fid, filename):
    try:
        target = resolve_output_file(miner_change_output_root, fid, filename)
    except ValueError as error:
        return fail_api(str(error)), 400
    if not target.is_file():
        return fail_api("结果目录不存在", status=404)
    return send_from_directory(str(target.parent), target.name)


@analysis_api.get('/kml_roi_history')
def kml_roi_history_list():
    page = _safe_int(request.args.get('page'), 1)
    limit = _safe_int(request.args.get('limit'), 20)
    page = max(1, page)
    limit = max(1, min(100, limit))

    project_id = request.args.get("project_id")
    try:
        records = (
            _iter_project_records(project_id)
            if project_id not in (None, "")
            else _iter_flash_records()
        )
    except ValueError as error:
        return fail_api(str(error)), 400
    total = len(records)
    start = (page - 1) * limit
    end = start + limit
    page_items = records[start:end]

    data = []
    for idx, rec in enumerate(page_items):
        fid = rec["fid"]
        filename = rec["filename"]
        if rec.get("project_id"):
            base_url = f"/api/projects/{rec['project_id']}/outputs/inference/{fid}"
            img_url = f"{base_url}/{filename}"
            before_url = (
                f"{base_url}/{rec['source_filename']}"
                if rec.get("source_filename")
                else img_url
            )
            record_data = {
                "mode": "project",
                "project_id": rec["project_id"],
                "fid": fid,
                "year": rec["year"],
                "file": filename,
                **_classification_history_metadata(rec["project_id"], fid, rec["year"]),
            }
        else:
            img_url = f"/api/analysis/kml_roi_output/{fid}/{filename}"
            stem = Path(filename).stem
            src_name = f"{stem}_src.png"
            src_path = miner_change_output_root / str(fid) / src_name
            before_url = f"/api/analysis/kml_roi_output/{fid}/{src_name}" if src_path.exists() else img_url
            record_data = {"mode": "flash", "fid": fid, "file": filename}
        data.append({
            "id": total - start - idx,
            "record_id": rec["record_id"],
            "type": "地物分类",
            "before_img": before_url,
            "after_img": img_url,
            "data": record_data,
        })
    return table_api(data=data, count=total, limit=limit)


@analysis_api.delete('/kml_roi_history/item')
def kml_roi_history_remove_one():
    req_json = request.json or {}
    record_id = str(req_json.get("record_id", "")).strip()
    if "|" not in record_id:
        return fail_api("参数异常", status=400)
    fid, filename = record_id.split("|", 1)
    if not fid or not filename:
        return fail_api("参数异常", status=400)
    try:
        target = resolve_output_file(miner_change_output_root, fid, filename)
        src_target = resolve_output_file(miner_change_output_root, fid, f"{Path(filename).stem}_src.png")
    except ValueError as error:
        return fail_api(str(error)), 400
    if not target.exists():
        return fail_api("记录不存在", status=404)
    target.unlink()
    if src_target.exists():
        src_target.unlink()
    return success_api(msg="删除成功")


@analysis_api.delete('/kml_roi_history/clear')
def kml_roi_history_clear():
    removed = 0
    for rec in _iter_flash_records():
        fid = rec["fid"]
        filename = rec["filename"]
        target = miner_change_output_root / fid / filename
        if target.exists():
            target.unlink()
            removed += 1
        src_target = miner_change_output_root / fid / f"{Path(filename).stem}_src.png"
        if src_target.exists():
            src_target.unlink()
    return success_api(msg="清理成功", data={"removed": removed})
