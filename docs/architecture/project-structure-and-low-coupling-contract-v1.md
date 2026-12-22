# 项目结构与低耦合契约 v1

> 状态：设计冻结，尚未代表所有接口已经实现。
> 生效范围：YunNan 项目全部新增和修改；Project Hub 是首个落地模块。
> 规则入口：[根目录 AGENTS.md](../../AGENTS.md)。

## 1. 目标

本项目不建设通用项目管理系统。本期的架构目标是让项目工作台能够一致回答：

1. 项目当前处于哪个业务生命周期；
2. 当前工作流还缺哪些必要条件；
3. 项目有哪些空间、影像、成果和交付资产；
4. 哪些后台任务正在运行或失败；
5. 某项导出、成果或配置快照来自哪些输入和版本。

低耦合的验收标准不是“文件变多”，而是每个模块只拥有一种业务责任，下游只依赖公开 DTO/HTTP 契约，且可以在 mock 上游的情况下独立测试。

## 2. 当前事实与目标边界

当前 `ProjectWorkspace.vue` 同时承担项目列表、项目表单、空间资源向导、矿山展示、数据集登记、时间线、导出与备份，属于需要逐步拆分的协调层。后端已经有项目、空间资源、空间任务、数据集、活动、导出和备份记录。

本契约**不要求**立即迁移表结构、移动历史文件或替换已有 API。首期优先新增只读聚合模型，现有接口保持兼容；只有确实无法表达的新增业务事实才新增存储字段或表。

## 3. 领域边界

```text
Miner Web
  -> Miner BFF
    -> Flask Project API
      -> Project Hub（项目、概览、资产、活动）
      -> Spatial（矿山、底图、空间任务）
      -> Inference（固定模型任务、暂存输出）
      -> Results（正式成果、矢量修订、导出）
```

| 边界 | 拥有的数据/行为 | 公共输出 | 不得承担 |
| --- | --- | --- | --- |
| Project Hub | 项目生命周期、项目概览、资产 Read Model、活动审计 | `ProjectOverviewView`、`ProjectAssetView` | 模型加载、瓦片处理、直接读取前端路径 |
| Spatial | 矿山矢量、底图、切片、激活和空间任务 | 空间资源/任务 DTO、地图 manifest | 分类成果修订、项目业务状态决策 |
| Inference | 固定模型任务、能力检查、临时输出 | 任务 DTO、结果暂存引用 | 在线训练、正式成果发布 |
| Results | 结果发布、矢量 revision、来源追溯 | 成果/版本 DTO、可下载制品 | 修改原始影像、调用模型内部实现 |
| Miner BFF | 鉴权透传、同源路由和轻量适配 | 浏览器可消费 HTTP 响应 | 领域规则、数据库访问、路径扫描 |
| Miner Web | 当前项目上下文与用户交互 | 视图状态 | 计算项目准备条件、访问物理存储 |

## 4. 四层状态模型

### 4.1 项目生命周期

`lifecycle_status` 是项目唯一持久化业务状态：

```text
draft -> active -> completed -> archived
```

它表达项目管理层面的阶段，不表达资源是否齐备、任务是否运行或成果是否已审核。当前数据库字段 `Project.status` 是兼容期内的存储来源；首期不得为了名称统一而破坏现有 `status` API。

项目基本信息中，区域和负责人各最多 255 个字符，备注最多 65,535 个 UTF-8 字节。创建或编辑项目时超限返回 HTTP 400；导入或恢复配置快照时超限返回 HTTP 422。校验通过后才写入项目信息。

### 4.2 项目准备情况

`readiness` 是 Project Hub 在读取时计算的只读结果：

```text
blocked | partial | ready
```

首期采用可解释的检查项，不做没有业务依据的百分制或权重评分。`total` 固定为 `5`，`checks` 必须按下表顺序返回五项，且每项只包含 `code`、`status`、`reason_code`：

