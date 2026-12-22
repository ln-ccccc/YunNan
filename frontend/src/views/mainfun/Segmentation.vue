<template>
  <div class="interpretation-page">
    <Tabinfor>
      <template #left>
        <div id="sub-title">
          地物分类
        </div>
      </template>
    </Tabinfor>
    <WorkflowTrack :steps="workflowSteps" :files="fileList.length" :results="imgArr.length"
      :running="running" requires-year :year="roiYear" />
    <div id="wf-data" class="source-context">
      {{ projectId ? '项目 ' + projectId : '未指定项目' }} · 地物分类需填写影像年份
    </div>
    <el-row
      type="flex"
      justify="space-evenly"
    >
      <el-col :span="24">
        <TiffUploadCard
          v-model="fileList"
          :inert="running ? '' : null"
          clear-text="清空图片"
          @select="onFilesSelected"
        >
          <div id="wf-params" style="text-align: center; margin-bottom: 8px;">
            <el-input
              v-model="roiYear"
              style="width: 240px;"
              maxlength="4"
              placeholder="年份（YYYY，用于KML ROI命名）"
              clearable
            />
          </div>
          <el-row
            justify="center"
            align="middle"
          >
            <p class="option-label">
              切片重叠：
            </p>
            <el-select
              v-model="tileOverlap"
              style="width: 330px;"
              aria-label="切片重叠率"
            >
              <el-option
                v-for="option in tileOverlapOptions"
                :key="option.value"
                :label="option.label"
                :value="option.value"
              />
            </el-select>
          </el-row>
          <p class="option-hint">
            重叠区加权融合，比例越大耗时越长。
          </p>
          <el-row justify="center">
            <p>
              <label class="prehandle-label container">
                <input
                  v-model="roiMode"
                  type="checkbox"
                  @change="onRoiModeChange"
                >
                <span class="checkmark" />
                <span class="go-bold label-words">只解译框选的区域</span><i
                  class="iconfont icon-crop-full"
                />
              </label>
            </p>
          </el-row>
          <p class="option-hint">
            默认整幅。仅单张影像支持上传后在地图框选。
          </p>
          <details class="advanced-options">
            <summary>高级预处理{{ uploadSrc.prehandle || uploadSrc.denoise ? " · 已启用" : "" }}</summary>
            <el-row
              justify="center"
              align="middle"
            >
              <i
                class="iconfont icon-tuxingtuxiangchuli"
              />
              <p>图像增强：</p>
              <p>
                <label class="prehandle-label container">
                  <input
                    ref="clahe"
                    type="checkbox"

                    @change="selectClahe(4)"
                  >
                  <span class="checkmark" />
                  <span class="go-bold label-words">CLAHE</span>
                </label>
              </p>
              <p>
                <label class="prehandle-label container">
                  <input
                    ref="sharpen"
                    type="checkbox"

                    @change="selectSharpen(4)"
                  >
                  <span class="checkmark" />
                  <span class="go-bold label-words">锐化</span>
                </label>
              </p>
            </el-row>
            <el-row
              justify="center"
              align="middle"
            >
              <i
                class="iconfont icon-agora_AIjiangzao"
              />
              <p>降噪处理：</p>
              <p>
                <label class="prehandle-label container">
                  <input
                    ref="smooth"
                    type="checkbox"

                    @change="selectSmooth()"
                  >
                  <span class="checkmark" />
                  <span class="go-bold label-words">平滑</span>
                </label>
                <label class="prehandle-label container">
                  <input
                    ref="filter"
                    type="checkbox"

                    @change="selectFilter()"
                  >
                  <span class="checkmark" />
                  <span class="go-bold label-words">滤波</span>
                </label>
              </p>
            </el-row>
          </details>
          <div id="wf-run" class="handle-button">
            <el-button
              type="primary"
              :loading="running"
              class="btn-animate"
              @click="upload('地物分类','semantic_segmentation')"
            >
              开始处理
            </el-button>
          </div>
          <el-divider v-if="!uploadSrc.prehandle" />
          <div v-if="uploadSrc.prehandle">
            <div v-if="uploadSrc.prehandle===2">
              <div
                id="sub-title"
              >
                CLAHE处理结果预览<i
                  class="iconfont icon-dianji"
                />
              </div>
            </div>
            <div v-else-if="uploadSrc.prehandle===4">
              <div
                id="sub-title"
              >
                锐化处理结果预览<i
                  class="iconfont icon-dianji"
                />
              </div>
            </div>
            <el-divider />
            <el-row
              justify="center"
              :gutter="20"
            >
              <el-col
                :xs="24"
                :sm="24"
                :md="6"
                :lg="6"
                :xl="6"
              >
                <div
                  v-for="(item,index) in before"
                  :key="index"
                >
                  <el-image
                    :src="item"
                    :preview-src-list="[item]"
                    :preview-teleported="true"
                  />
                  <div class="handle-words">
                    原图
                  </div>
                </div>
              </el-col>
              <el-col
                :md="2"
                :lg="2"
                :xl="2"
              />
              <el-col
                v-if="uploadSrc.prehandle===2"
                :xs="24"
                :sm="24"
                :md="6"
                :lg="6"
                :xl="6"
              >
                <div
                  v-for="(item,index) in claheImg"
                  :key="index"
                >
                  <el-image
                    :src="item"
                    :preview-src-list="[item]"
                    :preview-teleported="true"
                  />
                  <div class="handle-words">
                    CLAHE处理后 <span
                      @click="
                        downloadimgWithWords(
                          -1,
                          item,
                          `CLAHE处理图.png`
                        )
                      "
                    ><i class="iconfont icon-xiazai" /></span>
                  </div>
                </div>
              </el-col>
              <el-col
                v-if="uploadSrc.prehandle===4"
                :xs="24"
                :sm="24"
                :md="6"
                :lg="6"
                :xl="6"
              >
                <div
                  v-for="(item,index) in sharpenImg"
                  :key="index"
                >
                  <el-image
                    :src="item"
                    :preview-src-list="[item]"
                    :preview-teleported="true"
                  />
                  <div class="handle-words">
                    锐化处理后 <span
                      @click="
                        downloadimgWithWords(
                          -1,
                          item,
                          `锐化处理图.png`
                        )
                      "
                    ><i class="iconfont icon-xiazai" /></span>
                  </div>
                </div>
              </el-col>
            </el-row>
          </div>
        </TiffUploadCard>
      </el-col>
    </el-row>
    <div id="wf-results">
    <Tabinfor>
      <template #left>
        <div
          id="sub-title"
        >
          结果与历史
        </div>
      </template>
    </Tabinfor>
    <el-divider />
    <Tabinfor>
      <template #left>
        <p>
          <span class="go-bold">点击图片</span>即可预览
          <i
            class="iconfont icon-duigou"
          />
          <span><span class="go-bold">滑轮滚动</span>即可放大缩小</span>
        </p>
      </template>
      <template #right>
        <div class="go-bold history-tools">
          <el-button
            size="mini"
            type="danger"
            plain
            style="margin-right: 10px;"
            @click="clearCurrentHistory"
          >
            一键清空历史
          </el-button>
          <i
            class="iconfont icon-shuaxin"
            style="padding-right:65px"
            @click="getMore"
          ><span
            class="hidden-sm-and-down"
          >点击刷新</span></i>
        </div>
      </template>
    </Tabinfor>
    </div>
    <RoiPickerDialog
      v-model="roiDialogVisible"
      :overview="roiOverview"
      :loading="roiLoading"
      :error="roiError"
      @confirm="onRoiConfirm"
      @whole="onRoiWhole"
    />
    <ImgShow
      :img-arr="imgArr"
      @delete-item="deleteHistoryItem"
    />
  </div>
