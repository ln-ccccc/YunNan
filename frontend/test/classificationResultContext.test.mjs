import test from 'node:test';
import assert from 'node:assert/strict';

import {
  buildClassificationResultRoute,
  readClassificationResultContext,
} from '../src/utils/classificationResultContext.mjs';
import * as resultContext from '../src/utils/classificationResultContext.mjs';

test('readClassificationResultContext accepts one positive safe project and result id', () => {
  assert.deepEqual(
    readClassificationResultContext('?project_id=17&result_id=29'),
    { projectId: 17, resultId: 29 },
  );
});

test('返回地址只接受固定来源，且使用配置的 Miner 源', () => {
  assert.equal(typeof resultContext.buildMinerReturnUrl, 'function');
  const { buildMinerReturnUrl } = resultContext;
  assert.equal(buildMinerReturnUrl('?source=editing', 'http://localhost:24000', '192.168.1.8'), 'http://192.168.1.8:24000/#/editing');
  assert.equal(buildMinerReturnUrl('?source=interpretation', 'https://miner.example/base', 'viewer.example'), 'https://miner.example/#/interpretation');
  assert.equal(buildMinerReturnUrl('?source=editing&source=interpretation', 'http://localhost:24000', 'localhost'), null);
  assert.equal(buildMinerReturnUrl('?source=https://evil.example', 'http://localhost:24000', 'localhost'), null);
  assert.equal(buildMinerReturnUrl('?source=editing&return_to=https://evil.example', 'http://localhost:24000', 'localhost'), 'http://localhost:24000/#/editing');
  assert.equal(buildMinerReturnUrl('?source=editing', 'javascript:alert(1)', 'localhost'), null);
});

test('readClassificationResultContext rejects missing, ambiguous, and invalid ids', () => {
  const invalidSearches = [
    '',
    '?project_id=17',
    '?result_id=29',
    '?project_id=0&result_id=29',
    '?project_id=-1&result_id=29',
    '?project_id=17&result_id=0',
    '?project_id=17&result_id=7.0',
    '?project_id=17&result_id=7e0',
    '?project_id=17&result_id=not-a-number',
    '?project_id=17&project_id=18&result_id=29',
    '?project_id=17&result_id=29&result_id=30',
    '?project_id=9007199254740992&result_id=29',
    '?project_id=17&result_id=9007199254740992',
  ];

  invalidSearches.forEach((search) => {
    assert.equal(readClassificationResultContext(search), null, search);
  });
});

test('buildClassificationResultRoute emits the editor path only for valid ids', () => {
  assert.equal(
    buildClassificationResultRoute(17, '29'),
    '/classification-results/editor?project_id=17&result_id=29',
  );
  assert.equal(buildClassificationResultRoute(0, 29), null);
  assert.equal(buildClassificationResultRoute(17, '7e0'), null);
  assert.equal(buildClassificationResultRoute(17, 9007199254740992), null);
});
