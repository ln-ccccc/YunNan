import base64
import json
import logging
from io import BytesIO
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, send_file, send_from_directory, session
from werkzeug.exceptions import BadRequest, Conflict, HTTPException, RequestEntityTooLarge, UnsupportedMediaType

from applications.api.error_responses import business_or_server_failure
from applications.auth.guard import login_required
from applications.common.utils.code import SUCCESS
from applications.common.utils import upload_sessions
from applications.common.utils.http import fail_api, success_api
from applications.models.project import Project
from applications.models.project_spatial import ProjectSpatialResource
from applications.project_hub.classification_results import (
    MAX_SAVE_BODY_BYTES,
    ClassificationConflictError,
    ClassificationValidationError,
    export_current_classification_result,
    get_classification_result,
    list_classification_revisions,
    save_classification_revision,
)
from applications.project_hub.assets import ProjectAssetFilterError
from applications.project_hub.index_series import apply_import, preview_import, project_index_summary
from applications.project_hub._foundation import ProjectNotFoundError, _get_project_or_404
from applications.project_hub.project_storage import ProjectStorageValidationError
from applications.project_hub.service import (
    DatasetDeleteNotAllowed,
    ProjectDeleteNotAllowed,
    ProjectPurgeNotAllowed,
    ProjectUndeleteNotAllowed,
    archive_project,
    batch_archive_projects,
    batch_delete_projects,
    create_backup,
    create_dataset,
    resolve_project_backup_manifest,
    resolve_project_export_artifact,
    create_export,
    create_project,
    delete_dataset,
    delete_project,
    get_project_assets,
    get_project_detail,
    get_project_overview,
    get_project_timeline,
    import_backup_manifest,
    list_backups,
    list_exports,
    list_projects,
    list_trash_projects,
    purge_project,
    replace_project_mines,
    restore_backup,
    restore_project,
    undelete_project,
    update_project,
)
from applications.project_hub.spatial_service import (
    MAX_BASEMAP_UPLOAD_BYTES,
    cancel_spatial_job,
    complete_basemap_chunked_upload,
    get_project_spatial,
    get_spatial_job,
    import_mine_vector,
    init_basemap_chunked_upload,
    list_basemap_candidates,
    preview_mine_vector,
    receive_basemap_upload,
    register_basemap,
    register_basemap_tileset,
    retry_spatial_job,
    list_retained_basemaps,
    reactivate_basemap,
)
from applications.project_hub.project_map import (
    get_project_change_matrix,
    get_project_geojson,
    get_project_map_manifest,
    get_project_mine_indices,
    get_project_stats,
    get_project_trend_report,
    list_project_original_imagery,
    resolve_project_original_imagery_download,
    search_project_mines,
)
from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path

project_api = Blueprint("project_api", __name__, url_prefix="/api/projects")
LOGGER = logging.getLogger(__name__)


def _read_model_success_api(data):
    return jsonify(success=True, code=SUCCESS, data=data)


def _request_actor():
    return str(session.get("admin_username") or "system")


def _http_exception_response(error):
    """HTTPException 按原状态码收口：服务层写明的原因原样回显，其余用统一文案。

    2026-12-01 界面验收：底图同名重传时服务层抛 Conflict("incoming/ 已存在同名底图，请重命名后重试")，
    这里原先把所有 HTTPException 都换成“请求数据不合法，请提交正确的 JSON”，用户看不到真实原因。
    只有带自定义描述的异常才回显；请求体解析问题（BadRequest 400 / UnsupportedMediaType 415）
    与框架默认描述（英文技术信息）仍用统一文案，也不吞成 500 + 服务端堆栈日志。
    """
    description = str(error.description or "").strip()
    default = str(getattr(type(error), "description", "") or "").strip()
    if isinstance(error, (BadRequest, UnsupportedMediaType)) or not description or description == default:
        description = "请求数据不合法，请提交正确的 JSON"
    return fail_api(msg=description, status=error.code or 400)


def _spatial_failure_response(error, message, project_id):
    if isinstance(error, ProjectNotFoundError):
        return fail_api(str(error), status=404)
    if isinstance(error, ValueError):
        return fail_api(str(error), status=400)
    if isinstance(error, HTTPException):
        return _http_exception_response(error)
    LOGGER.exception("%s project_id=%s", message, project_id)
    return fail_api(f"{message}，请检查服务日志", status=500)


def _project_hub_failure_response(error, message, project_id=None):
    if isinstance(error, ProjectNotFoundError):
        return fail_api(str(error), status=404)
    if isinstance(error, ValueError):
        return fail_api(str(error), status=400)
    if isinstance(error, HTTPException):
        return _http_exception_response(error)
    if project_id is None:
        LOGGER.exception(message)
    else:
        LOGGER.exception("%s project_id=%s", message, project_id)
    return fail_api(f"{message}，请检查服务日志", status=500)


def _json_object_payload():
    """解析 JSON 请求体并要求为 JSON 对象，按 415/400/422 显式分型收口。

    直接在接口里用 ``request.json or {}`` 时，Werkzeug 的解析异常会落入接口
    的 ``except Exception`` 兜底被误报成 500 + 服务端堆栈日志（2026-10-31 审计
    P2）。这里显式分型，不依赖 Werkzeug 小版本对 request.json 的异常差异：
    非 JSON 媒体类型 415、空 body/非法 JSON 400、合法但非对象（null/数组/标量）
    422。返回 ``(payload, None)`` 或 ``(None, fail_api 响应)``。
    """
    if not request.is_json:
        return None, fail_api(msg="请求数据不合法，请提交正确的 JSON", status=415)
    try:
        payload = request.json
    except HTTPException:
        return None, fail_api(msg="请求数据不合法，请提交正确的 JSON", status=400)
    if not isinstance(payload, dict):
        return None, fail_api("请求体必须为 JSON 对象", status=422)
    return payload, None


def _is_label_geotiff_filename(fid, filename):
    prefix = f"{fid}+"
    suffix = "_label.tif"
    if not filename.startswith(prefix) or not filename.endswith(suffix):
        return False
    year = filename[len(prefix):-len(suffix)]
    return len(year) == 4 and year.isdigit()


