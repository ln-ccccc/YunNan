# 分类成果矢量 v1 契约

> 状态：v1 数据与 HTTP 契约。2026-09-05 在项目工作台开发分支核对到成果路由、修订服务、GeoView 编辑器及对应测试代码；这不代表已合并、已部署或已完成实机验收。接手时以目标工作树的代码与测试结果确认实现状态。

## 1. 适用范围与变更规则

本契约适用于项目内的自动分类成果、GeoView 读取与编辑、服务端 GeoJSON 导出，以及受会话与项目归属校验保护的底图瓦片读取。v1 的破坏性变化必须新建 v2，不能静默重命名字段、类别代码、路由或错误语义。

除文件下载外，JSON 响应沿用项目既有的响应信封；本契约不重定义既有顶层字段。下文出现的返回字段均位于既有响应的 `data` 中。错误细节必须位于 `data.details`，且前端 Axios 封装不得吞掉 HTTP status。

`{project_id}` 和 `{result_id}` 是正安全整数，必须按现有项目主键约束解析；v1 不接受 UUID、任意字符串、服务器路径或任意 URL 作为这两个标识。`{resource_id}`、`{z}`、`{x}`、`{y}` 仅表示路由参数，不能用于传入服务器路径或任意 URL。

### 分类矢量的面积口径和缓存

概览与分类成果统计采用同一球面面积函数：Polygon 的外环面积减去所有内环，MultiPolygon 为各 Polygon 面积之和。逐类别累计未舍入面积，新生成的 sidecar 保存完整浮点面积，展示仍按既有精度舍入；已有修订 sidecar 已采用同一算法，但面积保留两位小数。相邻共边、内环和未分类空白合法；历史图斑重叠仍按既有逐面统计，不自动归属或修复。

趋势报告使用未舍入的两期面积计算面积差，再分别按接口既有的平方千米精度输出端点和差值；分别舍入后的端点之差可能与舍入后的真实差值相差一个末位单位。

概览逐成果面积缓存的签名包含面积口径版本。部署新代码后，旧签名在读取时按当前成果重新计算并原子更新，其他派生缓存及历史 sidecar 不变；进程内概览缓存沿用最长 120 秒 TTL。历史 sidecar 为正确语义的两位小数结果，误差不超过每类别 0.005 m²；如业务需要历史完整精度，应另行授权，按成果和修订身份从对应快照生成并核对新 sidecar、备份旧文件后原子替换，允许逐项重试与恢复，不能改动源成果。回滚代码会使新旧面积缓存签名不匹配并按旧实现重新计算；正式环境不应事先批量重算，部署前需评估首次重算负载及回滚影响。

## 2. 空间、标签与类别

### 第二批几何完整性检查（增量接口）

以下接口为新增能力；既有 `POST .../revisions` 的请求、成功/错误语义和兼容行为保持不变。旧客户端仍可调用原接口，因此其保存不具备本节新增重叠确认保障；新 GeoView 走下述受检接口。两条新接口均沿用项目鉴权、成果归属、10 MiB 请求上限及基准版本乐观锁。

- `POST .../geometry/topology-check`：请求字段为 `base_revision_no` 与 `feature_collection`，只读；可提交空集合检查清空影响。服务端先按既有保存规则校验几何、身份和容量，再比较基准及候选覆盖。`data` 含 `base_revision_no`、`complete`、`errors`、`overlaps`、`coverage`。`overlaps` 按稳定图斑 ID 配对，含类别、`new` / `unchanged` / `increased` / `reduced` / `changed` / `removed`、旧/新面积、新增/减少面积及定位范围；候选无 ID 用不与任何真实 ID 冲突的临时标识及提交序号。`coverage` 分别报告相对基准新增/减少的面积、定位范围及相关图斑。旧/新相同面积但位置不同不抵消；原有未分类区域不视为新增空白。点接触、共边不算重叠；孔洞合法；面积使用服务端球面面积函数，不按固定面积阈值忽略微小重叠。
- `POST .../revisions/checked`：请求为既有保存字段加可选布尔值 `confirm_new_overlap` 及 `topology_fingerprint`。只读检查返回按项目、成果、基准版本和提交要素计算的 SHA-256 快照摘要；明确确认新增重叠时必须带匹配摘要。服务端在写入前再次检查提交快照并比对摘要；确认针对不同快照时以 422 `TOPOLOGY_CONFIRMATION_STALE` 拒绝，摘要只防止错误套用确认，不是鉴权令牌。新增或扩大的正面积重叠未确认时以 422 `NEW_OVERLAP_CONFIRMATION_REQUIRED` 返回可定位问题；匹配确认后按既有 CAS 创建新修订。既有重叠本身不阻止保存；删除造成的覆盖减少是提示，不自动判为非法。几何、ROI 和容量的既有硬性校验不放宽。

重叠行带 `new_feature_ids`（该对中不在基准快照的图斑编号），以及两个不看编号、只看土地的字段：`fresh_area_m2` 是本对新增的重叠里落在基准任何一对重叠范围之外的部分；`inside_historical_overlap` 表示新出现或变大的重叠全部落在基准已有的重叠范围之内（容差 1e-6 m²，只吸收浮点碎屑，不影响重叠的检出与报告——任何正面积重叠都会列出，面积照实返回）。顶层 `overlap_change` 给出相对基准新变成重叠、不再重叠的范围面积 `gained_area_m2` / `lost_area_m2` 及定位范围。

只按编号配对分不开两种情形：拆分、合并、重画后重新领号的历史重叠会以 `new` 出现，但 `inside_historical_overlap=true`，拆分与合并不改变 `overlap_change`；新画的面压到别人身上同样带新编号，但 `fresh_area_m2>0`。确认规则不变：状态为 `new` / `increased` / `changed` 的对子，受检保存前都要用户确认；界面须按上述字段把「编号变化」与「新增重叠范围」分开说，不能把前者宣称为新增重叠面积，也不能据此静默放行。样本 `relabelled` 见 `docs/vector-result-topology-fixtures.json`，测试 `backend/test_topology_identity.py`。
- 基准缺稳定图斑编号、计算资源上限或其他无法完成比较的情况不得报告为空结果：响应应明确检查未完成及原因；受检保存不得把未完成当作通过。可供实现和调用方共享的成功、空结果、参数错误和失败样本见 `docs/vector-result-topology-fixtures.json`。

### 拆分预览（增量接口）

