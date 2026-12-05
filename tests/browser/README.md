# 可见浏览器验收

`liquid-glass-smoke.cjs` 验证 Miner；`geoview-glass-smoke.cjs` 验证 GeoView；`geoview-editor-save-race-smoke.cjs` 回归分类编辑器保存竞态（2026-10-31 审计 P1：保存挂起期间改类入口冻结、绘图新修改被保留并可再次保存、绘制中未闭合手势由快照比对兜底）；`geoview-editor-tile-zoom-smoke.cjs` 回归编辑器底图 zoom 收敛（2026-10-31 审计 P2：manifest min_zoom/max_zoom 应用于 raster source，放大不越级请求）。使用可见 Chromium、真实鼠标/键盘及下载，生成截图、视频、trace 和结果 JSON。HTTP fixture 仅在该浏览器上下文拦截；不登录真实账号，不写入真实项目，不调用实际推理。

第二批起保存分两步：先 `geometry/topology-check` 只读检查，再带指纹走 `revisions/checked`。`geoview-editor-save-race-smoke.cjs` 的保存闸门改挂在受检保存上（原三组时序不变），并追加第四组：几何检查在途时画完的面留在画布上，检查响应到达后放弃本次保存、不发受检保存请求，重新保存才写入。`geoview-editor-conflict-smoke.cjs` 的 409 同样改由受检保存返回，并核对带上了检查指纹。两个夹具都不再提供旧 `POST …/revisions`，编辑器退回旧路径会直接失败。

`miner-basemap-upload-selection-smoke.cjs` 回归底图上传后的选中（2026-12-05 最终综合验收）：上传成功后选中的必须是刚上传的底图，候选超过一页时自动翻到它所在的页；同名重传被拒（409）时提示原因，选中项和候选列表都不变。自带本地静态服务加载 `miner/dist`，不连后端，需用 `EXPRESS_PACKAGE`、`PLAYWRIGHT_PACKAGE` 指到独立安装。

`geoview-editor-vertex-guard-smoke.cjs` 回归分类编辑器的顶点删除防护和几项不依赖后端即可验证的编辑行为（2026-11-24 审计 A1/E 组）：三角面用删除按钮和 Delete 键都必须被拦且弹出看得见的说明；四边形 Shift 选两个顶点被拦、删一个生效、再删被拦；脏状态导出的是草稿；放弃全部修改要确认；无底图提示浮层不拦截地图点击；异类选中时合并置灰；保存 422 时提示序号并定位。2026-11-24 通读绘制库后追加（共 21 组）：绘制中 Backspace / Delete / Ctrl+Z 退回上一个点、空草稿才丢弃；Esc 取消绘制、退出顶点模式并清除选中；未完成绘制时保存与导出草稿被拦截且不发请求；放弃全部修改会连同画到一半的草稿一起丢弃；撤销过的草稿仍可继续绘制；叠在大图斑上的小图斑能被单独点中、相邻顶点只隔约 9px 时点顶点恰好选中它（库的"小面优先命中"与点目标择近都由项目代码补上）；间距宽松时点边上的小圆点新增顶点；键盘说明默认收起、展开不撑高工作区；贴边的小图斑不抢点击；被取代的成果显示告警且仍可保存；后端回越界时画面一结束就提示、回合法时不提示。无头 + 真 GPU，只出截图和结果 JSON，默认连 4402 端口的 GeoView 预览：

```powershell
$env:GEOVIEW_UI_URL='http://127.0.0.1:4502'
node tests/browser/geoview-editor-vertex-guard-smoke.cjs
```

编辑期几何接口的夹具（2026-11-24）：面的合法性（越界 / 自相交）、简化、合并改走后端几何引擎，与保存共用同一个判定函数，前端不再自带几何算法。脚本为成果下的 `geometry/validate`、`geometry/union`、`geometry/simplify` 三个 POST 接口提供固定应答，**夹具里不实现任何几何算法**：validate 按事先知道的结论回答——这个夹具的地图定位在林地大图斑上（四边各留 64px），矿山边界比它大 3 倍，初始视野下整个画布都在界内，脚本里画的又都是简单的三角形 / 矩形 / 锯齿面，所以一律回"合法"；union / simplify 回预先写好的固定几何，不由输入算出。脚本在末尾核对：每次新建面、删顶点、加顶点之后确实发出了校验请求（至少 11 次），请求体只有 `geometries`、每个几何只带 `type` 与 `coordinates`。编辑器对校验请求失败是静默的（保存时后端仍会校验），少了这条核对，"合法删除不应有任何提示"会在校验请求根本没发出去时假通过。