def _classification_error_response(error):
    if isinstance(error, ClassificationConflictError):
        return fail_api(str(error), status=409, details=error.details)
    if isinstance(error, ClassificationValidationError):
        return fail_api(str(error), status=422, details=error.details)
    if isinstance(error, ValueError):
        return fail_api(str(error), status=404)
    LOGGER.error("分类成果接口发生内部错误", exc_info=error)
    return fail_api("分类成果服务暂时不可用", status=500)


@project_api.get("/<int:project_id>/outputs/inference/<int:fid>/<filename>")
@login_required
def project_inference_output_api(project_id, fid, filename):
    project = Project.query.filter_by(id=project_id, deleted_at=None).first()
    if project is None:
        return fail_api("项目不存在"), 404
    if not any(binding.mine_fid == fid for binding in project.mines):
        return fail_api("矿山不属于当前项目"), 404
    if Path(filename).name != filename or not filename.startswith(f"{fid}+"):
        return fail_api("结果文件名非法"), 400
    suffix = Path(filename).suffix.lower()
    if suffix not in {".png", ".json", ".csv", ".tif"}:
        return fail_api("结果文件类型非法"), 400
    if suffix == ".tif" and not _is_label_geotiff_filename(fid, filename):
        return fail_api("结果文件类型非法"), 400
    try:
        target = resolve_storage_path(
            get_storage_root(),
            Path("projects") / str(project_id) / "outputs" / "inference" / str(fid) / filename,
        )
    except ValueError as error:
        return fail_api(str(error)), 400
    if not target.is_file():
        return fail_api("项目推理结果不存在"), 404
    return send_from_directory(str(target.parent), target.name)


# 1×1 透明 PNG，与 BFF 瓦片路由（miner/routes/tiles.js 的 TRANSPARENT_TILE_PNG）同一张。
# 2026-12-02 生产走查：此前两处用的都是网上广泛复制的那段"透明 PNG"，解码出来其实是半透明
# 蓝色像元（B=255、A=127），浏览器把 1×1 拉伸成整格色块。下面这段按 PNG 规范生成，RGBA 全 0
# （test_classification_result_api.py 会解回去核对 alpha）。
TRANSPARENT_TILE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGNgAAIAAAUAAXpeqz8AAAAASUVORK5CYII="
)


@project_api.get("/<int:project_id>/map-resources/<int:resource_id>/tiles/<int:z>/<int:x>/<int:y>.png")
@login_required
def project_map_tile_api(project_id, resource_id, z, x, y):
    # 与 BFF 瓦片路由（miner/routes/tiles.js）同款 1×1 透明 PNG：GeoView 编辑器
    # 直连本路由，超金字塔 maxZoom 的请求此前逐格 404 刷屏（地图渲染正常、纯
    # 控制台噪音，2026-10-28 发现）；对齐业界惯例以 200+透明兜底（2026-11-05）
    transparent = TRANSPARENT_TILE_PNG
    resource = ProjectSpatialResource.query.filter_by(
        id=resource_id,
        project_id=project_id,
        resource_type="basemap",
        status="active",
    ).first()
    if resource is None or not resource.tile_path:
        return fail_api("项目底图资源不存在"), 404
    if z < 0 or x < 0 or y < 0:
        return fail_api("瓦片坐标非法"), 404
    if resource.min_zoom is not None and z < resource.min_zoom:
        return fail_api("项目底图瓦片不存在"), 404
    if resource.max_zoom is not None and z > resource.max_zoom:
        response = current_app.response_class(transparent, mimetype="image/png")
        response.headers["Cache-Control"] = "public, max-age=3600"
        return response
    try:
        target = resolve_storage_path(
            get_storage_root(),
            Path(resource.tile_path) / str(z) / str(x) / f"{y}.png",
        )
    except ValueError:
        return fail_api("瓦片坐标非法"), 404
    if not target.is_file():
        return fail_api("项目底图瓦片不存在"), 404
    return send_from_directory(str(target.parent), target.name)


@project_api.get("")
@login_required
def project_list_api():
    filters = {
        "name": request.args.get("name", type=str),
        "region": request.args.get("region", type=str),
        "status": request.args.get("status", type=str),
        "monitor_year": request.args.get("monitor_year", type=int),
    }
    return success_api(data=list_projects(filters))


@project_api.post("")
@login_required
def project_create_api():
    try:
        return success_api(data=create_project(request.json or {}, actor=_request_actor()))
    except Exception as exc:
        return _project_hub_failure_response(exc, "项目创建失败")


@project_api.get("/<int:project_id>/overview")
@login_required
def project_overview_api(project_id):
    try:
        return _read_model_success_api(get_project_overview(project_id))
    except ValueError as error:
        return fail_api(str(error), status=404)


@project_api.get("/<int:project_id>/assets")
@login_required
def project_assets_api(project_id):
    filters = {
        "asset_type": request.args.get("type", type=str),
        "status": request.args.get("status", type=str),
    }
    try:
        return _read_model_success_api(get_project_assets(project_id, filters))
    except ProjectAssetFilterError as error:
        return fail_api(str(error), status=400)
    except Exception as exc:
        # 失败态收口：内部异常只记日志返回通用文案（此前未捕获会裸 500）
        return business_or_server_failure(
            exc, "项目资产读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>")
@login_required
def project_detail_api(project_id):
    try:
        return success_api(data=get_project_detail(project_id))
    except Exception as exc:
        return business_or_server_failure(exc, "项目详情读取失败", logger=LOGGER)


@project_api.patch("/<int:project_id>")
@login_required
def project_update_api(project_id):
    try:
        return success_api(
            data=update_project(project_id, request.json or {}, actor=_request_actor())
        )
    except Exception as exc:
        return _project_hub_failure_response(exc, "项目更新失败", project_id)


@project_api.put("/<int:project_id>/mines")
@login_required
def project_replace_mines_api(project_id):
    try:
        payload = request.json
        # 请求体形状校验（2026-11-22 回归 P3-1）：裸数组/非对象载荷此前在
        # .get("mines") 上抛 AttributeError 落 500，按 400 客户端错误收口
        if payload is not None and not isinstance(payload, dict):
            return fail_api("请求体必须是包含 mines 数组的 JSON 对象"), 400
        mines = (payload or {}).get("mines")
        if mines is not None and not isinstance(mines, list):
            return fail_api("mines 必须是数组"), 400
        return success_api(
            data=replace_project_mines(
                project_id,
                mines or [],
                actor=_request_actor(),
            )
        )
    except Exception as exc:
        return _project_hub_failure_response(exc, "矿山绑定更新失败", project_id)


