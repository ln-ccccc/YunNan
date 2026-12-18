import { ref, unref } from 'vue';
import axios from 'axios';
import { saveBlobAsFile } from '../utils/blobDownload.js';
import { buildCsv, extractErrorMessage, toFiniteOrNull } from '../utils/displayHelpers.js';
import { comparability } from '../components/trendCoverage.js';

const rawMinerApiBase = import.meta.env?.VITE_MINER_API_BASE_URL;
const MINER_API_BASE_URL = rawMinerApiBase ? String(rawMinerApiBase).replace(/\/$/, '') : '';
const apiUrl = (path) => `${MINER_API_BASE_URL}${path}`;
const buildEmptyIndexEntry = () => ({
  mean: null,
  trend: null,
  mk_trend: '暂无',
  data: [],
  available: false,
  // 没有光谱指标源文件时的说明：只说“项目数据”会让人以为整座矿山什么都没有
  message: '暂无该矿山的光谱指标数据（需要光谱指数源文件）',
  reason: 'missing_project_data',
  source_file: '',
});

const buildEmptyIndices = () => ({
  ndvi: buildEmptyIndexEntry(),
  ndbi: buildEmptyIndexEntry(),
  ndwi: buildEmptyIndexEntry(),
  ndsi: buildEmptyIndexEntry(),
});

