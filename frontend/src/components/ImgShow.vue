<template>
  <el-card style="margin-bottom: 10px">
    <el-empty
      v-if="childImgArr.length === 0"
      :image-size="200"
    />
    <div class="img-display-box">
      <div
        v-for="(item,index) in childImgArr"
        :key="item.data?.index_type ? 'spectral-' + (item.id ?? index) : index"
        class="img-display-item"
      >
        <el-divider class="img-divider">
          第<span class="index-number">{{ item.display_index || (index + 1) }}</span>组
          <span
            class="delete-item"
            @click="$emit('delete-item', item)"
          >删除该组</span>
        </el-divider>
        <div>
          <el-image
            ref="tableTab"
            class="img-display"
            :src="item.before_img"
            :fit="fit"
            :lazy="true"
            :preview-src-list="[item.before_img]"
            :preview-teleported="true"
          />
         
          <div class="img-infor">
            <span>原图</span>
          </div>
        </div>
        <div>
          <div v-if="item.type!=='场景分类'">
            <div style="display: flex;">
              <div>
                <el-image
                  ref="tableTab"
                  class="img-display"
                  :src="item.after_img"
                  :fit="fit"
                  :lazy="true"
                  :preview-src-list="[item.after_img]"
                  :preview-teleported="true"
                />
                <div class="img-infor">
                  <span>分析结果</span>
                  <span
                    @click="
                      downloadimgWithWords(
                        item.display_index || (index + 1),
                        item.after_img,
                        `${item.type}结果图.png`
                      )
                    "
                  ><i class="iconfont icon-xiazai" /></span>
                </div>
                <!-- 独立地物分类：影像名、切片数，以及可在 GIS 里打开的 GeoTIFF -->
                <div
                  v-if="item.data && item.data.standalone"
                  class="spectral-stat"
                >
                  <div>{{ item.data.standalone.name }}</div>
                  <div v-if="item.data.standalone.tiles">
                    共 {{ item.data.standalone.tiles }} 个切片<span v-if="item.data.standalone.failed_tiles">，{{ item.data.standalone.failed_tiles }} 个失败</span>
                  </div>
                  <!-- 框选区域的成果只覆盖所框范围：卡片上写明经纬度，免得被当成整幅成果 -->
                  <div
                    v-if="item.data.standalone.roi_bbox"
                    :title="formatBbox(item.data.standalone.roi_bbox, 5)"
                  >
                    只解译框选区域：{{ formatBbox(item.data.standalone.roi_bbox, 3) }}
                  </div>
                  <div
                    v-if="item.data.standalone.files"
                    class="standalone-downloads"
                  >
                    <span
                      v-if="item.data.standalone.files.label"
                      @click="downloadimgWithWords(-1, backendUrl(item.data.standalone.files.label), '地物分类-分类栅格.tif')"
                    ><i class="iconfont icon-xiazai" />分类栅格（GeoTIFF）</span>
                    <span
                      v-if="item.data.standalone.files.overlay"
                      @click="downloadimgWithWords(-1, backendUrl(item.data.standalone.files.overlay), '地物分类-叠加图.tif')"
                    ><i class="iconfont icon-xiazai" />叠加图（GeoTIFF）</span>
                  </div>
                </div>
                <div
                  v-if="item.data && item.data.index_type"
                  class="spectral-stat"
                >
                  <div><span v-if="item.data.year">{{ item.data.year }} 年 · </span>{{ item.data.index_type }} {{ meanScopeLabel(item.data) }}：{{ formatNumber(item.data.mean) }}</div>
                  <div>{{ item.data.project_id ? '项目 ' + item.data.project_id : '未标注项目' }}</div>
                  <div v-if="item.data.valid_pixel_count != null">
                    有效像元：{{ item.data.valid_pixel_count }}
                  </div>
                  <MineStatistics
                    v-if="hasSpectralDetail(item.data)"
                    :record-id="item.id"
                    :count="item.data.fid_count"
                    :rows="item.data.fid_stats"
                  />
                  <div v-if="item.data.boundary_status && item.data.boundary_status !== 'ok'">
                    边界状态：{{ boundaryStatusText(item.data.boundary_status) }}
                  </div>
                </div>
              </div>
              
              <!-- 地物分类图例 -->
              <div v-if="item.type === '地物分类'" style="margin-left: 20px; display: flex; flex-direction: column; justify-content: center;">
                <h4>类别图例</h4>
                <div style="font-size: 14px; line-height: 1.8;">
                   <div style="display: flex; align-items: center;"><span style="width: 20px; height: 20px; background-color: rgb(0, 255, 0); margin-right: 8px;"></span> <span>草地 (Grassland)</span></div>
                   <div style="display: flex; align-items: center;"><span style="width: 20px; height: 20px; background-color: rgb(0, 128, 0); margin-right: 8px;"></span> <span>林地 (Forest)</span></div>
                   <div style="display: flex; align-items: center;"><span style="width: 20px; height: 20px; background-color: rgb(255, 0, 0); margin-right: 8px;"></span> <span>建筑 (Building)</span></div>
                   <div style="display: flex; align-items: center;"><span style="width: 20px; height: 20px; background-color: rgb(255, 255, 0); margin-right: 8px;"></span> <span>道路 (Road)</span></div>
                   <div style="display: flex; align-items: center;"><span style="width: 20px; height: 20px; background-color: rgb(255, 0, 255); margin-right: 8px;"></span> <span>裸地 (Bareground)</span></div>
                   <div style="display: flex; align-items: center;"><span style="width: 20px; height: 20px; background-color: rgb(0, 191, 255); margin-right: 8px;"></span> <span>水体 (Water)</span></div>
                </div>
                <el-button
                  v-if="canEditClassificationResult(item)"
                  type="primary"
                  plain
                  size="small"
                  style="margin-top: 14px;"
                  @click="openClassificationEditor(item)"
                >
                  编辑矢量成果
                </el-button>
                <div
                  v-else-if="item?.data?.vector_status === 'vector_failed'"
                  class="vector-status"
                >
                  矢量成果不可编辑：{{ item.data.vector_error || '自动矢量化失败' }}
                </div>
              </div>
            </div>
          </div>
          <div
            v-else
            class="img-index"
          >
            <span class="index-number ">{{ Object.keys(item.data)[0] }}: {{ item.data[Object.keys(item.data)] }}</span>
          </div>
        </div>
      </div>
    </div>
  </el-card>
