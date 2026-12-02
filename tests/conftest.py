"""测试公共夹具。

自动把 CODECLI_HOME 指向临时目录，确保测试永不触碰真实 ~/.codecli。
"""
from __future__ import annotations

from pathlib import Path

import pytest
import rich.console


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "codecli-home"
    monkeypatch.setenv("CODECLI_HOME", str(home))
    return home


@pytest.fixture(autouse=True)
def _deterministic_svg_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """快照测试确定性：固定 SVG 的 unique_id。

    Rich 默认用内容 adler32 哈希当 CSS 前缀（terminal-<数字>），
    渲染段 repr 的细微差异会让前缀变化导致快照误报；
    固定为常量后 SVG 输出完全确定（可见内容本就确定）。
    """

    _orig_export_svg = rich.console.Console.export_svg

    def export_svg(self, *, unique_id=None, **kwargs):
        return _orig_export_svg(self, unique_id="codecli", **kwargs)

    monkeypatch.setattr(rich.console.Console, "export_svg", export_svg)
