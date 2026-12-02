"""文件工具：read_file / write_file / list_dir / glob / grep。

安全约定：
- 所有路径经 Sandbox 解析，限制在工作区内；
- write_file 由 AgentLoop 在执行前统一走审批（requires_approval=True）。
"""
from __future__ import annotations

import asyncio
import fnmatch
import json
import re
from pathlib import Path
from typing import Any

from codecli.tools.base import Tool, ToolContext, ToolError, ToolResult

MAX_READ_BYTES = 1_000_000
DEFAULT_READ_LINES = 2000
MAX_LIST_ENTRIES = 500
MAX_GLOB_RESULTS = 200
MAX_GREP_HITS = 50
MAX_GREP_FILES = 2000
MAX_GREP_FILE_BYTES = 1_000_000
BINARY_SNIFF_SIZE = 1024

NOISE_DIRS = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    "dist",
    "build",
    ".idea",
    ".vscode",
}


def _as_str(args: dict[str, Any], key: str, *, required: bool = True) -> str:
    value = args.get(key)
    if value is None:
        if required:
            raise ToolError(f"缺少参数 {key}。")
        return ""
    if not isinstance(value, str):
        raise ToolError(f"参数 {key} 必须是字符串。")
    return value


def _as_int(args: dict[str, Any], key: str, default: int) -> int:
    value = args.get(key, default)
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ToolError(f"参数 {key} 必须是整数。") from None


def _is_binary(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            chunk = fh.read(BINARY_SNIFF_SIZE)
    except OSError:
        return True
    return b"\x00" in chunk


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _is_noise(path: Path, root: Path) -> bool:
    """过滤版本库/缓存等噪声目录中的文件。"""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    return any(part in NOISE_DIRS for part in rel.parts)


class ReadFileTool(Tool):
    name = "read_file"
    description = "读取工作区内指定路径的文本文件内容，输出带行号；长文件默认截断，可用 offset/limit 翻页。"
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区的文件路径"},
            "offset": {"type": "integer", "description": "起始行号（从 1 开始，默认 1）"},
            "limit": {"type": "integer", "description": "读取行数（默认 2000）"},
        },
        "required": ["path"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raw_path = _as_str(args, "path")
        path = ctx.sandbox.resolve(raw_path)
        rel = ctx.sandbox.relative(path)
        if not path.exists():
            return ToolResult.failure(f"文件不存在：{rel}")
        if path.is_dir():
            return ToolResult.failure(f"{rel} 是目录，请用 list_dir。")
        if _is_binary(path):
            return ToolResult.failure(f"{rel} 是二进制文件，无法读取。")
        if path.stat().st_size > MAX_READ_BYTES:
            return ToolResult.failure(
                f"{rel} 超过 {MAX_READ_BYTES // 1024}KB，请用 grep 定位相关片段。"
            )
        offset = max(1, _as_int(args, "offset", 1))
        limit = max(1, _as_int(args, "limit", DEFAULT_READ_LINES))
        lines = _read_text(path).splitlines()
        selected = lines[offset - 1 : offset - 1 + limit]
        if not selected:
            return ToolResult.failure(f"{rel} 共 {len(lines)} 行，offset 超出范围。")
        numbered = "\n".join(
            f"{no:>5} {line}" for no, line in enumerate(selected, start=offset)
        )
        shown_end = offset - 1 + len(selected)
        if shown_end < len(lines):
            numbered += f"\n…（已截断：共 {len(lines)} 行，剩余 {len(lines) - shown_end} 行，可增大 offset 后的 limit 或直接 offset 继续）"
        return ToolResult.success(numbered)


class WriteFileTool(Tool):
    name = "write_file"
    description = "将完整文本内容写入工作区内指定路径（会覆盖已有文件；执行前需用户确认）。"
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区的文件路径"},
            "content": {"type": "string", "description": "要写入的完整文件内容"},
        },
        "required": ["path", "content"],
    }
    requires_approval = True

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raw_path = _as_str(args, "path")
        content = args.get("content")
        if not isinstance(content, str):
            raise ToolError("缺少参数 content（字符串）。")
        path = ctx.sandbox.resolve(raw_path)
        rel = ctx.sandbox.relative(path)
        existed = path.exists()
        if existed and path.is_dir():
            return ToolResult.failure(f"{rel} 是已存在的目录，无法写入。")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        except OSError as exc:
            return ToolResult.failure(f"写入失败：{exc}")
        action = "覆盖" if existed else "创建"
        line_count = content.count("\n") + 1 if content else 0
        return ToolResult.success(
            f"已{action} {rel}（{len(content)} 字符 / {line_count} 行）。"
        )


