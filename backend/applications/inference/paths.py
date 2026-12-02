"""推理输入和任务工作目录的路径边界。"""

import os
import re
import uuid
from pathlib import Path

# miner/change_matrix_outputs：容器里是命名卷 miner-outputs——后端读写，推理 worker 也读写
# （后端的 backend-static 卷对 worker 是只读的，独立分类成果因此放这里而不是旧版的 static/upload/res）
REPO_ROOT = Path(__file__).resolve().parents[3]
MINER_OUTPUT_ROOT = REPO_ROOT / "miner" / "change_matrix_outputs"
STANDALONE_OUTPUT_DIRNAME = "standalone"
STANDALONE_OUTPUT_URL_PREFIX = "/api/analysis/standalone_output"
# 不允许以点开头（隐藏文件）和路径分隔符；文件名里只有序号目录与固定成果名，不需要中文
_SAFE_RESULT_PART = re.compile(r"^(?!\.)[A-Za-z0-9._+\-]{1,120}$")


def _is_within(path_obj: Path, root_obj: Path) -> bool:
    try:
        path_obj.relative_to(root_obj)
        return True
    except ValueError:
        return False


def resolve_input_path(value, allowed_roots):
    path_obj = Path(value).expanduser().resolve()
    roots = [Path(root).expanduser().resolve() for root in allowed_roots]
    if not path_obj.exists():
        raise FileNotFoundError(f"输入文件不存在: {path_obj}")
    if not any(_is_within(path_obj, root) for root in roots):
        raise ValueError(f"输入路径不在允许目录中: {path_obj}")
    return path_obj


def create_job_workdir(runtime_root, job_id):
    root = Path(runtime_root).expanduser().resolve()
    path_obj = (root / str(job_id)).resolve()
    if not _is_within(path_obj, root) or path_obj == root:
        raise ValueError("任务编号非法")
    path_obj.mkdir(parents=True, exist_ok=False)
    return path_obj


def initialize_job_workdir(work_dir):
    path_obj = Path(work_dir).expanduser().resolve()
    if path_obj.exists() and any(path_obj.iterdir()):
        raise FileExistsError(f"任务工作目录已存在且非空: {path_obj}")
    path_obj.mkdir(parents=True, exist_ok=True)
    return path_obj


def resolve_output_file(output_root, fid, filename):
    fid_text = str(fid or "").strip()
    filename_text = str(filename or "").strip()
    if not fid_text or fid_text in {".", ".."} or "/" in fid_text or "\\" in fid_text:
        raise ValueError("FID 非法")
    if not filename_text or filename_text in {".", ".."} or "/" in filename_text or "\\" in filename_text:
        raise ValueError("结果文件名非法")
    root = Path(output_root).expanduser().resolve()
    target = (root / fid_text / filename_text).resolve()
    if not _is_within(target, root):
        raise ValueError("结果路径越界")
    return target


def get_standalone_output_root():
    """独立地物分类成果的根目录；测试可用 STANDALONE_OUTPUT_ROOT 指到临时目录。"""
    try:
        from flask import current_app

        configured = current_app.config.get("STANDALONE_OUTPUT_ROOT") if current_app else None
    except RuntimeError:  # 没有应用上下文（推理 Worker 直接调用）
        configured = None
    return Path(configured).expanduser().resolve() if configured else MINER_OUTPUT_ROOT / STANDALONE_OUTPUT_DIRNAME


def ensure_shared_output_directory(path_obj):
    """建目录（已存在就不动），并让它的属主跟随上一级目录。返回解析后的路径。

    独立分类成果目录后端和推理 Worker 都要写：后端创建任务时先建目录，Worker 发布成果时再往里
    写。生产上后端是 root、Worker 不是（卷根目录的属主就是 Worker），后端先建出来的 root 目录
    Worker 写不进去（2026-12-02 隔离栈真实 GPU 验收：发布阶段 Permission denied）。所以无论谁先建，
    属主都对齐上一级目录；改属主需要 root，改不了就保持原样，真写不进去时由写入方报错。
    """
    path_obj = Path(path_obj).expanduser().resolve()
    path_obj.mkdir(parents=True, exist_ok=True)
    try:
        current, parent = path_obj.stat(), path_obj.parent.stat()
        if (current.st_uid, current.st_gid) != (parent.st_uid, parent.st_gid):
            os.chown(path_obj, parent.st_uid, parent.st_gid)
    except OSError:
        pass
    return path_obj


def validate_job_id(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("任务编号非法") from exc


def resolve_standalone_output_file(job_id, key, filename):
    """成果文件路径：任务编号必须是 UUID，目录名和文件名只允许安全字符，且不得越出该任务的目录。"""
    job = validate_job_id(job_id)
    for part in (key, filename):
        text = str(part or "")
        if text in {".", ".."} or not _SAFE_RESULT_PART.fullmatch(text):
            raise ValueError("结果路径非法")
    root = get_standalone_output_root().resolve()
    job_root = root / job
    target = (job_root / str(key) / str(filename)).resolve()
    if not _is_within(target, job_root) or target == job_root:
        raise ValueError("结果路径越界")
    return target


def standalone_output_url(job_id, key, filename):
    return f"{STANDALONE_OUTPUT_URL_PREFIX}/{validate_job_id(job_id)}/{key}/{filename}"
