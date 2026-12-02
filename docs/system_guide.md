# GeoView 系统说明

本文档记录当前可运行版本的服务、目录、持久化和部署约束。

## 1. 服务与端口

| 服务 | 技术栈 | 宿主机端口 | 验证地址 |
| --- | --- | --- | --- |
| GeoView 前端 | Vue | 3000 | `http://localhost:3000/` |
| GeoView 后端 | Flask | 5008 | `http://localhost:5008/api/auth/session` |
| Miner 前端 | Vue/Vite | 4000 | `http://localhost:4000/` |
| Miner 后端 | Node/Express | 8000 | `http://localhost:8000/api/auth/session` |
| 推理 Worker | Python/MMSeg | 无 | 通过 `/api/inference/capabilities` 查询 |
| 空间 Worker | Python/GDAL | 无 | 通过项目空间任务接口查询 |
| MySQL | MySQL 8.0 | 默认不暴露 | 容器内 `3306` |

注意：Miner 后端根路径 `http://localhost:8000/` 返回 `404` 是正常现象。

## 2. 容器内关键目录

```text
/app/backend
/app/frontend
/app/miner
/app/backend/static
/app/miner/change_matrix_outputs
/app/miner/uploads
/app/backend/runtime/inference_jobs
/project_storage/incoming/dali
/project_storage/projects/{project_id}
```

## 3. Docker 编排

当前生产编排文件：

```text
docker-compose.prod.yml
docker-compose.gpu.yml
```

当前镜像：

```text
APP_IMAGE=yunnan-runtime:current
INFERENCE_IMAGE=yunnan-inference-worker:current
MYSQL_IMAGE=registry.openanolis.cn/openanolis/mysql:8.0.30-8.6
```

Web 与推理镜像分离；基础 Compose 让推理镜像在 CPU 运行，叠加 `docker-compose.gpu.yml` 后仅推理 Worker 获得 NVIDIA GPU。

命名卷：

```text
yunnan_backend_static
yunnan_mysql_data
yunnan_hf_cache
yunnan_miner_outputs
yunnan_miner_uploads
yunnan_inference_runtime
```

## 4. 异步推理

Flask 创建和查询 MySQL 任务，Miner Node 只代理请求，`inference-worker` 串行领取任务并复用已加载模型。新任务必须提交 `project_id`；矿山归属校验和输出目录均按项目隔离。

```text
POST /api/inference/jobs
GET  /api/inference/jobs/{job_id}
POST /api/inference/jobs/{job_id}/cancel
GET  /api/inference/capabilities
```

任务终态：`succeeded`、`succeeded_with_fallback`、`partial_failed`、`failed`、`cancelled`。

### 4.1 解译平台的项目路由

Miner 从当前项目进入地物分类或光谱指数页面时，会在 URL 和请求中携带 `project_id`。后端只读取该项目最新的活动矿山矢量资源，并只处理已绑定到该项目的矿山 FID，不会扫描或写入其他项目。

- TIFF 的有效像元与一个或多个矿山多边形相交：按命中的 FID 和年份发布到 `project_storage/projects/{project_id}/outputs`，矿山弹窗读取对应的地物分类、变化矩阵或光谱指数数据。
- TIFF 未命中当前项目或没有项目上下文：转为**独立地物分类**（见 4.2），同样由推理 Worker 执行，结果只留在 GeoView 解译平台的历史记录里，不写项目矿山数据。
- TIFF 缺少可用 CRS：无法做项目空间关联，按独立分类处理并给出提示。
- 地物分类的变化矩阵使用同一 FID 最近两个已有年份计算；只有一个年份时仍显示分类结果，但不生成虚假的变化矩阵。
- 光谱指数沿用同一项目匹配规则，并按 `FID + 指数类型 + 年份` 覆盖更新。

相关接口：

```text
POST /api/analysis/kml_roi_inference
POST /api/analysis/spectral_indices
GET  /api/projects/{project_id}/outputs/inference/{fid}/{filename}
```

浏览器的 CORS 预检 `OPTIONS` 请求不要求登录；实际业务请求仍经过会话鉴权。

NVIDIA 兼容、自检和回退见 `docs/inference_gpu_compatibility.md`。

### 4.2 独立地物分类（不建项目的快速解译）

解译平台「地物分类」有两个入口，业务定位不同，推理引擎相同（同一个模型、同一个推理 Worker）：

| | 独立地物分类 | 项目智能解译 |
| --- | --- | --- |
| 入口 | GeoView「智能解译 → 地物分类」，不需要项目 | Miner 项目工作台「智能解译」，项目已建档并有矿山边界 |
| 输入 | 一幅临时影像（tif/tiff/img/jp2/ENVI），或浏览器里裁剪出来的图片 | 项目影像，可多年度 |
| 范围 | 整幅影像；选了项目且影像与矿山相交时自动转为项目模式 | 每座矿山按边界裁剪 |
| 预处理 | 提 RGB → 2%/98% 拉伸 → 1024×1024 切片 → 缩到 512×512；可选 CLAHE/锐化、平滑/滤波 | 矿山范围裁剪 → 拉伸 → 缩到 512×512；没有增强选项 |
| 成果 | 预览图 + 分类栅格 `label.tif` + 叠加图 `overlay.tif`（GeoTIFF，带坐标，原影像 1/2 分辨率）；临时结果，可删除 | 带坐标的分类成果、变化矩阵、矢量化、人工修订、统计、导出、快照 |

