# 云南矿山生态修复智能监测平台 · 系统性升级整改报告

## 2026-12-23 复验与整改

分支 `feat/platform-upgrade-20261222`，本轮从 `5122b96` 到 `aa2193a` 共 11 个实现与测试提交。仅本地验证，未推送、合并或部署。下方 12 月 22 日记录保留当时结论，重叠问题以本节为准。

- **项目工作台**  项目列表独立滚动，保留筛选、标题及进度信息。归档项目由后端返回空的下一步动作，保留就绪状态与阻塞原因。补齐更换已激活底图入口，修复 KMZ 映射后立即确认的问题。
- **地图**  同一登录期间按项目恢复搜索、筛选、选中矿山与页签，退出或会话失效时清空。调整深色模式下的影像预览和缺图提示。
- **解译与复核**  优化文件队列、加载遮罩和复核表格的大面积数值显示。历史范围切换保留文件和年份，刷新失败时提示旧数据并隐藏删除操作。后端对异常历史 JSON 返回空明细。
- **重名上传**  单次上传冲突时在限制内读完请求体，避免转发连接提前断开。浏览器经 Express 转发至隔离 Flask，16 MiB 重名文件连续 3 次返回 409，原文件未覆盖。代价是冲突文件仍可能完整传输。

### 验证范围

Miner 和 GeoView 分别运行 `node --test`，291 和 277 项通过。`npm run build` 均成功，仍有包体积警告。隔离容器内运行 Python unittest，覆盖项目只读模型、光谱指数、鉴权、旧项目迁移和三项底图上传测试，56 项通过。共 624 项。

Chromium 使用模拟数据，工作台与解译页面覆盖 1366、1536、1920、2560 四档宽度及明暗主题。56 个项目验证长列表，地图用 2400 个矿山样本验证项目切换、前进后退和退出重登。复核弹窗在模拟工作台上单独挂载。底图更换与 KMZ 确认为组件验证，未执行真实切片或生产规模压测。

[工作台长列表](upgrade-20261222/screenshots/1223-ui-1366light.png) · [质量复核弹窗](upgrade-20261222/screenshots/1223-ui-review.png) · [历史刷新失败](upgrade-20261222/screenshots/1223-after-stale.png) · [光谱指数深色模式](upgrade-20261222/screenshots/1223-polish-spectralindices-dark-1366.png) · [矿山地图](upgrade-20261222/screenshots/1223-final1366.png)

最后通过 `nvidia-smi` 和 `docker ps` 确认 RTX 5060 可见且现有推理容器运行中。未改推理运行时，未与生产任务共用 GPU 复跑模型，不能据此判定本版本真实推理通过。

## 2026-12-22 原始记录

- 日期：2026-12-22
- 分支：`feat/platform-upgrade-20261222`，自生产基线 `2ea1c74`（发布目录 `yunnan-releases/2ea1c74-20261206T002602Z`）创建，共 30 个提交；**未合入 main、未推送、未部署**
- 参考：江西平台 `D:\项目\JiangXi\JiangXi-Platform` @ `34798d8`（只读，未修改）
- 生产影响：无。生产运行的是发布目录里的 `2ea1c74`，本分支的改动不在任何生产容器里。本轮全部开发与验证在隔离环境完成（无网络容器、临时数据库、合成数据），没有读写生产库，没有重启或替换任何生产服务。

## 0. 结论摘要

1. 平台升级分三个批次完成，本报告把三者分开写：第一批统一设计 token 与解译分步条（Codex，3 个提交）；第二批补齐明暗主题、工作台与地图交互、光谱统计正确性（上一任执行者，16 个提交，断线后交接）；第三批修复光谱历史在多矿山项目上的写库失败并完成真实链路验收、截图与本报告（本轮，9 个代码提交）。明细见 §1.1、§10。
2. 本轮修复了一个会影响生产的缺陷：光谱指数按项目计算时，矿山数达到 26 座以上，历史记录就超过 `analysis.data` 的 2048 字符上限，在 MySQL 严格模式下写入失败。现改为只存有界摘要、逐矿明细按需读取，已在 SQLite 与 MySQL（生产同镜像）双引擎验证（§7）。
3. 真实浏览器全链路验收 7 组 50 项全部通过，补充核对 11 项全部通过（§6）；两端单元测试 276 + 287 项通过，两端构建通过；文档目录收录 175 张截图，任务点名的 14 类页面里上一版已覆盖 5 类，其余 9 类（状态类拆开计）共 11 组做到四尺寸 × 两主题（§5）。
4. **当前判断仍不适合直接签署甲方生产验收**：真实 GPU 推理链路本轮没有跑（隔离环境无 GPU 与模型），生产规模数据下的性能没有实测，后端全量回归没有跑完，另有一批不阻塞但影响体验的问题待处理（§9、§12）。

## 1. 需求追踪表

### 1.1 三个批次

| 批次 | 执行者 | 提交 | 范围 | 证据来源 |
| --- | --- | --- | --- | --- |
| 第一批 | Codex | `f743490` `1df36dd` `4375b11` | 两前端设计 token 统一、删除残留英文的 `Bottominfor`、解译工作流分步条、前端 dev 代理、首批复核 | 首版报告保留在提交里（`git show 4375b11:docs/YUNNAN_PLATFORM_UPGRADE_REPORT.md`）：GeoView 269 项、Miner 284 项单测通过，两端构建通过，生产库只读核对项目数 5 与界面一致；只在一台 dev 服务上看了 1920×1080，没有入库截图 |
| 第二批 | 上一任执行者（断线后交接） | `6c0f0f0` … `76107ea`，共 16 个 | 明暗主题与外观记忆、工作台按当前项目重组与面板按需加载、地图筛选定位与图例、KMZ 矿界预览导入、地图内切换项目与全屏、无瓦片时定位网格、光谱统计正确性与逐矿统计、光谱历史按项目隔离 | 交接说明（未随交接入库），本轮没有照单全收：其中可操作的行为全部在隔离环境用真实链路复测（§6），受控性能对照只转述、未复测（§8.1） |
| 第三批 | 本轮 ZCode | `0417be5` … `b586128`（8 个）、`dd99dbc`，另有 `bf9a430` 与本报告两个文档提交 | 光谱历史容量修复与端到端收口、回收站深色主题缺陷修复、真实链路验收、性能测量、截图、本报告 | 本报告 §5–§8；验收脚本与原始输出在仓库之外（§6.4） |

### 1.2 原始需求逐项对照

结论分四类：**已验证**＝已完成且验证通过；**缺验证**＝已实现但本轮缺少验证；**受阻**＝因客观条件受阻；**未完成**＝尚未完成。

