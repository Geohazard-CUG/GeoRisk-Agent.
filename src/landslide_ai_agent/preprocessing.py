from __future__ import annotations

import csv
import json
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .preprocessing_catalog import (
    CORE_ROLES,
    STANDARD_CATEGORICAL_ROLES,
    STANDARD_ROLE_FILES,
    STANDARD_ROLE_LABELS,
    STANDARD_ROLE_TYPES,
    rasterize_label_shapefile,
    scan_data_folder,
)


PREPROCESSING_SCHEMA_VERSION = "standardized_dataset_v2"
ROLE_FILES = STANDARD_ROLE_FILES
ROLE_LABELS = STANDARD_ROLE_LABELS
CATEGORICAL_ROLES = set(STANDARD_CATEGORICAL_ROLES)
REQUIRED_ROLES = set(CORE_ROLES)
FLOAT_NODATA = -9999.0
CATEGORICAL_NODATA = 255
CUSTOM_ROLE_TYPES = frozenset({"continuous", "categorical"})


def _configure_rasterio_proj() -> None:
    import os
    import rasterio

    proj_data = Path(rasterio.__file__).resolve().parent / "proj_data"
    if (proj_data / "proj.db").exists():
        os.environ["PROJ_LIB"] = str(proj_data)
        os.environ["PROJ_DATA"] = str(proj_data)


def _resolve_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
    return path


def _dataset_id(output_dir: Path) -> str:
    if output_dir.name == "formal" and output_dir.parent.name == "standard":
        return output_dir.parents[1].name
    return output_dir.name


def _role_type(
    role: str,
    role_types: dict[str, str] | None = None,
) -> str:
    if role_types and role in role_types:
        return role_types[role]
    return STANDARD_ROLE_TYPES.get(
        role,
        "categorical" if role in CATEGORICAL_ROLES else "continuous",
    )


def _role_output_dtype(
    role: str,
    role_types: dict[str, str] | None = None,
) -> str:
    return (
        "uint8"
        if _role_type(role, role_types) in {"label", "categorical"}
        else "float32"
    )


def _role_nodata(
    role: str,
    role_types: dict[str, str] | None = None,
) -> float:
    return (
        float(CATEGORICAL_NODATA)
        if _role_type(role, role_types) in {"label", "categorical"}
        else FLOAT_NODATA
    )


def _role_resampling(
    role: str,
    role_types: dict[str, str] | None = None,
) -> str:
    if role == "aspect":
        return "circular_sin_cos_bilinear"
    if _role_type(role, role_types) in {"label", "categorical"}:
        return "nearest"
    return "bilinear"


def _profile_for(
    reference: dict,
    role: str,
    source_name: str,
    role_types: dict[str, str] | None = None,
) -> dict:
    return {
        "driver": "GTiff",
        "width": reference["width"],
        "height": reference["height"],
        "count": 1,
        "dtype": _role_output_dtype(role, role_types),
        "crs": reference["crs"],
        "transform": reference["transform"],
        "nodata": _role_nodata(role, role_types),
        "compress": "LZW",
        "BIGTIFF": "IF_SAFER",
        "_tags": {
            "source_file": str(source_name),
            "semantic_role": role,
            "preprocessing_schema": PREPROCESSING_SCHEMA_VERSION,
            "resampling": _role_resampling(role, role_types),
        },
    }


def _validate_source(
    source,
    role: str,
    role_label: str | None = None,
) -> None:
    label = role_label or ROLE_LABELS.get(role, role)
    if source.crs is None:
        raise ValueError(f"{label}缺少坐标系：{source.name}")
    if source.count != 1:
        raise ValueError(f"{label}必须是单波段栅格：{source.name}")


def _read_valid_float(
    source,
    role: str,
    role_label: str | None = None,
) -> np.ndarray:
    values = (
        source.read(1, masked=True)
        .astype(np.float32)
        .filled(np.nan)
    )
    if not np.isfinite(values).any():
        raise ValueError(
            f"{role_label or ROLE_LABELS.get(role, role)}"
            f"没有有效像元：{source.name}"
        )
    return values


def _validate_categorical_values(
    values: np.ndarray,
    role: str,
    role_label: str | None = None,
) -> np.ndarray:
    label = role_label or ROLE_LABELS.get(role, role)
    valid = np.isfinite(values)
    numeric = values[valid]
    rounded = np.rint(numeric)
    if not np.allclose(numeric, rounded, atol=1e-6, rtol=0.0):
        raise ValueError(
            f"{label}必须使用整数分类编码："
            f"发现非整数值"
        )
    lower = 0
    upper = 1 if role == "landslide_label" else CATEGORICAL_NODATA - 1
    if np.any(rounded < lower) or np.any(rounded > upper):
        raise ValueError(
            f"{label}编码范围必须在 {lower}–{upper}："
            f"实际为 {float(rounded.min())}–{float(rounded.max())}"
        )
    if role == "landslide_label":
        unique = set(np.unique(rounded).astype(int).tolist())
        if not unique.issubset({0, 1}):
            raise ValueError(
                "滑坡标签只能包含 0（非滑坡）和 1（滑坡）"
            )
        if 1 not in unique:
            raise ValueError("滑坡标签中没有正样本（值为 1 的像元）")
        if 0 not in unique:
            raise ValueError("滑坡标签中没有负样本（值为 0 的像元）")
    return rounded.astype(np.uint8)