| 检查 code | 通过条件 | 典型 blocker |
| --- | --- | --- |
| `PROJECT_PROFILE` | 项目名称与监测期有效 | `PROJECT_PROFILE_INCOMPLETE` |
| `MINE_BOUNDARY` | 存在可用矿山边界资源 | `NO_MINE_BOUNDARY` |
| `ACTIVE_BASEMAP` | 存在已激活且可读的项目底图 | `NO_ACTIVE_BASEMAP`；记录已激活但磁盘瓦片缺失（`.active` 标记或 PNG 瓦片丢失，2026-11 验收 R3 数据级巡检）时为 `ACTIVE_BASEMAP_TILES_MISSING` |
| `INFERENCE_INPUT` | 存在已验证的相对 `storage_key`，且影像格式为 `tif`、`tiff`、`img` 或 `jp2` | `NO_INFERENCE_INPUT` |
| `REVIEWABLE_RESULT` | 任一 `ClassificationResult.vector_status` 为 `ready` 或 `ready_empty` | `NO_REVIEWABLE_RESULT` |

历史绝对 `file_path` 记录最多只能公开为 `registered` 资产，不能通过 `INFERENCE_INPUT` 检查；只有经验证的相对 `storage_key` 和受支持栅格格式（`tif`/`tiff`/`img`/`jp2`，GDAL 可读的单文件格式）组合才是可推理输入。

`passed/total` 只表示工作流覆盖度。`readiness` 独立于 `lifecycle_status` 计算，项目归档不改变五项检查的计算结果。是否可执行某个具体操作（如“启动推理”或“导出”）由后端返回对应 capability，不能用总分猜测，也不能让前端自行放宽条件。

### 4.3 资产状态

所有资产在对外聚合模型中使用：

```text
registered | processing | ready | failed | superseded
```

该状态属于单条资产。它允许底图处理失败而项目仍为 `active`，也允许旧版本底图为 `superseded` 而新版本继续使用。

对既有空间资源的公开映射固定为：`pending → registered`、`processing → processing`、`active → ready`、`failed → failed`、`retained → superseded`。该映射只影响 `ProjectAssetView.status`，不改变原始空间资源状态或项目生命周期。

### 4.4 任务状态

任务状态属于具体 Worker。当前空间任务已使用 `queued`、`running`、`succeeded`、`failed`、`cancelled` 等语义；v1 明确保留该词汇，**不**把它机械改为 `pending`。若未来需要统一展示，由 Read Model 映射展示标签，但原始任务 API 保持兼容。

## 5. ProjectOverviewView 契约

目标接口：`GET /api/projects/{project_id}/overview`。

HTTP 响应沿用标准 envelope：`{success, code, data}`。`data` 是完整的 `ProjectOverviewView`，必须包含 `project_id`、`lifecycle_status`、`summary`、`readiness`、`capabilities`、`blockers`、`next_actions`、`counts` 和 `recent_activity`，不得由页面额外拼接同一项目的状态。

```json
{
  "success": true,
  "code": 0,
  "data": {
    "project_id": 42,
    "lifecycle_status": "active",
    "summary": {
      "id": 42,
      "name": "合成项目示例",
      "region": "示例区域",
      "manager": "项目管理员",
      "remark": "仅用于契约说明。",
      "status": "active",
      "lifecycle_status": "active",
      "monitor_start_year": 2024,
      "monitor_end_year": 2025,
      "mine_count": 1,
      "dataset_count": 1,
      "spatial_status": "partial",
      "map_ready": false,
      "missing_resources": ["active_basemap", "reviewable_result"],
      "latest_activity_at": "2026-09-01T08:00:00Z",
      "create_time": "2026-09-01T08:00:00Z",
      "update_time": "2026-09-01T08:00:00Z"
    },
    "readiness": {
      "status": "partial",
      "passed": 3,
      "total": 5,
      "checks": [
        {"code": "PROJECT_PROFILE", "status": "passed", "reason_code": null},
        {"code": "MINE_BOUNDARY", "status": "passed", "reason_code": null},
        {"code": "ACTIVE_BASEMAP", "status": "blocked", "reason_code": "NO_ACTIVE_BASEMAP"},
        {"code": "INFERENCE_INPUT", "status": "passed", "reason_code": null},
        {"code": "REVIEWABLE_RESULT", "status": "blocked", "reason_code": "NO_REVIEWABLE_RESULT"}
      ]
    },
    "capabilities": {
      "can_open_map": false,
      "can_configure_spatial": true,
      "can_start_inference": false,
      "can_review_result": false,
      "can_export": false
    },
    "blockers": [
      {"code": "NO_ACTIVE_BASEMAP", "severity": "warning"},
      {"code": "NO_REVIEWABLE_RESULT", "severity": "warning"}
    ],
    "next_actions": [
      {"action_code": "CONFIGURE_BASEMAP", "target": "spatial_resource"},
      {"action_code": "REVIEW_RESULT", "target": "classification_result"}
    ],
    "counts": {
      "mines": 1,
      "assets": 2,
      "queued_jobs": 0,
      "running_jobs": 0,
      "failed_assets": 0
    },
    "recent_activity": []
  }
}
```

