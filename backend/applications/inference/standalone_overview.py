# -*- coding: utf-8 -*-
"""独立地物分类「框选解译区域」用的影像概览（2026-12-03）。

页面上要在地图里框选一块再解译，地图里得先看得到这张影像：把上传的 GeoTIFF 整幅渲染成一张 PNG
（重投影到 EPSG:3857、长边封顶 4096，与编辑器高清底图同一套渲染），连同四角经纬度交给前端，以 image source
叠在地图上。只在上传目录里找文件（调用方先解析路径），不读项目存储。

- 缓存：上传目录下的 .standalone_overview/<键>.png|json，键 = 路径、大小、修改时间的摘要；可随时删除
- 对外只用键引用图片，地址里不带服务器路径
- 超过 7 天的缓存写新条目时顺手清掉
"""
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

CACHE_DIRNAME = ".standalone_overview"
CACHE_VERSION = 1
MAX_AGE_SECONDS = 7 * 24 * 3600
_KEY_PATTERN = re.compile(r"[0-9a-f]{24}")


class StandaloneOverviewUnavailable(Exception):
    """这张影像渲染不出概览（没有坐标系、文件损坏等）；调用方转成 available=False + 原因。"""


def _cache_dir(upload_root: Path) -> Path:
    return Path(upload_root).expanduser().resolve() / CACHE_DIRNAME


def _cache_key(path: Path) -> str:
    stat = path.stat()
    raw = json.dumps([CACHE_VERSION, str(path), stat.st_size, int(stat.st_mtime)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _write(target: Path, content: bytes) -> None:
    temporary = target.parent / f".{uuid.uuid4().hex}.tmp"
    temporary.write_bytes(content)
    os.replace(temporary, target)


def _prune(cache_dir: Path) -> None:
    """清掉过期的概览缓存；清不掉不影响本次使用。"""
    deadline = time.time() - MAX_AGE_SECONDS
    for entry in cache_dir.iterdir():
        try:
            if entry.is_file() and entry.suffix in (".png", ".json", ".tmp") and entry.stat().st_mtime < deadline:
                entry.unlink()
        except OSError:
            continue


def get_overview(tif_path: Path, upload_root: Path) -> dict:
    """返回概览描述：available=True、图片地址（只用键）、四角经纬度（左上、右上、右下、左下）、尺寸、分辨率。"""
    from applications.project_hub.editor_imagery import EditorImageryUnavailable, render_raster_overview

    tif_path = Path(tif_path)
    cache_dir = _cache_dir(upload_root)
    key = _cache_key(tif_path)
    png_path, meta_path = cache_dir / f"{key}.png", cache_dir / f"{key}.json"
    meta = None
    if png_path.is_file() and meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = None
    if meta is None:
        try:
            png_bytes, meta = render_raster_overview(tif_path)
        except EditorImageryUnavailable as exc:
            raise StandaloneOverviewUnavailable(str(exc)) from None
        meta["filename"] = tif_path.name
        cache_dir.mkdir(parents=True, exist_ok=True)
        _write(png_path, png_bytes)
        _write(meta_path, json.dumps(meta, ensure_ascii=False).encode("utf-8"))
        _prune(cache_dir)
    return {**meta, "available": True, "cache_key": key, "image_url": f"/api/analysis/standalone_overview/{key}.png"}


def get_overview_png(key: str, upload_root: Path) -> Path:
    """按键取概览图；键不合法或已被清掉时抛 FileNotFoundError（前端重新请求概览描述即可重新渲染）。"""
    if not _KEY_PATTERN.fullmatch(str(key or "")):
        raise FileNotFoundError("概览图不存在")
    png_path = _cache_dir(upload_root) / f"{key}.png"
    if not png_path.is_file():
        raise FileNotFoundError("概览图已过期，请重新打开框选")
    return png_path