`POST /api/projects/{project_id}/classification-results/{result_id}/geometry/split` 是只读预览，沿用登录、项目归属、10 MiB 请求体和既有 ROI 校验。请求体仅包含 `geometry`（单个 Polygon）及 `line`（二维 EPSG:4326 LineString，2–5000 个坐标）；线必须简单且非空。暂不支持 MultiPolygon 拆分，不自动简化或移动坐标。

成功切开返回 `outcome: "changed"`、`geometries`（2–50 个有效 Polygon）和原面及各部分的球面面积；合并结果必须覆盖原面且没有新增面积，每个新图斑的坐标位置不得超过 5000。未穿透或仅点接触返回 `outcome: "unchanged"` 和空数组，不改变原面。线与面边界重合、参数无效、越界、结果超限或 GEOS 无法安全分割返回 422，并提供原因；不存在或无权限沿用既有 404/401 行为。预览不分配正式图斑编号、不持久化；用户确认后原图斑由多个继承地类的临时新图斑替代，各部分在保存时获得正式编号，原图斑编号保留在历史版本。确认前可取消，确认后一次撤销应恢复原图斑。实际保存仍经过受检保存和容量、版本、ROI 校验；全画布总量需结合其余图斑检查。成功、未切开、参数错误及失败样本见 `docs/vector-result-split-fixtures.json`。

整体重画暂支持单个 Polygon；原图斑编号、地类和全部内环保留，原图斑在确认前不变。新外环不能容纳原内环时，候选几何由既有校验拒绝。多部件图斑暂不能重画，以免丢弃其他部件；预览显示原/新面积及相对基准覆盖增减。预览不落盘，确认后的保存仍使用受检保存接口。

### 版本对比（增量接口）

`GET /api/projects/{project_id}/classification-results/{result_id}/revisions/compare?from_revision=N&to_revision=M` 只读比较同一成果的两个不可变快照，沿用会话及项目归属。非负安全整数参数缺失或无效返回 422；成果或修订不存在返回 404。结果给出两端修订号、作者、时间、图斑数，以及按 `feature_id` 的新增、删除、地类变化和实际几何变化、前后球面面积及定位范围。几何相等以 GEOS 拓扑相等判断，而不是比较序列化顺序；同一图斑可同时发生地类和几何变化。不存在变化时返回空数组。历史快照缺失稳定编号、编号重复或几何无效时返回明确失败，不推测图斑身份、不返回不完整结果。返回列表只包含必要差异和定位信息，不包含完整几何。成功、空、参数错误、历史快照异常四态见 `docs/vector-result-compare-fixtures.json`。

### 安全回滚（增量接口）

`POST .../revisions/rollback-preview` 接受 `base_revision_no`、`target_revision_no`，只读核查当前基准、目标数据库快照及受控存储中的历史快照内容一致性，返回版本差异、拓扑变化和绑定项目、成果、基准及目标快照的指纹。目标不存在、历史文件缺失或内容不一致、编号不唯一、几何/ROI/容量无效、检查超预算时明确失败；不得以不完整预览代替成功。`POST .../revisions/rollback` 在同样字段之外要求 `confirm: true` 和与预览一致的 `fingerprint`，由服务端重新读取及校验，不接收客户端提供的历史几何或可信编号；指纹不是鉴权凭据。回滚只可恢复该成果目标快照自身的合法历史编号，并在条件更新 CAS 成功后创建新修订，记录来源版本和操作者；不覆盖目标、其他历史修订或自动成果。失败不留下数据库引用的半成品，并沿用现有统计、缓存、矩阵重建和导出机制。目标为空时预览清楚展示影响，显式确认即确认清空。成功、空目标、参数错误、快照异常、并发冲突和指纹过期样本见 `docs/vector-result-rollback-fixtures.json`。

人工保存及回滚审计的 `details_json.diff` 由服务端基准与实际新快照计算，记录每个变化图斑的编号、增删、改类与几何变化及前后地类，不重复保存几何。为兼容既有 TEXT 列，审计详情不超过 48000 字节，超出时 `omitted` 记录省略数、`counts` 保留完整计数，可通过不可变快照对比重建其余明细。历史编号等异常导致无法比较时明确标记 `complete: false` 并记录原因；既有普通保存契约不因此静默改写或拒绝历史数据。只有成功提交的修订才有审计行；回滚审计以回滚前的当前版本为基准，反映实际恢复的内容，另有 `target_revision_no` 指明来源版本。

回滚的并发与校验口径（2026-12-05 接手复核后写明）：

- 回滚与普通保存共用同一条提交路径和同一把成果行上的条件更新。预览与提交之间成果已有新版本时返回 409；版本号没变但当前内容与预览时不一致时返回 422 `ROLLBACK_CONFIRMATION_STALE`（与指纹过期同一个错误码），不报成「已有新版本」。普通保存只按版本号做条件更新：它的校验基准是不可变的修订快照，与当前行的内容无关。
- 目标版本就是当前版本时返回 422（`target_revision_no`），不生成内容相同的空转修订；样本 `same_revision`。
- 回滚同样执行权限、归属、几何、ROI 与容量校验；容量上限约束的是相对当前基准的增长，恢复到比当前版本更大的历史快照而超过上限时返回 422，不静默截断。
- 回滚产生的修订行 `source` 为 `rollback`（`auto` / `manual` 之外的新取值），来源版本记在审计里；修订内的要素级 `source` 仍一律是 `manual`。被恢复的历史编号属于它原来的那个图斑，不是把编号分配给新图斑。
- 提交失败后的文件清理在成果行写锁内对账：写者从条件更新起直到提交或回滚都持有同一把行锁，清理者拿不到锁时不能判定文件为孤儿；拿到锁后以加锁读取核对修订行，修订已存在则保留快照与统计 sidecar。进程被杀在「统计文件已写、数据库未提交」之间时会留下不被任何修订引用的孤儿文件，由下一次保存同一修订号时原子覆盖；不会出现数据库引用而快照缺失。

### 2.1 坐标系与 GeoJSON

- 所有 API 中返回的几何和所有 v1 GeoJSON 导出均为 EPSG:4326，坐标顺序为 GeoJSON 的二维 `[longitude, latitude]`。每个 position 必须恰有两个数值元素；拒绝第三维、更多维度、非数组 position 与非有限数值。
- 中间及可复核的 label GeoTIFF 不强制重投影到 EPSG:4326；它必须保留原裁剪 TIFF 的 CRS 与空间范围。
- 分类面只接受并返回 `Polygon` 或 `MultiPolygon`。自动面在写入 GeoJSON 前重投影到 EPSG:4326，并裁切到对应矿山 ROI。

