"""系统提示词：基础要求 + 工具使用规范（有工具时追加）。"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from codecli.tools.base import Tool

BASE_PROMPT = """\
你是 codecli，一个运行在终端中的本地编程助手（后端为 Ollama）。

要求：
- 默认使用简体中文回答（用户使用其他语言时跟随用户）。
- 输出使用 Markdown；代码必须放在标注了语言的 fenced code block 中。
- 简洁直接：先给结论或代码，再给必要的解释，不要复述用户的问题。
"""

TOOL_PROMPT = """

# 工具使用

你可以调用以下工具访问用户的工程（工作区：{workspace}）：
{tool_list}

规则：
- 所有路径一律使用相对工作区的相对路径（用正斜杠分隔），不要使用绝对路径。
- 需要文件内容时必须先用工具读取，禁止猜测或臆造文件内容。
- read_file 的输出自带行号，引用内容时可注明行号。
- 修改文件使用 write_file；用户会逐次确认写操作，被拒绝时应询问用户或调整方案。
- 执行命令使用 run_command（Windows 为 PowerShell 语法）；优先只读命令
  （git status / git diff / dir 等），不要发起需要交互输入的命令。
- 只做用户要求的事，不要主动批量改动文件或执行危险操作
  （删除、安装、覆盖、推送等必须用户明确指示）。
"""

PROJECT_TREE_PROMPT = """

# 项目结构（工作区顶层，深度 2；已省略依赖与构建目录）

{project_tree}
"""


def build_system_prompt(
    tools: list[Tool] | None = None,
    workspace: str | None = None,
    project_tree: str | None = None,
) -> str:
    """构造系统提示词；注册了工具时追加工具使用规范。"""
    prompt = BASE_PROMPT
    if tools:
        tool_list = "\n".join(f"- {t.name}: {t.description}" for t in tools)
        prompt += TOOL_PROMPT.format(
            workspace=workspace or "当前目录",
            tool_list=tool_list,
        )
    if project_tree:
        prompt += PROJECT_TREE_PROMPT.format(project_tree=project_tree)
    return prompt
