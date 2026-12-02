# codecli 落地方案与开发计划

> 目标：一个 Claude Code 风格的终端 AI 编码助手 —— Textual TUI + Ollama 本地推理。
> 本文档是开发基准：架构决策、里程碑、验收标准均以此为准，随进度更新。

**当前进度：M0–M7 ✅（M0–M5 2026-11-26，M6–M7 2026-11-27）—— MVP 全部完成，正式结项（提前 3 周）。结项后迭代：v0.9.0（2026-11-29）新增 `/models` 交互式选模弹窗。后续按第 10 节 v2 方向演进。**

## 1. 环境事实（已确认）

| 项 | 值 | 影响 |
|---|---|---|
| 包管理 | uv 0.10.6 | ✅ uv 管理项目与依赖 |
| 本地推理 | Ollama 0.40.17 | ✅ 支持 OpenAI 兼容 API（`:11434/v1`）与原生 tools |
| Python | 3.13.3（项目 `.venv`） | |
| TUI 框架 | Textual 8.2.8 | |
| GPU | GT 1030（仅 2GB 显存） | 大模型无法放 GPU，走 **CPU 推理** |
| 内存 | 32GB | CPU 跑 3B–8B 量化模型可行，速度偏慢（约 5–15 tok/s） |
| 已有本地模型 | qwen3.5:0.8b、llama3.2:1b、qwen3:0.6b、bge-m3 | 前三个（支持 function calling）作开发调试；bge-m3 留作后续 RAG |

## 2. 目标与范围

**MVP（对标 Claude Code 核心体验）：**

1. 多轮对话 + 流式输出（Markdown 渲染、代码高亮）
2. Agent 工具调用（完整工具集）：
   - 只读：`read_file` / `list_dir` / `glob` / `grep`
   - 写入：`write_file` / `edit_file`（写前确认）
   - 执行：`run_command`（PowerShell，每次确认，超时与输出截断）
3. 权限确认机制：写入/命令执行前弹窗 allow / deny / always-allow
4. 会话持久化（SQLite）+ `/resume` 恢复
5. 模型切换（`/model`）、配置文件（TOML）
6. 上下文管理：token 估算、历史裁剪与摘要、项目结构注入 system prompt

**明确不做（v1）：** 多 agent 协作、图形界面、云端账号体系、RAG 知识库（列入 v2 演进）。

## 3. 技术选型

| 项 | 选择 | 理由 |
|---|---|---|
| 包管理 | `uv init --package`，src 布局 | 锁定依赖、`uv run` / `uvx` 直接运行 |
| TUI | Textual + Rich | 组件化、异步友好、Markdown widget、快照测试 |
| LLM 接入 | **OpenAI 兼容协议**（`openai` SDK，`base_url=http://localhost:11434/v1`） | Ollama 原生支持；将来切云端（DeepSeek/Qwen）只改 base_url |
| 模型列表/健康检查 | Ollama 原生 `/api/tags` | 检测服务是否启动、列出本地模型 |
| 工具协议 | 模型原生 function calling（Ollama `tools` 参数）为主，**ReAct 文本协议降级**（针对不支持 tools 的小模型） | qwen3 / llama3.2 系列支持 |
| 持久化 | SQLite（标准库 `sqlite3`） | 会话/消息/工具调用记录，零依赖 |
| 配置 | `~/.codecli/config.toml`（`CODECLI_HOME` 可改）+ pyproject | 模型、工具白名单、主题 |
| 测试 | pytest + pytest-asyncio + textual `run_test` | 无头冒烟 + 快照 |

## 4. 架构与数据流

```
用户输入
   │
   ▼
AgentLoop (asyncio task, 不阻塞 UI)
   │  messages + tools(JSON Schema)
   ▼
Provider ──► Ollama (OpenAI 兼容 /v1, stream=True)
   │  增量 token
   ▼
TUI 流式渲染 (Textual message)
   │
   ├─ 纯文本回复 ──► 结束，等待下一轮
   │
   └─ tool_calls ──► 解析 ──► 权限确认弹窗
                        │ allow
                        ▼
                  ToolRegistry 执行（沙箱约束）
                        │
                        ▼
              结果 append 进 messages ──► 回到 AgentLoop 继续调用模型
```

**分层职责：**

