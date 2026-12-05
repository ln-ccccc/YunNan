import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { createRequire } from 'node:module';
import { buildEditableFeatureCollection, buildAssignedFeatureIdMap, rewriteFeatureCollectionJson, SKETCH_MODE } from '../src/utils/classificationEditor.mjs';
import { createEditorHistory } from '../src/utils/classificationEditorHistory.mjs';
import { geometryKeysOf } from '../src/utils/classificationEditorValidation.mjs';
import { prepareSplitCandidate, prepareRedrawCandidate, redrawGeometry } from '../src/utils/editorSplit.mjs';
import { describeOverlapAttention, overlapRowLabel, rollbackConfirmMessage, rollbackFailureMessage } from '../src/utils/editorTopology.mjs';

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
  const context = { ...globals, buildEditableFeatureCollection, buildAssignedFeatureIdMap, rewriteFeatureCollectionJson, geometryKeysOf, prepareSplitCandidate, prepareRedrawCandidate, redrawGeometry, SKETCH_MODE, describeOverlapAttention, overlapRowLabel, rollbackConfirmMessage, rollbackFailureMessage };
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
  const started = deferred();
  const methods = componentWith({
    checkClassificationTopology: async () => ({ fingerprint: 'a'.repeat(64), overlaps: [], coverage: {} }),
    saveCheckedClassificationRevision: () => { started.resolve(); return response.promise; },
  });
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
  await started.promise;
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

test('保存前检查期间画布已改变时，不提交未经检查的新快照', async () => {
  const check = deferred();
  let saves = 0;
  let checks = 0;
  const methods = componentWith({
    checkClassificationTopology: () => { checks += 1; return check.promise; },
    saveCheckedClassificationRevision: async () => { saves += 1; },
  });
  let current = collection([feature('d1', 'client-1')]);
  const warnings = [];
  const ctx = {
    context: {projectId:1, resultId:2}, result:{current_revision_no:0, current_feature_collection:collection([])},
    draw: {getMode:()=> 'simple_select', getAll:()=>structuredClone(current)},
    reloadSeq:1, editGeneration:1, saving:false, currentDrawJson:methods.currentDrawJson,
    isSketching:methods.isSketching, history:{markSubmitBoundary(){}},
    $message:{warning:(m)=>warnings.push(m), error:(m)=>warnings.push(m)},
  };
  const pending = methods.saveDrawing.call(ctx);
  current = collection([feature('d1', 'client-1', 2)]);
  ctx.editGeneration += 1;
  check.resolve({ fingerprint:'a'.repeat(64), overlaps:[],coverage:{} });
  await pending;
  assert.equal(checks, 1);
  assert.equal(saves, 0);
  assert.ok(warnings.length);
});

test('确认新增重叠期间继续编辑时不保存旧快照', async () => {
  const confirmation = deferred();
  const shown = deferred();
  let saves = 0;
  const methods = componentWith({
    checkClassificationTopology: async () => ({fingerprint:'b'.repeat(64), overlaps:[{status:'new'}], coverage:{lost_area_m2:0}}),
    saveCheckedClassificationRevision: async () => { saves += 1; },
  });
  let current = collection([feature('d1', 'client-1')]);
  const warnings = [];
  const ctx = {
    context:{projectId:1,resultId:2}, result:{current_revision_no:0,current_feature_collection:collection([])},
    draw:{getMode:()=> 'simple_select', getAll:()=>structuredClone(current)}, reloadSeq:1, editGeneration:1,
    saving:false, currentDrawJson:methods.currentDrawJson, isSketching:methods.isSketching,
    formatTopologyArea:methods.formatTopologyArea, history:{markSubmitBoundary(){}},
    $confirm:()=>{shown.resolve(); return confirmation.promise;},
    $message:{warning:(m)=>warnings.push(m),error:(m)=>warnings.push(m)},
  };
  const pending = methods.saveDrawing.call(ctx);
  await shown.promise;
  current = collection([feature('d1','client-1',2)]);
  ctx.editGeneration += 1;
  confirmation.resolve();
  await pending;
  assert.equal(saves,0);
  assert.ok(warnings.some((m)=>m.includes('画布已改变')));
});