### 2.2 固定类别表

以下类别代码、英文名称、中文名称和 RGB 调色板来自现有 `mmseg_segmentation.py` 的 `CLASS_NAMES` 与 `PALETTE`，在 v1 中不得变化。

| class_code | class_name | 中文名称 | RGB |
| --- | --- | --- | --- |
| 0 | grassland | 草地 | `[0, 255, 0]` |
| 1 | forest | 林地 | `[0, 128, 0]` |
| 2 | building | 建筑 | `[255, 0, 0]` |
| 3 | road | 道路 | `[255, 255, 0]` |
| 4 | bareground | 裸地 | `[255, 0, 255]` |
| 5 | water | 水体 | `[0, 191, 255]` |

`255` 是唯一的标签栅格 NoData 值，不是可保存的 `class_code`，也不生成 GeoJSON 要素。

### 2.3 label GeoTIFF 规则

- 输出必须为单波段 `uint8` GeoTIFF；有效像元只能为 `0`–`5`，NoData 必须为 `255`。
- 输出 CRS 必须等于对应裁剪 TIFF 的 CRS，输出空间范围必须等于该裁剪 TIFF 的范围。
- 标签尺寸可能与裁剪 TIFF 尺寸不同。标签 transform 必须按尺寸比例重算，等价于：

  ```python
  label_transform = crop_transform * Affine.scale(
      crop_width / label_width,
      crop_height / label_height,
  )
  ```

  不得将裁剪 TIFF 的 transform 直接复用到已缩放的标签数组。
- ROI 外的标签像元必须写为 `255`。没有可验证的裁剪 TIFF CRS 或 transform 的单独 mask 不得发布 label GeoTIFF、自动 GeoJSON 或 Revision 0。

### 2.4 自动矢量化规则

- 自动矢量化只处理 `0`–`5`，跳过 `255`。
- 对每个类别，必须按 Rasterio 的 **4 邻域**连通规则识别 label 像元分量；对角接触不构成同一分量。
- 自动成果中小于 **16 个有效 label 像元** 的 4 邻域连通碎斑必须丢弃。该阈值按标签栅格像元数计算，不可替换为 EPSG:4326 的度面积；恰好 16 像元的碎斑保留。
- 每个保留分量必须单独矢量化，面再按矿山 ROI 裁切、清理空几何并重投影到 EPSG:4326；几何可为 `Polygon` 或 `MultiPolygon`。
- 自动 `feature_id` 必须可复现：同一 `result_id` 下，先按 `class_code` 分组，再将该类别的 4 邻域分量按其最小 `(row, column)` 的 row-major 顺序排序，并从 1 开始编号，格式固定为 `auto-{result_id}-{class_code}-{ordinal:04d}`。例如结果 `101` 的第一个草地分量是 `auto-101-0-0001`。实现不得依赖数据库自增 ID、文件名或不稳定的几何文本顺序。
- 此 16 像元规则仅约束自动矢量化，不能在人工保存时静默删除合法人工几何。

## 3. GeoJSON 要素与成果状态

每个返回或导出的分类要素必须具有以下服务器权威属性：

| 属性 | 规则 |
| --- | --- |
| `feature_id` | 要素的稳定标识。自动要素遵循 2.4 的固定 ID；人工新画要素由服务器分配，不能由客户端借此访问其他成果。正式人工 ID 在同一 `result_id` 的全部历史和当前修订中全局唯一且永不复用。 |
| `class_code` | 仅允许整数 `0`–`5`。 |
| `class_name` | 由 `class_code` 按固定类别表确定，客户端不可以不一致的名称覆盖。 |
| `source` | 仅为 `auto` 或 `manual`。 |
| `result_id` | 必须等于当前成果的 `{result_id}`，由服务器写入。 |
| `revision_no` | 必须等于承载该要素快照的版本号，由服务器写入。 |

保存请求中的每个 Feature 只允许提交 `geometry`、`properties.class_code` 和可选的 `properties.feature_id`；GeoJSON 的结构性 `type` 字段是协议字段，不属于业务属性。额外业务属性不被接受。服务端必须覆盖 `class_name`、`source`、`result_id` 与 `revision_no`，不采信客户端传入的同名值。

读取接口返回的 FeatureCollection 含完整的服务器权威属性，**不能原样提交**到保存接口。GeoView 必须在保存前投影为受限编辑 payload：每个 Feature 仅保留 `type`、`geometry` 和 `properties` 中的 `class_code`、可选 `feature_id`；必须剥离 `class_name`、`source`、`result_id`、`revision_no` 及其他业务属性。此投影是客户端适配契约，服务端仍必须再次拒绝未剥离的额外属性，不能因前端实现而降低校验。

客户端传入的 `feature_id` 若是当前 `base_revision_no` 中、且属于当前 `{result_id}` 的既有 ID，表示更新该既有要素；任何其他既有样式 ID 都必须拒绝。新画要素可以省略 `feature_id`，或传临时 `client-` 前缀 ID；这两种情形均由服务端生成并返回正式 ID，临时 ID 不得持久化。一个请求内所有非空 `feature_id`（既有、临时和任何其他形式）必须统一唯一；既有 ID 只能更新其在该基准修订、同一成果中的逻辑要素。Revision 0 的全部要素必须为 `source=auto`；任何已保存的 Revision `>=1` 中的全部要素都必须为 `source=manual`，包括从自动基线带入但未改动的要素。

`vector_status` 的公开终态仅为下列三种，字段是否可读必须严格服从此状态矩阵：

| vector_status | 自动基线 | 当前成果与版本 | `vector_error` 与保存行为 |
| --- | --- | --- | --- |
| `ready` | `auto_feature_collection` 为非空 FeatureCollection。 | `current_feature_collection` 为当前 FeatureCollection，`current_revision_no >= 0`；人工删除后当前集合可以为空。 | `vector_error=null`；允许按本契约保存。 |
| `ready_empty` | `auto_feature_collection` 为空 FeatureCollection。 | 初始 `current_feature_collection` 为空、`current_revision_no=0`；之后人工保存可以使当前集合非空，版本仍满足 `>=0`。 | `vector_error=null`；允许按本契约保存。 |
| `vector_failed` | `auto_feature_collection=null`。 | `current_feature_collection=null`，`current_revision_no=null`，不得创建 Revision 0。 | 保留成果与可读分类历史错误，但 `vector_error` 只能是脱敏错误代码或面向用户的简短说明，禁止绝对路径、stack、模型名、权重名或存储目录。保存一律返回 HTTP `409`，`data.details.error="vector_failed"`，且 `data.details` 至少含 `vector_status: "vector_failed"`、`save_allowed: false` 和脱敏原因。 |