| 需求 | 完成情况（批次 / 提交） | 验证证据 | 结论 |
| --- | --- | --- | --- |
| P0 光谱历史端到端：项目隔离、旧记录、空数据、非法 id、已删除项目、未登录、分页前筛选、竞态、分页超过 10 条、主题、零值与缺失 | 第三批：后端 `0417be5` `d4f38d5`，前端 `f4b5cd7` `ad45ade` `a730ee3` `75b995d` `4d78ee8` `b586128`；承接第二批 `76107ea` | 浏览器 15/15（§6.2）；容量修复在 MySQL 与 SQLite 上按 26 / 100 / 565 / 1000 座矿山验证（§7.1）；前后端共用契约样例的单测 | 已验证 |
| P1 真实链路：登录登出、权限、项目、矿界导入、上传与续传、切片、地图、解译、矢量编辑、隔离、归档、导出、快照 | 三个批次累计 | 浏览器 50/50 + 补充核对 11/11（§6.2、§6.3） | 已验证（下列未测项除外） |
| P1 解译的取消、重试、结果对比 | 现有功能，本分支未改 | 隔离环境无 GPU，任务停在 `queued`，无法走到可取消、可重试的状态 | 缺验证 |
| P1 CSV / SHP / XLSX / DXF 导出内容 | 现有功能，本分支未改 | 本轮只核对了 GEOJSON 内容与 `manifest.json` | 缺验证 |
| P1 生产规模性能 | — | 隔离环境是小数据集，只说明同环境下无慢点 | 缺验证（§8.4） |
| 真实 GPU 推理 | — | 隔离环境没有 GPU 与模型 | 受阻 |
| Phase 1 设计系统 | 第一批 `f743490` 统一两前端 token、系统字体栈、焦点环；第二批 `6c0f0f0` `7a45571` 明暗主题与外观记忆；第三批 `dd99dbc` 修回收站漏网 | 两端四尺寸两主题截图逐张查看；回收站修复前后复拍（§5） | 已验证；硬编码色存量替换 **未完成**（§9） |
| Phase 2 信息架构与导航 | 第一批清理重复导航；第二批 `7a45571` 主入口三项与「更多工具」折叠、登录入口统一，`c2686e2` 地图内切换项目并收起导航 | 六个工具视图截图；地图内切换项目与收起导航的真实链路检查 | 已验证 |
| Phase 3 项目工作台 | 第二批 `542c176` 当前项目与下一步优先、面板按需加载、恢复项目选择；`b97585f` `7a40e36` KMZ 预览导入；`dfc6451` 空项目不多发请求 | 项目生命周期 9/9；统计条 1/1；九个面板截图 | 已验证；两项体验遗留（§9 第 1、2 条） |
| Phase 4 地图工作台 | 第二批 `70494b0` 筛选定位与独立图例；`04fe76c` 全屏、底图来源与可见性；`c2686e2` 项目切换；`48e8944` 无瓦片时定位网格 | 切片地图导出 12/12；图例开关 2/2 加像素比对；工具条 8/8（§6.3） | 已验证；筛选条件切项目后重置为遗留（§9 第 4 条） |
| Phase 5 解译工作台 | 第一批 `f743490` 分步条；第二批 `8e16a74` 参数校验与小屏可见、`d91c374` 首屏不重复探测、`2d4341b` `03a050d` `a8a5109` 光谱统计；第三批光谱历史 | 地物分类页 4/4；光谱 15/15；1366×768 下执行入口可见的截图；后端相关 30 项单测 | 已验证；GPU 执行与取消重试见上 |
| Phase 6 矿山详情与可视化 | 第二批 `70494b0` 多期指标核查，`a8a5109` 零值与缺失分开显示 | 矿山详情、趋势弹窗、统计展开截图；统计条数字与库一致 | 已验证 |
| Phase 7 业务正确性 | 第一批核对波段映射与指数公式；第二批 `2d4341b` 排除无效像元并校验跨矿山、跨年份；第三批项目隔离与保存冲突 | 口径核对记录（首批报告 §4）；矢量编辑 5/5 含 409 冲突；跨项目隔离检查；编辑器导出与库内当前版本一致 | 已验证；一处统计口径变化需负责人知悉（§4.4） |
| Phase 8 性能与安全 | 第二批的性能改动；第三批的鉴权核对与性能测量 | 错误口令 401、未登录 401；PROJ 离线路径核查；构建体积、接口体积与页面加载实测（§8） | 已验证（隔离环境）；生产规模缺验证 |
| P2 四尺寸两主题截图并逐张查看 | 第三批 `bf9a430` 与本报告 | 175 张，清单见 §5 | 已验证 |
| P2 报告覆盖 12 项交付、区分批次、按提交回滚 | 第三批 | 本报告 | 已验证 |

## 2. 江西与云南差异

| 类别 | 内容 | 处理 |
| --- | --- | --- |
| A 可直接复用 | 江西 `--jx-*` 设计 token 的结构、解译工作流分步条（01 数据源 → 04 结果）、系统字体栈、等宽数字、`focus-visible`、细滚动条 | 已复用：Miner 的 token 结构对齐江西，取值保留云南浅色系 |
| B 需要适配 | 云南两前端各持一套变量名（GeoView 用 `--primary-color` 等，Miner 用 `--jx-*`），主色不一致（GeoView 青绿 `#2bb6ad`，Miner 墨绿）；`liquid-glass.css` 两份重复 token；Miner 残留 Vue 模板 `--vt-c-*` 调色板 | 主色统一为墨绿（浅色 `#246c59` 系、深色 `#59d5ae`）；`--glass-*` 与 `--vt-c-*`、`--color-*` 改为指向新体系的别名。两前端的变量名没有强行改成同一套：各组件已按各自的变量名写成，统一改名只有回归成本，没有用户可见收益 |
| C 云南特有，应保留 | 项目工作台（检查项、阻塞原因、下一步动作由后端计算）、矢量编辑器与修订版本、项目空间资源与切片激活、导出与配置快照、光谱指数历史 Excel 导入 | 全部保留，未做破坏性重构 |
| D 确认缺陷 | `Bottominfor` 残留英文并独占一条顶栏；GeoView 主色与 Miner 不一致 | 第一批已修复 |
| E 暂不适用 | 江西的地域配置与矿山数据、三维场景 | 沿用云南数据与二维地图，矿山数量按实际数据展示 |

一处决策变化需要说明：第一批的结论是「云南固定浅色，深色只留在地图工作台」，理由是跟随系统自动翻色曾让界面不可读。第二批改为两前端都提供明暗切换，由用户手动切换并记住偏好（`localStorage` 的 `yn-display-theme`），默认浅色，**不跟随系统自动翻色**，所以当初的问题没有重现。本轮截图验证了两套主题的覆盖情况，漏网的回收站弹层已修（`dd99dbc`）。

## 3. UI 设计思路与规范

### 3.1 思路

克制、安静，让卫星影像和地图成为视觉主体：单一强调色、中性底色、发丝线、弱阴影；深色主题用中性深灰而不是纯黑；不做 3D；离线部署不引外部字体，全部走系统字体栈。

