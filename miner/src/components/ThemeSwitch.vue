<template>
  <button class="theme-switch" type="button" :title="label" :aria-label="label" @click="toggle">
    <svg class="nav-icon" viewBox="0 0 24 24" aria-hidden="true">
      <path v-if="dark" d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0" />
      <path v-else d="M20 14A9 9 0 0 1 10 3a9 9 0 1 0 10 11Z" />
    </svg>
    <span v-if="!compact">{{ label }}</span>
  </button>
</template>

<script setup>
import { computed, ref, onUnmounted } from 'vue';

defineProps({ compact: Boolean });
const key = 'yn-display-theme';
const dark = ref(document.documentElement.dataset.theme === 'dark');
const label = computed(() => dark.value ? '切换浅色' : '切换深色');

function apply(value) {
  dark.value = value === 'dark';
  document.documentElement.dataset.theme = dark.value ? 'dark' : 'light';
}

function toggle() {
  apply(dark.value ? 'light' : 'dark');
  try {
    localStorage.setItem(key, document.documentElement.dataset.theme);
  } catch {
    console.warn('浏览器禁止保存外观偏好，本次切换仅在当前页面生效');
  }
}

function sync(event) {
  if (event.key === key) apply(event.newValue);
}
try {
  apply(localStorage.getItem(key));
} catch {
  console.warn('无法读取外观偏好，沿用当前主题');
}
window.addEventListener('storage', sync);
onUnmounted(() => window.removeEventListener('storage', sync));
</script>

<style scoped>
.theme-switch {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 8px;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
  color: var(--jx-text-muted);
  border: 1px solid var(--jx-border);
  border-radius: var(--jx-radius);
  background: var(--jx-surface);
}
.theme-switch:hover { color: var(--jx-primary); background: var(--jx-surface-muted); }
.login-page .theme-switch { position: absolute; top: 20px; right: 24px; }
</style>
