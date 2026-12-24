from pathlib import Path

import numpy as np
import rasterio


ROOT = Path(__file__).resolve().parents[1]
V2 = (
    ROOT
    / "output"
    / "susceptibility_v2_logistic_regression"
    / "prediction"
    / "susceptibility_class.tif"
)
V3 = (
    ROOT
    / "output"
    / "susceptibility_v3_quantile"
    / "prediction"
    / "susceptibility_class.tif"
)
DATA = (
    ROOT
    / "data"
    / "processed_30m_epsg4547"
    / "standard"
    / "formal"
)
FILES = (
    "elevation.tif",
    "plan_curvature.tif",
    "profile_curvature.tif",
    "topographic_relief.tif",
    "twi.tif",
    "rainfall.tif",
    "ndvi.tif",
    "land_use.tif",
    "lithology.tif",
    "dist_to_fault.tif",
    "dist_to_river.tif",
    "aspect.tif",
)


def valid_mask(path):
    with rasterio.open(path) as source:
        values = source.read(1, masked=True)
    return ~np.ma.getmaskarray(values)


v2 = valid_mask(V2)
v3 = valid_mask(V3)
new = v3 & ~v2
lost = v2 & ~v3
print("v2", int(v2.sum()))
print("v3", int(v3.sum()))
print("new", int(new.sum()))
print("lost", int(lost.sum()))

coverage = np.ones(v2.shape, dtype=bool)
for filename in FILES:
    with rasterio.open(DATA / filename) as source:
        values = source.read(1, masked=True)
    valid = ~np.ma.getmaskarray(values)
    coverage &= valid
    print(
        filename,
        "new_invalid",
        int((new & ~valid).sum()),
        "new_invalid_fraction",
        float((new & ~valid).sum() / max(1, new.sum())),
    )

print("new_outside_all_factor_mask", int((new & ~coverage).sum()))
print("new_inside_all_factor_mask", int((new & coverage).sum()))
