import tempfile
import unittest
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin

from landslide_ai_agent.raster_display import (
    DISPLAY_NODATA,
    complete_class_raster_for_display,
)


class RasterDisplayTests(unittest.TestCase):
    def test_fills_only_inside_reference_domain(self):
        profile = {
            "driver": "GTiff",
            "width": 7,
            "height": 5,
            "count": 1,
            "dtype": "uint8",
            "crs": "EPSG:4547",
            "transform": from_origin(100, 200, 30, 30),
        }
        classes = np.asarray(
            [
                [255, 255, 255, 255, 255, 255, 255],
                [255, 2, 2, 255, 4, 4, 255],
                [255, 2, 255, 255, 255, 4, 255],
                [255, 1, 1, 255, 5, 5, 255],
                [255, 255, 255, 255, 255, 255, 255],
            ],
            dtype=np.uint8,
        )
        domain = np.zeros((5, 7), dtype=np.uint8)
        domain[1:4, 1:6] = 1

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            class_path = root / "classes.tif"
            domain_path = root / "domain.tif"
            output_path = root / "display.tif"
            metadata_path = root / "display.json"
            with rasterio.open(
                class_path,
                "w",
                **profile,
                nodata=DISPLAY_NODATA,
            ) as target:
                target.write(classes, 1)
            with rasterio.open(
                domain_path,
                "w",
                **profile,
                nodata=0,
            ) as target:
                target.write(domain, 1)

            result = complete_class_raster_for_display(
                class_path,
                domain_path,
                output_path,
                metadata_path,
            )

            self.assertEqual(result["filled_pixels"], 5)
            self.assertTrue(metadata_path.is_file())
            with rasterio.open(output_path) as source:
                display = source.read(1)
            self.assertTrue(np.all(display[1:4, 1:6] >= 1))
            self.assertTrue(np.all(display[1:4, 1:6] <= 5))
            self.assertTrue(np.all(display[0] == DISPLAY_NODATA))
            self.assertTrue(np.all(display[:, 0] == DISPLAY_NODATA))
            self.assertTrue(np.all(display[:, -1] == DISPLAY_NODATA))


if __name__ == "__main__":
    unittest.main()