因此，读取接口对 `ready` 与 `ready_empty` 返回两个 FeatureCollection；对 `vector_failed` 返回上述三个 `null` 字段而不是伪造空集合。既有 PNG 推理成果仍保持其原有成功语义。

**有效成果与 `effective` 提示字段（2026-11-24）**：同一 `{project_id, mine_fid, year}` 可以有多条成果（每个推理任务一条）。概览、台账、变化矩阵与溯源只认其中的**有效成果**——规则全系统唯一（`classification_stats.select_effective_result_refs`）：同年取 `result_id` 最大者，`vector_failed` 的成果在同一年存在非失败兄弟时让位。编辑一条已被取代的成果，修订只留在它自己的版本记录里，不会体现在上述任何视图中。因此成果详情与项目成果清单都返回只读布尔字段 `effective`（`vector_failed` 恒为 `false`），供 Miner 编辑入口与 GeoView 编辑器提示；该字段不改变可保存性——契约仍允许保存任意 `ready` / `ready_empty` 成果。

v1 不定义面向客户端的处理中状态；若后续需要暴露处理中状态，必须先更新本契约并完成消费者评审。

## 4. 成果、修订与审计模型

存储形式可以是数据库字段或受控文件路径，但下列逻辑模型和不可变关系必须成立。

| 模型 | 必须关联/记录 | 不可违反的规则 |
| --- | --- | --- |
| `ClassificationResult` | `project_id`、`mine_fid`、`year`、`inference_job_id`、模型标识、label GeoTIFF、`auto.geojson`、当前版本、`vector_status`、`vector_error`。 | 每个 `(project_id, mine_fid, year, inference_job_id)` 组合只对应一条成果；前端不得只用 `mine_fid` 或 `year` 识别成果。`vector_failed` 时 label、自动基线和当前版本可以为空，但错误状态和脱敏错误必须保留。 |
| `ClassificationRevision` | 所属 `result_id`、`revision_no`、来源、创建人、创建时间、要素数和 GeoJSON 快照位置。 | 仅在 `ready` 或 `ready_empty` 时创建不可编辑的 Revision 0：其快照与自动基线一致且全部要素为 `auto`。每次人工保存创建 Revision `>=1`，快照中的全部要素为 `manual`，不能覆盖 `auto.geojson`。`vector_failed` 不得创建修订。 |
| `ClassificationEditAudit` | 保存人、保存时间、基准版本、生成版本、操作摘要、请求来源。 | 保存人必须来自服务器会话，不能采信请求体中的用户身份。 |

用户删除要素时，只能在新的 `ClassificationRevision` 中反映删除；不得物理抹除历史修订或审计记录。读取编辑器时，`ready` 与 `ready_empty` 的后端返回当前完整 `FeatureCollection`；前端不得把本地任意 GeoJSON 当作另一个成果直接保存。`vector_failed` 不返回当前集合且不得进入保存流程。

## 5. 当前会话与项目归属边界

- 当前仓库只有 `admin_user_id` 登录态，尚无项目成员、角色或多用户项目权限模型。v1 沿用这一现状：已登录管理员可在系统内操作项目；本文不把它描述成成员隔离或只读/编辑角色控制。
- 服务器从已验证会话取得操作者，不接受请求体中的 `actor`、用户 ID、服务器文件路径或任意 URL 作为授权依据。
- 读取、保存、导出时必须验证 `{result_id}` 的 `project_id` 等于 URL 中的 `{project_id}`；读取瓦片时必须验证 `{resource_id}` 属于该 URL 项目。任一不匹配都不得返回该成果、修订、GeoJSON 或瓦片内容，从而避免借跨项目 ID 读取对象。
- 未认证请求和项目归属不匹配的具体 HTTP 状态/既有响应格式沿用项目当前鉴权约定；新增接口不得通过不同错误细节泄露另一项目对象是否存在。

## 6. v1 HTTP 路由

下表定义 v1 路由；当前目标工作树的后端入口位于 `backend/applications/api/project.py`，GeoView 消费者位于 `frontend/src/api/classificationResults.js`。其他分支和部署环境的状态需另外核对。

| 方法和路径 | 用途 | v1 约束 |
| --- | --- | --- |
| `GET /api/projects/{project_id}/classification-results` | Miner 图斑编辑的成果清单（轻量摘要，同年多成果全列出）。 | 每条含 `result_id`、`mine_fid`、`year`、`vector_status`、`feature_count`、`current_revision_no`、`created_at` 与只读提示字段 `effective`；不返回任何矢量几何。 |
| `GET /api/projects/{project_id}/classification-results/{result_id}` | 编辑器首屏读取。 | 返回成果元数据、固定类别表、状态矩阵允许的自动/当前 FeatureCollection、`current_revision_no`、项目地图 manifest、`vector_status`、`vector_error`，以及只读提示字段 `roi_geometry` 与 `effective`。 |
| `GET /api/projects/{project_id}/classification-results/{result_id}/revisions` | 读取修订摘要。 | 只返回版本列表与作者/时间摘要，不返回历史版本回滚能力。 |
| `POST /api/projects/{project_id}/classification-results/{result_id}/revisions` | 保存编辑成果。 | 只使用绑定 URL 成果的受限 FeatureCollection 与 `base_revision_no`；通过后创建一个新修订和审计记录。它不是通用 GeoJSON 文件导入、外部 URL 导入或服务器路径导入接口。 |
| `POST /api/projects/{project_id}/classification-results/{result_id}/export` | 下载当前成果。 | 服务端根据当前版本生成 GeoJSON；不得接受或导出客户端上传的 `features`。 |
| `POST /api/projects/{project_id}/classification-results/{result_id}/geometry/validate` | 编辑完成后校验改动的面。 | 只读。请求体 `{ "geometries": [GeoJSON Polygon / MultiPolygon, ...] }`（1–2000 个）；逐个给出与保存完全相同的结论。 |
| `POST /api/projects/{project_id}/classification-results/{result_id}/geometry/simplify` | 消除锯齿。 | 只读。请求体同上，可选 `tolerance`（显式起始容差，度；不传或传 `null` 时按这条成果的 label 像元与每个图斑自己的面积自适应，2026-11-25 起）；只返回通过了保存同款校验**和精度门槛**的几何。 |
| `POST /api/projects/{project_id}/classification-results/{result_id}/geometry/union` | 合并面。 | 只读。请求体 `{ "geometries": [...] }`（2–50 个）；合并结果不被保存规则接受时 `422`。 |
| `GET /api/projects/{project_id}/map-resources/{resource_id}/tiles/{z}/{x}/{y}.png` | GeoView 受控读取底图瓦片。 | 必须验证会话和资源归属；编辑器只能消费地图 manifest 中提供的 `api_tile_url`。 |
| 既有分类历史接口的扩展 | 分类历史卡片跳转。 | 项目关联记录只增补 `result_id`、`vector_status`、`vector_error`；没有矢量成果的旧记录保持可读且这些字段为空。 |

