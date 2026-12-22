<template>
  <div class="interpretation-page">
    <Tabinfor>
      <template #left>
        <div id="sub-title">
          光谱指数计算
        </div>
      </template>
    </Tabinfor>
    <WorkflowTrack :steps="workflowSteps" :files="fileList.length" :results="imgArr.length"
      :running="running" />
    <div id="wf-data" class="source-context">
      {{ projectId ? '项目 ' + projectId : '未指定项目' }} · 请按影像元数据核对波段序号
    </div>
    <el-row type="flex" justify="center">
      <el-col :span="24">
        <TiffUploadCard
          v-model="fileList"
          :inert="running ? '' : null"
          clear-text="清空影像"
        >
          <el-row id="wf-params" justify="center" class="option-row">
            <el-form label-width="100px" inline>
              <el-form-item label="指数类型">
                <el-select v-model="indexType" style="width: 180px;">
                  <el-option label="NDVI" value="NDVI" />
                  <el-option label="NDBI" value="NDBI" />
                  <el-option label="NDWI" value="NDWI" />
                  <el-option label="NDSI" value="NDSI" />
                </el-select>
              </el-form-item>
              <el-form-item label="年份">
                <el-input v-model="year" style="width: 180px;" placeholder="例如 2024（可选）" />
              </el-form-item>
              <el-form-item label="NIR波段">
                <el-input-number v-model="bandMap.nir" :min="1" />
              </el-form-item>
              <el-form-item label="RED波段">
                <el-input-number v-model="bandMap.red" :min="1" />
              </el-form-item>
              <el-form-item label="GREEN波段">
                <el-input-number v-model="bandMap.green" :min="1" />
              </el-form-item>
              <el-form-item label="SWIR波段">
                <el-input-number v-model="bandMap.swir" :min="1" />
              </el-form-item>
            </el-form>
          </el-row>
          <div id="wf-run" class="handle-button">
            <el-button type="primary" :loading="running" class="btn-animate" @click="startCompute">
              开始计算
            </el-button>
          </div>
        </TiffUploadCard>
      </el-col>
    </el-row>

    <section id="wf-results" :aria-busy="historyLoading" aria-labelledby="history-title">
      <header class="history-toolbar">
        <h2 id="history-title">{{ spectralHistoryTitle(historyProjectId) }}</h2>
        <span v-if="projectId" class="compute-project">计算项目 {{ projectId }}</span>
        <div class="history-actions">
          <el-button v-if="projectId" @click="toggleHistoryScope">
            {{ allHistory ? '返回本项目历史' : '查看全部光谱历史' }}
          </el-button>
          <el-button :loading="historyLoading" @click="getMore">刷新历史</el-button>
        </div>
      </header>
      <p v-if="historyError" class="history-error" role="alert">
        {{ historyError }}{{ imgArr.length ? '。下方仍为上次加载的记录，请刷新后再操作。' : '' }}
      </p>
      <p v-if="historyLoading" role="status">正在读取历史记录…</p>
      <ImgShow
        v-if="imgArr.length || (!historyError && !historyLoading)"
        :img-arr="imgArr"
        :allow-delete="!historyError && !historyLoading"
        @delete-item="deleteHistoryItem"
      />
    </section>
  </div>
</template>

<script>
import { createSrc, imgUpload } from "@/api/upload";
import { getUploadImg } from "@/utils/getUploadImg";
import { readProjectId } from "@/utils/interpretationContext.mjs";
import { spectralHistoryTitle } from "@/utils/spectralHistory.mjs";
import { historyDeleteOne } from "@/api/history";
import Tabinfor from "@/components/Tabinfor";
import WorkflowTrack from "@/components/WorkflowTrack.vue";
import ImgShow from "@/components/ImgShow";
import TiffUploadCard from "@/components/TiffUploadCard.vue";

