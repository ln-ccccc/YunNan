// 项目工作台的错误文案（ProjectWorkspace 的 messageFrom，纯函数便于回归）。
//
// 取值顺序：后端 msg → 请求层错误的中文原因 → 本地代码主动抛出的说明 → 回退文案。
// 背景（2026-12-01 真实 Edge 验收）：原先把 axios 的 error.message 排在回退文案之前，
// 断网时面板直接显示英文 “Network Error”，HTTP 错误没有 msg 时显示
// “Request failed with status code 500”。本地代码主动抛出的中文说明（如
// “底图 x 无法规划分片”）不是 axios 错误，仍要原样显示。
import { requestFailureReason } from '../utils/displayHelpers.js';

export function workspaceErrorMessage(error, fallback) {
  const data = error?.response?.data;
  if (data?.msg || data?.error) return data.msg || data.error;
  const reason = requestFailureReason(error);
  if (reason) return `${fallback}：${reason}`;
  if (error?.isAxiosError !== true && error?.message) return error.message;
  return fallback;
}