@project_api.get("/<int:project_id>/spatial")
@login_required
def project_spatial_api(project_id):
    try:
        return success_api(data=get_project_spatial(project_id))
    except Exception as exc:
        return _spatial_failure_response(exc, "空间资源读取失败", project_id)


@project_api.post("/<int:project_id>/spatial/mines/preview")
@login_required
def project_mines_preview_api(project_id):
    try:
        payload = request.json or {}
        return success_api(data=preview_mine_vector(payload.get("filename"), payload.get("content")))
    except Exception as exc:
        return _spatial_failure_response(exc, "矿山文件预览失败", project_id)


@project_api.post("/<int:project_id>/spatial/mines")
@login_required
def project_mines_import_api(project_id):
    try:
        payload = request.json or {}
        return success_api(
            data=import_mine_vector(
                project_id,
                payload.get("filename"),
                payload.get("content"),
                payload.get("field_mapping") or {},
                actor=_request_actor(),
            )
        )
    except Exception as exc:
        return _spatial_failure_response(exc, "矿山导入失败", project_id)


@project_api.get("/<int:project_id>/spatial/basemap-candidates")
@login_required
def project_basemap_candidates_api(project_id):
    try:
        return success_api(data={"items": list_basemap_candidates(project_id)})
    except Exception as exc:
        return _spatial_failure_response(exc, "底图候选读取失败", project_id)


@project_api.post("/<int:project_id>/spatial/basemap-upload")
@login_required
def project_basemap_upload_api(project_id):
    """底图网页上传（2026-10-31）：浏览器 octet-stream 流式直传，后端为校验与
    落盘的唯一权威（BFF 仅鉴权与流式转发，不落盘业务数据——受控存储接口归后端）。
    重名 409 / 坏扩展名或非法文件名 400 / 超限 413。"""
    try:
        try:
            result = receive_basemap_upload(project_id, request.args.get("filename", ""), request.stream)
        except Conflict:
            # 重名在读取正文前就能判定。未读完即关闭连接会触发 TCP 重置，BFF 收不到 409。
            if (request.content_length or 0) > MAX_BASEMAP_UPLOAD_BYTES:
                raise RequestEntityTooLarge("底图文件超过 15GB 上限")
            remaining = MAX_BASEMAP_UPLOAD_BYTES
            while chunk := request.stream.read(256 * 1024):
                remaining -= len(chunk)
                if remaining < 0:
                    raise RequestEntityTooLarge("底图文件超过 15GB 上限")
            raise
        return success_api(data=result)
    except Exception as exc:
        return _spatial_failure_response(exc, "底图上传失败", project_id)


@project_api.post("/<int:project_id>/spatial/basemap-tileset-register")
@login_required
def project_basemap_tileset_register_api(project_id):
    """甲方预切瓦片包直挂登记（2026-11-01 后续项③）：候选为 incoming/ 下的
    XYZ 瓦片目录——探测结构后原子拷贝到规范 tile_path 并直接激活（跳过切片），
    不建 spatial job。"""
    payload = request.get_json(silent=True) or {}
    try:
        return success_api(
            data=register_basemap_tileset(
                project_id, payload.get("candidate"), actor=session.get("admin_username") or "system"
            )
        )
    except Exception as exc:
        return _spatial_failure_response(exc, "瓦片集登记失败", project_id)


@project_api.post("/<int:project_id>/spatial/basemap-upload/init")
@login_required
def project_basemap_upload_init_api(project_id):
    """底图分片 init（2026-11-01 后续项①）：底图预检 + 复用 100GB 分片会话。
    会话暂存 static/upload/.chunks，complete 阶段合并落盘 incoming/。"""
    payload = request.get_json(silent=True) or {}
    try:
        state = init_basemap_chunked_upload(
            project_id, payload, owner=session.get("admin_username")
        )
    except upload_sessions.UploadSessionError as error:
        return fail_api(str(error)), 400
    except Exception as exc:
        return _spatial_failure_response(exc, "底图分片初始化失败", project_id)
    return success_api(data=state)


@project_api.post("/<int:project_id>/spatial/basemap-upload/chunk/<session_id>/<int:index>")
@login_required
def project_basemap_upload_chunk_api(project_id, session_id, index):
    """底图分片接收：octet-stream 原始体，幂等（重传覆盖）。"""
    try:
        written = upload_sessions.write_chunk(
            session_id,
            index,
            request.stream,
            declared_sha256=request.headers.get("X-Chunk-Sha256"),
            owner=session.get("admin_username"),
        )
    except upload_sessions.UploadSessionError as error:
        return fail_api(str(error)), 400
    return success_api(data={"session_id": session_id, "index": index, "bytes": written})


@project_api.post("/<int:project_id>/spatial/basemap-upload/complete/<session_id>")
@login_required
def project_basemap_upload_complete_api(project_id, session_id):
    """底图分片 complete：合并会话 → incoming/<safe_name>（staging 原子转正），
    done 幂等。重名 409 / 分块缺失或大小不符 400。"""
    payload = request.get_json(silent=True) or {}
    try:
        data = complete_basemap_chunked_upload(
            project_id, session_id, payload.get("filename"), owner=session.get("admin_username")
        )
        return success_api(data=data)
    except upload_sessions.UploadSessionError as error:
        return fail_api(str(error)), 400
    except Exception as exc:
        return _spatial_failure_response(exc, "底图分片合并失败", project_id)


def _request_zoom(value, default):
    """min/max zoom 路由层校验：非整数时返回 None（解释器报错原文不下发客户端）。"""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


@project_api.get("/<int:project_id>/spatial/basemaps/retained")
@login_required
def project_retained_basemaps_api(project_id):
    try:
        return success_api(data={"items": list_retained_basemaps(project_id)})
    except Exception as exc:
        return _spatial_failure_response(exc, "历史底图读取失败", project_id)


