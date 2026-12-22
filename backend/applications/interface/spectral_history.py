"""光谱指数历史记录的存储契约。

Analysis.data 是 String(2048)：MySQL 严格模式下超长写入直接报 1406（实测 26 座矿山即超限），
SQLite 却不拦截。因此与独立地物分类同一约定——历史记录只放有界摘要，逐矿明细写入与结果图
同目录的受控明细文件，按记录编号经 /api/history/spectral_stats 读取。旧记录的明细内联在
data 里，读取时两种形态同样对待。
"""

import json
import math
import os
import re
import uuid
from pathlib import Path

# 列长 2048，留出余量；超限按业务失败抛出，不静默截断
MAX_RECORD_DATA_CHARS = 2000
_DETAIL_NAME = re.compile(r"^spectral_[a-z]+_[0-9a-f]{12}\.stats\.json$")
_EMPTY_DETAIL = {"matched_fid_list": [], "fid_stats": []}


def write_spectral_detail(out_dir, index_type, token, matched_fid_list, fid_stats):
    """逐矿明细原子写入结果目录，返回文件名；文件名只由本模块生成。"""
    name = f"spectral_{str(index_type).lower()}_{token}.stats.json"
    target = Path(out_dir) / name
    temporary = target.with_name(f"{name}.{uuid.uuid4().hex[:8]}.tmp")
    temporary.write_text(
        json.dumps({"matched_fid_list": list(matched_fid_list), "fid_stats": list(fid_stats)}),
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return name


def spectral_record_data(summary, fid_stats):
    """历史记录的有界摘要：固定字段加矿山数，明细不内联。"""
    data = dict(summary)
    data["fid_count"] = len(fid_stats)
    text = json.dumps(data)
    if len(text) > MAX_RECORD_DATA_CHARS:
        raise ValueError("历史记录摘要过长")
    return text


def load_spectral_detail(raw_data, detail_dir):
    """历史记录的逐矿明细。明细文件缺失或损坏时返回空列表，摘要统计不受影响。"""
    try:
        meta = json.loads(raw_data) if raw_data else {}
    except (TypeError, ValueError):
        return dict(_EMPTY_DETAIL)
    if not isinstance(meta, dict):
        return dict(_EMPTY_DETAIL)

    name = meta.get("fid_stats_file")
    if name:
        # 只认本模块生成的文件名：记录内容被改动时也不拿它去拼路径
        if not _DETAIL_NAME.match(str(name)):
            return dict(_EMPTY_DETAIL)
        try:
            payload = json.loads((Path(detail_dir) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return dict(_EMPTY_DETAIL)
        if not isinstance(payload, dict):
            return dict(_EMPTY_DETAIL)
        meta = payload

    ids = meta.get("matched_fid_list", [])
    rows = meta.get("fid_stats", [])
    if not isinstance(ids, list) or not isinstance(rows, list):
        return dict(_EMPTY_DETAIL)
    if any(type(fid) not in (int, str) for fid in ids):
        return dict(_EMPTY_DETAIL)
    for row in rows:
        if not isinstance(row, dict) or type(row.get("fid")) not in (int, str):
            return dict(_EMPTY_DETAIL)
        mean, count = row.get("mean"), row.get("pixel_count")
        if mean is not None and not (type(mean) is int or type(mean) is float and math.isfinite(mean)):
            return dict(_EMPTY_DETAIL)
        if count is not None and (type(count) is not int or count < 0):
            return dict(_EMPTY_DETAIL)
    return {"matched_fid_list": ids, "fid_stats": rows}
