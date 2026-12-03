import assert from 'node:assert/strict';
import test from 'node:test';

import { CHUNK_UPLOAD_THRESHOLD_BYTES } from '../src/utils/basemapChunking.js';
import { workspaceErrorMessage } from '../src/projectWorkspace/requestErrorMessage.js';
import { basemapUploadFailureMessage } from '../src/projectWorkspace/spatialUploadFeedback.js';

const networkError = { isAxiosError: true, code: 'ERR_NETWORK', message: 'Network Error' };

test('工作台错误文案：后端 msg → 请求层原因 → 本地说明 → 回退', () => {
  assert.equal(workspaceErrorMessage({ response: { status: 409, data: { msg: 'incoming/ 已存在同名底图，请重命名后重试' } } }, '底图上传失败'), 'incoming/ 已存在同名底图，请重命名后重试');
  assert.equal(workspaceErrorMessage(networkError, '底图上传失败'), '底图上传失败：网络连接中断');
  assert.equal(workspaceErrorMessage({ isAxiosError: true, code: 'ECONNABORTED', message: 'timeout of 15000ms exceeded' }, '登记影像失败'), '登记影像失败：请求超时');
  // axios 的英文原文不外露
  assert.equal(workspaceErrorMessage({ isAxiosError: true, response: { status: 500 }, message: 'Request failed with status code 500' }, '生成快照失败'), '生成快照失败');
  // 本地代码主动抛出的中文说明原样显示
  assert.equal(workspaceErrorMessage(new Error('底图 a.tif 无法规划分片（大小 0）'), '底图上传失败'), '底图 a.tif 无法规划分片（大小 0）');
  assert.equal(workspaceErrorMessage(undefined, '下载失败'), '下载失败');
});

test('分片上传中断：中文原因 + 续传指引', () => {
  const message = basemapUploadFailureMessage(networkError, CHUNK_UPLOAD_THRESHOLD_BYTES + 1);
  assert.equal(message, '底图上传中断（网络连接中断）；已上传的分片会保留，重新选择同一文件即可续传');
});

test('单发上传中断：中文原因，不提分片续传', () => {
  const message = basemapUploadFailureMessage(networkError, 1024);
  assert.equal(message, '底图上传中断（网络连接中断）；请检查网络后重新选择文件上传');
});

test('服务端拒绝或本地校验失败时沿用各自文案', () => {
  const rejected = { response: { status: 409, data: { msg: 'incoming/ 已存在同名底图，请重命名后重试' } } };
  assert.equal(basemapUploadFailureMessage(rejected, CHUNK_UPLOAD_THRESHOLD_BYTES + 1), 'incoming/ 已存在同名底图，请重命名后重试');
  assert.equal(basemapUploadFailureMessage(new Error('底图 a.tif 无法规划分片（大小 0）'), CHUNK_UPLOAD_THRESHOLD_BYTES + 1), '底图 a.tif 无法规划分片（大小 0）');
  assert.equal(basemapUploadFailureMessage({ isAxiosError: true, response: { status: 500 }, message: 'Request failed with status code 500' }, 1024), '底图上传失败');
});
