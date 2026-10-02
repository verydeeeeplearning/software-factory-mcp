"""Run against the real stdio MCP process, using the official SDK client."""
import argparse
import asyncio
import json
from pathlib import Path

from mcp import Client, StdioServerParameters


async def smoke(config: Path, executable: str):
    async with Client(StdioServerParameters(command=executable, args=["--config", str(config.resolve())])) as client:
        tools = await client.list_tools()
        names = [tool.name for tool in tools.tools]
        assert len(names) == 7 and len(set(names)) == 7, names
        result = await client.call_tool("factory_doctor", {})
        content = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
        if content is None:
            content = json.loads(result.content[0].text)
        assert content["status"] in {"READY", "DEVELOPMENT"}, content
        print(json.dumps({"tools": names, "doctor": content}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--executable", default="factory-mcp")
    args = parser.parse_args()
    asyncio.run(smoke(args.config, args.executable))