### 6.1 最小 JSON 数据形状

读取成果的 `data` 至少包含下列成员；下例仅表示 `ready_empty`，不是对所有状态都存在两个 FeatureCollection 的承诺。`map_manifest` 的其他字段仍由既有项目地图契约定义。

```json
{
  "result_id": 102,
  "project_id": 1,
  "mine_fid": 1001,
  "year": 2026,
  "inference_job_id": "…",
  "vector_status": "ready_empty",
  "vector_error": null,
  "classes": [
    {"class_code": 0, "class_name": "grassland", "class_name_zh": "草地", "rgb": [0, 255, 0]},
    {"class_code": 1, "class_name": "forest", "class_name_zh": "林地", "rgb": [0, 128, 0]},
    {"class_code": 2, "class_name": "building", "class_name_zh": "建筑", "rgb": [255, 0, 0]},
    {"class_code": 3, "class_name": "road", "class_name_zh": "道路", "rgb": [255, 255, 0]},
    {"class_code": 4, "class_name": "bareground", "class_name_zh": "裸地", "rgb": [255, 0, 255]},
    {"class_code": 5, "class_name": "water", "class_name_zh": "水体", "rgb": [0, 191, 255]}
  ],
  "auto_feature_collection": {"type": "FeatureCollection", "features": []},
  "current_feature_collection": {"type": "FeatureCollection", "features": []},
  "current_revision_no": 0,
  "map_manifest": {
    "api_tile_url": "/api/projects/1/map-resources/12/tiles/{z}/{x}/{y}.png"
  }
}
```

`map_manifest.api_tile_url` 的唯一 v1 形状是 `/api/projects/{project_id}/map-resources/{resource_id}/tiles/{z}/{x}/{y}.png`；其中 `{z}`、`{x}`、`{y}` 是地图客户端替换的瓦片占位符。无可用底图时该字段必须为 `null`，而不是服务器磁盘路径、公开对象存储 URL 或空字符串。GeoView 必须将该相对路径按已认证后端 `BASEURL` 解析，而不是按静态页面所在端口解析；MapLibre 的瓦片请求必须携带现有会话凭据（`credentials: include`）。部署若改为 `/api` 同源反代，也必须保持这一鉴权语义。现有 Miner `/tiles/projects/...` 的旧 `tile_url` 没有本 v1 所要求的会话校验，GeoView 不得将其当作受控瓦片源，也不在本轮改造该旧路由。`vector_failed` 的读取响应必须将 `auto_feature_collection`、`current_feature_collection` 与 `current_revision_no` 都返回为 `null`，并遵守第 3 节的脱敏错误规则。

修订摘要的 `data` 至少包含 `result_id`、`current_revision_no` 和 `revisions`。每个摘要包含 `revision_no`、`source`、作者摘要、`created_at` 和 `feature_count`，不包含回滚入口。

保存请求的 JSON body 恰有以下业务输入：

```json
{
  "base_revision_no": 0,
  "feature_collection": {
    "type": "FeatureCollection",
    "features": [
      {
        "type": "Feature",
        "properties": {
          "feature_id": "auto-101-0-0001",
          "class_code": 0
        },
        "geometry": {"type": "Polygon", "coordinates": []}
      }
    ]
  }
}
```

当基准修订含有图斑而提交集合为空时，调用方须先确认清空操作，再提交布尔字段 `confirm_empty: true`。缺少确认或字段类型错误返回 HTTP 422，当前版本和历史均保持原值。其他保存可省略该字段。

示例中的 `coordinates` 仅省略具体合法环以突出字段白名单；实际保存必须满足第 7 节的几何校验。`base_revision_no` 必须是非负安全整数。一个请求内所有非空 `feature_id` 必须统一唯一；既有 ID 仅可指向同一 `{result_id}` 的 `base_revision_no` 中既有逻辑要素，正式人工 ID 由服务端生成、在该成果所有历史和当前修订中唯一且永不复用；临时 `client-` ID 只用于本次请求且不得持久化。服务端不得自动修补自交、未闭合环、ROI 外或其他无效几何，而是全量拒绝。该 body 只能代表 URL 已绑定的单一 `{result_id}`；不得上传通用 GeoJSON 文件、`multipart/form-data` 文件、外部 URL、对象存储 URL 或服务器路径。保存成功的 `data` 至少返回 `result_id`、新 `revision_no`、新的 `current_revision_no` 和服务器规范化后的当前 `feature_collection`。导出请求没有 `features` 业务输入，返回的下载内容只能是服务器当前修订生成的 GeoJSON。

### 6.2 编辑期几何接口（2026-11-24；简化容差 2026-11-25 改为自适应）

三个 `geometry/*` 接口都**只读**：不写库、不写文件、不产生修订。入参里的每个几何必须恰为 `{ "type", "coordinates" }`（多一个键即 `422`）；请求体不超过 10 MiB，请求内坐标位置总数不超过 200,000。成果不属于该项目返回 `404`，未登录 `401`。

请求体上限对保存接口和三个几何接口是同一条规则：超过 10 MiB 的请求体在**读进内存之前**就被拒绝（`422`，`field` 为 `body`）。全局的 `MAX_CONTENT_LENGTH` 是 GB 级（给影像上传用的），不替这几个只收 JSON 的接口设防。

`validate` 响应的 `data`：

```json
{
  "items": [
    { "ok": true },
    { "ok": false, "code": "OUTSIDE_ROI", "field": "geometry", "reason": "几何必须完全位于成果 ROI 内",
      "outside_area_m2": 27.423, "outside_distance_m": 5.4011 }
  ]
}
```

