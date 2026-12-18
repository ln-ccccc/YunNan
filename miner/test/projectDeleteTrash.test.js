import assert from 'node:assert/strict';
import test from 'node:test';
import fs from 'node:fs';

import { createProjectWorkspaceApi } from '../src/projectWorkspace/projectWorkspaceApi.js';
import { ACTIVITY_LABELS } from '../src/projectWorkspace/projectWorkspaceViewModel.js';

const read = (relativePath) => fs.readFileSync(new URL(relativePath, import.meta.url), 'utf8');
const workspaceSource = read('../src/components/ProjectWorkspace.vue');
const overviewPanelSource = read('../src/components/projectWorkspace/ProjectOverviewPanel.vue');
const selectorSource = read('../src/components/projectWorkspace/ProjectSelector.vue');
const trashPanelSource = read('../src/components/projectWorkspace/ProjectTrashPanel.vue');
const imageryViewSource = read('../src/components/ImageryView.vue');

// 2026-12-03 使用人反馈：项目只能删已归档的、回收站只能靠管理员进目录人工恢复、
// 裁剪/切片出来的影像登记在界面上没有删除入口。以下为三处改动的守护用例。

test('工作台 api：回收站清单 / 恢复 / 彻底删除 / 删除影像登记 走对应的方法与路径', async () => {
  const calls = [];
  const http = {
    get(url, config) {
      calls.push({ method: 'get', url, config });
      return Promise.resolve({ data: { success: true, data: { items: [], count: 0 } } });
    },
    post(url, body) {
      calls.push({ method: 'post', url, body });
      return Promise.resolve({ data: { success: true, data: { id: 55 } } });
    },
    delete(url) {
      calls.push({ method: 'delete', url });
      return Promise.resolve({ data: { success: true, data: { id: 55, purged: true } } });
    },
  };
  const api = createProjectWorkspaceApi({ http, baseUrl: '' });

  const trash = await api.listTrashProjects();
  await api.undeleteProject(55);
  await api.purgeProject(55);
  await api.deleteDataset(10, 9);

  assert.deepEqual(trash, { items: [], count: 0 });
  assert.deepEqual(calls, [
    { method: 'get', url: '/api/projects/trash', config: undefined },
    { method: 'post', url: '/api/projects/55/undelete', body: {} },
    { method: 'delete', url: '/api/projects/55/purge' },
    { method: 'delete', url: '/api/projects/10/datasets/9' },
  ]);
});

test('工作台 api：回收站与删除登记的失败信封变成带后端原因的 Error（409 文案能到界面）', async () => {
  const http = {
    get: () => Promise.resolve({ data: { success: false, msg: '回收站读取失败' } }),
    post: () => Promise.resolve({ data: { success: false, msg: '该项目已彻底删除，不能恢复' } }),
    delete: () => Promise.resolve({ data: { success: false, msg: '数据集被推理任务引用，不能删除' } }),
  };
  const api = createProjectWorkspaceApi({ http });
  await assert.rejects(api.listTrashProjects(), /回收站读取失败/);
  await assert.rejects(api.undeleteProject(55), /该项目已彻底删除，不能恢复/);
  await assert.rejects(api.purgeProject(55), /数据集被推理任务引用，不能删除/);
});

test('详情页：删除按钮对活动项目也显示（不再只在 archived 分支里），不再写“仅对已归档项目可用”', () => {
  // 删除按钮前面不能有 v-else / v-if 生命周期条件
  const deleteButton = /<button class="danger-btn" type="button" :disabled="busy" @click="\$emit\('delete'\)">删除<\/button>/;
  assert.match(overviewPanelSource, deleteButton);
  assert.doesNotMatch(overviewPanelSource, /v-else>\s*<button class="ghost-btn"[^>]*>恢复<\/button>\s*<button class="danger-btn"/);
  assert.doesNotMatch(overviewPanelSource, /删除项目<\/button>/);
  assert.doesNotMatch(workspaceSource, /该操作仅对已归档项目可用/);
});