def _normalize_categorical_values(
    values: np.ndarray,
    role: str,
    role_label: str | None = None,
) -> tuple[np.ndarray, dict]:
    """Return uint8 codes and a traceable mapping for a categorical factor."""
    if role == "landslide_label":
        encoded = _validate_categorical_values(
            values,
            role,
            role_label,
        )
        mapping = [
            {"source_value": int(value), "code": int(value)}
            for value in np.unique(encoded)
        ]
        return encoded, {
            "strategy": "strict_binary",
            "category_count": len(mapping),
            "mapping": mapping,
        }

    valid = np.isfinite(values)
    numeric = values[valid].astype(np.float64, copy=False)
    if not numeric.size:
        raise ValueError(
            f"{role_label or ROLE_LABELS.get(role, role)}没有有效像元"
        )

    rounded = np.rint(numeric)
    if np.allclose(numeric, rounded, atol=1e-6, rtol=0.0):
        integer_codes = rounded.astype(np.int64)
        unique_integers = np.unique(integer_codes)
        if (
            int(unique_integers[0]) >= 0
            and int(unique_integers[-1]) < CATEGORICAL_NODATA
        ):
            mapping = [
                {"source_value": int(value), "code": int(value)}
                for value in unique_integers
            ]
            return integer_codes.astype(np.uint8), {
                "strategy": "preserved_integer_codes",
                "category_count": len(mapping),
                "mapping": mapping,
            }

    source_values = np.unique(numeric)
    if source_values.size > CATEGORICAL_NODATA:
        raise ValueError(
            f"{role_label or ROLE_LABELS.get(role, role)}有效分类数超过 "
            f"{CATEGORICAL_NODATA} 类，无法编码为 uint8："
            f"实际为 {source_values.size} 类"
        )
    encoded = np.searchsorted(source_values, numeric).astype(np.uint8)
    mapping = [
        {"source_value": float(source_value), "code": index}
        for index, source_value in enumerate(source_values)
    ]
    return encoded, {
        "strategy": "remapped_to_contiguous_codes",
        "category_count": len(mapping),
        "mapping": mapping,
    }


def _write_categorical(
    source,
    role: str,
    destination_path: Path,
    reference: dict,
    *,
    role_types: dict[str, str] | None = None,
    role_label: str | None = None,
) -> dict:
    import rasterio
    from rasterio.warp import Resampling, reproject

    values = _read_valid_float(source, role, role_label)
    valid = np.isfinite(values)
    coded = np.full(values.shape, CATEGORICAL_NODATA, dtype=np.uint8)
    normalized, encoding = _normalize_categorical_values(
        values,
        role,
        role_label,
    )
    coded[valid] = normalized
    destination = np.full(
        (reference["height"], reference["width"]),
        CATEGORICAL_NODATA,
        dtype=np.uint8,
    )
    reproject(
        source=coded,
        destination=destination,
        src_transform=source.transform,
        src_crs=source.crs,
        src_nodata=CATEGORICAL_NODATA,
        dst_transform=reference["transform"],
        dst_crs=reference["crs"],
        dst_nodata=CATEGORICAL_NODATA,
        resampling=Resampling.nearest,
        init_dest_nodata=True,
    )
    profile = _profile_for(
        reference,
        role,
        source.name,
        role_types,
    )
    tags = profile.pop("_tags")
    with rasterio.open(destination_path, "w", **profile) as output:
        output.write(destination, 1)
        output.update_tags(**tags)
    return encoding


def _write_continuous_array(
    source,
    values: np.ndarray,
    role: str,
    destination_path: Path,
    reference: dict,
    *,
    resampling_label: str = "bilinear",
    extra_tags: dict[str, str] | None = None,
    role_types: dict[str, str] | None = None,
) -> None:
    import rasterio
    from rasterio.warp import Resampling, reproject

    source_values = np.where(
        np.isfinite(values),
        values,
        FLOAT_NODATA,
    ).astype(np.float32)
    destination = np.full(
        (reference["height"], reference["width"]),
        FLOAT_NODATA,
        dtype=np.float32,
    )
    reproject(
        source=source_values,
        destination=destination,
        src_transform=source.transform,
        src_crs=source.crs,
        src_nodata=FLOAT_NODATA,
        dst_transform=reference["transform"],
        dst_crs=reference["crs"],
        dst_nodata=FLOAT_NODATA,
        resampling=Resampling.bilinear,
        init_dest_nodata=True,
    )
    profile = _profile_for(
        reference,
        role,
        source.name,
        role_types,
    )
    tags = profile.pop("_tags")
    tags["resampling"] = resampling_label
    if extra_tags:
        tags.update(extra_tags)
    with rasterio.open(destination_path, "w", **profile) as output:
        output.write(destination, 1)
        output.update_tags(**tags)


def _write_continuous(
    source,
    role: str,
    destination_path: Path,
    reference: dict,
    *,
    role_types: dict[str, str] | None = None,
    role_label: str | None = None,
) -> None:
    values = _read_valid_float(source, role, role_label)
    _write_continuous_array(
        source,
        values,
        role,
        destination_path,
        reference,
        role_types=role_types,
    )