| 层 | 模块 | 职责 |
|---|---|---|
| UI | `app.py` / `ui/` | 渲染、交互、确认弹窗；不含业务逻辑 |
| Agent | `agent/loop.py` `agent/context.py` `agent/prompts.py` | 对话循环、上下文裁剪、系统提示词 |
| Provider | `providers/base.py` `providers/ollama.py` | LLM 抽象与实现，可替换 |
| Tools | `tools/base.py` `tools/fs.py` `tools/shell.py` | 工具协议（name/desc/JSON Schema/async run）与实现 |
| Storage | `storage/sessions.py` | SQLite 会话持久化 |

## 5. 项目结构（目标形态）

```
（仓库根）                    # 2026-11-27 起项目直接位于仓库根（原 codecli/ 子目录上提）
├── pyproject.toml          # [project.scripts] codecli = "codecli.app:main"
├── docs/PLAN.md            # 本文档
├── src/codecli/
│   ├── app.py              # Textual App 入口（M0 已建）
│   ├── config.py           # 配置加载与默认值
│   ├── ui/
│   │   ├── chat.py         # 主屏：消息流 + 输入 + 状态栏
│   │   ├── widgets.py      # 消息气泡 / 工具卡片(可折叠) / 确认弹窗
│   │   └── styles.tcss
│   ├── agent/
│   │   ├── loop.py         # Agent 主循环
│   │   ├── context.py      # token 估算、裁剪、摘要
│   │   └── prompts.py      # 系统提示词
│   ├── providers/
│   │   ├── base.py         # BaseProvider 抽象
│   │   └── ollama.py       # OpenAI 兼容实现 + /api/tags
│   ├── tools/
│   │   ├── base.py         # Tool 协议
│   │   ├── fs.py           # read_file/write_file/list_dir/glob/grep
│   │   └── shell.py        # run_command
│   └── storage/sessions.py
└── tests/
```

## 6. 模型策略（受 2GB 显存约束）

| 场景 | 模型 | 说明 |
|---|---|---|
| 开发/调试/CI | `qwen3.5:0.8b` 或 `llama3.2:1b` | 已就位，速度快，验证协议正确性 |
| 日常自用 | `ollama pull qwen2.5-coder:3b`（或 `qwen3:4b`） | CPU 可跑，工具调用质量明显更好 |
| 质量优先 | 8B 档（CPU，慢）或云端 API | 云端只需改 `base_url`，M4 后支持 |

> M2 实测（2026-11-26）：**qwen3.5:0.8b 原生 tool_calls 稳定可用**（集成测试 3/3 通过）；
> llama3.2:1b 偶发把参数包进 `function/parameters` 信封（AgentLoop 已做解包兼容）或直接以文本输出调用意图。3B 档验收仍更可靠。

## 7. 安全设计

- **路径沙箱**：文件工具限制在启动时的工作目录内，拒绝 `..` 逃逸与绝对路径越界
- **写前确认**：`write_file` / `edit_file` 弹确认框（可 always-allow，写入白名单）
- **命令确认**：`run_command` 每次确认（除非命令前缀在白名单，如 `git status`）
- **命令防护**：超时（默认 30s）、输出截断（如 10000 字符）、异步执行不阻塞 UI
- **密钥不落盘**：云端 API key 存环境变量或用户配置文件（0600）

## 8. 开发计划（全职，2026-11-30 → 12-18，约 15 人日）

