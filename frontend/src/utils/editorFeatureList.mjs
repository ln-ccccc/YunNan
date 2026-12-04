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
