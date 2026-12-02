// 项目工作台「指数数据」面板的纯逻辑（便于单测）：把选中的 Excel 读成上传体、把后端的预览/导入结果
// 整理成给使用人看的几句话和可操作状态。接口与口径见 backend/applications/project_hub/index_series.py。

export const INDEX_CODES = { ndvi: 'NDVI', ndbi: 'NDBI', ndwi: 'NDWI', ndsi: 'NDSI' };
export const INDEX_NAMES = { ndvi: '归一化植被指数', ndbi: '归一化建筑指数', ndwi: '归一化水体指数', ndsi: '绿光与短波红外的归一化差值指数' };
export const INDEX_REQUIREMENTS = {
  ndvi: '需要含近红外、红光波段的多光谱影像',
  ndbi: '需要含短波红外、近红外波段的多光谱影像',
  ndwi: '需要含绿光、近红外波段的多光谱影像',
  ndsi: '需要含绿光、短波红外波段的多光谱影像',
};
export const MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

// 浏览器与 Node 都有 File/Blob.arrayBuffer；base64 自己拼，不依赖 FileReader/btoa 的差异
export async function fileToBase64(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const chunk = 0x8000;
  let binary = '';
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

export function buildIndexUploadPayload(filename, contentB64, extra = {}) {
  return { filename, content_b64: contentB64, ...extra };
}

export function sourceLabelOf(index) {
  const imported = Number(index?.points_imported) || 0;
  const computed = Number(index?.points_computed) || 0;
  if (!imported && !computed) return '暂无真实数据';
  if (imported && computed) return '历史导入 + 系统计算';
  return imported ? '历史导入' : '系统计算';
}

export function statusLineOf(index) {
  const withData = Number(index?.mines_with_data) || 0;
  const periods = (index?.periods || []).filter(Boolean);
  if (!withData) return '还没有数据';
  const span = periods.length > 4 ? `${periods[0]} … ${periods[periods.length - 1]}（共 ${periods.length} 期）` : periods.join('、');
  return `${withData} 座矿山有数据${periods.length ? `；统计周期：${span}` : ''}`;
}

// 把预览（= dry-run）结果整理成：一句话结论、需要提醒的事项、能不能确认、是否需要勾选覆盖
export function summarizeIndexPlan(plan) {
  const points = plan?.points || {};
  const warnings = [];
  const conflicts = plan?.conflicts || [];
  const differing = conflicts.filter((item) => item.kind === 'imported_differs');
  const keptComputed = conflicts.filter((item) => item.kind === 'kept_computed');
  if (plan?.mines_unbound) {
    const samples = (plan.unbound_samples || []).join('、');
    warnings.push(`有 ${plan.mines_unbound} 行的矿山编号不属于本项目（如 ${samples}），不会导入`);
  }
  for (const [kind, count] of Object.entries(plan?.issue_counts || {})) {
    const text = {
      duplicate_merged: '重复且数值相同的行，已合并',
      duplicate_conflict: '重复但数值不同的行，保留先出现的那条',
      invalid_value: '不是数字的单元格，已忽略',
      out_of_range: '超出 −1～1 的单元格，已忽略',
      bad_fid: '矿山编号不是正整数的行，已跳过',
    }[kind] || kind;
    warnings.push(`${text}：${count} 处`);
  }
  if (plan?.ignored_columns?.length) warnings.push(`未识别、已忽略的列：${plan.ignored_columns.join('、')}`);
  // 表里有这一列、但本项目的矿山在这一列都没有数值（如只有编号 1 有值的列）：明说不会导入
  const written = new Set((plan?.periods_written || []).map((period) => period?.label));
  if (written.size) {
    const emptyColumns = (plan?.periods || []).map((period) => period?.label).filter((label) => label && !written.has(label));
    if (emptyColumns.length) warnings.push(`表里的 ${emptyColumns.join('、')} 列在本项目的矿山里没有数值，不会导入`);
  }
  const keptComputedCount = Number(points.kept_computed) || 0;
  if (keptComputedCount) {
    warnings.push(`有 ${keptComputedCount} 个周期已经有系统计算值：保留系统计算值，这次导入的值不写入这些周期的统计`);
  }
  if (differing.length) warnings.push(`有 ${differing.length} 个周期的历史导入值与现有数据不同：默认保留现有值；要换成新值请勾选「覆盖」`);
  const toChange = (Number(points.to_add) || 0) + (Number(points.to_overwrite) || 0);
  const unchanged = Number(points.unchanged) || 0;
  const keptExisting = Number(points.kept_existing) || 0;
  // 早期迁移进来的旧数据只留下了周期起始年：表里的值与它相同，确认后给它补上周期和来源（数值不变）
  const relabeled = Number(points.relabeled) || 0;
  let headline;
  if (!plan?.mines_matched) {
    headline = '这份表里没有本项目的矿山，无法导入';
  } else if (!toChange && keptExisting) {
    // 数据都在，只是表里有几个值和系统里的不同：不勾选覆盖就没有任何可写入的变化
    headline = `这 ${plan.mines_matched} 座矿山的数据都已在系统里：${unchanged} 个值完全相同，${keptExisting} 个值不同（默认保留系统里的值）。要换成表里的值，请勾选「覆盖」`;
    if (relabeled) headline += `；确认后会给 ${relabeled} 个早期迁移的值补上统计周期`;
  } else if (!toChange && relabeled) {
    headline = `这 ${plan.mines_matched} 座矿山的数据已经都在系统里（${unchanged} 个值完全相同）；确认后给 ${relabeled} 个早期迁移进来的值补上统计周期和来源，数值不变`;
  } else if (!toChange) {
    headline = `这 ${plan.mines_matched} 座矿山的数据已经都在系统里（${unchanged} 个值完全相同），导入不会改动任何数据`;
  } else {
    const parts = [];
    if (points.to_add) parts.push(`新增 ${points.to_add} 个值`);
    if (points.to_overwrite) parts.push(`覆盖 ${points.to_overwrite} 个历史导入值`);
    if (relabeled) parts.push(`给 ${relabeled} 个早期迁移的值补上统计周期`);
    if (unchanged) parts.push(`${unchanged} 个值已存在、保持不变`);
    if (keptExisting) parts.push(`${keptExisting} 个不同的历史导入值保留现有值`);
    headline = `${plan.mines_matched} 座矿山：${parts.join('，')}`;
  }
  return {
    headline,
    warnings,
    // 勾选后冲突条目从"数值不同"变成"将覆盖"，勾选框要留着，才能取消勾选
    needsOverwrite: conflicts.some((item) => item.kind === 'imported_differs' || item.kind === 'overwritten'),
    // 没有可写入的变化时按钮只表示"确认过了"，不重复写文件；给旧数据补周期信息算可写入的变化
    canConfirm: Boolean(plan?.mines_matched) && (toChange > 0 || relabeled > 0),
    nothingToChange: Boolean(plan?.mines_matched) && toChange === 0 && relabeled === 0,
    // 需要勾选覆盖才有可写入的变化
    needsOverwriteToProceed: Boolean(plan?.mines_matched) && toChange === 0 && keptExisting > 0,
  };
}

export function formatIndexConflict(item) {
  const show = (value) => (typeof value === 'number' ? value.toFixed(3) : '—');
  if (item.kind === 'kept_computed') return `${item.year}：已有系统计算值，保留系统值（导入值 ${show(item.incoming)} 不写入统计）`;
  if (item.kind === 'imported_differs') return `${item.year}：现有 ${show(item.existing)}，表中 ${show(item.incoming)}`;
  if (item.kind === 'overwritten') return `${item.year}：${show(item.existing)} → ${show(item.incoming)}`;
  return `${item.year}：${item.kind}`;
}
