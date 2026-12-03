import test from 'node:test';
import assert from 'node:assert/strict';
import { featureSummary, selectionClass, filterFeatureRows, shortcutAction, survivingSelection } from '../src/utils/editorFeatureList.mjs';

const square = { type: 'Polygon', coordinates: [[[100, 25], [100.001, 25], [100.001, 25.001], [100, 25.001], [100, 25]]] };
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
