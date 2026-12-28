from __future__ import annotations

import importlib
import importlib.util
from typing import Any

import numpy as np

from .base import (
    TASK_RASTER_INSTANCE_SEGMENTATION,
    TASK_TABULAR_CLASSIFICATION,
    ModelDefinition,
)


def _random_forest_factory(
    seed: int,
    parameters: dict,
    categorical_features: tuple[str, ...] | None = None,
) -> Any:
    from sklearn.ensemble import RandomForestClassifier

    return RandomForestClassifier(
        n_estimators=int(parameters.get("n_estimators", 500)),
        min_samples_leaf=int(parameters.get("min_samples_leaf", 2)),
        class_weight=parameters.get(
            "class_weight",
            "balanced_subsample",
        ),
        max_features=parameters.get("max_features", "sqrt"),
        random_state=seed,
        n_jobs=int(parameters.get("n_jobs", -1)),
    )


def _logistic_regression_factory(
    seed: int,
    parameters: dict,
    categorical_features: tuple[str, ...] | None = None,
) -> Any:
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import Pipeline

    from .preprocessing import MixedFeaturePreprocessor

    return Pipeline(
        [
            (
                "preprocess",
                MixedFeaturePreprocessor(
                    categorical_features=(
                        tuple(categorical_features)
                        if categorical_features is not None
                        else (
                            "land_use",
                            "lithology",
                        )
                    )
                ),
            ),
            (
                "classifier",
                LogisticRegression(
                    C=float(parameters.get("C", 1.0)),
                    class_weight=parameters.get("class_weight", None),
                    max_iter=int(parameters.get("max_iter", 2000)),
                    random_state=seed,
                ),
            ),
        ]
    )


def _xgboost_factory(
    seed: int,
    parameters: dict,
    categorical_features: tuple[str, ...] | None = None,
) -> Any:
    if importlib.util.find_spec("xgboost") is None:
        raise RuntimeError(
            "当前环境未安装 xgboost，请先安装后再选择该模型"
        )

    from xgboost import XGBClassifier

    return XGBClassifier(
        n_estimators=int(parameters.get("n_estimators", 500)),
        max_depth=int(parameters.get("max_depth", 6)),
        learning_rate=float(parameters.get("learning_rate", 0.05)),
        subsample=float(parameters.get("subsample", 0.9)),
        colsample_bytree=float(
            parameters.get("colsample_bytree", 0.9)
        ),
        objective="binary:logistic",
        eval_metric="logloss",
        random_state=seed,
        n_jobs=int(parameters.get("n_jobs", -1)),
    )


def _mlp_factory(
    seed: int,
    parameters: dict,
    categorical_features: tuple[str, ...] | None = None,
) -> Any:
    from sklearn.neural_network import MLPClassifier
    from sklearn.pipeline import Pipeline

    from .preprocessing import MixedFeaturePreprocessor

    hidden = parameters.get("hidden_layer_sizes", (64, 32))
    if isinstance(hidden, list):
        hidden = tuple(int(x) for x in hidden)
    return Pipeline(
        [
            (
                "preprocess",
                MixedFeaturePreprocessor(
                    categorical_features=(
                        tuple(categorical_features)
                        if categorical_features is not None
                        else ("land_use", "lithology")
                    )
                ),
            ),
            (
                "classifier",
                MLPClassifier(
                    hidden_layer_sizes=hidden,
                    alpha=float(parameters.get("alpha", 1e-3)),
                    max_iter=int(parameters.get("max_iter", 400)),
                    early_stopping=bool(parameters.get("early_stopping", False)),
                    random_state=seed,
                ),
            ),
        ]
    )


_MODELS = {
    "random_forest": ModelDefinition(
        model_id="random_forest",
        display_name="随机森林",
        task_type=TASK_TABULAR_CLASSIFICATION,
        input_kind="tabular_features",
        output_kind="pixel_probability",
        factory=_random_forest_factory,
        supports_probability=True,
        supports_feature_importance=True,
        calibration_supported=True,
    ),
    "logistic_regression": ModelDefinition(
        model_id="logistic_regression",
        display_name="逻辑回归",
        task_type=TASK_TABULAR_CLASSIFICATION,
        input_kind="tabular_features",
        output_kind="pixel_probability",
        factory=_logistic_regression_factory,
        supports_probability=True,
        supports_feature_importance=True,
        calibration_supported=True,
        metadata={
            "categorical_features": ["land_use", "lithology"],
            "categorical_encoding": "one_hot",
            "aspect_encoding": "sin_cos_flat_or_continuous",
        },
    ),
    "xgboost": ModelDefinition(
        model_id="xgboost",
        display_name="XGBoost",
        task_type=TASK_TABULAR_CLASSIFICATION,
        input_kind="tabular_features",
        output_kind="pixel_probability",
        factory=_xgboost_factory,
        dependency="xgboost",
        supports_probability=True,
        supports_feature_importance=True,
        calibration_supported=True,
    ),
    "mlp": ModelDefinition(
        model_id="mlp",
        display_name="多层感知机 (MLP)",
        task_type=TASK_TABULAR_CLASSIFICATION,
        input_kind="tabular_features",
        output_kind="pixel_probability",
        factory=_mlp_factory,
        supports_probability=True,
        supports_feature_importance=True,
        calibration_supported=True,
        metadata={
            "categorical_features": ["land_use", "lithology"],
            "categorical_encoding": "one_hot",
        },
    ),
    "instance_segmentation": ModelDefinition(
        model_id="instance_segmentation",
        display_name="实例分割（预留接口）",
        task_type=TASK_RASTER_INSTANCE_SEGMENTATION,
        input_kind="raster_patches",
        output_kind="object_masks_and_scores",
        factory=None,
        supports_probability=False,
        supports_feature_importance=False,
        calibration_supported=False,
        metadata={
            "status": "interface_only",
            "expected_output": [
                "masks",
                "bounding_boxes",
                "object_scores",
            ],
        },
    ),
}


