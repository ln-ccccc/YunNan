import test from 'node:test';
import assert from 'node:assert/strict';
import { rememberInterpretationReturn, takeInterpretationReturn } from '../src/utils/interpretationReturnState.js';

function storage() {
  const values = new Map();
  return { setItem: (k, v) => values.set(k, v), getItem: (k) => values.get(k) ?? null, removeItem: (k) => values.delete(k) };
}

test('编辑返回后恢复可访问项目，状态只使用一次', () => {
  const session = storage();
  rememberInterpretationReturn(session, '85');
  assert.equal(takeInterpretationReturn(session, [{ id: 85 }, { id: 119 }]), 85);
  assert.equal(takeInterpretationReturn(session, [{ id: 85 }]), null);
});

test('不存在、非法或不可读的项目不会被恢复', () => {
  const session = storage();
  rememberInterpretationReturn(session, 85);
  assert.equal(takeInterpretationReturn(session, [{ id: 119 }]), null);
  assert.equal(takeInterpretationReturn(session, [{ id: 85 }]), null);
  rememberInterpretationReturn(session, '-2');
  assert.equal(takeInterpretationReturn(session, [{ id: -2 }]), null);
  const blocked = { setItem() { throw Error('blocked'); }, getItem() { throw Error('blocked'); } };
  assert.doesNotThrow(() => rememberInterpretationReturn(blocked, 85));
  assert.equal(takeInterpretationReturn(blocked, [{ id: 85 }]), null);
});
