from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np


def new_run_output_root(
    base_root: str | Path,
    *,
    timestamp: datetime | None = None,
    as_child: bool = False,
) -> Path:
    """Return a fresh sibling output directory for one workflow run."""
    base = Path(base_root)
    stamp = (timestamp or datetime.now()).strftime("%Y%m%d_%H%M%S")
    candidate = (
        base / stamp
        if as_child
        else base.with_name(f"{base.name}_{stamp}")
    )
    suffix = 2
    while candidate.exists():
        candidate = (
            base / f"{stamp}_{suffix}"
            if as_child
            else base.with_name(f"{base.name}_{stamp}_{suffix}")
        )
        suffix += 1
    return candidate


LABEL_FILE = "landslide_locations.tif"
ASPECT_FILE = "aspect.tif"

FEATURE_FILES = {
    "elevation": "elevation.tif",
    "slope": "slope.tif",
    "curvature": "curvature.tif",
    "plan_curvature": "plan_curvature.tif",
    "profile_curvature": "profile_curvature.tif",
    "surface_roughness": "surface_roughness.tif",
    "topographic_relief": "topographic_relief.tif",
    "twi": "twi.tif",
    "rainfall": "rainfall.tif",
    "ndvi": "ndvi.tif",
    "land_use": "land_use.tif",
    "lithology": "lithology.tif",
    "dist_to_fault": "dist_to_fault.tif",
    "dist_to_river": "dist_to_river.tif",
    "aspect_sin": ASPECT_FILE,
    "aspect_cos": ASPECT_FILE,
    "aspect_flat": ASPECT_FILE,
}

DIRECT_FEATURE_FILES = {
    name: filename
    for name, filename in FEATURE_FILES.items()
    if filename != ASPECT_FILE
}

DEFAULT_EXCLUDED_FEATURES = (
    "curvature",
    "surface_roughness",
)

# Default area percentages for the quantile threshold classification method
# (ascending predicted probability: <=45% very_low, next 25% low, 15% moderate,
# 10% high, top 5% very_high; equal probabilities at cutoff stay in lower class).
CLASS_FRACTIONS = {
    "very_low": 0.45,
    "low": 0.25,
    "moderate": 0.15,
    "high": 0.10,
    "very_high": 0.05,
}


