// “页面上有没有未保存的编辑”的全局登记处（2026-12-01 使用人视角审视）。
//
// 登录过期时 HTTP 拦截器会跳转登录页；编辑器里没保存的修改会随跳转丢失。拦截器在模块层、
// 拿不到组件状态，由持有未保存状态的组件（矢量编辑器）在挂载时登记一个读取函数。
// 这里只做登记与询问，不保存任何业务数据。

let provider = null;

// fn 返回真表示当前有未保存的编辑；传 null 取消登记
export function setUnsavedEditsProvider(fn) {
  provider = typeof fn === 'function' ? fn : null;
}

export function hasUnsavedEdits() {
  try {
    return Boolean(provider && provider());
  } catch {
    return false;
  }
}
