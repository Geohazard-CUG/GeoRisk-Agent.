import asyncio
import json
import shutil

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

QGIS_MCP_REPO = (
    "D:\\Users\\Lenovo\\Desktop\\QGIS_AI\\qgis-mcp-main.zip"
)

async def main():
    uvx_path = shutil.which("uvx") or "uvx"

    server_params = StdioServerParameters(
        command=uvx_path,
        args=["--from", QGIS_MCP_REPO, "qgis-mcp-server"],
    )

    print("正在连接 QGIS MCP...")

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            print("连接成功，正在读取全部工具目录...")

            result = await session.list_tools()

            inventory = []

            for tool in result.tools:
                item = {
                    "name": tool.name,
                    "description": tool.description or "",
                    "input_schema": tool.input_schema or {},
                }
                inventory.append(item)

            with open(
                "qgis_tools_inventory.json",
                "w",
                encoding="utf-8"
            ) as f:
                json.dump(
                    inventory,
                    f,
                    ensure_ascii=False,
                    indent=2
                )

            print("\n工具盘点完成！")
            print("工具总数：", len(inventory))

            print("\n工具名称清单：")
            for item in inventory:
                print("-", item["name"])

            print(
                "\n详细工具信息已保存到："
                "qgis_tools_inventory.json"
            )

if __name__ == "__main__":
    asyncio.run(main())