### 3.2 规范（以代码为准）

| 项 | Miner（`miner/src/assets/base.css`） | GeoView（`frontend/src/assets/css/theme-dark.css`、`liquid-glass.css`） |
| --- | --- | --- |
| 取色入口 | `--jx-*`；文件头写明「组件样式一律引用变量，不直接写 hex」 | `--primary-color`、`--bg-*`、`--text-*` 等；深色取值在 `html[data-theme="dark"]` 下 |
| 基底 | `--jx-bg` `#f4f6f6` / `#1c1e20`；`--jx-bg-elevated` `#f8fbfa` / `#222527`；`--jx-surface` `#fff` / `#282b2d`（浅 / 深） | `--bg-primary` `#f5f7fb` / `#181a19`；卡片 `rgba(255,255,255,.72)` / `#232625` |
| 主色 | `--jx-primary` `#087960` / `#59d5ae` | `--primary-color` `#246c59` / `#59d5ae` |
| 线与文字 | `--jx-border`、`--jx-text` `#16383c` / `#edf1f0`、`--jx-text-muted` | `--border-color`、`--text-primary`、`--text-secondary`、`--text-muted` |
| 几何与质感 | 两级圆角 8 / 14 px；玻璃模糊 `saturate(135%) blur(14px)`；阴影靠 blur 表达层级 | 同一套玻璃质感，阴影四级 |
| 动效 | 120 / 180 / 240 ms，`cubic-bezier(.2,.7,.2,1)` | 0.15 / 0.3 / 0.5 s |
| 字体 | 系统栈（MiSans、HarmonyOS Sans、PingFang、微软雅黑……），数字用等宽变体 | 同上，不加载网络字体 |
| 可访问性 | `:focus-visible` 焦点环；宿主开启「减少动态效果」时停用过渡 | 同左 |
| 主题切换 | `ThemeSwitch.vue`，默认浅色，手动切换并记住 | `ThemeToggle.vue`，登录页顶栏可切换 |

执行情况：token 层与主题切换已完成并验证；存量硬编码色还有约 550 处（Miner）和 154 处（GeoView，首批统计），所以深色主题下仍有少量浅色「孤岛」（§9 第 7 条）。

## 4. 全局业务逻辑及操作流程

### 4.1 登录与会话

管理员登录；Miner 与 GeoView 共用同一主机上的会话 Cookie，一端登录、另一端直接放行，一端登出、另一端同时失效（验收「登出联动」）。会话有效期 7 天。未登录访问受保护接口返回 401。

### 4.2 项目工作台

1. 新建项目（名称、区域、负责人、监测年份、状态）。
2. 配置空间资源，四步向导：基本信息 → 导入矿山边界（KML / KMZ / GeoJSON；KMZ 先预览图层与字段映射再确认）→ 选择底图（服务器导入目录，或网页上传；小于 64 MB 单次上传，更大的自动分片、可续传）→ 处理进度（后台切片、激活）。
3. 工作台显示后端计算的「工作流准备度」，五项检查：项目建档、矿山边界、激活底图、推理影像、可审阅成果；未通过的检查给出对应的「下一步」按钮。`lifecycle_status`（草稿 / 进行中 / 已完成 / 已归档）与准备度是两个独立状态。
4. 业务面板按需加载：空间资源、影像登记、指数数据、资产、活动、导出与快照、档案、图斑清单。
5. 项目可归档 / 恢复；删除先进回收站，可恢复或彻底删除。

### 4.3 解译、编辑与导出

1. 影像登记：上传或选择 TIF / TIFF 并填写年份。
2. 发起解译：从地图或工作台进入 GeoView 地物分类页（选择影像 → 参数 → 执行 → 结果与下载）；任务在 GPU worker 上执行，界面显示进度。Miner 的「智能解译」页按项目列出解译记录，可进入智能复核或矢量编辑。
3. 成果发布：标签栅格转为矢量图斑，生成 V0 自动基线。
4. 矢量编辑：每次保存形成新修订版本（拓扑预检通过后提交）；基于旧版本的页面保存会被 409 拒绝，不会覆盖他人修改；未保存提醒与草稿保护。
5. 导出：GEOJSON / CSV / SHP / XLSX / DXF，写入项目 sandbox 的 `exports/<编号>/` 并生成 `manifest.json`（项目、来源资产版本、sha256）；配置快照只备份项目配置，不是完整项目备份。

### 4.4 光谱指数

上传多光谱影像（tif / img / jpg / ENVI 成对）→ 选择指数类型与波段 → 填年份 → 计算 → 结果图与逐矿统计 → 进入历史。历史按发起项目隔离，分页前筛选；逐矿明细按记录编号读取，列表里只带有界摘要。

**需负责人知悉的口径变化**（第二批 `2d4341b`）：光谱统计现在排除数据集掩膜与 NoData 标记的无效像元，像元全部无效时返回空值而不是一个数字。这是正确性修复，但含显式掩膜的影像上，新旧版本的统计值会不同。波段映射与四个指数公式没有改动。

### 4.5 地图

矿山查询（州市、治理状态、开采方式、名称或 ID）→ 定位 → 矿山详情（地物分类、原始影像、变化矩阵、NDVI / NDBI / NDWI / NDSI）→ 趋势统计与导出。工具条：全屏地图、收起面板、全览矿区、经纬网。左下角图例可开关矿山边界。顶部可在项目之间切换并核对打开权限。没有激活底图时地图页给出指引而不是空白。

## 5. 前后截图

全部来自隔离环境的合成数据，不含真实项目、账号口令或密钥。目录：[upgrade-20261222/screenshots/](upgrade-20261222/screenshots/)，命名 `<页面>-<宽>x<高>-<主题>.jpg`，共 175 张。

### 5.1 整改前后（1920×1080）

| 页面 | 整改前（基线 `2ea1c74`） | 整改后 |
| --- | --- | --- |
| Miner 项目工作台 | [before](upgrade-20261222/screenshots/before-miner-workbench-1920x1080-light.jpg) | [浅色](upgrade-20261222/screenshots/miner-workbench-1920x1080-light.jpg) · [深色](upgrade-20261222/screenshots/miner-workbench-1920x1080-dark.jpg) · [统计展开](upgrade-20261222/screenshots/miner-workbench-stats-1920x1080-light.jpg) |
| Miner 矿山地图 | [before](upgrade-20261222/screenshots/before-miner-map-1920x1080-light.jpg) | [浅色](upgrade-20261222/screenshots/miner-map-1920x1080-light.jpg) · [深色](upgrade-20261222/screenshots/miner-map-1920x1080-dark.jpg) |
| GeoView 地物分类 | [before](upgrade-20261222/screenshots/before-geoview-segmentation-1920x1080-light.jpg) | [浅色](upgrade-20261222/screenshots/geoview-segmentation-1920x1080-light.jpg) · [深色](upgrade-20261222/screenshots/geoview-segmentation-1920x1080-dark.jpg) |
| GeoView 光谱指数 | [before](upgrade-20261222/screenshots/before-geoview-spectral-1920x1080-light.jpg) | [浅色](upgrade-20261222/screenshots/geoview-spectral-1920x1080-light.jpg) · [深色](upgrade-20261222/screenshots/geoview-spectral-1920x1080-dark.jpg) |
| GeoView 矢量编辑器 | 基线未重拍 | [浅色](upgrade-20261222/screenshots/geoview-editor-1920x1080-light.jpg) · [深色](upgrade-20261222/screenshots/geoview-editor-1920x1080-dark.jpg) |