export default {
  name: "SpectralIndices",
  components: {
    Tabinfor,
    WorkflowTrack,
    ImgShow,
    TiffUploadCard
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
      fileList: [],
      imgArr: [],
      allHistory: false,
      historyLoading: false,
      historyRequest: 0,
      historyError: "",
      projectId: readProjectId(window.location.search),
      indexType: "NDVI",
      year: "",
      bandMap: {
        nir: 4,
        red: 3,
        green: 2,
        swir: 5
      }
    };
  },
  computed: {
    historyProjectId() {
      return this.allHistory ? null : this.projectId;
    },
  },
  created() {
    this.getUploadImg("光谱指数计算");
  },
  methods: {
    createSrc,
    imgUpload,
    getUploadImg,
    historyDeleteOne,
    spectralHistoryTitle,
    getMore() {
      this.getUploadImg("光谱指数计算");
    },
    toggleHistoryScope() {
      this.allHistory = !this.allHistory;
      this.imgArr = [];
      this.getMore();
    },
    deleteHistoryItem(item) {
      const rid = item?.id;
      if (!rid) {
        this.$message.error("记录ID缺失，无法删除");
        return;
      }
      this.$confirm("此操作将永久删除该组记录, 是否继续?", "提示", {
        confirmButtonText: "确定",
        cancelButtonText: "取消",
        type: "warning",
      }).then(() => {
        return this.historyDeleteOne(rid);
      }).then(() => {
        this.$message.success("删除成功");
        this.getMore();
      }).catch(() => {});
    },
    startCompute() {
      if (this.running) return;
      if (!this.fileList.length) {
        this.$message.error("请先上传tif文件");
        return;
      }
      if (this.year.trim() && !/^\d{4}$/.test(this.year.trim())) {
        this.$message.error("年份请填四位数字或留空");
        return;
      }
      const bands = { NDVI: ["nir", "red"], NDWI: ["green", "nir"], NDSI: ["green", "swir"], NDBI: ["swir", "nir"] };
      const [first, second] = bands[this.indexType].map(key => this.bandMap[key]);
      if (![first, second].every(value => Number.isInteger(value) && value > 0) || first === second) {
        this.$message.error(this.indexType + " 需要两个不同的正整数波段序号");
        return;
      }
      const formData = new FormData();
      for (const item of this.fileList) {
        formData.append("files", item.raw || item);
      }
      formData.append("type", "光谱指数计算");
      formData.append("keepRawTiff", "true");
      const parameters = {
        index_type: this.indexType,
        year: this.year.trim(),
        band_map: { ...this.bandMap },
        ...(this.projectId ? { project_id: this.projectId } : {})
      };
      this.running = true;
      this.createSrc(formData).then((res) => {
        const uploadItems = res.data.data || [];
        const list = uploadItems.map((item) => ({
          src: item.src,
          raw_tiff_path: item.raw_tiff_path || ""
        }));
        return this.imgUpload({
          list,
          ...parameters
        }, "spectral_indices");
      }).then((res) => {
        const backendMsg = res?.data?.msg || "";
        if (backendMsg.includes("同步部分失败")) {
          this.$message.warning(backendMsg);
        } else {
          this.$message.success(backendMsg || "计算完成");
        }
        this.fileList = [];
        this.getMore();
      }).catch((err) => {
        // silent 上传腿拦截器不弹 toast，这里补；非 silent 腿拦截器已弹，避免双提示
        if (err?.silent !== false) {
          this.$message.error(err?.message || err?.response?.data?.msg || "计算失败");
        }
      }).finally(() => {
        this.running = false;
      });
    }
  }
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
  left: 0%;
  right: 0%;
  width: 220px;
}

.option-row {
  margin-top: 25px;
}

.history-toolbar, .history-actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.history-toolbar { margin: 24px 0 12px; }
.history-toolbar h2 { margin: 0; font-size: 19px; }
.compute-project { color: var(--text-secondary); font-size: 13px; }
.history-actions { margin-left: auto; }
.history-actions .el-button { margin: 0; }
.history-error {
  margin: 0 0 12px;
  padding: 10px 14px;
  color: var(--text-primary);
  background: var(--bg-card);
  border-left: 3px solid var(--el-color-danger);
}
</style>