流程：`POST /api/analysis/kml_roi_inference`（整幅影像）或 `POST /api/analysis/semantic_segmentation`（裁剪图片）只创建任务并返回 `job`（`request.job_kind = standalone_segmentation`），前端轮询 `GET /api/inference/jobs/{id}`；推理 Worker 在 `applications/inference/standalone.py` 里完成切片、推理和拼接，发布到 `miner/change_matrix_outputs/standalone/{任务编号}/`（命名卷 `miner-outputs`），每幅影像登记一条历史记录（`Analysis` 表，类型「地物分类」）。成果文件经 `GET /api/analysis/standalone_output/{任务编号}/{序号}/{文件名}` 提供（要求登录）；删除历史记录时，同任务的记录删光后成果目录一并删除。

与旧同步通道（容器化前可用、之后失效）的两处有意差别：拉伸端点只统计有效像元（旧版把黑边也算进去）；没有 nodata/掩膜元数据时，「与影像边缘连通的黑区」在 1/8 分辨率掩膜上判断。单幅影像最多 2500 个切片。

已知限制（2026-12-02 真实 GPU 验收实测，旧版相同）：切片之间独立推理、没有重叠，切片边界处可能出现类别台阶——边界处相邻像元类别不同的比例约 30%，切片内部约 2%；每片最外圈一个像元是模型输出的固有复制。坐标与拼接位置已核对无错位（见 `standalone-gpu/alignment_check.py`）。成果为原影像 1/2 分辨率；历史卡片里的两张预览图是 JPEG。

## 5. 离线底图

地图使用项目级资源，不再生成或挂载全局 `yunnan_miner_tiles`。大型底图先放入宿主机 `project_storage/incoming`，再由工作台登记；`spatial-worker` 将瓦片写入：

```text
project_storage/projects/{project_id}/tiles/{resource_id}/{z}/{x}/{y}.png
```

接口和路由必须携带项目 ID：

```text
#/map/{projectId}
GET /api/projects/{projectId}/map/manifest
GET /tiles/projects/{projectId}/{resourceId}/{z}/{x}/{y}.png
```

旧全局矿山、统计和瓦片接口返回 `410 Gone`。

底图有两种进入方式（候选列表同源，均出现在空间资源面板「选择底图」步骤）：

- **投递目录**：把影像放入宿主机 `project_storage/incoming`（或 `OFFLINE_MAP_DIR`
  挂载目录），点「刷新导入目录」后出现在候选列表——整省/大体积底图推荐此方式；
- **网页上传**（2026-10-31 新增）：第 3 步的「上传底图到导入目录」按钮，浏览器
  流式直传（上限 15GB，显示上传进度），落盘同一 `incoming/` 目录。

## 6. 部署入口

- 离线部署：`offline_deployment_guide.md`
- Windows 完整离线迁移：根目录 `deploy_offline.ps1`
  - 仅校验：`powershell -ExecutionPolicy Bypass -File .\deploy_offline.ps1 -ValidateOnly`
  - 正式部署：`powershell -ExecutionPolicy Bypass -File .\deploy_offline.ps1`
  - 默认模式：脚本只使用 `docker-compose.prod.yml` 的 CPU 模式，不会自动叠加 `docker-compose.gpu.yml` 或启用 GPU
  - 宿主输入完整性：根目录 `HOST_SHA256SUMS` 固定校验源码、模型、`project_storage/` 和 `maps/dali/` 等 42,644 个文件（37.536GiB）；镜像和卷归档分别由 `images/SHA256SUMS`、`volumes/SHA256SUMS` 校验
  - 完整预检：三类清单合计读取 59,026,472,163 字节（54.973GiB，约 55.0GiB）的被校验数据，不代表整个目录大小；机械盘上可能耗时较长，运行期间不得修改迁移目录
  - 启动门禁：七个云南容器必须全部为 `running`；`yunnan-backend`、`yunnan-frontend`、`yunnan-miner-api`、`yunnan-miner-web`、`yunnan-mysql` 还必须为 `healthy`，两个 Worker 只要求 `running`
  - 安全：整个迁移目录包含 `.env`、`backend/.flaskenv`、数据库及业务文件，必须通过受控介质或可信链路传输
  - 失败处理：不得自行删除、重建或覆盖已创建的云南容器和卷；保留完整错误输出，由运维按 `yunnan.offline.restore=<runId>` 标签核对恢复归属后处理
- Docker 调试历史归档（禁止用于云南部署）：`docs/docker_hotfix_debug.md`
- 重启排障：`docs/docker_restart_guide.md`