| 里程碑 | 日期 | 人日 | 交付物 | 验收标准 |
|---|---|---|---|---|
| **M0** 脚手架 | ✅ 11/26 完成 | 0.5 | uv 项目 + Textual 骨架 + 冒烟测试 | `uv run pytest` 绿；`uv run codecli` 起 TUI |
| **M1** 流式聊天 | ✅ 11/26 完成 | 2 | Provider(OpenAI 兼容/流式)、Markdown 渲染、多轮对话、ollama 未启动的友好报错 | 与本地模型流式对话；渲染不卡 UI；Ctrl 中断生成 |
| **M2** 工具框架+文件工具 | ✅ 11/26 完成 | 3 | Tool 注册表/JSON Schema、AgentLoop 解析 tool_calls、5 个文件工具、路径沙箱、写前确认弹窗（ReAct 降级顺延：原生 tools 实测可用） | 让模型“读 X 文件并总结”能正确调用工具并回答；写文件必须经过确认 ✅ |
| **M3** 命令执行 | ✅ 11/26 完成 | 2 | `run_command`（PowerShell/超时/截断）、确认与白名单（会话内 always-allow + `CODECLI_CMD_WHITELIST`）、工具卡片折叠展示 | 模型能跑命令并依据输出继续推理；拒绝未确认命令 ✅ |
| **M4** 会话与配置 | ✅ 11/26 完成 | 2 | SQLite 持久化（`storage/sessions.py`）、`/resume`、`~/.codecli/config.toml`、`/model` 随会话持久化 | 重启后恢复会话 ✅；切换模型立即生效 ✅ |
| **M5** 上下文管理 | ✅ 11/26 完成 | 2 | token 估算（`agent/context.py`）、历史按轮裁剪+摘要、项目树注入 system prompt、状态栏 token 用量（真实 usage）、`context_window` 可配置 | 长会话不超窗 ✅；token 用量显示在状态栏 ✅ |
| **M6** 体验打磨 | ✅ 11/27 完成 | 2 | ↑/↓ 输入历史（持久化 `~/.codecli/history`）、PgUp/PgDn 滚动 + 智能跟随（上翻不强制拉底）、`/theme` 主题（21 款内置，config/env 可持久）、`/retry` 回滚重发（内存 + SQLite + 界面三处同步）、Ollama 掉线自动重连（5s 循环）、`/help` 全量帮助 | 102 单测 + 3 集成全绿；顺滑度以日常自用 dogfood 持续观察 |
| **M7** 测试与发布 | ✅ 11/27 完成 | 1.5 | 4 张 SVG 界面快照（pytest-textual-snapshot；确定性修复：conftest 固定 SVG unique_id + 关闭头部时钟）、`--version` / `python -m codecli` 入口、`uv build` 打包验证（styles.tcss 与入口脚本齐备）、README 收尾 | `uvx --from . codecli` 一键运行 ✅；108 单测 + 4 快照 + 3 集成全绿 |
| 缓冲 | ✅ 未动用（提前完成） | 0.5 | 验收、修尾巴 | 全量回归已随 M7 收尾跑通，结项 |

里程碑依赖：M0→M1→M2→M3 为主干；M4/M5 可与 M6 并行调整。

> **M5 探测结论（2026-11-26，qwen3.5:0.8b / ollama 0.40.17）**：OpenAI 兼容层
> 的服务端有效窗口固定为 **4096**，`num_ctx` / `options` 均被静默忽略
> （13K token 请求实测 prompt_tokens 封顶 4079，头部被截断），模型标称的
> 262K 上下文长度不可用；因此客户端必须自行裁剪预算（`agent/context.py`）。
> `stream_options={"include_usage": True}` 可用，流末尾给出真实 token 数。
> 若环境变量 `OLLAMA_CONTEXT_LENGTH` 后续被服务端采纳，可在配置里调大
> `context_window`。

## 9. 风险与对策

| 风险 | 概率 | 对策 |
|---|---|---|
| 小模型（≤1B）工具调用质量差 | 高 | 提示词内置 few-shot 工具示例；验收用 3B 档；ReAct 降级路径 |
| CPU 推理慢导致体验差 | 高 | 流式渲染降低等待感；状态栏实时 tok/s；推荐 3B 量化；预留云端切换 |
| 小上下文窗口 | 中 | M5 裁剪+摘要；只注入相关文件片段而非全文 |
| Windows shell / 编码差异 | 中 | 统一 UTF-8；PowerShell 执行；输出截断 |
| Textual 学习曲线 | 低 | 先用官方组件（RichLog/Input/ModalScreen），不自造复杂控件 |
| `openai` SDK 与 Ollama 兼容层偶发差异 | 低 | Provider 抽象隔离，必要时切 ollama 原生 SDK |

## 10. v2 演进方向（暂不排期）

- 云端 Provider（DeepSeek / Qwen / 任意 base_url + API key）
- bge-m3 代码库 RAG 检索（本地已有嵌入模型）
- `/commands` 斜杠命令扩展体系、会话导出 Markdown
- MCP 工具生态接入
- 多会话侧边栏、git 集成（自动 commit 检查点）
