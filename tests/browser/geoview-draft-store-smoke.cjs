'use strict';
// 在独立浏览器上下文中验证 IndexedDB；不访问项目接口或生产数据。
const assert = require('node:assert/strict');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_PACKAGE || 'playwright');

(async () => {
  const source = fs.readFileSync(path.join(__dirname, '../../frontend/src/utils/editDraftStore.js'));
  const server = http.createServer((req, res) => {
    res.setHeader('Content-Type', req.url === '/store.js' ? 'text/javascript' : 'text/html');
    res.end(req.url === '/store.js' ? source : '<!doctype html><title>draft test</title>');
  });
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ channel: 'msedge', headless: true });
    const context = await browser.newContext();
    const first = await context.newPage();
    const second = await context.newPage();
    const url = `http://127.0.0.1:${server.address().port}`;
    await Promise.all([first.goto(url), second.goto(url)]);
    const write = (page, id, revision) => page.evaluate(async ({ id, revision }) => {
      const store = await import('/store.js');
      const key = store.sessionDraftKey(85, 11, id);
      return store.saveEditDraft(key, { baseRevision: revision, drawJson: JSON.stringify({ id }), updatedAt: revision });
    }, { id, revision });
    assert.equal(await write(first, 'first', 1), true);
    assert.equal(await write(second, 'second', 2), true);
    await first.evaluate(async () => {
      const store = await import('/store.js');
      await store.saveEditDraft(store.draftKey(85, 11), { baseRevision: 0, drawJson: '{}', updatedAt: 0 });
      await store.saveEditDraft(store.sessionDraftKey(85, 110, 'other'), { baseRevision: 0, drawJson: '{}', updatedAt: 0 });
      await store.clearEditDraft(store.sessionDraftKey(85, 11, 'first'));
    });
    const remaining = await second.evaluate(async () => (await (await import('/store.js')).loadResultDrafts(85, 11)));
    assert.deepEqual(remaining.map(({ key }) => key), ['85:11:second', '85:11']);
    assert.equal(remaining[0].draft.baseRevision, 2);
    const oldSnapshot = remaining[0].draft;
    assert.equal(await write(second, 'second', 3), true);
    const deletedOld = await first.evaluate(async ({ oldSnapshot }) => {
      const store = await import('/store.js');
      if (typeof store.clearEditDraftIfUnchanged !== 'function') return 'missing';
      return store.clearEditDraftIfUnchanged('85:11:second', oldSnapshot);
    }, { oldSnapshot });
    assert.equal(deletedOld, 'changed', '其他标签更新后的草稿不能被旧确认删除');
    const latest = await second.evaluate(async () => (await (await import('/store.js')).loadEditDraft('85:11:second')));
    assert.equal(latest.baseRevision, 3);
    const deletedCurrent = await first.evaluate(async ({ latest }) => {
      const store = await import('/store.js');
      return store.clearEditDraftIfUnchanged('85:11:second', latest);
    }, { latest });
    assert.equal(deletedCurrent, 'deleted');
    assert.equal(await second.evaluate(async () => (await (await import('/store.js')).loadEditDraft('85:11:second'))), null);
    console.log('PASS: 独立会话草稿、旧草稿兼容及按成果隔离');
  } finally {
    if (browser) await browser.close();
    await new Promise((resolve) => server.close(resolve));
  }
})().catch((error) => { console.error(error); process.exitCode = 1; });
