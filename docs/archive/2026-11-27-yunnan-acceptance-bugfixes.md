# YunNan 第三轮验收缺陷修复实施计划

> **执行说明**　逐项勾选并保留回归证据。后续如由 Agent 实施，按 `executing-plans` 逐项推进，遵守仓库模块边界和项目负责人评审流程。

**目标**　修复 `eaadef9` 验收确认的 7 项问题，恢复配置快照后的推理可用性，使导出、生命周期和矢量编辑结果可核对。
**架构**　项目数据、存储和推理能力由 Flask Project Hub 维护。Miner 消费公开能力和错误信息，GeoView 保持矢量修订和本地历史职责，地图资源由原组件释放。
**技术栈**　Flask、SQLAlchemy、MySQL、Vue、Leaflet、MapboxDraw、Microsoft Edge 与 Playwright。

[原始 Bug 清单](../../../Production-Test-20261126/06_Bug清单.md) · [用例矩阵](../../../Production-Test-20261126/02_测试用例.csv) · [生产验收报告](../../../Production-Test-20261126/07_生产验收报告.md)

## 范围和顺序

| 顺序 | 编号和严重度 | 问题 | 复现范围 | 主模块和回归 |
| --- | --- | --- | --- | --- |
| 1 | BUG-004 · P1 | 导入本项目快照后，就绪影像从推理选项消失 | 同版隔离 | 项目快照，TC087 |
| 2 | BUG-006 · P2 | 撤销简化已还原图斑，仍提示未保存 | 同版隔离 | GeoView 编辑历史，TC068 |
| 3 | BUG-007 · P2 | 无目录空项目软删除后无法恢复 | 同版隔离 | 项目生命周期，TC016 |
| 4 | BUG-002 · P2 | 项目 CSV 漏掉关联全部矿山的影像 | 同版隔离 | 成果导出，TC081 |
| 5 | BUG-003 · P2 | 项目可以保存倒置的监测年份 | 同版隔离 | 项目表单及服务，TC014 |
| 6 | BUG-005 · P2 | 归档项目在智能解译仍可提交，到后端才被拒绝 | 同版隔离 | Miner 推理入口，TC043 |
| 7 | BUG-001 · P3 | 地图返回工作台时出现 Leaflet 未处理异常 | 生产及同版隔离 | Miner 地图，TC102、TC101 |

各项按主模块提交独立变更。BUG-004 和 BUG-003 都触及项目配置，快照导入的保护先落地，再联合验证年份规则兼容。TC064 的生产改类疑点在隔离按坐标逐面复核未复现，继续保留观察。隔离 GPU 容量限制和其余覆盖缺口仍列为验收缺项。

## 1. BUG-004 · 保护快照导入后的影像可用性

**定位**　`backend/applications/project_hub/snapshots.py` 的 `import_backup_manifest` 与 `restore_backup`，`backend/applications/api/project.py`，`miner/src/components/ProjectWorkspace.vue` 与 `projectWorkspace/ProjectArchivePanel.vue`。

- [ ] 在 `backend/test_project_management.py` 加入复现。创建已有可选 `incoming/` 影像的项目，下载配置清单，再向原项目导入。写入前后核对数据集 ID、相对键、资产状态、任务引用、活动和原文件 SHA-256。补两个编号相同、内容不同的跨环境清单样本。
- [ ] 服务端在删除旧绑定或更新项目之前校验导入计划。只在本地项目、快照记录和受控清单内容匹配时识别为本项目下载的清单，将用户引向已有的原位恢复入口。只凭上传文件内的 `project_id` 或 `backup_id` 不足以识别来源。
- [ ] 对跨环境迁移，沿用受控路径重定位，先计算文件可用性和引用变化。若新登记会使目标项目现有可用影像失去就绪状态，拒绝提交并回传可操作提示。没有现有资产受影响的元数据迁移保留现有能力，界面提前说明影像文件需单独准备。所有拒绝发生在写入之前。
- [ ] 把「恢复本项目配置」和「导入迁移清单」区分清楚。切项目、取消和请求尚未完成时不沿用旧项目上下文。界面只展示公开资产 ID 和必要提示。物理路径保留在服务端。
- [ ] 用 Edge 复跑 TC087 与 TC088。原位恢复后原影像仍可选，原文件和已有任务引用均可核对。准备齐全的迁移样本仍能成功，缺目标文件且会影响现有就绪数据时，资产、绑定和活动保持原状态。

