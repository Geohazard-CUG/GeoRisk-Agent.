from __future__ import annotations

import numpy as np
from sklearn.base import BaseEstimator, TransformerMixin


DEFAULT_CATEGORICAL_FEATURES = (
    "land_use",
    "lithology",
)


class MixedFeaturePreprocessor(TransformerMixin, BaseEstimator):
    """Scale continuous features and one-hot encode categorical codes."""

    def __init__(
        self,
        categorical_features: tuple[str, ...] = DEFAULT_CATEGORICAL_FEATURES,
    ):
        self.categorical_features = categorical_features

    def fit(self, X, y=None):
        if not hasattr(X, "columns"):
            raise TypeError("MixedFeaturePreprocessor requires a pandas DataFrame")

        from sklearn.preprocessing import OneHotEncoder, StandardScaler

        columns = list(X.columns)
        self.feature_names_in_ = np.asarray(columns, dtype=object)
        self.categorical_features_ = [
            name for name in self.categorical_features if name in columns
        ]
        self.numeric_features_ = [
            name for name in columns if name not in self.categorical_features_
        ]

        self.numeric_scaler_ = None
        if self.numeric_features_:
            self.numeric_scaler_ = StandardScaler().fit(
                X[self.numeric_features_]
            )

        self.categorical_encoder_ = None
        if self.categorical_features_:
            self.categorical_encoder_ = OneHotEncoder(
                handle_unknown="ignore",
                sparse_output=False,
                dtype=np.float64,
            ).fit(X[self.categorical_features_])
        return self

    def transform(self, X):
        if not hasattr(X, "columns"):
            raise TypeError("MixedFeaturePreprocessor requires a pandas DataFrame")

        parts = []
        if self.numeric_features_:
            parts.append(
                self.numeric_scaler_.transform(X[self.numeric_features_])
            )
        if self.categorical_features_:
            parts.append(
                self.categorical_encoder_.transform(
                    X[self.categorical_features_]
                )
            )
        if not parts:
            raise ValueError("没有可用于预处理的特征")
        return np.hstack(parts)

    def get_feature_names_out(self, input_features=None):
        names: list[str] = list(self.numeric_features_)
        if self.categorical_encoder_ is not None:
            names.extend(
                self.categorical_encoder_.get_feature_names_out(
                    self.categorical_features_
                )
            )
        return np.asarray(names, dtype=object)

