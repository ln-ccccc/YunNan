import axios from 'axios';
import { computed, onScopeDispose, ref } from 'vue';

import { pollInferenceJob } from '../services/inferencePolling.js';
import { formatInferenceFailure, formatInferenceUnavailable } from '../utils/inferenceFailureText.js';
import { createProjectWorkspaceApi } from '../projectWorkspace/projectWorkspaceApi.js';

const rawMinerApiBase = import.meta.env.VITE_MINER_API_BASE_URL;
const MINER_API_BASE_URL = rawMinerApiBase ? String(rawMinerApiBase).replace(/\/$/, '') : '';
const apiUrl = (path) => `${MINER_API_BASE_URL}${path}`;

export function useProjectInference(resolveProjectId) {
  const getProjectId = () => Number(typeof resolveProjectId === 'function' ? resolveProjectId() : resolveProjectId);

  const inferenceRunning = ref(false);
  const inferenceResult = ref(null);
  const inferenceError = ref('');
  const imageryAssets = ref([]);
  const imageryAssetsLoading = ref(false);
  const imageryAssetsError = ref('');

  const projectOverview = ref(null);
  const availabilityError = ref('');
  const selectedOverview = computed(() =>
    Number(projectOverview.value?.project_id) === getProjectId() ? projectOverview.value : null,
  );
  const canStartInference = computed(() => selectedOverview.value?.capabilities?.can_start_inference === true);
  const inferenceUnavailableReason = computed(() => {
    if (canStartInference.value || !getProjectId()) return '';
    if (!selectedOverview.value) return availabilityError.value || '正在核对项目推理条件…';
    return formatInferenceUnavailable(selectedOverview.value);
  });
  let disposed = false;
  let pendingAvailability = null;
  let assetRequest = 0;
  onScopeDispose(() => { disposed = true; });

  const projectApi = createProjectWorkspaceApi({
    baseUrl: MINER_API_BASE_URL,
  });

  const refreshInferenceAvailability = () => {
    const projectId = getProjectId();
    if (!projectId || disposed) return Promise.resolve(false);
    if (pendingAvailability?.projectId === projectId) return pendingAvailability.done;

    availabilityError.value = '';
    const request = { projectId };
    pendingAvailability = request;
    const current = () => !disposed && pendingAvailability === request && getProjectId() === projectId;
    request.done = projectApi.loadOverview(projectId).then((overview) => {
      if (!current()) return false;
      projectOverview.value = overview;
      return canStartInference.value;
    }).catch(() => {
      if (current()) {
        projectOverview.value = null;
        availabilityError.value = '项目推理条件读取失败，请重新进入后重试';
      }
      return false;
    }).finally(() => {
      if (pendingAvailability === request) pendingAvailability = null;
    });
    return request.done;
  };

  const loadImageryAssets = async () => {
    const projectId = getProjectId();
    const request = ++assetRequest;
    const current = () => !disposed && assetRequest === request && getProjectId() === projectId;
    imageryAssets.value = [];
    imageryAssetsLoading.value = true;
    imageryAssetsError.value = '';
    try {
      const response = await projectApi.loadAssets(projectId, { type: 'imagery', status: 'ready' });
      if (current()) imageryAssets.value = response?.items || [];
    } catch (error) {
      if (current()) imageryAssetsError.value = error?.message || '推理影像加载失败';
    } finally {
      if (current()) imageryAssetsLoading.value = false;
    }
  };

  const runProjectInference = async ({ datasetId, year = '', device = 'auto' } = {}) => {
    if (inferenceRunning.value || disposed) return null;
    const projectId = getProjectId();
    const isCurrent = () => !disposed && getProjectId() === projectId;
    inferenceRunning.value = true;
    inferenceError.value = '';
    inferenceResult.value = null;
    try {
      const allowed = await refreshInferenceAvailability();
      if (!isCurrent()) return null;
      if (!allowed) throw new Error(inferenceUnavailableReason.value || '项目当前不能启动推理');
      const payload = {
        project_id: projectId,
        dataset_id: Number(datasetId),
        device,
      };
      if (year) payload.year = year;
      const res = await axios.post(apiUrl('/api/inference/jobs'), payload);
      if (!isCurrent()) return null;
      const createdJob = res?.data?.data;
      if (!createdJob?.id) throw new Error('推理任务创建后未返回任务编号');
      inferenceResult.value = createdJob;
      const terminalJob = await pollInferenceJob({
        jobId: createdJob.id,
        getJob: async (jobId) => {
          const jobRes = await axios.get(apiUrl(`/api/inference/jobs/${encodeURIComponent(jobId)}`));
          return jobRes?.data?.data;
        },
        onUpdate: (job) => {
          if (isCurrent()) inferenceResult.value = job;
        },
        isCancelled: () => !isCurrent(),
      });
      if (terminalJob.status === 'failed' || terminalJob.status === 'cancelled') {
        throw new Error(terminalJob?.error?.message || `推理任务${terminalJob.status === 'cancelled' ? '已取消' : '失败'}`);
      }
      return terminalJob;
    } catch (e) {
      if (e?.cancelled) {
        // 组件已销毁：不再写状态，静默退出轮询链
        throw e;
      }
      if (isCurrent()) inferenceError.value = formatInferenceFailure(e);
      throw e;
    } finally {
      if (!disposed) inferenceRunning.value = false;
    }
  };

  return {
    inferenceRunning,
    inferenceResult,
    inferenceError,
    imageryAssets,
    imageryAssetsLoading,
    imageryAssetsError,
    canStartInference,
    inferenceUnavailableReason,
    refreshInferenceAvailability,
    loadImageryAssets,
    runProjectInference,
  };
}
