import test from 'node:test';
import assert from 'node:assert/strict';
import { featureSummary, selectionClass, filterFeatureRows, shortcutAction, survivingSelection, setEditorMode, canApplyMerge, locateCollection, unsavedWork, completedDraftJson } from '../src/utils/editorFeatureList.mjs';
import * as editorFeatures from '../src/utils/editorFeatureList.mjs';

const square = { type: 'Polygon', coordinates: [[[100, 25], [100.001, 25], [100.001, 25.001], [100, 25.001], [100, 25]]] };
test('悬停只针对普通图斑，绘制和顶点编辑中不改变描边', () => {
  assert.equal(typeof editorFeatures.hoveredFeatureId, 'function');
  const { hoveredFeatureId } = editorFeatures;
  const features = [{ properties: { meta: 'vertex', id: 'vertex' } }, { properties: { meta: 'feature', id: 'parcel', active: 'false' } }];
  assert.equal(hoveredFeatureId(features, 'simple_select'), 'parcel');
  assert.equal(hoveredFeatureId(features, 'draw_polygon'), null);
  assert.equal(hoveredFeatureId([{ properties: { meta: 'feature', id: 'chosen', active: 'true' } }], 'simple_select'), null);
  assert.equal(hoveredFeatureId([], 'simple_select'), null);
});
test('图斑摘要的面积和顶点数处理孔洞与多面', () => {
  const single = featureSummary({ id: 'draw-1', properties: { class_code: 2 }, geometry: square });
  assert.equal(single.id, 'draw-1');
  assert.equal(single.label, 'draw-1');
  assert.equal(single.vertices, 4);
  assert.ok(single.area > 11000 && single.area < 11500);
  const hole = [[100.0002, 25.0002], [100.0008, 25.0002], [100.0008, 25.0008], [100.0002, 25.0008], [100.0002, 25.0002]];
  const multi = featureSummary({ id: 'd2', properties: { feature_id: 'auto-2', class_code: 3 }, geometry: { type: 'MultiPolygon', coordinates: [[square.coordinates[0], hole], square.coordinates] } });
  assert.equal(multi.label, 'auto-2');
  assert.equal(multi.vertices, 12);
  assert.ok(multi.area > single.area && multi.area < single.area * 2);
});
test('地类高亮来自选中状态，与新建默认类分开', () => {
  assert.equal(selectionClass([], 0), 0);
  assert.equal(selectionClass([2], 0), 2);
  assert.equal(selectionClass([2, 3], 0), null);
});
test('图斑筛选既支持编号又支持地类', () => {
  const rows = [{id:'a',label:'auto-10',classCode:2}, {id:'b',label:'client-2',classCode:3}];
  assert.deepEqual(filterFeatureRows(rows, '10', ''), [rows[0]]);
  assert.deepEqual(filterFeatureRows(rows, '', '3'), [rows[1]]);
  assert.deepEqual(filterFeatureRows(rows, '10', '3'), []);
});
test('快捷键避免输入框、选择框与弹窗，绘制中不拦保存', () => {
  const key = {key:'s', ctrlKey:true};
  assert.equal(shortcutAction(key, {}), 'save');
  assert.equal(shortcutAction(key, {editing:true}), null);
  assert.equal(shortcutAction(key, {dialog:true}), null);
  assert.equal(shortcutAction(key, {sketching:true}), null);
  assert.equal(shortcutAction({key:'Z', metaKey:true, shiftKey:true}, {}), 'redo');
  assert.equal(shortcutAction({key:'z', ctrlKey:true}, {}), 'undo');
});
test('历史恢复只选择身份未变且仍存在的图斑', () => {
  const before = [{ id:'a', properties:{feature_id:'old'} }, {id:'b', properties:{feature_id:'stable'}}];
  const after = [{ id:'a', properties:{feature_id:'new'} }, {id:'b', properties:{feature_id:'stable'}}];
  assert.deepEqual(survivingSelection(before, after), ['b']);
});
test('程序化切换 Draw 模式时同步界面状态，避免静默模式变更造成状态失真', () => {
  const draw = { mode:'simple_select', changeMode(mode) { this.mode = mode; }, getMode() { return this.mode; } };
  let displayed = 'simple_select';
  setEditorMode(draw, 'draw_polygon', {}, (mode) => { displayed = mode; });
  assert.equal(displayed, 'draw_polygon');
  setEditorMode(draw, 'simple_select', {}, (mode) => { displayed = mode; });
  assert.equal(displayed, 'simple_select');
});
test('合并请求返回时正在绘制则拒绝应用，保留未完成的草图', () => {
  const draw = { getMode: () => 'draw_polygon' };
  assert.equal(canApplyMerge(draw), false);
  assert.equal(canApplyMerge({ getMode: () => 'simple_select' }), true);
});
test('定位始终读取当前画布，可选择全部或仅选中图斑', () => {
  const current = [{id:'a'}, {id:'new'}];
  const draw = { getAll: () => ({type:'FeatureCollection', features:current}), getSelected: () => ({type:'FeatureCollection', features:[current[1]]}) };
  assert.deepEqual(locateCollection(draw, false).features, current);
  assert.deepEqual(locateCollection(draw, true).features, [current[1]]);
});
test('正在绘制时即使尚未创建要素，离开和刷新仍需保护', () => {
  assert.equal(unsavedWork(false, true), true);
  assert.equal(unsavedWork(true, false), true);
  assert.equal(unsavedWork(false, false), false);
});
test('绘制中保存本机草稿只使用此前已完成的图斑', () => {
  const before = JSON.stringify({type:'FeatureCollection',features:[{id:'existing'}]});
  const during = JSON.stringify({type:'FeatureCollection',features:[{id:'existing'}, {id:'sketch'}]});
  assert.equal(completedDraftJson(true, before, during), before);
  assert.equal(completedDraftJson(false, before, during), during);
});
test('几何指纹：任何一个顶点移动都改变指纹，不足一厘米的位移不变', () => {
  const { geometryStamp } = editorFeatures;
  const moved = (geometry, index, dx) => ({
    ...geometry,
    coordinates: [[...geometry.coordinates[0].map((point, i) => (i === index ? [point[0] + dx, point[1]] : point))]],
  });
  assert.equal(geometryStamp(square), geometryStamp(JSON.parse(JSON.stringify(square))));
  for (const index of [0, 1, 2, 3]) {
    assert.notEqual(geometryStamp(moved(square, index, 1e-6)), geometryStamp(square), `第 ${index} 个顶点移动后指纹应变化`);
  }
  assert.equal(geometryStamp(moved(square, 1, 1e-9)), geometryStamp(square));
  const multi = { type: 'MultiPolygon', coordinates: [square.coordinates, square.coordinates] };
  assert.notEqual(geometryStamp(multi), geometryStamp(square));
  assert.notEqual(geometryStamp({ ...square, coordinates: [square.coordinates[0], square.coordinates[0]] }), geometryStamp(square), '多一个内环');
  assert.equal(geometryStamp(null), geometryStamp(undefined));
});