</template>

<script>
import { atchDownload, downloadimgWithWords, getImgArrayBuffer } from "@/utils/download.js";
import { imgUpload, createSrc, getStandaloneOverview } from "@/api/upload";
import {
  flashHistoryClear,
  flashHistoryDeleteOne,
  historyDeleteOne,
  historyGetPage
} from "@/api/history";
import { getUploadImg, goCompress, upload } from "@/utils/getUploadImg";
import { readProjectId } from "@/utils/interpretationContext.mjs";
import { DEFAULT_TILE_OVERLAP, TILE_OVERLAP_OPTIONS } from "@/utils/roiGeometry.mjs";
import { selectClahe, selectFilter, selectSharpen, selectSmooth, } from "@/utils/preHandle";
import ImgShow from "@/components/ImgShow";
import Tabinfor from "@/components/Tabinfor";
import WorkflowTrack from "@/components/WorkflowTrack.vue";
import RoiPickerDialog from "@/components/RoiPickerDialog.vue";
import TiffUploadCard from "@/components/TiffUploadCard.vue";

export default {
  name: "Segmentation",
  components: {
    ImgShow,
    Tabinfor,
    WorkflowTrack,
    RoiPickerDialog,
    TiffUploadCard,
  },
  beforeRouteEnter(to, from, next) {
    next((vm) => {
      document.querySelector(".el-main").scrollTop = 0;
    });
  },
  data() {
    return {
      running: false,
      workflowSteps: [
        { label: "数据源", target: "wf-data" },
        { label: "参数设置", target: "wf-params" },
        { label: "执行分析", target: "wf-run" },
        { label: "结果与下载", target: "wf-results" },
      ],
      isUpload: true,
      canUpload: true,
      claheImg: [],
      sharpenImg: [],
      before: [],
      fileList: [],
      scrollTop: "",
      fit: "fill",

      uploadSrc: { list: [], prehandle: 0, denoise: 0 },

      prePhoto: {
        list: [],
        prehandle: 0,
        type: 4
      },
      imgArr:[],
      roiYear: '',
      projectId: readProjectId(window.location.search),
      // 切片重叠率（与后端 OVERLAP_CHOICES 一致）；默认值来自实验，见 roiGeometry.mjs
      tileOverlap: DEFAULT_TILE_OVERLAP,
      tileOverlapOptions: TILE_OVERLAP_OPTIONS,
      // 只解译框选的区域：getUploadImg.upload 在上传完成后调用 pickRoi，等这里给出结果再建任务
      roiMode: false,
      roiDialogVisible: false,
      roiOverview: null,
      roiLoading: false,
      roiError: ''
    };
  },
  watch: {
    // 对话框被关闭（右上角叉、Esc）而还没做选择：按取消处理
    roiDialogVisible(visible) {
      if (!visible) this.finishRoi(false);
    }
  },
  created() {
    this.getUploadImg("地物分类");
  },
  methods: {
    getImgArrayBuffer,
    atchDownload,
    imgUpload,
    historyGetPage,
    historyDeleteOne,
    createSrc,
    getUploadImg,
    upload,
    goCompress,
    selectSharpen,
    selectFilter,
    selectSmooth,
    selectClahe,
    downloadimgWithWords,
    flashHistoryDeleteOne,
    flashHistoryClear,
    // TiffUploadCard select 联动：空=全部被拒；>1 文件=批量（不支持框选区域）。
    onFilesSelected(items) {
      this.canUpload = items.length > 0;
      if (items.length > 1 && this.roiMode) {
        this.roiMode = false;
        this.$message.warning("批量上传不支持框选区域，已改为整幅解译");
      }
    },
    onRoiModeChange() {
      if (this.roiMode && this.fileList.length > 1) {
        this.roiMode = false;
        this.$message.warning("框选区域只支持单张影像；批量上传请先取消勾选");
      }
    },
    // getUploadImg.upload 调用：弹出地图，等用户框选。返回 Promise：
    //   数组 = 所框的经纬度范围；null = 影像预览不出来，退回整幅；false = 用户取消
    pickRoi(tifPath) {
      return new Promise((resolve) => {
        // 上一次还没收尾（不应发生）时按取消处理，免得悬着
        this.finishRoi(false);
        this.roiResolve = resolve;
        this.roiDialogVisible = true;
        this.loadRoiOverview(tifPath);
      });
    },
    async loadRoiOverview(tifPath) {
      this.roiLoading = true;
      this.roiOverview = null;
      this.roiError = '';
      try {
        const response = await getStandaloneOverview(tifPath);
        const data = response?.data?.data || {};
        if (!data.available) throw new Error(data.reason || '影像无法预览');
        this.roiOverview = data;
      } catch (error) {
        this.roiError = error?.response?.data?.msg || error?.message || '影像概览读取失败';
      } finally {
        this.roiLoading = false;
      }
    },
    onRoiConfirm(bbox) {
      this.finishRoi(Array.isArray(bbox) ? bbox : null);
    },
    onRoiWhole() {
      this.finishRoi(null);
    },
    finishRoi(result) {
      const resolve = this.roiResolve;
      if (!resolve) return;
      this.roiResolve = null;
      this.roiDialogVisible = false;
      resolve(result);
    },
    getMore() {
      this.getUploadImg("地物分类");
    },
    deleteHistoryItem(item) {
      if (item.record_source === 'project') {
        this.$message.warning("项目同步结果请在对应矿山项目中管理");
        return;
      }
      this.$confirm("删除该条历史？", "提示", {
        confirmButtonText: "确定",
        cancelButtonText: "取消",
        type: "warning",
      }).then(() => {
        if (item.record_source === 'standalone') {
          return this.historyDeleteOne(item.id);
        }
        return this.flashHistoryDeleteOne(item.record_id);
      }).then(() => {
        this.$message.success("删除成功");
        this.getMore();
      }).catch(() => {});
    },
    clearCurrentHistory() {
      this.$confirm("确认清空全部历史？", "提示", {
        confirmButtonText: "确定",
        cancelButtonText: "取消",
        type: "warning",
      }).then(() => {
        return this.flashHistoryClear();
      }).then(() => {
        this.$message.success("清理完成");
        this.getMore();
      }).catch(() => {});
    }
  },
};
</script>
<style lang="less" scoped>
* {
  font-family: SimHei sans-serif;
}
#sub-title {
  font-size: 25px;
}
#sub-title:hover:after {
  left: 0;
  right: 0;
  width: 220px;
}
.advanced-options {
  text-align: center;
  color: var(--text-secondary);
}
.advanced-options summary { cursor: pointer; }
.option-label {
  margin-right: 8px;
  font-weight: 600;
}
.option-hint {
  margin: 2px 24px 6px;
  color: #64748b;
  font-size: 13px;
  line-height: 1.6;
  text-align: center;
}
</style>
