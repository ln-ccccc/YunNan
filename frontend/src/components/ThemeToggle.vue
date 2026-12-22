<template>
  <button type="button" class="theme-toggle" :aria-pressed="dark" aria-label="深色模式" @click="toggle">
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true">
      <circle cx="12" cy="12" r="9" />
      <path d="M12 3v18a9 9 0 0 0 0-18" fill="currentColor" />
    </svg>
    {{ dark ? "浅色" : "深色" }}
  </button>
</template>

<script setup>
import { ref } from "vue";

const dark = ref(document.documentElement.dataset.theme === "dark");
function toggle() {
  dark.value = !dark.value;
  const theme = dark.value ? "dark" : "light";
  document.documentElement.dataset.theme = theme;
  try {
    localStorage.setItem("yn-display-theme", theme);
  } catch (error) {
    console.warn("浏览器无法保存显示偏好", error.name);
  }
}
</script>

<style scoped>
.theme-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  font-size: 13px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  background: var(--bg-card);
  color: var(--text-secondary);
  cursor: pointer;
}
.theme-toggle:hover { background: var(--bg-hover); color: var(--primary-color); }
.login-page .theme-toggle { position: absolute; top: 20px; right: 20px; }
</style>