看前后差异时需要知道的三点：整改前工作台默认显示跨项目统计条，整改后改为点「全部项目统计」按需展开；整改前 Miner 只有浅色；整改前的地图图是把组件单独挂载截的，整改后是带两侧面板的完整页面，两者构图不同，不能直接比较地图区域大小。

### 5.2 四尺寸 × 两主题

五个主页面（项目工作台、矿山地图、地物分类、光谱指数、矢量编辑）的 40 张在上一版报告已入库：1366×768、1536×864、1920×1080、2560×1440 × 明暗两主题，文件名就是 `<页面>-<宽>x<高>-<主题>.jpg`。本轮补齐任务点名的其余页面，下面 11 组同样做到四尺寸 × 两主题，共 88 张：

| 页面 | 浅色 | 深色 |
| --- | --- | --- |
| 登录页面（Miner） | [1366](upgrade-20261222/screenshots/miner-login-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-login-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-login-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-login-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-login-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-login-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-login-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-login-2560x1440-dark.jpg) |
| 矿山搜索与定位 | [1366](upgrade-20261222/screenshots/miner-map-search-locate-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-map-search-locate-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-map-search-locate-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-map-search-locate-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-map-search-locate-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-map-search-locate-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-map-search-locate-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-map-search-locate-2560x1440-dark.jpg) |
| 矿山详情（弹窗） | [1366](upgrade-20261222/screenshots/miner-map-mine-detail-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-map-mine-detail-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-map-mine-detail-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-map-mine-detail-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-map-mine-detail-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-map-mine-detail-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-map-mine-detail-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-map-mine-detail-2560x1440-dark.jpg) |
| 图层与图例（关闭「矿山边界」） | [1366](upgrade-20261222/screenshots/miner-map-legend-off-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-map-legend-off-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-map-legend-off-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-map-legend-off-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-map-legend-off-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-map-legend-off-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-map-legend-off-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-map-legend-off-2560x1440-dark.jpg) |
| 数据导入（KMZ 矿界预览与字段映射） | [1366](upgrade-20261222/screenshots/miner-import-preview-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-import-preview-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-import-preview-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-import-preview-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-import-preview-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-import-preview-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-import-preview-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-import-preview-2560x1440-dark.jpg) |
| 成果导出与配置快照 | [1366](upgrade-20261222/screenshots/miner-export-panel-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-export-panel-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-export-panel-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-export-panel-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-export-panel-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-export-panel-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-export-panel-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-export-panel-2560x1440-dark.jpg) |
| 弹窗：趋势统计与导出 | [1366](upgrade-20261222/screenshots/miner-map-trend-modal-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-map-trend-modal-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-map-trend-modal-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-map-trend-modal-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-map-trend-modal-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-map-trend-modal-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-map-trend-modal-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-map-trend-modal-2560x1440-dark.jpg) |
| 空数据 / 受阻状态：无底图项目的地图页 | [1366](upgrade-20261222/screenshots/miner-map-no-basemap-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-map-no-basemap-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-map-no-basemap-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-map-no-basemap-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-map-no-basemap-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-map-no-basemap-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-map-no-basemap-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-map-no-basemap-2560x1440-dark.jpg) |
| 成果预览：光谱结果大图 | [1366](upgrade-20261222/screenshots/geoview-spectral-preview-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/geoview-spectral-preview-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/geoview-spectral-preview-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/geoview-spectral-preview-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/geoview-spectral-preview-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/geoview-spectral-preview-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/geoview-spectral-preview-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/geoview-spectral-preview-2560x1440-dark.jpg) |
| 错误状态：光谱历史读取失败 | [1366](upgrade-20261222/screenshots/geoview-spectral-failed-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/geoview-spectral-failed-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/geoview-spectral-failed-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/geoview-spectral-failed-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/geoview-spectral-failed-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/geoview-spectral-failed-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/geoview-spectral-failed-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/geoview-spectral-failed-2560x1440-dark.jpg) |
| 加载状态：项目工作台（接口延迟时） | [1366](upgrade-20261222/screenshots/miner-workbench-loading-1366x768-light.jpg) · [1536](upgrade-20261222/screenshots/miner-workbench-loading-1536x864-light.jpg) · [1920](upgrade-20261222/screenshots/miner-workbench-loading-1920x1080-light.jpg) · [2560](upgrade-20261222/screenshots/miner-workbench-loading-2560x1440-light.jpg) | [1366](upgrade-20261222/screenshots/miner-workbench-loading-1366x768-dark.jpg) · [1536](upgrade-20261222/screenshots/miner-workbench-loading-1536x864-dark.jpg) · [1920](upgrade-20261222/screenshots/miner-workbench-loading-1920x1080-dark.jpg) · [2560](upgrade-20261222/screenshots/miner-workbench-loading-2560x1440-dark.jpg) |

加载状态是把接口响应人为延迟 8 秒、在数据回来之前截的（隔离环境响应太快，正常操作截不到）。

### 5.3 其余状态（1920×1080 浅色，另附深色小屏样例）

