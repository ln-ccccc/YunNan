import { ElMessageBox } from 'element-plus';

// 有未保存编辑时的登录过期提示（见 authRedirect.js）。单独成文件是为了不让 authRedirect
// 在模块加载时就依赖 Element Plus，便于单测。
export async function showReloginPrompt(reason) {
  try {
    await ElMessageBox.confirm(
      '本页未保存的修改已经保留，不会丢失。请点“去重新登录”，在新标签页完成登录后回到本页，再点一次“保存新版本”。',
      reason === 'expired' ? '登录已失效' : '需要登录',
      {
        confirmButtonText: '去重新登录（新标签页）',
        cancelButtonText: '稍后再说',
        type: 'warning',
        closeOnClickModal: false,
        distinguishCancelAndClose: true,
      },
    );
    // 不带 redirect：新标签页登录后落到默认页，避免又打开一个编辑器与本页的未保存编辑混淆
    window.open(`/login?reason=${encodeURIComponent(reason || '')}`, '_blank', 'noopener');
  } catch {
    // 用户选择“稍后再说”：留在原页继续编辑
  }
}
