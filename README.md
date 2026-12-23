# 云南矿山生态修复智能监测平台 · YunNan

平台按项目管理矿山边界、离线底图、遥感影像和分类成果。监测人员可以在地图上定位矿山，结合多期光谱指数判断植被变化，再对分类图斑进行人工复核、修订并导出台账。

[离线部署](docs/offline_deployment_guide.md) · [开发验证](docs/development-standard.md) · [升级报告与验收范围](docs/YUNNAN_PLATFORM_UPGRADE_REPORT.md)

![项目工作台与项目筛选](docs/upgrade-20261222/screenshots/1223-ui-1366light.png)

> 本页截图来自隔离验证环境，包含模拟数据。矿山数量、影像年份和底图缩放范围取决于实际项目。

## 从建档到交付

| 步骤 | 操作 | 检查结果 |
| --- | --- | --- |
| 1. 项目建档 | 在工作台创建或选择项目 | 查看准备度、阻塞原因和下一步操作 |
| 2. 准备空间数据 | 导入矿山边界并映射字段，上传或登记底图 | 确认底图已激活，边界与影像位置吻合 |
| 3. 解译与分析 | 登记推理影像，发起地物分类或光谱指数计算 | 查看任务进度、分类成果或指数统计 |
| 4. 人工复核 | 在 GeoView 检查图斑并保存修订 | 核对成果版本，保留自动分类基线 |
| 5. 成果交付 | 选择成果版本，导出空间数据和台账 | 核对导出清单、来源版本和校验信息 |

## 工作台与影像管理

项目管理、影像管理、智能解译、图斑编辑、数据管理、查询搜索和系统设置共享当前项目。管理员可在系统设置中修改口令，服务重启后以服务器 `.env` 为准。

工作台分别显示项目生命周期和工作流准备度。归档后仍可查看检查结果，页面不再推荐下一步操作。影像管理支持手绘范围或按矿山边界外扩裁剪，也可按固定像素或面积切片。

## 矿山地图

按州市、治理状态和开采方式筛选矿山，也可以搜索矿山 ID 定位。切换项目后返回，地图会恢复该项目的搜索条件、筛选、选中矿山和页签。退出登录或会话失效时清空这些记录。

![矿山地图](docs/upgrade-20261222/screenshots/1223-final1366.png)

通过年份播放查看修复过程。打开矿山详情可对照 NDVI、NDBI、NDWI 和 NDSI 年际曲线、变化矩阵、分类来源与原始影像。

## 智能解译与图斑编辑

在工作台选择已就绪的影像发起地物分类。光谱指数页面支持按项目和年份查看历史记录。刷新失败时，页面会标明仍在展示旧数据，并暂时隐藏删除操作。

![光谱指数分析深色界面](docs/upgrade-20261222/screenshots/1223-polish-spectralindices-dark-1366.png)

在 GeoView 中选中图斑，核对类别与几何范围。保存会创建新修订，遇到版本冲突时不会自动覆盖他人的修改。

![GeoView 图斑编辑](docs/upgrade-20261222/screenshots/geoview-editor-selected-1920x1080-light.jpg)

<details>
<summary>查看更多界面，包括登录、影像管理、质量复核和数据导出</summary>

| 登录 | 影像管理 |
| --- | --- |
| ![登录](docs/upgrade-20261222/screenshots/miner-login-1920x1080-light.jpg) | ![影像管理](docs/upgrade-20261222/screenshots/miner-tools-imagery-1920x1080-light.jpg) |
| **质量复核（组件演示）** | **数据导出** |
| ![质量复核](docs/upgrade-20261222/screenshots/1223-ui-review.png) | ![导出面板](docs/upgrade-20261222/screenshots/miner-export-panel-1920x1080-light.jpg) |

</details>

## 成果与配置快照

支持 GeoJSON、CSV、SHP、XLSX、DXF 导出。台账按北京时间显示。项目配置快照可下载、恢复或跨环境导入。迁移前还需单独备份原始影像、瓦片、成果文件和数据库。

## 核心能力一览

- **项目工作台**：项目建档/归档/批量操作、工作流准备度（readiness 与生命周期分离，AGENTS §4）、八类公开资产目录（`ProjectAssetView`）、机器可读活动审计（`action_code` 持久化 + 界面中文本地化）
- **空间资源**：矿山边界导入（KML/KMZ/GeoJSON，FID 校验与字段映射）、离线底图登记与自动切片、历史底图保留与重新激活
- **智能推理**：受控影像登记后一键发起（tif/tiff/img/jp2），GPU 优先，CPU 自动回退，可通过 `INFERENCE_BATCH_SIZE` 设置瓦片批量大小；光谱指数（NDVI/NDBI/NDWI/NDSI）逐矿计算与项目级聚合
- **成果体系**：分类成果矢量化、GeoView 人工修订（乐观锁 + 编辑审计）、四格式导出与台账 Excel（含推理耗时列）、项目配置快照与恢复
- **安全边界**：影像登记走受控 storage_key、路径防遍历与项目沙箱前缀校验、会话鉴权、导出仅写入项目受控目录（附清单与校验值）

## 开发入口

修改前请阅读 [项目规则](AGENTS.md)、[架构契约](docs/architecture/project-structure-and-low-coupling-contract-v1.md) 和 [协作手册](docs/agent-collaboration-guide.md)。

### 目录结构

- `backend`：Flask 后端——项目领域、空间服务、推理调度、光谱指数、分类成果与导出
- `miner`：项目工作台（Vue 3）与 Node/Express 同源 BFF（`miner/src` 前端、`miner/routes`+`miner/services` 转发层）
- `frontend`：既有 Vue GeoView 解译前端（含分类成果矢量编辑器）
- `docker`：容器入口脚本、离线镜像构建与运行脚本
- `docs`：部署指南、架构契约、开发规范、测试方法手册、性能规划与实施计划
- `tests/fixtures`：项目概览与资产接口的契约黄金样例（后端与 BFF 测试共用）

## 快速开始

- **离线部署（推荐）**：见 [docs/offline_deployment_guide.md](docs/offline_deployment_guide.md)；Windows 完整迁移使用 `deploy_offline.ps1`（先 `-ValidateOnly` 预检）。GPU 推理需宿主机 NVIDIA 驱动，启动时叠加 `-f docker-compose.gpu.yml`。
- **后端验证** 使用 Python 3.10 与 GDAL 配套环境或项目运行镜像，按[开发规范第 7 节](docs/development-standard.md)选择隔离测试命令。

### 前端验证

在仓库根目录打开 PowerShell，分别进入 Miner 和 GeoView 运行测试与构建。首次安装依赖时在对应目录执行 `npm ci`。

```powershell
Push-Location miner
node --test
npm run build
Pop-Location

Push-Location frontend
node --test
npm run build
Pop-Location
```

前端测试与构建不覆盖真实 GPU 推理。浏览器验证、切片与推理的实际测试范围见[升级报告](docs/YUNNAN_PLATFORM_UPGRADE_REPORT.md)。

## 不纳入版本库的运行资产

模型权重、原始影像、项目数据（`project_storage/`）、推理输出、离线镜像、Docker 卷及本地密钥（`.env`）均由 .gitignore 排除。部署时按 docs 中的离线部署说明放置对应资产，不要将其提交到仓库。
