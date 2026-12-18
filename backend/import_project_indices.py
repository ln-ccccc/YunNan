# -*- coding: utf-8 -*-
"""把历史光谱指数 Excel 导入某个项目（本轮迁移用的一次性工具；日常更新请走项目工作台「指数数据」）。

与界面走同一个 index_series.apply_import：默认只做 dry-run（差异统计，不写任何文件），
带 --apply 才写入；同一份表重复执行结果不变。

跑法（后端容器或同环境的一次性容器，工作目录 /app/backend）：
    python -B import_project_indices.py --project-id 10 --file /app/miner/NDVI_2year.xlsx
    python -B import_project_indices.py --project-id 10 --file /app/miner/NDVI_2year.xlsx --apply --actor 迁移
    --file 可重复；--index-type 缺省按文件名识别；--overwrite 才替换同周期但不同的历史导入值。
输出一行 JSON 汇总；任何一份文件失败则退出码为 1，且该文件不写入任何内容。
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from applications import create_app  # noqa: E402
from applications.extensions import db  # noqa: E402
from applications.project_hub._foundation import _get_project_or_404  # noqa: E402
from applications.project_hub.index_series import apply_import  # noqa: E402
from applications.project_hub.project_storage import ProjectStorageValidationError  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="导入历史光谱指数 Excel 到项目（默认 dry-run）")
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument("--file", action="append", required=True, help="Excel 路径，可重复")
    parser.add_argument("--index-type", default=None, help="ndvi / ndbi / ndwi / ndsi；缺省按文件名识别")
    parser.add_argument("--overwrite", action="store_true", help="替换同周期但数值不同的历史导入值（系统计算值不会被覆盖）")
    parser.add_argument("--apply", action="store_true", help="真正写入；不带则只做 dry-run")
    parser.add_argument("--actor", default="system")
    args = parser.parse_args()

    app = create_app("production")
    failures = 0
    results = []
    with app.app_context():
        project = _get_project_or_404(args.project_id)
        for item in args.file:
            path = Path(item)
            try:
                content = path.read_bytes()
                plan = apply_import(
                    project, content, path.name, args.index_type, overwrite=args.overwrite,
                    dry_run=not args.apply, actor=args.actor,
                )
            except (ProjectStorageValidationError, ValueError, OSError) as exc:
                failures += 1
                results.append({"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None, "error": str(exc)})
                continue
            results.append({
                "file": path.name, "sha256": plan["sha256"], "index_type": plan["index_type"], "dry_run": plan["dry_run"],
                "applied": bool(plan.get("applied")), "changed": bool(plan.get("changed")),
                "rows_total": plan["rows_total"], "mines_matched": plan["mines_matched"], "mines_unbound": plan["mines_unbound"],
                "unbound_samples": plan["unbound_samples"], "periods": [period["label"] for period in plan["periods_written"]],
                "ignored_columns": plan["ignored_columns"],
                "cells": plan["cells"], "issue_counts": plan["issue_counts"],
                "points": plan["points"], "mines_to_write": plan["mines_to_write"], "conflict_total": plan["conflict_total"],
            })
        db.session.remove()
    print(json.dumps({"project_id": args.project_id, "apply": args.apply, "failures": failures, "files": results}, ensure_ascii=False))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