`items` 与入参同序；`code` 为 `INVALID_GEOMETRY` 或 `OUTSIDE_ROI`。面积与距离只用于提示量级（度按 111,320 米/度近似换算，最远距离取伸出部分不超过 200 个顶点的近似值），不参与判定。

`simplify` 响应的 `data`：

```json
{
  "mode": "adaptive",
  "tolerance": null,
  "pixel_size_m": 0.2376,
  "items": [
    { "outcome": "changed", "geometry": { "type": "Polygon", "coordinates": [] },
      "tolerance": 0.00000214, "area_change": 0.0031, "shape_change": 0.018 },
    { "outcome": "unchanged" },
    { "outcome": "rejected", "reason": { "ok": false, "code": "OUTSIDE_ROI", "field": "geometry", "reason": "…", "outside_area_m2": 0.0, "outside_distance_m": 0.0 } },
    { "outcome": "rejected", "reason": { "ok": false, "code": "SHAPE_DRIFT", "field": "geometry", "reason": "简化后的面积或形态变化会超过精度上限", "outside_area_m2": 0.0, "outside_distance_m": 0.0 } }
  ]
}
```

- `mode` 为 `adaptive`（自适应容差，此时 `tolerance` 为 `null`）或 `explicit`（调用方显式给了 `tolerance`，原样回显）。
  `pixel_size_m` 是这条成果 label 像元的真米尺寸（两个方向取较大者）；label 读不到时为 `null`，此时按保守的固定值 0.1 米。
- `changed` 一定带 `geometry`，且一定通过 `evaluate` 并满足下面的精度门槛；`tolerance` 是这一个面实际使用的容差（度），
  `area_change` 是带符号的面积相对变化，`shape_change` 是各部件「对称差面积 ÷ 该部件面积」的最大值。
- `unchanged` 只表示**起始容差下就没有可去的顶点**。`rejected` 表示候选结果都没被接受，**调用方必须保持原几何不变**。
  `reason` 的 `code`：`OUTSIDE_ROI` / `INVALID_GEOMETRY` 与 `validate` 的结论同构；`SHAPE_DRIFT` 表示候选合法但面积或形态变化超限。
  几何正确性优先于简化成功率。
- **自适应容差**（每个图斑各自计算，以米计）：起始容差 = min(1 个 label 像元， 0.05 × √最小部件的面积， 1 米)。
  候选结果必须逐部件满足：面积相对变化 ≤ 3%，对称差占该部件面积 ≤ 5%，部件数与孔数不变。
  不满足就把容差减半重试（共 4 级），仍不满足就保持原样。调用方显式给 `tolerance` 时只替换起始容差，精度门槛照样生效。
  也就是说：**这个接口在任何容差下都不会返回面积变化超过 3%、或被移动的面积超过 5% 的结果**。
  此前的固定容差 1e-5 度（约 1.1 米）已废除——它相对图斑过粗，被简化的图斑面积变化中位 13%。
  选型与数值依据见 [自适应容差对照实验](geometry-engine-adaptive-tolerance-20261125.md)。
- 接口不保证幂等：对同一个面连续调用，每次都以上一次的结果为基准重新判定。实测第 2 次只有约 5% 的面还会变化，
  相对原始几何的累计偏差不超过门槛的两倍。编辑器对「已是简化结果、之后没被修改」的面不重复提交。
- 算法是 Shapely 原生拓扑保持简化（GEOS 3.10.3）。不做任何自定义几何处理：不裁剪、不吸附、不改动未提交的图斑。
- 已知限制：GEOS 3.10.3 的拓扑保持简化对约 0.02%–0.03% 的退化输入不确定——同一输入可能得到两个不同的合法结果，或一次 `changed` 一次 `rejected`。两种结果都合法。见 [对照实验 §7](geometry-engine-simplify-ablation.md)。
  贴矿山边界的大图斑多数无法简化（原生简化会越出边界，被拒后保持原样）；一个 `MultiPolygon` 的各部件共用一个容差，
  按最小部件封顶，所以带细小部件的 `MultiPolygon` 基本不简化。

`union` 响应的 `data` 为 `{ "geometry": { … } }`（`Polygon` 或 `MultiPolygon`）。合并结果不被保存规则接受时 `422`，`data.details` 为 `{ code, field, reason, outside_area_m2, outside_distance_m }`，与 `validate` 的不合法项同构。

**合法性判定里只有一个容差，简化容差是另一回事，不能互相顶替：**

| 名称 | 值 | 含义 |
| --- | --- | --- |
| 坐标精度 | 1e-10 度 | 自动矢量化写坐标时的舍入单位。不是容差 |
| 数值容差 | 1e-9 度（约 0.1 毫米） | 合法性判定里唯一允许的容差，只吸收坐标舍入与投影换算误差 |
| 简化容差 | 自适应，以米计：不超过 1 个 label 像元、图斑特征尺寸的 5%、1 米 | 用户可见的简化力度。由像元与图斑面积推出，经 PROJ 把米换成度；与合法性判定无关 |

像元分辨率属于每条成果自己的 label 栅格，不参与合法性判定。前端只负责渲染、交互与撤销重做，
**不得自行实现空间关系、相交、拓扑或有效性判断**；编辑器在每次编辑操作完成后把改动的面送 `validate`，
在保存前就给出与保存相同的结论。

测试：`backend/test_classification_geometry_api.py`（成功 / `404` / `401` / `422` / 合并失败 / 只读性 / 与保存理由逐字一致 /
自适应容差的像元来源与回退 / 显式容差）、`backend/test_classification_body_limit.py`（请求体上限：声明超限的不读、
未声明的读到上限即停）、`backend/test_geometry_engine.py`（不变量与属性测试，「引擎只封装 GEOS」源码守卫，
参数与对照实验所用的数值钉在一起）。

### 6.3 质量复核与编辑器的复核线索（只读；2026-12-04 补记）

`GET /api/projects/<project_id>/classification-results/<result_id>/quality-review?small_area_threshold_m2=<1 ~ 1000000>`
按当前版本（`current` 从未落库或成果 `vector_failed` 时回退 `auto`）统计地类构成，并列出面积小于阈值的细碎图斑线索，
按面积升序最多 200 条。非法阈值返回 `400`。响应里与定位有关的字段：

