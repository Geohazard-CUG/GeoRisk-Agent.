from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from scipy.ndimage import distance_transform_edt


DISPLAY_NODATA = 255

_PROJ_DATA = Path(rasterio.__file__).resolve().parent / "proj_data"
if (_PROJ_DATA / "proj.db").is_file():
    os.environ["PROJ_LIB"] = str(_PROJ_DATA)
    os.environ["PROJ_DATA"] = str(_PROJ_DATA)


def _validity(values: np.ma.MaskedArray) -> np.ndarray:
    valid = ~np.ma.getmaskarray(values)
    if values.dtype.kind in "fc":
        valid &= np.isfinite(values.filled(np.nan))
    return valid


def _same_grid(left, right) -> bool:
    same_crs = left.crs == right.crs
    if not same_crs and left.crs and right.crs:
        # Some legacy products store the same projected grid as LOCAL_CS,
        # which rasterio cannot map to an EPSG authority. The exact affine
        # grid and bounds still provide a safe fallback for display work.
        legacy_local_grid = not left.crs.to_dict() or not right.crs.to_dict()
        same_crs = legacy_local_grid and left.bounds == right.bounds
    return (
        same_crs
        and left.width == right.width
        and left.height == right.height
        and left.transform == right.transform
    )


def complete_class_raster_for_display(
    classification_raster: str | Path,
    display_domain_raster: str | Path,
    output_raster: str | Path,
    metadata_path: str | Path | None = None,
) -> dict[str, Any]:
    """Fill cartographic NoData with the nearest valid class.

    The completed raster is intended for display. It does not alter the
    source classification statistics. Missing cells are filled only inside
    the valid domain of the supplied reference raster.
    """

    classification_raster = Path(classification_raster)
    display_domain_raster = Path(display_domain_raster)
    output_raster = Path(output_raster)

    with rasterio.open(classification_raster) as classes, rasterio.open(
        display_domain_raster
    ) as domain:
        if not _same_grid(classes, domain):
            raise ValueError(
                "分类栅格与评价范围栅格的 CRS、尺寸或仿射变换不一致"
            )

        class_values = classes.read(1, masked=True)
        domain_values = domain.read(1, masked=True)
        valid_classes = _validity(class_values) & (
            class_values.filled(DISPLAY_NODATA) >= 1
        ) & (class_values.filled(DISPLAY_NODATA) <= 5)
        display_domain = _validity(domain_values)
        if not valid_classes.any():
            raise ValueError("分类栅格中没有 1 至 5 级有效类别")

        fill_mask = display_domain & ~valid_classes
        nearest_indices = distance_transform_edt(
            ~valid_classes,
            return_distances=False,
            return_indices=True,
        )
        nearest_classes = np.asarray(
            class_values.filled(DISPLAY_NODATA)
        )[tuple(nearest_indices)].astype(np.uint8)
        completed = np.full(class_values.shape, DISPLAY_NODATA, np.uint8)
        completed[display_domain] = nearest_classes[display_domain]

        output_raster.parent.mkdir(parents=True, exist_ok=True)
        profile = classes.profile.copy()
        profile.update(
            driver="GTiff",
            count=1,
            dtype="uint8",
            crs=domain.crs,
            nodata=DISPLAY_NODATA,
            compress="deflate",
            tiled=True,
            blockxsize=256,
            blockysize=256,
            BIGTIFF="IF_SAFER",
        )
        with rasterio.open(output_raster, "w", **profile) as target:
            target.write(completed, 1)
            target.set_band_description(
                1,
                "landslide susceptibility display classes",
            )
            target.write_colormap(
                1,
                {
                    1: (26, 152, 80, 255),
                    2: (145, 207, 96, 255),
                    3: (255, 255, 191, 255),
                    4: (252, 141, 89, 255),
                    5: (215, 48, 39, 255),
                },
            )
            target.update_tags(
                gap_fill="nearest_valid_class",
                source_class_raster=str(classification_raster.resolve()),
                source_domain_raster=str(display_domain_raster.resolve()),
                gap_fill_pixels=str(int(fill_mask.sum())),
                note=(
                    "Display-only fill inside the reference evaluation "
                    "domain; source statistics remain unchanged."
                ),
            )

    source_counts = {
        str(class_id): int(
            np.count_nonzero(valid_classes & (class_values.filled(0) == class_id))
        )
        for class_id in range(1, 6)
    }
    display_values = completed[display_domain]
    display_counts = {
        str(class_id): int(np.count_nonzero(display_values == class_id))
        for class_id in range(1, 6)
    }
    result = {
        "status": "success",
        "classification_raster": str(classification_raster.resolve()),
        "display_domain_raster": str(display_domain_raster.resolve()),
        "output_raster": str(output_raster.resolve()),
        "source_valid_pixels": int(valid_classes.sum()),
        "display_domain_pixels": int(display_domain.sum()),
        "filled_pixels": int(fill_mask.sum()),
        "source_class_counts": source_counts,
        "display_class_counts": display_counts,
    }
    if metadata_path is not None:
        metadata_path = Path(metadata_path)
        metadata_path.parent.mkdir(parents=True, exist_ok=True)
        metadata_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return result


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Fill display-only gaps in a categorical raster."
    )
    parser.add_argument("classification_raster")
    parser.add_argument("display_domain_raster")
    parser.add_argument("output_raster")
    parser.add_argument("--metadata")
    arguments = parser.parse_args(argv)
    result = complete_class_raster_for_display(
        arguments.classification_raster,
        arguments.display_domain_raster,
        arguments.output_raster,
        arguments.metadata,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