| 状态 | 链接 |
| --- | --- |
| GeoView 登录页 | [1920](upgrade-20261222/screenshots/geoview-login-1920x1080-light.jpg) |
| 新建项目表单 | [1920](upgrade-20261222/screenshots/miner-new-project-1920x1080-light.jpg) |
| 空间资源面板 | [1920](upgrade-20261222/screenshots/miner-spatial-resources-1920x1080-light.jpg) |
| 影像登记 | [1920](upgrade-20261222/screenshots/miner-imagery-registration-1920x1080-light.jpg) |
| 指数数据（空） | [1920](upgrade-20261222/screenshots/miner-index-data-empty-1920x1080-light.jpg) |
| 资产面板 | [1920](upgrade-20261222/screenshots/miner-assets-panel-1920x1080-light.jpg) |
| 档案面板 | [1920](upgrade-20261222/screenshots/miner-archive-panel-1920x1080-light.jpg) |
| 图斑清单 | [1920](upgrade-20261222/screenshots/miner-parcel-list-1920x1080-light.jpg) |
| 回收站（修复后） | [1920](upgrade-20261222/screenshots/miner-trash-1920x1080-light.jpg) · [1366 深色](upgrade-20261222/screenshots/miner-trash-1366x768-dark.jpg) · [1920 深色](upgrade-20261222/screenshots/miner-trash-1920x1080-dark.jpg) |
| 更多工具：影像管理 | [1920](upgrade-20261222/screenshots/miner-tools-imagery-1920x1080-light.jpg) |
| 更多工具：智能解译 | [1920](upgrade-20261222/screenshots/miner-tools-interpretation-1920x1080-light.jpg) · [1366 深色](upgrade-20261222/screenshots/miner-tools-interpretation-1366x768-dark.jpg) |
| 更多工具：图斑编辑 | [1920](upgrade-20261222/screenshots/miner-tools-editing-1920x1080-light.jpg) |
| 更多工具：数据管理 | [1920](upgrade-20261222/screenshots/miner-tools-data-1920x1080-light.jpg) |
| 更多工具：查询搜索 | [1920](upgrade-20261222/screenshots/miner-tools-search-1920x1080-light.jpg) |
| 更多工具：系统设置 | [1920](upgrade-20261222/screenshots/miner-tools-settings-1920x1080-light.jpg) · [1366 深色](upgrade-20261222/screenshots/miner-tools-settings-1366x768-dark.jpg) |
| 智能复核弹窗 | [1920](upgrade-20261222/screenshots/miner-review-modal-1920x1080-light.jpg) · [1366 深色](upgrade-20261222/screenshots/miner-review-modal-1366x768-dark.jpg)（仍是浅色底，见 §9） |
| 分析统计展开 | [1920](upgrade-20261222/screenshots/miner-map-stats-expanded-1920x1080-light.jpg) |
| 地图全屏 | [1366](upgrade-20261222/screenshots/miner-map-fullscreen-1366x768-light.jpg) |
| 地图收起面板 | [1366](upgrade-20261222/screenshots/miner-map-panels-collapsed-1366x768-light.jpg) |
| 地图经纬网 | [1366](upgrade-20261222/screenshots/miner-map-graticule-1366x768-light.jpg) |
| 图例：选中矿山 | [1366](upgrade-20261222/screenshots/miner-map-legend-selected-1366x768-light.jpg) · 开关一轮后高亮保留 [1366](upgrade-20261222/screenshots/miner-map-legend-selected-retained-1366x768-light.jpg) · 选中状态下关闭 [1366](upgrade-20261222/screenshots/miner-map-legend-off-selected-1366x768-light.jpg) |
| 光谱逐矿统计明细 | [1920](upgrade-20261222/screenshots/geoview-spectral-stats-1920x1080-light.jpg) |
| 加载状态：GeoView 光谱历史 | [1920](upgrade-20261222/screenshots/geoview-spectral-loading-1920x1080-light.jpg) · [1366 深色](upgrade-20261222/screenshots/geoview-spectral-loading-1366x768-dark.jpg)（加载遮罩在深色下是浅灰，见 §9） |
| 地物分类：格式适配说明 | [1920](upgrade-20261222/screenshots/geoview-segmentation-help-1920x1080-light.jpg) |
| 地物分类：推理中 | [1920](upgrade-20261222/screenshots/geoview-segmentation-running-1920x1080-light.jpg) · [1366 深色](upgrade-20261222/screenshots/geoview-segmentation-running-1366x768-dark.jpg) |
| 矢量编辑：选中图斑 | [1920](upgrade-20261222/screenshots/geoview-editor-selected-1920x1080-light.jpg) |
| 矢量编辑：未保存修改 | [1920](upgrade-20261222/screenshots/geoview-editor-dirty-1920x1080-light.jpg) |
| 矢量编辑：版本记录 | [1920](upgrade-20261222/screenshots/geoview-editor-versions-1920x1080-light.jpg) |
| 矢量编辑：几何检查 | [1920](upgrade-20261222/screenshots/geoview-editor-geometry-1920x1080-light.jpg) |
| 矢量编辑：智能复核 | [1920](upgrade-20261222/screenshots/geoview-editor-review-1920x1080-light.jpg) · [1366 深色](upgrade-20261222/screenshots/geoview-editor-review-1366x768-dark.jpg) |

### 5.4 查看结论

逐张或按对照表查看的范围：上一版的 40 张；本轮 11 组四尺寸两主题共 88 张，1366、1536、1920、2560 四个尺寸的明暗对照表都看过，并抽 10 余张看原尺寸；六个工具视图、九个面板、回收站、编辑器五个状态、光谱三个状态看了 1366 与 1920 的对照表。没有发现横向溢出、遮挡或错位。发现并已修复 1 处：回收站弹层在深色主题下仍是白底、标题看不见（`dd99dbc`）。仍存在但未改的见 §9。

截图里的两处观感需要说明，免得被当成缺陷：地图上的彩色棋盘格是合成底图（为切片而造的色块图），不是真实影像；光谱结果图接近纯白是因为样本影像的 NDVI 几乎为 0。

## 6. 功能测试与浏览器验收报告

### 6.1 自动化测试与构建

| 套件 | 命令 | 结果 |
| --- | --- | --- |
| GeoView | `cd frontend && npm test` | 276 通过 / 0 失败 |
| Miner | `cd miner && npm test` | 287 通过 / 0 失败（`dd99dbc` 之后重跑） |
| 静态服务 | `cd docker && node --test static-server.test.mjs` | 8 通过 / 0 失败 |
| 后端（与本分支改动相关） | 一次性容器内 `python -m unittest test_auth_api test_legacy_project_migration test_spectral_indices` | 30 通过 / 0 失败 |
| 后端全量回归 | 一次性只读容器内 `unittest discover` | **未跑完**：在生产宿主上约 6 分钟只完成前 90 项（均通过），按「大构建不在生产宿主执行」的纪律停止，留到发布门禁在非生产宿主执行 |
| GeoView 构建 | `cd frontend && npm run build` | 通过，产物指向默认 5008 端口 |
| Miner 构建 | `cd miner && npm run build` | 通过，不含测试端口 |

### 6.2 真实链路验收（浏览器 → Miner BFF → Flask → 临时库 / 隔离存储）

