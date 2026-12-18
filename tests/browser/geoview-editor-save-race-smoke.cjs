// 保存竞态回归（2026-10-31 审计 P1）：保存请求在途时产生的本地编辑不得被
// 响应静默覆盖。HTTP fixture 只在测试浏览器内拦截，不写真实项目数据。
// 保存流程（第二批起）：先 geometry/topology-check 只读检查，再带指纹走 revisions/checked；
// 旧 POST …/revisions 不再由编辑器使用，本夹具不提供，回退到旧路径会直接失败。
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const { chromium } = require(process.env.PLAYWRIGHT_PACKAGE || 'playwright');

const baseUrl = process.env.GEOVIEW_UI_URL || 'http://127.0.0.1:4402';
const out = process.env.GUI_AUDIT_OUTPUT || path.join(os.tmpdir(), 'yunnan-editor-save-race');
const checks = [], errors = [], missing = [], consoleErrors = [], failedRequests = [];
const classes = ['草地', '林地', '建筑', '道路', '裸地', '水体'].map((name, index) => ({ class_code: index, class_name_zh: name, class_name: ['grassland','forest','building','road','bareground','water'][index] }));
const initialFeatureCollection = {
  type: 'FeatureCollection',
  features: [{
    type: 'Feature',
    id: 'auto-1',
    properties: { class_code: 1, class_name: 'forest', feature_id: 'auto-142-1' },
    geometry: { type: 'Polygon', coordinates: [[[102.70, 25.05], [102.72, 25.05], [102.72, 25.07], [102.70, 25.07], [102.70, 25.05]]] },
  }],
};
let serverRevision = 0;
let manualSeq = 0;
const pendingSaves = [];
const savePayloads = [];
const savedVersions = [];
const submittedClientIds = new Set(); // 已提交过的 client-*（断链断言基准）
let validateRequests = 0; // 编辑期几何校验请求（geometry/validate）的次数
const topologyChecks = []; // 保存前只读几何检查（geometry/topology-check）的请求体
const pendingChecks = [];  // 挂起的几何检查响应（用例 d：检查期间继续编辑）
let holdChecks = false;    // 为 true 时几何检查响应挂起，等测试显式放行
const topologyFingerprint = 'f'.repeat(64);
const clientToOfficial = new Map();   // 服务端分配映射（正式 ID 断言用）