这条回归目前**没有**覆盖三样东西：几何无效（自相交）的提示文案、点"合并选中"、点"消除锯齿"——现有的合并用例只核对按钮的可用与置灰，所以 union / simplify 两条应答在夹具里没有调用方（真实数据上的合并、简化、保存由 `backend/tools/geometry_engine_experiments` 里的隔离沙盒测试覆盖）。给别的编辑器脚本加同样的接口时，`geometry/validate` 必须有应答，否则新画面会落进"未提供 fixture 的接口"。点按钮的异常场景由下面的 `geoview-editor-validation-smoke.cjs` 覆盖。

**越界提示这一条是补出来的教训（2026-11-24）。** 第一版夹具只数"校验请求发出去了"，没验证"提示出出来了"；而当时前端把接口返回的 `{ items }` 对象当成结论数组往下传，调度器发现不是数组就静默丢弃——请求照发、后端照答越界，界面上一条提示都没有，夹具和源码守卫式的单测却全是绿的。是真实数据测试（画面 → 等提示 → 没等到）把它抓出来的。所以第 21 组用 `validateVerdictOverride` 预先放一个越界结论，断言提示文案真的出现、并且撤回后再画一个合法的面不提示；`classificationEditorValidation.test.mjs` 里 `matchVerdicts` 的单测钉住对接方式。**数请求次数不等于验证了行为，涉及界面结果的地方必须断言看得见的结果。**

`geoview-editor-validation-smoke.cjs`（2026-11-25）回归编辑期校验的异常处理与合并 / 简化的原子性，共 14 组，每个场景都断言看得见的结果（提示文案、工具区的校验状态条、画布几何、撤销栈）：

- **校验的五种状态**：后端回越界 → 提示与状态条同时出现，删掉这个面后状态条清掉；请求在途 → 「校验中」；断网、HTTP 500、HTTP 404、响应格式异常、请求 15 秒超时 → 状态条为「未确认」，提示写明具体原因，不弹错位的越界提示；继续编辑、校验成功后恢复。
- **过期结论**：同一个面连续改两次，前一次几何的越界结论晚到，不提示、不改状态；校验期间撤销，晚到的结论不提示，重做后重新校验；校验期间切换成果，旧成果的结论不落到新成果上。
- **保存与校验同时发生**：保存成功后晚到的结论作废；校验未确认时保存照发，由后端裁定（422 指明第几个面）。
- **合并 / 简化的原子性**：HTTP 500、响应格式异常时画布与撤销栈逐值不变；简化在途时继续拖顶点，这个面不套用结果；没改过的面不重复提交。

这个夹具写的过程中抓到两件事，都记在这里：

1. **组件里的 `new Map()` 构造的是地图**（我的回归，已修）。组件顶部 `import { Map } from 'maplibre-gl'`，在组件里写了一个用 `new Map()` 的辅助函数，撤销走到一半抛 `reading 'canvasContextAttributes'`，画布不复原。纯逻辑模块里的同类函数没有这个名字遮蔽，所以单测全绿；是顶点防护夹具第 21 组的「撤回越界的面后图斑数应复原」报的红。需要内置 Map / Set 的逻辑一律放在纯逻辑模块里，组件里有守护测试。
2. **顶点拖动有约 12 像素的死区（既有行为，本轮未改）**。实测位移在 (10, 6) 像素以内不被识别——面原地不动并退出顶点模式；(12, 7) 以上才生效，且顶点会比指针多移约 3–5 像素。上一轮的构建上数值完全相同，不是本轮引入的。已登记，见交付报告的「剩余技术债务」。

夹具自身的几个坑：刚画完的面本来就处于选中态，直接再点它会进入顶点模式（要删它得先 Esc 清掉选择再单击）；保存 422 时编辑器会把地图放大定位到出错的面，之后按固定经纬度取屏幕坐标之前要复位视图；合并 / 简化成功后选择会被清空，「等按钮空闲」不能要求按钮可用。