## 2. BUG-006 · 用要素内容判断是否存在未保存修改

**定位**　`frontend/src/utils/classificationEditorHistory.mjs` 的 `isDirty` 与提交边界，`frontend/src/views/mainfun/ClassificationResultEditor.vue` 的撤销、重做及保存。

- [ ] 在 `frontend/test/classificationEditorHistory.test.mjs` 加回归。基线 A、B、C，简化替换 A，撤销恢复后的顺序为 B、C、A。只改变要素排列时应干净，改变一个节点或类别时仍为未保存。另加保存在途继续编辑，以及正式 feature ID 替换的组合。
- [ ] 将脏状态比较改为对照按要素身份排列的签名，包含稳定 ID、类别与完整坐标。保留原始历史快照供恢复画布，几何内部的坐标顺序仍参与比较。先收敛脏状态判定，保存竞态和历史边界仅在新增用例证明需要时一并修正。
- [ ] 用 Edge 复跑 TC068、TC065、TC066、TC072 和 TC073。撤销后版本号不变，保存按钮禁用，离开不弹未保存提示。重做后准确恢复修改，保存期间真正发生的新编辑仍留在草稿里。

## 3. BUG-007 · 补齐无目录项目的回收恢复

**定位**　`backend/applications/project_hub/service.py` 的 `delete_project`、`undelete_project`，现有项目删除活动和管理接口。

- [ ] 在 `backend/test_project_management.py` 覆盖三类删除记录：删除时本来无目录、目录被移入回收区、原有目录但回收文件缺失。加单删和批量删各一例，以及同一请求重试。
- [ ] 删除与活动记录同一事务落库，明确记录删前是否有目录、有目录时的回收目录名。恢复按同一项目最近有效的删除事件查找记录，不用相似目录名猜测新记录。
- [ ] 若可信历史活动表明删除时无目录，仅恢复数据库软删状态并记审计。已有目录按受控路径移回，失败时保持软删状态并回滚文件操作。旧活动如果明确记录 `trash_target: null`，核验为对应删除事件后兼容恢复。记录缺失或有目录却找不到时返回明确的人工排查信息。
- [ ] 用 Edge 执行删除并用现有受控恢复接口验证 TC016。空项目恢复后回到「已归档」。有快照项目的目录和快照摘要一致。缺目录案例不应变成半恢复状态。检查有效授权与其他项目无变化。

## 4. BUG-002 · 让 CSV 台账和来源清单一致

**定位**　`backend/applications/project_hub/exports.py` 的 `_write_csv`、`_export_source_assets`。

- [ ] 在 `backend/test_project_api.py` 加四种夹具：绑定矿山与全项目的数据集并存、只有全项目数据集、矿山无影像、历史数据集指向不在当前绑定清单的矿山。解析实际 CSV 和 manifest，逐条核对 `dataset_id`、用途、年份及来源资产。
- [ ] 保留列顺序、UTF-8 BOM 和无数据的既有格式。每项全项目数据集写一行，矿山编号和名称留空。历史失联绑定的数据集单列并保留其原矿山编号，名称找不到时留空。以实际写出数据集集合核对清单来源，避免漏记或重复摊到每座矿山。
- [ ] 用 Edge 复跑 TC081。2023 绑定矿山、2024 全部矿山的两条登记都只出现一次，下载文件独立解析及 SHA-256 与 manifest 一致。对已经交付的 CSV，按来源资产对比识别影响范围，经确认后生成新制品，保留旧制品供追溯。

## 5. BUG-003 · 在项目创建和更新统一验证年份区间

**定位**　`backend/applications/project_hub/service.py` 的 `create_project`、`update_project`，`miner/src/components/projectWorkspace/ProjectForm.vue`。

