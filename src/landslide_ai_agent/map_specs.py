from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import project as project_meta


@dataclass
class LayerSpec:
    source: str
    name: str | None = None
    style: str | dict = "context"
    opacity: float = 1.0
    z_order: int = 20
    show_in_legend: bool = True
    visible: bool = True
    provider: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, payload: dict) -> "LayerSpec":
        source = payload.get("source") or payload.get("path")
        if not source:
            raise ValueError("叠加图层缺少 source/path")
        opacity = float(payload.get("opacity", 1.0))
        if not 0.0 <= opacity <= 1.0:
            raise ValueError("图层 opacity 必须位于 0–1")
        return cls(
            source=str(source),
            name=payload.get("name"),
            style=payload.get("style", "context"),
            opacity=opacity,
            z_order=int(payload.get("z_order", 20)),
            show_in_legend=bool(
                payload.get("show_in_legend", True)
            ),
            visible=bool(payload.get("visible", True)),
            provider=payload.get("provider"),
            extra=dict(payload.get("extra", {})),
        )

    def resolve_source(self) -> Path:
        source = Path(self.source)
        if source.is_absolute():
            return source
        root = project_meta.active_project_root()
        return (root / source).resolve()

    def to_dict(self) -> dict:
        return {
            "source": str(self.resolve_source()),
            "name": self.name,
            "style": self.style,
            "opacity": self.opacity,
            "z_order": self.z_order,
            "show_in_legend": self.show_in_legend,
            "visible": self.visible,
            "provider": self.provider,
            "extra": self.extra,
        }


@dataclass
class GraticuleSpec:
    enabled: bool = True
    crs: str = "EPSG:4326"
    interval_x: float = 0.1
    interval_y: float = 0.1
    precision: int = 2
    line_color: str = "#6B7280"
    line_width: float = 0.2
    opacity: float = 0.42
    text_color: str = "#374151"
    font_size: float = 8.5

    @classmethod
    def from_dict(cls, payload: dict | None) -> "GraticuleSpec":
        payload = payload or {}
        interval_x = float(payload.get("interval_x", 0.1))
        interval_y = float(payload.get("interval_y", 0.1))
        opacity = float(payload.get("opacity", 0.42))
        if interval_x <= 0 or interval_y <= 0:
            raise ValueError("经纬网间隔必须大于 0")
        if not 0.0 <= opacity <= 1.0:
            raise ValueError("经纬网透明度必须位于 0–1")
        return cls(
            enabled=bool(payload.get("enabled", True)),
            crs=str(payload.get("crs", "EPSG:4326")),
            interval_x=interval_x,
            interval_y=interval_y,
            precision=int(payload.get("precision", 2)),
            line_color=str(payload.get("line_color", "#6B7280")),
            line_width=float(payload.get("line_width", 0.2)),
            opacity=opacity,
            text_color=str(payload.get("text_color", "#374151")),
            font_size=float(payload.get("font_size", 8.5)),
        )

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "crs": self.crs,
            "interval_x": self.interval_x,
            "interval_y": self.interval_y,
            "precision": self.precision,
            "line_color": self.line_color,
            "line_width": self.line_width,
            "opacity": self.opacity,
            "text_color": self.text_color,
            "font_size": self.font_size,
        }


def parse_layer_specs(payloads: list[dict] | None) -> list[LayerSpec]:
    return [LayerSpec.from_dict(payload) for payload in payloads or []]
