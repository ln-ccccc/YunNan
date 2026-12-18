#!/usr/bin/env bash
# 启动脚本"预构建产物指纹一致就跳过构建"分支的行为验证（纯桩，不碰 docker/GPU）：
#   1. 戳与源码一致     → 不调 npm，直接起静态服务
#   2. 没有戳           → 现场构建（npm），构建后回写新戳
#   3. 构建后源码又改了 → 下次启动识别出指纹不符，重建并回写
#   4. miner 启动脚本同样跳过
# 用法: bash deploy/test_start_prebuild_skip.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DOCKER_DIR="$HERE/../docker"
failures=0

check() { if [ "$1" = 0 ]; then echo "[通过] $2"; else echo "[失败] $2"; failures=$((failures + 1)); fi; }

scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
STUBS="$scratch/stubs"; mkdir -p "$STUBS"
REAL_PYTHON="$(command -v python)"
MARK="$scratch/mark.log"

# python 桩：只有指纹戳工具用真 python，其余（write-runtime-env.py）一律空操作
cat > "$STUBS/python" <<STUB
#!/usr/bin/env bash
case "\$*" in
  *prebuild_stamp.py*) exec "$REAL_PYTHON" "\$@" ;;
  *) exit 0 ;;
esac
STUB
cat > "$STUBS/npm" <<STUB
#!/usr/bin/env bash
echo "npm \$*" >> "$MARK"
mkdir -p "\$PWD/dist"; echo build > "\$PWD/dist/index.html"
exit 0
STUB
cat > "$STUBS/node" <<STUB
#!/usr/bin/env bash
echo "node \$*" >> "$MARK"
exit 0
STUB
chmod +x "$STUBS/"*

# 把启动脚本拷到沙盒：/app → 沙盒根，cd 到对应目录后执行
prepare_tree() {
  local root="$1" kind="$2"
  mkdir -p "$root/docker" "$root/$kind/src" "$root/$kind/dist"
  cp "$DOCKER_DIR/prebuild_stamp.py" "$root/docker/"
  echo "cfg" > "$root/config.yaml"
  echo "print('x')" > "$root/docker/write-runtime-env.py"
  echo "app" > "$root/$kind/src/main.js"
  local script="start-$kind.sh"; [ "$kind" = miner ] && script="start-miner-web.sh"
  cp "$DOCKER_DIR/$script" "$root/start.sh"
  sed -i "s|/app|$root|g" "$root/start.sh"
}

# 沙盒 PATH 不带空格：宿主 PATH 里 "C:\Program Files\..." 会被启动脚本里
# 未加引号的 env PATH=…:$PATH 分词（生产 Linux 容器内 PATH 无空格，不受影响）
run_start() { (cd "$1" && PATH="$STUBS:/usr/bin" bash "$1/start.sh"); }

echo "1. 戳与源码一致 → 跳过构建"
root="$scratch/case1"; prepare_tree "$root" frontend
REAL_PYTHON="$REAL_PYTHON" PATH="$STUBS:$PATH" python "$DOCKER_DIR/prebuild_stamp.py" frontend "$root" --write "$root/frontend/dist/.prebuilt.json" >/dev/null
rm -f "$MARK"; run_start "$root" >/dev/null 2>&1
if [ -f "$MARK" ] && grep -q "^npm" "$MARK"; then skipped=1; else skipped=0; fi
check $skipped "没有调用 npm（标记：${MARK-无}）"
if [ -f "$MARK" ] && grep -q "^node" "$MARK"; then served=0; else served=1; fi
check $served "静态服务已启动（node 被调用）"

echo "2. 没有戳 → 现场构建并回写戳"
root="$scratch/case2"; prepare_tree "$root" frontend
rm -f "$MARK"; run_start "$root" >/dev/null 2>&1
if [ -f "$MARK" ] && grep -q "^npm" "$MARK"; then built=0; else built=1; fi
check $built "npm 构建被调用"
if [ -f "$root/frontend/dist/.prebuilt.json" ]; then stamped=0; else stamped=1; fi
check $stamped "构建后回写了指纹戳"

echo "3. 构建后源码再改 → 下次识别出指纹不符并重建"
echo "changed" >> "$root/frontend/src/main.js"
before="$(cat "$root/frontend/dist/.prebuilt.json")"
rm -f "$MARK"; run_start "$root" >/dev/null 2>&1
if [ -f "$MARK" ] && grep -q "^npm" "$MARK"; then rebuilt=0; else rebuilt=1; fi
check $rebuilt "指纹不符 → 重新构建"
after="$(cat "$root/frontend/dist/.prebuilt.json")"
if [ "$before" != "$after" ]; then updated=0; else updated=1; fi
check $updated "戳已更新为新指纹"

echo "4. miner 启动脚本同样跳过"
root="$scratch/case4"; prepare_tree "$root" miner
REAL_PYTHON="$REAL_PYTHON" PATH="$STUBS:$PATH" python "$DOCKER_DIR/prebuild_stamp.py" miner "$root" --write "$root/miner/dist/.prebuilt.json" >/dev/null
rm -f "$MARK"; run_start "$root" >/dev/null 2>&1
if [ -f "$MARK" ] && grep -q "^npm" "$MARK"; then miner_skipped=1; else miner_skipped=0; fi
check $miner_skipped "miner 没有调用 npm（标记：${MARK-无}）"
if [ -f "$MARK" ] && grep -q "^node" "$MARK"; then miner_served=0; else miner_served=1; fi
check $miner_served "miner 静态服务已启动"

echo
echo "$failures 项失败"
exit $([ "$failures" -eq 0 ] && echo 0 || echo 1)
