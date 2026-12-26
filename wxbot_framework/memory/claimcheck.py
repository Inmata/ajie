"""授权限定到原话中的明确分句。引用、否定和已撤回的片段不补成肯定事实。"""
from __future__ import annotations

import re

from .quiet import learning_limits, norm

_REFUSE = re.compile(r'不(?:是(?:要|让|叫你)|让|要|准|希望|能|许).{0,8}(?:记|恢复|写|存)|别.{0,8}(?:记|恢复|写入)|已经(?:删除|忘记)|不是.{0,8}授权|do not remember',re.I)
_GRANT = re.compile(r'(?:请|允许|可以|同意|单独|另外|麻烦|帮我|帮忙|给我|值得).{0,4}(?:记下|记住|记入|记录|写入|存下|收录|记(?=[：:，,。；;\s]|$))|(?:^|[。；;，,：:\s])(?:另.{0,2})?记(?:下|住|一下|好)(?:来|我|这|[：:\s])|(?:请记|please remember)',re.I)
_QUOTES = re.compile(r'“[^”]*”|「[^」]*」|『[^』]*』|"[^"]*"|‘[^’]*’')
_META = re.compile(r'引[用述]|转[发述]|据说|听说|传闻|小道消息|台词|玩笑|假设|打比方|示例|样例|演示句|剧本|段子|草案|草稿|虚构|撤回|撤销|作废|不作数|没定|未定|没确认|不.{0,3}算数|不代表|别.{0,4}当真|已取消|取消了|瞎[编说]|被否决|不是事实|别.{0,5}算.{0,8}(?:证据|确认)')
_DUBIOUS = re.compile(r'要是|倘若|假如|前提是|才会|说不准|没有.{0,3}(?:送过|交过|用过|试过)|没.{0,1}(?:送过|交过|用过|试过)|会不会|有没有|是不是|能不能|要不要|怎么|多少|[哪啥]|是否|也许|如果|[?？]|我以为|我猜|可能|好像')
_GRANTONLY = re.compile(r'(?:记|记住|记一下|记下|记录|存下|收录|写入|remember)[好来下]?(?:这一条|这件事|这个)?[：:\s]*$',re.I)
_BACK_REFERENCE = re.compile(
    r"(?:这(?:个|条|件)?(?:是)?(?:个|我的|一件)?(?:新)?(?:习惯|偏好|安排|事实|事))[,，]?"
    r"(?:请你|请|麻烦你)?(?:帮我)?(?:记住|记下|记录)(?:它|来|这一点|这条)?")
_ONE_GRANT = re.compile(
    r"(?:(?:现在|从现在起|今天|这次|我(?:现在)?)[，,\s]*)?(?:只(?:许|准|允许|许可)|仅(?:允许|准许)?|可以|允许)"
    r"(?:你|机器人)?(?:记住|记下|记|记录|收录)(?:这|下|后)?(?:一)?(?:条|件|句)(?:事|话)?[：:]\s*(.+)")
_AMBIGUOUS = re.compile(r"旧事|上件|前一件|前一条|另一个|同时还有|顺带|顺便|还有一件|不要记|别记|不许记|禁止记|也别忘|但我也|以及|和我")
_WITHDRAWN = re.compile(r"(?<![不没])(?:撤回|撤销|作废|不作数|不算数|当我没说|别当真)")
_NEGATIONS = ("没有", "并非", "不再", "不会", "不曾", "不要", "禁止", "不", "没", "未", "别")
_NEGATION = re.compile("|".join(_NEGATIONS))


def grant_parts(text):
    # 必须先移除整段引语，避免引号内的逗号把转述拆成看似独立的授权。
    clauses = [s.strip() for s in re.split(r"[。.!！?？；;\n]", _QUOTES.sub(" ", text)) if s.strip()]
    out = []
    for index, sentence in enumerate(clauses):
        if index and _BACK_REFERENCE.fullmatch(sentence):
            previous = clauses[index - 1]
            if ("我" in previous and len(previous) <= 140 and not _META.search(previous)
                    and not _DUBIOUS.search(previous) and not _AMBIGUOUS.search(previous)):
                out.append(previous)
                continue
        grant = _ONE_GRANT.fullmatch(sentence)
        if grant and not _META.search(sentence):
            payload = grant[1]
            if len(payload) <= 180 and not re.search(r"顺便|还有|以及|另一件|但我|别记|不要记|不许记", payload):
                out.append(payload)
            continue
        parts = re.split("[,，]", sentence)
        for pos, part in enumerate(parts):
            if not _GRANT.search(part) or _REFUSE.search(part) or _META.search(part) or "开玩" in part or "编的" in part:
                continue
            part = re.split(r"但是|(?<=.{8})(?:顺便|另外)", part)[0].strip()
            if _GRANTONLY.search(part):
                if pos + 1 == len(parts) or re.search(r"但|另|顺便|别|不要|不许", parts[pos + 1]):
                    continue
                part += "：" + parts[pos + 1]
            if part:
                out.append(part)
    return out


def private(knowledge, room, rows, *, allow_grants=True):
    context_floor = knowledge.connection().execute(
        "SELECT context_floor FROM chat_buffers WHERE account=? AND room=?", (knowledge.account, room)).fetchone()[0]
    limits = learning_limits(knowledge, room, {row["sender_id"] for row in rows})
    visible = []
    for row in rows:
        floor, revoked, status = limits.get(row["sender_id"], (0, False, "active"))
        if status != "active" or row["id"] <= max(context_floor, floor) or (revoked and not allow_grants):
            continue
        item = dict(row)
        if revoked:
            grants = grant_parts(item["text"])
            if not grants:
                continue
            item.update(text="。".join(dict.fromkeys(grants)), _scoped_grant=True)
        visible.append(item)
    return visible


def contradicted(source, quote, claim):
    """用完整原话核对截取的证词，保留明确否定和随后另行确认的事实。"""
    if _WITHDRAWN.search(source) and not _WITHDRAWN.search(claim):
        tail = _WITHDRAWN.split(source)[-1]
        if claim not in tail and quote not in tail:
            return True
    text = norm(source)
    assertion = norm(claim)
    if assertion and assertion not in text:
        stripped = _NEGATION.sub("", assertion)
        if assertion in _NEGATION.sub("", text) or (stripped and stripped in text):
            return True
    fragment = assertion if assertion and assertion in text else norm(quote)
    if not fragment or fragment not in text:
        return False
    # 同一句提到两次时，允许其中一次为明确肯定的陈述。
    return all(text[:match.start()].endswith(_NEGATIONS) for match in re.finditer(re.escape(fragment), text))
