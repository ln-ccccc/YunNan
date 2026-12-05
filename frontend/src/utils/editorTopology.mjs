// 几何检查报告的读法（纯逻辑，有行为测试）：哪些重叠需要用户确认，其中哪些只是编号关系变了。
//
// 重叠行按稳定编号配对，所以拆分、合并、重画后重新领号的历史重叠也会以 new 出现；而新画一个压在
// 别人身上的面同样带新编号——只看编号分不开这两种情形。服务端对每一对给出
// inside_historical_overlap / fresh_area_m2（不看编号、只看土地），顶层给出 overlap_change。
// 这里只影响说法；确认规则不变：状态是 new / increased / changed 的对子，保存前都要用户确认。

export const ATTENTION_STATUSES = ['new', 'increased', 'changed'];

export function needsConfirmation(row) {
  return ATTENTION_STATUSES.includes(row?.status);
}

/** 拆出需要确认的对子里「真的多出一块被重叠的地」与「落在已有重叠范围之内」的两部分。 */
export function classifyOverlapReport(report) {
  const rows = Array.isArray(report?.overlaps) ? report.overlaps : [];
  const attention = rows.filter(needsConfirmation);
  const insideHistorical = attention.filter((row) => row.inside_historical_overlap === true);
  return {
    attention,
    genuine: attention.filter((row) => row.inside_historical_overlap !== true),
    insideHistorical,
    // 服务端是否带新字段；旧服务端的报告没有，只能退回保守的笼统说法
    classified: attention.every((row) => typeof row.inside_historical_overlap === 'boolean'),
    gainedAreaM2: Number(report?.overlap_change?.gained_area_m2 || 0),
    lostAreaM2: Number(report?.overlap_change?.lost_area_m2 || 0),
  };
}

/**
 * 保存、拆分 / 重画预览、回滚确认时给用户看的重叠说明；没有需要确认的重叠时返回空串。
 * formatArea 把平方米数字转成展示用的字符串。
 */
export function describeOverlapAttention(report, formatArea = (value) => String(value)) {
  const { attention, genuine, insideHistorical, classified, gainedAreaM2 } = classifyOverlapReport(report);
  if (!attention.length) return '';
  if (!classified) return `发现 ${attention.length} 对新增或扩大的重叠`;
  const parts = [];
  if (genuine.length) {
    parts.push(`${genuine.length} 对新增或扩大的重叠，新增重叠范围 ${formatArea(gainedAreaM2)} m²`);
  }
  if (insideHistorical.length) {
    parts.push(`${insideHistorical.length} 对落在当前版本已有的重叠范围之内，没有新增重叠范围（拆分、合并或重画后编号变化时会出现）`);
  }
  return `发现 ${parts.join('；')}`;
}

/** 重叠列表里每一行的状态说法。statusLabel 是既有的状态名（新增重叠 / 扩大 / 位置改变 …）。 */
export function overlapRowLabel(row, statusLabel) {
  if (row?.inside_historical_overlap !== true) return statusLabel;
  return row.status === 'new' ? '编号变化' : `${statusLabel}（在已有重叠范围内）`;
}