@project_api.post("/<int:project_id>/spatial/basemaps/<int:resource_id>/reactivate")
@login_required
def project_basemap_reactivate_api(project_id, resource_id):
    try:
        return success_api(
            data=reactivate_basemap(
                project_id, resource_id, actor=_request_actor()
            )
        )
    except Exception as exc:
        return _spatial_failure_response(exc, "底图重新激活失败", project_id)


@project_api.post("/<int:project_id>/spatial/basemaps")
@login_required
def project_basemap_register_api(project_id):
    try:
        payload = request.json or {}
        min_zoom = _request_zoom(payload.get("min_zoom"), 8)
        # max_zoom 不传时由服务层按影像原生分辨率决定（原先默认 15 级，高清底图的清晰度被丢掉）
        max_zoom_given = payload.get("max_zoom") is not None
        max_zoom = _request_zoom(payload.get("max_zoom"), None) if max_zoom_given else None
        if min_zoom is None or (max_zoom_given and max_zoom is None):
            return fail_api(msg="min_zoom/max_zoom 必须是整数", status=422)
        return success_api(
            data=register_basemap(
                project_id,
                payload.get("candidate"),
                min_zoom,
                max_zoom,
                actor=_request_actor(),
            )
        )
    except Exception as exc:
        return _spatial_failure_response(exc, "底图处理启动失败", project_id)


@project_api.get("/<int:project_id>/spatial/jobs/<string:job_id>")
@login_required
def project_spatial_job_api(project_id, job_id):
    try:
        return success_api(data=get_spatial_job(project_id, job_id))
    except Exception as exc:
        return _spatial_failure_response(exc, "空间任务读取失败", project_id)


@project_api.post("/<int:project_id>/spatial/jobs/<string:job_id>/retry")
@login_required
def project_spatial_job_retry_api(project_id, job_id):
    try:
        return success_api(data=retry_spatial_job(project_id, job_id, actor=_request_actor()))
    except Exception as exc:
        return _spatial_failure_response(exc, "空间任务重试失败", project_id)


@project_api.post("/<int:project_id>/spatial/jobs/<string:job_id>/cancel")
@login_required
def project_spatial_job_cancel_api(project_id, job_id):
    try:
        return success_api(data=cancel_spatial_job(project_id, job_id, actor=_request_actor()))
    except Exception as exc:
        return _spatial_failure_response(exc, "空间任务取消失败", project_id)


@project_api.get("/<int:project_id>/map/manifest")
@login_required
def project_map_manifest_api(project_id):
    try:
        return success_api(data=get_project_map_manifest(project_id))
    except Exception as exc:
        return business_or_server_failure(
            exc, "项目地图清单读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/classification-results")
@login_required
def project_classification_results_list_api(project_id):
    """分类成果清单（M3 编辑导航入口数据）。"""
    try:
        from applications.project_hub.mine_traceability import (
            list_project_classification_results,
        )

        return success_api(data=list_project_classification_results(project_id))
    except Exception as exc:
        return business_or_server_failure(
            exc, "分类成果清单读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/classification-results/<int:result_id>")
@login_required
def classification_result_api(project_id, result_id):
    try:
        return success_api(data=get_classification_result(project_id, result_id))
    except Exception as error:
        return _classification_error_response(error)


@project_api.get("/<int:project_id>/classification-results/<int:result_id>/source-imagery")
@login_required
def classification_result_source_imagery_api(project_id, result_id):
    """编辑器近距离底图：成果当年的原始影像（矿区窗口，EPSG:3857 四角配准）。"""
    try:
        from applications.project_hub.editor_imagery import get_result_source_imagery

        return success_api(data=get_result_source_imagery(project_id, result_id))
    except Exception as error:
        return _classification_error_response(error)


@project_api.get("/<int:project_id>/classification-results/<int:result_id>/source-imagery.png")
@login_required
def classification_result_source_imagery_png_api(project_id, result_id):
    try:
        from applications.project_hub.editor_imagery import (
            EditorImageryUnavailable,
            get_result_source_imagery_png,
        )

        png_path = get_result_source_imagery_png(project_id, result_id)
    except EditorImageryUnavailable as error:
        return fail_api(str(error)), 404
    except Exception as error:
        return _classification_error_response(error)
    response = send_from_directory(str(png_path.parent), png_path.name, mimetype="image/png")
    # 地址带内容版本号（缓存键），可长期缓存
    response.headers["Cache-Control"] = "private, max-age=86400"
    return response


@project_api.get("/<int:project_id>/classification-results/<int:result_id>/revisions")
@login_required
def classification_revision_list_api(project_id, result_id):
    try:
        return success_api(data=list_classification_revisions(project_id, result_id))
    except Exception as error:
        return _classification_error_response(error)


@project_api.get("/<int:project_id>/classification-results/<int:result_id>/revisions/compare")
@login_required
def classification_revision_compare_api(project_id, result_id):
    from applications.project_hub.classification_results import compare_classification_revisions

    try:
        numbers = []
        for field in ("from_revision", "to_revision"):
            values = request.args.getlist(field)
            text = values[0] if len(values) == 1 else ""
            if not text.isascii() or not text.isdigit() or len(text) > 16 or int(text) > 2 ** 53 - 1:
                raise ClassificationValidationError("版本参数无效", {"field":field, "reason":"必须是非负安全整数"})
            numbers.append(int(text))
        return success_api(data=compare_classification_revisions(project_id, result_id, *numbers))
    except Exception as error:
        return _classification_error_response(error)


@project_api.get("/<int:project_id>/classification-results/<int:result_id>/quality-review")
@login_required
def classification_result_quality_review_api(project_id, result_id):
    """成果质量复核（优化建议三.3）：质检统计+细碎图斑疑似线索，只读。"""
    from applications.project_hub.quality_review import (
        build_result_quality_review,
        validate_threshold,
    )

    # 阈值校验前置完整化（数字+范围），异常分型不依赖消息字符串匹配
    try:
        threshold = validate_threshold(request.args.get("small_area_threshold_m2"))
    except ValueError as error:
        return fail_api(str(error), status=400)
    try:
        return success_api(data=build_result_quality_review(project_id, result_id, threshold))
    except Exception as error:
        return _classification_error_response(error)


