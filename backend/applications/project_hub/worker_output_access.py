"""推理 Worker 以非 root 用户（uid 10001）运行，发布成果时要写项目的输出目录；后端以 root 运行，
建出来的目录默认是 root 属主、755，Worker 写不进去。两条建任务的路径——Miner 的数据集流程、
解译平台"从项目进入地物分类"——都在建任务前调用这里把目录放开。

2026-12-03 生产实测（发布 7839647 后的真实 GPU 验证）：解译平台那条路径原来没有这一步，项目 10 的任务
全部 PUBLISH_DIR_NOT_WRITABLE；而且只放开 outputs 与 outputs/inference 两级也不够——成熟项目的
change_matrix、classification-results 等子目录是 Worker 改成非 root 之前留下的 root 属主目录，发布同样要写。
"""
import logging
import os
from pathlib import Path

LOGGER = logging.getLogger(__name__)

# 发布阶段 Worker 会写入的子目录。inference 与 change_matrix 没有就建；其余的由 Worker 自己建
# （outputs 已放开），已经有了的就放开——它们多半是 root 属主
WORKER_WRITTEN_OUTPUT_DIRS = ("inference", "change_matrix", "classification-results", "overlap", "stats")
PREPARED_OUTPUT_DIRS = ("inference", "change_matrix")


def _open_up(path, directory):
    """目录放开成 0777、文件放开成 0666。失败只告警：发布期由 PUBLISH_DIR_NOT_WRITABLE 给出明确错误。"""
    try:
        os.chmod(path, 0o777 if directory else 0o666)
    except OSError as error:
        LOGGER.warning("放开输出目录失败，Worker 发布时可能写不进去 %s: %s", path, error)
        return False
    return True


def ensure_worker_writable_output_dirs(project_root, fids=()):
    """放开项目输出目录供 Worker 写入，返回是否全部放开（没放开也不阻塞任务创建）。

    fids 是这次任务要发布的矿山：它们已有的成果目录一并放开（目录 0777、文件 0666）。发布时会把旧目录
    改名备份、成功后删掉——旧目录是 root 属主、不可写时删不掉，会残留成隐藏目录；旧文件不可写时也替换不了。
    只放开这几座矿山的，不遍历整个成果树（成熟项目有上万个文件，逐个改权限要等很久）。"""
    outputs_dir = Path(project_root) / "outputs"
    opened = True
    try:
        outputs_dir.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        LOGGER.warning("建输出目录失败 %s: %s", outputs_dir, error)
        return False
    opened = _open_up(outputs_dir, True) and opened
    for name in WORKER_WRITTEN_OUTPUT_DIRS:
        path = outputs_dir / name
        if name in PREPARED_OUTPUT_DIRS:
            try:
                path.mkdir(exist_ok=True)
            except OSError as error:
                LOGGER.warning("建输出目录失败 %s: %s", path, error)
                opened = False
                continue
        elif not path.is_dir():
            continue
        opened = _open_up(path, True) and opened
    for fid in fids:
        fid_dir = outputs_dir / "inference" / str(fid)
        if not fid_dir.is_dir():
            continue
        _open_up(fid_dir, True)
        for path in fid_dir.rglob("*"):
            _open_up(path, path.is_dir())
    return opened
