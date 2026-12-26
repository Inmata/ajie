"""后台学习的原话、上下文和本群来源校验。"""
from __future__ import annotations

import re
from datetime import date

from ..commands import effective_text
from . import claimcheck
from .quiet import norm, original_rows

_NOOP = re.compile(r'^(?:哈+|呵+|嗯+|哦+|好[的哒]?|ok|收到|路过|[.。…!?！？]+|[0-9]{1,4})[\s.!！。]*$',re.I)
_RELATIVE = re.compile(r'我(?:的)?(?:师傅|师父|同事|朋友|室友|同学|爸妈|爸爸|妈妈|哥哥|姐姐|弟弟|妹妹|搭档|徒弟|老板|邻居)')
_COND = re.compile(r'要是|假如|倘若|如果|才会|说不准|拿不准|听人说|传言|听说|据说|仅供举例')
_NUM = re.compile(r'(?<![A-Za-z])[A-Z]*\d+(?:\.\d+)?[A-Za-z%％]*')
_TIME = re.compile(r'(?:周|星期|礼拜)[一二三四五六日天]|[一二三四五六七八九十两半]+[点时分]|凌晨|早上|上午|中午|下午|晚上|傍晚')
_IRREL = re.compile(r'听说|据说|我猜|不确定|说不准|不敢确定|不一定|没.{0,2}(?:送|交|放|收|还|试|核|确认).{0,2}过|没有.{0,3}确认|不代表|只是猜|不作数|别.{0,8}当真|要是|如果|假如|倘若')
_STOP = set('我们 大家 还是 照旧 一直 时候 这个 那个 里面 用完 统一 以后 这次 我也 可以 已经 确认 上次 继续 一样 之前 今天 昨天 明天 东西 刚才 本人'.split())
_UNITS = r"千克|公斤|毫克|微克|克|毫升|升|千米|公里|毫米|厘米|米|磅|盎司|秒钟|分钟|小时|伏特|毫伏|安培|毫安|千瓦|瓦特|兆帕|千帕|帕斯卡|kg|mg|ml|cm|mm"
_AMOUNT = re.compile(rf"(?<![A-Za-z])(\d+(?:[.．]\d+)?)\s*({_UNITS})", re.I)
_COUNT = re.compile(rf"\d+(?:\.\d+)?\s*(?:{_UNITS}|秒|张|件|人|组|份|个|台|包)", re.I)
_ROLES = ("参加", "出席", "旁听", "主持", "主讲", "带队", "领队", "负责", "值守", "代班", "代讲")
_CALENDAR_NOISE = set("那天 同一 时间 地点 当天 一个 就是 不是 在这 我在 改到 集合 通知".split())


def eligible(k, room, rows):
    return [r for r in claimcheck.private(k, room, rows) if not _NOOP.fullmatch(r["text"].strip())]


def prior(k, room, rows):
    """从最近的有效消息向前取，交给提炼器时恢复对话顺序。"""
    older = k.connection().execute("""
        SELECT * FROM messages
        WHERE account=? AND room=? AND id<? AND id>COALESCE((
            SELECT context_floor FROM chat_buffers WHERE account=messages.account AND room=messages.room),0)
            AND bot_generated=0 AND is_self=0 AND context_kind<>'forwarded'
        ORDER BY id DESC LIMIT 40
    """, (k.account, room, min(row["id"] for row in rows)))
    used = sum(len(row["text"].encode()) for row in rows)
    previous = []
    for row in eligible(k, room, [r for r in older if effective_text(r["text"])]):
        used += len(row["text"].encode())
        if used > 10_000 or len(previous) == 18:
            break
        previous.append(row)
    previous.reverse()
    return previous


def topics(k, room, topics, speakers):
    visible, seen = [], set()
    for person in topics:
        items = [{key: item[key] for key in ("id", "key", "content", "status", "event_date") if key in item}
                 for item in person["topics"] if not item.get("manual") and item["status"] in ("active", "candidate")]
        if items:
            visible.append({"name": person["name"], "speaker": person["speaker"], "topics": items})
            seen.update(t["id"] for t in items)
    # 群候选尚未对外可见，提炼器仍需找到它以追加独立来源。
    candidates = k.connection().execute("""
        SELECT i.id,i.slot AS key,i.content,i.status FROM knowledge_items i
        JOIN knowledge_entities e ON e.id=i.entity_id AND e.epoch=i.epoch
        WHERE i.account=? AND i.room=? AND e.status='active' AND e.entity_key LIKE 'group:%'
            AND i.status IN ('candidate','active') AND i.manual=0
        ORDER BY i.id DESC LIMIT 12
    """, (k.account, room))
    fresh = [dict(row) for row in candidates if row["id"] not in seen]
    if fresh:
        visible.append({"name": "本群", "speaker": None, "topics": fresh})
    return visible


def _grams(text):
    return {text[i:i+2] for i in range(len(text) - 1)}


def _calendar_context(claim, originals, refs, allowed):
    # “18 号”只能借用同一人此前说过的同一活动的完整日期。
    anchors = (_grams("".join(originals)) & _grams(claim)) - _CALENDAR_NOISE
    speakers = {allowed[i]["sender_id"] for i in refs}
    last = max(refs)
    return "。".join(row["text"] for row in allowed.values()
                    if row["sender_id"] in speakers and row["id"] < last
                    and any(_grams(word) & anchors for word in re.findall(r"[\u3400-\u9fff]+", row["text"])))