// 等待一个保存请求进入挂起状态（route handler 已捕获请求体）
async function waitForPendingSave(timeoutMs = 5000) {
  const deadline = Date.now() + timeoutMs;
  while (pendingSaves.length === 0) {
    if (Date.now() > deadline) throw new Error('保存请求未在时限内到达 fixture');
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  return pendingSaves[pendingSaves.length - 1].payload;
}

// 放行最早挂起的保存响应
function releaseSave() {
  const pending = pendingSaves.shift();
  assert.ok(pending, '没有挂起的保存响应可放行');
  pending.resolve();
}

// 等待一个几何检查请求进入挂起状态，返回其请求体
async function waitForPendingCheck(timeoutMs = 5000) {
  const deadline = Date.now() + timeoutMs;
  while (pendingChecks.length === 0) {
    if (Date.now() > deadline) throw new Error('几何检查请求未在时限内到达 fixture');
    await new Promise(resolve => setTimeout(resolve, 50));
  }
  return topologyChecks[topologyChecks.length - 1];
}

// 放行最早挂起的几何检查响应
function releaseCheck() {
  const pending = pendingChecks.shift();
  assert.ok(pending, '没有挂起的几何检查响应可放行');
  pending.resolve();
}

// 用绘制控件画一个闭合面：依次点击各顶点，最后一点双击结束
async function drawPolygonAt(page, points) {
  await page.locator('.mapbox-gl-draw_polygon').click();
  for (const [index, [dx, dy]] of points.entries()) {
    if (index === points.length - 1) await dblClickCanvasAt(page, dx, dy);
    else await clickCanvasAt(page, dx, dy);
  }
}

// 等保存按钮恢复可点（saving 复位、loading 结束）
async function waitForSaveReady(page) {
  await page.waitForFunction(() => {
    const save = [...document.querySelectorAll('.editor-toolbar button')]
      .find(node => node.textContent.includes('保存新版本'));
    return save && !save.disabled && !save.classList.contains('is-loading');
  }, null, { timeout: 5000 });
}

async function clickCanvasAt(page, dx, dy) {
  const canvas = page.locator('.classification-map canvas');
  const box = await canvas.boundingBox();
  await page.mouse.click(box.x + box.width / 2 + dx, box.y + box.height / 2 + dy);
}

async function dblClickCanvasAt(page, dx, dy) {
  const canvas = page.locator('.classification-map canvas');
  const box = await canvas.boundingBox();
  await page.mouse.dblclick(box.x + box.width / 2 + dx, box.y + box.height / 2 + dy);
}

async function main() {
  await fs.mkdir(out, { recursive: true });
  const browser = await chromium.launch({ headless: false, executablePath: process.env.AUDIT_BROWSER_EXECUTABLE });
  const context = await browser.newContext({ reducedMotion: 'no-preference', viewport: { width: 1440, height: 1000 } });
  await context.route('**/api/**', async route => {
    const request = route.request();
    const url = new URL(request.url());
    const endpoint = url.pathname;
    const headers = { 'Access-Control-Allow-Origin': baseUrl, 'Access-Control-Allow-Credentials': 'true', 'Access-Control-Allow-Headers': 'content-type', 'Access-Control-Allow-Methods': 'GET, POST, OPTIONS' };
    if (request.method() === 'OPTIONS') { await route.fulfill({ status: 204, headers }); return; }
    let data;
    if (endpoint === '/api/auth/session') data = { authenticated: true, username: '视觉测试管理员' };
    else if (endpoint.endsWith('/classification-results/142')) {
      data = {
        result_id: 142, project_id: 42, mine_fid: 1, year: 2024,
        vector_status: 'ready', current_revision_no: serverRevision,
        classes, current_feature_collection: initialFeatureCollection,
      };
    } else if (request.method() === 'GET' && endpoint.endsWith('/classification-results/142/source-imagery')) {
      data = { available: false, reason: '测试夹具无当年影像' };
    } else if (request.method() === 'GET' && endpoint.endsWith('/classification-results/142/revisions')) {
      data = { revisions: [{ revision_no: serverRevision, source: 'auto', feature_count: initialFeatureCollection.features.length, created_at: '2026-10-09T10:00:00Z' }] };
    } else if (request.method() === 'POST' && endpoint.endsWith('/classification-results/142/geometry/validate')) {
      // 编辑完成后的几何校验（2026-11-24 起走后端几何引擎）。fixture 不实现任何几何算法：
      // 这个夹具里画的面都在矿山边界内，固定回「合法」，只核对请求体形状（只带几何本身）。
      // 注意：本夹具每次都是画完 200ms 防抖窗口内就点保存并很快放行响应，保存响应会先把画布上的面
      // 换掉，待校验的面随之作废，所以这里收到的请求常常是 0 次——这是预期行为（保存进去的内容
      // 已由服务端校验），不在此断言次数。「画面 / 改顶点后确实发出校验请求」由
      // geoview-editor-vertex-guard-smoke.cjs 断言（那里每次操作后都停留观察）
      const body = JSON.parse(request.postData() || '{}');
      assert.ok(Array.isArray(body.geometries) && body.geometries.length >= 1, 'geometry/validate 的请求体应是 geometries 数组');
      body.geometries.forEach(geometry => assert.deepEqual(
        Object.keys(geometry).sort(), ['coordinates', 'type'], 'geometry/validate 只能带几何本身',
      ));
      validateRequests += 1;
      data = { items: body.geometries.map(() => ({ ok: true })) };
    } else if (request.method() === 'POST' && endpoint.endsWith('/classification-results/142/geometry/topology-check')) {
      // 保存前的只读几何检查（第二批起每次保存先过这一步，再带指纹走 revisions/checked）。
      // fixture 不算几何：固定回「检查完成、无重叠、覆盖未减少」，于是不弹确认框、直接进入
      // 下面的保存闸门，原有用例的时序保持不变。检查请求体与随后的受检保存是否对得上在此核对。
      const body = JSON.parse(request.postData() || '{}');
      assert.ok(Number.isInteger(body.base_revision_no) && body.feature_collection?.type === 'FeatureCollection',
        'geometry/topology-check 的请求体应带 base_revision_no 与 feature_collection');
      topologyChecks.push(body);
      if (holdChecks) await new Promise(resolve => pendingChecks.push({ resolve }));
      data = { complete: true, fingerprint: topologyFingerprint, overlaps: [], coverage: { lost_area_m2: 0, gained_area_m2: 0 } };
    } else if (request.method() === 'POST' && endpoint.endsWith('/classification-results/142/revisions/checked')) {
      // 保存挂起闸门：请求体先入库，等测试显式放行，模拟慢响应/晚到响应
      const payload = JSON.parse(request.postData() || '{}');
      // 受检保存必须带上一步检查返回的指纹，并与检查的是同一份画布
      assert.equal(payload.topology_fingerprint, topologyFingerprint, '受检保存必须携带几何检查返回的指纹');
      assert.deepEqual(topologyChecks[topologyChecks.length - 1].feature_collection, payload.feature_collection,
        '受检保存提交的画布应与几何检查的画布一致');
      assert.equal(payload.confirm_new_overlap, false, '检查结果无新增重叠时不应声明已确认新增重叠');
      savePayloads.push(payload);
      // 竞态 ID 同步断言（2026-10-31 复审 P2）：client-* 一经提交（服务端已
      // 为其分配正式 ID），任何后续提交不得再次出现——否则服务端把同一面当
      // 新面再分配一个 manual-*，旧版本 ID 断裂，跨版本追踪被破坏
      const submittedClients = (payload.feature_collection?.features || [])
        .map(feature => feature.properties?.feature_id)
        .filter(id => typeof id === 'string' && id.startsWith('client-'));
      const resubmitted = submittedClients.filter(id => submittedClientIds.has(id));
      assert.deepEqual(resubmitted, [], `已提交过的 client-* 不得再次提交: ${resubmitted.join(' ,')}`);
      submittedClients.forEach(id => submittedClientIds.add(id));
      await new Promise(resolve => pendingSaves.push({ payload, resolve }));
      serverRevision += 1;
      // 模拟真实服务端规范化（classification_results.py _validate_save_payload）：
      // 按提交顺序逐要素处理、几何不变形；既有 ID 保留，client-*/缺省分配新
      // manual-<rid>-<序号>；原样回显会掩盖前端 ID 同步缺陷
      const normalized = {
        type: 'FeatureCollection',
        features: (payload.feature_collection?.features || []).map((feature) => {
          let featureId = feature.properties?.feature_id;
          if (typeof featureId !== 'string' || !featureId || featureId.startsWith('client-')) {
            featureId = `manual-142-${manualSeq += 1}`;
            if (feature.properties?.feature_id) clientToOfficial.set(feature.properties.feature_id, featureId);
          }
          return {
            type: 'Feature',
            properties: { feature_id: featureId, class_code: feature.properties?.class_code },
            geometry: feature.geometry,
          };
        }),
      };
      savedVersions.push(normalized);
      await route.fulfill({
        headers,
        json: { code: 0, success: true, data: { feature_collection: normalized, current_revision_no: serverRevision } },
      });
      return;
    } else { missing.push(endpoint); await route.fulfill({ status: 404, headers, json: { success: false, code: 1, msg: '未提供测试 fixture' } }); return; }
    await route.fulfill({ headers, json: { code: 0, success: true, data, count: Array.isArray(data) ? data.length : 0 } });
  });
  const page = await context.newPage();
  await page.bringToFront();
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') consoleErrors.push({ text: message.text(), location: message.location() }); });
  page.on('requestfailed', request => failedRequests.push({ url: request.url(), error: request.failure()?.errorText }));
  const settle = () => page.evaluate(async () => {
    for (let pass = 0; pass < 2; pass++) {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      await Promise.all(document.getAnimations().filter(animation => animation.effect?.getTiming().iterations !== Infinity).map(animation => animation.finished.catch(() => {})));
    }
  });
  const saveButton = page.getByRole('button', { name: '保存新版本', exact: true });
  const savedNotice = page.locator('.toolbar-state', { hasText: '当前版本已保存' });
  const dirtyNotice = page.locator('.toolbar-state', { hasText: '存在未保存编辑' });
  try {
    await page.goto(`${baseUrl}/classification-results/editor?project_id=42&result_id=142`);
    await page.locator('.classification-map canvas').waitFor();
    await page.locator('.mapbox-gl-draw_polygon').waitFor();
    await page.locator('.class-option').first().waitFor();
    await settle();

    // ── 用例 a：保存挂起期间改类入口冻结，改类不发生 ──
    await clickCanvasAt(page, 0, 0);
    await page.locator('.selection-count').waitFor();
    await page.locator('.class-option').nth(2).click();
    await dirtyNotice.waitFor();
    await saveButton.click();
    let payload = await waitForPendingSave();
    assert.equal(payload.base_revision_no, 0, '首次保存应基于初始版本号');
    const disabledStates = await page.locator('.class-option').evaluateAll(els => els.map(el => el.disabled));
    assert.ok(disabledStates.length >= 6 && disabledStates.every(state => state === true), '保存在途时改类按钮必须全部禁用');
    releaseSave();
    await savedNotice.waitFor();
    await page.locator('.el-message', { hasText: '已保存为 V1' }).waitFor();
    assert.equal(savePayloads[0].feature_collection.features[0].properties.class_code, 2, '首次保存应提交改类后的建筑');
    checks.push('用例a：保存挂起期间改类按钮全部禁用，放行后正常成功提示');

    // ── 用例 b：提交里含新面（client-*）的保存挂起期间又画一个面，响应后
    //    正式 ID 同步、两个面都可再次保存 ──
    // 先画一个新面（保存前完成，提交里含待分配 ID 的 client-*）
    await page.locator('.mapbox-gl-draw_polygon').click();
    await clickCanvasAt(page, -80, -100);
    await clickCanvasAt(page, 60, -90);
    await clickCanvasAt(page, 20, -50);
    await dblClickCanvasAt(page, -30, -60);
    await dirtyNotice.waitFor();
    await saveButton.click();
    await waitForPendingSave(); // v2 提交含 client-* 新面
    // 保存挂起期间通过绘制控件再画一个面（改类按钮已被 saving 冻结；
    // 绘制控件不冻结，由代次+快照双比对兜底）
    await page.locator('.mapbox-gl-draw_polygon').click();
    await clickCanvasAt(page, -60, 30);
    await clickCanvasAt(page, 50, 20);
    await clickCanvasAt(page, 30, 70);
    await dblClickCanvasAt(page, -20, 60);
    releaseSave(); // 放行 v2：服务端为提交里的新面分配正式 ID，竞态分支须同步
    await page.locator('.el-message--warning', { hasText: '保存期间又有新的修改' }).waitFor();
    await dirtyNotice.waitFor();
    await waitForSaveReady(page);
    // 再次保存：必须携带已提交面的正式 ID 而非原 client-*，且包含挂起期间的新面
    await saveButton.click();
    payload = await waitForPendingSave();
    assert.equal(payload.base_revision_no, 2, '再次保存必须使用竞态分支更新后的版本号');
    assert.equal(payload.feature_collection.features.length, 3, '再次保存必须包含既有面+已同步新面+挂起期间新面');
    // 竞态 ID 同步（2026-10-31 复审 P2）：提交里已获正式 manual-* ID 的面，
    // 再次保存必须提交正式 ID——提交原 client-* 会被服务端当新面再分配，
    // 旧版本 ID 断裂（POST handler 的 resubmitted 断言兜底抓同一问题）
    const bNewClientId = savePayloads[1].feature_collection.features
      .map(feature => feature.properties?.feature_id)
      .find(id => typeof id === 'string' && id.startsWith('client-'));
    const bOfficialId = clientToOfficial.get(bNewClientId);
    assert.ok(bOfficialId, '首次保存应为提交中的新面分配正式 ID');
    assert.ok(!payload.feature_collection.features.some(feature => feature.properties.feature_id === bNewClientId), '再次保存不得再提交首次已提交过的 client-*');
    assert.ok(payload.feature_collection.features.some(feature => feature.properties.feature_id === bOfficialId), '再次保存必须携带服务端分配的正式 ID');
    releaseSave();
    await savedNotice.waitFor();
    await page.locator('.el-message', { hasText: '已保存为 V3' }).waitFor();
    assert.ok(savedVersions[2].features.some(feature => feature.properties.feature_id === bOfficialId), 'v3 响应保留正式 ID');
    checks.push('用例b：提交里的新面获正式 ID 并同步到画布/历史，挂起期间新面保留，再次保存 3 个面无 ID 断链');

    // ── 用例 c：未结束手势（绘制中不闭合，draw.update 未发出、代次未变），
    //    放行响应时快照比对必须兜底保留画布 ──
    await clickCanvasAt(page, 0, 0);
    await page.locator('.selection-count').waitFor();
    await page.locator('.mapbox-gl-draw_trash').click();
    await dirtyNotice.waitFor();
    await saveButton.click();
    await waitForPendingSave();
    // 绘制 2 点不闭合：半成品已在 draw store 中（快照已变），但 draw.create
    // 尚未发出（代次未变）——正是代次漏掉、快照比对兜底的场景
    await page.locator('.mapbox-gl-draw_polygon').click();
    await clickCanvasAt(page, -70, 40);
    await clickCanvasAt(page, 50, 30);
    releaseSave(); // 放行第 4 次保存（服务端 V4）
    await page.locator('.el-message--warning', { hasText: '保存期间又有新的修改' }).waitFor();
    await dirtyNotice.waitFor();
    await waitForSaveReady(page);
    // 完成绘制：第 3 点 + 双击闭合（若响应覆盖过画布，此处将无法完成）
    await clickCanvasAt(page, 40, 90);
    await dblClickCanvasAt(page, -20, 80);
    await saveButton.click();
    payload = await waitForPendingSave();
    assert.equal(payload.base_revision_no, 4, '完成绘制后的保存必须使用 V4 基线');
    assert.equal(payload.feature_collection.features.length, 3, '删除 1 画 1 后再次保存应包含 3 个面（v3 的 3 面删 1 画 1）');
    const cNewClientId = savePayloads[4].feature_collection.features
      .map(feature => feature.properties?.feature_id)
      .find(id => typeof id === 'string' && id.startsWith('client-'));
    assert.ok(cNewClientId, 'v5 提交应包含完成绘制的新面（client-* 首次提交）');
    releaseSave();
    await savedNotice.waitFor();
    await page.locator('.el-message', { hasText: '已保存为 V5' }).waitFor();
    // 跨版本 ID 稳定（2026-10-31 复审 P2）：删除后的 v4 与完成新面后的 v5 中，
    // 既有正式 ID 全部保留、新面获得新 ID——整个竞态过程无 ID 断裂
    assert.ok(!savedVersions[3].features.some(feature => feature.properties.feature_id === 'auto-142-1'), '用户删除的 auto-142-1 不应出现在 v4');
    assert.ok(savedVersions[3].features.some(feature => feature.properties.feature_id === bOfficialId), 'v4 保留既有正式 ID');
    assert.ok(savedVersions[4].features.some(feature => feature.properties.feature_id === bOfficialId), 'v5 仍保留既有正式 ID');
    assert.ok(clientToOfficial.get(cNewClientId), 'v5 应为完成绘制的新面分配新的正式 ID');
    checks.push('用例c：绘制中未闭合手势放行响应由快照比对兜底保留，完成后再次保存提交 3 个面');

    // ── 用例 d（第二批）：几何检查在途时又画完一个面，检查响应到达后不得继续提交保存 ──
    // 受检保存比旧流程多一步「先检查、再保存」。检查期间画布变了，前端必须放弃这次保存
    // （不发 revisions/checked）并提示重新保存，画布上的修改原样保留
    await drawPolygonAt(page, [[-90, 60], [10, 120], [90, 70], [0, 150]]);
    await dirtyNotice.waitFor();
    holdChecks = true;
    await saveButton.click();
    const heldCheck = await waitForPendingCheck();
    assert.equal(heldCheck.base_revision_no, 5, '几何检查应基于当前版本 V5');
    assert.equal(heldCheck.feature_collection.features.length, 4, '几何检查应带上刚画的面');
    await drawPolygonAt(page, [[-90, -150], [10, -170], [90, -130], [0, -110]]);
    releaseCheck();
    await page.locator('.el-message--warning', { hasText: '检查期间画布已改变' }).waitFor();
    await waitForSaveReady(page);
    assert.equal(savePayloads.length, 5, '检查期间画布改变后不得再提交受检保存');
    holdChecks = false;
    await saveButton.click();
    payload = await waitForPendingSave();
    assert.equal(payload.base_revision_no, 5, '重新保存仍应基于 V5（上一次没有写入）');
    assert.equal(payload.feature_collection.features.length, 5, '重新保存应包含检查期间画的面');
    releaseSave();
    await savedNotice.waitFor();
    await page.locator('.el-message', { hasText: '已保存为 V6' }).waitFor();
    checks.push('用例d：几何检查在途时画完的面保留在画布上，检查响应到达后放弃本次保存并提示重新保存，重新保存写入 5 个面');

    assert.deepEqual(errors, [], '浏览器运行时异常');
    assert.deepEqual([...new Set(missing)], [], '未经 fixture 覆盖的 API');
    await fs.writeFile(path.join(out, 'save-race-results.json'), JSON.stringify({
      scope: '可见Chromium+HTTP fixture；验证保存竞态行为，不代表真实后端/GPU',
      browser: browser.version(), checks, validateRequests, topologyChecks: topologyChecks.length, savePayloads, errors, missing, consoleErrors, failedRequests,
    }, null, 2));
    console.log(JSON.stringify({ checks: checks.length, errors, missing, consoleErrors, failedRequests, out }, null, 2));
  } catch (error) {
    await page.screenshot({ path: path.join(out, 'save-race-failure.png') });
    await fs.writeFile(path.join(out, 'save-race-failure.json'), JSON.stringify({ checks, error: error.message, errors, missing, savePayloads }, null, 2));
    throw error;
  } finally {
    await context.close();
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
