// 与后端 _geometry.py 相同的球面面积口径；仅供界面估算，正式统计以后端为准。
const RADIUS = 6371008.8;

export function setEditorMode(draw, mode, options, onMode) {
  draw.changeMode(mode, options);
  onMode(draw.getMode());
}

export function canApplyMerge(draw) {
  return draw?.getMode() !== 'draw_polygon';
}

export function locateCollection(draw, selectedOnly) {
  return selectedOnly ? draw.getSelected() : draw.getAll();
}

export function unsavedWork(dirty, sketching) { return Boolean(dirty || sketching); }

export function completedDraftJson(sketching, lastCompleted, current) {
  return sketching ? lastCompleted : current;
}

export function hoveredFeatureId(features, mode) {
  if (mode !== 'simple_select') return null;
  const item = features.find((feature) => feature?.properties?.meta === 'feature');
  return item?.properties?.active === 'false' && item.properties.id != null ? item.properties.id : null;
}
function ringArea(ring) {
  if (!Array.isArray(ring) || ring.length < 3) return 0;
  let total = 0;
  for (let i = 0; i < ring.length; i += 1) {
    const a = ring[i];
    const b = ring[(i + 1) % ring.length];
    if (!Array.isArray(a) || !Array.isArray(b) || ![a[0], a[1], b[0], b[1]].every(Number.isFinite)) return 0;
    const rad = Math.PI / 180;
    total += (b[0] - a[0]) * rad * (2 + Math.sin(a[1] * rad) + Math.sin(b[1] * rad));
  }
  return total * RADIUS * RADIUS / 2;
}

export function featureSummary(feature) {
  const geometry = feature?.geometry;
  const polygons = geometry?.type === 'Polygon' ? [geometry.coordinates] : geometry?.type === 'MultiPolygon' ? geometry.coordinates : [];
  let area = 0;
  let vertices = 0;
  for (const polygon of polygons || []) {
    if (!Array.isArray(polygon) || !polygon.length) continue;
    area += Math.max(Math.abs(ringArea(polygon[0])) - polygon.slice(1).reduce((sum, ring) => sum + Math.abs(ringArea(ring)), 0), 0);
    for (const ring of polygon) {
      if (!Array.isArray(ring)) continue;
      const closed = ring.length > 1 && ring[0]?.[0] === ring[ring.length - 1]?.[0] && ring[0]?.[1] === ring[ring.length - 1]?.[1];
      vertices += ring.length - (closed ? 1 : 0);
    }
  }
  return { id: feature.id, label: feature.properties?.feature_id || String(feature.id), classCode: feature.properties?.class_code, area, vertices };
}

export function selectionClass(codes, defaultCode) {
  return codes.length === 0 ? defaultCode : codes.length === 1 ? codes[0] : null;
}

/**
 * 几何指纹：每次状态同步都要判断「哪些图斑的面积/顶点数变了」，这里只对坐标做数字滚动哈希，
 * 不把整份坐标字符串化（最大的真实成果 274 面、2 万顶点：约 0.2 ms，JSON.stringify 约 3.5 ms，
 * 而顶点拖动时每秒同步几十次）。坐标量化到 1e-7 度（约 1 厘米）：更小的位移不改变面积显示。
 * 只用于缓存判定，不参与任何几何结论。
 */
export function geometryStamp(geometry) {
  let hash = 0x811c9dc5;
  const mix = (value) => { hash = Math.imul(hash ^ (value | 0), 16777619); };
  const polygons = geometry?.type === 'Polygon' ? [geometry.coordinates]
    : geometry?.type === 'MultiPolygon' ? geometry.coordinates : [];
  mix(polygons.length);
  for (const polygon of polygons) {
    mix(polygon.length);
    for (const ring of polygon) {
      mix(ring.length);
      for (const point of ring) {
        mix(Math.round(point[0] * 1e7));
        mix(Math.round(point[1] * 1e7));
      }
    }
  }
  return `${geometry?.type}:${hash >>> 0}`;
}

export function survivingSelection(before, after) {
  const byId = new Map(after.map((feature) => [feature.id, feature]));
  return before.filter((feature) => {
    const current = byId.get(feature.id);
    return current && current.properties?.feature_id === feature.properties?.feature_id;
  }).map((feature) => feature.id);
}

export function filterFeatureRows(rows, search, classCode) {
  const query = String(search || '').trim().toLowerCase();
  return rows.filter((row) => (!query || String(row.label).toLowerCase().includes(query) || String(row.id).toLowerCase().includes(query))
    && (classCode === '' || String(row.classCode) === String(classCode)));
}

export function shortcutAction(event, { editing = false, dialog = false, sketching = false } = {}) {
  if (editing || dialog || !(event.ctrlKey || event.metaKey) || event.altKey) return null;
  const key = String(event.key || '').toLowerCase();
  if (key === 's' && !event.shiftKey && !sketching) return 'save';
  if (key === 'z' && !event.shiftKey) return 'undo';
  if (key === 'y' || (key === 'z' && event.shiftKey)) return sketching ? null : 'redo';
  return null;
}
