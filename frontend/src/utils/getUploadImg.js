import { flashHistoryGetPage, historyGetPage } from "@/api/history"
import global from '@/global'
import { h, ref } from 'vue'
import { ElNotification } from 'element-plus'
import { showFullScreenLoading } from "@/utils/loading";
import { persistentNotification } from "@/utils/persistentNotification.js";
import { kmlRoiInfer, uploadFilesResumable } from "@/api/upload";
import { shouldUseChunkedUpload } from "@/utils/uploadChunking.mjs";
import { buildProgressText, pushProgressSample } from "@/utils/uploadProgress.mjs";
import {
  cancelInferenceJob,
  waitForInferenceJob,
} from "@/api/inference.js";
import {
  buildProjectInferenceCards,
  buildInterpretationHistoryCards,
  groupUploadSourcesByTiff
} from "@/utils/interpretationContext.mjs";
import { buildStandaloneResultCards, standaloneOutcomeMessage, summarizeStandaloneJobs } from "@/utils/standaloneInference.mjs";
import { buildSpectralHistoryCards, spectralHistoryErrorText } from "@/utils/spectralHistory.mjs";
import { DEFAULT_TILE_OVERLAP } from "@/utils/roiGeometry.mjs";
import { checkUploadLimits, isDisconnectError } from "@/utils/uploadGuards.mjs";

function getUploadImg(type) {
  if (type === '地物分类') {
    Promise.all([
      flashHistoryGetPage(1, 20, this.projectId).catch(() => ({ data: { data: [] } })),
      historyGetPage(1, 20, type).catch(() => ({ data: { data: [] } })),
    ]).then(([projectResponse, standaloneResponse]) => {
      this.imgArr = buildInterpretationHistoryCards(
        projectResponse?.data?.data || [],
        standaloneResponse?.data?.data || [],
        global.BASEURL,
      );
      this.isUpload = this.imgArr.length !== 0;
    }).catch(() => { });
    return;
  }
  const requestId = ++this.historyRequest;
  this.historyError = "";
  this.historyLoading = true;
  historyGetPage(1, 20, type, this.historyProjectId).then((res) => {
    if (requestId !== this.historyRequest) return;
    this.imgArr = buildSpectralHistoryCards(res.data.data || [], global.BASEURL);
    this.isUpload = this.imgArr.length !== 0;
  }).catch((err) => {
    if (requestId === this.historyRequest) this.historyError = spectralHistoryErrorText(err);
  }).finally(() => {
    if (requestId === this.historyRequest) this.historyLoading = false;
  })
}

function goCompress(type, num) {
  this.historyGetPage(1, num, type).then((res) => {
    this.atchDownload(
      res.data.data.map((item) => {
        return { after_img: item.after_img, id: item.id };
      })
    );
  }).catch(() => { });
}

// 上传进行位：模块级单例——组件随路由卸载不重置，防止路由往返触发并发两组
// 8GB 上传（江西 F4 同款教训：组件内 state 守卫在切页后失效）
let uploadInFlight = false;

