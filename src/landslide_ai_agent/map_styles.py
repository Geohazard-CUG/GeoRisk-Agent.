from __future__ import annotations


STYLE_PRESETS = {
    "water": {
        "geometry": "polygon",
        "fill_color": "#4FA3D1",
        "outline_color": "#1F6F9F",
        "line_width": 0.5,
        "opacity": 0.88,
        "legend_symbol": "■",
    },
    "river_line": {
        "geometry": "line",
        "line_color": "#2B86C5",
        "fill_color": "#4FA3D1",
        "outline_color": "#1F6F9F",
        "line_width": 0.8,
        "opacity": 0.95,
        "legend_symbol": "━",
    },
    "boundary": {
        "geometry": "polygon",
        "fill_color": None,
        "outline_color": "#374151",
        "line_width": 0.8,
        "opacity": 1.0,
        "legend_symbol": "□",
    },
    "road": {
        "geometry": "line",
        "line_color": "#D97706",
        "line_width": 0.6,
        "opacity": 0.9,
        "legend_symbol": "━",
    },
    "landslide_point": {
        "geometry": "point",
        "fill_color": "#B91C1C",
        "outline_color": "#7F1D1D",
        "marker_size": 2.4,
        "opacity": 0.9,
        "legend_symbol": "●",
    },
    "context": {
        "geometry": "polygon",
        "fill_color": "#94A3B8",
        "outline_color": "#475569",
        "line_width": 0.35,
        "opacity": 0.55,
        "legend_symbol": "■",
    },
    "raster_gray": {
        "style_type": "singleband_gray",
        "gradient": "black_to_white",
        "contrast": "stretch",
        "opacity": 0.7,
        "legend_symbol": "▦",
    },
    "hillshade": {
        "style_type": "hillshade",
        "azimuth": 315.0,
        "altitude": 45.0,
        "z_factor": 1.0,
        "opacity": 0.55,
        "legend_symbol": "▦",
    },
    "raster_pseudocolor": {
        "style_type": "singleband_pseudocolor",
        "color_ramp": "Viridis",
        "classes": 5,
        "classification": "quantile",
        "interpolation": "interpolated",
        "contrast": "stretch",
        "opacity": 0.7,
        "legend_symbol": "▦",
    },
}


def resolve_style(style: str | dict) -> dict:
    if isinstance(style, str):
        try:
            return dict(STYLE_PRESETS[style])
        except KeyError as error:
            names = ", ".join(sorted(STYLE_PRESETS))
            raise ValueError(
                f"未知样式预设 {style!r}；可选：{names}"
            ) from error

    preset_name = style.get("preset")
    if preset_name:
        resolved = resolve_style(str(preset_name))
    else:
        resolved = dict(STYLE_PRESETS["context"])
    resolved.update(style)
    resolved.pop("preset", None)
    return resolved


def list_style_presets() -> dict:
    return {
        name: dict(preset)
        for name, preset in STYLE_PRESETS.items()
    }
