"""config.py 测试：config.toml + 环境变量加载与覆盖。"""
from __future__ import annotations

import pytest

from codecli.config import db_path, load_config


def _set_home(tmp_path, monkeypatch):
    monkeypatch.setenv("CODECLI_HOME", str(tmp_path))


def test_defaults_when_no_file(tmp_path, monkeypatch):
    _set_home(tmp_path, monkeypatch)
    cfg = load_config()
    assert cfg.ollama_host == "http://localhost:11434"
    assert cfg.model is None
    assert cfg.command_whitelist == []
    assert cfg.context_window == 4096
    assert cfg.db_path == tmp_path / "sessions.db"
    assert not (tmp_path / "config.toml").exists()


def test_context_window_sources_and_clamp(tmp_path, monkeypatch):
    _set_home(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text(
        "[ollama]\ncontext_window = 8192", encoding="utf-8"
    )
    cfg = load_config()
    assert cfg.context_window == 8192

    # 环境变量覆盖 TOML
    monkeypatch.setenv("CODECLI_CONTEXT_WINDOW", "16384")
    assert load_config().context_window == 16384

    # 钳制到 [1024, 262144]；非法值回落默认
    monkeypatch.setenv("CODECLI_CONTEXT_WINDOW", "100")
    assert load_config().context_window == 1024
    monkeypatch.setenv("CODECLI_CONTEXT_WINDOW", "999999999")
    assert load_config().context_window == 262144
    monkeypatch.setenv("CODECLI_CONTEXT_WINDOW", "not-a-number")
    assert load_config().context_window == 4096


def test_toml_loading(tmp_path, monkeypatch):
    _set_home(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text(
        """
[ollama]
host = "http://192.168.1.10:11434"
model = "qwen3.5:0.8b"

[tools]
command_whitelist = ["git status", "dir"]
""",
        encoding="utf-8",
    )
    cfg = load_config()
    assert cfg.ollama_host == "http://192.168.1.10:11434"
    assert cfg.model == "qwen3.5:0.8b"
    assert cfg.command_whitelist == ["git status", "dir"]


def test_env_overrides_toml(tmp_path, monkeypatch):
    _set_home(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text(
        """
[ollama]
host = "http://from-file:11434"
model = "model-file"

[tools]
command_whitelist = ["a", "b"]
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("CODECLI_OLLAMA_HOST", "http://from-env:11434")
    monkeypatch.setenv("CODECLI_MODEL", "model-env")
    monkeypatch.setenv("CODECLI_CMD_WHITELIST", "x,y")
    cfg = load_config()
    assert cfg.ollama_host == "http://from-env:11434"
    assert cfg.model == "model-env"
    assert cfg.command_whitelist == ["x", "y"]


def test_host_normalization(tmp_path, monkeypatch):
    _set_home(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text(
        '[ollama]\nhost = "192.168.1.5:11434/"', encoding="utf-8"
    )
    assert load_config().ollama_host == "http://192.168.1.5:11434"


def test_broken_toml_raises_friendly_error(tmp_path, monkeypatch):
    _set_home(tmp_path, monkeypatch)
    (tmp_path / "config.toml").write_text("not [valid toml", encoding="utf-8")
    with pytest.raises(ValueError, match="语法错误"):
        load_config()


def test_db_path_follows_home(tmp_path, monkeypatch):
    _set_home(tmp_path, monkeypatch)
    assert db_path() == tmp_path / "sessions.db"


def test_theme_sources(tmp_path, monkeypatch):
    _set_home(tmp_path, monkeypatch)
    assert load_config().theme is None  # 默认不设置

    (tmp_path / "config.toml").write_text(
        '[ui]\ntheme = "monokai"', encoding="utf-8"
    )
    assert load_config().theme == "monokai"

    monkeypatch.setenv("CODECLI_THEME", "nord")  # 环境变量覆盖
    assert load_config().theme == "nord"
