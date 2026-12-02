"""配置：默认值 < config.toml < 环境变量。

配置与数据统一放在 CODECLI_HOME（默认 ~/.codecli）：
- config.toml：持久配置（模型、Ollama 地址、上下文窗口、主题、命令白名单）
- sessions.db：会话数据库
- history：输入历史（M6）
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOST = "http://localhost:11434"

DEFAULT_CONTEXT_WINDOW = 4096
"""默认上下文窗口（token）。

本地 Ollama 服务端实际生效窗口为 4096（探测结论：``num_ctx`` 与
``options`` 均被忽略），客户端必须据此控制请求预算；将来接云端 API
时按服务方窗口调大即可。
"""

CONTEXT_WINDOW_MIN = 1024
CONTEXT_WINDOW_MAX = 262144


def home_dir() -> Path:
    """配置/数据目录：环境变量 CODECLI_HOME 或 ~/.codecli。"""
    override = os.environ.get("CODECLI_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".codecli"


def config_path() -> Path:
    return home_dir() / "config.toml"


def db_path() -> Path:
    return home_dir() / "sessions.db"


@dataclass
class Config:
    """codecli 运行配置。"""

    ollama_host: str = DEFAULT_HOST
    """Ollama 服务地址（OpenAI 兼容接口为 {host}/v1）。"""

    model: str | None = None
    """默认模型；None 表示启动时自动选择本地第一个可用模型。"""

    context_window: int = DEFAULT_CONTEXT_WINDOW
    """上下文窗口（token）：请求历史 + system 的估算预算上限。"""

    theme: str | None = None
    """TUI 主题名（Textual 内置主题，如 textual-dark / monokai / nord）；None 用默认。"""

    command_whitelist: list[str] = field(default_factory=list)
    """命令前缀白名单（大小写不敏感前缀匹配）；命中的 run_command 免确认直接执行。"""

    db_path: Path = field(default_factory=db_path)
    """会话数据库路径。"""


def _normalize_host(value: str) -> str:
    value = value.strip()
    if value and "://" not in value:
        value = f"http://{value}"
    return value.rstrip("/")


def _section(data: dict, name: str) -> dict:
    value = data.get(name, {})
    return value if isinstance(value, dict) else {}


def _load_toml(path: Path) -> dict:
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"配置文件 {path} 语法错误：{exc}") from exc
    return data if isinstance(data, dict) else {}


def _env(name: str) -> str | None:
    """读环境变量；空字符串视为未设置。"""
    value = os.environ.get(name)
    return value if value else None


def _to_int(value: object, default: int) -> int:
    """把配置值安全转为 int；非法值回落默认并忽略。"""
    if isinstance(value, bool):  # toml 的 true/false 不是有效窗口值
        return default
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def load_config() -> Config:
    """加载配置，优先级：默认值 < config.toml < 环境变量。

    环境变量：
    - CODECLI_OLLAMA_HOST / OLLAMA_HOST：Ollama 地址
    - CODECLI_MODEL：默认模型
    - CODECLI_CONTEXT_WINDOW：上下文窗口（token，默认 4096）
    - CODECLI_THEME：TUI 主题（如 monokai / nord / textual-light）
    - CODECLI_CMD_WHITELIST：命令前缀白名单，逗号分隔（如 ``git status,dir``）
    - CODECLI_HOME：配置与数据目录（默认 ~/.codecli）
    """
    data = _load_toml(config_path())
    ollama = _section(data, "ollama")
    tools = _section(data, "tools")
    ui = _section(data, "ui")

    host = (
        _env("CODECLI_OLLAMA_HOST")
        or _env("OLLAMA_HOST")
        or ollama.get("host")
        or DEFAULT_HOST
    )
    model = _env("CODECLI_MODEL") or ollama.get("model")

    context_window = _to_int(
        _env("CODECLI_CONTEXT_WINDOW") or ollama.get("context_window"),
        DEFAULT_CONTEXT_WINDOW,
    )
    context_window = min(
        max(context_window, CONTEXT_WINDOW_MIN), CONTEXT_WINDOW_MAX
    )

    theme = _env("CODECLI_THEME") or ui.get("theme")
    theme = str(theme).strip() if theme else None

    env_whitelist = _env("CODECLI_CMD_WHITELIST")
    raw_whitelist = (
        env_whitelist.split(",")
        if env_whitelist is not None
        else tools.get("command_whitelist", [])
    )
    whitelist = [str(item).strip() for item in raw_whitelist if str(item).strip()]

    return Config(
        ollama_host=_normalize_host(str(host)),
        model=str(model) if model is not None else None,
        context_window=context_window,
        theme=theme or None,
        command_whitelist=whitelist,
        db_path=db_path(),
    )
