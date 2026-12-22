import json

from flask import Blueprint, request
from sqlalchemy import case, desc, func

from applications.auth.guard import ensure_logged_in
from applications.common.curd import model_to_dicts
from applications.common.utils import type_utils
from applications.common.utils.http import fail_api, success_api, table_api
from applications.common.utils.type_utils import items_handle
from applications.extensions import db
from applications.interface.spectral_history import load_spectral_detail
from applications.interface.standalone_results import purge_orphaned_standalone_outputs, standalone_job_ids_in
from applications.models.analysis import Analysis
from applications.models.project import Project
from applications.schemas import AnalysisSchema

history_api = Blueprint('history_api', __name__, url_prefix='/api/history')


@history_api.before_request
def require_history_auth():
    return ensure_logged_in()
"""
    查询我的历史记录
"""


@history_api.get('/list')
def history_list():
    name = request.args.get("type")
    query = Analysis.query
    if name not in (None, '""', ""):
        query = query.filter_by(type=type_utils.str_to_type(name))
    if name == "光谱指数计算" and "project_id" in request.args:
        project_id = request.args.get("project_id", type=int)
        if not project_id or not 0 < project_id <= 2**63 - 1:
            return fail_api("project_id 必须是正整数"), 400
        if not Project.query.filter_by(id=project_id, deleted_at=None).first():
            return fail_api("项目不存在"), 404
        # 旧记录可能为空或无项目归属。必须在分页前筛选，不能先取全局最近一页。
        metadata = case((func.json_valid(Analysis.data), Analysis.data), else_="{}")
        query = query.filter(func.json_extract(metadata, "$.project_id") == project_id)
    log = query.order_by(desc(Analysis.create_time), desc(Analysis.id)).layui_paginate()
    # 只在序列化副本解析 JSON，避免把 dict 写回 ORM 的字符串字段。
    items = [dict(vars(row), data=_record_data(row.data)) for row in log.items]
    records = model_to_dicts(schema=AnalysisSchema, data=items)
    items_handle(records)
    return table_api(data=records, count=log.total)


def _record_data(raw):
    """历史记录的 data 列。旧记录可能为空或不是合法 JSON：与筛选时的 json_valid 同样对待，
    解析不了的按无数据返回，不让一条坏记录拖垮整页列表。"""
    try:
        value = json.loads(raw) if raw else None
    except (TypeError, ValueError):
        return None
    # 接口契约是对象；合法 JSON 但不是对象（数组、标量）的旧记录同样按无数据返回
    return value if isinstance(value, dict) else None


@history_api.get('/spectral_stats/<int:record_id>')
def spectral_stats(record_id):
    """光谱历史的逐矿明细。记录里只存有界摘要，明细展开时才按记录编号读取。"""
    # 延迟取值：明细与结果图同目录，测试替换的是 api.analysis 模块里的目录
    from applications.api.analysis import generate_dir

    row = Analysis.query.filter_by(
        id=record_id, type=type_utils.str_to_type("光谱指数计算")
    ).first()
    if row is None:
        return fail_api("记录不存在", status=404)
    return success_api(data=load_spectral_detail(row.data, generate_dir))


"""
批量删除
"""


@history_api.delete('/batchRemove')
def history_delete():
    # 无 body / JSON null 时 request.json 为 None，缺省容错避免 TypeError 进全局处理器
    req_json = request.json or {}
    ids = req_json.get('ids')
    # ids 必须是整型列表：字符串会被逐字符迭代误删（"12" 删掉 id=1 和 id=2），
    # 非可迭代对象直接 500
    if not isinstance(ids, list) or not ids or not all(
        isinstance(item, int) and not isinstance(item, bool) for item in ids
    ):
        return fail_api(msg="参数异常：ids 必须是记录 ID 列表", status=400)
    removed = Analysis.query.filter(Analysis.id.in_(ids)).all()
    Analysis.query.filter(Analysis.id.in_(ids)).delete(synchronize_session=False)
    db.session.commit()
    # 独立地物分类的成果文件跟着历史记录走：删光引用后目录一并清理
    purge_orphaned_standalone_outputs(standalone_job_ids_in(removed))
    return success_api(msg="批量删除成功")


@history_api.delete('/removeOne')
def history_remove_one():
    req_json = request.json or {}
    rid = req_json.get('id')
    if rid is None:
        return fail_api(msg="参数异常", status=400)
    removed = Analysis.query.filter_by(id=rid).all()
    Analysis.query.filter_by(id=rid).delete()
    db.session.commit()
    purge_orphaned_standalone_outputs(standalone_job_ids_in(removed))
    return success_api(msg="删除成功")


@history_api.delete('/clearByType')
def history_clear_by_type():
    req_json = request.json or {}
    type_name = req_json.get('type')
    to_type = type_utils.str_to_type(type_name)
    if to_type is None:
        return fail_api(msg="类型不正确", status=400)
    removed = Analysis.query.filter_by(type=to_type).all()
    Analysis.query.filter_by(type=to_type).delete()
    db.session.commit()
    purge_orphaned_standalone_outputs(standalone_job_ids_in(removed))
    return success_api(msg="清理成功", data={"removed": int(len(removed))})