def _write_aspect(
    source,
    destination_path: Path,
    reference: dict,
) -> dict:
    import rasterio
    from rasterio.warp import Resampling, reproject

    values = _read_valid_float(source, "aspect")
    valid = np.isfinite(values)
    flat = valid & np.isclose(values, -1.0)
    angle_valid = valid & ~flat
    unexpected = angle_valid & ((values < 0.0) | (values >= 360.0))
    if np.any(unexpected):
        _write_continuous_array(
            source,
            values,
            "aspect",
            destination_path,
            reference,
            resampling_label="bilinear",
            extra_tags={
                "aspect_representation": "continuous",
            },
        )
        return {
            "representation": "continuous",
            "resampling": "bilinear",
            "source_minimum": float(values[valid].min()),
            "source_maximum": float(values[valid].max()),
        }

    radians = np.deg2rad(np.where(angle_valid, values, 0.0))
    sin_source = np.full(values.shape, FLOAT_NODATA, dtype=np.float32)
    cos_source = np.full(values.shape, FLOAT_NODATA, dtype=np.float32)
    sin_source[angle_valid] = np.sin(radians[angle_valid])
    cos_source[angle_valid] = np.cos(radians[angle_valid])

    flat_source = np.full(values.shape, CATEGORICAL_NODATA, dtype=np.uint8)
    flat_source[valid] = 0
    flat_source[flat] = 1

    shape = (reference["height"], reference["width"])
    sin_destination = np.full(shape, FLOAT_NODATA, dtype=np.float32)
    cos_destination = np.full(shape, FLOAT_NODATA, dtype=np.float32)
    flat_destination = np.full(
        shape,
        CATEGORICAL_NODATA,
        dtype=np.uint8,
    )
    vector_args = {
        "src_transform": source.transform,
        "src_crs": source.crs,
        "src_nodata": FLOAT_NODATA,
        "dst_transform": reference["transform"],
        "dst_crs": reference["crs"],
        "dst_nodata": FLOAT_NODATA,
        "resampling": Resampling.bilinear,
        "init_dest_nodata": True,
    }
    reproject(
        source=sin_source,
        destination=sin_destination,
        **vector_args,
    )
    reproject(
        source=cos_source,
        destination=cos_destination,
        **vector_args,
    )
    reproject(
        source=flat_source,
        destination=flat_destination,
        src_transform=source.transform,
        src_crs=source.crs,
        src_nodata=CATEGORICAL_NODATA,
        dst_transform=reference["transform"],
        dst_crs=reference["crs"],
        dst_nodata=CATEGORICAL_NODATA,
        resampling=Resampling.nearest,
        init_dest_nodata=True,
    )

    result = np.full(shape, FLOAT_NODATA, dtype=np.float32)
    vector_valid = (
        (sin_destination != FLOAT_NODATA)
        & (cos_destination != FLOAT_NODATA)
        & np.isfinite(sin_destination)
        & np.isfinite(cos_destination)
    )
    vector_valid &= (
        np.hypot(sin_destination, cos_destination) > 1e-6
    )
    result[vector_valid] = (
        np.degrees(
            np.arctan2(
                sin_destination[vector_valid],
                cos_destination[vector_valid],
            )
        )
        + 360.0
    ) % 360.0
    result[flat_destination == 1] = -1.0

    profile = _profile_for(reference, "aspect", source.name)
    tags = profile.pop("_tags")
    with rasterio.open(destination_path, "w", **profile) as output:
        output.write(result, 1)
        output.update_tags(
            flat_value="-1",
            aspect_representation="angles",
            **tags,
        )
    return {
        "representation": "angles",
        "resampling": "circular_sin_cos_bilinear",
    }


def _write_label_array(
    values: np.ndarray,
    destination_path: Path,
    reference: dict,
    source_name: str,
    *,
    role_types: dict[str, str] | None = None,
    extra_tags: dict[str, str] | None = None,
) -> None:
    import rasterio

    profile = _profile_for(
        reference,
        "landslide_label",
        source_name,
        role_types,
    )
    tags = profile.pop("_tags")
    if extra_tags:
        tags.update(extra_tags)
    with rasterio.open(destination_path, "w", **profile) as output:
        output.write(values.astype(np.uint8), 1)
        output.update_tags(**tags)


def _output_statistics(path: Path) -> dict:
    import rasterio

    with rasterio.open(path) as source:
        masked = source.read(1, masked=True)
        valid = (~masked.mask).sum() if np.ma.is_masked(masked) else masked.size
        values = masked.compressed()
        return {
            "output_crs": source.crs.to_string() if source.crs else None,
            "output_width": source.width,
            "output_height": source.height,
            "output_resolution": [
                float(source.res[0]),
                float(source.res[1]),
            ],
            "valid_pixels": int(valid),
            "nodata_pixels": int(masked.size - valid),
            "minimum": float(values.min()) if values.size else None,
            "maximum": float(values.max()) if values.size else None,
            "mean": (
                float(values.astype(np.float64).mean())
                if values.size
                else None
            ),
        }


def _verify_output_grid(
    output_dir: Path,
    reference: dict,
    role_files: dict[str, str],
    role_labels: dict[str, str],
) -> None:
    import rasterio

    for role, filename in role_files.items():
        path = output_dir / filename
        if not path.is_file():
            continue
        with rasterio.open(path) as source:
            current = (
                source.crs,
                source.width,
                source.height,
                source.transform,
            )
            expected = (
                reference["crs"],
                reference["width"],
                reference["height"],
                reference["transform"],
            )
            if current != expected:
                raise ValueError(
                    f"{role_labels.get(role, role)}输出网格未通过一致性检查"
                )

    label_path = output_dir / role_files["landslide_label"]
    with rasterio.open(label_path) as source:
        labels = source.read(1, masked=True)
        if not labels.count():
            raise ValueError("标准化滑坡标签没有有效像元")
        valid_labels = labels.compressed().astype(int)
        positive_count = int((valid_labels == 1).sum())
        negative_count = int((valid_labels == 0).sum())
        if positive_count == 0 or negative_count == 0:
            raise ValueError("标准化滑坡标签缺少正样本或负样本")