def _read_json_body(limit):
    """读 JSON 请求体，超过 limit 字节的不再往下读。返回 (payload, 字节数, 是否超限)。

    全局的 MAX_CONTENT_LENGTH 是 GB 级（给影像上传用的），而保存与三个几何接口只收几十 KB 到几 MB 的 JSON。
    此前它们先把整个请求体读进内存再判断是否超过 10 MiB（2026-11-24 核查）。现在：请求声明了
    Content-Length 且超限的，读都不读就拒绝；没声明（分块传输）的最多读到 limit + 1 字节。
    payload 的判定与 request.get_json(silent=True) 相同：不是 JSON、或解析不了，都是 None。
    """
    if request.content_length is not None and request.content_length > limit:
        return None, request.content_length, True
    raw_body = request.stream.read(limit + 1)
    if len(raw_body) > limit:
        return None, len(raw_body), True
    payload = None
    if raw_body and request.is_json:
        try:
            payload = json.loads(raw_body)
        except ValueError:
            payload = None
    return payload, len(raw_body), False


def _classification_geometry_request(project_id, result_id, handler):
    """编辑期几何接口（校验 / 简化 / 合并）的公共外壳：读请求体、限大小、统一错误映射。

    超限的请求体交给处理函数，由它按「请求 JSON 超过 10 MiB」拒绝（与保存接口同一条规则）。
    """
    payload, body_size, oversized = _read_json_body(MAX_SAVE_BODY_BYTES)
    if payload is None and not oversized:
        return fail_api(
            "几何请求不合法",
            status=422,
            details={"field": "body", "reason": "必须提交 JSON"},
        )
    try:
        return success_api(data=handler(project_id, result_id, payload, body_size=body_size))
    except Exception as error:
        return _classification_error_response(error)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/geometry/validate")
@login_required
def classification_geometry_validate_api(project_id, result_id):
    """编辑操作完成后校验改动的面：结论与保存完全相同，只读。"""
    from applications.project_hub.classification_results import validate_result_geometries

    return _classification_geometry_request(project_id, result_id, validate_result_geometries)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/geometry/simplify")
@login_required
def classification_geometry_simplify_api(project_id, result_id):
    """消除锯齿：GEOS 拓扑保持简化，容差按成果的像元与图斑面积自适应，结果必须通过保存同款判定与精度门槛。只读。"""
    from applications.project_hub.classification_results import simplify_result_geometries

    return _classification_geometry_request(project_id, result_id, simplify_result_geometries)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/geometry/union")
@login_required
def classification_geometry_union_api(project_id, result_id):
    """合并面：GEOS unary_union，结果必须通过保存同款判定。只读。"""
    from applications.project_hub.classification_results import union_result_geometries

    return _classification_geometry_request(project_id, result_id, union_result_geometries)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/geometry/topology-check")
@login_required
def classification_topology_check_api(project_id, result_id):
    from applications.project_hub.classification_results import check_classification_topology

    return _classification_geometry_request(project_id, result_id, check_classification_topology)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/geometry/split")
@login_required
def classification_geometry_split_api(project_id, result_id):
    from applications.project_hub.classification_results import split_result_geometry

    return _classification_geometry_request(project_id, result_id, split_result_geometry)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/revisions/checked")
@login_required
def classification_checked_revision_save_api(project_id, result_id):
    from applications.project_hub.classification_results import save_checked_classification_revision

    payload, body_size, oversized = _read_json_body(MAX_SAVE_BODY_BYTES)
    if payload is None and not oversized:
        return fail_api("分类成果保存数据不合法", status=422, details={"field": "body", "reason": "必须提交 JSON"})
    try:
        return success_api(data=save_checked_classification_revision(
            project_id, result_id, payload, actor=_request_actor(), body_size=body_size,
        ))
    except Exception as error:
        return _classification_error_response(error)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/revisions/rollback-preview")
@login_required
def classification_rollback_preview_api(project_id, result_id):
    from applications.project_hub.classification_results import preview_classification_rollback

    return _classification_geometry_request(project_id, result_id, preview_classification_rollback)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/revisions/rollback")
@login_required
def classification_rollback_api(project_id, result_id):
    from applications.project_hub.classification_results import rollback_classification_revision

    payload, body_size, oversized = _read_json_body(MAX_SAVE_BODY_BYTES)
    if payload is None and not oversized:
        return fail_api("回滚请求不合法", status=422, details={"field":"body", "reason":"必须提交 JSON"})
    try:
        return success_api(data=rollback_classification_revision(project_id, result_id, payload, actor=_request_actor(), body_size=body_size))
    except Exception as error:
        return _classification_error_response(error)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/revisions")
@login_required
def classification_revision_save_api(project_id, result_id):
    payload, body_size, oversized = _read_json_body(MAX_SAVE_BODY_BYTES)
    if payload is None and not oversized:
        return fail_api(
            "分类成果保存数据不合法",
            status=422,
            details={"field": "body", "reason": "必须提交 JSON"},
        )
    try:
        return success_api(
            data=save_classification_revision(
                project_id,
                result_id,
                payload,
                # actor 语义统一为用户名（与其余活动记录一致），混用 user_id 会导致审计无法按人追溯
                actor=_request_actor(),
                body_size=body_size,
            )
        )
    except Exception as error:
        return _classification_error_response(error)


@project_api.post("/<int:project_id>/classification-results/<int:result_id>/export")
@login_required
def classification_result_export_api(project_id, result_id):
    # 只读 1 个字节判断有没有请求体：不为拒绝一个大请求体而把它整个读进内存
    if (request.content_length or 0) > 0 or request.stream.read(1):
        return fail_api(
            "分类成果导出不接受请求体",
            status=422,
            details={"field": "body", "reason": "导出仅使用服务器当前版本"},
        )
    try:
        result, feature_collection = export_current_classification_result(project_id, result_id)
    except Exception as error:
        return _classification_error_response(error)
    return send_file(
        BytesIO(json.dumps(feature_collection, ensure_ascii=False).encode("utf-8")),
        mimetype="application/geo+json",
        as_attachment=True,
        download_name=f"classification-result-{result.id}-revision-{result.current_revision_no}.geojson",
    )


@project_api.get("/<int:project_id>/geojson")
@login_required
def project_geojson_api(project_id):
    try:
        return success_api(data=get_project_geojson(project_id))
    except Exception as exc:
        return business_or_server_failure(
            exc, "项目数据读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/stats")
