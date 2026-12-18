import assert from 'node:assert/strict';
import test from 'node:test';
import express from 'express';

import { createProjectRoutes } from '../routes/projects.js';
import { projectApi } from '../services/projectBackend.js';

// 回收站三路由的转发契约（2026-12-03 删除功能补全）。夹具与 projectRouteParamErrors.test.js 同构
// （projectRoutes.test.js 含字面 NUL 字节被 git 视为二进制，改动无法评审，故不往里加）。

// 必须在替换 global.fetch 之前捕获：测试自身访问本地 express 服务始终用真实 fetch
const realFetch = global.fetch;
// BFF 出站地址（projectBackend.js 的默认 GEOVIEW_BACKEND_URL）
const UPSTREAM_ORIGIN = (process.env.GEOVIEW_BACKEND_URL || 'http://localhost:5008').replace(/\/$/, '');
const deleteRequest = { method: 'DELETE', headers: { cookie: 'session=x' } };
const postJson = { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' };
const getRequest = { method: 'GET', headers: { cookie: 'session=x' } };

async function withServer(handler, requestPath, options) {
  const app = express();
  app.use(express.json({ limit: '20mb' }));
  app.use('/api/projects', handler);
  const server = await new Promise((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
  const { port } = server.address();
  try {
    return await realFetch(`http://127.0.0.1:${port}/api/projects${requestPath}`, options);
  } finally {
    await new Promise((resolve, reject) => server.close((err) => (err ? reject(err) : resolve())));
  }
}

function stubUpstreamFetch(respond = () => new Response(
  JSON.stringify({ success: true, code: 0, data: { upstream: true } }),
  { status: 200, headers: { 'content-type': 'application/json' } },
)) {
  const original = global.fetch;
  const calls = [];
  global.fetch = async (url, options) => {
    calls.push({ method: options?.method, url: String(url) });
    return respond(url, options);
  };
  return { calls, restore() { global.fetch = original; } };
}

test('GET /trash 命中回收站清单而不是项目详情，cookie 透传、上游状态与响应体原样返回', async () => {
  const calls = [];
  const trashBody = {
    success: true,
    code: 0,
    data: { count: 1, items: [{ id: 55, name: 'test', status: 'draft', deleted_at: '2026-12-03T10:00:00Z' }] },
  };
  const router = createProjectRoutes({
    projectApi: {
      async listTrashProjects(cookie) {
        calls.push({ cookie });
        return { status: 200, body: trashBody };
      },
      async getProjectDetail(projectId) {
        calls.push({ getProjectDetail: projectId });
        return { status: 404, body: { success: false, code: 1, msg: '项目不存在' } };
      },
    },
  });

  const response = await withServer(router, '/trash', getRequest);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), trashBody);
  assert.deepEqual(calls, [{ cookie: 'session=x' }], 'trash 不得落进 /:projectId 被当成项目 id');

  const upstream = stubUpstreamFetch();
  try {
    const relayed = await withServer(createProjectRoutes(), '/trash', getRequest);
    assert.equal(relayed.status, 200);
    assert.deepEqual(await relayed.json(), { success: true, code: 0, data: { upstream: true } });
    assert.deepEqual(upstream.calls, [{ method: 'GET', url: `${UPSTREAM_ORIGIN}/api/projects/trash` }]);
  } finally {
    upstream.restore();
  }
});

test('POST /:id/undelete 与 DELETE /:id/purge：透传 id 与 cookie，上游 409（已彻底删除 / 未在回收站）原样回给浏览器', async () => {
  const calls = [];
  const conflict = { success: false, code: 1, msg: '该项目已彻底删除，不能恢复' };
  const router = createProjectRoutes({
    projectApi: {
      async undeleteProject(projectId, cookie) {
        calls.push({ method: 'undeleteProject', projectId, cookie });
        return { status: 409, body: conflict };
      },
      async purgeProject(projectId, cookie) {
        calls.push({ method: 'purgeProject', projectId, cookie });
        return { status: 200, body: { success: true, code: 0, data: { id: projectId, purged: true } } };
      },
    },
  });

  const restored = await withServer(router, '/55/undelete', {
    method: 'POST', headers: { 'content-type': 'application/json', cookie: 'session=route-test' }, body: '{}',
  });
  assert.equal(restored.status, 409);
  assert.deepEqual(await restored.json(), conflict);

  const purged = await withServer(router, '/55/purge', {
    method: 'DELETE', headers: { cookie: 'session=route-test' },
  });
  assert.equal(purged.status, 200);
  assert.deepEqual(await purged.json(), { success: true, code: 0, data: { id: '55', purged: true } });
  assert.deepEqual(calls, [
    { method: 'undeleteProject', projectId: '55', cookie: 'session=route-test' },
    { method: 'purgeProject', projectId: '55', cookie: 'session=route-test' },
  ]);

  // 真实 service：各自恰好一次发往对应端点，undelete 不带业务请求体
  const upstream = stubUpstreamFetch();
  try {
    const router2 = createProjectRoutes();
    assert.equal((await withServer(router2, '/55/undelete', postJson)).status, 200);
    assert.equal((await withServer(router2, '/55/purge', deleteRequest)).status, 200);
    assert.deepEqual(upstream.calls, [
      { method: 'POST', url: `${UPSTREAM_ORIGIN}/api/projects/55/undelete` },
      { method: 'DELETE', url: `${UPSTREAM_ORIGIN}/api/projects/55/purge` },
    ]);
  } finally {
    upstream.restore();
  }
});

test('回收站路由的非法 project id：400 且不触达 projectApi、不向上游发请求', async () => {
  const calls = [];
  const recorder = new Proxy({}, {
    get: (_target, property) => (...args) => { calls.push({ method: String(property), args }); },
  });
  const router = createProjectRoutes({ projectApi: recorder });
  const upstream = stubUpstreamFetch();
  try {
    for (const [options, path] of [
      [postJson, '/abc/undelete'],
      [postJson, '/0/undelete'],
      [deleteRequest, '/-1/purge'],
      [deleteRequest, '/1.5/purge'],
    ]) {
      const response = await withServer(router, path, options);
      assert.equal(response.status, 400, path);
      assert.deepEqual(await response.json(), { success: false, code: 1, msg: '项目参数不合法' });
    }
    assert.deepEqual(calls, []);
    assert.deepEqual(upstream.calls, []);
  } finally {
    upstream.restore();
  }
});

test('listTrashProjects / undeleteProject / purgeProject：真实 service 的出站方法与路径', async () => {
  const upstream = stubUpstreamFetch();
  try {
    await projectApi.listTrashProjects('session=x');
    await projectApi.undeleteProject('7', 'session=x');
    await projectApi.purgeProject('7', 'session=x');
    assert.deepEqual(upstream.calls, [
      { method: 'GET', url: `${UPSTREAM_ORIGIN}/api/projects/trash` },
      { method: 'POST', url: `${UPSTREAM_ORIGIN}/api/projects/7/undelete` },
      { method: 'DELETE', url: `${UPSTREAM_ORIGIN}/api/projects/7/purge` },
    ]);
  } finally {
    upstream.restore();
  }
});

test('undeleteProject / purgeProject：非法 id 发请求前抛 RouteParamError（400），不产生出站请求', async () => {
  const originalFetch = global.fetch;
  let called = 0;
  global.fetch = async () => { called += 1; throw new Error('should not be called'); };
  try {
    await assert.rejects(async () => projectApi.undeleteProject('abc', 'session=x'), /项目参数不合法/);
    await assert.rejects(async () => projectApi.undeleteProject('0', 'session=x'), /项目参数不合法/);
    await assert.rejects(async () => projectApi.purgeProject('../admin', 'session=x'), /项目参数不合法/);
    await assert.rejects(async () => projectApi.purgeProject('-1', 'session=x'), /项目参数不合法/);
    assert.equal(called, 0);
  } finally {
    global.fetch = originalFetch;
  }
});