`summary` 复用现有 `ProjectSummary`，完整字段固定为 `id`、`name`、`region`、`manager`、`remark`、`status`、`lifecycle_status`（与 `status` 同值的语义化别名，AGENTS §4）、`monitor_start_year`、`monitor_end_year`、`mine_count`、`dataset_count`、`spatial_status`、`map_ready`、`missing_resources`、`latest_activity_at`、`create_time`、`update_time`。

`readiness` 固定为 `{status, passed, total, checks}`，其 `checks` 的顺序、代码和字段由第 4.2 节定义。`lifecycle_status` 与 `readiness` 是分离状态；归档项目仍照常计算 readiness。工作台、地图和智能解译都以 `/overview` 的 `capabilities.can_start_inference` 决定是否开放推理入口。状态尚未读取时入口保持禁用，提交前重新确认当前项目能力。

`capabilities` 只能包含下列五项，全部由后端计算：

- `can_configure_spatial = lifecycle_status != archived`。
- `can_open_map` 要求存在可用矿山边界且存在已激活、可读的底图；归档项目若这两类资源仍在，允许只读打开地图。
- `can_start_inference = lifecycle_status != archived`，且 `PROJECT_PROFILE`、`MINE_BOUNDARY`、`ACTIVE_BASEMAP`、`INFERENCE_INPUT` 四项检查均通过。
- `can_review_result` 仅在任一 `ClassificationResult.vector_status` 为 `ready` 或 `ready_empty` 时为真。
- `can_export = can_review_result`。

`blockers` 的元素形状固定为 `{code, severity}`。`next_actions` 由后端按检查顺序输出领域 `{action_code, target}`；归档项目返回空的 next_actions，保留就绪检查和只读能力。它不得返回 Vue 路由、页面标签或其他前端实现细节。`counts` 必须且只能包含 `mines`、`assets`、`queued_jobs`、`running_jobs`、`failed_assets`；其中 `queued_jobs` 单列原始任务状态 `queued`，`running_jobs` 只统计原始任务状态 `running`。

规则所有权：

- 后端决定检查项、blocker、capability 与 `next_actions` 的顺序；
- 前端只将 `action_code` 映射成当前 UI 的中文文案和路由；
- 不返回与 Vue 路由绑定的后端路径，以免领域层与页面结构耦合；
- `GET /api/projects/{id}` 和列表接口继续兼容，`overview` 作为新的聚合读取入口。

## 6. ProjectAssetView 契约

目标接口：

```text
GET /api/projects/{project_id}/assets
GET /api/projects/{project_id}/assets?type=imagery
GET /api/projects/{project_id}/assets?status=failed
```

首期固定 asset type（2026-12-02 新增 `index_source`：光谱指数来源表，来自 `project_dataset.dataset_kind = mine_indices`；
同一指数类型只有最新登记的为 `ready`，其余为 `superseded`）：

```text
mine_boundary | basemap | imagery | index_source | inference_result |
vector_revision | report | export | backup_snapshot
```

统一读取 DTO：

```json
{
  "id": "basemap:17",
  "source_type": "project_spatial_resource",
  "source_id": 17,
  "asset_type": "basemap",
  "name": "2024-春季底图",
  "format": "tiff",
  "status": "ready",
  "version": 2,
  "created_at": "2026-09-04T09:00:00",
  "updated_at": "2026-09-04T10:00:00",
  "spatial": {"crs": "EPSG:4326", "bbox": [100.0, 25.0, 100.2, 25.2]},
  "temporal": {"start": "2024-03-01", "end": "2024-03-01"},
  "provenance": {"source": "offline_import", "parent_asset_ids": []},
  "error": {"code": null, "message": null},
  "capabilities": {"preview": true, "download": false, "activate": false, "retry": false}
}
```

