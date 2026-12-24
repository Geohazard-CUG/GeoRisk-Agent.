
import asyncio
import shutil

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


QGIS_MCP_REPO = (
    "https://github.com/nkarasiak/qgis-mcp/"
    "archive/refs/heads/main.zip"
)

async def main():

    uvx_path = shutil.which("uvx") or "uvx"

    server_params = StdioServerParameters(
        command=uvx_path,
        args=[
            "--from",
            QGIS_MCP_REPO,
            "qgis-mcp-server"
        ],
    )

    print("正在启动 QGIS MCP Server...")

    async with stdio_client(server_params) as (read, write):

        async with ClientSession(read, write) as session:

            print("正在初始化 MCP...")
            await session.initialize()

            print("\nMCP 连接成功！")

            print("\n正在获取工具列表...")
            tools_result = await session.list_tools()

            print("工具总数：", len(tools_result.tools))

            for tool in tools_result.tools[:15]:
                print("-", tool.name)

            print("\n正在测试 QGIS Ping...")

            result = await session.call_tool(
                "ping",
                arguments={}
            )

            print("\nPing 返回结果：")

            for item in result.content:
                if hasattr(item, "text"):
                    print(item.text)

            if result.is_error:
                raise RuntimeError("QGIS Ping 执行失败")

            print("\nQGIS MCP 连接测试完成！")


if __name__ == "__main__":
    asyncio.run(main())
