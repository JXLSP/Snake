"""处理思考型模型输出中内联的 <think>...</think> 标签。

Ollama 的 OpenAI 兼容接口通常把思考放在 delta.reasoning 扩展字段，
但部分后端/模型会把 <think> 块内联在 content 里 ——
AgentLoop 用本过滤器把两种形态统一剥离。
"""
from __future__ import annotations

THINK_OPEN = "<think>"
THINK_CLOSE = "</think>"


class ThinkFilter:
    """把流式 content 拆分为 (是否思考, 文本) 序列。

    容忍标签被切分到多个 chunk：可能构成半个标签的尾部会暂存到下一个 chunk。
    """

    def __init__(self) -> None:
        self._in_think = False
        self._hold = ""

    def feed(self, text: str) -> list[tuple[bool, str]]:
        """输入一个增量，返回若干 (is_thinking, text) 片段。"""
        events: list[tuple[bool, str]] = []
        buf = self._hold + text
        self._hold = ""
        while buf:
            tag = THINK_CLOSE if self._in_think else THINK_OPEN
            idx = buf.find(tag)
            if idx != -1:
                if buf[:idx]:
                    events.append((self._in_think, buf[:idx]))
                buf = buf[idx + len(tag) :]
                self._in_think = not self._in_think
                continue
            # 没有完整标签：留出可能构成半个标签的尾部
            keep = _partial_tag_suffix_len(buf, tag)
            if len(buf) > keep:
                events.append((self._in_think, buf[: len(buf) - keep]))
            self._hold = buf[len(buf) - keep :] if keep else ""
            buf = ""
        return events

    def flush(self) -> list[tuple[bool, str]]:
        """流结束时释放暂存内容（按当前状态）。"""
        if not self._hold:
            return []
        out = [(self._in_think, self._hold)]
        self._hold = ""
        return out


def _partial_tag_suffix_len(buf: str, tag: str) -> int:
    """buf 结尾最多多长可能是 tag 的前缀。"""
    limit = min(len(buf), len(tag) - 1)
    for k in range(limit, 0, -1):
        if tag.startswith(buf[-k:]):
            return k
    return 0
