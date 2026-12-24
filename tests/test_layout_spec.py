import unittest

from qgis_plugin.landslide_ai_qgis.layout_spec import (
    LayoutDesignSpec,
    page_dimensions,
)
from qgis_plugin.landslide_ai_qgis.backend import TIANDITU_LAYERS


class LayoutSpecTests(unittest.TestCase):
    def test_a4_page_dimensions_follow_orientation(self):
        self.assertEqual(
            page_dimensions("A4", "landscape"),
            (297.0, 210.0),
        )
        self.assertEqual(
            page_dimensions("A4", "portrait"),
            (210.0, 297.0),
        )
        self.assertEqual(
            page_dimensions(
                "A4",
                "auto",
                map_width=120,
                map_height=80,
            ),
            (297.0, 210.0),
        )

    def test_default_layout_spec_is_valid(self):
        LayoutDesignSpec().validate()

    def test_layout_rejects_element_outside_page(self):
        spec = LayoutDesignSpec()
        spec.legend_box.x = 290
        with self.assertRaises(ValueError):
            spec.validate()

    def test_layout_rejects_grid_without_positive_interval(self):
        spec = LayoutDesignSpec()
        spec.grid_interval_x = 0
        with self.assertRaises(ValueError):
            spec.validate()

    def test_tianditu_modes_match_viewer_values(self):
        self.assertEqual(TIANDITU_LAYERS["vec"], ("vec", "cva"))
        self.assertEqual(TIANDITU_LAYERS["img"], ("img", "cia"))


if __name__ == "__main__":
    unittest.main()
