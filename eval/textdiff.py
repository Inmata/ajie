"""复核录制回放的正文、分段、数字与尾句。输出仅含差异位置和判断依据。"""
from bisect import bisect_right
from difflib import SequenceMatcher
from itertools import accumulate
import re


# 只放宽常见句读。小数、带符号数字和英文词边界在放宽前另行比对。
PUNCTUATION = re.compile(r"[\s，。；、！？,.;!?]+")
NUMBERS = re.compile(r"[+＋\-−－]?(?:\d+(?:[.．]\d+)*|[.．]\d+)")
OPERATORS = re.compile(r"[+\-−－＋×*÷/／=＝≠<>≥≤±^%％∶:～~]")
WORDS = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
SENTENCE = re.compile(r"[。！？!?；;\r\n]+|(?<!\d)\.(?!\d)")


def features(text):
    compact_signs = re.sub(r"([+＋\-−－])\s+(?=[.．]?\d)", r"\1", text)
    return (PUNCTUATION.sub("", text), NUMBERS.findall(compact_signs), OPERATORS.findall(text), WORDS.findall(text))


def tail_state(reference, actual, before, after):
    # 取末条气泡里的最后完整句，气泡边界变动时仍在整段实际正文的尾部复核。
    tail = next((piece.strip() for part in reversed(reference) for piece in reversed(SENTENCE.split(part))
                 if PUNCTUATION.sub("", piece)), "")
    if not tail:
        return "unknown"
    expected = features(tail)
    if all(not suffix or body[-len(suffix):] == suffix for suffix, body in zip(expected, after)):
        if SENTENCE.sub("。", actual).rstrip("。 \t").endswith(tail):
            return "matched"
        return "layout_only"
    if before[0].startswith(after[0]) and len(after[0]) < len(before[0]):
        return "missing_or_short"
    return "changed"


def position(ends, start, stop):
    part = min(bisect_right(ends, start), len(ends) - 1)
    return dict(part=part + 1, char=start - (ends[part - 1] if part else 0) + 1, length=stop - start)


def text_comparison(item):
    reference, actual = item.get("reference"), item.get("actual")
    old = item.get("text_matches_fixture")
    if old is not None and type(old) is not bool:
        raise ValueError("原回放 text_matches_fixture 应为布尔或 null")
    for parts in (reference, actual):
        if parts is not None and (not isinstance(parts, list) or any(not isinstance(x, str) for x in parts)):
            raise ValueError("reference 和 actual 应按发送顺序提供文字数组")
    if not reference or not actual or not "".join(reference).strip() or not "".join(actual).strip():
        return dict(text_matches_fixture=old, strict_match=None, category="missing_evidence",
                    tail="unknown", review=["source_text"])
    expected, observed = "".join(reference), "".join(actual)
    before, after = features(expected), features(observed)
    reference_ends = list(accumulate(map(len, reference)))
    actual_ends = list(accumulate(map(len, actual)))
    changes = [
        dict(op=op, reference=position(reference_ends, a, b), actual=position(actual_ends, c, d))
        for op, a, b, c, d in SequenceMatcher(None, expected, observed, autojunk=False).get_opcodes()
        if op != "equal"
    ]
    if reference == actual:
        category = "identical"
    elif expected == observed:
        category = "split_only"
    elif before == after:
        category = "layout_only"
    else:
        category = "content_changed"
    tail = "matched" if expected == observed else tail_state(reference, observed, before, after)
    review = []
    if before[1] != after[1]:
        review.append("numbers")
    if before[2] != after[2]:
        review.append("operators")
    if tail != "matched":
        review.append("tail")
    if changes:
        review.append("meaning")
    return dict(text_matches_fixture=old, strict_match=expected == observed,
                whitespace_ignored_match="".join(expected.split()) == "".join(observed.split()),
                reference_parts=len(reference), actual_parts=len(actual), category=category,
                numbers_match=before[1] == after[1], operators_match=before[2] == after[2],
                tail=tail, review=review, changes=changes)
