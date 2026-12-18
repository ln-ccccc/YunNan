#!/usr/bin/env bash
set -euo pipefail

python /app/docker/write-runtime-env.py

cd /app/miner
# 依赖预检（2026-11-05 迁移审查 P1-5 修正）：本容器 node_modules 来自镜像基座，
# 主树 package.json 新增依赖而未同步镜像时，webpack 深处才炸 MODULE_NOT_FOUND、
# 排障困难——启动时显式点名缺包（miner-web 未 bind 主树 node_modules，与
# frontend 容器不同，存在真实漂移面）
env PATH=/opt/node20/bin:$PATH node /app/docker/check-node-deps.mjs /app/miner || {
  echo "[start-miner-web] 依赖预检失败：请在主树 npm install 后重启容器，或将缺包固化进镜像" >&2
  exit 1
}
# 预构建产物（2026-11-25 发布隔离）：与 start-frontend.sh 同一套指纹戳机制，
# 发布生成阶段构建好 dist，切换窗口不再有高内存编译。
if python /app/docker/prebuild_stamp.py miner /app --verify /app/miner/dist/.prebuilt.json; then
  echo "[start-miner-web] 预构建产物与源码一致，跳过构建"
else
  env PATH=/opt/node20/bin:$PATH npm run build
  python /app/docker/prebuild_stamp.py miner /app --write /app/miner/dist/.prebuilt.json
fi
exec env PATH=/opt/node20/bin:$PATH PROXY_API_TARGET="${PROXY_API_TARGET:-http://miner-api:8000}" node /app/docker/static-server.mjs /app/miner/dist "${MINER_FRONTEND_PORT:-4000}" /index.html
