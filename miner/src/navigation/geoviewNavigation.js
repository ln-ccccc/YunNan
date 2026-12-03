export function buildGeoViewUrl(configuredUrl, currentLocation, projectId) {
  const target = new URL(configuredUrl, currentLocation.href);
  target.hostname = currentLocation.hostname;
  target.pathname = '/segmentation';
  target.search = '';
  target.hash = '';
  const value = Number(projectId);
  if (Number.isSafeInteger(value) && value > 0) {
    target.searchParams.set('project_id', String(value));
  }
  return target.toString();
}

// 部署默认配置里的 localhost/127.0.0.1 换成用户实际打开页面的主机名（前端审查 FR-01）。
// 用字符串替换而非 URL 解析：瓦片模板里的 {z}/{x}/{y} 会被 URL 编码
export function rebaseLoopbackHost(url, currentLocation) {
  const value = String(url || '');
  const hostname = currentLocation?.hostname;
  if (!hostname) return value;
  return value.replace(/^(https?:\/\/)(localhost|127\.0\.0\.1)(?=[:/]|$)/i, `$1${hostname}`);
}

// 编辑器直跳地址：只取配置基地址的 origin（残留路径/hash 会污染路由，
// 被 GeoView 根路由重定向吞掉——2026-09-25 实测 P1），result_id 缺省时不带参。
export function buildGeoViewEditorUrl(configuredUrl, currentLocation, projectId, resultId) {
  const origin = new URL(configuredUrl, currentLocation.href).origin;
  const target = new URL('/classification-results/editor', origin);
  // 与 buildGeoViewUrl 同规则取当前页面主机名：部署默认配置是 localhost:3000，
  // 用户从其他电脑按 IP 打开 Miner 时"编辑矢量"会跳到用户自己的电脑（前端审查 FR-01）
  if (currentLocation?.hostname) target.hostname = currentLocation.hostname;
  const value = Number(projectId);
  if (Number.isSafeInteger(value) && value > 0) {
    target.searchParams.set('project_id', String(value));
  }
  const resultValue = Number(resultId);
  if (Number.isSafeInteger(resultValue) && resultValue > 0) {
    target.searchParams.set('result_id', String(resultValue));
  }
  return target.toString();
}
