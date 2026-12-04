# -*- coding: utf-8 -*-
"""基准成果与候选成果之间的只读几何差异；不修改任何输入。"""
from numbers import Integral

from shapely.geometry import GeometryCollection, mapping
from shapely.ops import unary_union
from shapely.strtree import STRtree

from applications.project_hub._geometry import geometry_area_m2
from applications.project_hub.geometry_engine import GeometryProblem, RoiContext, parse_geometry

MAX_PAIR_CHECKS = 20000
MAX_OVERLAP_PAIRS = 2000


class _TooComplex(Exception):
    pass


def _area(geometry):
    if geometry.is_empty:
        return 0.0
    if geometry.geom_type in ('Polygon', 'MultiPolygon'):
        return geometry_area_m2(mapping(geometry))
    return sum(_area(part) for part in getattr(geometry, 'geoms', ()))


def _spatial_bounds(geometry):
    return list(geometry.bounds) if geometry is not None and not geometry.is_empty else None


def _polygon_parts(geometry):
    if geometry.geom_type == 'Polygon':
        yield geometry
    else:
        for part in getattr(geometry, 'geoms', ()):
            yield from _polygon_parts(part)


def _affected_features(entries, changed):
    if not entries or changed.is_empty or changed.area <= 0:
        return []
    geometries = [item['geometry'] for item in entries]
    tree = STRtree(geometries)
    indexes = {id(geom): index for index, geom in enumerate(geometries)}
    affected = set()
    for part in _polygon_parts(changed):
        for hit in tree.query(part):
            index = int(hit) if isinstance(hit, Integral) else indexes[id(hit)]
            item = entries[index]
            if item['id'] not in affected and item['geometry'].intersection(part).area > 0:
                affected.add(item['id'])
    return sorted(affected)


def _entries(collection, source, roi=None, reserved_ids=None):
    if not isinstance(collection, dict) or collection.get('type') != 'FeatureCollection' or not isinstance(collection.get('features'), list):
        raise ValueError(f'{source} 必须是 FeatureCollection')
    entries, errors, seen = [], [], set()
    for index, feature in enumerate(collection['features']):
        if not isinstance(feature, dict) or feature.get('type') != 'Feature':
            errors.append({'source':source, 'feature_index':index, 'code':'INVALID_GEOMETRY', 'reason':'必须是 Feature'})
            continue
        props = feature.get('properties')
        if not isinstance(props, dict):
            errors.append({'source':source, 'feature_index':index, 'code':'INVALID_PROPERTIES', 'reason':'图斑属性必须为对象'})
            continue
        fid = props.get('feature_id')
        if not fid and source == 'base':
            errors.append({'source':source, 'feature_index':index, 'code':'BASE_MISSING_ID', 'reason':'基准图斑缺少稳定编号，不能判断重叠变化'})
            continue
        if fid is None and source == 'candidate':
            fid = f'candidate-index-{index}'
            while fid in reserved_ids:
                fid += '-new'
            reserved_ids.add(fid)
        if not isinstance(fid, str) or not fid or fid in seen:
            errors.append({'source':source, 'feature_index':index, 'feature_id':fid, 'code':'INVALID_ID', 'reason':'图斑编号必须唯一'})
            continue
        seen.add(fid)
        try:
            geometry, _count = parse_geometry(feature.get('geometry'))
        except GeometryProblem as exc:
            errors.append({'source':source, 'feature_index':index, 'feature_id':fid, 'code':'INVALID_GEOMETRY', 'reason':exc.reason})
            continue
        if roi is not None and not roi.covers(geometry):
            errors.append({'source':source, 'feature_index':index, 'feature_id':fid, 'code':'OUTSIDE_ROI', 'reason':'图斑超出成果范围'})
        entries.append({'id':fid, 'index':index, 'class_code':props.get('class_code'), 'geometry':geometry})
    return entries, errors


