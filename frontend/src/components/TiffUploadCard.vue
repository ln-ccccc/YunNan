<template>
  <el-card
    class="tiff-upload-card"
    style="border: 1px solid var(--el-border-color)"
  >
    <div
      class="upload-card upload-dropzone"
      @click="openFolderPicker"
      @dragover.prevent
      @dragenter.prevent
      @drop.prevent="handleNativeDrop"
    >
      <i class="iconfont icon-yunduanshangchuan" />
      <div class="el-upload__text">
        拖入影像或文件夹
      </div>
      <div class="el-upload__tip">
        支持 TIFF、IMG、JP2 和配对的 ENVI 文件
      </div>
      <div class="file-actions" @click.stop>
        <el-button size="small" @click="openFilePicker">选择文件</el-button>
        <el-button size="small" @click="openFolderPicker">选择整个文件夹</el-button>
      </div>
    </div>
    <div v-if="modelValue.length" class="selected-files">
      <div class="selected-files__title">
        已选 {{ modelValue.length }} 个文件
        <el-button size="small" @click="clearFiles">{{ clearText }}</el-button>
      </div>
      <div v-for="item in modelValue.slice(0, 8)" :key="item.uid" class="selected-files__item">
        {{ item.name }}
      </div>
      <div v-if="modelValue.length > 8" class="selected-files__item">
        另有 {{ modelValue.length - 8 }} 个文件待上传
      </div>
    </div>
    <input
      ref="folderInput"
      type="file"
      webkitdirectory
      multiple
      style="display: none;"
      @change="handleFolderSelect"
    >
    <input
      ref="fileInput"
      type="file"
      accept=".tif,.tiff,.TIF,.TIFF,.img,.IMG,.jp2,.JP2,.dat,.bin,.hdr"
      multiple
      style="display: none;"
      @change="handleFileSelect"
    >
    <el-row justify="center">
      <el-collapse class="format-help">
        <el-collapse-item title="格式适配说明与大小上限" name="fmt">
          <div class="format-help-body">
            <p>· 地理栅格：tif / tiff / img（ERDAS）/ jp2 / ENVI（.dat 或 .bin + 同名 .hdr 成对上传）——直读不转换，需带坐标系（CRS）</p>
            <p>· DOM / DSM 影像通常为 GeoTIFF 或 IMG，直接上传即可</p>
            <p>· 多光谱 / 高光谱：多波段直读，光谱指数页可指定 NIR/RED/GREEN/SWIR 波段号</p>
            <p>· 分类上传超过分片阈值时自动分片，ENVI 请控制在单次 512 MB 以内</p>
            <p>· 分类分片上传支持暂停续传——暂停后重新点击开始处理将从断点继续</p>
          </div>
        </el-collapse-item>
      </el-collapse>
    </el-row>
    <slot />
  </el-card>
</template>

<script>
import {
  createUploadItems,
  filesFromInputEvent,
  isValidTiff,
  normalizeSelectedItems,
  readDroppedItems,
} from "@/utils/tiffSelection.mjs";

// 地物分类与光谱指数两页共享的 tif 上传卡：拖拽/文件夹/文件选择、递归过滤、清空。
// fileList 归父组件所有（v-model）；选择结果经 select 事件带出（空数组=全部被拒），
// 父级据此做页面联动（裁剪预览、批量关裁剪等）。
export default {
  name: "TiffUploadCard",
  props: {
    modelValue: {
      type: Array,
      default: () => [],
    },
    clearText: {
      type: String,
      default: "清空图片",
    },
  },
  emits: ["update:modelValue", "select"],
  watch: {
    // 父级从外部清空（如裁剪完成 notvisible）时同步复位 input value，
    // 否则残留 value 会吞掉下一次选择同名文件/文件夹的 change 事件
    modelValue(next) {
      if (!next || next.length === 0) this.resetInputs();
    },
  },
  methods: {
    resetInputs() {
      if (this.$refs.folderInput) this.$refs.folderInput.value = "";
      if (this.$refs.fileInput) this.$refs.fileInput.value = "";
    },
    clearFiles() {
      this.resetInputs();
      this.$emit("update:modelValue", []);
      this.$emit("select", []);
      this.$message.success("清除成功");
    },
    openFolderPicker() {
      if (this.$refs.folderInput) {
        this.$refs.folderInput.value = "";
        this.$refs.folderInput.click();
      }
    },
    openFilePicker() {
      if (this.$refs.fileInput) {
        this.$refs.fileInput.value = "";
        this.$refs.fileInput.click();
      }
    },
    applySelection(inputFiles) {
      const normalizedFiles = normalizeSelectedItems(inputFiles);
      const validFiles = normalizedFiles.filter((file) => isValidTiff(file));
      const invalidCount = normalizedFiles.length - validFiles.length;
      if (invalidCount > 0) {
        this.$message.warning(`已忽略 ${invalidCount} 个非 tif/tiff 文件`);
      }
      const items = createUploadItems(validFiles);
      if (items.length === 0) {
        this.$message.error("只允许上传 tif / tiff 格式,请重新上传");
      }
      this.$emit("update:modelValue", items);
      this.$emit("select", items);
      return items;
    },
    handleFileSelect(event) {
      const rawFiles = filesFromInputEvent(event);
      if (rawFiles.length === 0) return;
      this.applySelection(rawFiles);
      event.target.value = "";
    },
    handleFolderSelect(event) {
      const rawFiles = filesFromInputEvent(event);
      if (rawFiles.length === 0) return;
      this.applySelection(rawFiles);
      event.target.value = "";
    },
    async handleNativeDrop(event) {
      const items = Array.from(event?.dataTransfer?.items || []);
      const filesFromDrop = await readDroppedItems(items);
      if (filesFromDrop.length > 0) {
        this.applySelection(filesFromDrop);
        return;
      }
      const rawFiles = Array.from(event?.dataTransfer?.files || []);
      if (rawFiles.length > 0) {
        this.applySelection(rawFiles);
      }
    },
  },
};
</script>

<style lang="less" scoped>
.upload-dropzone {
  min-height: 132px;
  padding: 18px 16px 14px;
  text-align: center;
  cursor: pointer;
}

.upload-dropzone .iconfont {
  display: block;
  font-size: 38px;
  line-height: 1;
  margin-bottom: 8px;
  color: var(--theme--color);
}

.upload-dropzone .el-upload__text {
  font-size: 15px;
  line-height: 1.5;
}

.upload-dropzone .el-upload__tip {
  margin-top: 4px;
  line-height: 1.4;
}

.file-actions {
  display: inline-flex;
  gap: 8px;
  margin-top: 10px;
}
.file-actions .el-button { margin: 0; }
.format-help { margin-top: 6px; width: 100%; border: none; }
.format-help :deep(.el-collapse-item__header) {
  font-size: 12px; color: #909399; height: 32px; line-height: 32px;
  border-bottom: none; justify-content: center;
}
.format-help :deep(.el-collapse-item__wrap) { border-bottom: none; }
.format-help :deep(.el-collapse-item__content) { padding-bottom: 4px; }
.format-help-body { font-size: 12px; color: #909399; line-height: 1.8; text-align: left; }
.format-help-body p { margin: 0; }

.selected-files {
  margin-top: 10px;
  text-align: left;
  max-height: 124px;
  overflow: auto;
  border-radius: 6px;
  padding: 10px;
}

.selected-files__title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-weight: 700;
  margin-bottom: 8px;
}

.selected-files__item {
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.6;
  word-break: break-all;
}
</style>