function upload(type, funUrl) {
  if (this.fileList.length === 0) {
    this.$message.error("请上传图片！");
    return;
  }
  if (uploadInFlight || this.running) {
    this.$message.warning("已有一次上传正在进行，请等待完成或先取消");
    return;
  }

  const formData = new FormData();
  const isSegmentation = funUrl === 'semantic_segmentation';
  const roiYear = isSegmentation ? String(this.roiYear || '').trim() : '';
  if (isSegmentation) {
    if (!/^\d{4}$/.test(roiYear)) {
      this.$message.error("请先填写4位年份（YYYY），用于KML ROI结果命名");
      return;
    }
  }

  // 本地预检（江西 F2 同款）：超限秒拒，不再把 GB 级无效请求白发到服务端
  const rawFiles = [];
  for (const item of this.fileList) {
    const rawFile = item?.raw || item;
    if (rawFile) rawFiles.push(rawFile);
  }
  const limits = checkUploadLimits(rawFiles.map((file) => ({ name: file.name, size: file.size })));
  if (!limits.ok) {
    this.$message.error(limits.message);
    return;
  }

  formData.append("type", type);
  // 地物分类默认开启大图切分，不再提供按钮
  if (isSegmentation) {
    formData.append("isSlice", true);
  } else if (this.isSlice) {
    formData.append("isSlice", this.isSlice);
  }

  for (const item of this.fileList) {
    const rawFile = item?.raw || item;
    if (!rawFile) continue;
    formData.append("files", rawFile, rawFile.name);
  }

  if (isSegmentation) formData.append("keepRawTiff", 'true');

  // ENVI（dat/bin/hdr）走分片通道必断链（complete 逐会话独立词干）——强制单发
  // 并在超限时提前给出明确报错（收官审查 P1：此前静默路由进分片，失败推迟到推理）
  const hasEnviMember = rawFiles.some((file) => ['dat', 'bin', 'hdr'].includes(
    (file.name || '').split('.').pop().toLowerCase(),
  ));
  // 分流看单文件也看批总量：后端单发上限 1GB 作用于整个 multipart 请求体，
  // 批量小文件（如 3×400MB）无单文件超限时若走单发，解析阶段即 413
  const totalBytes = rawFiles.reduce((sum, file) => sum + (Number(file?.size) || 0), 0);
  const oversizedMember = rawFiles.some((file) => shouldUseChunkedUpload(file.size));
  const oversizedBatch = shouldUseChunkedUpload(totalBytes);
  const oversizedEnvi = hasEnviMember && (oversizedMember || oversizedBatch);
  if (oversizedEnvi) {
    this.$message.error('ENVI 影像暂不支持分片续传（单发批次总量需 512MB 内），请压缩或分批上传');
    return;
  }
  const useResumable = !hasEnviMember && (oversizedMember || oversizedBatch);

  // 上传进度 + 可暂停（S2 升级：百分比·已传/总量·预计剩余时长；暂停后可续传）
  const controller = new AbortController();
  const percent = ref(0);
  const progressText = ref('0%');
  let speedState = { samples: [], bytesPerSecond: null };
  let totalBytesKnown = 0;
  const updateProgress = (doneBytes, totalBytes, at = Date.now()) => {
    totalBytesKnown = totalBytes || totalBytesKnown;
    speedState = pushProgressSample(speedState.samples, at, doneBytes);
    percent.value = totalBytesKnown > 0
      ? Math.min(99, Math.floor((doneBytes / totalBytesKnown) * 100))
      : 0;
    progressText.value = buildProgressText(doneBytes, totalBytesKnown, speedState.bytesPerSecond);
  };
  const progressBody = {
    name: 'UploadProgressBody',
    setup() {
      return () => h('div', { style: 'display:flex;align-items:center;gap:12px;' }, [
        h('span', progressText.value),
        h('button', {
          type: 'button',
          style: 'border:none;border-radius:4px;padding:4px 10px;cursor:pointer;color:#fff;background:#409eff;',
          onClick: () => controller.abort(),
        }, '暂停（可续传）'),
      ]);
    },
  };
  const notification = persistentNotification({
    title: useResumable ? '影像上传中（分片续传）' : '影像上传中',
    message: h(progressBody),
    duration: 0,
    showClose: false,
  });
  uploadInFlight = true;
  this.running = true;

  // 通道分流：任一文件或批总量超过阈值（512MB）整批走分片续传（100GB 上限、
  // 失败重传单块、页面重开自动续传）；小文件批次保持原单发 multipart，行为零回归
  const uploadPromise = useResumable
    ? uploadFilesResumable(
        rawFiles.map((file) => ({ file, name: file.name, size: file.size, mime: file.type || 'image/tiff' })),
        {
          type,
          isSlice: isSegmentation ? true : Boolean(this.isSlice),
          keepRawTiff: isSegmentation,
        },
        {
          signal: controller.signal,
          onProgress: (doneBytes, totalBytes) => updateProgress(doneBytes, totalBytes),
        },
      )
    : this.createSrc(formData, {
        signal: controller.signal,
        onUploadProgress: (event) => {
          if (event?.total) {
            updateProgress(event.loaded, event.total);
          }
        },
      });

  uploadPromise.then((res) => {
    notification.close();
    percent.value = 100;
    progressText.value = '100%';
    const uploadItems = res.data.data || [];
    this.uploadSrc.list = uploadItems.map((item) => item.src);

    const sourcesByTiff = groupUploadSourcesByTiff(uploadItems);
    const rawTiffPaths = Array.from(sourcesByTiff.keys());

    if (isSegmentation) {
      if (rawTiffPaths.length === 0) {
        this.$message.error("地物分类仅支持 tif/tiff 影像，请重新上传");
        return;
      }
      return (async () => {
        const jobs = [];
        const standaloneJobs = [];
        const standaloneSources = [];
        const total = rawTiffPaths.length;
        // 框选解译区域（页面勾选了"只解译框选的区域"，且只有一张影像）：上传完成后弹出地图，用户拖出范围再建任务。
        // 页面方法 pickRoi 的返回：false = 取消（不建任务）；null = 影像预览不出来，退回整幅；数组 = 所框的经纬度范围
        let roiBbox = null;
        if (this.roiMode && rawTiffPaths.length === 1 && typeof this.pickRoi === 'function') {
          const picked = await this.pickRoi(rawTiffPaths[0]);
          if (picked === false) {
            this.$message.info('已取消框选，未创建解译任务');
            return;
          }
          roiBbox = Array.isArray(picked) ? picked : null;
        }
        // 推理进度通知：常驻展示第几张/任务号；取消走后端 cancel 端点
        // （置 cancel_requested 标记，worker 在切片间检查并终止落 cancelled 终态），
        // 轮询观察到 cancelled 即收尾，不再提交后续影像
        const inferProgress = ref(`第 1/${total} 张推理中`);
        let activeJobId = '';
        let cancelRequested = false;
        const inferBody = {
          name: 'InferProgressBody',
          setup() {
            return () => h('div', { style: 'display:flex;align-items:center;gap:12px;' }, [
              h('span', inferProgress.value),
              h('button', {
                type: 'button',
                style: 'border:none;border-radius:4px;padding:4px 10px;cursor:pointer;color:#fff;background:#f56c6c;',
                onClick: () => {
                  if (!activeJobId || cancelRequested) return;
                  cancelRequested = true;
                  inferProgress.value = '已请求取消，等待任务停止…';
                  cancelInferenceJob(activeJobId).catch(() => {
                    // 取消请求失败（网络/任务已结束）：恢复按钮可重试
                    cancelRequested = false;
                    inferProgress.value = '取消请求未送达，可重试取消';
                  });
                },
              }, '取消推理'),
            ]);
          },
        };
        const inferNotification = persistentNotification({
          title: '地物分类推理中',
          message: h(inferBody),
          duration: 0,
          showClose: false,
        });
        try {
          for (let index = 0; index < rawTiffPaths.length; index++) {
            const tifPath = rawTiffPaths[index];
            inferProgress.value = `第 ${index + 1}/${total} 张推理中`;
            const uploaded = uploadItems.find((item) => item.raw_tiff_path === tifPath);
            const response = await kmlRoiInfer({
              old_tif_path: tifPath,
              new_tif_path: tifPath,
              year: roiYear,
              device: 'auto',
              // 没匹配到矿山时做独立分类：沿用页面上勾选的增强/降噪，原始文件名带进历史记录
              prehandle: Number(this.uploadSrc.prehandle) || 0,
              denoise: Number(this.uploadSrc.denoise) || 0,
              display_names: [uploaded?.filename || ''],
              ...(this.projectId ? { project_id: this.projectId } : {}),
              // 独立分类：切片重叠率（默认 50%，与后端一致）与框选的自定义区域；匹配到矿山时后端忽略区域并给出提示
              tile_overlap: this.tileOverlap ?? DEFAULT_TILE_OVERLAP,
              ...(roiBbox ? { roi_bbox: roiBbox } : {})
            });
            const routed = response?.data?.data || {};
            const isStandalone = routed.mode === 'standalone';
            if (isStandalone && !routed.job?.id) {
              // 只有很旧的后端才在独立模式下不建任务，那时才退回同步接口；当前后端一律返回任务
              standaloneSources.push(...(sourcesByTiff.get(tifPath) || []));
              continue;
            }
            const createdJob = routed.job || routed;
            if (!createdJob?.id) throw new Error("推理任务创建后未返回任务编号");
            // 新任务重臂取消：上一任务若在取消请求送达前已终态（后端对终态取消是 200 空操作），
            // cancelRequested 残留 true 会让本任务及后续的取消按钮永久失效
            activeJobId = createdJob.id;
            cancelRequested = false;
            inferProgress.value = `第 ${index + 1}/${total} 张推理中（任务 ${createdJob.id}）`;
            const job = await waitForInferenceJob(createdJob.id);
            (isStandalone ? standaloneJobs : jobs).push(job);
            // 用户取消或后端判死后不再提交后续影像，已完成部分照常展示
            if (job.status === 'cancelled') break;
          }
        } finally {
          inferNotification.close();
        }

        let standaloneHandled = false;
        if (standaloneSources.length > 0) {
          await this.imgUpload(
            { ...this.uploadSrc, list: standaloneSources },
            funUrl
          );
          standaloneHandled = true;
        }

        const flashCards = [];
        let seq = 1;
        let failedCount = 0;
        const errorMessages = [];
        const fallbackReasons = new Set();
        const syncedFids = new Set();
        jobs.forEach((job) => {
          if (job.status === 'failed' || job.status === 'cancelled') {
            errorMessages.push(job?.error?.message || `任务${job.status === 'cancelled' ? '已取消' : '失败'}`);
          }
          if (job.fallback_reason) fallbackReasons.add(job.fallback_reason);
          const payload = job?.result || {};
          const failedTiles = payload.failed_tiles || [];
          if (Array.isArray(failedTiles) && failedTiles.length > 0) {
            failedCount += failedTiles.length;
            const errors = payload.tile_errors || {};
            const firstKey = Object.keys(errors)[0];
            if (firstKey && errors[firstKey]) {
              errorMessages.push(String(errors[firstKey]));
            }
          }
          (payload?.routing?.synced_fids || []).forEach((fid) => syncedFids.add(fid));
          buildProjectInferenceCards(
            payload.display_results || [],
            global.BASEURL,
            this.projectId || payload?.routing?.project_id,
          ).forEach((card) => {
            flashCards.push({ ...card, id: seq++ });
          });
        });
        const cardsTotal = flashCards.length;
        flashCards.forEach((item, idx) => {
          item.id = cardsTotal - idx;
        });
        // 独立分类（没匹配到矿山的影像）：结果来自任务返回，与项目推理结果一起排在最前面
        const standaloneSummary = summarizeStandaloneJobs(standaloneJobs);
        const standaloneCards = standaloneJobs.flatMap((job) => buildStandaloneResultCards(job, global.BASEURL));
        const standaloneMessage = standaloneOutcomeMessage(standaloneSummary);
        const standaloneHasProblem = standaloneSummary.partial > 0
          || standaloneSummary.failed > 0 || standaloneSummary.cancelled > 0;
        const wasCancelled = jobs.some((job) => job.status === 'cancelled')
          || standaloneJobs.some((job) => job.status === 'cancelled');
        const allCards = [...standaloneCards, ...flashCards];
        if (allCards.length > 0) {
          this.imgArr = allCards;
          if (flashCards.length > 0) {
            if (failedCount > 0) {
              this.$message.warning(`项目推理部分成功：${flashCards.length} 条结果，${failedCount} 个切片失败`);
            } else if (fallbackReasons.size > 0) {
              this.$message.warning(`项目推理完成，GPU 不可用时已回退 CPU：${Array.from(fallbackReasons).join(', ')}`);
            } else {
              this.$message.success(`项目推理完成，已同步到当前项目 ${syncedFids.size} 个矿山`);
            }
          }
          if (standaloneMessage) {
            this.$message[standaloneHasProblem ? 'warning' : 'success'](standaloneMessage);
          }
          if (wasCancelled && flashCards.length === 0 && !standaloneMessage) {
            this.$message.info('已取消推理，已完成部分保留在历史记录');
          }
        } else if (wasCancelled && !(standaloneJobs.length > 0 && standaloneSummary.failed > 0)) {
          this.$message.info(standaloneHandled
            ? '已取消推理，未匹配项目的影像结果已保留在历史记录'
            : '已取消推理，未生成结果');
        } else if (standaloneHandled) {
          this.$message.success("未匹配当前项目矿山，结果仅在解译平台展示");
        } else if (standaloneJobs.length > 0 && jobs.length === 0) {
          this.$message.error(standaloneMessage);
        } else {
          const detail = errorMessages[0] ? `：${errorMessages[0].slice(0, 120)}` : "";
          this.$message.error(`项目推理失败，未生成任何结果${detail}`);
        }
        if (allCards.length || standaloneHandled) this.fileList = [];
        this.getMore();
      })().catch((err) => {
        // 断链语义（江西 083985f 同款）：任务可能仍在后端执行，不误报"推理失败"
        if (isDisconnectError(err)) {
          this.$message.error('连接已中断，任务可能仍在后端执行，请稍后在历史记录中查看结果');
          return;
        }
        // 非 silent 请求（kmlRoiInfer/imgUpload）拦截器已弹 toast，这里不重复
        if (err?.silent !== false) {
          const msg = err?.response?.data?.msg || err?.message || "推理失败";
          this.$message.error(msg);
        }
      });
    } else {
      this.imgUpload(this.uploadSrc, funUrl).then(() => {
        this.fileList = [];
        this.$message.success("Pro 推理完成");
        this.getMore();
      }).catch(() => { });
    }

    if (!isSegmentation && this.uploadSrc.list.length >= 10 && type !== '场景分类') {
      this.$confirm("上传图片过多，是否压缩?", "提示", {
        confirmButtonText: "确定",
        cancelButtonText: "取消",
        type: "warning",
      })
        .then(() => {
          showFullScreenLoading('#load', '压缩中')
          this.goCompress(type, this.uploadSrc.list.length)
        }).catch(() => { })
    }
  }).catch((err) => {
    notification.close();
    uploadInFlight = false;
    // 取消优先；业务/HTTP 失败（silent 下拦截器不弹 toast）与断链在下方分支分别给出反馈
    const cancelled = err?.kind === 'aborted' || err?.code === 'ERR_ABORTED' || err?.code === 'canceled'
      || /cancel|abort/i.test(String(err?.message || ''));
    if (cancelled) {
      this.$message.info('已暂停上传——重新点击开始处理将从断点续传');
      return;
    }
    // 业务失败（kind=backend）此前既无拦截器 toast（silent）也无本地分支，全程零反馈；
    // HTTP 失败（kind=http）同理。这里统一兜底给出后端 msg（包装错误的 message 即后端 msg）
    if ((err?.kind === 'backend' || err?.kind === 'http') && err?.silent !== false) {
      this.$message.error(err?.message || err?.response?.data?.msg || '上传失败，请重试');
      return;
    }
    if (isDisconnectError(err)) {
      this.$message.error('连接已中断，请检查网络后重试');
      return;
    }
    if (err?.response) {
      this.$message.error(err?.response?.data?.msg || '上传失败，请重试');
      return;
    }
    // 兜底：非 HTTP 语义的意外异常（如历史版本 crypto.subtle 缺失的 TypeError）
    // 此前会四分支全穿透零提示，用户点了没反应（2026-09-22 审查 P1）
    this.$message.error(err?.message || '上传失败，请重试');
  }).finally(() => {
    this.running = false;
    uploadInFlight = false;
  })
}

export { getUploadImg, goCompress, upload }
