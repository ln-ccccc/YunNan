"""只读比较两个分类成果快照；不将坐标序列化顺序视为几何变化。"""
from applications.project_hub._geometry import geometry_area_m2
from applications.project_hub.geometry_engine import GeometryProblem, parse_geometry


class RevisionDiffError(ValueError):
    pass


def _index_snapshot(collection, side):
    if not isinstance(collection, dict) or collection.get('type') != 'FeatureCollection' or not isinstance(collection.get('features'), list):
        raise RevisionDiffError(f'{side} 版本不是有效的 FeatureCollection')
    indexed = {}
    for index, feature in enumerate(collection['features']):
        if not isinstance(feature, dict) or feature.get('type') != 'Feature' or not isinstance(feature.get('properties'), dict):
            raise RevisionDiffError(f'{side} 版本第 {index + 1} 个图斑结构无效')
        properties = feature['properties']
        feature_id, class_code = properties.get('feature_id'), properties.get('class_code')
        if not isinstance(feature_id, str) or not feature_id or feature_id in indexed:
            raise RevisionDiffError(f'{side} 版本第 {index + 1} 个图斑编号缺失或重复')
        if isinstance(class_code, bool) or not isinstance(class_code, int) or class_code not in range(6):
            raise RevisionDiffError(f'{side} 版本第 {index + 1} 个图斑地类无效')
        try:
            parsed, _ = parse_geometry(feature.get('geometry'))
        except GeometryProblem as error:
            raise RevisionDiffError(f'{side} 版本第 {index + 1} 个图斑几何无效：{error.reason}') from error
        except OverflowError as error:
            raise RevisionDiffError(f'{side} 版本第 {index + 1} 个图斑坐标数值超出范围') from error
        indexed[feature_id] = {'index':index, 'class_code':class_code, 'geometry':parsed, 'raw':feature['geometry']}
    return indexed


def compare_snapshots(before, after):
    old, new = _index_snapshot(before, '原'), _index_snapshot(after, '目标')
    changes = []
    counts = {'added':0,'removed':0,'class_changed':0,'geometry_changed':0}
    for feature_id in sorted(old.keys() | new.keys()):
        left, right = old.get(feature_id), new.get(feature_id)
        added, removed = left is None, right is None
        class_changed = bool(left and right and left['class_code'] != right['class_code'])
        geometry_changed = bool(left and right and not left['geometry'].equals(right['geometry']))
        if not (added or removed or class_changed or geometry_changed):
            continue
        flags = {'added':added,'removed':removed,'class_changed':class_changed,'geometry_changed':geometry_changed}
        for name, value in flags.items():
            counts[name] += int(value)
        before_area = geometry_area_m2(left['raw']) if left else 0.0
        after_area = geometry_area_m2(right['raw']) if right else 0.0
        changes.append({
            'feature_id':feature_id, **flags,
            'before_index':left['index'] if left else None, 'after_index':right['index'] if right else None,
            'before_class_code':left['class_code'] if left else None, 'after_class_code':right['class_code'] if right else None,
            'before_area_m2':before_area, 'after_area_m2':after_area, 'area_delta_m2':after_area-before_area,
            'before_bounds':list(left['geometry'].bounds) if left else None, 'after_bounds':list(right['geometry'].bounds) if right else None,
        })
    return {'counts':counts, 'changes':changes}
