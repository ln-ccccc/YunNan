<template>
  <details
    class="mine-statistics"
    @toggle="onToggle"
  >
    <summary>逐矿统计（{{ count ?? rows.length }}）</summary>
    <p
      v-if="loading"
      class="state"
    >
      明细读取中…
    </p>
    <p
      v-else-if="failed"
      class="state"
      role="alert"
    >
      逐矿明细读取失败
      <button
        type="button"
        @click="load"
      >
        重试
      </button>
    </p>
    <p
      v-else-if="loaded && !rows.length"
      class="state"
    >
      这条记录没有可显示的逐矿明细
    </p>
    <p v-if="loaded && rows.length && skipped" class="state" role="status">
      已跳过 {{ skipped }} 条无有效矿山 ID 的记录
    </p>
    <table v-if="visible.length">
      <thead>
        <tr><th>矿山 ID</th><th>有效像元</th><th>平均值</th></tr>
      </thead>
      <tbody>
        <tr
          v-for="(row, index) in visible"
          :key="offset + index"
        >
          <td>{{ row.fid ?? "暂无" }}</td>
          <td>{{ row.pixel_count ?? "暂无" }}</td>
          <td>{{ formatNumber(row.mean) }}</td>
        </tr>
      </tbody>
    </table>
    <div
      v-if="rows.length > limit"
      class="pages"
    >
      <button
        type="button"
        :disabled="!offset"
        @click="offset -= limit"
      >
        上一页
      </button>
      {{ offset / limit + 1 }} / {{ Math.ceil(rows.length / limit) }}
      <button
        type="button"
        :disabled="offset + limit >= rows.length"
        @click="offset += limit"
      >
        下一页
      </button>
    </div>
  </details>
</template>

<script setup>
import { computed, ref, watch } from "vue";
import { historySpectralStats } from "@/api/history";
import { formatNumber } from "@/utils/spectralStats.mjs";
import { spectralDetailRows } from "@/utils/spectralHistory.mjs";

const props = defineProps({
  // 旧记录的明细内联在历史记录里；新记录只给矿山数，展开时按记录编号读取
  rows: { type: Array, default: () => [] },
  count: { type: Number, default: null },
  recordId: { type: [Number, String], default: null },
});
const limit = 10;
const fetched = ref(null);
const loading = ref(false);
const failed = ref(false);
const offset = ref(0);
let request = 0;

const detail = computed(() => props.rows.length ? props.rows : fetched.value || []);
const rows = computed(() => spectralDetailRows({ fid_stats: detail.value }));
const skipped = computed(() => detail.value.length - rows.value.length);
const loaded = computed(() => Boolean(props.rows.length) || fetched.value !== null);
const visible = computed(() => rows.value.slice(offset.value, offset.value + limit));

// 换了记录或内联明细变化：丢掉上一条的明细与页码
watch(() => [props.recordId, props.rows], () => {
  request += 1;
  fetched.value = null;
  failed.value = false;
  loading.value = false;
  offset.value = 0;
});
watch(() => rows.value.length, (length) => {
  const last = Math.max(0, Math.ceil(length / limit) - 1) * limit;
  if (offset.value > last) offset.value = last;
});

function onToggle(event) {
  if (event.target.open && !loaded.value && !loading.value) load();
}

function load() {
  if (props.recordId == null) return;
  const current = ++request;
  loading.value = true;
  failed.value = false;
  historySpectralStats(props.recordId).then((res) => {
    if (current !== request) return;
    const stats = res?.data?.data?.fid_stats;
    fetched.value = Array.isArray(stats) ? stats : [];
  }).catch(() => {
    if (current === request) failed.value = true;
  }).finally(() => {
    if (current === request) loading.value = false;
  });
}
</script>

<style scoped>
summary, button { color: var(--primary-color); cursor: pointer; }
summary:focus-visible, button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
table { width: 100%; border-collapse: collapse; text-align: right; }
th, td { border-bottom: 1px solid var(--border-color); padding: 4px; overflow-wrap: anywhere; }
th:first-child, td:first-child { text-align: left; }
.pages { display: flex; justify-content: space-between; padding: 6px 0; }
.state { margin: 6px 0; }
.state button { background: transparent; border: none; margin-left: 8px; padding: 0; }
button:disabled { opacity: .55; cursor: not-allowed; }
button { background: transparent; border: none; }
</style>
