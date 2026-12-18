import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import zlib from 'node:zlib';
import express from 'express';
import { createTileRoutes, TRANSPARENT_TILE_PNG } from '../routes/tiles.js';

// 解开一张很小的 PNG（8 位、无隔行、每行过滤类型 0），返回 { width, height, pixels: [R,G,B,A,...] }。
// 只为核对兜底瓦片的透明度，不追求通用。
function decodeSmallPng(buffer) {
  assert.deepEqual([...buffer.subarray(0, 8)], [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a], '不是 PNG');
  let offset = 8;
  let header = null;
  const idat = [];
  while (offset < buffer.length) {
    const length = buffer.readUInt32BE(offset);
    const type = buffer.toString('latin1', offset + 4, offset + 8);
    const data = buffer.subarray(offset + 8, offset + 8 + length);
    if (type === 'IHDR') {
      header = { width: data.readUInt32BE(0), height: data.readUInt32BE(4), depth: data[8], colorType: data[9], interlace: data[12] };
    } else if (type === 'IDAT') {
      idat.push(data);
    } else if (type === 'IEND') {
      break;
    }
    offset += 12 + length;
  }
  assert.ok(header, '缺 IHDR');
  assert.equal(header.depth, 8);
  assert.equal(header.colorType, 6, '只支持 RGBA');
  assert.equal(header.interlace, 0);
  const channels = 4;
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const stride = header.width * channels;
  assert.equal(raw.length, (stride + 1) * header.height, 'PNG 数据长度不对');
  const pixels = [];
  for (let row = 0; row < header.height; row += 1) {
    const filter = raw[row * (stride + 1)];
    assert.equal(filter, 0, '只支持过滤类型 0');
    pixels.push(...raw.subarray(row * (stride + 1) + 1, (row + 1) * (stride + 1)));
  }
  return { ...header, pixels };
}

test('透明兜底瓦片：解码后确实是全透明的 1×1', () => {
  // 2026-12-02 生产走查：此前那段被广泛复制的"透明 PNG"其实是半透明蓝色像元（B=255、A=127），
  // 浏览器把 1×1 拉伸成整格——真实底图四个角的无影像区在地图上显示成大块蓝紫色
  const image = decodeSmallPng(TRANSPARENT_TILE_PNG);
  assert.equal(image.width, 1);
  assert.equal(image.height, 1);
  assert.deepEqual([...image.pixels], [0, 0, 0, 0]);
});

function makeApp(root) {
  const app = express();
  app.use('/tiles', createTileRoutes({ projectStorageRoot: root }));
  return app;
}

function listen(app) {
  return new Promise((resolve) => {
    const instance = app.listen(0, () => resolve(instance));
  });
}

async function get(server, urlPath) {
  const { port } = server.address();
  const response = await fetch(`http://127.0.0.1:${port}${urlPath}`);
  const body = Buffer.from(await response.arrayBuffer());
  return { status: response.status, body, cacheControl: response.headers.get('cache-control') };
}

test('项目瓦片路由：存在瓦片原样返回', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tiles-'));
  const xDir = path.join(root, 'projects', '1', 'tiles', '2', '9', '400');
  fs.mkdirSync(xDir, { recursive: true });
  fs.writeFileSync(path.join(xDir, '218.png'), Buffer.from([0x89, 0x50, 0x4e, 0x47, 1, 2, 3]));
  fs.writeFileSync(path.join(root, 'projects', '1', 'tiles', '2', '.active'), '');
  const server = await listen(makeApp(root));
  try {
    const r = await get(server, '/tiles/projects/1/2/9/400/218.png');
    assert.equal(r.status, 200);
    assert.deepEqual([...r.body.subarray(0, 4)], [0x89, 0x50, 0x4e, 0x47]);
    assert.equal(r.body[4], 1);
  } finally {
    server.close();
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('项目瓦片路由：锯齿边缺瓦片但 zoom 目录存在 → 200 透明 PNG + 缓存头', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tiles-'));
  const zoomDir = path.join(root, 'projects', '1', 'tiles', '2', '9', '400');
  fs.mkdirSync(zoomDir, { recursive: true });
  fs.writeFileSync(path.join(zoomDir, '217.png'), Buffer.from('png'));
  fs.writeFileSync(path.join(root, 'projects', '1', 'tiles', '2', '.active'), '');
  const server = await listen(makeApp(root));
  try {
    const r = await get(server, '/tiles/projects/1/2/9/400/999.png');
    assert.equal(r.status, 200);
    assert.deepEqual([...r.body.subarray(0, 4)], [0x89, 0x50, 0x4e, 0x47]);
    assert.deepEqual([...decodeSmallPng(r.body).pixels], [0, 0, 0, 0], '兜底瓦片必须是透明的');
    // 透明兜底只短缓存（2026-11-05 P2-1：钉 24h 会让重切后旧浏览器透明一天）
    assert.match(r.cacheControl || '', /max-age=60/);
  } finally {
    server.close();
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('项目瓦片路由：zoom 目录整体缺失 → 404（资源级异常不掩盖）', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tiles-'));
  fs.mkdirSync(path.join(root, 'projects', '1', 'tiles', '2'), { recursive: true });
  fs.writeFileSync(path.join(root, 'projects', '1', 'tiles', '2', '.active'), '');
  const server = await listen(makeApp(root));
  try {
    const r = await get(server, '/tiles/projects/1/2/12/3200/1700.png');
    assert.equal(r.status, 404);
  } finally {
    server.close();
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('项目瓦片路由：.active 缺失 → 404', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tiles-'));
  const zoomDir = path.join(root, 'projects', '1', 'tiles', '2', '9', '400');
  fs.mkdirSync(zoomDir, { recursive: true });
  const server = await listen(makeApp(root));
  try {
    const r = await get(server, '/tiles/projects/1/2/9/400/218.png');
    assert.equal(r.status, 404);
  } finally {
    server.close();
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test('项目瓦片路由：非数字路径段 → 400', async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'tiles-'));
  const server = await listen(makeApp(root));
  try {
    const r2 = await get(server, '/tiles/projects/abc/2/9/400/218.png');
    assert.equal(r2.status, 400);
  } finally {
    server.close();
    fs.rmSync(root, { recursive: true, force: true });
  }
});
