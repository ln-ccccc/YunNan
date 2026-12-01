# -*- coding: utf-8 -*-
"""存量补算（2026-10-31 方案 b；2026-11-24 随派生统计重构改写；2026-12-01 补解译范围）。

跑法（容器，与 test 同环境）：
    python -B backfill_class_ratio_revised.py [--project-id N] [--dry-run]

- 为每条可用的成果（人工修订过的取当前版本，没修订过的取自动版本 0）补写派生统计 sidecar
  （outputs/classification-results/<result_id>/revisions/<版本号>.stats.json）；
  已存在、图斑数对得上且带解译范围（coverage）的跳过；
- 为涉及人工修订的每座矿山按当前有效矢量重算一次审校变化矩阵；
- 为每座有两期以上有效成果的矿山算一次「两期图斑空间交集占矿区的比例」并缓存
  （outputs/overlap/<fid>.json）。趋势统计靠它判可比；2026-11-28 之前推理的矿山矩阵是旧版、
  没有覆盖统计，不补的话部署后这些矿山在趋势表里全是「可比性未判定」。

两项都是幂等的派生缓存维护，可重复执行，不修改任何业务数据。平时不需要跑：
新保存与新发布会自动写 sidecar，读取时发现缺解译范围也会现算并补写，溯源发现矩阵待重算会补请求；
本脚本用于把本次改造之前的数据一次性补齐（趋势表直接读 sidecar 里的解译范围，不补的话
未修订年份在趋势表里显示为未知，直到有人打开过那座矿山的详情），或缓存文件被误删后的重建。
历史遗留的 class_ratio_percent.json 里的 revised 块不再被任何读端采信，
下次推理发布会整文件重建该文件，无需清理。
"""
import argparse
import json
import logging

from sqlalchemy.orm import load_only

from applications import create_app
from applications.extensions import db
from applications.models.classification_result import ClassificationResult
from applications.project_hub._geometry import geometry_area_m2
from applications.project_hub.classification_stats import (
    _result_roi_geometry,
    compute_revised_change_matrix,
    overlap_cache_endpoints,
    read_overlap_cache,
    read_revision_stats,
    select_effective_result_refs,
    vector_overlap_ratio,
    write_overlap_cache,
    write_revision_stats,
)

