import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';

// 模板里用到的每个名字都必须是组件自己的成员（methods / computed / data / props）或 Vue 内置实例属性。
// 背景（2026-12-05 接手续办）：本组件是普通 Options API，<script> 里 import 进来的函数模板解析不到，
// 编译后变成 _ctx.xxx → undefined。第二批曾把重叠列表一行的文字改成直接调用导入的 overlapRowLabel，
// 几何检查报告一有重叠行渲染就抛错：Vue 用空注释顶替根节点，下一次渲染把整个界面重新挂载，
// 地图容器被换成新的空节点，保存或检查几何之后地图从页面上消失。只执行脚本的单测拦不住这类问题。
const require = createRequire(import.meta.url);
const { parse: parseSfc, compileTemplate } = require('@vue/compiler-sfc');
const parser = require('@babel/parser');
const file = new URL('../src/views/mainfun/ClassificationResultEditor.vue', import.meta.url);
const { descriptor } = parseSfc(fs.readFileSync(file, 'utf8'));
const VUE_BUILTINS = new Set(['$refs', '$route', '$router', '$emit', '$confirm', '$message', '$el', '$nextTick', '$t', '$store', '$attrs', '$slots', '$options', '$watch', '$forceUpdate']);

const ast = parser.parse(descriptor.script.content, { sourceType: 'module' });
const component = ast.program.body.find((node) => node.type === 'ExportDefaultDeclaration')?.declaration;
assert.equal(component?.type, 'ObjectExpression', '组件应以对象形式的 export default 声明');
const option = (name) => component.properties.find((property) => !property.computed && (property.key.name ?? property.key.value) === name);
const keysOf = (objectNode) => {
  if (!objectNode) return [];
  assert.equal(objectNode.type, 'ObjectExpression', '成员表应为对象字面量');
  // 方法与计算属性多写成 `name() {}` 简写（ObjectMethod），data 里是普通属性（ObjectProperty）
  return objectNode.properties.filter((property) => ['ObjectProperty', 'ObjectMethod'].includes(property.type) && !property.computed).map((property) => property.key.name ?? property.key.value);
};
const methods = keysOf(option('methods')?.value);
const computed = keysOf(option('computed')?.value);
const propsNode = option('props')?.value;
const props = propsNode ? (propsNode.type === 'ArrayExpression' ? propsNode.elements.map((element) => element.value) : keysOf(propsNode)) : [];
const dataFunction = option('data');
const returned = dataFunction?.body?.body?.find((statement) => statement.type === 'ReturnStatement')?.argument;
const data = keysOf(returned);

test('模板用到的名字都是组件成员或 Vue 内置属性', () => {
  const { code, errors } = compileTemplate({ source: descriptor.template.content, filename: 'ClassificationResultEditor.vue', id: 'editor' });
  assert.deepEqual(errors, []);
  const used = new Set([...code.matchAll(/_ctx\.([A-Za-z_$][\w$]*)/g)].map((match) => match[1]));
  const provided = new Set([...methods, ...computed, ...data, ...props, ...VUE_BUILTINS]);
  const missing = [...used].filter((name) => !provided.has(name)).sort();
  assert.deepEqual(missing, [], `模板里这些名字不是组件成员（import 的函数模板解析不到，要包成 methods）：${missing.join(', ')}`);
});

test('成员表读到了 methods / computed / data（静态核对自身没有读空）', () => {
  assert.ok(methods.length > 20, `methods 只读到 ${methods.length} 个`);
  assert.ok(computed.length > 0);
  assert.ok(data.length > 0);
  assert.ok(methods.includes('saveDrawing') && data.includes('rollbackPending'));
});