`ProjectAssetView` 是稳定的**读取契约**，而不是立即新建的通用资产数据库表。v1 由适配器聚合现有 `ProjectSpatialResource`、`ProjectDataset`、成果记录、导出记录和配置快照；前端不得依赖这些底层表名或路径。

每个公开 asset 只能拥有 DTO 示例中列出的字段：`id`、`source_type`、`source_id`、`asset_type`、`name`、`format`、`status`、`version`、`created_at`、`updated_at`、`spatial`、`temporal`、`provenance`、`error`、`capabilities`。`source_type` 与 `source_id` 仅是不透明的溯源标识；Web 不得据此对底层表名分支、拼接 URL 或访问物理路径。公开 DTO 绝不可返回 `file_path`、`source_path`、`normalized_path`、`tile_path`、`manifest_path` 或 `output_dir`。

嵌套 `capabilities` 的固定键为 `preview`、`download`、`activate`、`retry`；v1 不增加 `restore` 或其他未冻结键。既有空间资源状态映射统一按第 4.3 节执行。

`POST /datasets` 的成功响应是安全登记回执，仅含 `id`、`asset_id` 和 `status`；页面随后通过 `/assets` 读取公开资产。配置快照恢复成功返回 `ProjectOverviewView`，不得复用旧项目详情 DTO。历史 `GET /api/projects/{project_id}` 为兼容接口，可能仍保留旧字段；新 Miner 工作台不得调用它或把其响应转发给浏览器。GeoJSON/SHP 导出未传 `features` 时，由 Flask 从当前公开矿山边界、项目绑定和数据集生成导出要素，BFF 只转发请求且不得读取旧详情；兼容的显式 `features` 同样必须过滤保留路径键、覆盖 `project_id`，并校验矿山/数据集引用只属于当前项目。

项目化地物分类统一调用 `POST /api/inference/jobs`。Miner 只提交 `project_id`、`dataset_id`、可选 `year` 和 `device`；后端确认数据集属于当前项目、是已就绪的 `imagery`，再解析受控 `incoming/` 下受支持栅格文件、矿山边界和项目输出目录。浏览器不得提交或接收推理输入、KML、输出目录等服务器物理路径。省略 `year` 时使用影像登记年份；两者都没有时，后端直接提示补充年份。

空间矿山预览和公开 GeoJSON 输出可以保留用户定义的业务属性，但必须递归剔除属性名为 `file_path`、`source_path`、`normalized_path`、`tile_path`、`manifest_path`、`output_dir` 的字段（大小写不敏感）。这些是存储保留名，不能作为可映射的矿山字段，也不能作为浏览器可读属性输出。导入时必须将用户所选 FID 映射写入规范化 GeoJSON 的 `FID_1`，使后续地图、矿山选择和自动导出不依赖临时字段映射。

## 7. 工作流与前端数据流

工作流卡是能力检查与导航，不是一次性的强制状态机：

```text
项目建档
  -> 空间资源（Boundary / Basemap）
  -> 推理数据（Imagery / Dataset）
  -> 推理成果（Result / Vector）
  -> 审阅交付（Revision / Report / Export）
```

归档始终属于 `lifecycle_status`，不属于上述数据生产路径。重新登记影像、重新推理和重新审阅是合法循环。

前端目标拆分：

```text
ProjectWorkspace.vue              # 当前项目上下文和装配
ProjectSelector.vue               # 项目选择/筛选
ProjectOverview/
  ProjectSummary.vue
  ReadinessPanel.vue
  WorkflowSteps.vue
  NextActions.vue
ProjectSpatialResources.vue
ProjectAssets/
  AssetList.vue
  AssetFilters.vue
  AssetDetail.vue
ProjectActivity.vue
ProjectDataManagement/
  ExportPanel.vue
  SnapshotPanel.vue
```

拆分前先交付 `ProjectOverviewView` 与 `ProjectAssetView` fixture。子组件只接收公共 DTO 和事件回调；不得分别请求同一项目的概览数据，更不得各自复制就绪判断。

## 8. 活动记录与审计

数据库保存机器可读事件，UI 在展示层映射中文。`GET /api/projects/{project_id}/timeline` 对当前和历史记录统一输出下列时间线 DTO：