test('用户确认新增重叠后保存携带检查快照摘要', async () => {
  const captured = deferred();
  const pendingSave = deferred();
  const methods = componentWith({
    checkClassificationTopology: async () => ({fingerprint:'c'.repeat(64), overlaps:[{status:'increased'}], coverage:{lost_area_m2:0}}),
    saveCheckedClassificationRevision: (_p,_r,payload) => { captured.resolve(payload); return pendingSave.promise; },
  });
  const current = collection([feature('d1','client-1')]);
  const ctx = {
    context:{projectId:1,resultId:2}, result:{current_revision_no:0,current_feature_collection:collection([])},
    draw:{getMode:()=> 'simple_select',getAll:()=>structuredClone(current)}, reloadSeq:1, editGeneration:1,
    saving:false, currentDrawJson:methods.currentDrawJson, isSketching:methods.isSketching,
    formatTopologyArea:methods.formatTopologyArea, history:{markSubmitBoundary(){}},
    $confirm:()=>Promise.resolve(), $message:{warning(){},error(){}},
  };
  const pending = methods.saveDrawing.call(ctx);
  const payload = await captured.promise;
  assert.equal(payload.confirm_new_overlap,true);
  assert.equal(payload.topology_fingerprint,'c'.repeat(64));
  ctx.reloadSeq = 2;
  pendingSave.resolve({});
  await pending;
});

test('检查超时明确提示尚未提交保存并保留画布', async () => {
  let saves = 0;
  const methods = componentWith({
    checkClassificationTopology: async () => { throw {kind:'timeout'}; },
    saveCheckedClassificationRevision: async () => { saves += 1; },
  });
  const current = collection([feature('d1','client-1')]);
  const errors = [];
  const ctx = {
    context:{projectId:1,resultId:2}, result:{current_revision_no:0,current_feature_collection:collection([])},
    draw:{getMode:()=> 'simple_select',getAll:()=>structuredClone(current)}, reloadSeq:1, editGeneration:1,
    saving:false, currentDrawJson:methods.currentDrawJson, isSketching:methods.isSketching,
    $message:{error:(m)=>errors.push(m)},
  };
  await methods.saveDrawing.call(ctx);
  assert.equal(saves,0);
  assert.ok(errors[0].includes('尚未提交保存'));
  assert.deepEqual(ctx.draw.getAll(),current);
});

test('检查不完整时显示基准图斑和可操作原因', () => {
  const methods = componentWith({});
  const message = methods.topologyFailureMessage({details:{errors:[{
    source:'base', feature_index:2, code:'BASE_MISSING_ID', reason:'基准图斑缺少稳定编号',
  }]}});
  assert.ok(message.includes('基准第 3 个图斑'));
  assert.ok(message.includes('缺少稳定编号'));
  assert.ok(message.includes('管理员'));
});

test('拆分预览期间画布改变，不能应用旧的拆分结果', async () => {
  const response = deferred();
  let checks = 0;
  const methods = componentWith({
    splitClassificationGeometry:()=>response.promise,
    checkClassificationTopology:async()=>{checks += 1;},
  });
  let current = collection([feature('d1','old-1')]);
  const initial = JSON.stringify(current);
  const session = {featureId:'d1', snapshot:initial, revision:0, resultId:2, seq:1, points:[[100,25],[101,26]],parts:null,busy:false};
  const messages = [];
  const ctx = {
    splitSession:session, context:{projectId:1,resultId:2}, result:{current_revision_no:0}, reloadSeq:1,
    draw:{get:()=>current.features[0], getAll:()=>structuredClone(current)}, currentDrawJson:methods.currentDrawJson,
    cancelSplit(){this.splitSession=null;}, $message:{warning:(m)=>messages.push(m),error:(m)=>messages.push(m)},
  };
  const pending = methods.finishSplitLine.call(ctx);
  current = collection([feature('d1','old-1',2)]);
  response.resolve({outcome:'changed',geometries:[polygon,polygon]});
  await pending;
  assert.equal(checks,0);
  assert.equal(ctx.splitSession,null);
  assert.ok(messages.some((m)=>m.includes('画布已改变')));
});

