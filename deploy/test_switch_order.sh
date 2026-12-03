#!/usr/bin/env bash
# run_stages 的顺序行为验证（纯桩，不碰 docker、不碰 GPU）：
#   1. 阶段顺序固定为 后端 → GeoView → Miner → worker（worker 必须最后：
#      模型加载不得与前端构建重叠，2026-11-25 生产切换曾致 worker 崩溃重启 3 次）
#   2. worker 阶段失败要向外传非零（不能静默当成功）
#   3. --skip inference-worker（演练栈）时没有 worker 阶段
#   4. --with-mysql 且数据库容器不存在时，创建数据库在最前
# 用法: bash deploy/test_switch_order.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
eval "$(sed -n '/^run_stages() {/,/^}/p' "$HERE/switch_release.sh")"
if command -v cygpath >/dev/null 2>&1; then export MSYS_NO_PATHCONV=1; fi
SEQ="$(mktemp)"; failures=0
trap 'rm -f "$SEQ"' EXIT

check() { if [ "$1" = 0 ]; then echo "[通过] $2"; else echo "[失败] $2"; failures=$((failures + 1)); fi; }

# run_stages 里 fail 的提示串引用了这两个变量，桩环境下也要有值（set -u）
TIMEOUT=60
PROJECT="yunnan-test"

switch_stage() { printf '%s|%s\n' "$1" "${*:2}" >> "$SEQ"; return 0; }
fail() { echo "fail: $*"; return 1; }
docker() { return 1; }   # 数据库容器不存在 → --with-mysql 走创建分支

echo "1. 阶段顺序（worker 最后）"
rm -f "$SEQ"; WITH_MYSQL=0; WORKERS=(spatial-worker inference-worker)
run_stages
mapfile -t LINES < "$SEQ"
order_ok=0
[ "${LINES[0]-}" = "后端|backend" ] || { order_ok=1; echo "  第一阶段不是后端：${LINES[0]-无}"; }
[ "${LINES[1]-}" = "GeoView|frontend" ] || { order_ok=1; echo "  第二阶段不是 GeoView：${LINES[1]-无}"; }
[ "${LINES[2]-}" = "Miner 适配层与界面|miner-api miner-web" ] || { order_ok=1; echo "  第三阶段不是 Miner：${LINES[2]-无}"; }
case "${LINES[3]-}" in worker*spatial-worker\ inference-worker) ;; *) order_ok=1; echo "  第四阶段不是 worker 收尾：${LINES[3]-无}";; esac
[ ${#LINES[@]} -eq 4 ] || { order_ok=1; echo "  阶段数应为 4，实际 ${#LINES[@]}"; }
check $order_ok "顺序=后端→GeoView→Miner→worker（共4阶段）"

echo "2. worker 阶段失败向外传非零"
switch_stage() { return 1; }
WITH_MYSQL=0; WORKERS=(inference-worker)
run_stages >/dev/null 2>&1; code=$?
[ "$code" -ne 0 ]; check $? "worker 阶段失败 → run_stages 非零（返回码 $code）"

echo "3. --skip inference-worker（演练栈）没有 worker 阶段"
switch_stage() { printf '%s|%s\n' "$1" "${*:2}" >> "$SEQ"; return 0; }
rm -f "$SEQ"; WITH_MYSQL=0; WORKERS=()
run_stages
mapfile -t LINES < "$SEQ"
no_worker_ok=0
[ ${#LINES[@]} -eq 3 ] || { no_worker_ok=1; echo "  阶段数应为 3，实际 ${#LINES[@]}：${LINES[*]-}"; }
for line in "${LINES[@]-}"; do
  case "$line" in worker*) no_worker_ok=1; echo "  不该有 worker 阶段：$line";; esac
done
check $no_worker_ok "跳过 worker 后只剩 3 个阶段且无 worker 行"

echo "4. --with-mysql 且数据库不存在时创建数据库在最前"
rm -f "$SEQ"; WITH_MYSQL=1; WORKERS=()
run_stages
mapfile -t LINES < "$SEQ"
mysql_ok=0
case "${LINES[0]-}" in "创建数据库|mysql") ;; *) mysql_ok=1; echo "  第一行不是创建数据库：${LINES[0]-无}";; esac
check $mysql_ok "创建数据库排第一"

echo
echo "$failures 项失败"
exit $([ "$failures" -eq 0 ] && echo 0 || echo 1)
