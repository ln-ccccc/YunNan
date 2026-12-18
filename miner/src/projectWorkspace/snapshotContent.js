// 配置快照列表每一行的内容摘要（纯函数，便于单测）。
// 摘要来自后端 snapshots.manifest_content_summary：矿山数、数据登记数、指数数据（有数据的矿山数、
// 种类、来源表份数）、导出记录数、活动记录数。列表里写明"带没带指数数据"，迁移或恢复前就看得见，
// 不用等导进别的项目才发现少了一块。

const INDEX_CODES = { ndvi: 'NDVI', ndbi: 'NDBI', ndwi: 'NDWI', ndsi: 'NDSI' };

export function snapshotContentText(content) {
  if (!content || typeof content !== 'object') {
    return '内容明细未记录（这项功能上线前生成的快照），可下载清单查看';
  }
  const count = (value) => (Number.isFinite(Number(value)) ? Number(value) : 0);
  const indices = content.indices && typeof content.indices === 'object' ? content.indices : {};
  const parts = [`矿山 ${count(content.mines)} 座`, `数据登记 ${count(content.datasets)} 份`];
  const indexMines = count(indices.mines);
  const types = Array.isArray(indices.types) ? indices.types.map((key) => INDEX_CODES[key] || key) : [];
  parts.push(indexMines
    ? `指数数据 ${types.join('、') || '（种类未记录）'}（${indexMines} 座，来源表 ${count(indices.sources)} 份）`
    : '指数数据：无');
  if (count(content.exports)) parts.push(`导出记录 ${count(content.exports)} 条`);
  parts.push(`活动记录 ${count(content.activities)} 条`);
  return `含：${parts.join('、')}；不含影像、瓦片和成果文件本身（只带它们的登记信息）`;
}
