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
 * 保存、拆分 / 重画预览时给用户看的重叠说明；没有需要确认的重叠时返回空串。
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

/**
 * 回滚确认框里的重叠说法。恢复出来的是目标版本的原样内容：其中出现的重叠都是那个版本原有的，
 * 所以不套用「编号变化 / 真新增」的说法，也不提拆分合并重画——这里要说清的是重叠会怎样变，
 * 以及回滚不修正它们（契约：不自动修正历史重叠，但要明确提示）。
 * 没有任何变化时返回「重叠情况与当前版本相同。」；报告不完整（没有 overlap_change）时返回空串。
 */
export function describeRollbackOverlap(report, target, formatArea = (value) => String(value)) {
  const rows = Array.isArray(report?.overlaps) ? report.overlaps : null;
  const change = report?.overlap_change;
  if (!rows || !change) return '';
  const count = (status) => rows.filter((row) => row.status === status).length;
  const labels = [['new', '新增'], ['increased', '扩大'], ['changed', '位置改变'], ['reduced', '减少'], ['removed', '消除']];
  const items = labels.filter(([status]) => count(status) > 0).map(([status, label]) => `${label} ${count(status)} 对`);
  if (!items.length) return '重叠情况与当前版本相同。';
  const areas = [];
  if (Number(change.gained_area_m2) > 0) areas.push(`新增重叠范围 ${formatArea(change.gained_area_m2)} m²`);
  if (Number(change.lost_area_m2) > 0) areas.push(`消失 ${formatArea(change.lost_area_m2)} m²`);
  const restoredOverlap = count('new') + count('increased') + count('changed') > 0;
  const note = restoredOverlap ? `恢复后出现的重叠都是 V${target} 原有的，回滚不会修正，可在恢复后用「检查几何」查看并处理。` : '';
  return [`重叠会变回 V${target} 当时的状态：与当前版本相比${items.join('、')}${areas.length ? `（${areas.join('，')}）` : ''}。`, note].filter(Boolean).join('');
}

/**
 * 回滚确认框的内容：恢复到哪个版本、会生成哪个新版本、图斑与覆盖怎么变、重叠会怎样变。
 * preview 是 rollback-preview 的 data（diff 以当前版本为原版本、目标版本为目标版本）；
 * targetMeta 是目标版本的作者与时间等说明文字，可为空。
 */
export function rollbackConfirmMessage(preview, target, next, formatArea = (value) => String(value), targetMeta = '') {
  const counts = preview?.diff?.counts || {};
  const coverage = preview?.topology?.coverage || {};
  const lines = [`将把成果恢复为 V${target}${targetMeta ? `（${targetMeta}）` : ''}的内容，并创建新版本 V${next}；历史版本保持不变。`];
  if (!Number(preview?.target_revision?.feature_count)) {
    lines.push(`注意：V${target} 没有任何图斑，回滚后当前成果的图斑会被全部移除。`);
  }
  lines.push(`与当前版本相比：恢复 ${counts.added ?? 0} 个图斑，移除 ${counts.removed ?? 0} 个，${counts.class_changed ?? 0} 个改类，${counts.geometry_changed ?? 0} 个边界变化；覆盖减少 ${formatArea(coverage.lost_area_m2)} m²、增加 ${formatArea(coverage.gained_area_m2)} m²。`);
  const overlapText = describeRollbackOverlap(preview?.topology, target, formatArea);
  if (overlapText) lines.push(overlapText);
  return lines.join('');
}

/**
 * 回滚失败时给用户看的原因。incompleteMessage 是几何检查未完成时的说法（调用方读 errors 列表后给出）。
 * 「结果不确定」（超时、断网且请求已发出）由调用方单独提示，不走这里。
 */
export function rollbackFailureMessage(error, fallback, incompleteMessage) {
  const details = error?.details || {};
  if (error?.status === 409) return '成果已有新版本，本次没有回滚，也没有覆盖他人的修改。请重新加载后再预览回滚。';
  if (details.code === 'ROLLBACK_CONFIRMATION_STALE') return '成果内容在预览之后发生了变化，本次没有回滚。请重新加载后再预览回滚。';
  if (details.code === 'INVALID_REVISION_SNAPSHOT') return `历史版本的快照不完整，本次没有回滚：${details.reason || '请管理员核对该版本的快照文件'}`;
  if (details.code === 'TOPOLOGY_CHECK_INCOMPLETE') return incompleteMessage;
  return details.reason || error?.message || fallback;
}
