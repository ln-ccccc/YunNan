#!/usr/bin/env python3
"""前端预构建产物的指纹戳：记录"这份 dist 是从哪些输入构建出来的"。

发布目录在生成阶段（deploy/release_tool.py prebuild）就把 GeoView 与 Miner 界面构建好，
并给 dist 写下这个戳。容器启动脚本核对戳与当前源码指纹一致就直接服务，不再现场编译——
切换窗口里不再有高内存构建（2026-11-25 生产切换时构建与推理 worker 加载模型争内存，
worker 被打断重启 3 次）。没有戳或指纹不符时，启动脚本照旧现场构建并回写新戳。

指纹只认影响构建产物的输入：源码、package.json、vite 配置、config.yaml 与构建前
环境写入脚本。dist 与 node_modules 本身、构建工具版本不入指纹——依赖漂移由
check-node-deps.mjs 在启动时另行把关。

用法：
    prebuild_stamp.py (frontend|miner) <base-dir> --write <stamp.json>   构建成功后写戳
    prebuild_stamp.py (frontend|miner) <base-dir> --verify <stamp.json>  启动时核对

退出码：0 = 指纹一致；1 = 不一致、无戳或无法核对（调用方回退到现场构建）。
纯标准库，容器内外的 python 都能跑；宿主与容器对同一棵树必须算出同一个值。
"""
import argparse
import datetime
import hashlib
import json
import os
import sys
from pathlib import Path

STAMP_VERSION = 1

# 各前端构建产物的输入（相对 base-dir）。目录整体入指纹（文件名与内容都算）；
# 单文件缺失视为一种确定状态，两侧算法一致即可比较。
INPUTS = {
    "frontend": (
        "config.yaml",
        "docker/write-runtime-env.py",
        "frontend/src",
        "frontend/package.json",
        "frontend/package-lock.json",
    ),
    "miner": (
        "config.yaml",
        "docker/write-runtime-env.py",
        "miner/src",
        "miner/vite.config.js",
        "miner/package.json",
    ),
}

# write-runtime-env.py 会把 config.yaml 与这些环境变量写进 .env、构建期烤进 bundle
# （VUE_APP_* / VITE_*）。指纹把它们一并纳入：写戳与核对都发生在容器里、读的是
# compose 给的同一套值；哪边不一样（比如演练栈换了端口覆盖），核对不过就现场重建，
# 不会把旧端口烤进新 bundle。
BUILD_ENV_KEYS = (
    "VITE_GEOVIEW_URL",
    "VITE_MINER_API_BASE_URL",
    "MINER_MAP_PROVIDER",
    "MINER_TDT_KEY",
    "MINER_LOCAL_TILE_URL",
    "MINER_LOCAL_TMS",
    "MINER_LOCAL_MAX_NATIVE_ZOOM",
    "MINER_TILE_MAX_ZOOM",
)


def _update_path(hasher, base, relative):
    path = Path(base) / relative
    hasher.update(relative.encode("utf-8"))
    hasher.update(b"\0")
    if path.is_dir():
        for item in sorted(p for p in path.rglob("*") if p.is_file()):
            hasher.update(str(item.relative_to(path)).encode("utf-8"))
            hasher.update(b"\0")
            hasher.update(item.read_bytes())
    elif path.is_file():
        hasher.update(path.read_bytes())
    else:
        hasher.update(b"<missing>")
    hasher.update(b"\0")


def fingerprint(base, kind):
    hasher = hashlib.sha256()
    hasher.update(("stamp-v%d" % STAMP_VERSION).encode("utf-8"))
    hasher.update(kind.encode("utf-8"))
    hasher.update(b"\0")
    for relative in INPUTS[kind]:
        _update_path(hasher, base, relative)
    for key in BUILD_ENV_KEYS:
        hasher.update(key.encode("utf-8"))
        hasher.update(b"=")
        # 未设置与设为空串是两种状态：compose 对 miner-web 显式给了空串
        hasher.update(os.environ.get(key, "<unset>").encode("utf-8"))
        hasher.update(b"\0")
    return hasher.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kind", choices=sorted(INPUTS))
    parser.add_argument("base", help="仓库或发布目录的根")
    parser.add_argument("--write", metavar="STAMP", help="把当前指纹写进这个文件")
    parser.add_argument("--verify", metavar="STAMP", help="核对当前指纹与这个文件是否一致")
    args = parser.parse_args()
    if bool(args.write) == bool(args.verify):
        parser.error("--write 与 --verify 恰好给一个")

    stamp_path = Path(args.write or args.verify)
    current = fingerprint(args.base, args.kind)
    if args.write:
        stamp_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": STAMP_VERSION,
            "kind": args.kind,
            "fingerprint": current,
            "built_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        stamp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print("[prebuild_stamp] %s 已写入（指纹 %s…）" % (stamp_path, current[:12]))
        return 0

    try:
        recorded = json.loads(stamp_path.read_text(encoding="utf-8"))
        expected = recorded.get("fingerprint")
    except (OSError, ValueError) as error:
        print("[prebuild_stamp] 核对失败（回退现场构建）：%s" % error, file=sys.stderr)
        return 1
    if recorded.get("version") != STAMP_VERSION or recorded.get("kind") != args.kind:
        print("[prebuild_stamp] 核对失败（回退现场构建）：戳的版本或种类不符", file=sys.stderr)
        return 1
    if expected != current:
        print("[prebuild_stamp] 核对失败（回退现场构建）：源码指纹 %s… 与预构建时 %s… 不同"
              % (current[:12], str(expected)[:12]), file=sys.stderr)
        return 1
    print("[prebuild_stamp] %s 与当前源码一致（指纹 %s…），可跳过构建" % (stamp_path, current[:12]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
