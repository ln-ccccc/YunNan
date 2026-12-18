import { fetchBackend } from './backendFetch.js';

const backendBaseUrl = (process.env.GEOVIEW_BACKEND_URL || 'http://localhost:5008').replace(/\/$/, '');

async function requestJson(method, path, { query, body, cookie, timeoutMs = 15000 } = {}) {
  const url = new URL(`${backendBaseUrl}${path}`);
  Object.entries(query || {}).forEach(([key, value]) => {
    if (value !== null && value !== undefined && value !== '') {
      url.searchParams.set(key, String(value));
    }
  });

  const response = await fetchBackend(url, {
    method,
    headers: {
      ...(body ? { 'content-type': 'application/json' } : {}),
      ...(cookie ? { cookie } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
    signal: AbortSignal.timeout(timeoutMs),
  });
  const text = await response.text();
  let parsed;
  try {
    parsed = text ? JSON.parse(text) : {};
  } catch (_) {
    parsed = { success: false, code: 1, msg: text || 'Invalid JSON response' };
  }
  return { status: response.status, body: parsed };
}

/**
 * 路由参数校验错误：BFF 在向上游发请求之前抛出，status 固定 400。
 * 路由层按 error.status 识别后回 400 + 校验文案；文案由 BFF 依字段名生成、不含上游
 * 细节，可回显。此前抛的是普通 Error，被路由 catch 兜成 502「上游服务不可用，请稍后
 * 重试」，把客户端传错参数误报成上游故障并诱导重试（2026-11-23 D2）。
 */
export class RouteParamError extends Error {
  status = 400;

  constructor(message) {
    super(message);
    this.name = 'RouteParamError';
  }
}

function positiveRouteId(value, fieldName) {
  const raw = String(value ?? '');
  if (!/^[1-9]\d*$/.test(raw)) {
    throw new RouteParamError(`${fieldName}参数不合法`);
  }
  return raw;
}

async function requestBinary(method, path, { cookie, timeoutMs = 30000 } = {}) {
  const url = new URL(`${backendBaseUrl}${path}`);
  const response = await fetchBackend(url, {
    method,
    headers: cookie ? { cookie } : {},
    signal: AbortSignal.timeout(timeoutMs),
  });
  return {
    status: response.status,
    contentType: response.headers.get('content-type') || 'application/octet-stream',
    contentDisposition: response.headers.get('content-disposition') || '',
    body: Buffer.from(await response.arrayBuffer()),
  };
}

/**
 * GB 级大文件流式转发：不整读进内存（requestBinary 的 arrayBuffer 会让 5GB
 * 影像在 BFF 驻留 5GB 堆，两路并发即 OOM）。返回 web 流由路由层 pipe 给响应。
 * 超时只约束建立阶段（30s）：响应头到达即 clearTimeout，body 读取无总时限
 * （后端 gunicorn 自带 1800s 兜底）。不能用 AbortSignal.timeout——它会覆盖
 * 整个响应生命周期，GB 级下载超 30s 即被客户端主动掐断（2026-10-24 审查 P1-3）。
 * controller 一并返回：路由层在客户端断连时 abort，避免上游继续无效传输。
 */
async function requestBinaryStream(method, path, { cookie, connectTimeoutMs = 30000 } = {}) {
  const url = new URL(`${backendBaseUrl}${path}`);
  const controller = new AbortController();
  const connectTimer = setTimeout(() => controller.abort(), connectTimeoutMs);
  let response;
  try {
    response = await fetchBackend(url, {
      method,
      headers: cookie ? { cookie } : {},
      signal: controller.signal,
    });
  } finally {
    clearTimeout(connectTimer);
  }
  return {
    status: response.status,
    contentType: response.headers.get('content-type') || 'application/octet-stream',
    contentDisposition: response.headers.get('content-disposition') || '',
    contentLength: response.headers.get('content-length'),
    stream: response.body,
    controller,
  };
}

export const projectApi = {
  request(method, path, options = {}) {
    return requestJson(method, path, options);
  },
  listProjects(query, cookie) {
    return requestJson('GET', '/api/projects', { query, cookie });
  },
  createProject(payload, cookie) {
    return requestJson('POST', '/api/projects', { body: payload, cookie });
  },
  listRetainedBasemaps(projectId, cookie) {
    return requestJson(
      'GET',
      `/api/projects/${positiveRouteId(projectId, '项目')}/spatial/basemaps/retained`,
      { cookie },
    );
  },
  reactivateProjectBasemap(projectId, resourceId, payload, cookie) {
    return requestJson(
      'POST',
      `/api/projects/${positiveRouteId(projectId, '项目')}/spatial/basemaps/${positiveRouteId(resourceId, '底图')}/reactivate`,
      { body: payload, cookie },
    );
  },
  // 导出制品/快照清单同样走流式：制品可达百 MB，整读会让 BFF 堆随文件大小线性增长
  getProjectExportArtifact(projectId, exportId, cookie) {
    return requestBinaryStream(
      'GET',
      `/api/projects/${positiveRouteId(projectId, '项目')}/exports/${positiveRouteId(exportId, '导出')}/artifact`,
      { cookie },
    );
  },
  getProjectBackupManifest(projectId, backupId, cookie) {
    return requestBinaryStream(
      'GET',
      `/api/projects/${positiveRouteId(projectId, '项目')}/backups/${positiveRouteId(backupId, '快照')}/manifest`,
      { cookie },
    );
  },
  getProjectInferenceOutput(projectId, fid, filename, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    const safeFid = positiveRouteId(fid, '矿山');
    const rawFilename = String(filename ?? '');
    const allowedFilename = new RegExp(`^${safeFid}\\+\\d{4}(?:_src)?\\.png$`);
    if (!allowedFilename.test(rawFilename)) {
      throw new Error('推理结果文件名不合法');
    }
    return requestBinary(
      'GET',
      `/api/projects/${safeProjectId}/outputs/inference/${safeFid}/${encodeURIComponent(rawFilename)}`,
      { cookie },
    );
  },
  getClassificationSourceImageryPng(projectId, resultId, cookie) {
    // 后端首次请求要按矿区裁切重投影并缓存（大图可能几十秒），放宽到 2 分钟
    return requestBinary(
      'GET',
      `/api/projects/${positiveRouteId(projectId, '项目')}/classification-results/${positiveRouteId(resultId, '成果')}/source-imagery.png`,
      { cookie, timeoutMs: 120000 },
    );
  },
  getProjectDetail(projectId, cookie) {
    return requestJson('GET', `/api/projects/${projectId}`, { cookie });
  },
  deleteProject(projectId, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    return requestJson('DELETE', `/api/projects/${safeProjectId}`, { cookie });
  },
  batchArchiveProjects(body, cookie) {
    return requestJson('POST', '/api/projects/batch/archive', { body, cookie });
  },
  batchDeleteProjects(body, cookie) {
    return requestJson('POST', '/api/projects/batch/delete', { body, cookie });
  },
  listTrashProjects(cookie) {
    return requestJson('GET', '/api/projects/trash', { cookie });
  },
  undeleteProject(projectId, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    return requestJson('POST', `/api/projects/${safeProjectId}/undelete`, { body: {}, cookie });
  },
  purgeProject(projectId, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    return requestJson('DELETE', `/api/projects/${safeProjectId}/purge`, { cookie });
  },
  importBackupManifest(projectId, body, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    return requestJson('POST', `/api/projects/${safeProjectId}/backups/import`, { body, cookie });
  },
  listClassificationResults(projectId, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    return requestJson('GET', `/api/projects/${safeProjectId}/classification-results`, { cookie });
  },
  listImageryCandidates(projectId, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    return requestJson('GET', `/api/projects/${safeProjectId}/imagery/candidates`, { cookie });
  },
  imageryPreview(projectId, source, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    // 降采样读（GB 级源走金字塔），放宽到 5 分钟防慢存储误报
    return requestJson('GET', `/api/projects/${safeProjectId}/imagery/preview`, {
      cookie,
      query: { source },
      timeoutMs: 300000,
    });
  },
  clipImagery(projectId, body, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    // GB 级影像全窗读+LZW 写与 slice 同为长请求（收官审查 C4：15s 默认曾致误报）
    return requestJson('POST', `/api/projects/${safeProjectId}/imagery/clip`, { body, cookie, timeoutMs: 600000 });
  },
  sliceImagery(projectId, body, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    // GB 级影像切片是长请求（读全图分窗写片），超时放宽到 10 分钟
    return requestJson('POST', `/api/projects/${safeProjectId}/imagery/slice`, { body, cookie, timeoutMs: 600000 });
  },
  getMineTraceability(projectId, fid, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    const safeFid = positiveRouteId(fid, '矿山');
    return requestJson(
      'GET',
      `/api/projects/${safeProjectId}/mines/${safeFid}/traceability`,
      { cookie },
    );
  },
  getProjectOriginalImageryDownload(projectId, jobId, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    const safeJobId = String(jobId ?? '');
    if (!/^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(safeJobId)) {
      throw new Error('推理任务标识不合法');
    }
    // 原始影像可达 GB 级：流式转发，BFF 内存占用与文件大小解耦（2026-09-22 审查 P2）
    return requestBinaryStream(
      'GET',
      `/api/projects/${safeProjectId}/mines/original-imagery/${safeJobId}/download`,
      { cookie },
    );
  },
  getProjectOverview(projectId, cookie) {
    return requestJson('GET', `/api/projects/${projectId}/overview`, { cookie });
  },
  listProjectAssets(projectId, query, cookie) {
    return requestJson('GET', `/api/projects/${projectId}/assets`, { query, cookie });
  },
  updateProject(projectId, payload, cookie) {
    return requestJson('PATCH', `/api/projects/${projectId}`, { body: payload, cookie });
  },
  replaceProjectMines(projectId, payload, cookie) {
    return requestJson('PUT', `/api/projects/${projectId}/mines`, { body: payload, cookie });
  },
  createProjectDataset(projectId, payload, cookie) {
    return requestJson('POST', `/api/projects/${projectId}/datasets`, { body: payload, cookie });
  },
  deleteProjectDataset(projectId, datasetId, cookie) {
    const safeProjectId = positiveRouteId(projectId, '项目');
    const safeDatasetId = positiveRouteId(datasetId, '数据集');
    return requestJson('DELETE', `/api/projects/${safeProjectId}/datasets/${safeDatasetId}`, { cookie });
  },
  getProjectTimeline(projectId, cookie) {
    return requestJson('GET', `/api/projects/${projectId}/timeline`, { cookie });
  },
  archiveProject(projectId, payload = {}, cookie) {
    return requestJson('POST', `/api/projects/${projectId}/archive`, { body: payload, cookie });
  },
  restoreProject(projectId, payload = {}, cookie) {
    return requestJson('POST', `/api/projects/${projectId}/restore`, { body: payload, cookie });
  },
  createProjectExport(projectId, payload, cookie) {
    // 后端同步生成导出制品（非后台任务）：项目 10 的 xlsx 台账实测约 55s。沿用默认 15s
    // 会造成「BFF 先回 502、后端仍继续生成并落一条 completed 记录」，用户看到失败去重试
    // 即重复建档（2026-11-23 D1）。与 clip/slice 长请求先例对齐放宽到 10 分钟（生产
    // compose 的 gunicorn 超时 WEB_TIMEOUT_SECONDS=1800 更宽，不会先于 BFF 断开）；前端
    // 失败分支据此改为先刷新列表、不诱导重试（见 src/projectWorkspace/exportRequestFeedback.js）。
    return requestJson('POST', `/api/projects/${projectId}/exports`, {
      body: payload,
      cookie,
      timeoutMs: 600000,
    });
  },
  listProjectExports(projectId, cookie) {
    return requestJson('GET', `/api/projects/${projectId}/exports`, { cookie });
  },
  createProjectBackup(projectId, payload, cookie) {
    return requestJson('POST', `/api/projects/${projectId}/backups`, { body: payload, cookie });
  },
  listProjectBackups(projectId, cookie) {
    return requestJson('GET', `/api/projects/${projectId}/backups`, { cookie });
  },
  restoreProjectBackup(projectId, backupId, payload = {}, cookie) {
    return requestJson('POST', `/api/projects/${projectId}/backups/${backupId}/restore`, { body: payload, cookie });
  },
};