test('批量删除确认文案：活动项目直接进回收站，不再出现“仅已归档 / 须先归档”', () => {
  assert.doesNotMatch(workspaceSource, /仅已归档项目会被删除/);
  assert.doesNotMatch(workspaceSource, /须先归档"/);
  assert.match(workspaceSource, /活动\/归档项目都会移入回收站/);
  assert.match(workspaceSource, /可在「回收站」恢复或彻底删除/);
  assert.match(workspaceSource, /已移入回收站`/);
  assert.doesNotMatch(workspaceSource, /可人工恢复/);
});

test('详情页删除被拒（有进行中任务）：原因用提示框给出，不写进 overview.error 顶替整个详情面板', () => {
  const body = workspaceSource.slice(workspaceSource.indexOf('async function deleteProjectWithConfirm'), workspaceSource.indexOf('// ===== 回收站'));
  assert.match(body, /window\.alert\(messageFrom\(error, '项目删除失败'\)\)/);
  assert.doesNotMatch(body, /slices\.overview\.error/, '写进 overview.error 会让标题和「刷新详情」一起消失（r02 实测）');
});

test('回收站入口与面板：项目列表有「回收站」按钮，面板只有恢复/彻底删除两个动作且由工作台执行', () => {
  assert.match(selectorSource, /@click="\$emit\('open-trash'\)">回收站<\/button>/);
  assert.match(selectorSource, /'batch-archive', 'batch-delete', 'open-trash'\]/);
  assert.match(workspaceSource, /@open-trash="openTrash"/);
  assert.match(workspaceSource, /<ProjectTrashPanel[\s\S]*?v-model:open="trashUi\.open"[\s\S]*?@restore="restoreFromTrash"[\s\S]*?@purge="purgeFromTrash"[\s\S]*?\/>/);
  // 面板自身不发请求：只收 DTO、上抛动作
  assert.doesNotMatch(trashPanelSource, /axios|fetch\(/);
  assert.match(trashPanelSource, /@click="\$emit\('restore', item\)"/);
  assert.match(trashPanelSource, /@click="\$emit\('purge', item\)"/);
  assert.match(trashPanelSource, /@click="\$emit\('refresh'\)"/);
  // Esc 关闭，且卸载时摘掉窗口监听
  assert.match(trashPanelSource, /event\.key === 'Escape'/);
  assert.match(trashPanelSource, /onBeforeUnmount\(\(\) => window\.removeEventListener\('keydown', handleKeydown\)\)/);
  // 存储目录已不在回收站时如实提示
  assert.match(trashPanelSource, /item\.has_storage_directory === false/);
});

test('回收站恢复 / 彻底删除：调对接口、成功后从清单移除；彻底删除前明确提示不可恢复', () => {
  assert.match(workspaceSource, /await api\.undeleteProject\(item\.id\);\s*forgetTrashItem\(item\.id\);\s*\/\/[^\n]*\n\s*await loadProjects\(null\);/);
  assert.match(workspaceSource, /await api\.purgeProject\(item\.id\);\s*forgetTrashItem\(item\.id\);\s*statsPanelRef\.value\?\.fetchOverview\?\.\(\);/);
  const purgeConfirm = workspaceSource.slice(workspaceSource.indexOf('async function purgeFromTrash'), workspaceSource.indexOf('async function restoreProject()'));
  assert.match(purgeConfirm, /彻底删除项目「/);
  assert.match(purgeConfirm, /此操作不可恢复/);
  assert.match(purgeConfirm, /if \(!window\.confirm\(message\)\) return;/);
  // 进行中（busyId 未清）不重复提交
  assert.match(workspaceSource, /if \(!item\?\.id \|\| trashUi\.busyId !== null\) return;/);
});

test('活动项目事件：彻底删除在活动流水里有中文', () => {
  assert.equal(ACTIVITY_LABELS.PROJECT_PURGED, '彻底删除项目');
  assert.equal(ACTIVITY_LABELS.PROJECT_UNDELETED, '恢复已删除项目');
});

test('影像管理：每条已登记影像有「删除登记」，未登记文件（无 dataset_id）不出按钮，点按钮不触发行选中', () => {
  assert.match(imageryViewSource, /v-if="item\.dataset_id != null"[\s\S]*?@click\.stop="deleteRegistration\(item\)"/);
  assert.match(imageryViewSource, /\/api\/projects\/\$\{projectIdAtRequest\}\/datasets\/\$\{datasetId\}`/);
  // 删除前确认；文案按后端 deletes_file 判定区分是否连带删文件
  assert.match(imageryViewSource, /const isClipProduct = item\.deletes_file === true;/);
  assert.match(imageryViewSource, /文件会一并删除，不可恢复/);
  assert.match(imageryViewSource, /不删除服务器上的影像文件/);
  assert.match(imageryViewSource, /if \(!window\.confirm\(message\)\) return;/);
  // 失败原因（如被解译任务引用的 409）显示在清单上方，而不是顶替整张清单
  assert.match(imageryViewSource, /<h3>影像清单（\{\{ candidates\.length \}\}）<\/h3>\s*<p v-if="actionError" class="error-text">\{\{ actionError \}\}<\/p>/);
  assert.match(imageryViewSource, /actionError\.value = e\?\.response\?\.data\?\.msg \|\| e\?\.message \|\| '删除登记失败';/);
});