```json
{
  "id": 17,
  "event_type": "spatial_job_queued",
  "action_code": "SPATIAL_JOB_QUEUED",
  "actor": "admin",
  "target": {"type": "spatial_job", "id": "uuid"},
  "result": "success",
  "payload": {"resource_id": 16},
  "created_at": "2026-09-04T10:00:00",
  "timestamp": "2026-09-04T10:00:00"
}
```

`ProjectOverviewView.recent_activity` 在兼容期维持紧凑审计 DTO：`action_code`、`actor_id`、`actor_type`、`target_type`、`target_id`、`result`、`job_id`、`payload`、`created_at`。读取器同时兼容旧的结构化 payload 和当前的 `event_type + actor + target + result` 记录；不合格或包含物理路径的历史 payload 必须整条忽略或脱敏，不能传给浏览器。

兼容期可复用现有 `ProjectActivityLog` 的 `event_type`、`actor` 和 `payload_json`；不要因为 v1 目标而一次性重写历史日志。新增事件须同时提供稳定事件类型、action code 映射、目标类型/ID 和 UI 文案映射。

## 9. 项目存储、导出与快照

目标逻辑目录如下。它是新制品的约束，不授权为满足目录美观而搬迁已有大文件：

```text
PROJECT_STORAGE_ROOT/projects/{project_id}/
  raw/
  basemap/
  inference/
  revisions/
  exports/{export_id}/
  snapshots/{snapshot_id}/
```

约束：

1. 客户端只能提交业务参数与可引用资产 ID，不能提交 `output_dir`、绝对路径或相对路径穿越片段。v1 的导出请求仅允许 `format` 和可选 `features`；对于 GeoJSON/SHP，未传 `features` 时由导出服务从当前项目资源生成，配置快照仅允许 `scope=metadata_index`；其他字段或值一律拒绝。
2. 服务端由项目 ID、导出 ID 或快照 ID 生成目标目录，并用 allowlist/路径解析保证结果仍在项目 sandbox 内。目录的每个既有层级以及制品、清单文件本身都不得是 symlink、junction 或其他 reparse point；不得仅因目标仍位于总存储根下而跨项目跟随链接。
3. 每个导出写入 `manifest.json`，至少包含 `project_id`、创建时间、来源资产 ID、版本和可用校验值。
4. 每个项目配置快照写入 `snapshots/{snapshot_id}/manifest.json`，清单必须包含 `snapshot_version`、`project_id` 和 `backup_id`。恢复仅接受与当前项目和快照记录精确匹配、状态为 completed 且 restorable 的普通清单文件；旧的无身份字段清单需要重新生成快照后才能恢复。
5. `ProjectDataset.file_path` 的唯一写入形态是 **storage 根相对键**（如 `incoming/a.tif`、`projects/42/inputs/imagery/clip_xxx.tif`）；任何写入端不得再落绝对路径（2026-10-24 审查 P1-1：clip/slice 曾写绝对路径，导致推理输入校验与跨环境快照导入两处死路）。读取端必须走统一双形态解析器：相对键拼 storage 根；legacy 绝对路径仅在位于当前 storage 根内时兼容接受，根外一律拒绝。推理输入校验接受 `incoming/` 与 `projects/<本项目id>/inputs/imagery/` 两种受控前缀下的受支持栅格。快照 manifest 对外输出的 `file_path` 一律为相对键；跨环境导入时 `incoming/` 与他项目键重定位为目标项目 `projects/<目标id>/inputs/imagery/` 下的相对键（物理影像由运维另行搬运，导入成功不代表文件就位）。
6. 页面把当前元数据备份称作“项目配置快照”；完整灾备仍由数据库、原始数据、瓦片和成果文件的运维恢复流程负责。
7. 下载的本项目配置清单通过现有快照记录原位恢复。迁移导入会核对本地清单内容，拒绝误用迁移入口导入本项目快照。若迁移会替换现有就绪影像，须先确认目标文件、矿山和年份对应关系，校验失败不更新绑定、登记或活动。
8. 项目 CSV 中每条登记单独成行。关联全部矿山的数据集留空矿山字段，历史数据集保留原矿山编号。CSV 的数据集 ID 与 manifest 的数据集来源逐条对应。
9. 项目监测开始和结束年份可空。创建或修改监测年份时，两端都有值则开始年份不得晚于结束年份。已有逆序记录仍允许更新与年份无关的配置。
10. 项目回收以删除活动记载的存储状态为准。删除时本来没有项目目录的项目仅恢复元数据；记录中有回收目录时须按指定目录恢复。恢复后生命周期仍为归档。

