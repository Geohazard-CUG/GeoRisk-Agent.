from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


TASK_TABULAR_CLASSIFICATION = "tabular_classification"
TASK_RASTER_INSTANCE_SEGMENTATION = "raster_instance_segmentation"


@dataclass(frozen=True)
class ModelDefinition:
    model_id: str
    display_name: str
    task_type: str
    input_kind: str
    output_kind: str
    factory: Callable[..., Any] | None
    dependency: str | None = None
    supports_probability: bool = False
    supports_feature_importance: bool = False
    calibration_supported: bool = False
    metadata: dict = field(default_factory=dict)

    @property
    def available(self) -> bool:
        if self.factory is None:
            return False
        if not self.dependency:
            return True

        import importlib.util

        return importlib.util.find_spec(self.dependency) is not None


class RasterInstanceSegmentationAdapter(ABC):
    """Contract reserved for future instance-segmentation models.

    Such a model consumes image patches and returns object masks, class
    probabilities, bounding boxes, and object-level confidence scores. It does
    not use the tabular per-pixel probability calibration path.
    """

    model_id: str

    @abstractmethod
    def predict_instances(self, raster_patch: Any) -> list[dict]:
        raise NotImplementedError