class ListDirTool(Tool):
    name = "list_dir"
    description = "列出工作区内指定目录的直接子项（目录带 / 后缀，目录排在文件前）。"
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "相对工作区的目录路径（默认 .）"},
        },
        "required": [],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        raw_path = _as_str(args, "path", required=False) or "."
        path = ctx.sandbox.resolve(raw_path)
        rel = ctx.sandbox.relative(path)
        if not path.exists():
            return ToolResult.failure(f"目录不存在：{rel}")
        if not path.is_dir():
            return ToolResult.failure(f"{rel} 是文件，请用 read_file。")
        try:
            entries = sorted(
                path.iterdir(),
                key=lambda p: (p.is_file(), p.name.lower()),
            )
        except OSError as exc:
            return ToolResult.failure(f"无法列目录：{exc}")
        if not entries:
            return ToolResult.success(f"（{rel} 为空目录）")
        lines: list[str] = []
        for index, entry in enumerate(entries):
            if index >= MAX_LIST_ENTRIES:
                lines.append(f"…（共 {len(entries)} 项，仅显示前 {MAX_LIST_ENTRIES} 项）")
                break
            lines.append(entry.name + ("/" if entry.is_dir() else ""))
        return ToolResult.success("\n".join(lines))


class GlobTool(Tool):
    name = "glob"
    description = '按 glob 模式查找工作区内文件（如 "**/*.py"），自动跳过 .git 等噪声目录。'
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "glob 模式，如 **/*.py"},
            "path": {"type": "string", "description": "起始目录（默认 .）"},
        },
        "required": ["pattern"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        pattern = _as_str(args, "pattern")
        base = ctx.sandbox.resolve(_as_str(args, "path", required=False) or ".")
        if not base.is_dir():
            rel = ctx.sandbox.relative(base)
            return ToolResult.failure(f"{rel} 不是目录。")
        return await asyncio.to_thread(self._search, pattern, base, ctx)

    @staticmethod
    def _search(pattern: str, base: Path, ctx: ToolContext) -> ToolResult:
        try:
            matches = sorted(set(base.glob(pattern)))
        except (OSError, ValueError) as exc:
            return ToolResult.failure(f"glob 失败：{exc}")
        matches = [m for m in matches if not _is_noise(m, ctx.sandbox.root)]
        rels = [
            ctx.sandbox.relative(m) + ("/" if m.is_dir() else "") for m in matches
        ]
        if not rels:
            return ToolResult.success("（无匹配）")
        note = ""
        if len(rels) > MAX_GLOB_RESULTS:
            note = f"\n…（共 {len(rels)} 个，仅显示前 {MAX_GLOB_RESULTS} 个）"
            rels = rels[:MAX_GLOB_RESULTS]
        return ToolResult.success("\n".join(rels) + note)


class GrepTool(Tool):
    name = "grep"
    description = "在工作区内按正则搜索文件内容，返回 文件:行号:行 内容；可用 include 限定文件名。"
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "正则表达式"},
            "path": {"type": "string", "description": "限定搜索的目录或文件（默认 .）"},
            "include": {"type": "string", "description": "文件名 glob 过滤，如 *.py"},
        },
        "required": ["pattern"],
    }

    async def run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        pattern = _as_str(args, "pattern")
        try:
            regex = re.compile(pattern)
        except re.error as exc:
            raise ToolError(f"无效正则：{exc}") from exc
        base = ctx.sandbox.resolve(_as_str(args, "path", required=False) or ".")
        include = _as_str(args, "include", required=False)
        if not base.exists():
            rel = ctx.sandbox.relative(base)
            return ToolResult.failure(f"路径不存在：{rel}")
        return await asyncio.to_thread(self._search, regex, base, include, ctx)

    @staticmethod
    def _search(
        regex: re.Pattern[str],
        base: Path,
        include: str,
        ctx: ToolContext,
    ) -> ToolResult:
        if base.is_file():
            files = [base]
        else:
            files = [
                p
                for p in base.rglob("*")
                if p.is_file() and not _is_noise(p, ctx.sandbox.root)
            ]
            if include:
                files = [p for p in files if fnmatch.fnmatch(p.name, include)]
            if len(files) > MAX_GREP_FILES:
                files = files[:MAX_GREP_FILES]

        hits: list[str] = []
        truncated = False
        scanned = 0
        for path in files:
            if len(hits) >= MAX_GREP_HITS:
                truncated = True
                break
            try:
                if path.stat().st_size > MAX_GREP_FILE_BYTES or _is_binary(path):
                    continue
                text = _read_text(path)
            except OSError:
                continue
            scanned += 1
            rel = ctx.sandbox.relative(path)
            for lineno, line in enumerate(text.splitlines(), start=1):
                if regex.search(line):
                    hits.append(f"{rel}:{lineno}:{line.strip()[:200]}")
                    if len(hits) >= MAX_GREP_HITS:
                        truncated = True
                        break
        if not hits:
            return ToolResult.success(f"（无匹配；扫描了 {scanned} 个文件）")
        note = f"\n…（结果已达 {MAX_GREP_HITS} 条上限）" if truncated else ""
        return ToolResult.success("\n".join(hits) + note)


def dump_schema(tool: Tool) -> str:
    """调试辅助：导出工具 schema JSON。"""
    return json.dumps(
        {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
        ensure_ascii=False,
        indent=2,
    )
