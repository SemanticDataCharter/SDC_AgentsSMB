"""The MCP server over stdio, and the OpenClaw bridge that drives it.

Both start ``sdc-agents serve --mcp introspect`` as a subprocess, so both are
skipped where the console script is not installed beside the interpreter.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BIN = Path(sys.executable).parent
SDC_AGENTS = BIN / ("sdc-agents.exe" if os.name == "nt" else "sdc-agents")

pytestmark = pytest.mark.skipif(not SDC_AGENTS.exists(), reason="sdc-agents not installed")


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    (tmp_path / "staff.csv").write_text("badge,shift\nB-11,early\nB-12,late\n")
    (tmp_path / "sdc-agents.yaml").write_text(
        "cache:\n  root: .sdc-cache\n"
        "audit:\n  path: .sdc-cache/audit.jsonl\n"
        "output:\n  directory: out\n"
        "datasources:\n  staff:\n    type: csv\n    path: staff.csv\n"
    )
    return tmp_path


def _audit(workdir: Path) -> list[dict]:
    path = workdir / ".sdc-cache" / "audit.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


async def test_an_unknown_tool_is_an_error_result_and_is_logged(workdir, monkeypatch):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    monkeypatch.chdir(workdir)
    params = StdioServerParameters(
        command=str(SDC_AGENTS), args=["serve", "--mcp", "introspect"], cwd=str(workdir)
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            unknown = await session.call_tool("no_such_tool", {})
            known = await session.call_tool("introspect_csv", {"datasource_name": "staff"})
    assert unknown.isError is True
    assert "Unknown tool" in unknown.content[0].text
    assert known.isError is False
    refused = [r for r in _audit(workdir) if r["tool"] == "no_such_tool"]
    assert refused and refused[0]["outputs"]["status"] == "error"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_openclaw_bridge_completes_the_handshake_before_calling(workdir):
    script = workdir / "drive.mjs"
    index = (REPO / "openclaw-sdc" / "src" / "index.js").as_uri()
    script.write_text(
        f'import {{ executeTool, shutdown }} from "{index}";\n'
        'const out = await executeTool("sdc_introspect_csv", { datasource_name: "staff" });\n'
        "console.log(JSON.stringify(out));\n"
        "shutdown();\n"
        "process.exit(0);\n"
    )
    env = dict(os.environ, PATH=f"{BIN}{os.pathsep}{os.environ.get('PATH', '')}")
    done = subprocess.run(
        ["node", str(script)], cwd=workdir, env=env, capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert not out.startswith("SDC Error"), out
    assert json.loads(out)["datasource"] == "staff"