写这类地图脚本踩过的四个坑（键盘事件只认画布焦点、浮层吞掉地图点击、重叠图斑点击选中的是最上面那个、消息框淡入完成前截图是空的）记在 `docs/testing-playbook.md` 技巧 33。

前提：启动对应前端或本地生产构建预览，具备独立 Playwright 安装及其 Chromium。GeoView 预览使用项目既有 `VUE_APP_BACKEND_PORT` 环境配置，否则 API URL 不合法。测试提供鉴权和业务 HTTP fixture；不能把这些页面测通当作真实后端/GPU测通。

从仓库根目录运行（PowerShell；路径换成自己的独立安装/输出目录）：

```powershell
$env:PLAYWRIGHT_PACKAGE='D:/Temp/YunNan-visual-audit-20261009/node_modules/playwright'
$env:PLAYWRIGHT_BROWSERS_PATH='D:/Temp/YunNan-visual-audit-20261009/browsers'
$env:GUI_AUDIT_OUTPUT='D:/Temp/YunNan-browser-results'
$env:MINER_UI_URL='http://127.0.0.1:4501'
$env:GEOVIEW_UI_URL='http://127.0.0.1:4502'
node tests/browser/liquid-glass-smoke.cjs
node tests/browser/geoview-glass-smoke.cjs
node tests/browser/geoview-entry-smoke.cjs
```

没有新增仓库依赖。可用 `AUDIT_BROWSER_EXECUTABLE` 指定测试 Chromium。脚本总在 finally 关闭本次浏览器，不启动服务或系统安装。跨标签草稿、几何检查、拆分三个夹具自带本地应答服务，要加载 express；它是 Miner 的依赖，从仓库根目录直接跑解析不到，需用 `EXPRESS_PACKAGE` 指到 `miner/node_modules/express`。

Miner 侧栏 2026-10-26 起收敛为 3 个主入口加"更多工具"折叠组；2026-12-01 起第三项是本系统的「智能解译」，折叠组剩 5 个工具入口。脚本导航循环只走工具入口（5×6=30 次），「智能解译」在主入口里点；矿山详情默认停在「地物分类」，要看 NDVI 趋势图先点 NDVI 页签。`liquid-glass-smoke.cjs` 与 `imagery-clip-map-smoke.cjs` 都带请求白名单：页面自身来源之外的请求一律中止，不会碰到真实服务。展开折叠组按 `aria-expanded` 当前状态操作。`GUI_NAVIGATION_ONLY=1` 仅做相同 fixture/1440×1000/36 次导航的性能采样，关闭录像和 trace，以免截图编码改变测量；保留 rAF 帧间隔、longtask、页面可见性和 CDP 任务/布局/脚本时长。可切换 `MINER_UI_URL` 对比两个生产构建。`GUI_DISABLE_BLUR=1` 仅在采样浏览器临时关闭模糊，`GUI_REDUCED_MOTION=1` 使用减少动态效果，用于诊断，不修改项目样式。完整验收前清除这些诊断变量。

GeoView 分别记录首次切换和已加载页面切换。dirty 编辑点重新加载会双向验证丢弃确认框（取消保留编辑 / 确认丢弃后重载），确认框未出现即验收失败（P1-7 修复后的守护断言）。所有未知 API 返回 404 并使验收失败。

必须结合截图/录像判断渲染与过渡；本机采样不代表客户设备、浏览器组合或真实影像规模。

首帧脚本阻断 JS 下载，再延迟会话响应，分别截图检查脚本加载前、会话等待及就绪画面；旧蓝色启动页必须不存在，背景必须使用平台的浅色。

Miner 完整验收另覆盖 km² 换算、统计图、矿山详情标签连续切换、移动端变化矩阵、趋势 CSV 下载及减少动态效果下的真实按压。可设置 `GUI_PLATFORM_HANDOFF=1` 验收实际点击「解译平台」后浏览器后退：测试 Miner 构建使用既有 `VITE_GEOVIEW_URL=http://127.0.0.1:4502/segmentation`，GeoView 预览使用 `VUE_APP_BACKEND_PORT=9500`、`VUE_APP_MINER_URL=http://127.0.0.1:4501`，只用于隔离预览，不改部署配置。
