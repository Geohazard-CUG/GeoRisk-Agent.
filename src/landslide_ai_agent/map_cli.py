from __future__ import annotations

import argparse
import asyncio
import json
import shutil
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from .mapping import export_susceptibility_layout


async def _run(args) -> None:
    server_params = StdioServerParameters(
        command=shutil.which("uvx") or "uvx",
        args=[
            "--from",
            args.qgis_mcp_repo,
            "qgis-mcp-server",
        ],
    )
    overlays = [
        json.loads(payload)
        for payload in args.overlay_json
    ]
    graticule = (
        json.loads(args.graticule_json)
        if args.graticule_json
        else None
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            output_root = args.output_root
            if args.project:
                from . import state_db
                from .project import open_project, set_active_project_root

                project_root = Path(args.project).expanduser().resolve()
                open_project(project_root)
                set_active_project_root(project_root)
                store = state_db.StateStore(project_root)
                store.ensure_bootstrapped()
                area = store.current_area_with_run()
                if not area or not area.get("output_root"):
                    raise RuntimeError(
                        "当前研究项目尚无已完成的易发性分析成果。"
                    )
                output_root = area["output_root"]
            result = await export_susceptibility_layout(
                session,
                output_root=output_root,
                overlays=overlays,
                graticule=graticule,
                dpi=args.dpi,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Render a landslide susceptibility map with generic overlays."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--project",
        help="研究项目目录；使用该项目最新完成的易发性成果。",
    )
    source.add_argument(
        "--output-root",
        help="一次已完成分析的成果目录。",
    )
    parser.add_argument(
        "--overlay-json",
        action="append",
        default=[],
        help=(
            "Repeatable JSON LayerSpec; relative paths resolve inside "
            "the active --project, for example "
            '\'{"source":"input/river.shp","name":"水系","style":"water"}\'.'
        ),
    )
    parser.add_argument(
        "--graticule-json",
        default=None,
        help=(
            "Optional graticule JSON, for example "
            '\'{"enabled":true,"crs":"EPSG:4326","interval_x":0.1}\'.'
        ),
    )
    parser.add_argument(
        "--qgis-mcp-repo",
        default=(
            "D:\\Users\\Lenovo\\Desktop\\QGIS_AI\\"
            "qgis-mcp-main.zip"
        ),
    )
    parser.add_argument("--dpi", type=int, default=300)
    args = parser.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
