export function prepareSplitCandidate(collection, targetId, geometries, createId) {
  const features = collection?.features;
  if (collection?.type !== 'FeatureCollection' || !Array.isArray(features)) throw new Error('画布数据无效');
  const index = features.findIndex((feature) => feature.id === targetId);
  if (index < 0) throw new Error('原图斑已不存在');
  if (!Array.isArray(geometries) || geometries.length < 2 || geometries.some((g) => g?.type !== 'Polygon' || !Array.isArray(g.coordinates))) {
    throw new Error('拆分结果不完整');
  }
  const classCode = features[index].properties?.class_code;
  if (!Number.isInteger(classCode)) throw new Error('原图斑地类无效');
  const ids = new Set(features.map((feature) => feature.properties?.feature_id).filter(Boolean));
  const parts = geometries.map((geometry) => {
    const id = createId();
    if (typeof id !== 'string' || !id.startsWith('client-') || ids.has(id)) throw new Error('无法生成唯一图斑编号');
    ids.add(id);
    return {type:'Feature',properties:{feature_id:id,class_code:classCode},geometry:JSON.parse(JSON.stringify(geometry))};
  });
  const candidate = features.slice();
  candidate.splice(index,1,...parts);
  return {parts,collection:{type:'FeatureCollection',features:candidate}};
}

export function prepareRedrawCandidate(collection, targetId, geometry) {
  const features = collection?.features;
  if (collection?.type !== 'FeatureCollection' || !Array.isArray(features)) throw new Error('画布数据无效');
  const index = features.findIndex((feature) => feature.id === targetId);
  if (index < 0) throw new Error('原图斑已不存在');
  if (geometry?.type !== 'Polygon' || !Array.isArray(geometry.coordinates)) throw new Error('重画结果不是有效面');
  const feature = {...features[index],geometry:JSON.parse(JSON.stringify(geometry))};
  const candidate = features.slice();
  candidate[index] = feature;
  return {feature,collection:{type:'FeatureCollection',features:candidate}};
}

export function redrawGeometry(original, points) {
  if (original?.type !== 'Polygon' || !Array.isArray(original.coordinates)) throw new Error('重画暂只支持单个 Polygon');
  if (!Array.isArray(points) || points.length < 3) throw new Error('新边界至少需要三个点');
  const holes = JSON.parse(JSON.stringify(original.coordinates.slice(1)));
  return {type:'Polygon',coordinates:[[...points,points[0]],...holes]};
}
