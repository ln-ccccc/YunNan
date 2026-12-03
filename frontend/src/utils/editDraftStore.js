// 编辑器草稿（2026-12-01 使用人可靠性）：未保存的编辑随改动写进浏览器本地（IndexedDB）。
// 误刷新、误关闭标签页、浏览器崩溃之后重新打开同一成果，可以把草稿恢复到画布。
// 只在本机、按「项目 + 成果」存一份；保存成功、放弃修改或用户丢弃草稿后清除。
//
// 草稿只依赖「成果 + 基准版本号」：恢复时基准版本对得上才恢复，对不上（成果已有新版本）
// 不恢复，避免把旧版本上的修改盖到新版本上。

const DB_NAME = 'geoview-edit-drafts';
const STORE_NAME = 'drafts';
const DB_VERSION = 1;

let dbPromise = null;

function openDb() {
  if (!dbPromise) {
    dbPromise = new Promise((resolve, reject) => {
      if (typeof indexedDB === 'undefined') {
        reject(new Error('当前浏览器不支持本地草稿'));
        return;
      }
      const request = indexedDB.open(DB_NAME, DB_VERSION);
      request.onupgradeneeded = () => {
        const db = request.result;
        if (!db.objectStoreNames.contains(STORE_NAME)) db.createObjectStore(STORE_NAME);
      };
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error || new Error('本地草稿库打开失败'));
      // 低版本连接没关时升级会被阻塞：当打不开处理，草稿功能退化为没有，不影响编辑
      request.onblocked = () => reject(new Error('本地草稿库被其他页面占用'));
    }).catch((error) => {
      dbPromise = null;
      throw error;
    });
  }
  return dbPromise;
}

function run(mode, operation) {
  return openDb().then(
    (db) => new Promise((resolve, reject) => {
      const transaction = db.transaction(STORE_NAME, mode);
      const request = operation(transaction.objectStore(STORE_NAME));
      transaction.oncomplete = () => resolve(request ? request.result : undefined);
      transaction.onabort = () => reject(transaction.error || new Error('本地草稿读写被中止'));
      transaction.onerror = () => reject(transaction.error || new Error('本地草稿读写失败'));
    }),
  );
}

export function draftKey(projectId, resultId) {
  return `${projectId}:${resultId}`;
}

export function sessionDraftKey(projectId, resultId, sessionId) {
  return `${draftKey(projectId, resultId)}:${sessionId}`;
}

export function draftBelongsToResult(key, projectId, resultId) {
  const prefix = draftKey(projectId, resultId);
  return typeof key === 'string' && (key === prefix || key.startsWith(`${prefix}:`));
}

// 兼容旧版单条草稿，并为不同编辑标签页保留各自的草稿。
export async function loadResultDrafts(projectId, resultId) {
  try {
    const db = await openDb();
    return await new Promise((resolve, reject) => {
      const drafts = [];
      const transaction = db.transaction(STORE_NAME, 'readonly');
      const request = transaction.objectStore(STORE_NAME).openCursor();
      request.onsuccess = () => {
        const cursor = request.result;
        if (!cursor) return;
        const draft = cursor.value;
        if (draftBelongsToResult(cursor.key, projectId, resultId) && draft && typeof draft.drawJson === 'string') {
          drafts.push({ key: cursor.key, draft });
        }
        cursor.continue();
      };
      transaction.oncomplete = () => resolve(drafts.sort((a, b) => (b.draft.updatedAt || 0) - (a.draft.updatedAt || 0)));
      transaction.onabort = transaction.onerror = () => reject(transaction.error || new Error('本地草稿读取失败'));
    });
  } catch (error) {
    console.warn('[edit-draft] 草稿读取失败', error);
    return null;
  }
}

/** 写入草稿（整体覆盖同一条）。成功返回 true；浏览器不支持或写失败返回 false，不影响编辑。 */
export async function saveEditDraft(key, draft) {
  try {
    await run('readwrite', (store) => store.put(draft, key));
    return true;
  } catch (error) {
    console.warn('[edit-draft] 草稿保存失败', error);
    return false;
  }
}

export async function loadEditDraft(key) {
  try {
    const draft = await run('readonly', (store) => store.get(key));
    return draft && typeof draft === 'object' && typeof draft.drawJson === 'string' ? draft : null;
  } catch (error) {
    console.warn('[edit-draft] 草稿读取失败', error);
    return null;
  }
}

export async function clearEditDraft(key) {
  try {
    await run('readwrite', (store) => store.delete(key));
    return true;
  } catch (error) {
    console.warn('[edit-draft] 草稿清除失败', error);
    return false;
  }
}

/** 只删除用户确认时看到的草稿，避免删除其他标签页之后写入的新内容。 */
export async function clearEditDraftIfUnchanged(key, draft) {
  try {
    const expected = JSON.stringify(draft);
    const db = await openDb();
    return await new Promise((resolve, reject) => {
      const transaction = db.transaction(STORE_NAME, 'readwrite');
      const store = transaction.objectStore(STORE_NAME);
      const request = store.get(key);
      let result = 'changed';
      request.onsuccess = () => {
        if (request.result !== undefined && JSON.stringify(request.result) === expected) {
          store.delete(key);
          result = 'deleted';
        }
      };
      transaction.oncomplete = () => resolve(result);
      transaction.onabort = transaction.onerror = () => reject(transaction.error || new Error('本地草稿删除失败'));
    });
  } catch (error) {
    console.warn('[edit-draft] 草稿清除失败', error);
    return 'failed';
  }
}

/**
 * 打开成果时这份草稿怎么处置（纯函数，界面与测试共用）。
 *   none       没有草稿
 *   restore    草稿基于当前版本 → 可以恢复到画布
 *   stale      草稿基于旧版本（成果已有新版本）→ 不恢复，只允许下载留存
 */
export function decideDraftAction(draft, currentRevision) {
  if (!draft || typeof draft.drawJson !== 'string') return 'none';
  return Number(draft.baseRevision) === Number(currentRevision) ? 'restore' : 'stale';
}
