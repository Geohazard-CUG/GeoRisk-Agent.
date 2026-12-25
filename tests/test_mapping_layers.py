import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from landslide_ai_agent.mapping import (
    _layer_source_within_root,
    release_layers_for_output_root,
)


class FakeSession:
    def __init__(self, layers):
        self.layers = [dict(layer) for layer in layers]
        self.calls = []
        self.removed = []
        self.visibility = {}

    async def call_tool(self, tool_name, arguments=None):
        arguments = arguments or {}
        self.calls.append((tool_name, arguments))
        if tool_name == "get_layers":
            payload = {
                "layers": [
                    {
                        "id": item["id"],
                        "name": item["name"],
                        "type": "raster",
                        "visible": True,
                    }
                    for item in self.layers
                ],
                "total_count": len(self.layers),
            }
        elif tool_name == "get_layer_info":
            layer = next(
                item
                for item in self.layers
                if item["id"] == arguments["layer_id"]
            )
            payload = {
                "id": layer["id"],
                "name": layer["name"],
                "source": layer["source"],
            }
        elif tool_name == "remove_layer":
            self.removed.append(arguments["layer_id"])
            payload = {"ok": True}
        elif tool_name == "set_layer_visibility":
            self.visibility[arguments["layer_id"]] = arguments[
                "visible"
            ]
            payload = {"visible": arguments["visible"]}
        else:
            payload = {}
        return SimpleNamespace(
            content=[
                SimpleNamespace(
                    text=json.dumps(payload, ensure_ascii=False)
                )
            ],
            is_error=False,
            structuredContent=None,
        )


class MappingLayerTests(unittest.TestCase):
    def test_layer_source_within_root_handles_uri_and_provider_suffix(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output_root = root / "output" / "susceptibility_test"
            inside = (
                output_root
                / "prediction"
                / "susceptibility_class.tif"
            )
            inside.parent.mkdir(parents=True)
            inside.write_bytes(b"x")
            outside = root / "input" / "river.shp"
            outside.parent.mkdir(parents=True)
            outside.write_bytes(b"x")

            self.assertTrue(
                _layer_source_within_root(str(inside), output_root)
            )
            self.assertTrue(
                _layer_source_within_root(
                    inside.as_uri(),
                    output_root,
                )
            )
            self.assertTrue(
                _layer_source_within_root(
                    f"{inside}|layername=test",
                    output_root,
                )
            )
            self.assertFalse(
                _layer_source_within_root(str(outside), output_root)
            )
            self.assertFalse(
                _layer_source_within_root(
                    "https://example.com/data.tif",
                    output_root,
                )
            )

    def test_release_layers_for_output_root_removes_only_matching(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output_root = root / "output" / "susceptibility_test"
            inside_a = (
                output_root
                / "prediction"
                / "susceptibility_class.tif"
            )
            inside_b = (
                output_root / "prediction" / "extra.tif"
            )
            inside_a.parent.mkdir(parents=True)
            inside_a.write_bytes(b"a")
            inside_b.write_bytes(b"b")
            outside = root / "input" / "elevation.tif"
            outside.parent.mkdir(parents=True)
            outside.write_bytes(b"e")
            session = FakeSession(
                [
                    {
                        "id": "layer-inside-a",
                        "name": "旧预测结果",
                        "source": str(inside_a),
                    },
                    {
                        "id": "layer-outside",
                        "name": "高程",
                        "source": str(outside),
                    },
                    {
                        "id": "layer-inside-b",
                        "name": "旧附加结果",
                        "source": inside_b.as_uri(),
                    },
                ]
            )

            removed = asyncio.run(
                release_layers_for_output_root(
                    session,
                    output_root,
                )
            )

            self.assertEqual(
                [item["id"] for item in removed],
                ["layer-inside-a", "layer-inside-b"],
            )
            self.assertEqual(
                session.removed,
                ["layer-inside-a", "layer-inside-b"],
            )
            self.assertNotIn("layer-outside", session.removed)

if __name__ == "__main__":
    unittest.main()
