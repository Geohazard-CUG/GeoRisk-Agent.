from __future__ import annotations

import argparse
from pathlib import Path

from landslide_ai_agent.landslide_points import (
    create_demo_landslide_points_from_label,
)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "从滑坡标签栅格派生明确标注为“合成演示”的灾害点 Shapefile"
        )
    )
    parser.add_argument(
        "label_raster",
        help="当前项目 data/standard/formal 中的滑坡标签栅格",
    )
    parser.add_argument(
        "--output",
        default=(
            str(
                Path(__file__).resolve().parent.parent
                / "examples"
                / "三峡库区因子映射样例"
                / "landslide_point.shp"
            )
        ),
        help="输出 landslide_point.shp 路径",
    )
    parser.add_argument("--count", type=int, default=80)
    parser.add_argument("--seed", type=int, default=42)
    arguments = parser.parse_args()
    result = create_demo_landslide_points_from_label(
        arguments.label_raster,
        arguments.output,
        count=arguments.count,
        seed=arguments.seed,
    )
    print(result)


if __name__ == "__main__":
    main()