test('拆分预览取消后迟到的服务端响应不能修改画布', async () => {
  const response = deferred();
  const methods = componentWith({splitClassificationGeometry:()=>response.promise});
  const current=collection([feature('d1','old-1')]);
  const session={featureId:'d1',snapshot:JSON.stringify(current),revision:0,resultId:2,seq:1,points:[[100,25],[101,26]],parts:null,busy:false};
  const ctx={splitSession:session,context:{projectId:1,resultId:2},result:{current_revision_no:0},reloadSeq:1,
    draw:{get:()=>current.features[0],getAll:()=>structuredClone(current)},currentDrawJson:methods.currentDrawJson,
    $message:{warning(){},error(){}}};
  const pending=methods.finishSplitLine.call(ctx);
  ctx.splitSession=null;
  response.resolve({outcome:'changed',geometries:[polygon,polygon]});
  await pending;
  assert.equal(ctx.splitSession,null);
  assert.equal(current.features.length,1);
});

test('切线预览请求在途时撤销不能改变已提交的切线', () => {
  const methods = componentWith({});
  const session = {busy:true,parts:null,points:[[100,25],[101,26]]};
  const ctx = {draw:{},splitSession:session,renderSplitOverlay(){throw Error('不得改动预览');},cancelSplit(){throw Error('不得取消');}};
  methods.undoLastEdit.call(ctx);
  assert.equal(session.points.length,2);
});

test('重画检查期间画布变化不能套用过期预览', async () => {
  const check=deferred();
  const methods=componentWith({checkClassificationTopology:()=>check.promise,featureSummary:()=>({area:1})});
  let current=collection([feature('d1','old-1')]);
  const session={kind:'redraw',featureId:'d1',snapshot:JSON.stringify(current),revision:0,resultId:2,seq:1,
    points:[[100,25],[100.001,25],[100.001,25.001]],parts:null,busy:false};
  const warnings=[];
  const ctx={splitSession:session,context:{projectId:1,resultId:2},result:{current_revision_no:0},reloadSeq:1,
    draw:{get:()=>current.features[0],getAll:()=>structuredClone(current)},currentDrawJson:methods.currentDrawJson,
    cancelSplit(){this.splitSession=null;},$message:{warning:(m)=>warnings.push(m),error:(m)=>warnings.push(m)}};
  const pending=methods.finishSplitLine.call(ctx);
  current=collection([feature('d1','old-1',2)]);
  check.resolve({overlaps:[],coverage:{lost_area_m2:0}});
  await pending;
  assert.equal(ctx.splitSession,null);
  assert.ok(warnings.some((m)=>m.includes('画布已改变')));
});

test('版本对比请求期间切换版本不显示旧结果', async () => {
  const response=deferred();
  const methods=componentWith({compareClassificationRevisions:()=>response.promise});
  const ctx={context:{projectId:1,resultId:2},reloadSeq:1,compareFrom:0,compareTo:1,comparing:false,comparison:null,
    isSketching:()=>false,$message:{error(){throw Error('不应对新选择显示旧请求错误');}}};
  const pending=methods.compareRevisions.call(ctx);
  ctx.compareTo=2;
  response.resolve({from_revision:{revision_no:0},to_revision:{revision_no:1},changes:[]});
  await pending;
  assert.equal(ctx.comparison,null);
  assert.equal(ctx.comparing,false);
});

test('画布有未保存修改时比较定位不改选中状态', () => {
  const methods=componentWith({});let selected=0,located=0;
  const ctx={map:{fitBounds(){located++;}},draw:{getAll:()=>collection([feature('d1','old-1')])},isSketching:()=>false,
    comparison:{to_revision:{revision_no:1}},result:{current_revision_no:1},isDirty:true,
    changeDrawMode(){selected++;},setSelectedDrawIds(){selected++;},$message:{info(){}}};
  methods.locateRevisionDifference.call(ctx,{feature_id:'old-1',after_bounds:[100,25,101,26]});
  assert.equal(located,1);assert.equal(selected,0);
});

test('回滚预览期间产生新编辑时不发送回滚请求', async () => {
  const response=deferred();let saves=0,confirms=0;let snapshot='before';const messages=[];
  const methods=componentWith({previewClassificationRollback:()=>response.promise,rollbackClassificationRevision:async()=>{saves++;}});
  const ctx={context:{projectId:1,resultId:2},result:{current_revision_no:3},compareTo:1,reloadSeq:1,editGeneration:1,
    saving:false,isDirty:false,draw:{},isSketching:()=>false,currentDrawJson:()=>snapshot,
    $confirm:()=>{confirms++;return Promise.resolve();},$message:{warning:(m)=>messages.push(m),error:(m)=>messages.push(m)}};
  const pending=methods.rollbackToSelected.call(ctx);
  snapshot='after';ctx.editGeneration++;
  response.resolve({fingerprint:'a'.repeat(64),diff:{counts:{}},topology:{overlaps:[],coverage:{}},target_revision:{revision_no:1}});
  await pending;
  assert.equal(saves,0);assert.equal(confirms,0);assert.ok(messages.some((m)=>m.includes('画布已改变')));
});