def _overlaps(entries, budget):
    if not entries:
        return {}
    geometries = [entry['geometry'] for entry in entries]
    tree = STRtree(geometries)
    indexes = {id(geom): index for index, geom in enumerate(geometries)}
    result = {}
    for i, first in enumerate(entries):
        for hit in tree.query(first['geometry']):
            j = int(hit) if isinstance(hit, Integral) else indexes[id(hit)]
            if j <= i:
                continue
            budget[0] -= 1
            if budget[0] < 0:
                raise _TooComplex('候选图斑对过多，无法在安全预算内完成检查')
            second = entries[j]
            overlap = first['geometry'].intersection(second['geometry'])
            # 点接触、共边均为零面积；不设置面积阈值去屏蔽小重叠。
            if overlap.is_empty or overlap.area <= 0:
                continue
            key = tuple(sorted((first['id'], second['id'])))
            result[key] = {'geometry':overlap, 'entries':(first, second)}
            if len(result) > MAX_OVERLAP_PAIRS:
                raise _TooComplex('重叠图斑对过多，无法在安全预算内完成检查')
    return result


def compare_feature_collections(base, candidate, roi_geometry=None, *, max_pair_checks=MAX_PAIR_CHECKS):
    """输出逐位置重叠变化和相对基准的覆盖变化；计算失败不伪装为无异常。"""
    roi = RoiContext(parse_geometry(roi_geometry)[0]) if roi_geometry is not None else None
    reserved_ids = set()
    for collection in (base, candidate):
        for feature in collection.get('features', []) if isinstance(collection, dict) and isinstance(collection.get('features'), list) else []:
            props = feature.get('properties') if isinstance(feature, dict) else None
            if isinstance(props, dict) and isinstance(props.get('feature_id'), str):
                reserved_ids.add(props['feature_id'])
    old, old_errors = _entries(base, 'base', None)
    new, new_errors = _entries(candidate, 'candidate', roi, reserved_ids)
    errors = old_errors + new_errors
    if errors:
        return {'complete':False, 'errors':errors, 'overlaps':[], 'coverage':None}
    try:
        budget = [max_pair_checks]
        old_pairs, new_pairs = _overlaps(old, budget), _overlaps(new, budget)
    except _TooComplex as exc:
        return {'complete':False, 'errors':[{'code':'TOPOLOGY_TOO_COMPLEX', 'reason':str(exc)}], 'overlaps':[], 'coverage':None}
    rows = []
    old_indexes = {entry['id']:entry['index'] for entry in old}
    new_indexes = {entry['id']:entry['index'] for entry in new}
    empty = GeometryCollection()
    for key in sorted(set(old_pairs) | set(new_pairs)):
        before = old_pairs.get(key, {}).get('geometry', empty)
        after = new_pairs.get(key, {}).get('geometry', empty)
        added, removed = after.difference(before), before.difference(after)
        has_added, has_removed = not added.is_empty and added.area > 0, not removed.is_empty and removed.area > 0
        if before.is_empty:
            status = 'new'
        elif after.is_empty:
            status = 'removed'
        elif has_added and has_removed:
            status = 'changed'
        elif has_added:
            status = 'increased'
        elif has_removed:
            status = 'reduced'
        else:
            status = 'unchanged'
        pair = (new_pairs.get(key) or old_pairs[key])['entries']
        info = {item['id']:item for item in pair}
        rows.append({
            'feature_ids':list(key),
            'new_feature_ids':[x for x in key if x not in old_indexes],
            'base_feature_indices':[old_indexes.get(x) for x in key],
            'candidate_feature_indices':[new_indexes.get(x) for x in key],
            'class_codes':[info[x]['class_code'] for x in key],
            'relation':'same_class' if info[key[0]]['class_code'] == info[key[1]]['class_code'] else 'different_class',
            'status':status, 'area_m2':_area(after), 'previous_area_m2':_area(before),
            'added_area_m2':_area(added), 'removed_area_m2':_area(removed),
            'bounds':_spatial_bounds(after if not after.is_empty else before),
            'added_bounds':_spatial_bounds(added), 'removed_bounds':_spatial_bounds(removed),
        })
    old_union = unary_union([item['geometry'] for item in old]) if old else empty
    new_union = unary_union([item['geometry'] for item in new]) if new else empty
    lost, gained = old_union.difference(new_union), new_union.difference(old_union)
    return {
        'complete':True, 'errors':[], 'overlaps':rows,
        'coverage':{'lost_area_m2':_area(lost), 'gained_area_m2':_area(gained),
                    'lost_bounds':_spatial_bounds(lost), 'gained_bounds':_spatial_bounds(gained),
                    'lost_feature_ids':_affected_features(old, lost),
                    'gained_feature_ids':_affected_features(new, gained)},
    }