| 场景 | 通过/总数 | 要点 |
| --- | --- | --- |
| 光谱指数与历史 | 15/15 | 从项目进入时请求带 `project_id`；NDVI 同步到项目且逐矿明细与库一致；同一路由切换项目不串数据；分析进行中切换项目任务不丢不重；12 座矿山分两页；删除项目后提示不存在并可回到全部历史；未登录 401 并跳登录；请求失败保留原因 |
| 项目生命周期 | 9/9 | 新项目准备度与下一步；KMZ 首次导入与替换告知后果；无底图时地图页给出指引；归档 / 恢复后状态与入口一致；配置快照改名后再恢复；回收站恢复与彻底删除 |
| 底图切片、地图、导出、登出 | 12/12 | 网页上传后候选自动刷新；切片任务 `succeeded`、资源 `active`，层级 8–11 共 36 张瓦片；概览准备度自动更新到 3/5；两项目共用同一张底图各自激活；地图瓦片全部 200；切换项目、浏览器后退 / 前进、定位；GEOJSON 下载内容、`manifest.json` 与 sha256 一致；跨项目不串；两端登出互认 |
| 矢量编辑器 | 5/5 | 打开显示 2 个图斑与 V0；保存新版本生成 V1，自动基线不变；停在 V0 的页面再保存被 409 拒绝；重新加载后保存到 V2；深色可用 |
| 补充链路 | 4/4 | 错误口令 401 且不建会话；未登录访问项目列表与瓦片均 401；KML 导入 1 座、GeoJSON 导入 2 座并识别字段；70 MB 底图自动走 `init → 2 个分块 → complete`，22 秒完成，落盘 sha256 与源文件一致 |
| 地物分类页 | 4/4 | 四个分步按钮滚动到对应阶段；未选影像提示且不发请求；未填年份被拦截；填写后上传 200、任务 201，界面显示「推理中」 |
| 工作台统计条 | 1/1 | 默认收起；点「全部项目统计」580 ms 展开并加载；项目总数与已归档数和库一致；可收起 |

### 6.3 本轮补充核对

| 项目 | 结果 | 说明 |
| --- | --- | --- |
| 编辑器「导出已保存 GeoJSON」 | 通过 | 下载文件 2 个要素，与库内当前版本的类别、编号、几何逐条一致；属性键 `feature_id` `class_code` `class_name` `source` `result_id` `revision_no` |
| 图例开关与选中保持 | 2/2 + 像素比对 | 关闭「矿山边界」后图例项 2 → 1、地图区域 10.8% 像素变化；重新打开与初始截图差异 0.000%；选中矿山后开关一轮，高亮仍在 |
| 地图工具条 | 8/8 | 全屏地图进入原生全屏并可退出；收起 / 恢复面板；全览矿区（放大三级后点击，视野变化 72.9%，截图确认完整包含全部矿界）；经纬网辅助线 0 → 6 → 0 |
| 「更多工具」六个视图 | 24 张截图 | 影像管理、智能解译、图斑编辑、数据管理、查询搜索、系统设置，1366 与 1920 × 明暗，无溢出、无脚本异常 |
| GeoView 十一个状态 | 44 张截图 | 登录页、光谱预览 / 明细 / 失败、分类说明 / 推理中、编辑器选中 / 未保存 / 版本记录 / 几何检查 / 智能复核 |
| 控制台错误归类 | 无脚本异常 | 地图页仅有两类：合成成果没有推理输出图导致的 404（测试数据造成），以及 1920 宽以上的 ResizeObserver 提示（§9） |

### 6.4 环境与样本来源

环境：`yunnan-runtime:current` 镜像启动无网络容器，容器内运行 Flask（testing 配置 + 临时 SQLite）、Miner BFF、空间切片 worker；宿主只经回环端口访问（Flask 19008、BFF 18000、GeoView 静态 13000、Miner 静态 14000）。`/tiles/` 与生产一致由 Miner BFF 提供并校验登录。浏览器为 Playwright 驱动的 Chromium。

样本全部为脚本生成的合成数据，没有使用任何生产数据：KMZ / KML / GeoJSON 矿界（每项目 1–2 座，另造 12 座、26 / 100 / 565 / 1000 座用于容量验证）、色块合成底图 GeoTIFF、受控标签栅格发布的成果、4 波段小影像（光谱计算）、70 MB 随机内容文件（分片续传）。

脚本、日志与原始输出保存在仓库之外，未提交：`D:\yn-check\acc`（`host.cjs`、`launcher.py`、`browser.cjs`、`tiling.cjs`、`spectral.cjs`、`editor.cjs`、`chunked.cjs`、`segmentation.cjs`、`stats.cjs`、`extras.cjs`、`extras2.cjs`、`extras-geo.cjs`、`layers.cjs`、`toolbar.cjs`、`sizes.cjs`、`seed-*.py`）；核对结果在 `D:\yn-check\shots-extra`（`checks*.json`、`layers-diff.txt`、`fit-diff.txt`、`api-sizes.json`）；性能与体积测量在 `D:\yn-check\p2`。搭环境时踩的坑已记入 `docs/testing-playbook.md` 第 70 条。

### 6.5 没有验证的

真实 GPU 推理与结果发布（任务停在 `queued`）；解译任务的取消、重试与结果对比；CSV / SHP / XLSX / DXF 导出的文件内容；历史底图「重新激活」；预切瓦片集直挂登记；地图框选 ROI 解译；GB 级底图的续传与切片耗时；KMZ 体积上限边界；浏览器提交任意 `output_dir` 或目录遍历片段时被拒绝（既有约束，本轮未改也未重测）；浏览器兼容性（只在 Chromium 上跑过）；后端全量回归。

## 7. 数据库及数据安全检查

### 7.1 数据库

- 本轮没有对生产库做任何读写，没有执行迁移或 DDL。
- 容量修复不新增表、不改列：历史记录 `analysis.data` 仍是 String(2048)，现在只存 430–436 字符的摘要；逐矿明细是结果目录里新增的附属 JSON 文件。旧代码会忽略新字段，新代码能读旧的内联明细，明细文件缺失或被篡改时降级为「无明细」而不是报错。
- 双引擎验证：隔离 MySQL 8.0.30（生产同镜像、默认严格模式）与 SQLite 上，26 / 100 / 565 / 1000 座矿山的摘要长度均为 430–436 字符；摘要超长时在写库前报错，不留下半条记录。
- 第一批曾对生产库做过一次只读查询（项目数 5），没有写入。

### 7.2 数据安全

- 服务器物理路径只由存储服务生成；「浏览器不得提交任意 `output_dir`、绝对路径或目录遍历片段」是项目既有规则，本轮没有改动相关代码。
- 矿山名称来自第三方 KML / GeoJSON，地图提示框用 `textContent` 写入，不进 HTML 解析。
- 未提交密钥、口令、模型权重、原始影像或真实业务数据；验收口令只存在于一次性容器；截图里只有合成数据与隔离环境的测试账号名。
- PROJ / GDAL 离线数据路径：在 `yunnan-runtime:current`（rasterio 1.4.4 / GDAL 3.13.0）无网络容器里，分别按生产 compose 配置、仅 `PROJ_DATA`、仅 `PROJ_LIB`、全部不设置四种方式，WGS84 → CGCS2000 3 度带（EPSG:4544、4526）、UTM 48N、CGCS2000 地理坐标的变换与往返、带坐标系 GeoTIFF 的读写全部通过，结果一致。生产配置没有改动。

## 8. 性能优化前后对比

### 8.1 第二批的受控对照（转述，未复测）