test('回滚请求期间画布变化时保留本地画布并提示导出', async () => {
  const sent=deferred(),response=deferred();let snapshot='before',drawSets=0;const messages=[];
  const methods=componentWith({previewClassificationRollback:async()=>({fingerprint:'a'.repeat(64),diff:{counts:{added:1,removed:0,class_changed:0,geometry_changed:0}},topology:{overlaps:[],coverage:{lost_area_m2:0}},target_revision:{revision_no:1}}),
    rollbackClassificationRevision:()=>{sent.resolve();return response.promise;}});
  const ctx={context:{projectId:1,resultId:2},result:{current_revision_no:3},compareTo:1,reloadSeq:1,editGeneration:1,
    saving:false,isDirty:false,isSketching:()=>false,currentDrawJson:()=>snapshot,formatTopologyArea:methods.formatTopologyArea,
    draw:{set(){drawSets++;}},$confirm:()=>Promise.resolve(),$message:{warning:(m)=>messages.push(m),error:(m)=>messages.push(m)}};
  const pending=methods.rollbackToSelected.call(ctx);await sent.promise;
  snapshot='after';ctx.editGeneration++;
  response.resolve({current_revision_no:4,feature_collection:collection([])});await pending;
  assert.equal(drawSets,0);assert.equal(ctx.result.current_revision_no,3);
  assert.ok(messages.some((m)=>m.includes('导出草稿')));
});

// ---- 回滚（2026-12-05 接手补齐）：取消、守卫、失败、成功四类 ----
function rollbackFixture(methods, overrides = {}) {
  const messages = [];
  const state = { drawSets:0, resets:0, revisionsLoaded:0, reviewRefreshed:0 };
  const ctx = {
    context:{projectId:1,resultId:2}, result:{current_revision_no:3,current_feature_collection:collection([feature('d1','a',1)])},
    compareTo:1, reloadSeq:1, editGeneration:1, saving:false, rollbackPending:false, isDirty:false, comparison:'old',
    draw:{set(){state.drawSets++;}}, isSketching:()=>false, currentDrawJson:()=>'canvas-before',
    formatTopologyArea:methods.formatTopologyArea, formatTime:()=>'2026-12-04 10:00', topologyFailureMessage:methods.topologyFailureMessage,
    validationScheduler:{cancel(){}}, validationCoordinator:{reset(){}}, simplifiedResults:{clear(){}},
    resetEditHistory(){state.resets++;}, setSelectedDrawIds(){}, refreshReviewAfterSave(){state.reviewRefreshed++;},
    loadRevisions:async()=>{state.revisionsLoaded++;return true;},
    $confirm:()=>Promise.resolve(), $message:{warning:(m)=>messages.push(m),error:(m)=>messages.push(m),success:(m)=>messages.push(m)},
    ...overrides,
  };
  return {ctx,messages,state};
}
const rollbackPreview = (overrides={}) => ({fingerprint:'f'.repeat(64),
  target_revision:{revision_no:1,author:'qa',created_at:'2026-12-04T02:00:00Z',feature_count:2},
  diff:{counts:{added:1,removed:0,class_changed:0,geometry_changed:0}},
  topology:{overlaps:[],coverage:{lost_area_m2:0,gained_area_m2:0},overlap_change:{gained_area_m2:0,lost_area_m2:0}}, ...overrides});

test('用户取消回滚时不发回滚请求，画布与正式版本都不动', async () => {
  let commits=0,confirmText='';
  const methods=componentWith({previewClassificationRollback:async()=>rollbackPreview(),rollbackClassificationRevision:async()=>{commits++;}});
  const {ctx,messages,state}=rollbackFixture(methods,{$confirm:(text)=>{confirmText=text;return Promise.reject('cancel');}});
  await methods.rollbackToSelected.call(ctx);
  assert.equal(commits,0);assert.equal(state.drawSets,0);assert.equal(ctx.result.current_revision_no,3);
  assert.equal(ctx.saving,false);assert.equal(ctx.rollbackPending,false);assert.equal(messages.length,0);
  assert.match(confirmText,/恢复为 V1（qa · 2026-12-04 10:00）的内容，并创建新版本 V4；历史版本保持不变/);
  assert.match(confirmText,/恢复 1 个图斑，移除 0 个，0 个改类，0 个边界变化/);
});