def _run_preprocessing_workflow_legacy(
    role_map: dict[str, str | Path],
    grid_reference: str,
    output_dir: str | Path,
) -> dict:
    """Standardize explicitly assigned rasters onto one reference grid."""
    import rasterio

    _configure_rasterio_proj()
    if not isinstance(role_map, dict) or not role_map:
        raise ValueError("role_map 不能为空")
    unknown_roles = sorted(set(role_map) - set(ROLE_FILES))
    if unknown_roles:
        raise ValueError(
            "存在未知因子角色：" + "、".join(unknown_roles)
        )
    missing_required = sorted(REQUIRED_ROLES - set(role_map))
    if missing_required:
        raise ValueError(
            "缺少必需因子：" + "、".join(missing_required)
        )
    factor_roles = set(role_map) - REQUIRED_ROLES
    if not factor_roles:
        raise ValueError("除滑坡标签外，至少需要选择一个影响因子")
    if grid_reference not in role_map:
        raise ValueError("目标网格参考必须是已选择的数据角色")

    resolved = {
        role: _resolve_path(path)
        for role, path in role_map.items()
    }
    missing_files = [
        f"{ROLE_LABELS[role]}：{path}"
        for role, path in resolved.items()
        if not path.is_file()
    ]
    if missing_files:
        raise FileNotFoundError(
            "以下数据文件不存在：\n" + "\n".join(missing_files)
        )
    duplicate_paths = {
        path
        for path in resolved.values()
        if list(resolved.values()).count(path) > 1
    }
    if duplicate_paths:
        raise ValueError(
            "同一个数据文件不能同时指定给多个因子："
            + "、".join(str(path) for path in duplicate_paths)
        )

    destination_dir = _resolve_path(output_dir)
    replacing_empty_dir = bool(
        destination_dir.is_dir()
        and not any(destination_dir.iterdir())
    )
    if destination_dir.exists() and not replacing_empty_dir:
        raise FileExistsError(
            f"标准数据输出目录已存在，未执行覆盖：{destination_dir}"
        )
    destination_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = destination_dir.parent / (
        f".{destination_dir.name}.tmp-{uuid.uuid4().hex[:8]}"
    )
    staging_dir.mkdir()

    try:
        reference_path = resolved[grid_reference]
        with rasterio.open(reference_path) as source:
            _validate_source(source, grid_reference)
            reference = {
                "role": grid_reference,
                "source_file": str(reference_path),
                "crs": source.crs,
                "crs_text": source.crs.to_string(),
                "width": source.width,
                "height": source.height,
                "transform": source.transform,
                "resolution": [float(source.res[0]), float(source.res[1])],
                "nodata": source.nodata,
            }

        rows = []
        categorical_encodings = {}
        aspect_representation = None
        for role in ROLE_FILES:
            if role not in resolved:
                continue
            source_path = resolved[role]
            output_path = staging_dir / ROLE_FILES[role]
            encoding = None
            processing_info = None
            with rasterio.open(source_path) as source:
                _validate_source(source, role)
                source_metadata = {
                    "source_file": str(source_path),
                    "source_name": source.name,
                    "source_crs": (
                        source.crs.to_string() if source.crs else None
                    ),
                    "source_width": source.width,
                    "source_height": source.height,
                    "source_nodata": source.nodata,
                    "source_dtype": source.dtypes[0],
                }
                if role == "aspect":
                    processing_info = _write_aspect(
                        source,
                        output_path,
                        reference,
                    )
                    aspect_representation = processing_info[
                        "representation"
                    ]
                elif role in CATEGORICAL_ROLES:
                    encoding = _write_categorical(
                        source,
                        role,
                        output_path,
                        reference,
                    )
                else:
                    _write_continuous(
                        source,
                        role,
                        output_path,
                        reference,
                    )
            row = {
                "role": role,
                "role_label": ROLE_LABELS[role],
                "target_file": ROLE_FILES[role],
                "method": (
                    processing_info["resampling"]
                    if processing_info
                    else _role_resampling(role)
                ),
                "category_encoding": (
                    encoding["strategy"] if encoding else ""
                ),
                "category_count": (
                    encoding["category_count"] if encoding else ""
                ),
                **source_metadata,
                **_output_statistics(output_path),
            }
            if encoding is not None:
                categorical_encodings[role] = encoding
            if row["valid_pixels"] == 0:
                raise ValueError(
                    f"{ROLE_LABELS[role]}重采样后没有有效像元"
                )
            rows.append(row)

        _verify_output_grid(staging_dir, reference)
        missing_roles = [
            role
            for role in ROLE_FILES
            if role not in resolved
        ]
        warnings = []
        if missing_roles:
            warnings.append(
                "以下可选因子未提供："
                + "、".join(ROLE_LABELS[role] for role in missing_roles)
            )
        remapped_roles = [
            role
            for role, encoding in categorical_encodings.items()
            if encoding["strategy"]
            == "remapped_to_contiguous_codes"
        ]
        if remapped_roles:
            warnings.append(
                "以下分类因子已自动映射为从 0 开始的连续整数编码："
                + "、".join(
                    f"{ROLE_LABELS[role]}"
                    f"（{categorical_encodings[role]['category_count']} 类）"
                    for role in remapped_roles
                )
            )
        if aspect_representation == "continuous":
            warnings.append(
                "坡向栅格不是 0–360° 角度编码，已按连续数值进行"
                "双线性重采样；后续模型将直接使用该连续值，"
                "不再进行 sin/cos 角度转换"
            )

        report_path = staging_dir / "processing_report.csv"
        fieldnames = [
            "role",
            "role_label",
            "target_file",
            "method",
            "category_encoding",
            "category_count",
            "source_file",
            "source_name",
            "source_crs",
            "source_width",
            "source_height",
            "source_nodata",
            "source_dtype",
            "output_crs",
            "output_width",
            "output_height",
            "output_resolution",
            "valid_pixels",
            "nodata_pixels",
            "minimum",
            "maximum",
            "mean",
        ]
        with report_path.open(
            "w",
            newline="",
            encoding="utf-8-sig",
        ) as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

        manifest_path = staging_dir / "dataset_manifest.json"
        manifest_grid = {
            **reference,
            "crs": reference["crs_text"],
            "transform": list(reference["transform"]),
        }
        manifest = {
            "status": "completed",
            "schema_version": PREPROCESSING_SCHEMA_VERSION,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "dataset_id": _dataset_id(destination_dir),
            "output_dir": str(destination_dir),
            "grid_reference": grid_reference,
            "grid": manifest_grid,
            "role_map": {
                role: str(path)
                for role, path in resolved.items()
            },
            "canonical_files": {
                role: ROLE_FILES[role]
                for role in resolved
            },
            "available_roles": list(resolved),
            "missing_optional_roles": missing_roles,
            "warnings": warnings,
            "categorical_encodings": categorical_encodings,
            "aspect_representation": aspect_representation,
            "files": rows,
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if replacing_empty_dir:
            # Independent project folders are created with an empty
            # data/standard/formal directory ready for first preparation.
            destination_dir.rmdir()
        try:
            staging_dir.replace(destination_dir)
        except Exception:
            if replacing_empty_dir and not destination_dir.exists():
                destination_dir.mkdir(parents=True, exist_ok=True)
            raise
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    final_manifest = destination_dir / "dataset_manifest.json"
    final_report = destination_dir / "processing_report.csv"
    return {
        "status": "success",
        "dataset_id": _dataset_id(destination_dir),
        "message": "研究区数据标准化完成",
        "grid_reference": grid_reference,
        "available_roles": list(resolved),
        "missing_optional_roles": missing_roles,
        "warnings": warnings,
        "outputs": {
            "data_dir": str(destination_dir),
            "report": str(final_report),
            "manifest": str(final_manifest),
        },
    }


def _normalize_custom_factor_specs(
    custom_factors: list[dict] | None,
    *,
    existing_labels: set[str],
    existing_paths: set[Path],
    source_root: Path | None,
) -> list[dict]:
    normalized: list[dict] = []
    type_aliases = {
        "continuous": "continuous",
        "连续型": "continuous",
        "categorical": "categorical",
        "分类型": "categorical",
    }
    for index, raw in enumerate(custom_factors or [], start=1):
        if not isinstance(raw, dict):
            raise ValueError(
                f"第 {index} 个自定义因子必须包含 path、label 和 type"
            )
        path_value = str(raw.get("path") or "").strip()
        label = str(raw.get("label") or "").strip()
        raw_type = str(
            raw.get("type") or raw.get("value_type") or "continuous"
        ).strip().casefold()
        if not path_value:
            raise ValueError(f"第 {index} 个自定义因子缺少数据文件路径")
        if not label:
            raise ValueError(
                f"自定义因子 {Path(path_value).name} 尚未填写因子名称"
            )
        if len(label) > 60:
            raise ValueError("自定义因子名称不能超过 60 个字符")
        if label.casefold() in existing_labels:
            raise ValueError(f"自定义因子名称重复：{label}")
        if raw_type not in type_aliases:
            raise ValueError(
                f"自定义因子“{label}”的类型必须是 continuous 或 categorical"
            )
        path = _resolve_path(path_value)
        if not path.is_file():
            raise FileNotFoundError(f"自定义因子数据文件不存在：{path}")
        if path.suffix.casefold() not in {
            ".tif",
            ".tiff",
            ".img",
            ".vrt",
        }:
            raise ValueError(
                f"自定义因子“{label}”必须是单波段栅格：{path.name}"
            )
        if source_root is not None and path.parent.resolve() != source_root:
            raise ValueError(
                "自定义因子必须直接位于所选数据文件夹中："
                f"{path.name}"
            )
        if path in existing_paths:
            raise ValueError(
                f"同一个数据文件不能同时指定给多个因子：{path}"
            )
        existing_paths.add(path)
        existing_labels.add(label.casefold())
        role = f"custom_{len(normalized) + 1:02d}"
        normalized.append(
            {
                "role": role,
                "label": label,
                "type": type_aliases[raw_type],
                "path": path,
            }
        )
    return normalized


_POINT_SHAPEFILE_SIDECARS = (
    ".shp",
    ".shx",
    ".dbf",
    ".prj",
    ".cpg",
    ".qpj",
    ".sbn",
    ".sbx",
    ".qix",
)


def _validate_landslide_point_shapefile(path_value: str | Path) -> Path:
    path = _resolve_path(path_value)
    if path.suffix.casefold() != ".shp":
        raise ValueError("滑坡灾害点数据必须是 Shapefile（.shp）")
    if not path.is_file():
        raise FileNotFoundError(f"滑坡灾害点 Shapefile 不存在：{path}")
    missing = [
        suffix
        for suffix in (".shx", ".dbf", ".prj")
        if not path.with_suffix(suffix).is_file()
    ]
    if missing:
        raise ValueError(
            "滑坡灾害点 Shapefile 不完整，缺少同名附属文件："
            + "、".join(f"{path.stem}{suffix}" for suffix in missing)
        )
    return path.resolve()


def _stage_landslide_points(
    source: Path,
    project_root: Path,
) -> Path:
    target, pending_files, conflicting_files = _landslide_point_copy_plan(
        source,
        project_root,
    )
    if conflicting_files:
        raise FileExistsError(
            "当前项目 input 中已有不同的 landslide_point.shp，"
            "为避免覆盖，未复制新的灾害点数据。"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    for source_file, target_file in pending_files:
        shutil.copy2(source_file, target_file)
    return target


def _landslide_point_copy_plan(
    source: Path,
    project_root: Path,
) -> tuple[Path, list[tuple[Path, Path]], list[Path]]:
    target = project_root / "input" / "landslide_point.shp"
    pending_files: list[tuple[Path, Path]] = []
    conflicting_files: list[Path] = []
    for suffix in _POINT_SHAPEFILE_SIDECARS:
        source_file = source.with_suffix(suffix)
        target_file = target.with_suffix(suffix)
        if not source_file.is_file():
            continue
        if (
            target_file.is_file()
            and source_file.read_bytes() == target_file.read_bytes()
        ):
            continue
        if target_file.exists():
            conflicting_files.append(target_file)
        else:
            pending_files.append((source_file, target_file))
    return target, pending_files, conflicting_files


def run_preprocessing_workflow(
    role_map: dict[str, str | Path] | None = None,
    grid_reference: str | None = None,
    output_dir: str | Path | None = None,
    *,
    source_dir: str | Path | None = None,
    mapping_path: str | Path | None = None,
    custom_factors: list[dict] | None = None,
    landslide_point_path: str | Path | None = None,
) -> dict:
    """Standardize a confirmed folder mapping and optional custom factors."""
    import rasterio

    _configure_rasterio_proj()
    if output_dir is None or not str(output_dir).strip():
        raise ValueError("必须提供标准数据输出目录 output_dir")
    source_root = None
    scan_result = None
    validated_points = (
        _validate_landslide_point_shapefile(landslide_point_path)
        if landslide_point_path is not None
        and str(landslide_point_path).strip()
        else None
    )
    if source_dir is not None and str(source_dir).strip():
        source_root = _resolve_path(source_dir)
        resolved_mapping = (
            _resolve_path(mapping_path)
            if mapping_path is not None and str(mapping_path).strip()
            else None
        )
        scan_result = scan_data_folder(
            source_root,
            mapping_path=resolved_mapping,
        )
        if not role_map:
            explicit_custom_paths: set[Path] = set()
            for item in custom_factors or []:
                if not isinstance(item, dict):
                    continue
                path_value = str(item.get("path") or "").strip()
                if not path_value:
                    continue
                try:
                    explicit_custom_paths.add(
                        _resolve_path(path_value)
                    )
                except (OSError, ValueError):
                    continue
            explicit_custom_names = {
                path.name.casefold()
                for path in explicit_custom_paths
            }
            if scan_result["duplicates"]:
                raise ValueError(
                    "以下标准因子存在多个候选文件，请只保留一个："
                    + "、".join(
                        f"{item['role_label']}（{len(item['paths'])} 个）"
                        for item in scan_result["duplicates"]
                    )
                )
            excel_mapping = scan_result.get("excel_mapping") or {}
            mapping_issues = list(
                excel_mapping.get("issues") or []
            )
            if mapping_issues:
                raise ValueError(
                    "Excel 因子映射表还有错误，请修正后重试："
                    + "；".join(mapping_issues[:5])
                )
            pending_rows = list(
                excel_mapping.get("pending_rows") or []
            )
            pending_rows = [
                row
                for row in pending_rows
                if not (
                    explicit_custom_names
                    and str(row.get("source_file") or "")
                    .strip()
                    .casefold()
                    in explicit_custom_names
                )
            ]
            if pending_rows:
                raise ValueError(
                    "Excel 因子映射表还有待处理行，请完善并保存后重试："
                    f"共 {len(pending_rows)} 行"
                )
            pending_files = list(
                scan_result.get("pending_files") or []
            )
            if explicit_custom_paths:
                pending_files = [
                    item
                    for item in pending_files
                    if _resolve_path(item["path"])
                    not in explicit_custom_paths
                ]
            if pending_files:
                raise ValueError(
                    "以下文件尚未指定因子，请填写映射表后重试："
                    + "、".join(
                        item["name"] for item in pending_files[:8]
                    )
                )
            role_map = dict(scan_result["recognized_files"])
            if not custom_factors:
                custom_factors = list(
                    scan_result.get("custom_factors") or []
                )
        else:
            role_map = dict(role_map)
    else:
        role_map = dict(role_map or {})

    if not role_map:
        raise ValueError("没有识别或指定任何数据文件")
    unknown_roles = sorted(set(role_map) - set(ROLE_FILES))
    if unknown_roles:
        raise ValueError(
            "存在未知因子角色：" + "、".join(unknown_roles)
        )
    missing_required = [
        ROLE_LABELS[role]
        for role in CORE_ROLES
        if role not in role_map
    ]
    if missing_required:
        raise ValueError(
            "缺少核心因子：" + "、".join(missing_required)
            + "。运行前必须同时具备滑坡标签、高程和坡度"
        )

    resolved = {
        role: _resolve_path(path)
        for role, path in role_map.items()
    }
    source_paths_seen: set[Path] = set()
    duplicate_paths = sorted(
        {
            path
            for path in resolved.values()
            if list(resolved.values()).count(path) > 1
        },
        key=str,
    )
    if duplicate_paths:
        raise ValueError(
            "同一个数据文件不能同时指定给多个因子："
            + "、".join(str(path) for path in duplicate_paths)
        )
    source_paths_seen.update(resolved.values())
    missing_files = [
        f"{ROLE_LABELS[role]}：{path}"
        for role, path in resolved.items()
        if not path.is_file()
    ]
    if missing_files:
        raise FileNotFoundError(
            "以下数据文件不存在：\n" + "\n".join(missing_files)
        )
    for role, path in resolved.items():
        if source_root is not None and path.parent.resolve() != source_root:
            raise ValueError(
                "确认后的数据文件必须直接位于所选数据文件夹中："
                f"{path.name}"
            )
        if path.suffix.casefold() == ".shp" and role != "landslide_label":
            raise ValueError(
                f"Shapefile 只能作为滑坡标签：{path.name}"
            )
        if role != "landslide_label" and path.suffix.casefold() == ".shp":
            raise ValueError(
                f"{ROLE_LABELS[role]}不能使用矢量文件：{path.name}"
            )

    role_labels = {
        role: ROLE_LABELS[role]
        for role in resolved
    }
    role_types = {
        role: STANDARD_ROLE_TYPES[role]
        for role in resolved
    }
    role_sources = {
        role: "standard"
        for role in resolved
    }
    custom_specs = _normalize_custom_factor_specs(
        custom_factors,
        existing_labels={label.casefold() for label in role_labels.values()},
        existing_paths=source_paths_seen,
        source_root=source_root,
    )
    for item in custom_specs:
        resolved[item["role"]] = item["path"]
        role_labels[item["role"]] = item["label"]
        role_types[item["role"]] = item["type"]
        role_sources[item["role"]] = "custom"

    order = [
        role for role in ROLE_FILES if role in resolved
    ] + [item["role"] for item in custom_specs]
    resolved = {role: resolved[role] for role in order}
    role_labels = {role: role_labels[role] for role in order}
    role_types = {role: role_types[role] for role in order}
    role_sources = {role: role_sources[role] for role in order}
    role_files = {
        role: (
            ROLE_FILES[role]
            if role in ROLE_FILES
            else f"{role}.tif"
        )
        for role in order
    }

    requested_grid = str(grid_reference or "").strip()
    if not requested_grid:
        if (
            scan_result is not None
            and scan_result.get("default_grid_reference") in resolved
        ):
            requested_grid = str(
                scan_result["default_grid_reference"]
            )
        elif "elevation" in resolved:
            requested_grid = "elevation"
        elif "slope" in resolved:
            requested_grid = "slope"
        else:
            requested_grid = next(
                (
                    role
                    for role in order
                    if role != "landslide_label"
                    and resolved[role].suffix.casefold() != ".shp"
                ),
                "",
            )
    if not requested_grid or requested_grid not in resolved:
        raise ValueError("目标网格参考必须是已确认的栅格数据角色")
    if resolved[requested_grid].suffix.casefold() == ".shp":
        raise ValueError("Shapefile 没有栅格网格，不能作为目标网格参考")
    grid_reference = requested_grid

    destination_dir = _resolve_path(output_dir)
    replacing_empty_dir = bool(
        destination_dir.is_dir()
        and not any(destination_dir.iterdir())
    )
    if destination_dir.exists() and not replacing_empty_dir:
        raise FileExistsError(
            f"标准数据输出目录已存在，未执行覆盖：{destination_dir}"
        )
    point_project_root = (
        destination_dir.parents[2]
        if validated_points is not None
        else None
    )
    if validated_points is not None and point_project_root is not None:
        _target, _pending, conflicting_points = _landslide_point_copy_plan(
            validated_points,
            point_project_root,
        )
        if conflicting_points:
            raise FileExistsError(
                "当前项目 input 中已有不同的 landslide_point.shp，"
                "为避免覆盖，本次未处理标准数据，也未复制新的灾害点数据。"
            )
    destination_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = destination_dir.parent / (
        f".{destination_dir.name}.tmp-{uuid.uuid4().hex[:8]}"
    )
    staging_dir.mkdir()

    try:
        reference_path = resolved[grid_reference]
        with rasterio.open(reference_path) as source:
            _validate_source(
                source,
                grid_reference,
                role_labels[grid_reference],
            )
            reference = {
                "role": grid_reference,
                "source_file": str(reference_path),
                "crs": source.crs,
                "crs_text": source.crs.to_string(),
                "width": source.width,
                "height": source.height,
                "transform": source.transform,
                "resolution": [
                    float(source.res[0]),
                    float(source.res[1]),
                ],
                "nodata": source.nodata,
            }

        rows = []
        categorical_encodings = {}
        aspect_representation = None
        vector_label = None
        for role in order:
            source_path = resolved[role]
            output_path = staging_dir / role_files[role]
            encoding = None
            processing_info = None
            source_metadata = None
            role_type = role_types[role]
            if role == "landslide_label" and (
                source_path.suffix.casefold() == ".shp"
            ):
                label_values, vector_info = rasterize_label_shapefile(
                    source_path,
                    reference,
                )
                _write_label_array(
                    label_values,
                    output_path,
                    reference,
                    source_path.name,
                    role_types=role_types,
                    extra_tags={
                        "source_format": "shapefile",
                        "rasterization": vector_info[
                            "rasterization"
                        ],
                    },
                )
                vector_label = {
                    "source_file": str(source_path),
                    **vector_info,
                }
                source_metadata = {
                    "source_file": str(source_path),
                    "source_name": source_path.name,
                    "source_crs": vector_info["source_crs"],
                    "source_width": "",
                    "source_height": "",
                    "source_nodata": CATEGORICAL_NODATA,
                    "source_dtype": "shapefile",
                }
                processing_info = {
                    "resampling": "vector_rasterize_all_touched"
                }
            else:
                with rasterio.open(source_path) as source:
                    _validate_source(
                        source,
                        role,
                        role_labels[role],
                    )
                    source_metadata = {
                        "source_file": str(source_path),
                        "source_name": source.name,
                        "source_crs": (
                            source.crs.to_string()
                            if source.crs
                            else None
                        ),
                        "source_width": source.width,
                        "source_height": source.height,
                        "source_nodata": source.nodata,
                        "source_dtype": source.dtypes[0],
                    }
                    if role == "aspect":
                        processing_info = _write_aspect(
                            source,
                            output_path,
                            reference,
                        )
                        aspect_representation = processing_info[
                            "representation"
                        ]
                    elif role_type in {"label", "categorical"}:
                        encoding = _write_categorical(
                            source,
                            role,
                            output_path,
                            reference,
                            role_types=role_types,
                            role_label=role_labels[role],
                        )
                    else:
                        _write_continuous(
                            source,
                            role,
                            output_path,
                            reference,
                            role_types=role_types,
                            role_label=role_labels[role],
                        )
            row = {
                "role": role,
                "role_label": role_labels[role],
                "role_type": role_type,
                "role_source": role_sources[role],
                "target_file": role_files[role],
                "method": (
                    processing_info["resampling"]
                    if processing_info
                    else _role_resampling(role, role_types)
                ),
                "category_encoding": (
                    encoding["strategy"] if encoding else ""
                ),
                "category_count": (
                    encoding["category_count"] if encoding else ""
                ),
                **source_metadata,
                **_output_statistics(output_path),
            }
            if encoding is not None:
                categorical_encodings[role] = encoding
            if row["valid_pixels"] == 0:
                raise ValueError(
                    f"{role_labels[role]}重采样后没有有效像元"
                )
            rows.append(row)

        _verify_output_grid(
            staging_dir,
            reference,
            role_files,
            role_labels,
        )
        missing_optional_roles = [
            role
            for role in ROLE_FILES
            if role not in CORE_ROLES and role not in resolved
        ]
        assigned_paths = {
            path.resolve() for path in resolved.values()
        }
        ignored_files = []
        if scan_result is not None:
            ignored_files = [
                item["name"]
                for item in scan_result["files"]
                if Path(item["path"]).resolve() not in assigned_paths
            ]
        warnings = []
        if missing_optional_roles:
            warnings.append(
                "以下非核心标准因子未提供，不影响运行："
                + "、".join(
                    ROLE_LABELS[role]
                    for role in missing_optional_roles
                )
            )
        remapped_roles = [
            role
            for role, encoding in categorical_encodings.items()
            if encoding["strategy"]
            == "remapped_to_contiguous_codes"
        ]
        if remapped_roles:
            warnings.append(
                "以下分类因子已自动映射为从 0 开始的连续整数编码："
                + "、".join(
                    f"{role_labels[role]}"
                    f"（{categorical_encodings[role]['category_count']} 类）"
                    for role in remapped_roles
                )
            )
        if aspect_representation == "continuous":
            warnings.append(
                "坡向栅格不是 0–360° 角度编码，已按连续数值进行"
                "双线性重采样；后续模型将直接使用该连续值，"
                "不再进行 sin/cos 角度转换"
            )
        if vector_label is not None:
            warnings.append(
                "滑坡标签 Shapefile 已按要素覆盖范围栅格化为 1，"
                "其余网格区域为 0"
            )
        if ignored_files:
            warnings.append(
                "以下数据文件未参与标准化："
                + "、".join(ignored_files)
            )

        report_path = staging_dir / "processing_report.csv"
        fieldnames = [
            "role",
            "role_label",
            "role_type",
            "role_source",
            "target_file",
            "method",
            "category_encoding",
            "category_count",
            "source_file",
            "source_name",
            "source_crs",
            "source_width",
            "source_height",
            "source_nodata",
            "source_dtype",
            "output_crs",
            "output_width",
            "output_height",
            "output_resolution",
            "valid_pixels",
            "nodata_pixels",
            "minimum",
            "maximum",
            "mean",
        ]
        with report_path.open(
            "w",
            newline="",
            encoding="utf-8-sig",
        ) as file:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

        custom_records = [
            {
                "role": item["role"],
                "label": item["label"],
                "type": item["type"],
                "source_file": str(item["path"]),
                "target_file": f"{item['role']}.tif",
            }
            for item in custom_specs
        ]
        manifest_path = staging_dir / "dataset_manifest.json"
        manifest_grid = {
            **reference,
            "crs": reference["crs_text"],
            "transform": list(reference["transform"]),
        }
        manifest = {
            "status": "completed",
            "schema_version": PREPROCESSING_SCHEMA_VERSION,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "dataset_id": _dataset_id(destination_dir),
            "output_dir": str(destination_dir),
            "source_dir": (
                str(source_root) if source_root is not None else None
            ),
            "grid_reference": grid_reference,
            "grid": manifest_grid,
            "core_roles": list(CORE_ROLES),
            "role_map": {
                role: str(path)
                for role, path in resolved.items()
            },
            "canonical_files": role_files,
            "available_roles": order,
            "role_labels": role_labels,
            "role_types": role_types,
            "role_sources": role_sources,
            "custom_factors": custom_records,
            "missing_core_roles": [],
            "missing_optional_roles": missing_optional_roles,
            "ignored_files": ignored_files,
            "warnings": warnings,
            "categorical_encodings": categorical_encodings,
            "aspect_representation": aspect_representation,
            "vector_label": vector_label,
            "files": rows,
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if replacing_empty_dir:
            destination_dir.rmdir()
        try:
            staging_dir.replace(destination_dir)
        except Exception:
            if replacing_empty_dir and not destination_dir.exists():
                destination_dir.mkdir(
                    parents=True,
                    exist_ok=True,
                )
            raise
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    final_manifest = destination_dir / "dataset_manifest.json"
    final_report = destination_dir / "processing_report.csv"
    staged_points = None
    if validated_points is not None:
        project_root = (
            point_project_root
            if point_project_root is not None
            else destination_dir.parents[2]
        )
        staged_points = _stage_landslide_points(
            validated_points,
            project_root,
        )
    return {
        "status": "success",
        "dataset_id": _dataset_id(destination_dir),
        "message": "研究区数据标准化完成",
        "grid_reference": grid_reference,
        "core_roles": list(CORE_ROLES),
        "available_roles": order,
        "role_labels": role_labels,
        "role_types": role_types,
        "custom_factors": custom_records,
        "missing_core_roles": [],
        "missing_optional_roles": missing_optional_roles,
        "ignored_files": ignored_files,
        "warnings": warnings,
        "outputs": {
            "data_dir": str(destination_dir),
            "report": str(final_report),
            "manifest": str(final_manifest),
            **(
                {"landslide_points": str(staged_points)}
                if staged_points is not None
                else {}
            ),
        },
    }