@login_required
def project_stats_api(project_id):
    try:
        return success_api(data=get_project_stats(project_id))
    except Exception as exc:
        return business_or_server_failure(
            exc, "项目数据读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/mines/search")
@login_required
def project_mines_search_api(project_id):
    try:
        return success_api(data=search_project_mines(project_id, request.args.get("q")))
    except Exception as exc:
        return business_or_server_failure(
            exc, "项目数据读取失败", logger=LOGGER, business_status=404
        )


def _index_workbook_upload(payload):
    """指数 Excel 上传：JSON 体里的 filename + content_b64（与矿山边界导入同一套 JSON 传法）。"""
    filename = Path(str(payload.get("filename") or "").strip()).name
    if not filename:
        raise ProjectStorageValidationError("缺少文件名")
    encoded = payload.get("content_b64")
    if not isinstance(encoded, str) or not encoded.strip():
        raise ProjectStorageValidationError("缺少文件内容，请重新选择文件")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise ProjectStorageValidationError("文件内容无法解码，请重新选择文件") from exc
    index_type = payload.get("index_type") or None
    if index_type is not None and not isinstance(index_type, str):
        raise ProjectStorageValidationError("指数类型不合法")
    return filename, content, index_type


@project_api.get("/<int:project_id>/indices")
@login_required
def project_indices_api(project_id):
    """项目里四种指数的现状（多少座矿山有数、来源、周期、来源表），给「指数数据」面板用。"""
    try:
        return success_api(data=project_index_summary(_get_project_or_404(project_id)))
    except Exception as exc:
        return _project_hub_failure_response(exc, "指数数据读取失败", project_id)


@project_api.post("/<int:project_id>/indices/preview")
@login_required
def project_indices_preview_api(project_id):
    """上传一份历史指数 Excel 做预览：字段校验、矿山匹配、将写入的点数、与现有数据的冲突。不写任何文件。"""
    payload, error = _json_object_payload()
    if error:
        return error
    try:
        filename, content, index_type = _index_workbook_upload(payload)
        overwrite = payload.get("overwrite", False)
        if not isinstance(overwrite, bool):
            raise ProjectStorageValidationError("overwrite 必须是布尔值")
        project = _get_project_or_404(project_id)
        return success_api(data=preview_import(project, content, filename, index_type, overwrite=overwrite))
    except Exception as exc:
        return _project_hub_failure_response(exc, "指数文件预览失败", project_id)


@project_api.post("/<int:project_id>/indices/import")
@login_required
def project_indices_import_api(project_id):
    """导入历史指数 Excel。dry_run 缺省为 true：不带 dry_run=false 就只返回差异统计，不写文件。"""
    payload, error = _json_object_payload()
    if error:
        return error
    try:
        filename, content, index_type = _index_workbook_upload(payload)
        project = _get_project_or_404(project_id)
        if project.status == "archived":
            raise ProjectStorageValidationError("项目已归档，不能导入指数数据；请先恢复项目")
        dry_run = payload.get("dry_run", True)
        if not isinstance(dry_run, bool):
            raise ProjectStorageValidationError("dry_run 必须是布尔值")
        overwrite = payload.get("overwrite", False)
        if not isinstance(overwrite, bool):
            raise ProjectStorageValidationError("overwrite 必须是布尔值")
        return success_api(data=apply_import(
            project, content, filename, index_type, overwrite=overwrite, dry_run=dry_run, actor=_request_actor(),
        ))
    except Exception as exc:
        return _project_hub_failure_response(exc, "指数数据导入失败", project_id)


@project_api.get("/<int:project_id>/mines/indices")
@login_required
def project_mines_indices_api(project_id):
    fid = request.args.get("fid")
    if not fid:
        return fail_api("缺少参数 fid", status=400)
    try:
        return success_api(data=get_project_mine_indices(project_id, fid))
    except Exception as exc:
        return business_or_server_failure(
            exc, "项目数据读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/mines/original-imagery")
@login_required
def project_mines_original_imagery_api(project_id):
    fid = request.args.get("fid")
    if not fid:
        return fail_api("缺少参数 fid", status=400)
    try:
        return success_api(data=list_project_original_imagery(project_id, fid))
    except Exception as exc:
        return business_or_server_failure(
            exc, "项目数据读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/imagery/candidates")
@login_required
def project_imagery_candidates_api(project_id):
    """可操作影像清单（S3）：数据集 imagery + 推理输入。"""
    try:
        from applications.project_hub.imagery_processing import list_imagery_candidates

        return success_api(data=list_imagery_candidates(project_id))
    except Exception as exc:
        return business_or_server_failure(
            exc, "影像清单读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/imagery/preview")
@login_required
def project_imagery_preview_api(project_id):
    """影像预览（S3）：降采样 RGB PNG + 4326 bounds，影像上手绘的地理绑定底图。"""
    try:
        from applications.project_hub.imagery_processing import ImageryProcessingError, preview_imagery

        return success_api(data=preview_imagery(
            project_id, request.args.get("source"), request.args.get("max_size", type=int)
        ))
    except ImageryProcessingError as exc:
        return fail_api(str(exc)), 400
    except Exception as exc:
        return business_or_server_failure(exc, "影像预览生成失败", logger=LOGGER)


@project_api.post("/<int:project_id>/imagery/clip")
@login_required
def project_imagery_clip_api(project_id):
    """范围裁剪（S3）：多边形/矿山边界 + 外扩（米）。"""
    try:
        from applications.project_hub.imagery_processing import ImageryProcessingError, clip_imagery

        return success_api(data=clip_imagery(project_id, request.get_json(silent=True) or {}))
    except ImageryProcessingError as exc:
        return fail_api(str(exc)), 400
    except Exception as exc:
        return business_or_server_failure(exc, "影像裁剪失败", logger=LOGGER)


@project_api.post("/<int:project_id>/imagery/slice")
@login_required
def project_imagery_slice_api(project_id):
    """自动切片（S3）：固定像素/固定面积网格，实体切片登记数据集。"""
    try:
        from applications.project_hub.imagery_processing import ImageryProcessingError, slice_imagery

        return success_api(data=slice_imagery(project_id, request.get_json(silent=True) or {}))
    except ImageryProcessingError as exc:
        return fail_api(str(exc)), 400
    except Exception as exc:
        return business_or_server_failure(exc, "影像切片失败", logger=LOGGER)


