export function meanScopeLabel({ mean_scope: scope, boundary_status: status }) {
  if (scope === "mine_boundary" || (!scope && status === "ok")) return "矿界内平均值";
  if (scope === "image" || (!scope && status && status !== "ok")) return "整幅影像平均值";
  return "平均值（范围未记录）";
}

export function formatNumber(value) {
  if (value === null || value === undefined || String(value).trim() === "" || !Number.isFinite(Number(value))) {
    return "暂无";
  }
  return Number(value).toFixed(4);
}