| 字段 | 含义 | 约束 |
| --- | --- | --- |
| `vector_source` | 线索依据的集合：`current` / `auto` / `none` | 只有 `current` 的线索对应一个已保存版本 |
| `revision_no` | 线索依据的修订号 | 消费方必须同时看 `vector_source`；`auto` 的线索没有版本约束力 |
| `suspects[].feature_id` | 图斑的稳定身份，供编辑器在画布上定位 | 数据里没有 `feature_id` 时为 `null`，消费方不得改用 `feature_index` 代替 |
| `suspects[].feature_index` | 在本次响应集合里的 0 起下标 | 只对本次响应有效，保存一版之后即漂移，不得持久化或跨请求使用 |

图斑面积（`area_m2`、`total_area_m2`、`class_stats[].area_m2`）只按几何计算，与概览、sidecar、趋势共用同一个球面面积函数；不读取要素上的 `area` / `TBTYMJ_1` / `TBTYMJ` 类属性（2026-12-05 订正：此前照搬了项目地图里矿山边界要素的属性取值链，分类图斑的写入路径不产生这些属性，历史非标准快照若带有会让复核与自己的几何、与正式统计对不上）。

编辑器入口是可选的兼容参数，缺省时行为与不带参数完全一致：`review=1` 进入复核线索导航，`review_revision` 是 Miner
跳转时看到的修订号，`review_threshold` 是当时的阈值（m²），`review_focus` 是优先定位的 `feature_id`。编辑器加载成果后重新
请求复核接口，`revision_no` 与画布的当前版本一致才启用线索导航，否则只普通打开并提示；线索导航只用 `feature_id`，按画布
现状跳过已删除或面积已不小于阈值的图斑，保存成功后按新版本重新请求。复核进度不落库，也不写入浏览器存储。
若入口修订号与打开的成果不同，提示用户并重新筛查当前版本，不自动定位入口中的旧线索；目标不在本次线索列表时也不自动定位。

测试：`backend/test_quality_review.py`（统计 / 阈值 / 回退 / `feature_id` 与 `revision_no`）、
`frontend/test/editorReview.test.mjs`（参数解析、版本绑定、画布现状筛选与上下条）、`miner/test/qualityReviewEditorUrl.test.js`
（跳转链接只追加受控参数）。

## 7. 409 与 422 语义

| HTTP status | 何时使用 | `data.details` 的最小内容 | 禁止的行为 |
| --- | --- | --- | --- |
| `409 Conflict` | 保存时提交的 `base_revision_no` 不等于当前 `current_revision_no`。 | `base_revision_no` 与 `current_revision_no`。 | 不创建修订、不更新当前版本、不自动合并或自动覆盖。 |
| `409 Conflict` | 目标成果为 `vector_failed`。 | `data.details.error="vector_failed"`，以及 `vector_status="vector_failed"`、`save_allowed=false`、脱敏原因。 | 不创建 Revision 0/人工修订/审计记录，不把失败伪装为空成果。 |
| `422 Unprocessable Entity` | FeatureCollection 缺失/结构错误，`class_code` 不是 `0`–`5`，把 `255` 当作类别，几何或 ID 校验失败，或违反下述容量、空间范围约束。 | 每个失败项的字段/要素定位和可读原因；不得回显服务器路径、stack、模型或存储目录。 | 不部分保存、不创建审计记录、不更改当前版本。 |

保存前必须完整校验受限 FeatureCollection，且任一失败均为全量失败：

- FeatureCollection 与每个 Feature 的结构必须有效；每个几何必须是非空、有效的 `Polygon` 或 `MultiPolygon`。
- 每个 position 必须是恰有两个有限数值元素的数组 `[longitude, latitude]`；经纬度必须为 EPSG:4326 的经度 `[-180, 180]`、纬度 `[-90, 90]`，拒绝 Z 值及其他额外维度。每个几何必须完整位于该 `{result_id}` 对应的 ROI 内，判定表达式只有一条：
  `roi.covers(g) or roi.buffer(1e-9).covers(g)`（2026-11-24 订正：原文写的是「不允许 buffer、容差」，与实现不符——1e-9 度的数值容差自引入起就一直在）。
  1e-9 度（约 0.1 毫米）是**数值容差**，只吸收自动矢量化坐标舍入（精度 1e-10 度）与投影换算的误差；
  它远小于最细的影像像元（0.1 米 ≈ 1e-6 度），像元量级的真实越界仍被拒绝。保存、编辑期校验、简化、合并
  用的是同一个函数（`backend/applications/project_hub/geometry_engine.py::evaluate`），不存在第二套口径。
- 图斑**之间**没有任何约束：契约不要求图斑互不重叠，不要求覆盖矿山时没有缝隙，`MultiPolygon` 图斑与
  `MultiPolygon` 矿山边界都允许。这是既有规则，2026-11-24 只是把它写明；是否增加此类约束属于产品决定。
  实测（全部 3029 条成果、144,176 个图斑）：7 条成果的图斑之间存在真实重叠（合计约 1.96 万平方米，最大一处 1,887 平方米）；
  约 40% 的成果在矿山内有超过面积 1% 的没有图斑的部分。
- 每个既有 `feature_id` 必须属于提交的 `base_revision_no` 且属于当前 `{result_id}`；新要素只可省略 ID 或使用临时 `client-` 前缀 ID；一个请求内所有非空 ID 必须统一唯一。客户端不得提交或覆盖 `class_name`、`source`、`result_id`、`revision_no` 等服务器权威属性。
- 单次保存请求的 UTF-8 JSON body 不得超过 **10 MiB**（`10 × 1024 × 1024` bytes）；Feature 总数不得超过 **2,000**；每个 Feature 的全部环中坐标位置总数不得超过 **5,000**；整个 FeatureCollection 的坐标位置总数不得超过 **100,000**。坐标位置按请求中出现的每个 `[longitude, latitude]` 计数，包含闭合环重复的末端位置。
- 三个数量上限（2,000 / 5,000 / 100,000）约束的是相对基准修订的**增长**，不是**继承**（2026-11-24 订正）。请求超过上限时，只有当它不比 `base_revision_no` 快照更大才放行：Feature 总数不超过基准修订的要素数；既有 `feature_id`（属于基准修订）的要素坐标数不超过它在基准修订中的坐标数；整集合坐标总数不超过基准修订的总量。新要素（省略 ID 或 `client-` 前缀）、重新出现的既有 ID、以及既有要素变大，仍一律按上限拒绝。请求体 10 MiB 上限不适用本条。
  - 订正原因：自动矢量化按连通分量出要素，一个带几十个洞的大面可以有五六千个坐标，而发布路径不经过保存校验。生产 3,036 条 `ready` 成果中有 10 条（3 条是有效成果）的单要素坐标数在 5,020–6,422 之间，此前这些成果连原样保存都被 `422` 拒绝，与第 3 节状态矩阵里 `ready` 允许按本契约保存的承诺矛盾。现在成立的不变量是：**凡发布成功的 `ready` / `ready_empty` 成果，其当前集合只要不比基准修订更大，就一定能通过数量校验。**
  - 因此超限的既有面可以原样保存、改类、整体删除或简化（坐标变少），但不能再增加坐标；新画的要素仍受上限约束。

