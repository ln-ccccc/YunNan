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
| 输入 | 一幅临时影像（tif/tiff/img/jp2/ENVI），或普通图片 | 项目影像，可多年度 |
| 范围 | 整幅影像（默认），或页面上用地图框选的一块区域；选了项目且影像与矿山相交时自动转为项目模式（框选的区域不生效并给出提示） | 每座矿山按边界裁剪 |
| 预处理 | 提 RGB → 2%/98% 拉伸 → 1024×1024 切片 → 缩到 512×512；可选 CLAHE/锐化、平滑/滤波；切片可重叠（默认 50%） | 矿山范围裁剪 → 拉伸 → 缩到 512×512；没有增强选项 |
| 成果 | 预览图 + 分类栅格 `label.tif` + 叠加图 `overlay.tif`（GeoTIFF，带坐标，原影像 1/2 分辨率）；临时结果，可删除 | 带坐标的分类成果、变化矩阵、矢量化、人工修订、统计、导出、快照 |

流程：`POST /api/analysis/kml_roi_inference`（整幅影像）或 `POST /api/analysis/semantic_segmentation`（裁剪图片）只创建任务并返回 `job`（`request.job_kind = standalone_segmentation`），前端轮询 `GET /api/inference/jobs/{id}`；推理 Worker 在 `applications/inference/standalone.py` 里完成切片、推理和拼接，发布到 `miner/change_matrix_outputs/standalone/{任务编号}/`（命名卷 `miner-outputs`），每幅影像登记一条历史记录（`Analysis` 表，类型「地物分类」）。成果文件经 `GET /api/analysis/standalone_output/{任务编号}/{序号}/{文件名}` 提供（要求登录）；删除历史记录时，同任务的记录删光后成果目录一并删除。

与旧同步通道（容器化前可用、之后失效）的两处有意差别：拉伸端点只统计有效像元（旧版把黑边也算进去）；没有 nodata/掩膜元数据时，「与影像边缘连通的黑区」在 1/8 分辨率掩膜上判断。单幅影像最多 2500 个切片。

**切片重叠率**（`tile_overlap`，可选 0 / 0.125 / 0.25 / 0.5，请求未指定时 50%）：0 是旧版做法，切片各自推理、直接拼接，切片线上相邻像元类别不同的比例约 30%（切片内部约 2%），成果里能看到沿切片线的矩形痕迹。大于 0 时相邻切片重叠，各片的 logits 按中心权重（中心 1、边缘趋近 0）加权后再取最大类，拼接处没有台阶。2026-12-03 真实 GPU 实验（6144×6144 宾川影像，无标注数据，只看稳定性）：接缝与矩形伪影 12.5% 起即消失；换切片起点（4 个错开量）后整幅一致率——不重叠 86.7%，12.5% 平均 90.1%（最差 88.2%），25% 平均 91.1%（最差 88.2%），50% 平均 93.8%（最差 89.8%），排序在每个起点上都成立，但 50% 的优势不大（比 25% 平均高 2.7、最差高 1.6 个百分点）；片数 36 → 49 / 64 / 121，显存不变。50% 时每个像元都落在某一片的中心区域，剩下的约 6% 是整片上下文不同带来的，与离切片线的距离无关。各类面积占比随重叠率、起点的变化都在 1.6 个百分点以内。要复现旧成果选 0（同一网格重跑逐像元相同）。

**自定义解译区域**（`roi_bbox`，WGS84 外包框 `[西, 南, 东, 北]`，只支持单幅带坐标的影像）：页面上勾选「只解译框选的区域」后，点「开始处理」上传完成时弹出地图（整幅影像的概览，`GET /api/analysis/standalone_overview?path=` 给出四角经纬度与图片地址），按住鼠标拖出范围；后端按坐标把范围换算成影像上的像元窗口（起点向外落到偶数、不出影像），只对这块切片推理，成果的坐标范围就是这块窗口。切片重叠率大于 0 时，推理范围比所框区域往外扩半个切片（512 源像元，不出影像），让区域边缘的像元也落在完整的切片里——否则区域右边、下边的切片被截短、拉成正方形送进模型，边缘一带与整幅解译对不上（2026-12-03 实测一致率只有 83.5%）；`result.json` 的 `roi_inference_window` 记录实际推理范围。拉伸端点仍按整幅统计。框到黑边/掩膜、区域不在影像内或不足 32 像元、影像没有坐标系时给出明确错误。匹配到矿山时范围由矿山边界决定，框选不生效并在 `warnings` 里说明。

成果分辨率：是原影像的 1/2——流水线沿用旧同步通道的做法，把 1024 像元的切片缩成 512 送给模型（模型输入固定 512×512），成果按模型输出落盘。同一切片数下改成 512 像元切片、不缩放直接送入，结果差别很大（同一幅影像整幅一致率 71%，林地 7.5% → 18.1%、裸地 14.7% → 4.9%），哪一种更准没有标注无法判断，是否改成原分辨率待定，默认未改。历史卡片里的两张预览图是 JPEG。

### 4.3 项目删除、回收站与影像登记删除

Miner 项目工作台的删除链路（2026-12-03 起）：

- **删除项目**（详情页「删除」，或项目列表勾选后「批量删除」）：活动项目和归档项目都可以直接删除，不必先归档。项目有进行中的推理/切片任务时拒删并说明原因（HTTP 409）。删除后项目从列表移除，存储目录整体移入 `project_storage/trash/{id}_{时间戳}_{随机串}/`，数据库行保留并打上 `deleted_at`。
- **回收站**（项目列表上方「回收站」按钮）：列出已删除且未彻底删除的项目（最多 200 个）。「恢复」把目录移回原位、清掉 `deleted_at`，项目回到删除前的生命周期状态；「彻底删除」清掉该项目的解译成果、影像登记、空间资源、导出与快照记录，并删除回收站里的目录，只留一条活动记录（`project_purged`），不可恢复。
- **删除影像登记**（「影像管理」清单每行「删除登记」）：只删登记；被任何解译任务引用的登记不能删除。登记的是本项目裁剪/切片生成的影像、且没有其它登记共用这个文件时，影像文件一并删除；上传的原始影像只删登记、不删文件。清单接口每项的 `deletes_file` 按同一规则给出。

相关接口：

```text
DELETE /api/projects/{project_id}                      移入回收站
POST   /api/projects/batch/delete
GET    /api/projects/trash
POST   /api/projects/{project_id}/undelete             恢复
DELETE /api/projects/{project_id}/purge                彻底删除
DELETE /api/projects/{project_id}/datasets/{dataset_id}
```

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
- 重启排障：`docs/docker_restart_guide.md`
