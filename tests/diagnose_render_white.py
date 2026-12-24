from pathlib import Path

import numpy as np
from PIL import Image
import rasterio


ROOT = Path(__file__).resolve().parents[1]
prob_image = np.array(
    Image.open(ROOT / "output" / "ui" / "continuous_no_river.png").convert(
        "RGB"
    )
)
class_image = np.array(
    Image.open(ROOT / "output" / "ui" / "class_no_river.png").convert("RGB")
)
probability_white = np.all(prob_image > 250, axis=2)
class_white = np.all(class_image > 250, axis=2)
extra_white = probability_white & ~class_white
rows_image, cols_image = np.where(extra_white)

with rasterio.open(
    ROOT
    / "output"
    / "susceptibility_v3"
    / "prediction"
    / "susceptibility_probability.tif"
) as source:
    values = source.read(1)
    rows = np.minimum(
        source.height - 1,
        rows_image * source.height // prob_image.shape[0],
    )
    cols = np.minimum(
        source.width - 1,
        cols_image * source.width // prob_image.shape[1],
    )

sample = values[rows, cols]
print("extra", sample.size)
print("min", sample.min())
print("max", sample.max())
print("zeros", int((sample == 0).sum()))
print("nodata", int((sample == -9999).sum()))
print("quantiles", np.quantile(sample, [0, 0.01, 0.1, 0.5, 0.9, 0.99, 1]))
