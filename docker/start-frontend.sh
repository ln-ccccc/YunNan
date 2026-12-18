#!/usr/bin/env bash
set -euo pipefail

python /app/docker/write-runtime-env.py

cd /app/frontend
# 依赖预检（2026-11-05 迁移审查 P1-5 修正配套）：frontend 容器当前整目录 bind
# （node_modules 随主树），预检防未来挂载方式变化时构建炸在 webpack 深处
node /app/docker/check-node-deps.mjs /app/frontend
# 预构建产物（2026-11-25 发布隔离）：make_release 在生成阶段已构建 dist 并写指纹戳，
# 戳与当前源码一致就直接服务——切换窗口不再有高内存编译（曾与推理 worker 加载
# 模型争内存致其崩溃重启）。无戳或指纹不符时照旧现场构建并回写新戳。
if python /app/docker/prebuild_stamp.py frontend /app --verify /app/frontend/dist/.prebuilt.json; then
  echo "[start-frontend] 预构建产物与源码一致，跳过构建"
else
  npm run build
  python /app/docker/prebuild_stamp.py frontend /app --write /app/frontend/dist/.prebuilt.json
fi
exec node /app/docker/static-server.mjs /app/frontend/dist "${FRONTEND_PORT:-3000}" /index.html