def list_models(task_type: str | None = None) -> list[dict]:
    models = []
    for definition in _MODELS.values():
        if task_type and definition.task_type != task_type:
            continue
        models.append(
            {
                "model_id": definition.model_id,
                "display_name": definition.display_name,
                "task_type": definition.task_type,
                "input_kind": definition.input_kind,
                "output_kind": definition.output_kind,
                "available": definition.available,
                "dependency": definition.dependency,
                "supports_probability": definition.supports_probability,
                "calibration_supported": (
                    definition.calibration_supported
                ),
                "metadata": definition.metadata,
            }
        )
    return models


def get_model_definition(model_id: str) -> ModelDefinition:
    try:
        return _MODELS[model_id]
    except KeyError as error:
        available = ", ".join(sorted(_MODELS))
        raise ValueError(
            f"未知模型 {model_id!r}；已注册模型：{available}"
        ) from error


def register_model(
    definition: ModelDefinition,
    replace: bool = False,
) -> None:
    """Register a built-in or external model adapter factory."""
    if definition.model_id in _MODELS and not replace:
        raise ValueError(
            f"模型 {definition.model_id!r} 已注册；如需替换请显式设置 replace=True"
        )
    _MODELS[definition.model_id] = definition


def create_estimator(
    model_id: str,
    seed: int,
    parameters: dict | None = None,
    *,
    categorical_features: tuple[str, ...] | None = None,
) -> Any:
    definition = get_model_definition(model_id)
    if definition.task_type != TASK_TABULAR_CLASSIFICATION:
        raise ValueError(
            f"{model_id} 属于 {definition.task_type}，"
            "不能用于逐像元分类工作流"
        )
    if not definition.available or definition.factory is None:
        raise RuntimeError(
            f"模型 {model_id} 当前不可用，依赖：{definition.dependency}"
        )
    if categorical_features is None:
        return definition.factory(seed, parameters or {})
    return definition.factory(
        seed,
        parameters or {},
        categorical_features=tuple(categorical_features),
    )


def predict_positive_probability(model: Any, features: Any) -> np.ndarray:
    if not hasattr(model, "predict_proba"):
        raise TypeError("当前模型不支持 predict_proba，不能执行概率校准")
    probabilities = np.asarray(model.predict_proba(features))
    if probabilities.ndim != 2 or probabilities.shape[1] != 2:
        raise ValueError("模型 predict_proba 必须返回二分类概率矩阵")
    return probabilities[:, 1]


def feature_importance(model: Any, feature_names: list[str]) -> np.ndarray | None:
    if hasattr(model, "feature_importances_"):
        return np.asarray(model.feature_importances_, dtype=np.float64)

    classifier = getattr(model, "named_steps", {}).get("classifier")
    if classifier is not None and (
        hasattr(classifier, "coef_") or hasattr(classifier, "coefs_")
    ):
        if hasattr(classifier, "coef_"):
            coefficients = np.abs(
                np.asarray(classifier.coef_, dtype=np.float64)[0]
            )
        else:
            first_layer = np.asarray(classifier.coefs_[0], dtype=np.float64)
            coefficients = np.abs(first_layer).sum(axis=1)
        preprocessor = getattr(model, "named_steps", {}).get("preprocess")
        if preprocessor is None or not hasattr(
            preprocessor,
            "get_feature_names_out",
        ):
            return coefficients

        transformed_names = list(
            preprocessor.get_feature_names_out(feature_names)
        )
        if len(transformed_names) != coefficients.size:
            return None

        importances = np.zeros(len(feature_names), dtype=np.float64)
        feature_positions = {
            name: index for index, name in enumerate(feature_names)
        }
        for transformed_name, coefficient in zip(
            transformed_names,
            coefficients,
        ):
            source = _source_feature_name(
                str(transformed_name),
                feature_names,
            )
            if source in feature_positions:
                importances[feature_positions[source]] += coefficient
        return importances
    return None


def _source_feature_name(
    transformed_name: str,
    feature_names: list[str],
) -> str | None:
    for name in sorted(feature_names, key=len, reverse=True):
        if (
            transformed_name == name
            or transformed_name.startswith(f"{name}_")
        ):
            return name
    return None
