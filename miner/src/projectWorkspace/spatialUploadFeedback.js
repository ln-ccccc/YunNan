// 底图网页上传失败时的提示（纯函数，项目工作台 ProjectWorkspace 用）。
//
// 背景（2026-12-01 真实 Edge 验收）：124MB 底图分片上传在第二片中途断网，面板只显示
// axios 的英文原文 “Network Error”。分片会话按文件内容摘要幂等（init 返回已收分片并跳过），
// 用户重新选择同一文件就能续传——这一点必须告诉用户，否则只能从头再传或者放弃。
import { shouldUseChunkedUpload } from '../utils/basemapChunking.js';
import { requestFailureReason } from '../utils/displayHelpers.js';
import { workspaceErrorMessage } from './requestErrorMessage.js';

export function basemapUploadFailureMessage(error, fileSize) {
  const reason = requestFailureReason(error);
  if (!reason) return workspaceErrorMessage(error, '底图上传失败');
  const resume = shouldUseChunkedUpload(Number(fileSize) || 0)
    ? '；已上传的分片会保留，重新选择同一文件即可续传'
    : '；请检查网络后重新选择文件上传';
  return `底图上传中断（${reason}）${resume}`;
}