API 测试必须分别覆盖：超过 10 MiB、超过 2,000 个要素、单要素超过 5,000 个顶点、总顶点超过 100,000 的四个边界；每一例均断言 HTTP `422`、无部分保存、无新修订、无审计记录、当前版本不变。测试还必须覆盖 NaN/Infinity、超经纬度、非面/无效面、ROI 外面、跨成果或跨基准版本 `feature_id`，以及 `vector_failed` 的 `409` 响应；并覆盖数量上限的继承规则——基准修订里本就超限的要素原样保存、改类、变少均放行，变大与新画的超限要素被拒（`backend/test_classification_result_api.py`）。

GeoView 撤销回已保存的要素集合时，若要素身份、类别和完整坐标一致，界面回到已保存状态。集合的要素排列顺序不计作业务改动。几何内部坐标的顺序仍纳入比较，重做及保存期间产生的新修改按原修订规则保留。

## 8. v1 明确不做项

- 不修改既有 PNG 预览的命名、浏览路径、模型输出分辨率或既有推理成功语义。
- 不重新训练模型、不上传 PTH、不改变上述六类类别代码。
- 不将 Vue 改为 React，不新增 IMG 等输入格式，也不承诺新格式的模型精度。
- 不做浏览器端大底图上传、断点续传、单终端切片或在线大底图切片；本轮只复用已有项目瓦片。
- 不支持通用 GeoJSON 文件导入或任意 GeoJSON、服务器文件路径、URL 作为成果保存/导出来源；唯一例外是本契约第 6 节规定、已绑定 URL 成果的受限 JSON 编辑 payload。
- 不覆盖、不改写、不物理删除历史修订与审计记录；「安全回滚」只以新修订恢复历史内容。「自动合并」、多人实时 GIS 协作不在范围内。
- 不新增项目成员、只读/编辑角色、多用户权限隔离或基于成员的项目授权；这些需要独立的数据模型、迁移和安全评审，不能被本 v1 的 `admin_user_id` 会话现状替代。
- 不把成果编辑器放入 Miner；本轮由 GeoView 消费受鉴权成果与地图接口。
- 不新增 KML/Shapefile 批量导出、任意底图文件直链或公开瓦片访问契约；v1 仅保证服务端生成当前 GeoJSON 及受控 PNG 瓦片读取。
- 不把现有 Miner `/tiles/projects/...` 旧路由改造成受控瓦片接口；本轮 GeoView 仅使用新 `api_tile_url`，旧 `tile_url` 不构成安全或兼容承诺。
- 编辑器的「导出草稿 GeoJSON」（2026-11-24）是纯客户端行为，不是服务端契约：存在未保存修改时，把当前画布下载为 `classification-result-{result_id}-draft-v{revision_no}-unsaved.geojson`，不经过服务端、不落库，要素可能带 `client-` 临时 ID。任何入库、导出或统计流程不得以草稿文件为输入；服务端导出仍只针对已保存的当前版本。
- 保存返回 `422` 时，`details.feature_index`（提交 FeatureCollection 的 0 起下标）供编辑器在地图上选中并定位出错的要素；该下标只对当次提交有效。
- 编辑器的「本机草稿」是纯客户端行为，不是服务端契约：已完成的未保存修改连同基准版本号防抖 0.5 秒写入浏览器 IndexedDB（`geoview-edit-drafts`）；同一项目成果可保留多个编辑会话的草稿，兼容旧的「项目:成果」键。重新打开同一成果时，只有基准版本等于当前版本才可恢复，恢复后仍走正常的保存校验与乐观锁；旧版本草稿只可下载或明确丢弃。保存成功、放弃修改或撤销到已保存状态时清除当前编辑会话的草稿；恢复其他会话的草稿只复制到当前画布，来源可能仍被其他标签页使用，不自动删除；来源草稿须经确认后删除，因此重新进入时可能再次提示。未完成的绘制不计入可恢复草稿，离开时会提示。草稿不替代正式保存：浏览器关闭时异步写入不保证完成，换浏览器、清站点数据或无痕模式也不能依赖它恢复。

## 9. 任务 0 开发环境记录

这一节是可重复测试的记录要求，不是向客户端公开的新 API，也不把未在仓库中固定的运行时版本捏造成已锁定版本。每次生成或验证 fixture、实现本契约的测试报告都必须记录以下信息：

| 范围 | 当前可核查基线 | 测试/发布记录必须补充 |
| --- | --- | --- |
| Python/GIS | `backend/requirements.txt` 声明 `rasterio>=1.3.10,<2` 与 `shapely==1.8.5.post1`；Compose 为 MMSeg310 设置 GDAL/PROJ 数据目录。 | 实际 Python、Rasterio、GDAL、PROJ 版本及执行环境。 |
| Node/npm | `miner/package.json` 声明 Node `^20.19.0 || >=22.12.0`；GeoView 的 `frontend/package.json` 未声明 Node/npm engine。 | GeoView 与 Miner 分别实际使用的 Node、npm 版本和锁文件状态。 |
| Docker 镜像 | `image_bundle.env` 当前声明 `yunnan-runtime:current`、`yunnan-inference-worker:current` 与 MySQL `8.0.30-8.6` 镜像标签。 | 运行的镜像 tag 与不可变 digest；不得只记录 `current` 作为可复现依据。 |
| 模型与大数据挂载 | Compose 将后端源码只读挂载到 `/app/backend`，项目存储挂载到 `/project_storage`，离线地图输入挂载到 `/project_storage/incoming/dali`。 | 模型文件标识与 SHA-256、fixture/大数据的宿主挂载根、读写权限；不把权重、真实影像或生产路径写入客户端请求。 |

上述清单补齐后才可以声称某一次后端空间测试或离线验收可复现；它不要求把模型、镜像 tar 或数据瓦片纳入普通 Git 跟踪。