logging.basicConfig(level=logging.INFO, format="%(message)s")
LOGGER = logging.getLogger("backfill_revised")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project-id", type=int, default=0, help="只处理指定项目")
    parser.add_argument("--dry-run", action="store_true", help="只统计缺什么，不写任何文件")
    args = parser.parse_args()

    app = create_app("production")
    with app.app_context():
        query = ClassificationResult.query.filter(ClassificationResult.vector_status != "vector_failed")
        if args.project_id:
            query = query.filter(ClassificationResult.project_id == args.project_id)
        # 逐条取需要的列（含矢量大字段），不把整项目的矢量一次拉进内存
        light_rows = [
            tuple(row) for row in query.with_entities(
                ClassificationResult.id,
                ClassificationResult.project_id,
                ClassificationResult.mine_fid,
                ClassificationResult.year,
                ClassificationResult.vector_status,
                ClassificationResult.current_revision_no,
            ).order_by(ClassificationResult.id).all()
        ]
        result_ids = [row[0] for row in light_rows]
        columns = (
            ClassificationResult.id,
            ClassificationResult.project_id,
            ClassificationResult.mine_fid,
            ClassificationResult.year,
            ClassificationResult.feature_count,
            ClassificationResult.current_revision_no,
            ClassificationResult.roi_geometry_json,
            ClassificationResult.auto_feature_collection_json,
            ClassificationResult.current_feature_collection_json,
        )

        stats_written = stats_present = stats_unreadable = 0
        revised_mines = []
        for result_id in result_ids:
            result = ClassificationResult.query.options(load_only(*columns)).filter_by(id=result_id).first()
            if result is None:
                continue
            revision_no = int(result.current_revision_no or 0)
            roi_geometry = _result_roi_geometry(result)
            stored = read_revision_stats(result.project_id, result.id, revision_no)
            up_to_date = (
                stored is not None
                and stored.get("feature_count") == (result.feature_count or 0)
                and (stored.get("coverage") is not None or roi_geometry is None)
            )
            if up_to_date:
                stats_present += 1
            else:
                # 版本 0 的当前矢量就是自动矢量；个别老行当前矢量为空时退回自动矢量
                raw = result.current_feature_collection_json or result.auto_feature_collection_json
                try:
                    collection = json.loads(raw or "null")
                except (TypeError, ValueError):
                    collection = None
                if not isinstance(collection, dict):
                    stats_unreadable += 1
                    continue
                if not args.dry_run:
                    write_revision_stats(result.project_id, result.id, revision_no, collection, roi_geometry)
                stats_written += 1
                LOGGER.info(
                    "补写派生统计 result_id=%s mine_fid=%s year=%s revision=%s",
                    result.id, result.mine_fid, result.year, revision_no,
                )
            if revision_no > 0 and (result.project_id, result.mine_fid) not in revised_mines:
                revised_mines.append((result.project_id, result.mine_fid))

        # 两期图斑空间交集：只取每座矿山最近两期的有效成果，逐座加载两份矢量
        grouped = {}
        for result_id, project_id, mine_fid, year, vector_status, revision_no in light_rows:
            grouped.setdefault((project_id, mine_fid), []).append((result_id, year, vector_status, revision_no))
        overlap_written = overlap_present = overlap_failed = 0
        for (project_id, mine_fid), mine_rows in grouped.items():
            refs = select_effective_result_refs(sorted(mine_rows, key=lambda row: row[0], reverse=True))
            years = sorted(refs)
            if len(years) < 2:
                continue
            endpoints = {years[0]: refs[years[0]], years[-1]: refs[years[-1]]}
            if read_overlap_cache(project_id, mine_fid, endpoints) is not None:
                overlap_present += 1
                continue
            vectors = []
            roi_geometry = None
            for year in (years[0], years[-1]):
                result_id, revision_no = refs[year]
                row = ClassificationResult.query.options(load_only(*columns)).filter_by(id=result_id).first()
                if row is None:
                    break
                try:
                    vectors.append(json.loads(row.current_feature_collection_json or row.auto_feature_collection_json or "null"))
                except (TypeError, ValueError):
                    break
                roi_geometry = roi_geometry or _result_roi_geometry(row)
            else:
                ratio = vector_overlap_ratio(vectors[0], vectors[1], roi_geometry) if roi_geometry is not None else None
                if ratio is None:
                    overlap_failed += 1
                    continue
                if not args.dry_run:
                    write_overlap_cache(project_id, mine_fid, endpoints, ratio, geometry_area_m2(roi_geometry))
                overlap_written += 1
                LOGGER.info("两期空间交集 mine_fid=%s years=%s/%s common=%.4f", mine_fid, years[0], years[-1], ratio)
                continue
            overlap_failed += 1

        matrix_ok = matrix_failed = 0
        if not args.dry_run:
            # 矩阵按"项目+矿山"整算一次：同一矿山两个年份都修订过时不必算两遍
            for project_id, mine_fid in revised_mines:
                try:
                    if compute_revised_change_matrix(project_id, mine_fid):
                        matrix_ok += 1
                    else:
                        matrix_failed += 1
                except Exception:  # noqa: BLE001 - 单矿失败不中断整批
                    matrix_failed += 1
                    LOGGER.exception("重算矩阵失败 project_id=%s mine_fid=%s", project_id, mine_fid)
        db.session.commit()
        LOGGER.info({
            "dry_run": args.dry_run,
            "scanned_results": len(result_ids),
            "stats_written": stats_written,
            "stats_already_present": stats_present,
            "stats_unreadable_vector": stats_unreadable,
            "overlap_written": overlap_written,
            "overlap_already_present": overlap_present,
            "overlap_failed": overlap_failed,
            "mines_with_revisions": len(revised_mines),
            "matrix_rebuilt": matrix_ok,
            "matrix_not_written": matrix_failed,
        })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