def discover_feature_availability(
    data_dir: str | Path,
) -> dict:
    """Resolve standard and custom factors from the dataset manifest."""
    data_dir = Path(data_dir)
    manifest_path = data_dir / "dataset_manifest.json"
    manifest = {}
    if manifest_path.is_file():
        try:
            loaded = json.loads(
                manifest_path.read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            loaded = {}
        if isinstance(loaded, dict):
            manifest = loaded

    canonical_files = manifest.get("canonical_files")
    if isinstance(canonical_files, dict) and canonical_files:
        available_roles = [
            str(role)
            for role in (
                manifest.get("available_roles")
                or list(canonical_files)
            )
            if role in canonical_files
        ]
        role_labels = manifest.get("role_labels")
        role_labels = (
            {
                str(role): str(label)
                for role, label in role_labels.items()
            }
            if isinstance(role_labels, dict)
            else {}
        )
        role_types = manifest.get("role_types")
        role_types = (
            {
                str(role): str(role_type)
                for role, role_type in role_types.items()
            }
            if isinstance(role_types, dict)
            else {}
        )
        role_sources = manifest.get("role_sources")
        role_sources = (
            {
                str(role): str(source)
                for role, source in role_sources.items()
            }
            if isinstance(role_sources, dict)
            else {}
        )
        available_features: dict[str, str] = {}
        feature_roles: dict[str, str] = {}
        feature_labels: dict[str, str] = {}
        available_source_files: dict[str, Path] = {}
        label_file = None
        present_roles = []
        aspect_representation = (
            manifest.get("aspect_representation")
            if isinstance(manifest, dict)
            else None
        )
        for role in available_roles:
            filename = str(canonical_files.get(role) or "").strip()
            if not filename:
                continue
            path = data_dir / filename
            resolved_type = role_types.get(role)
            if not resolved_type:
                resolved_type = (
                    "label"
                    if role == "landslide_label"
                    else "categorical"
                    if role in {"land_use", "lithology"}
                    else "continuous"
                )
                role_types[role] = resolved_type
            label_text = role_labels.get(
                role,
                (
                    "滑坡标签"
                    if role == "landslide_label"
                    else role
                ),
            )
            role_labels[role] = label_text
            if not path.is_file():
                continue
            present_roles.append(role)
            available_source_files[filename] = path
            if role == "landslide_label":
                label_file = filename
                continue
            if role == "aspect":
                if aspect_representation == "continuous":
                    expanded = {
                        "aspect_value": "坡向（连续值）"
                    }
                else:
                    expanded = {
                        "aspect_sin": "坡向（正弦）",
                        "aspect_cos": "坡向（余弦）",
                        "aspect_flat": "坡向（平坦区）",
                    }
                for feature, feature_label in expanded.items():
                    available_features[feature] = filename
                    feature_roles[feature] = role
                    feature_labels[feature] = feature_label
                continue
            available_features[role] = filename
            feature_roles[role] = role
            feature_labels[role] = label_text

        standard_feature_names = list(FEATURE_FILES)
        missing_features = [
            feature
            for feature in standard_feature_names
            if feature not in available_features
        ]
        available_feature_files = set(
            available_features.values()
        )
        missing_source_files = [
            data_dir / filename
            for filename in dict.fromkeys(FEATURE_FILES.values())
            if filename not in available_feature_files
        ]
        categorical_features = [
            role
            for role in present_roles
            if role != "aspect"
            and role != "landslide_label"
            and role_types.get(role) == "categorical"
        ]
        custom_features = [
            role
            for role in present_roles
            if role_sources.get(role) == "custom"
        ]
        return {
            "available_features": available_features,
            "available_source_files": available_source_files,
            "missing_features": missing_features,
            "missing_source_files": missing_source_files,
            "available_roles": present_roles,
            "role_labels": role_labels,
            "role_types": role_types,
            "role_sources": role_sources,
            "categorical_features": categorical_features,
            "custom_features": custom_features,
            "feature_roles": feature_roles,
            "feature_labels": feature_labels,
            "label_file": label_file,
            "aspect_representation": aspect_representation,
            "has_manifest": True,
        }

    feature_files = list(dict.fromkeys(FEATURE_FILES.values()))
    available_source_files = {}
    missing_source_files = []
    for filename in feature_files:
        path = data_dir / filename
        if path.is_file():
            available_source_files[filename] = path
        else:
            missing_source_files.append(path)

    available_features = {
        name: filename
        for name, filename in FEATURE_FILES.items()
        if filename in available_source_files
    }
    missing_features = [
        name
        for name, filename in FEATURE_FILES.items()
        if filename not in available_source_files
    ]
    feature_roles = {
        name: (
            "aspect"
            if name.startswith("aspect_")
            else name
        )
        for name in available_features
    }
    role_types = {
        name: (
            "label"
            if name == "landslide_label"
            else "categorical"
            if name in {"land_use", "lithology"}
            else "continuous"
        )
        for name in available_features
    }
    label_path = data_dir / LABEL_FILE
    label_file = LABEL_FILE if label_path.is_file() else None
    return {
        "available_features": available_features,
        "available_source_files": available_source_files,
        "missing_features": missing_features,
        "missing_source_files": missing_source_files,
        "available_roles": list(
            dict.fromkeys(
                name
                for name in DIRECT_FEATURE_FILES
                if name in available_features
            )
        ),
        "role_labels": {
            name: name for name in available_features
        },
        "role_types": role_types,
        "role_sources": {
            name: "standard" for name in available_features
        },
        "categorical_features": [
            name
            for name in available_features
            if name in {"land_use", "lithology"}
        ],
        "custom_features": [],
        "feature_roles": feature_roles,
        "feature_labels": {
            name: name for name in available_features
        },
        "label_file": label_file,
        "has_manifest": False,
    }


@dataclass
class WorkflowConfig:
    # A run never infers a workspace from the application checkout. Callers
    # must supply the paths selected for the active research project.
    output_root: Path
    data_dir: Path
    model_name: str = "random_forest"
    model_parameters: dict = field(
        default_factory=lambda: {
            "n_estimators": 500,
            "min_samples_leaf": 2,
        }
    )
    seed: int = 42
    negative_ratio: float = 1.0
    negative_buffer_m: float = 0.0
    oversampling_method: str = "none"
    block_rows: int = 5
    block_cols: int = 5
    n_folds: int = 5
    excluded_features: tuple[str, ...] = DEFAULT_EXCLUDED_FEATURES
    feature_encoding_version: str = "mixed_one_hot_v1"
    calibration_method: str = "sigmoid_prior_weighted"
    classification_method: str = "quantile"
    classification_boundaries: tuple[float, ...] = ()
    class_fractions: dict[str, float] = field(
        default_factory=lambda: dict(CLASS_FRACTIONS)
    )
    chunk_rows: int = 64
    result_policy: str = "replace"

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["output_root"] = str(self.output_root)
        payload["data_dir"] = str(self.data_dir)
        availability = discover_feature_availability(self.data_dir)
        payload["available_features"] = list(
            availability["available_features"]
        )
        payload["missing_features"] = list(
            availability["missing_features"]
        )
        payload["available_roles"] = list(
            availability.get("available_roles") or []
        )
        payload["role_labels"] = dict(
            availability.get("role_labels") or {}
        )
        payload["role_types"] = dict(
            availability.get("role_types") or {}
        )
        payload["categorical_features"] = list(
            availability.get("categorical_features") or []
        )
        payload["custom_features"] = list(
            availability.get("custom_features") or []
        )
        return payload

    def validate(self) -> None:
        if not self.data_dir.exists():
            raise FileNotFoundError(f"输入目录不存在：{self.data_dir}")
        availability = discover_feature_availability(self.data_dir)
        missing_core = []
        if not availability.get("label_file"):
            missing_core.append("滑坡标签")
        if "elevation" not in availability["available_features"]:
            missing_core.append("高程")
        if "slope" not in availability["available_features"]:
            missing_core.append("坡度")
        if missing_core:
            raise FileNotFoundError(
                "研究区缺少核心因子："
                + "、".join(missing_core)
                + "。运行前必须同时具备滑坡标签、高程和坡度；"
                "标准化数据目录应为："
                f"{self.data_dir}"
            )
        usable = [
            feature
            for feature in availability["available_features"]
            if feature not in self.excluded_features
        ]
        if not usable:
            raise ValueError(
                "可用影响因子都位于 excluded_features 中，"
                "没有可用于建模的因子"
            )
        if self.seed < 0:
            raise ValueError("seed 不能为负数")
        if self.negative_ratio <= 0:
            raise ValueError("negative_ratio 必须大于 0")
        if min(self.block_rows, self.block_cols, self.n_folds) < 2:
            raise ValueError("空间块数和折数必须至少为 2")
        if self.chunk_rows < 1:
            raise ValueError("chunk_rows 必须大于 0")
        if self.classification_method not in {
            "fixed",
            "quantile",
        }:
            raise ValueError(
                "classification_method 必须是 fixed 或 quantile"
            )
        if self.classification_method == "fixed":
            boundaries = np.asarray(
                self.classification_boundaries,
                dtype=float,
            )
            if (
                boundaries.size != 4
                or not np.isfinite(boundaries).all()
                or np.any(boundaries < 0.0)
                or np.any(boundaries > 1.0)
                or np.any(np.diff(boundaries) <= 0)
            ):
                raise ValueError(
                    "fixed 分类必须提供 4 个位于 0–1 且严格递增的阈值"
                )
        if self.classification_method == "quantile":
            fraction_sum = sum(self.class_fractions.values())
            if abs(fraction_sum - 1.0) > 1e-6:
                raise ValueError(
                    "quantile 分类比例之和必须为 1，"
                    f"当前为 {fraction_sum}"
                )
        if self.result_policy not in {"replace", "reuse"}:
            raise ValueError(
                "result_policy 必须是 replace 或 reuse"
            )

