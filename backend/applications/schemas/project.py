import json
import re
from pathlib import Path

from marshmallow import fields

from applications.extensions import ma


def _json_text_to_obj(value):
    if value in (None, ""):
        return {}
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return {}


class UtcDateTime(fields.DateTime):
    """DB naive datetime 按 UTC 序列化并显式带 Z。

    DB 与后端容器均为 UTC；naive ISO 串会被前端按本地时间解析，
    导致快照/导出记录显示比真实时间早 8 小时（gui-full-audit-20260927 #1）。
    """

    def _serialize(self, value, attr, obj, **kwargs):
        result = super()._serialize(value, attr, obj, **kwargs)
        if result is None or re.search(r"(Z|[+-]\d{2}:\d{2})$", result):
            # 已带时区标记（Z 或任意偏移）：感知型值保留原偏移，避免产出非法的 "...+08:00Z"
            return result
        return f"{result}Z"


class ProjectMineBindingSchema(ma.Schema):
    id = fields.Integer()
    mine_fid = fields.Integer()
    mine_name_snapshot = fields.Str()
    city_snapshot = fields.Str()
    area_snapshot = fields.Float(allow_none=True)
    status_snapshot = fields.Str(allow_none=True)
    sort_order = fields.Integer()
    create_time = UtcDateTime()
    update_time = UtcDateTime()


class ProjectDatasetSchema(ma.Schema):
    id = fields.Integer()
    dataset_kind = fields.Str()
    display_name = fields.Str()
    file_path = fields.Str()
    source_format = fields.Str(allow_none=True)
    mine_fid = fields.Integer(allow_none=True)
    year_start = fields.Integer(allow_none=True)
    year_end = fields.Integer(allow_none=True)
    slice_config_json = fields.Method("get_slice_config")
    create_time = UtcDateTime()
    update_time = UtcDateTime()

    def get_slice_config(self, obj):
        return _json_text_to_obj(obj.slice_config_json)


class ProjectActivityLogSchema(ma.Schema):
    id = fields.Integer()
    event_type = fields.Str()
    actor = fields.Str()
    payload = fields.Method("get_payload")
    create_time = UtcDateTime()

    def get_payload(self, obj):
        return _json_text_to_obj(obj.payload_json)


class ProjectExportRecordSchema(ma.Schema):
    id = fields.Integer()
    format = fields.Str()
    artifact_name = fields.Method("get_artifact_name", allow_none=True)
    # 用户下载到的文件名（项目名_成果格式_时间.扩展名）。落盘名固定是 artifact.<扩展名>，
    # 只供系统内部使用；整项目序列化时由调用方通过 context={"project": ...} 传入项目，免得逐条查库
    download_name = fields.Method("get_download_name", allow_none=True)
    status = fields.Str()
    create_time = UtcDateTime()
    update_time = UtcDateTime()

    def get_artifact_name(self, obj):
        raw_path = str(obj.file_path or "").replace("\\", "/")
        return Path(raw_path).name or None

    def get_download_name(self, obj):
        from applications.models.project import Project
        from applications.project_hub.exports import export_download_name

        project = self.context.get("project") if self.context else None
        if project is None and getattr(obj, "project_id", None):
            project = Project.query.filter_by(id=obj.project_id).first()
        if project is None:
            return None
        return export_download_name(project, obj, Path(str(obj.file_path or "artifact")))


class ProjectBackupRecordSchema(ma.Schema):
    id = fields.Integer()
    scope = fields.Str()
    snapshot_name = fields.Method("get_snapshot_name")
    status = fields.Str()
    restorable = fields.Boolean()
    create_time = UtcDateTime()
    update_time = UtcDateTime()

    def get_snapshot_name(self, obj):
        return "项目配置快照"


class ProjectLatestInferenceSchema(ma.Schema):
    job_id = fields.Str()
    status = fields.Str()
    create_time = UtcDateTime(allow_none=True)


class ProjectSummarySchema(ma.Schema):
    id = fields.Integer()
    name = fields.Str()
    region = fields.Str(allow_none=True)
    manager = fields.Str(allow_none=True)
    remark = fields.Str(allow_none=True)
    status = fields.Str()
    lifecycle_status = fields.Str()
    monitor_start_year = fields.Integer(allow_none=True)
    monitor_end_year = fields.Integer(allow_none=True)
    mine_count = fields.Integer()
    dataset_count = fields.Integer()
    spatial_status = fields.Str()
    map_ready = fields.Boolean()
    missing_resources = fields.List(fields.Str())
    latest_activity_at = UtcDateTime(allow_none=True)
    create_time = UtcDateTime()
    update_time = UtcDateTime()
    # M1 主控台卡片：图斑要素数与最近解译进度（list 接口填充，单项目摘要可缺省）
    feature_count = fields.Integer(allow_none=True)
    latest_inference = fields.Nested(ProjectLatestInferenceSchema, allow_none=True)


class ProjectAssetViewSchema(ma.Schema):
    id = fields.Str()
    source_type = fields.Str()
    source_id = fields.Integer()
    asset_type = fields.Str()
    name = fields.Str()
    format = fields.Str()
    status = fields.Str()
    version = fields.Integer()
    created_at = fields.Str(allow_none=True)
    updated_at = fields.Str(allow_none=True)
    spatial = fields.Dict(allow_none=True)
    temporal = fields.Dict(allow_none=True)
    provenance = fields.Dict(allow_none=True)
    error = fields.Dict(allow_none=True)
    capabilities = fields.Dict(allow_none=True)


class ProjectOverviewActivitySchema(ma.Schema):
    action_code = fields.Str()
    actor_id = fields.Str()
    actor_type = fields.Str()
    target_type = fields.Str()
    target_id = fields.Str()
    result = fields.Str()
    job_id = fields.Str(allow_none=True)
    payload = fields.Dict()
    created_at = fields.Str(allow_none=True)


class ProjectOverviewViewSchema(ma.Schema):
    project_id = fields.Integer()
    lifecycle_status = fields.Str()
    summary = fields.Dict()
    readiness = fields.Dict()
    capabilities = fields.Dict()
    blockers = fields.List(fields.Dict())
    next_actions = fields.List(fields.Dict())
    counts = fields.Dict()
    recent_activity = fields.List(fields.Nested(ProjectOverviewActivitySchema))
