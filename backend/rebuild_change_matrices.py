# -*- coding: utf-8 -*-
"""存量变化矩阵按两期空间对齐重算（2026-11-28）。

跑法（容器，与 test 同环境）：
    python -B rebuild_change_matrices.py [--project-id N] [--dry-run]

2026-11-28 之前的推理矩阵按行列下标比较两期 label，两期网格不同时比较的是不同地面位置。
本脚本对每座有两期及以上 label 的矿山：
- 用最近两期 label 在统一比较网格上重算 change_matrix_pixels.csv / percent CSV，
  并写入 change_matrix_grid.json（像元面积与覆盖率）；
- 刷新 outputs/change_matrix/<fid>.json 的矩阵与覆盖范围（推理口径）；
- 该矿最近两期有人工修订时，再按当前有效矢量重算审校矩阵（同样走统一网格）。

只改派生文件，不改数据库与原始影像，可重复执行。执行前建议备份 outputs/change_matrix
与 outputs/inference/*/change_matrix_*（脚本 --dry-run 会列出将改动的矿山）。
"""
import argparse
import json
import logging
import os
import uuid
from pathlib import Path

from flask import Flask

from applications import models
from applications.configs import config
from applications.extensions import db
from applications.kml_roi.change_matrix import CLASS_NAMES
from applications.models.project import Project
from applications.project_hub.change_matrix_grid import aligned_label_matrix, write_aligned_matrix_files
from applications.project_hub.classification_stats import (
    MATRIX_STATE_REVISED_EMPTY,
    _effective_result_refs_by_year,
    _has_manual_revision_in_matrix_years,
    compute_revised_change_matrix,
    evaluate_change_matrix_state,
)
from applications.project_hub.inference_results import _mine_roi_geometry, _parse_matrix
from applications.project_hub.spatial_storage import get_storage_root, resolve_storage_path

logging.basicConfig(level=logging.INFO, format="%(message)s")
LOGGER = logging.getLogger("rebuild_change_matrices")


def _rebuild_fid(project, fid_dir, dry_run):
    fid = fid_dir.name
    # 年份以带地理参考的 label 为准（对齐只用 label；部分目录没有掩膜 PNG）
    years = sorted(
        int(path.name[len(fid) + 1:-len("_label.tif")])
        for path in fid_dir.glob(f"{fid}+*_label.tif")
        if path.name[len(fid) + 1:-len("_label.tif")].isdigit()
    )
    if len(years) < 2:
        return "skipped_single_year"
    old_year, new_year = years[-2], years[-1]
    old_label = fid_dir / f"{fid}+{old_year}_label.tif"
    new_label = fid_dir / f"{fid}+{new_year}_label.tif"
    if not (old_label.is_file() and new_label.is_file()):
        LOGGER.warning("跳过 project=%s fid=%s：缺 label（%s/%s）", project.id, fid, old_year, new_year)
        return "skipped_missing_label"
    if dry_run:
        return "would_rebuild"
    roi = _mine_roi_geometry(project, int(fid))

    summary_dir = resolve_storage_path(
        get_storage_root(), Path("projects") / str(project.id) / "outputs" / "change_matrix"
    )
    summary_path = summary_dir / f"{fid}.json"
    previous = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    refs = _effective_result_refs_by_year(project.id, int(fid))
    has_manual = _has_manual_revision_in_matrix_years(refs)
    pixels, grid, coverage = aligned_label_matrix(old_label, new_label, roi, old_year, new_year)
    sidecar = write_aligned_matrix_files(fid_dir, CLASS_NAMES, pixels, grid, coverage)
    headers, matrix = _parse_matrix(fid_dir / "change_matrix_percent_rownorm.csv")
    if not has_manual or previous.get("basis") not in ("revised_vector", "revised_vector_invalid"):
        # 旧审校结果转回推理口径时清除修订标记，保留既有扩展字段。
        for key in ("basis", "area_source", "invalid_reason", "revised_revision_no"):
            previous.pop(key, None)
        payload = {
            **previous,
            "images": previous.get("images") or {"old": None, "new": None},
            "fid": int(fid),
            "old_year": old_year,
            "new_year": new_year,
            "headers": headers,
            "matrix": matrix,
            "has_change_matrix": bool(headers and matrix),
            "data_source": "project_inference",
            "coverage": sidecar["coverage"],
            "area_m2": sidecar["area_m2"],
        }
        summary_dir.mkdir(parents=True, exist_ok=True)
        temporary = summary_dir / f".{uuid.uuid4().hex}.json.tmp"
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(temporary, summary_path)
    if has_manual:
        if compute_revised_change_matrix(project.id, int(fid)):
            return "rebuilt_with_revision"
        state, reason = evaluate_change_matrix_state(project.id, int(fid), refs)
        if state == MATRIX_STATE_REVISED_EMPTY:
            return "rebuilt_review_empty"
        raise RuntimeError(f"推理矩阵已重算，审校矩阵未完成：{reason or state}")
    return "rebuilt"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", type=int, default=0, help="只处理指定项目")
    parser.add_argument("--dry-run", action="store_true", help="只列出将重算的矿山，不写文件")
    args = parser.parse_args()

    # 命令只读取现有表，避免 Web 应用启动时建表、迁移或初始化业务记录。
    app = Flask(__name__)
    app.config.from_object(config["production"])
    models.load_all_models()
    db.init_app(app)
    with app.app_context():
        query = Project.query.filter_by(deleted_at=None)
        if args.project_id:
            query = query.filter_by(id=args.project_id)
        counts = {}
        failures = 0
        for project in query.order_by(Project.id).all():
            inference_root = resolve_storage_path(
                get_storage_root(), Path("projects") / str(project.id) / "outputs" / "inference"
            )
            if not inference_root.is_dir():
                continue
            for fid_dir in sorted(path for path in inference_root.iterdir() if path.is_dir() and path.name.isdigit()):
                try:
                    outcome = _rebuild_fid(project, fid_dir, args.dry_run)
                except Exception:  # noqa: BLE001 - 单矿失败不中断批量，逐条记录
                    LOGGER.exception("重算失败 project=%s fid=%s", project.id, fid_dir.name)
                    failures += 1
                    continue
                counts[outcome] = counts.get(outcome, 0) + 1
                if outcome.startswith("rebuilt") or outcome == "would_rebuild":
                    LOGGER.info("%s project=%s fid=%s", outcome, project.id, fid_dir.name)
        LOGGER.info("汇总: %s 失败: %s", json.dumps(counts, ensure_ascii=False), failures)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