</template>

<script>
import { downloadimgWithWords } from "@/utils/download.js";
import { buildClassificationResultRoute } from "@/utils/classificationResultContext.mjs";
import { formatBbox } from "@/utils/roiGeometry.mjs";
import { meanScopeLabel, formatNumber } from "@/utils/spectralStats.mjs";
import { hasSpectralDetail } from "@/utils/spectralHistory.mjs";
import global from "@/global";
import MineStatistics from "./MineStatistics.vue";

export default {
  name: "Imgshow",
  components: { MineStatistics },
  emits: ["delete-item"],
  props: {
    imgArr:{
      type:Array,
      default(){
        return []
      }
    },
  },
  data() {
    return {
      fit: "fill",
      childImgArr:[]
    };
  },
  mounted() {
    this.childImgArr = this.imgArr
  },
  updated() {
    this.childImgArr = this.imgArr
  },
  methods: {
    formatBbox,
    downloadimgWithWords,
    // 历史记录里的成果地址是站内相对路径，下载时要拼上后端地址
    backendUrl(path) {
      return String(path || "").startsWith("http") ? path : `${global.BASEURL}${String(path || "").replace(/^\//, "")}`;
    },
    canEditClassificationResult(item) {
      const data = item?.data || {};
      return Number.isSafeInteger(Number(data.project_id))
        && Number(data.project_id) > 0
        && Number.isSafeInteger(Number(data.result_id))
        && Number(data.result_id) > 0
        && (data.vector_status === 'ready' || data.vector_status === 'ready_empty');
    },
    openClassificationEditor(item) {
      const data = item?.data || {};
      const target = buildClassificationResultRoute(data.project_id, data.result_id);
      if (!target) {
        this.$message.error('当前分类记录缺少可编辑的矢量成果');
        return;
      }
      this.$router.push(target);
    },
  meanScopeLabel,
  formatNumber,
  hasSpectralDetail,
  boundaryStatusText(status) {
      const statusMap = {
        standalone: "未使用矿界",
        vector_missing: "未找到矿界文件",
        no_valid_pixels: "矿界内没有有效像元",
        kml_missing: "未找到KML边界文件",
        no_boundary_overlap: "影像与矿山边界无重叠",
        raster_missing_crs: "影像缺少坐标系",
      };
      return statusMap[status] || status;
    },
  },
};
</script>

<style scoped lang="less">
* {
  font-family: SimHei sans-serif;
}
.index-number {
  font-family: Yu Gothic Medium;
  font-style: oblique;
  font-size: 30px;
  margin-left: 5px;
  margin-right: 10px;
}
.delete-item {
  font-size: 14px;
  color: #409eff;
  cursor: pointer;
  margin-left: 8px;
}
.spectral-stat {
  width: 21rem;
  line-height: 1.8;
  margin: 4px auto 10px;
  text-align: left;
  font-size: 15px;
  color: var(--text-primary);
}
.standalone-downloads span {
  cursor: pointer;
  color: #409eff;
  margin-right: 12px;
}
.vector-status {
  width: 210px;
  margin-top: 14px;
  color: #d97706;
  font-size: 13px;
  line-height: 1.55;
}
.img-infor {
  text-align: center;
  font-size: 18px;
  margin-top: 5px;
  margin-bottom: 10px;
  height: 30px;
  line-height: 30px;
  font-weight: 500;
  font-family: Microsoft JhengHei UI, sans-serif;
}
.img-display-box{
  display: flex;
  flex-direction: column;
  .img-display-item{
    display: flex;
    flex-direction: row;
    justify-content: space-evenly;
    flex-wrap: wrap;
    .img-index{
      line-height: 21rem;
    }
  .img-display{
    width:21rem;
    height: 21rem;
  }
    .img-divider{
      align-items: center;
    }
  }
}
.el-divider /deep/{
  background-color: var(--bg-card);
}
</style>