def _dated(source, stamp, context):
    try:
        day = date.fromisoformat(stamp)
    except (TypeError, ValueError):
        return False
    dates = re.compile(rf"(?<!\d)(?:(\d{{4}})\s*[年/-]\s*)?0?{day.month}\s*[月/-]\s*0?{day.day}(?!\d)")
    years = dates.findall(source)
    if not years and re.search(rf"(?<!\d)0?{day.day}[号日]", source):
        years = dates.findall(context)
    return any(not y or int(y) == day.year for y in years)


def timeatoms(text):
    text = re.sub(r"晨(?:测|跑|练|读|会|课)|早(?:场|班|课|晨)", lambda m: m.group() + "早上", text)
    return {k.replace("星期", "周").replace("礼拜", "周").replace("周天", "周日") for k in _TIME.findall(text)}


def _quantities(text):
    return {(n, unit.lower()) for n, unit in _AMOUNT.findall(text)}


def unverifiable_values(claim, text, proposed_date, calendar_context=""):
    if proposed_date:
        if not _dated(text, proposed_date, calendar_context):
            return True
        text += " " + proposed_date
    return not (_quantities(claim) <= _quantities(text) and set(_NUM.findall(claim)) <= set(_NUM.findall(text))
                and timeatoms(claim) <= timeatoms(text))


def trustworthy(subject, kind, item, refs, allowed, receipts):
    """提炼器已返回逐条原话片段。用完整消息复核人物、数值、否定和更正。"""
    operation = item.get("operation", "new")
    originals = [allowed[i]["text"] for i in refs]
    claim = item.get("content", "")
    if not isinstance(claim, str):
        return False
    if kind != "群内玩笑" and any(claimcheck.contradicted(s, quote, claim) for s, quote in zip(originals, receipts)):
        return False
    if operation != "same":
        stamp = item.get("event_date")
        context = _calendar_context(claim, originals, refs, allowed) if stamp else ""
        if unverifiable_values(claim, "。".join(originals), stamp, context):
            return False

    if subject == "speaker" and any(v in claim and not any(v in s for s in originals) for v in _ROLES):
        # 日程不自动证明职责。仅保留发言人明确说过的相关原句。
        parts = [part for s in originals for part in re.split(r"[。！？；\n]", s) if part and not _COND.search(part)]
        tokens = _grams(norm(claim))
        score, best = max(((len(_grams(norm(p)) & tokens), p) for p in parts), default=(0, ""), key=lambda x: x[0])
        if score < 2:
            return False
        item["content"] = best[:300]

    # 同一句里出现多个数量时，照录原句以保留数量和动作的对应关系。
    if len(set(_COUNT.findall(claim))) >= 2:
        if len(set(originals)) != 1 or subject != "speaker" or kind != "本人陈述":
            return False
        raw = originals[0]
        if len(raw) > 180 or _COND.search(raw) or claimcheck._META.search(raw) or claimcheck._QUOTES.search(raw):
            return False
        if any(_COUNT.search(str(value)) for value in (item.get("key", ""), *item.get("tags", []))):
            return False
        item["content"] = raw.rstrip("。")
    if subject == "speaker" and kind == "本人陈述":
        for source in originals:
            if _RELATIVE.search(source) and not re.search(r"而我|但我|我自己|我本人", source):
                return False
            if re.search(r"[他她](?:修|做|用|选|定|只用).{0,25}(?:我|；)|我(?:在旁边|旁观).{0,20}[他她]", source):
                return False

    for i in refs:
        if allowed[i].get("_scoped_grant"):
            text, value = norm(allowed[i]["text"]), norm(claim)
            if not value or (value not in text and len(_grams(value) & _grams(text)) < max(2, len(value) // 3)):
                return False
    if operation == "correct" and any(_COND.search(s) or ("废稿" in s or "草稿" in s) and "“" in s for s in originals):
        return False
    return True


def reference_support(k, room, target, rows):
    previous = original_rows(k, room, target["id"])
    known = {r["id"] for r in previous}
    words = _grams(norm(target["content"]))
    for row in previous:
        words.update(_grams(norm(row["text"])))
    words -= _STOP
    for row in rows:
        if row["id"] in known:
            continue
        text = row["text"]
        if _IRREL.search(text) or claimcheck.contradicted(text, text, target["content"]):
            return False
        if row.get("reply_to") not in known and not words.intersection(_grams(norm(text))):
            return False
    return True


def explicit_correction(k, room, target, rows):
    core = re.sub(r"\(\d{4}-\d\d-\d\d\)|\d{1,4}[年/月日号时点分-]|早上|上午|下午|晚上", "", target["content"])
    match = re.search(r"([^，,：:；;。]{2,28}?)(?:在|改到|换到|地点是)([\u3400-\u9fff]{2,15})", core)
    if not match:
        return True
    noun, place = norm(match[1]), match[2]
    known = {r["id"] for r in original_rows(k, room, target["id"])}
    for row in rows:
        text = norm(row["text"])
        if row.get("reply_to") in known or place in row["text"]:
            return True
        if noun and (noun in text or len(noun) >= 4 and noun[-3:] in text):
            return True
    return False