test('画布有未保存修改、正在绘制或目标就是当前版本时不发任何回滚请求', async () => {
  let previews=0,commits=0;
  const methods=componentWith({previewClassificationRollback:async()=>{previews++;return rollbackPreview();},rollbackClassificationRevision:async()=>{commits++;}});
  for (const patch of [{isDirty:true},{isSketching:()=>true},{compareTo:3}]) {
    const {ctx}=rollbackFixture(methods,patch);
    await methods.rollbackToSelected.call(ctx);
  }
  assert.equal(previews,0);assert.equal(commits,0);
});

test('回滚成功后画布换成新版本，编辑历史重置，版本记录与复核线索刷新，提交期间地图冻结', async () => {
  const restored=collection([feature('d1','restored-id',2)]);
  const {ctx,messages,state}=rollbackFixture(componentWith({}));
  let pendingSeen;
  const methods=componentWith({previewClassificationRollback:async()=>rollbackPreview(),
    rollbackClassificationRevision:async()=>{pendingSeen=ctx.rollbackPending;return {current_revision_no:4,feature_collection:restored};}});
  await methods.rollbackToSelected.call(ctx);
  assert.equal(pendingSeen,true);
  assert.equal(ctx.rollbackPending,false);assert.equal(ctx.saving,false);
  assert.equal(state.drawSets,1);assert.equal(state.resets,1);assert.equal(state.revisionsLoaded,1);assert.equal(state.reviewRefreshed,1);
  assert.equal(ctx.result.current_revision_no,4);assert.deepEqual(ctx.result.current_feature_collection,restored);
  assert.equal(ctx.comparison,null);
  assert.ok(messages.some((m)=>m.includes('已回滚为新版本 V4')));
});

test('预览后成果内容变化被拒绝时说明本次没有回滚，不说成已有新版本', async () => {
  const stale=Object.assign(new Error('成果内容与回滚预览时不一致，请重新预览'),{status:422,details:{code:'ROLLBACK_CONFIRMATION_STALE'}});
  const methods=componentWith({previewClassificationRollback:async()=>rollbackPreview(),rollbackClassificationRevision:async()=>{throw stale;}});
  const {ctx,messages,state}=rollbackFixture(methods);
  await methods.rollbackToSelected.call(ctx);
  assert.equal(state.drawSets,0);assert.equal(ctx.result.current_revision_no,3);
  assert.equal(ctx.rollbackPending,false);assert.equal(ctx.saving,false);
  assert.ok(messages.some((m)=>m.includes('本次没有回滚')));
  assert.ok(!messages.some((m)=>m.includes('已有新版本')));
});

test('回滚遇到 409 提示未覆盖他人修改；请求发出后断网提示结果不确定并保留画布', async () => {
  const conflict=Object.assign(new Error('成果已被其他保存更新'),{status:409,details:{}});
  const offline=Object.assign(new Error('Network Error'),{kind:'network'});
  for (const [failure,expected] of [[conflict,/没有覆盖他人的修改/],[offline,/暂不能确定是否已生成新版本/]]) {
    const methods=componentWith({previewClassificationRollback:async()=>rollbackPreview(),rollbackClassificationRevision:async()=>{throw failure;}});
    const {ctx,messages,state}=rollbackFixture(methods);
    await methods.rollbackToSelected.call(ctx);
    assert.equal(state.drawSets,0);assert.equal(ctx.saving,false);assert.equal(ctx.rollbackPending,false);
    assert.ok(messages.some((m)=>expected.test(m)),messages);
  }
});