以下数字来自交接说明，测试条件与原始记录没有随交接入库，本轮没有复测，列出仅供追溯：

| 指标 | 前 | 后 | 相关提交（按改动内容推断） |
| --- | --- | --- | --- |
| 工作台加载 | 280 ms | 236 ms | `542c176` |
| 地图矿山筛选定位 | 72.5 ms | 40.5 ms | `70494b0` |
| 逐矿光谱统计耗时 | 1.264 s | 0.639 s | `03a050d` |
| 逐矿光谱统计内存峰值 | 578732 KiB | 174464 KiB | `03a050d` |

### 8.2 历史列表接口（本轮实测，同一隔离 MySQL，20,000 条记录，基线与当前交替各两遍，每项 30 次）

| 请求 | 基线 `2ea1c74`（p50 / p95） | 当前（p50 / p95） | 说明 |
| --- | --- | --- | --- |
| 全部历史（不带 `project_id`） | 17.0–18.8 / 18.7–27.9 ms | 18.6–18.8 / 20.5–23.0 ms | 无退化 |
| 按项目筛选 | 不支持（返回全部） | 228.8–236.3 / 241.7–272.1 ms | 新增能力，逐行解析 JSON，耗时随记录数线性增长 |
| 筛选不存在的项目 | 不支持 | 2.3 / 2.7–3.2 ms，404 | |

生产目前的光谱历史记录远少于 2 万条，筛选耗时可忽略；若增长到万级，建议为项目归属建索引（需要一次数据库变更，留待负责人决定）。

### 8.3 构建体积（基线 `2ea1c74` 对比本分支，同一脚本按文件类型求和）

| 产物 | 基线 | 本分支 | 增量 |
| --- | --- | --- | --- |
| GeoView JS | 2335 KB | 2342 KB | +7 KB |
| GeoView CSS | 508 KB | 513 KB | +5 KB |
| Miner JS | 1592 KB | 1601 KB | +9 KB |
| Miner CSS | 107 KB | 114 KB | +7 KB |

两个构建都有「单块超过 500 kB」的告警（Miner 主包 1.6 MB；GeoView 的 `chunk-vendors` 1031 KB 与业务块 1030 KB）。按要求先测量：告警在基线就存在，本分支只增加 5–9 KB，拆包不属于本次升级范围，记入 §9。

### 8.4 页面加载与接口体积（当前代码，隔离环境，合成小数据集）

| 页面 | 加载耗时（冷加载 6 次中位数） | 接口请求 | 接口响应体积 | 瓦片 |
| --- | --- | --- | --- | --- |
| 项目工作台（选中项目） | 380 ms | 18 次 | 14.4 KB | 0 |
| 矿山地图 | 首个瓦片 344 ms | 22 次 | 18.7 KB | 22 次 / 24.2 KB |
| 智能解译记录列表 | — | 14 次 | 10.8 KB | 0 |
| GeoView 光谱指数 | 246 ms | 8 次 | 1.8 KB | 0 |
| GeoView 矢量编辑器 | 473 ms | 17 次 | — | — |

这些数字只说明同环境下没有明显慢点，不代表生产耗时。工作台上 `overview`、`assets`、`timeline`、`spatial`、`exports`、`backups` 各被请求了两次，是可省的重复请求（§9）。

## 9. 遗留问题及风险

需要产品或负责人决定的事项（第 1–6 条是既有行为，不是本分支引入）：

1. 项目较多时，在工作台选中靠下的项目后，右侧详情整块滚出视野，看起来像空白；生产目前只有 5 个项目所以暂不影响。建议详情列吸顶、独立滚动。
2. 项目已有激活底图后，空间资源面板没有「更换底图」入口，只能重新激活历史底图。
3. 网页上传的底图与导入目录里的文件重名时，后端返回 409，但 BFF 在请求体尚未发完时遇到连接关闭，给浏览器的是 502「底图上传服务暂时不可用」，提示有误导。
4. 地图页的筛选条件在切换项目（含浏览器前进 / 后退）后重置为默认。
5. 「导出」按钮要等有可审阅成果才可用，只导矿界也需要先有成果。
6. 矢量编辑器在推理影像分辨率很粗时初始视野偏远（本例 3303 米 / 像素）；真实影像下未复现。
7. 深色主题下的浅色「孤岛」：Miner「智能复核」弹窗整体仍是写死的浅色样式（文字可读，但与周围不一致）；矿山详情里「成果图片缺失 / 原始影像缺失」两个占位块是白底；GeoView 的加载遮罩在深色下是一层浅灰。根因是硬编码色存量（Miner 约 550 处、GeoView 约 154 处），建议按组件另开任务卡渐进替换。本轮只修了确认不可读的回收站弹层。
8. 两个构建的主包体积告警（§8.3）；拆包或按需加载 Leaflet / ECharts 等大依赖可显著减小首屏，需要单独评估。
9. 光谱历史的按项目筛选在万级记录时约 230 ms（§8.2），需要时为项目归属建索引。
10. 第二批的光谱统计口径变化（§4.4）需要负责人确认是否接受新旧版本统计值不同。

其余小问题：历史记录删除时不清理结果图与明细文件；`table_api` 的 `limit` 恒为 10；`synced_to_miner` 记的是写库时刻的状态；KMZ 预览切换字段后立即点确认不发请求；项目计算未填年份只提示「同步部分失败」；历史读取失败时出现两个「查看全部光谱历史」入口；项目删除后顶部仍显示「项目 N」；切换项目时旧面板短暂残留；地图页每次加载请求两次 `geojson` 与 `overview`，工作台六个接口各请求两次；快照确认文案为「恢复项目索引」；已归档项目仍显示「下一步」；地图页在 1920 宽以上有 ResizeObserver 提示（不影响使用）；`ModulePlaceholder` 组件已无入口（`PLACEHOLDER_MILESTONES` 为空），是带浅色硬编码的死代码。

风险提示：本分支的三个批次由三位执行者接力完成。第二批当时新增的测试现在包含在两端 276 + 287 项里，在分支最新提交上是通过的；但第二批当时的测试计数与运行记录只在交接说明里，本轮也没有逐提交回溯，评审时建议以 §6 为准。

## 10. 分支和 Git 提交记录

- 基线：`2ea1c74`（生产 2026-12-06 发布版本）。**它不在 `main` 上**：本地 `main` 停在 `ec9b427`，与基线分叉，`main` 上有 103 个提交不在基线里，所以「切回 main」不等于回到生产代码。
- 分支：`feat/platform-upgrade-20261222`，未合入 main、未推送。

