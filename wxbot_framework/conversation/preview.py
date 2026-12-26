"""给对话模型看的历史预览。"""


def history_preview(text, limit):
    """长解答的结论常在末尾，保留两端并注明省略发生在预览阶段。"""
    if len(text) <= limit:
        return text
    gap = "【历史预览省略中段】"
    available = limit - len(gap)
    if available < 2:
        return text[-limit:] if limit else ""
    head = available // 2
    return text[:head] + gap + text[head - available:]
