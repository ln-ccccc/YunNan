import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { createRequire } from 'node:module';
import { buildEditableFeatureCollection, buildAssignedFeatureIdMap, rewriteFeatureCollectionJson, SKETCH_MODE } from '../src/utils/classificationEditor.mjs';
import { createEditorHistory } from '../src/utils/classificationEditorHistory.mjs';
import { geometryKeysOf } from '../src/utils/classificationEditorValidation.mjs';

const require = createRequire(import.meta.url);
const { parse: parseSfc } = require('@vue/compiler-sfc');
const parser = require('@babel/parser');
const file = new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url);
const script = parseSfc(fs.readFileSync(file, 'utf8')).descriptor.script.content;
const ast = parser.parse(script, { sourceType: 'module' });
let code = script;
for (const node of ast.program.body.toReversed()) {
  if (node.type === 'ImportDeclaration') code = code.slice(0, node.start) + code.slice(node.end);
  if (node.type === 'ExportDefaultDeclaration') code = code.slice(0, node.start) + 'globalThis.component = ' + code.slice(node.declaration.start);
}
function componentWith(globals) {
  const context = { ...globals, buildEditableFeatureCollection, buildAssignedFeatureIdMap, rewriteFeatureCollectionJson, geometryKeysOf, SKETCH_MODE };
  vm.runInNewContext(code, context);
  return context.component.methods;
}
function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}
const polygon = { type:'Polygon', coordinates:[[[100,25],[100.001,25],[100.001,25.001],[100,25]]] };
const feature = (id, businessId, classCode = 1) => ({ type:'Feature', id, properties:{feature_id:businessId, class_code:classCode}, geometry:polygon });
const collection = (features) => ({type:'FeatureCollection', features});

test('保存期间完成新编辑并开始绘制，草稿以新修订记录正式 ID 与已完成编辑', async () => {
  const response = deferred();
  const methods = componentWith({saveClassificationRevision: () => response.promise});
  let mode = 'simple_select';
  let current = collection([feature('d1','client-1')]);
  const draw = {
    getMode: () => mode,
    getAll: () => structuredClone(current),
    setFeatureProperty(id, key, value) { current.features.find((item) => item.id === id).properties[key] = value; },
  };
  const history = createEditorHistory();
  history.reset(JSON.stringify(collection([])));
  history.record('create', JSON.stringify(current), 1);
  const errors = [];
  const ctx = {
    context:{projectId:1,resultId:2}, result:{current_revision_no:0,current_feature_collection:collection([])},
    draw, history, reloadSeq:1, editGeneration:1, saving:false, lastCompletedDrawJson:JSON.stringify(current),
    currentDrawJson:methods.currentDrawJson, isSketching:methods.isSketching, applyFeatureIdMap:methods.applyFeatureIdMap,
    syncHistoryState:methods.syncHistoryState, refreshFeatureRows(){}, syncLocalDraft(){},
    validationCoordinator:{savedUnchanged(){}}, loadRevisions:async()=>true, refreshReviewAfterSave(){},
    $message:{warning(){}, error(message){errors.push(message);}},
  };
  const pending = methods.saveDrawing.call(ctx);
  current.features.push(feature('d2','client-later', 2));
  ctx.editGeneration += 1;
  history.record('create', JSON.stringify(current), 2);
  ctx.syncHistoryState();
  mode = 'draw_polygon';
  current.features.push(feature('sketch', undefined));
  response.resolve({current_revision_no:1, feature_collection:collection([feature('d1','manual-1')])});
  await pending;
  assert.deepEqual(errors, []);
  assert.equal(ctx.result.current_revision_no, 1);
  const savedDraft = JSON.parse(ctx.lastCompletedDrawJson);
  assert.deepEqual(savedDraft.features.map((item) => item.properties.feature_id), ['manual-1', 'client-later']);
});

test('恢复草稿弹窗等待时开始绘制，不能覆盖临时画布', async () => {
  const confirm = deferred();
  let mode = 'simple_select';
  let restores = 0;
  const methods = componentWith({loadResultDrafts:async()=>[{key:'k',draft:{baseRevision:0,drawJson:'{}'}}], decideDraftAction:()=> 'restore'});
  const ctx = {
    context:{projectId:1,resultId:2}, result:{current_revision_no:0}, reloadSeq:1, isDirty:false,
    draw:{getMode:()=>mode, getAll:()=>collection([])}, currentDrawJson:methods.currentDrawJson, currentDraftKey:()=> 'current', formatTime:()=>'',
    isSketching:methods.isSketching, $confirm:()=>confirm.promise,
    restoreLocalDraft(){restores += 1;}, $message:{warning(){},error(){}},
  };
  const pending = methods.offerDraftRestore.call(ctx, 1);
  await Promise.resolve();
  mode = 'draw_polygon';
  confirm.resolve();
  await pending;
  assert.equal(restores, 0);
});

test('读取草稿期间已有未保存编辑时，不打开恢复弹窗', async () => {
  const read = deferred();
  let confirmations = 0;
  const methods = componentWith({loadResultDrafts:()=>read.promise, decideDraftAction:()=> 'restore'});
  const ctx = {
    context:{projectId:1,resultId:2}, result:{current_revision_no:0}, reloadSeq:1, isDirty:false,
    draw:{getMode:()=> 'simple_select', getAll:()=>collection([])}, currentDrawJson:methods.currentDrawJson,
    currentDraftKey:()=> 'current', isSketching:methods.isSketching,
    $confirm(){confirmations += 1; return Promise.resolve();}, $message:{warning(){},error(){}},
  };
  const pending = methods.offerDraftRestore.call(ctx, 1);
  ctx.isDirty = true;
  read.resolve([{key:'k',draft:{baseRevision:0,drawJson:'{}'}}]);
  await pending;
  assert.equal(confirmations, 0);
});
