"""工具层单元测试：沙箱 + 5 个文件工具。"""
from __future__ import annotations

import pytest

from codecli.tools import Sandbox, ToolContext, ToolError, default_tools

TOOLS = {tool.name: tool for tool in default_tools()}


@pytest.fixture
def sandbox(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "hello.txt").write_text("hello line1\nline2\nline3\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("print('hello world')\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "noise.py").write_text("noise\n", encoding="utf-8")
    return Sandbox(tmp_path)


# --------------------------------------------------------------------- 沙箱


def test_sandbox_rejects_escape(sandbox, tmp_path):
    outside = tmp_path.parent / "codecli_outside.txt"
    outside.write_text("x", encoding="utf-8")
    with pytest.raises(ToolError):
        sandbox.resolve("../codecli_outside.txt")
    with pytest.raises(ToolError):
        sandbox.resolve(str(outside))
    with pytest.raises(ToolError):
        sandbox.resolve("")


def test_sandbox_accepts_inside(sandbox, tmp_path):
    assert sandbox.resolve("hello.txt").name == "hello.txt"
    assert sandbox.resolve("sub/../hello.txt").name == "hello.txt"
    assert sandbox.resolve(".") == sandbox.root
    inside_abs = str(tmp_path / "sub" / ".." / "hello.txt")
    assert sandbox.resolve(inside_abs).name == "hello.txt"


# --------------------------------------------------------------------- read_file


async def test_read_file_with_line_numbers(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["read_file"].run({"path": "hello.txt"}, ctx)
    assert result.ok
    assert "line1" in result.output
    assert "1" in result.output  # 行号存在


async def test_read_file_offset_limit(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["read_file"].run(
        {"path": "hello.txt", "offset": 2, "limit": 1}, ctx
    )
    assert result.ok
    assert "line2" in result.output
    assert "line1" not in result.output


async def test_read_file_errors(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    assert not (await TOOLS["read_file"].run({"path": "missing.txt"}, ctx)).ok
    assert not (await TOOLS["read_file"].run({"path": "sub"}, ctx)).ok
    binary = sandbox.root / "bin.dat"
    binary.write_bytes(b"\x00\x01\x02")
    assert not (await TOOLS["read_file"].run({"path": "bin.dat"}, ctx)).ok
    with pytest.raises(ToolError):
        await TOOLS["read_file"].run({"path": 123}, ctx)


# --------------------------------------------------------------------- write_file


async def test_write_file_creates(sandbox, tmp_path):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["write_file"].run(
        {"path": "sub/new.txt", "content": "abc"}, ctx
    )
    assert result.ok
    assert (tmp_path / "sub" / "new.txt").read_text(encoding="utf-8") == "abc"


async def test_write_file_overwrites(sandbox, tmp_path):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["write_file"].run(
        {"path": "hello.txt", "content": "replaced"}, ctx
    )
    assert result.ok
    assert "覆盖" in result.output
    assert (tmp_path / "hello.txt").read_text(encoding="utf-8") == "replaced"


async def test_write_file_requires_approval_flag():
    assert TOOLS["write_file"].requires_approval is True
    assert TOOLS["read_file"].requires_approval is False


# --------------------------------------------------------------------- list_dir


async def test_list_dir(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["list_dir"].run({"path": "."}, ctx)
    assert result.ok
    lines = result.output.splitlines()
    assert "sub/" in lines
    assert "src/" in lines
    assert "hello.txt" in lines
    # 目录排在文件前
    assert lines.index("sub/") < lines.index("hello.txt")


async def test_list_dir_errors(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    assert not (await TOOLS["list_dir"].run({"path": "hello.txt"}, ctx)).ok
    assert not (await TOOLS["list_dir"].run({"path": "missing"}, ctx)).ok


# --------------------------------------------------------------------- glob


async def test_glob_filters_noise(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["glob"].run({"pattern": "**/*.py"}, ctx)
    assert result.ok
    assert "src/app.py" in result.output
    assert ".git" not in result.output  # 噪声目录被过滤


async def test_glob_no_match(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["glob"].run({"pattern": "**/*.rs"}, ctx)
    assert result.ok
    assert "无匹配" in result.output


# --------------------------------------------------------------------- grep


async def test_grep_finds_matches(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["grep"].run({"pattern": "hello"}, ctx)
    assert result.ok
    assert "src/app.py:1:" in result.output
    assert "hello world" in result.output


async def test_grep_include_filter(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    result = await TOOLS["grep"].run({"pattern": "hello", "include": "*.txt"}, ctx)
    assert result.ok
    assert "hello.txt:1:" in result.output
    assert "app.py" not in result.output


async def test_grep_invalid_regex(sandbox):
    ctx = ToolContext(sandbox=sandbox)
    with pytest.raises(ToolError):
        await TOOLS["grep"].run({"pattern": "("}, ctx)


# --------------------------------------------------------------------- 注册表


def test_registry_schemas():
    from codecli.tools import ToolRegistry

    registry = ToolRegistry()
    for tool in default_tools():
        registry.register(tool)
    schemas = registry.schemas()
    assert len(schemas) == 6
    for schema in schemas:
        assert schema["type"] == "function"
        assert schema["function"]["name"]
        assert schema["function"]["parameters"]["type"] == "object"
    names = {s["function"]["name"] for s in schemas}
    assert names == {
        "read_file",
        "write_file",
        "list_dir",
        "glob",
        "grep",
        "run_command",
    }
