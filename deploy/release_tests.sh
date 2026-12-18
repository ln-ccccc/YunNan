#!/usr/bin/env bash
# 发布门禁·测试记录：对一份发布目录跑测试并写下记录（约 15 分钟）。switch_release.sh 没有这份记录不放行。
#
# 用法：deploy/release_tests.sh <发布目录> [--env-file .env] [--min-passed 数] [--min-files 数]
#   选项原样转给 release_tool.py tests run；--env-file 缺省取当前目录的 .env（只为读 YUNNAN_ASSET_ROOT）
#
# 做两件事，用的都是 compose 实际会用的那两个镜像（按镜像编号，不按标签）：
#   1. Worker 路径导入   backend/test_worker_path_imports.py 在推理 Worker 镜像里、只读挂这份发布的代码原样跑一遍。
#      发布成果的代码运行在没有 openpyxl 的 Worker 镜像里，而后端单测跑在带全量依赖的运行镜像里，
#      所以"全量测试通过"不等于"生产能推理"（2026-12-02 发布 8741e72 后生产推理全部失败）。
#   2. 后端全量回归     发布目录本身当不了测试环境（只读，且不含仓库级的 tests/fixtures），所以按清单里的提交
#      导出一份可写的临时副本，先用指纹证明副本里的代码与发布目录逐路径一致，再跑 backend/test_*.py，
#      记下真实退出码、通过数、测试文件数。数量低于下限（默认通过 ≥ 1000、文件 ≥ 50）不算通过：
#      挂错目录时只会测到镜像自带的几个用例。
# 记录写在发布根目录的 .tests/<发布目录名>.json，绑定提交与两个镜像的编号；日志在 .tests/logs/。
# 镜像之后被重建、发布目录之后被动过，记录即作废，要重跑。回滚到旧发布不需要这份记录。
# 后端全量回归之前建议先停掉正在跑推理的 Worker 或挑空闲时段：回归与模型加载都要几 GB 内存。
set -Eeuo pipefail
export MSYS_NO_PATHCONV=1
export PYTHONUTF8=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if command -v cygpath >/dev/null 2>&1; then
  TOOL="$(cygpath -m "$HERE/release_tool.py")"
else
  TOOL="$HERE/release_tool.py"
fi
if [ $# -eq 0 ] || [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
  sed -n '2,/^set -Eeuo/p' "$0" | sed '$d' | sed 's/^# \{0,1\}//'
  exit 0
fi

ENV_ARGS=()
case " $* " in
  *" --env-file "*) ;;
  *) [ -f .env ] && ENV_ARGS=(--env-file .env) || true ;;
esac
exec python "$TOOL" tests run "$@" ${ENV_ARGS[@]+"${ENV_ARGS[@]}"}