## 10. 实施顺序与门禁

| 阶段 | 交付物 | 完成门槛 |
| --- | --- | --- |
| P0 | 状态/资产 DTO、readiness 规则、action code、目录规则、fixture | 契约评审通过；无前端业务判断重复 |
| P1 | 后端 `overview`、`assets` Read Model | Flask 契约测试覆盖成功、无数据、失败资源 |
| P2 | 项目驾驶舱 | UI 仅消费 DTO；现有项目 CRUD 兼容 |
| P3 | 资产目录、活动、导出与快照语义 | 来源追溯与路径安全测试通过 |
| P4 | `ProjectWorkspace` 按职责拆分 | 不增加重复请求；构建与模块测试通过 |
| P5 | 跨模块回归与发布候选 | 小数据端到端链路、失败/恢复路径已验证 |

每次跨模块变更按下列顺序提交：

```text
契约和 fixture -> 提供方实现 -> 消费方实现 -> 集成验证
```

一个 PR 只拥有一个主模块；接口破坏性调整必须新增版本或兼容字段，不能静默替换。

## 11. 非目标

- 不引入 OpenProject、Plane、GeoNode 或 MapStore 的整套平台；仅借鉴其状态、资源与工作台设计思想。
- 不做在线训练、模型权重上传、React 重写、浏览器大影像上传/切片。
- 不做完整 RBAC、审批流、实时多人 GIS 编辑、工时或通用任务看板。

### 矿山矢量压缩包输入

`POST /api/projects/{id}/spatial/mines/preview` 和 `POST /api/projects/{id}/spatial/mines` 共用 JSON 输入。KML、GeoJSON 保留文本 `content`。仅当 `filename` 后缀为 `.kmz` 时，`content` 为标准 Base64 字符串（无 Data URL 前缀），原包不超过 44 MiB，内含一个非加密、单图层且解压不超过 50 MiB 的 KML。仅在内存读取该 KML，不解压附件到磁盘。成功返回 `source_format=kmz`，保留受控原包和规范化 GeoJSON。空包、损坏、歧义或超限返回 400，不改变当前矿界。导入仍需有效的唯一数字 FID 映射。

### 光谱历史的项目范围

新光谱记录在 Analysis.data 保存正整数 project_id，独立计算为 null。它标识发起计算的项目，统计范围仍取 mean_scope，项目发布状态以实际同步回执为准。GET /api/history/list 在 type=光谱指数计算 时可传 project_id，服务端分页前只选该未删除项目的记录，无数据返回空列表，非法参数返回 400，项目不存在返回 404，未登录仍拒绝。省略 project_id 保留原历史查询语义，旧记录不推测归属。此筛选不改变已有访问权限。

### 光谱历史的记录容量与逐矿明细

`analysis.data` 是 `varchar(2048)`，生产库为 MySQL 严格模式，超长写入直接失败（实测 26 座矿山即超限，SQLite 不拦截）。光谱记录因此只保存有界摘要：固定字段加 `fid_count`，逐矿明细 `fid_stats` 与 `matched_fid_list` 不再内联，原子写入结果图同目录的 `spectral_<指数>_<12位编号>.stats.json`，文件名记在 `fid_stats_file`，仅供服务端使用。摘要超过 2000 字符按计算失败处理，不截断。

明细经 `GET /api/history/spectral_stats/{记录号}` 读取，需登录；记录必须是光谱类型，否则 404。响应 `data` 为 `{matched_fid_list, fid_stats}`。旧记录（明细内联在 data 里）同样经此接口返回；明细文件丢失、损坏或文件名不符时返回空列表，不影响摘要。历史列表中的旧记录若 data 为空、不是合法 JSON 或不是对象，按 `data: null` 返回。

成功、无数据、参数错误、失败四种响应以及逐矿明细样例在 `tests/fixtures/project-hub-v1/spectral-*.json`，由后端测试与真实响应逐字段比对，GeoView 测试读取同一批文件。回滚只回滚代码：不涉及表结构变更，旧代码读取新记录时忽略新增字段。