@project_api.get("/<int:project_id>/mines/parcel-summary")
@login_required
def project_mines_parcel_summary_api(project_id):
    """图斑清单（M3 补交）：每矿山图斑数/最新年份/最近解译时间。"""
    try:
        from applications.project_hub.parcel_summary import build_parcel_summary

        page = max(1, request.args.get("page", 1, type=int) or 1)
        limit = min(200, max(1, request.args.get("limit", 50, type=int) or 50))
        return success_api(data=build_parcel_summary(
            project_id, page=page, limit=limit, fid_filter=request.args.get("fid"),
        ))
    except ValueError as exc:
        return fail_api(str(exc)), 400
    except Exception as exc:
        return business_or_server_failure(
            exc, "图斑清单读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/mines/<int:fid>/traceability")
@login_required
def project_mine_traceability_api(project_id, fid):
    """图斑溯源（M3）：按矿山一键调取历年成果/占比/修订/变化/指数。"""
    try:
        from applications.project_hub.mine_traceability import build_mine_traceability

        return success_api(data=build_mine_traceability(project_id, fid))
    except Exception as exc:
        return business_or_server_failure(
            exc, "图斑溯源数据读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/mines/original-imagery/<job_id>/download")
@login_required
def project_mines_original_imagery_download_api(project_id, job_id):
    try:
        path = resolve_project_original_imagery_download(project_id, job_id)
    except FileNotFoundError as exc:
        return fail_api(str(exc)), 404
    except Exception as exc:
        return business_or_server_failure(
            exc, "原始影像读取失败", logger=LOGGER, business_status=404
        )
    return send_file(path, as_attachment=True, download_name=path.name)


@project_api.get("/<int:project_id>/mines/change-matrix")
@login_required
def project_mines_change_matrix_api(project_id):
    fid = request.args.get("fid")
    if not fid:
        return fail_api("缺少参数 fid", status=400)
    try:
        return success_api(data=get_project_change_matrix(project_id, fid))
    except Exception as exc:
        return business_or_server_failure(
            exc, "项目数据读取失败", logger=LOGGER, business_status=404
        )


@project_api.get("/<int:project_id>/mines/trend-report")
@login_required
def project_mines_trend_report_api(project_id):
    try:
        return success_api(
            data=get_project_trend_report(
                project_id,
                request.args.get("fid"),
                class_name=request.args.get("class_name"),
                direction=request.args.get("direction"),
            )
        )
    except Exception as exc:
        return business_or_server_failure(
            exc, "项目数据读取失败", logger=LOGGER, business_status=404
        )


@project_api.post("/<int:project_id>/datasets")
@login_required
def project_dataset_create_api(project_id):
    try:
        return success_api(
            data=create_dataset(project_id, request.json or {}, actor=_request_actor())
        )
    except ProjectStorageValidationError as exc:
        return fail_api(str(exc), status=422)
    except ProjectNotFoundError as exc:
        return fail_api(str(exc), status=404)
    except ValueError as exc:
        return fail_api(str(exc), status=400)
    except Exception as exc:
        return _project_hub_failure_response(exc, "影像登记失败", project_id)


@project_api.delete("/<int:project_id>/datasets/<int:dataset_id>")
@login_required
def project_dataset_delete_api(project_id, dataset_id):
    """删除影像登记（2026-11 验收遗留项）：被推理任务引用或成果目录 409。"""
    try:
        return success_api(
            data=delete_dataset(project_id, dataset_id, actor=_request_actor())
        )
    except DatasetDeleteNotAllowed as exc:
        return fail_api(str(exc), status=409)
    except ValueError as exc:
        return fail_api(str(exc), status=404)
    except Exception as exc:
        return business_or_server_failure(exc, "数据集删除失败", logger=LOGGER)


@project_api.post("/<int:project_id>/undelete")
@login_required
def project_undelete_api(project_id):
    """从回收站恢复已删除项目（trash 目录移回 + 软删位清除）。

    与 POST /restore（归档→active）是不同通道：undelete 回到删除前的生命周期状态。
    """
    try:
        return success_api(data=undelete_project(project_id, actor=_request_actor()))
    except ProjectUndeleteNotAllowed as exc:
        return fail_api(str(exc), status=409)
    except ValueError as exc:
        return fail_api(str(exc), status=404)
    except Exception as exc:
        return business_or_server_failure(exc, "项目恢复失败", logger=LOGGER)


@project_api.get("/<int:project_id>/timeline")
@login_required
def project_timeline_api(project_id):
    try:
        return success_api(data=get_project_timeline(project_id))
    except Exception as exc:
        return _project_hub_failure_response(exc, "项目活动读取失败", project_id)


@project_api.get("/trash")
@login_required
def project_trash_api():
    """回收站清单：已删除且未彻底删除的项目（恢复走 POST /<id>/undelete，清空走 DELETE /<id>/purge）。"""
    try:
        return success_api(data=list_trash_projects())
    except Exception as exc:
        return business_or_server_failure(exc, "回收站读取失败", logger=LOGGER)


@project_api.delete("/<int:project_id>/purge")
@login_required
def project_purge_api(project_id):
    """彻底删除回收站里的项目：清掉业务数据与回收站目录，不可恢复，只留删除记录。"""
    try:
        return success_api(data=purge_project(project_id, actor=_request_actor()))
    except ProjectPurgeNotAllowed as exc:
        return fail_api(str(exc), status=409)
    except ValueError as exc:
        return fail_api(str(exc), status=404)
    except Exception as exc:
        return business_or_server_failure(exc, "项目彻底删除失败", logger=LOGGER)


@project_api.delete("/<int:project_id>")
@login_required
def project_delete_api(project_id):
    """删除项目：移入回收站（活动项目也可直接删；有进行中任务的拒删）。"""
    try:
        return success_api(data=delete_project(project_id, actor=_request_actor()))
    except ProjectDeleteNotAllowed as exc:
        return fail_api(str(exc), status=409)
    except ValueError as exc:
        return fail_api(str(exc), status=404)
    except Exception as exc:
        return business_or_server_failure(exc, "项目删除失败", logger=LOGGER)