- [ ] 在 `backend/test_project_api.py` 增加创建逆序、PATCH 只改一端后倒置、相等年份、单边空值、全部空值及旧逆序记录只改备注的用例。用现有 API 通道验证失败后记录和活动不变化。
- [ ] 项目服务先得到生效的起止年份，再验证两端都有值时开始年≤结束年。PATCH 未提供的一端使用数据库原值。保留当前可空语义。旧逆序记录允许无关字段正常维护，修改任一年份时要求修正；提供只读筛查给负责人确认，业务年份不可自动交换。
- [ ] Miner 表单将提示显示在年份字段旁，同时保留服务端拒绝。复跑 TC014，并在工作台用年份筛选检查正区间、闭区间两端与单边年份的既有行为。快照允许恢复的历史年份组合另做兼容回归。

## 6. BUG-005 · 统一三个推理入口的项目能力

**定位**　`miner/src/components/SmartInterpretationView.vue`、`miner/src/projectWorkspace/projectWorkspaceApi.js`、`backend/applications/project_hub/inference_inputs.py`。

- [ ] 选中项目时按已有 `/overview` 取得 `capabilities.can_start_inference` 和原因，核对工作台、地图、智能解译三处。用有就绪影像的归档项目及未就绪的活动项目复现，覆盖切项目时旧响应迟到。
- [ ] 智能解译在能力未知或不允许时禁用入口并显示原因。切项目时清除旧弹窗和选项。提交前核对当前选中项目及其最新能力，沿用后端最后一道限制。归档用明确文案提示先恢复项目，缺资料只显示服务端明确给出的缺项。
- [ ] 复跑 TC043 和 TC048。归档项目三处无可提交动作，活动就绪项目三个入口至表单的项目及影像一致，取消时 Network 无入队请求。通过隔离任务入口验证一次有效请求至多创建一个任务。

## 7. BUG-001 · 清理地图卸载后的 Leaflet 回调

**定位**　`miner/src/components/MapContainer.vue` 的地图实例销毁、尺寸观察和定位；`miner/src/components/MapDashboard.vue` 的异步数据加载、尺寸监听与离开逻辑。

- [ ] 用发布构建复跑 TC102。分别记录平移后切页、缩放动画中切页、改变窗口尺寸后切项目。用源码映射完成三种异常的调用链定位。已确认 `classList` 与失效 `_mapPane` 有关，`_animatingZoom` 和 `_leaflet_pos` 分别确认。
- [ ] 让卸载先失效化异步回调，解除组件注册的尺寸观察、事件监听和待执行的定时任务。根据调用链在地图容器仍存在时停止相关动画并移除实例。保留页面正常平移、缩放和定位行为。
- [ ] 用 Edge 在同一台机器回归 TC102／TC101，连续执行至少 10 次地图与工作台切换，并覆盖缩放中的切页和窗口调整。目标为这三类 TypeError 均为零，瓦片、定位和筛选正常，后台无旧页面残留请求。长时间资源趋势继续单列。

## 执行与放行

- [ ] 对每项先在临时数据库与测试数据上复现，再提交最小代码改动。涉及事务、重复删除或快照导入状态变更的用例，在隔离 MySQL 再执行一遍。
- [ ] 在对应模块目录执行下表命令。验收归档内脚本中的 BUG 探测用于原版复现。修复后的浏览器回归按本计划反向断言，并复用隔离夹具、保存前后截图、制品解析和请求记录。
- [ ] 同一候选构建全部通过后，由项目负责人批准合并和发布。记录镜像 ID、回归结果和回滚版本。快照影响记录、旧年份记录和旧制品分别核对并经授权处理。
- [ ] 全功能放行另需独立 GPU 资源验证双年度真实推理至变化矩阵，并完成用例矩阵剩余重点链路。当前计划覆盖已确认的 7 项产品缺陷。

| 模块目录 | 回归命令 | 期望 |
| --- | --- | --- |
| `backend` | `python -B -m unittest test_project_management test_project_api test_project_data_downloads test_project_read_models -v` | 项目、快照、回收、导出回归全部通过 |
| `backend` | `python -B -m unittest test_inference_jobs test_inference_routing test_interpretation_api test_project_inference_results -v` | 归档及就绪入口规则、任务创建语义通过 |
| `frontend` | `node --test test/classificationEditorHistory.test.mjs test/classificationEditorLifecycle.test.mjs`，随后 `npm test`、`npm run build` | 历史、保存竞态和发布构建通过 |
| `miner` | `npm test`、`npm run build` | Miner 入口、快照与发布构建通过 |
