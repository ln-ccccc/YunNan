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
# 这三种状态表示一对图斑的重叠关系是新出现的或变大的，保存前要用户确认
ATTENTION_STATUSES = ('new', 'increased', 'changed')
# 判定「落在已有重叠范围之内」的容差（平方米）。拆分、合并之后同一块历史重叠由 GEOS 重新求交，
# 边界坐标的浮点误差会留下远小于 1 平方毫米的碎屑。容差只用于这个判定：
# 任何正面积重叠都会检出并列出，面积照实返回，不被它过滤。
HISTORICAL_OVERLAP_TOLERANCE_M2 = 1e-6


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


def _incomplete(errors):
    """检查没完成时的固定形状：各段都是显式的空值，调用方不得当作「没有异常」。"""
    return {'complete':False, 'errors':errors, 'overlaps':[], 'coverage':None, 'overlap_change':None}


def compare_feature_collections(base, candidate, roi_geometry=None, *, max_pair_checks=MAX_PAIR_CHECKS):
    """输出逐位置重叠变化和相对基准的覆盖变化；计算失败不伪装为无异常。

    重叠行按稳定编号配对，所以拆分、合并、重画后重新领号的历史重叠会以 `new` 出现；
    行上的 `fresh_area_m2` / `inside_historical_overlap` 与顶层的 `overlap_change` 不看编号只看土地，
    用来区分「编号关系变了」和「真的多出了一块被重叠的地」。
    """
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
        return _incomplete(errors)
    try:
        budget = [max_pair_checks]
        old_pairs, new_pairs = _overlaps(old, budget), _overlaps(new, budget)
    except _TooComplex as exc:
        return _incomplete([{'code':'TOPOLOGY_TOO_COMPLEX', 'reason':str(exc)}])
    rows = []
    old_indexes = {entry['id']:entry['index'] for entry in old}
    new_indexes = {entry['id']:entry['index'] for entry in new}
    empty = GeometryCollection()
    # 不看编号、只看土地：基准 / 候选里所有两两重叠各自并成一片。编号变化（拆分、合并、重画后
    # 重新领号）不会改变它，真正多出来或少掉的重叠范围才会体现在它的差里
    old_region = unary_union([pair['geometry'] for pair in old_pairs.values()]) if old_pairs else empty
    new_region = unary_union([pair['geometry'] for pair in new_pairs.values()]) if new_pairs else empty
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
        # 本对新增的重叠里，落在基准任何一对重叠范围之外的部分：大于零才是原来没被重叠过的土地
        fresh = added.difference(old_region) if has_added else empty
        fresh_area = _area(fresh)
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
            'fresh_area_m2':fresh_area,
            # 新出现或变大的重叠全部落在基准已有的重叠范围之内：编号关系变了，但不是新的重叠面积
            'inside_historical_overlap':status in ATTENTION_STATUSES and fresh_area <= HISTORICAL_OVERLAP_TOLERANCE_M2,
            'bounds':_spatial_bounds(after if not after.is_empty else before),
            'added_bounds':_spatial_bounds(added), 'removed_bounds':_spatial_bounds(removed),
            'fresh_bounds':_spatial_bounds(fresh),
        })
    old_union = unary_union([item['geometry'] for item in old]) if old else empty
    new_union = unary_union([item['geometry'] for item in new]) if new else empty
    lost, gained = old_union.difference(new_union), new_union.difference(old_union)
    overlap_lost, overlap_gained = old_region.difference(new_region), new_region.difference(old_region)
    return {
        'complete':True, 'errors':[], 'overlaps':rows,
        'overlap_change':{'gained_area_m2':_area(overlap_gained), 'lost_area_m2':_area(overlap_lost),
                          'gained_bounds':_spatial_bounds(overlap_gained), 'lost_bounds':_spatial_bounds(overlap_lost)},
        'coverage':{'lost_area_m2':_area(lost), 'gained_area_m2':_area(gained),
                    'lost_bounds':_spatial_bounds(lost), 'gained_bounds':_spatial_bounds(gained),
                    'lost_feature_ids':_affected_features(old, lost),
                    'gained_feature_ids':_affected_features(new, gained)},
    }
