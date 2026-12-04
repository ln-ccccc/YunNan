import unittest

from shapely.geometry import shape
from shapely.ops import unary_union

from applications.project_hub import geometry_engine as engine


def polygon(rings):
    return {'type': 'Polygon', 'coordinates': rings}


def line(points):
    return {'type': 'LineString', 'coordinates': points}


OUTER = [[100,25],[100.01,25],[100.01,25.01],[100,25.01],[100,25]]
HOLE = [[100.004,25.004],[100.006,25.004],[100.006,25.006],[100.004,25.006],[100.004,25.004]]
FACE = polygon([OUTER])
ROI = engine.RoiContext(shape(polygon([[[99,24],[101,24],[101,26],[99,26],[99,24]]])))


class TestGeometrySplit(unittest.TestCase):
    def test_straight_cut_is_conservative(self):
        parts = engine.split_polygon(ROI, FACE, line([[99.99,25.005],[100.02,25.005]]))
        self.assertEqual(len(parts), 2)
        self.assertTrue(unary_union(parts).equals(shape(FACE)))
        self.assertAlmostEqual(sum(p.area for p in parts), shape(FACE).area, places=14)

    def test_hole_crossing_preserves_hole_exclusion(self):
        source = polygon([OUTER, HOLE])
        parts = engine.split_polygon(ROI, source, line([[99.99,25.005],[100.02,25.005]]))
        self.assertEqual(len(parts), 2)
        self.assertTrue(unary_union(parts).equals(shape(source)))
        self.assertAlmostEqual(sum(p.area for p in parts), shape(source).area, places=14)

    def test_hole_not_crossed_remains_hole(self):
        source = polygon([OUTER, HOLE])
        parts = engine.split_polygon(ROI, source, line([[99.99,25.002],[100.02,25.002]]))
        self.assertEqual(sum(len(p.interiors) for p in parts), 1)
        self.assertTrue(unary_union(parts).equals(shape(source)))

    def test_touch_and_non_crossing_are_unchanged(self):
        for cut in (line([[99,24],[99.5,24.5]]), line([[99.99,24.99],[100,25]]), line([[100.002,25.002],[100.008,25.008]])):
            self.assertEqual(engine.split_polygon(ROI, FACE, cut), [])

    def test_multiple_crossings_keep_all_fragments(self):
        cut = line([[99.99,25.002],[100.02,25.002],[100.02,25.008],[99.99,25.008]])
        parts = engine.split_polygon(ROI, FACE, cut)
        self.assertEqual(len(parts), 3)
        self.assertTrue(unary_union(parts).equals(shape(FACE)))

    def test_invalid_line_and_multipolygon_rejected(self):
        bad = [line([[100,25],[100,25]]), line([[100,25],[100.01,25.01],[100,25.01],[100.01,25]]), {'type':'Point','coordinates':[100,25]}, line([[100,25,1],[100.01,25,1]])]
        for cut in bad:
            with self.assertRaises(engine.GeometryProblem):
                engine.split_polygon(ROI, FACE, cut)
        with self.assertRaises(engine.GeometryProblem):
            engine.split_polygon(ROI, {'type':'MultiPolygon','coordinates':[[OUTER]]}, line([[99.99,25.005],[100.02,25.005]]))

    def test_boundary_overlap_rejected(self):
        with self.assertRaises(engine.GeometryProblem):
            engine.split_polygon(ROI, FACE, line([[99.99,25],[100.02,25]]))


if __name__ == '__main__':
    unittest.main()
