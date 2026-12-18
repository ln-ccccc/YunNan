import { hasUnsavedEdits } from './unsavedEdits.js';

// 重新登录提示的实现；默认用 Element Plus 的确认框（见 reloginPrompt.js，按需加载），单测可替换
let reloginPrompt = null;
let promptInFlight = null;

export function setReloginPrompt(impl) {
  reloginPrompt = typeof impl === 'function' ? impl : null;
}

function loginTarget(reason, withRedirect) {
  const currentPath = `${window.location.pathname}${window.location.search}`;
  const params = new URLSearchParams();
  if (withRedirect && currentPath && !currentPath.startsWith('/login')) {
    params.set('redirect', currentPath);
  }
  if (reason) {
    params.set('reason', reason);
  }
  return params.toString() ? `/login?${params.toString()}` : '/login';
}

export function redirectToLegacyLogin(reason = '') {
  if (typeof window === 'undefined') return;

  const target = loginTarget(reason, true);
  if (`${window.location.pathname}${window.location.search}` === target) return;

  // 页面上有未保存的编辑时不离开（2026-12-01 使用人视角审视）：跳转会触发浏览器原生的
  //“离开此页”确认，实测连续弹两次，用户一点“离开”编辑就没了；点“取消”留下也没有任何指引。
  // 改为留在原页并提示去新标签页重新登录——登录 Cookie 同源共享，回来后直接再保存即可
  if (hasUnsavedEdits()) {
    promptReloginWithoutLeaving(reason);
    return;
  }

  window.location.assign(target);
}

async function promptReloginWithoutLeaving(reason) {
  // 同一时刻的多个 401（保存、校验各发一次）只提示一次
  if (promptInFlight) return promptInFlight;
  const run = async () => {
    const impl = reloginPrompt || (await import('./reloginPrompt.js')).showReloginPrompt;
    await impl(reason);
  };
  promptInFlight = run().catch(() => {}).finally(() => {
    promptInFlight = null;
  });
  return promptInFlight;
}