| 批次 | 提交 |
| --- | --- |
| 第一批 | `f743490` 统一两前端设计token并清理解译页遗留装饰 · `1df36dd` 前端dev代理同源转发后端并交付升级整改报告 · `4375b11` 明确云南二维地图交付范围并补充首批升级复核结果 |
| 第二批 | `2d4341b` 光谱统计排除掩膜无效像元并校验跨矿山、跨年份 NDVI · `03a050d` 逐矿统计光谱指数，降低多矿界重叠分析的内存峰值 · `6c0f0f0` 统一矿山业务界面明暗主题并记住外观偏好 · `7a45571` 统一遥感解译明暗主题与登录入口，精简重复导航 · `542c176` 工作台优先展示当前项目与下一步，按需加载业务面板并恢复项目选择 · `70494b0` 提升矿山筛选定位效率，支持独立矿界图例与多期指标核查 · `b97585f` 支持受限 KMZ 矿界预览与导入并保护已激活的项目矿界 · `d91c374` 复用路由守卫已确认的会话，消除解译页首屏重复探测 · `a8a5109` 区分整幅影像与矿界内光谱均值，保留零值和缺失状态 · `8e16a74` 让解译执行入口在小屏可见，核对参数并在失败后保留选择 · `04fe76c` 支持地图全屏与窗口降级并明确项目底图来源及可见性 · `7a40e36` 支持在工作台预览并确认导入单图层 KMZ 矿界 · `dfc6451` 避免空项目矿界请求和跨项目历史底图误显示，导入后同步列表 · `c2686e2` 在地图内切换项目并核对打开权限，收起导航腾出地图空间 · `48e8944` 瓦片不可用时绘制定位网格并明确标注无影像 · `76107ea` 光谱历史按发起项目隔离查询，保留无归属旧记录并避免读取时改写统计 |
| 第三批 | `0417be5` 光谱历史只存有界摘要并按需读取逐矿明细，修复多矿山计算在生产库写入失败 · `d4f38d5` 历史接口支持按项目筛选光谱记录，并按记录编号读取逐矿明细 · `f4b5cd7` 光谱历史的卡片与明细判定改为可测试的纯函数，并与后端共用契约样例 · `ad45ade` 新增逐矿统计折叠表，展开时按需读取明细并分页显示 · `a730ee3` 光谱历史卡片显示项目归属并挂载逐矿统计 · `75b995d` 光谱历史读取按项目筛选，丢弃过期响应并给出失败原因 · `4d78ee8` 光谱指数页区分本项目与全部历史，并可一键回到全部历史 · `b586128` 项目上下文变化时重建解译页面，避免串用上一个项目的历史记录 · `bf9a430` 更新平台升级报告：补真实链路验收、性能对照与四尺寸两主题截图（文档）· `dd99dbc` 修复：回收站弹层深色主题下仍是白底、标题白字不可见 · 本报告所在提交（文档） |

提交说明全部用中文写明改动内容。原有未提交的 `AGENTS.md`、`agent.md`、`docs/development-standard.md` 与未跟踪目录不属于本轮，没有碰，也没有混入任何提交。

## 11. 启动、验证及回滚说明

### 11.1 构建与测试

```bash
cd frontend && npm run build && npm test      # GeoView
cd miner && npm run build && npm test         # Miner
cd docker && node --test static-server.test.mjs
```

后端相关测试（一次性容器，不连生产库）：

```bash
MSYS_NO_PATHCONV=1 docker run --rm --network none \
  -e PROJ_DATA=/opt/conda/envs/MMSeg310/lib/python3.10/site-packages/rasterio/proj_data \
  -v <仓库>/backend:/app/backend:ro -v <仓库>/tests:/app/tests:ro --tmpfs /app/backend/static \
  -w /app/backend --entrypoint python yunnan-runtime:current -B -m unittest \
  test_auth_api test_legacy_project_migration test_spectral_indices
```

本地联调（不依赖 CORS 白名单）：`cd frontend && VUE_APP_BACKEND_PORT=3100 npm run serve -- --port 3100`。

### 11.2 部署顺序（如获批准）

先更新后端（提供逐矿明细接口），再更新 GeoView 与 Miner。发布前按发布门禁在**非生产宿主**跑完后端全量回归。

### 11.3 回滚（以提交为准，不以 `main` 为准）

- 现在：本分支没有部署，生产不需要任何操作。
- 将来部署后要回退整支升级：重新部署发布目录 `yunnan-releases/2ea1c74-20261206T002602Z`（对应提交 `2ea1c74`）；或从该提交建回滚分支：
  `git checkout -b rollback/platform-upgrade-20261222 2ea1c74`。
- 只回退本轮代码：`git revert --no-edit 76107ea..b586128 dd99dbc`（9 个代码提交；两个文档提交不影响运行）。
- 只回退回收站修复：`git revert --no-edit dd99dbc`。
- 数据：三个批次都没有数据库变更。新产生的逐矿明细文件留在结果目录，旧版本会忽略；回退后这些文件不影响运行。

## 12. 甲方交付条件判断

| 结论 | 内容 |
| --- | --- |
| **已完成且验证通过** | 设计 token 统一、明暗主题与外观记忆、信息架构与导航；解译分步条、参数校验、小屏执行入口；工作台按当前项目重组、面板与统计按需加载、KMZ 预览导入；地图筛选定位、图例开关与选中保持、全屏、收起面板、全览矿区、经纬网、项目切换、无底图指引；光谱历史项目隔离、分页、逐矿明细、竞态与失败提示、26 座以上矿山写库失败的修复；登录 / 错误口令 / 登出联动 / 未登录 401；KML、KMZ、GeoJSON 导入；底图单发上传与 70 MB 分片续传；真实切片与激活；矢量编辑的版本、409 冲突、草稿保护、导出与库一致；归档 / 恢复 / 回收站；配置快照；GEOJSON 导出与清单；两端单测与构建；四尺寸两主题截图；PROJ 离线路径 |
| **已实现但缺少验证** | 解译任务的取消、重试与结果对比；CSV / SHP / XLSX / DXF 导出内容；历史底图重新激活；预切瓦片集直挂登记；地图框选 ROI 解译；GB 级底图的续传与切片；KMZ 体积上限边界；生产规模数据（单项目 565 座矿山、3 万图斑）下的页面与接口性能；非 Chromium 浏览器 |
| **因客观条件受阻** | 真实 GPU 推理与结果发布（隔离环境没有 GPU 与模型）；后端全量回归（生产宿主不适合跑，需换宿主）；生产环境上的任何验证（按约束不触碰生产） |
| **尚未完成** | 硬编码色存量替换与由此产生的深色浅色「孤岛」；主包拆包；§9 前六项体验问题的产品决定；光谱统计口径变化的确认 |

**判断：开发与隔离环境验收已完成，可以交负责人评审；现在仍不适合直接签署甲方生产验收。** 签之前还缺四件事：在有 GPU 与模型的验收环境跑通真实推理并发布成果；在非生产宿主跑完后端全量回归；用生产规模数据测量页面与接口性能；对 §9 的前六项和第 10 项作出决定并处理其中影响使用的项。
