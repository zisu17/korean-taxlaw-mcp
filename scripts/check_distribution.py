"""Smoke-test the installed distribution in an isolated uv environment."""

import asyncio
import re
import shutil
import sys
import tarfile
import zipfile
from importlib.metadata import distribution
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def check_no_email(artifact: Path) -> None:
    """Reject email addresses without copying them into public CI logs."""
    pattern = re.compile(rb"[\w.+%-]+@[\w.-]+\.[a-z]{2,}\b", re.I)

    def scan(name: str, data: bytes) -> None:
        if pattern.search(name.encode()) or pattern.search(data):
            raise SystemExit("Email address detected in distribution")

    if artifact.suffix == ".whl":
        with zipfile.ZipFile(artifact) as wheel:
            for entry in wheel.infolist():
                scan(entry.filename, wheel.read(entry))
    else:
        with tarfile.open(artifact, "r:gz") as source:
            for member in source:
                if member.isfile():
                    with source.extractfile(member) as stream:
                        scan(member.name, stream.read())


async def check(version: str, artifact: Path) -> None:
    check_no_email(artifact)
    package = distribution("korean-taxlaw-mcp")
    if package.version != version:
        raise SystemExit(f"Expected {version}, installed {package.version}")
    files = {file.name for file in package.files or []}
    if not {"LICENSE", "NOTICE"} <= files:
        raise SystemExit("Missing LICENSE or NOTICE")

    command = shutil.which("korean-taxlaw-mcp", path=str(Path(sys.executable).parent))
    if not command:
        raise SystemExit("Missing console script")
    await check_server(StdioServerParameters(command=command))
    await check_server(StdioServerParameters(
        command="uvx",
        args=["--isolated", "--from", str(artifact.resolve()), "korean-taxlaw-mcp"],
    ))


async def check_server(server: StdioServerParameters) -> None:
    async with asyncio.timeout(90), stdio_client(server) as streams:
        async with ClientSession(*streams) as session:
            await session.initialize()
            tools = (await session.list_tools()).tools
            if not tools:
                raise SystemExit("Empty MCP tool list")
            print(f"{server.command}: {len(tools)} MCP tools")


if __name__ == "__main__":
    asyncio.run(check(sys.argv[1], Path(sys.argv[2])))
