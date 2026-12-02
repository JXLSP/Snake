# codecli

Claude Code 风格的本地终端 AI 编码助手 —— [Textual](https://textual.textualize.io/) TUI + [Ollama](https://ollama.com/) 本地推理，`uv` 管理。

## 快速开始

> 项目就位于仓库根目录（2026-11-27 整理：原 `codecli/` 子目录上提，旧 Snake 项目已移除）。

```bash
uv sync                        # 安装依赖
uv run pytest                  # 单元/UI/快照测试（无网络依赖）
uv run pytest -m integration   # 端到端集成测试（需本地 Ollama）
uv run codecli                 # 启动 TUI
```

一键运行（免 clone 后手动建环境）：

```bash
uvx --from . codecli            # 安装并启动（项目目录内执行）
uvx --from . codecli --version  # 无终端验证安装：codecli 0.9.0
```

前置条件：本机 Ollama 已启动（`ollama serve`）且有已安装模型（`ollama list`）。

## 安装与分发

本项目发布为标准 sdist + wheel（MIT 许可，见 [LICENSE](LICENSE)），不依赖 setup.py，
打包配置全部在 `pyproject.toml`（uv_build 后端）。

**使用者：安装分发的 wheel 文件**（拿到 `codecli-<版本>-py3-none-any.whl` 后任选其一）：

```bash
pip install codecli-0.9.0-py3-none-any.whl        # 装进当前环境
uv pip install codecli-0.9.0-py3-none-any.whl     # uv 管理的环境
uv tool install codecli-0.9.0-py3-none-any.whl    # 全局命令行工具（推荐）
uvx --from codecli-0.9.0-py3-none-any.whl codecli # 不安装，临时运行一次
```

要求 Python ≥ 3.13；启动前本机需运行 Ollama（默认 `http://localhost:11434`，
可用 `CODECLI_OLLAMA_HOST` 修改）。安装后执行 `codecli` 启动，`codecli --version` 验证。

**维护者：构建发布产物**：

```bash
uv build      # 产出 dist/codecli-0.9.0.tar.gz（sdist）与 .whl（wheel）
```

发布前自检：`uvx --from dist\<wheel 文件> codecli --version`；
版本号在 `pyproject.toml` 与 `src/codecli/app.py` 各存一份，
有测试（`test_main_version_matches_pyproject`）保证两者一致——升级时同步修改。

> 将来若要正式发布到 PyPI：注意 `codecli` 名称已被占用（PyPI 名称不分大小写），
> 需先改名，再 `uv publish`；`uv.lock`、`.venv` 等本地文件不会进包。

## 测试说明

- 单元/UI 测试全用假 Provider，无需网络与 Ollama；
- 快照测试（`tests/test_snapshots.py`）用 SVG 锁定主界面视觉基线，
  界面有意变更时用 `uv run pytest tests/test_snapshots.py --snapshot-update`
  重新生成并**人工过目**后提交；
- 打包验证：`uv build`（产物在 `dist/`），`dist/` 不入库。

## 当前功能（v0.9.0）

- 与本地 Ollama 模型**流式对话**（OpenAI 兼容协议，切换云端 API 只需改地址）
- 回复 **Markdown 渲染** + 代码高亮
- 思考型模型（qwen3 系列）：思考过程折叠展示，正文与历史不混入思考内容
- 多轮对话上下文
- **Esc / Ctrl+C 中断生成**，已生成内容保留
- 斜杠命令：`/help`、`/model [名称]`（查看/切换）、`/models`（交互式选模）、`/theme [名称]`（查看/切换）、`/resume [编号]`、`/retry`、`/clear`、`/quit`
- **交互式模型选择**（`/models`，opencode 风格）：弹窗列出本地全部模型，当前模型置顶标记；输入即过滤、↑/↓ 选择、Enter 确认、Esc 取消，切换随会话持久化
- Ollama 未启动时给出友好中文提示，并在后台**每 5 秒自动重连**（连上即恢复可用）；模型不存在时提示替代方案
- **工具调用（Agent）**：模型可调用 5 个文件工具
  - 只读：`read_file`（行号 + 分页 + 截断提示）、`list_dir`、`glob`（跳过 .git/node_modules 等噪声目录）、`grep`（正则 + include 过滤）
  - 写入：`write_file` —— **执行前弹窗确认**（y 允许 / n 或 Esc 拒绝）
- **路径沙箱**：工具路径限制在工作区内，`..` 逃逸、越界绝对路径一律拒绝
- 工具调用以可折叠卡片展示（参数 + 结果，✓/✗ 状态）
- 单轮工具往返上限 8 次；中断时保留已生成内容，并为未应答的工具调用补全结果（避免悬挂的 tool_calls）
- **命令执行 `run_command`**（M3）：
  - Windows 走 PowerShell（`-NoProfile -NonInteractive`），强制 UTF-8 输出、透传退出码；其他平台走 `/bin/sh`
  - 每次执行需确认：**y 允许 / n 或 Esc 拒绝 / a 本会话总是允许**（前缀白名单）
  - 命令前缀白名单：会话内 always-allow 追加，或环境变量 `CODECLI_CMD_WHITELIST` 预置（逗号分隔）；含 `;` `|` `&` 等分隔符的命令永不白名单直通（防注入）
  - 超时默认 30s（上限 300s），超时强杀进程树（Windows `taskkill /T`）
  - stdout/stderr 合并返回，超过 10K 字符头尾截断；cwd 固定工作区根，stdin 关闭
- **会话持久化**（M4，SQLite `~/.codecli/sessions.db`）：
  - 每条消息（含工具调用与结果）实时落库；会话由第一条用户消息懒创建
  - `/resume` 列出并恢复历史会话（重启后可续聊），历史渲染回界面
  - `/clear` 开始新会话（旧会话保留，可 `/resume`）
  - `/model` 切换随会话持久化，恢复会话时沿用
- **配置文件**（`~/.codecli/config.toml`）：Ollama 地址、默认模型、命令白名单、上下文窗口；环境变量可覆盖
- **上下文管理**（M5）：
  - 状态栏实时显示 token 用量（流式结束后的真实 usage，形如 `42/4.0k tok`）
  - 历史按“轮”裁剪：接近窗口上限时早期轮次自动合并为摘要注入 system 提示词（完整历史仍保存在会话中，不丢数据）
  - 单条工具输出超过 6000 字符时只在请求中截断（保留头尾）
  - 启动时注入**项目结构树**（深度 2、跳过 .venv/node_modules 等噪声目录、目录带文件数）
  - 窗口大小可配置（`[ollama] context_window`，默认 4096，本地服务端实际生效窗口即 4096）
- **体验打磨**（M6）：
  - **↑ / ↓ 输入历史**：翻阅历史输入（草稿保护，越过末尾恢复草稿），跨重启持久化到 `~/.codecli/history`（最多 500 条，相邻去重）
  - **PgUp / PgDn 翻页滚动**消息流；生成中**向上回看不会被强制拉回底部**（回到底部后恢复自动跟随）
  - **`/theme`**：查看/切换 Textual 内置主题（monokai、nord、dracula 等 21 款）；可写入 `config.toml` 的 `[ui] theme` 或环境变量 `CODECLI_THEME` 持久生效
  - **`/retry`**：回滚并重发最后一轮 —— 失败、中断、已完成的轮次均可（后者相当于“重新生成”）；内存历史、SQLite、界面三处同步回滚
  - **自动重连**：Ollama 掉线（未启动/无模型）时状态栏提示并每 5 秒后台重试，恢复后自动选好模型继续用
- **发布就绪**（M7）：
  - `codecli --version` / `python -m codecli` 命令行入口
  - `uvx --from . codecli` 一键安装运行；`uv build` 打包（sdist + wheel，含样式资源）
  - SVG 快照测试锁定界面基线（108 单测 + 4 快照 + 3 集成全绿）

## 配置

优先级：默认值 < `config.toml` < 环境变量。

`~/.codecli/config.toml`（首次可手工创建，全部可选）：

```toml
[ollama]
host = "http://localhost:11434"
# model = "qwen3.5:0.8b"
# context_window = 4096   # 上下文窗口（token），本地 Ollama 实际生效即 4096

[tools]
command_whitelist = ["git status", "dir"]

[ui]
# theme = "monokai"     # TUI 主题（/theme 查看全部；默认 textual-dark）
```

环境变量：

| 变量 | 说明 |
|---|---|
| `CODECLI_HOME` | 配置与数据目录（默认 `~/.codecli`：config.toml + sessions.db + history） |
| `CODECLI_OLLAMA_HOST` / `OLLAMA_HOST` | Ollama 地址（默认 `http://localhost:11434`） |
| `CODECLI_MODEL` | 默认模型（不设则自动取本地第一个可用模型） |
| `CODECLI_CONTEXT_WINDOW` | 上下文窗口 token 数（默认 4096，钳制在 1024–262144） |
| `CODECLI_THEME` | TUI 主题（如 `monokai` / `nord` / `textual-light`，`/theme` 查看可用列表） |
| `CODECLI_CMD_WHITELIST` | `run_command` 前缀白名单（逗号分隔，如 `git status,dir`），命中免确认 |

## 架构

```
UI (Textual: ChatScreen/组件) ──► AgentLoop (事件流 + 工具循环) ──► Provider 抽象 ──► Ollama (/v1 OpenAI 兼容)
                                        │ tool_calls
                                        ▼
                              ToolRegistry → 沙箱内执行文件工具 / run_command（审批 + 白名单）
```

分层与模块见 [docs/PLAN.md](docs/PLAN.md)。进度：M0–M7 ✅（MVP 全部完成，2026-11-27 结项，提前 3 周）；结项后迭代：v0.9.0 新增 `/models` 交互式选模。后续见 PLAN 的 v2 演进方向。
