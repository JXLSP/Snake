"""ThinkFilter 单元测试。

注意：测试中的思考标签通过拼接构造，避免源码里出现字面量标签。
"""
from codecli.agent.thinking import ThinkFilter

OPEN = "<" + "think" + ">"
CLOSE = "<" + "/think" + ">"


def feed_all(text: str, size: int = 3) -> list[tuple[bool, str]]:
    """按固定块大小模拟流式输入。"""
    f = ThinkFilter()
    events: list[tuple[bool, str]] = []
    for i in range(0, len(text), size):
        events += f.feed(text[i : i + size])
    events += f.flush()
    return events


def _join(events: list[tuple[bool, str]], thinking: bool) -> str:
    return "".join(t for is_t, t in events if is_t == thinking)


def test_plain_text_passthrough() -> None:
    events = feed_all("你好，世界")
    assert _join(events, True) == ""
    assert _join(events, False) == "你好，世界"


def test_think_block_routed() -> None:
    events = feed_all(OPEN + "我在思考" + CLOSE + "答案是 42")
    assert _join(events, True) == "我在思考"
    assert _join(events, False) == "答案是 42"
    assert events[0][0] is True


def test_tag_split_across_chunks() -> None:
    # 逐字符喂入：标签必然被拆到不同 chunk
    events = feed_all("a" + OPEN + "t" + CLOSE + "c", size=1)
    assert _join(events, False) == "ac"
    assert _join(events, True) == "t"


def test_partial_tag_at_end_flushed_as_text() -> None:
    f = ThinkFilter()
    events = f.feed("结尾是半个标签" + OPEN[:4])
    events += f.flush()
    assert _join(events, False) == "结尾是半个标签" + OPEN[:4]
    assert _join(events, True) == ""


def test_partial_tag_completed_in_next_chunk() -> None:
    f = ThinkFilter()
    events = f.feed("前" + OPEN[:4])
    events += f.feed(OPEN[4:] + "中" + CLOSE[:5])
    events += f.feed(CLOSE[5:] + "后")
    events += f.flush()
    assert _join(events, True) == "中"
    assert _join(events, False) == "前后"