@project_api.post("/batch/archive")
@login_required
def project_batch_archive_api():
    payload = request.get_json(silent=True) or {}
    project_ids = payload.get("project_ids")
    if not isinstance(project_ids, list) or not project_ids:
        return fail_api("project_ids 必须是非空数组", status=422)
    if len(project_ids) > 100:
        return fail_api("单次批量操作最多 100 个项目", status=422)
    try:
        return success_api(
            data=batch_archive_projects(project_ids, actor=_request_actor())
        )
    except ValueError as exc:
        return fail_api(str(exc), status=400)


@project_api.post("/batch/delete")
@login_required
def project_batch_delete_api():
    payload = request.get_json(silent=True) or {}
    project_ids = payload.get("project_ids")
    if not isinstance(project_ids, list) or not project_ids:
        return fail_api("project_ids 必须是非空数组", status=422)
    if len(project_ids) > 100:
        return fail_api("单次批量操作最多 100 个项目", status=422)
    try:
        return success_api(
            data=batch_delete_projects(project_ids, actor=_request_actor())
        )
    except ValueError as exc:
        return fail_api(str(exc), status=400)


@project_api.post("/<int:project_id>/archive")
@login_required
def project_archive_api(project_id):
    try:
        return success_api(data=archive_project(project_id, actor=_request_actor()))
    except Exception as exc:
        return _project_hub_failure_response(exc, "项目归档失败", project_id)


@project_api.post("/<int:project_id>/restore")
@login_required
def project_restore_api(project_id):
    try:
        return success_api(data=restore_project(project_id, actor=_request_actor()))
    except Exception as exc:
        return _project_hub_failure_response(exc, "项目恢复失败", project_id)


@project_api.post("/<int:project_id>/exports")
@login_required
def project_export_create_api(project_id):
    payload, error = _json_object_payload()
    if error is not None:
        return error
    try:
        return success_api(
            data=create_export(project_id, payload, actor=_request_actor())
        )
    except ProjectStorageValidationError as exc:
        return fail_api(str(exc), status=422)
    except ProjectNotFoundError as exc:
        return fail_api(str(exc), status=404)
    except ValueError as exc:
        return fail_api(str(exc), status=400)
    except Exception as exc:
        # 保持既有 500 响应文案"项目导出失败，请检查服务日志"不变
        return _project_hub_failure_response(exc, "项目导出失败", project_id)


@project_api.get("/<int:project_id>/exports")
@login_required
def project_export_list_api(project_id):
    try:
        return success_api(data=list_exports(project_id))
    except Exception as exc:
        return business_or_server_failure(exc, "项目导出记录读取失败", logger=LOGGER)


@project_api.post("/<int:project_id>/backups")
@login_required
def project_backup_create_api(project_id):
    payload, error = _json_object_payload()
    if error is not None:
        return error
    try:
        return success_api(
            data=create_backup(project_id, payload, actor=_request_actor())
        )
    except ProjectStorageValidationError as exc:
        return fail_api(str(exc), status=422)
    except ProjectNotFoundError as exc:
        return fail_api(str(exc), status=404)
    except ValueError as exc:
        return fail_api(str(exc), status=400)
    except Exception as exc:
        return _project_hub_failure_response(exc, "项目配置快照创建失败", project_id)


@project_api.post("/<int:project_id>/backups/import")
@login_required
def project_backup_import_api(project_id):
    """跨环境快照导入（M2）：JSON body 直传 manifest（与 KML 上传同模式）。"""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or not isinstance(payload.get("manifest"), dict):
        return fail_api("请求必须包含 manifest 对象", status=422)
    try:
        return success_api(
            data=import_backup_manifest(
                project_id, payload["manifest"], actor=_request_actor()
            )
        )
    except ProjectStorageValidationError as exc:
        return fail_api(str(exc), status=422)
    except ValueError as exc:
        return fail_api(str(exc), status=404)
    except Exception as exc:
        return business_or_server_failure(exc, "快照导入失败", logger=LOGGER)


@project_api.get("/<int:project_id>/backups")
@login_required
def project_backup_list_api(project_id):
    try:
        return success_api(data=list_backups(project_id))
    except Exception as exc:
        return business_or_server_failure(exc, "项目快照列表读取失败", logger=LOGGER)


@project_api.get("/<int:project_id>/exports/<int:export_id>/artifact")
@login_required
def project_export_artifact_download_api(project_id, export_id):
    """导出制品下载（数据管理闭环）：受控目录校验后按附件返回。"""
    try:
        _record, path, download_name = resolve_project_export_artifact(project_id, export_id)
    except ProjectStorageValidationError as exc:
        return fail_api(str(exc), status=404)
    except ValueError as exc:
        return fail_api(str(exc), status=409)
    except FileNotFoundError as exc:
        return fail_api(str(exc) or "导出制品文件不存在"), 404
    return send_file(path, as_attachment=True, download_name=download_name)


@project_api.get("/<int:project_id>/backups/<int:backup_id>/manifest")
@login_required
def project_backup_manifest_download_api(project_id, backup_id):
    """配置快照清单下载：跨环境导入的输入文件。"""
    try:
        record, path = resolve_project_backup_manifest(project_id, backup_id)
    except ProjectStorageValidationError as exc:
        return fail_api(str(exc), status=404)
    except ValueError as exc:
        return fail_api(str(exc), status=409)
    except FileNotFoundError as exc:
        return fail_api(str(exc) or "快照清单文件不存在"), 404
    return send_file(path, as_attachment=True, download_name=f"snapshot-{backup_id}-manifest.json")


@project_api.post("/<int:project_id>/backups/<int:backup_id>/restore")
@login_required
def project_backup_restore_api(project_id, backup_id):
    try:
        return success_api(
            data=restore_backup(project_id, backup_id, actor=_request_actor())
        )
    except ProjectStorageValidationError as exc:
        return fail_api(str(exc), status=422)
    except ProjectNotFoundError as exc:
        return fail_api(str(exc), status=404)
    except ValueError as exc:
        return fail_api(str(exc), status=400)
    except Exception:
        LOGGER.exception(
            "项目配置快照恢复失败 project_id=%s backup_id=%s", project_id, backup_id
        )
        return fail_api("项目配置快照恢复失败，请检查服务日志", status=500)
