"""路径沙箱：所有文件工具的路径必须落在工作区内，防路径逃逸。"""
from __future__ import annotations

from pathlib import Path

from codecli.tools.base import ToolError


class Sandbox:
    """以 root 为边界的路径解析器。"""

    def __init__(self, root: Path) -> None:
        resolved = root.expanduser().resolve()
        if not resolved.exists():
            raise ValueError(f"工作区不存在：{root}")
        if not resolved.is_dir():
            raise ValueError(f"工作区必须是目录：{root}")
        self.root = resolved

    def resolve(self, path: str) -> Path:
        """把模型给的路径解析为沙箱内绝对路径；越界抛 ToolError。

        同时接受相对路径与沙箱内的绝对路径；
        ``..``、符号链接指向外部等逃逸情形都会被拒绝。
        """
        raw = str(path or "").strip()
        if not raw:
            raise ToolError("路径为空。")
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        try:
            resolved = candidate.resolve()
        except OSError as exc:
            raise ToolError(f"路径无法解析：{exc}") from exc
        if resolved != self.root and not resolved.is_relative_to(self.root):
            raise ToolError(f"路径 {raw} 超出工作区 {self.root}。")
        return resolved

    def relative(self, target: Path) -> str:
        """绝对路径转工作区相对路径（显示用）。"""
        try:
            return target.resolve().relative_to(self.root).as_posix()
        except ValueError:
            return str(target)