test('回滚到没有图斑的版本时确认框明确提示图斑会被全部移除，重叠说法按目标版本原有重叠陈述', async () => {
  let confirmText='';
  const methods=componentWith({
    previewClassificationRollback:async()=>rollbackPreview({
      target_revision:{revision_no:1,author:'qa',feature_count:0},
      diff:{counts:{added:0,removed:2,class_changed:0,geometry_changed:0}},
      topology:{overlaps:[{status:'new',inside_historical_overlap:true},{status:'new',inside_historical_overlap:false}],
        coverage:{lost_area_m2:120.5,gained_area_m2:0},overlap_change:{gained_area_m2:30.25,lost_area_m2:0}},
    }),
    rollbackClassificationRevision:async()=>({}),
  });
  const {ctx}=rollbackFixture(methods,{$confirm:(text)=>{confirmText=text;return Promise.reject('cancel');}});
  await methods.rollbackToSelected.call(ctx);
  assert.match(confirmText,/V1 没有任何图斑，回滚后当前成果的图斑会被全部移除/);
  assert.match(confirmText,/重叠会变回 V1 当时的状态：与当前版本相比新增 2 对（新增重叠范围 30\.25 m²）。恢复后出现的重叠都是 V1 原有的，回滚不会修正/);
  assert.doesNotMatch(confirmText,/拆分|合并|重画|编号变化/);
  assert.match(confirmText,/覆盖减少 120\.50 m²/);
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

test('恢复其他标签页草稿并落盘时，不删除仍可能被其他标签页使用的原草稿', async () => {
  const deleted = [];
  const methods = componentWith({
    sessionDraftKey: (p, r, s) => `${p}:${r}:${s}`,
    completedDraftJson: (_sketch, _last, current) => current,
    saveEditDraft: async () => true,
    clearEditDraftIfUnchanged: async (key) => { deleted.push(key); return 'deleted'; },
  });
  const ctx = {
    context: { projectId: 1, resultId: 2 }, result: { current_revision_no: 0 }, draftSessionId: 'B',
    draftWriteQueue: Promise.resolve(true), isDirty: true, draw: {}, adoptedDrafts: [{key:'1:2:A', draft:{drawJson:'{}'}}],
    currentDrawJson: () => '{"features":[]}', isSketching: () => false, currentDraftKey: methods.currentDraftKey,
    releaseAdoptedDrafts: methods.releaseAdoptedDrafts, $message: { error() {} },
  };
  await methods.writeLocalDraft.call(ctx, '1:2:B');
  assert.deepEqual(deleted, [], '当前会话落盘不能删除其他活跃标签页的草稿');
});

test('复核链接版本过期时提示并取消旧线索定位', async () => {
  const calls = [];
  const methods = componentWith({
    window: { location: { search: '?review=1' } },
    readReviewContext: () => ({ revision: 1, threshold: 100, focus: 'feature-old' }),
  });
  const ctx = {
    context: {projectId:1,resultId:2}, result: { current_revision_no: 2 }, draw: {}, reloadSeq: 1,
    loadReviewSuspects: async (options) => calls.push(options.focus),
    $message: { warning: (text) => calls.push(text) },
  };
  await methods.startReviewMode.call(ctx);
  assert.ok(calls.some((value) => typeof value === 'string' && value.includes('版本')));
  assert.ok(calls.includes(null), '旧版本图斑定位不能直接应用到新版本');
});

test('复核链接没有修订号时不自动定位无法核实的线索', async () => {
  const calls = [];
  const methods = componentWith({
    window: { location: { search: '?review=1' } },
    readReviewContext: () => ({ revision: null, threshold: 100, focus: 'old-feature' }),
  });
  const ctx = {
    context: {projectId:1,resultId:2}, result: { current_revision_no: 2 }, draw: {}, reloadSeq: 1,
    loadReviewSuspects: async (options) => calls.push(options.focus),
    $message: { warning: (text) => calls.push(text) },
  };
  await methods.startReviewMode.call(ctx);
  assert.ok(calls.includes(null));
});

test('复核请求期间生成新版本，不应用旧入口线索定位', async () => {
  const response = deferred();
  const calls = [];
  const methods = componentWith({
    getClassificationQualityReview: () => response.promise,
    bindReviewSuspects: () => [{featureId:'old-feature'}],
  });
  const ctx = {
    context:{projectId:1,resultId:2}, result:{current_revision_no:1}, draw:{}, reloadSeq:1,
    locateFeatureLabel: (id) => calls.push(`locate:${id}`),
    $message: { warning: (message) => calls.push(message), info(){}, success(){} },
  };
  const pending = methods.loadReviewSuspects.call(ctx, {seq:1, focus:'old-feature', focusRevision:1});
  ctx.result.current_revision_no = 2;
  response.resolve({small_area_threshold_m2:100});
  await pending;
  assert.ok(!calls.includes('locate:old-feature'));
  assert.ok(calls.some((message) => message.includes('版本')));
});