export function useMineData(projectId) {
  const resolveProjectId = () => Number(typeof projectId === 'function' ? projectId() : unref(projectId));
  const projectApiPath = (suffix) => {
    const value = resolveProjectId();
    if (!Number.isSafeInteger(value) || value <= 0) throw new Error('缺少有效项目 ID');
    return `/api/projects/${value}${suffix}`;
  };
  const unwrap = (response) => response?.data?.data ?? response?.data ?? null;
  const allMinesData = ref([]);
  const filteredMinesData = ref([]);

  const filterCity = ref('');
  const filterStatus = ref('');
  const filterMethod = ref('');
  const searchMineId = ref('');

  const cityOptions = ref([]);
  const miningMethodOptions = ref([]);

  const mineTotal = ref(0);
  const overviewArea = ref(0);
  const treatedCount = ref(0);
  const untreatedCount = ref(0);
  const restorationMethodList = ref([]);
  const miningMethodList = ref([]);
  const landTypeList = ref([]);
  const ndviStats = ref({});
  const changeAreaStats = ref({
    total_changed_km2: 0,
    valid_mine_count: 0,
    missing_mine_count: 0,
    coverage_ratio: 0
  });
  const mineChangeAreaList = ref([]);

  const mineIndices = ref({
    ndvi: buildEmptyIndexEntry(),
    ndbi: buildEmptyIndexEntry(),
    ndwi: buildEmptyIndexEntry(),
    ndsi: buildEmptyIndexEntry()
  });

  const mineChangeMatrix = ref(null);
  const mineOriginalImagery = ref(null);
    const mineTraceability = ref(null);
  // fetchIndices/fetchChangeMatrix 的竞态序号：过期响应直接丢弃
  let fetchIndicesSeq = 0;
  const mineDetailLoading = ref(false);
  const dataLoadError = ref('');
  const trendReportLoading = ref(false);
  const trendReportError = ref('');
  const trendReport = ref(null);
  const mapManifest = ref(null);

  const loadData = async () => {
    dataLoadError.value = '';
    allMinesData.value = [];
    filteredMinesData.value = [];
    cityOptions.value = [];
    miningMethodOptions.value = [];
    mineTotal.value = 0;
    mapManifest.value = null;
    // 底图 manifest 与矿山边界决定地图能否出现；/stats 是侧栏聚合（后端冷启动
    // 实测秒级，565 矿曾到 8s），不能再阻塞地图——三请求并发，manifest+geojson
    // 先到先渲染地图，stats 单独 await（切换项目时底图"迟迟不换"的主因之一）。
    // stats 先挂空 catch：避免它在 manifest 等待期间先失败时触发
    // unhandledrejection（后续 await 仍能拿到 rejection 走正常错误分支）
    const statsPromise = axios.get(apiUrl(projectApiPath('/stats')));
    statsPromise.catch(() => {});
    try {
      const [manifestRes, geoRes] = await Promise.all([
        axios.get(apiUrl(projectApiPath('/map/manifest'))),
        axios.get(apiUrl(projectApiPath('/geojson'))),
      ]);
      mapManifest.value = unwrap(manifestRes);

      const geojson = unwrap(geoRes);
      if (geojson && geojson.features) {
        allMinesData.value = geojson.features;

        const cities = new Set();
        const methods = new Set();
        allMinesData.value.forEach((f) => {
          const p = f.properties || {};
          if (p.SHI) cities.add(p.SHI);
          if (p.KCFS) methods.add(p.KCFS);
        });
        cityOptions.value = Array.from(cities).filter(Boolean);
        miningMethodOptions.value = Array.from(methods).filter(Boolean);

        applyFilters();
      }
    } catch (e) {
      console.error('Data load error:', e);
      dataLoadError.value = extractErrorMessage(e, '矿山数据加载失败，请检查 Miner API 服务');
    }
    try {
      const statsRes = await statsPromise;
      const stats = unwrap(statsRes) || {};
      mineTotal.value = stats.mineTotal;
      overviewArea.value = stats.mineAreaTotal;
      treatedCount.value = stats.treatedCount;
      untreatedCount.value = stats.untreatedCount;
      restorationMethodList.value = stats.restorationMethodList || [];
      miningMethodList.value = stats.miningMethodList || [];
      landTypeList.value = stats.landTypeList || [];
      ndviStats.value = stats.ndviStats || ndviStats.value;
      changeAreaStats.value = stats.changeAreaStats || changeAreaStats.value;
      mineChangeAreaList.value = stats.mineChangeAreaList || [];
    } catch (e) {
      // 地图与侧栏统计相互独立：stats 失败只报统计错误，不推翻已渲染的地图
      console.error('Stats load error:', e);
      dataLoadError.value = extractErrorMessage(e, '项目统计加载失败，请稍后刷新重试');
    }
  };

  const applyFilters = () => {
    filteredMinesData.value = allMinesData.value.filter((f) => {
      const p = f.properties || {};
      const cityMatch = !filterCity.value || p.SHI === filterCity.value;
      const methodMatch = !filterMethod.value || p.KCFS === filterMethod.value;

      let statusMatch = true;
      if (filterStatus.value) {
        const norm = p.status_normalized || 'unknown';
        statusMatch = norm === filterStatus.value;
      }

      let searchMatch = true;
      if (searchMineId.value) {
        const q = searchMineId.value.toLowerCase();
        const idMatch = String(p.FID_1) === q;
        const nameMatch = p.mine_name && p.mine_name.includes(q);
        searchMatch = idMatch || nameMatch;
      }

      return cityMatch && methodMatch && statusMatch && (searchMineId.value ? searchMatch : true);
    });
  };

  const resetFilters = () => {
    filterCity.value = '';
    filterStatus.value = '';
    filterMethod.value = '';
    searchMineId.value = '';
    applyFilters();
  };

  // 打开矿山：序号门控 + 先清空上一座矿山数据；四项请求相互独立，任一失败不影响其余
  const fetchIndices = async (fid) => {
    const seq = (fetchIndicesSeq = (fetchIndicesSeq || 0) + 1);
    stopMatrixStateRefresh();
    mineIndices.value = buildEmptyIndices();
    mineChangeMatrix.value = null;
    mineOriginalImagery.value = null;
    mineTraceability.value = null;
    mineSourceImagery.value = null;
    mineDetailLoading.value = true;
    try {
      await Promise.all([
        loadIndices(fid, seq),
        loadChangeMatrix(fid, seq),
        fetchOriginalImagery(fid, seq),
        fetchTraceability(fid, seq),
      ]);
    } finally {
      if (seq === fetchIndicesSeq) mineDetailLoading.value = false;
    }
    // 原始影像叠层依赖溯源里的成果编号，且后端首次要裁切重投影：放在详情之后取，不拖慢弹窗
    if (seq === fetchIndicesSeq) await fetchSourceImagery(fid, seq);
  };

  const loadIndices = async (fid, seq) => {
    try {
      const res = await axios.get(apiUrl(projectApiPath(`/mines/indices?fid=${encodeURIComponent(fid)}`)));
      if (seq !== fetchIndicesSeq) return;
      const merged = unwrap(res) || {};
      mineIndices.value = merged.available === false ? buildEmptyIndices() : merged;
    } catch (e) {
      if (seq !== fetchIndicesSeq) return;
      console.warn('No indices data for FID:', fid);
      mineIndices.value = buildEmptyIndices();
    }
  };

  const loadChangeMatrix = async (fid, seq) => {
    try {
      const res = await axios.get(apiUrl(projectApiPath(`/mines/change-matrix?fid=${encodeURIComponent(fid)}`)));
      if (seq !== fetchIndicesSeq) return;
      const data = unwrap(res) || {};
      mineChangeMatrix.value = { ...data, has_change_matrix: Boolean(data.has_change_matrix), data_source: data.data_source || 'project_output' };
    } catch (e) {
      if (seq !== fetchIndicesSeq) return;
      mineChangeMatrix.value = {
        fid: Number(fid),
        headers: [],
        matrix: [],
        images: { old: null, new: null },
        has_change_matrix: false,
        data_source: 'none'
      };
    }
  };

  // 选中矿山的当年原始影像叠层（2026-12-01 使用人视角审视）：地图页放大后项目底图发虚
  //（生产底图是 Level 15），把编辑器用的同一张“成果当年原始影像”叠上来，核查时才有清晰底图。
  // 取最新年份的成果；没有可用影像（或只盖住矿区一部分）时如实带出，由地图层决定怎么提示
  const mineSourceImagery = ref(null);
  // 优先用覆盖完整的年份（≥90%）：各年影像覆盖范围可能不同，一律取最新年份时，
  // 用户可能只看到一小条清晰影像加一大片模糊底图。都不完整才用最新的，并在开关上标明覆盖比例
  const SOURCE_IMAGERY_FULL_COVERAGE = 0.9;
  const SOURCE_IMAGERY_MAX_YEARS = 4;
  const fetchSourceImagery = async (fid, seq = fetchIndicesSeq) => {
    const years = (mineTraceability.value?.years || [])
      .filter((item) => Number.isSafeInteger(Number(item?.result_id)) && Number(item?.year))
      .sort((a, b) => Number(b.year) - Number(a.year))
      .slice(0, SOURCE_IMAGERY_MAX_YEARS);
    if (!years.length) {
      if (seq === fetchIndicesSeq) mineSourceImagery.value = null;
      return;
    }
    let fallback = null;
    for (const item of years) {
      if (seq !== fetchIndicesSeq) return;
      let meta = null;
      try {
        const res = await axios.get(apiUrl(projectApiPath(`/classification-results/${item.result_id}/source-imagery`)));
        meta = unwrap(res);
      } catch (e) {
        meta = null;
      }
      if (seq !== fetchIndicesSeq) return;
      if (!meta?.available) continue;
      const coverageRatio = Number.isFinite(Number(meta.coverage_ratio)) ? Number(meta.coverage_ratio) : null;
      const entry = {
        year: meta.year,
        url: meta.image_url,
        coordinates: meta.coordinates,
        coverageRatio,
        partial: coverageRatio !== null && coverageRatio < SOURCE_IMAGERY_FULL_COVERAGE,
      };
      if (!entry.partial) {
        mineSourceImagery.value = entry;
        return;
      }
      fallback = fallback || entry;
    }
    mineSourceImagery.value = fallback;
  };

  // 待重算刷新路径使用：重取矩阵、原始影像与溯源
  const fetchChangeMatrix = async (fid, seq = fetchIndicesSeq) => {
    await loadChangeMatrix(fid, seq);
    await fetchOriginalImagery(fid, seq);
    await fetchTraceability(fid, seq);
    await fetchSourceImagery(fid, seq);
  };

  // 图斑溯源聚合（M3）：历年成果/占比/修订一次拉取，驱动详情弹窗"地物分类"溯源视图
  const fetchTraceability = async (fid, seq = fetchIndicesSeq) => {
    try {
      const res = await axios.get(apiUrl(projectApiPath(`/mines/${encodeURIComponent(fid)}/traceability`)));
      if (seq !== fetchIndicesSeq) return;
      mineTraceability.value = unwrap(res) || { fid: Number(fid), years: [] };
    } catch (e) {
      if (seq !== fetchIndicesSeq) return;
      mineTraceability.value = { fid: Number(fid), years: [] };
    }
    if (seq !== fetchIndicesSeq) return;
    if (mineTraceability.value?.change_matrix_state === 'pending') scheduleMatrixStateRefresh(fid, seq);
  };

  // 审校变化矩阵待重算时的自动刷新（2026-11-24）。保存修订后矩阵在后端后台重算，
  // 溯源接口以 change_matrix_state=pending 如实报告；这里每 3 秒重取一次矩阵与溯源
  // （单座矿山最多 8 次），变成现值或到达上限即停。切矿山（fetchIndices）、组件卸载
  // （stopMatrixStateRefresh）都会清掉定时器，不留悬挂回调。
  const MATRIX_PENDING_REFRESH_MS = 3000;
  const MATRIX_PENDING_REFRESH_LIMIT = 8;
  let matrixRefreshTimer = null;
  let matrixRefreshAttempts = 0;
  function stopMatrixStateRefresh() {
    if (matrixRefreshTimer !== null) {
      clearTimeout(matrixRefreshTimer);
      matrixRefreshTimer = null;
    }
    matrixRefreshAttempts = 0;
  }
  function scheduleMatrixStateRefresh(fid, seq) {
    if (matrixRefreshTimer !== null || matrixRefreshAttempts >= MATRIX_PENDING_REFRESH_LIMIT) return;
    matrixRefreshTimer = setTimeout(() => {
      matrixRefreshTimer = null;
      if (seq !== fetchIndicesSeq) return;
      matrixRefreshAttempts += 1;
      fetchChangeMatrix(fid, seq);
    }, MATRIX_PENDING_REFRESH_MS);
  }

  // 地物分类原始影像（溯源）：与变化矩阵同竞态门控，列表轻量随详情一并拉取
  const fetchOriginalImagery = async (fid, seq = fetchIndicesSeq) => {
    try {
      const res = await axios.get(apiUrl(projectApiPath(`/mines/original-imagery?fid=${encodeURIComponent(fid)}`)));
      if (seq !== fetchIndicesSeq) return;
      mineOriginalImagery.value = unwrap(res) || { fid: Number(fid), items: [] };
    } catch (e) {
      if (seq !== fetchIndicesSeq) return;
      mineOriginalImagery.value = { fid: Number(fid), items: [] };
    }
  };

  // 溯源下载：经 BFF 流式转发，blob 落盘；上游 502/错误体是 JSON 时给出提示
  const downloadOriginalImagery = async (item) => {
    const jobId = item?.jobId;
    if (!jobId) return;
    try {
      const res = await axios.get(
        apiUrl(projectApiPath(`/mines/original-imagery/${encodeURIComponent(jobId)}/download`)),
        { responseType: 'blob' },
      );
      const contentType = String(res?.headers?.['content-type'] || '');
      if (contentType.includes('application/json')) {
        const text = await (res.data instanceof Blob ? res.data.text() : Promise.resolve(String(res.data)));
        let msg = '原始影像下载失败';
        try { msg = JSON.parse(text).msg || msg; } catch (_) {}
        window.alert(msg);
        return;
      }
      const blob = res.data instanceof Blob ? res.data : new Blob([res.data]);
      saveBlobAsFile(blob, item.filename || `original_${jobId}.tif`);
    } catch (e) {
      console.warn('原始影像下载失败:', e);
      // 上游 404/502 经 axios reject 走到这里：error body 是 JSON blob，
      // 解析出后端具体文案（任务不存在/文件不存在）而非泛化提示（审查 F3）
      try {
        const errBlob = e?.response?.data;
        if (errBlob instanceof Blob) {
          const text = await errBlob.text();
          const msg = JSON.parse(text).msg;
          if (msg) { window.alert(msg); return; }
        }
      } catch (_) {}
      window.alert(e?.response?.data?.msg || '原始影像下载失败，请稍后重试');
    }
  };

  const fetchTrendReport = async (filters = {}) => {
    trendReportLoading.value = true;
    trendReportError.value = '';
    try {
      const class_name = filters.class_name || 'bareground';
      const direction = filters.direction || 'all';
      const res = await axios.get(apiUrl(projectApiPath('/mines/trend-report')), {
        params: { class_name, direction }
      });
      trendReport.value = unwrap(res) || null;
      return trendReport.value;
    } catch (e) {
      trendReportError.value = extractErrorMessage(e, '趋势统计加载失败');
      throw e;
    } finally {
      trendReportLoading.value = false;
    }
  };

  const exportTrendReport = async () => {
    const rows = trendReport.value?.tables?.selected_class_rows || [];
    const report = trendReport.value || {};
    // 解译范围、两期共同有效范围与可比性随行导出：不可比的矿山两期占比不能相减，
    // 页面上不给升降，导出里同样留空，避免拿去当结论
    const coveragePercent = (value) => {
      const ratio = toFiniteOrNull(value);
      return ratio === null ? '' : (ratio * 100).toFixed(1);
    };
    const comparableText = (row) => ({ comparable: '是', incomparable: '否', unknown: '未判定' })[comparability(row)];
    const header = ['FID', 'MineName', 'StartYear', 'EndYear', 'StartCoveragePercent', 'EndCoveragePercent', 'CommonValidPercent', 'Comparable', 'StartPercent', 'EndPercent', 'DeltaPercent', 'StartAreaKm2', 'EndAreaKm2', 'DeltaAreaKm2'];
    const lines = rows.map((r) => {
      const comparable = comparability(r) === 'comparable';
      return [
        r.fid, r.mine_name, r.start_year, r.end_year,
        coveragePercent(r.start_coverage_ratio), coveragePercent(r.end_coverage_ratio), coveragePercent(r.common_valid_ratio),
        comparableText(r),
        r.start_percent, r.end_percent, comparable ? r.delta_percent : '',
        comparable ? r.start_area_km2 : '', comparable ? r.end_area_km2 : '', comparable ? r.delta_area_km2 : '',
      ];
    });
    // BOM 让 Excel 正确识别 UTF-8；单元格已做公式注入中和
    const blob = new Blob([buildCsv(header, lines)], { type: 'text/csv;charset=utf-8;' });
    saveBlobAsFile(blob, `trend_report_${Date.now()}.csv`);
  };

  // Number(null) === 0：null/undefined 表示缺失，不能格式化成 0
  const toFinite = (v) => (v === null || v === undefined || v === '' ? NaN : Number(v));

  const formatMaybeNumber = (v, d = 2) => {
    const n = toFinite(v);
    return Number.isFinite(n) ? n.toFixed(d) : '--';
  };

  const formatTrend = (v) => {
    const n = toFinite(v);
    if (!Number.isFinite(n)) return '样本不足';
    return n > 0 ? `+${n.toFixed(4)}` : `${n.toFixed(4)}`;
  };

  const getTrendClass = (v) => {
    const n = toFinite(v);
    if (!Number.isFinite(n)) return '';
    return n > 0 ? 'text-green' : (n < 0 ? 'text-red' : '');
  };

  return {
    allMinesData,
    filteredMinesData,
    filterCity,
    filterStatus,
    filterMethod,
    searchMineId,
    cityOptions,
    miningMethodOptions,
    mineTotal,
    overviewArea,
    treatedCount,
    untreatedCount,
    restorationMethodList,
    miningMethodList,
    landTypeList,
    changeAreaStats,
    ndviStats,
    mineChangeAreaList,
    mineIndices,
    mineChangeMatrix,
    mineOriginalImagery,
    mineTraceability,
    mineSourceImagery,
    mineDetailLoading,
    downloadOriginalImagery,
    dataLoadError,
    trendReportLoading,
    trendReportError,
    trendReport,
    mapManifest,
    loadData,
    applyFilters,
    resetFilters,
    fetchIndices,
    fetchChangeMatrix,
    fetchTrendReport,
    exportTrendReport,
    formatMaybeNumber,
    formatTrend,
    getTrendClass,
    stopMatrixStateRefresh
  };
}
