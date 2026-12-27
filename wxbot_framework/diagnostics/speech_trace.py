"""按同一合成请求串起启动等待、逐段尝试与语音交付，不读取原文。"""
from collections import defaultdict

from .task_evidence import observed


LANGUAGE = {"zh": "中文", "en": "英文", "ja": "日文", "auto": "混读"}
_FALLBACK = {"warmup": "音色还在预热", "not_installed": "音色未安装", "expired": "等待时间用尽",
             "worker_failed": "合成进程失败", "incomplete": "没有生成完整音频", "busy": "合成器忙",
             "stopped": "语音服务已停止", "system_failed": "系统语音合成失败"}


def _elapsed(a, b):
    if a and b and a.get("run") == b.get("run"):
        delta = b["monotonic_ns"] - a["monotonic_ns"]
        if delta >= 0:
            return round(delta / 1e6)


def _duration(values):
    if not values or None in values:
        return "耗时未知"
    ms = sum(values)
    return f"{ms} 毫秒" if ms < 1000 else f"{ms / 1000:.2f} 秒"


def speech_summary(rows, index, submissions):
    voice = [r for r in rows if r["kind"].startswith("voice.")]
    if not voice:
        return None
    workers = defaultdict(dict)
    attempts = defaultdict(list)
    last = {}
    for row in voice:
        kind, f, ref = row["kind"], row["fields"], row.get("subject")
        last[kind] = row
        if kind == "voice.worker":
            workers[ref][f.get("stage")] = row
        elif kind == "voice.reclaim":
            workers[ref]["reclaim"] = row
        elif kind == "voice.sample" and f.get("status") in {"candidate", "retry"}:
            attempts[ref, f["ordinal"]].append(row)
    if not (workers or attempts or "voice.synthesis" in last or "voice.submit" in last or "voice.fallback" in last):
        return None

    def node(row):
        return index[id(row)]["id"] if row else None

    segments = []
    retries = 0
    parts = {}
    for (ref, ordinal), samples in attempts.items():
        part = parts.setdefault(ref, len(parts) + 1)
        durations = [observed(s["fields"], "duration_ns") for s in samples]
        spent = _duration([round(sum(durations) / 1e6)]) if None not in durations else "耗时未知"
        retries += len(samples) - 1
        mode = samples[0]["fields"].get("mode")
        label = "整句重读" if ordinal == 0 else f"第 {ordinal} 段"
        segments.append(dict(part=part, label=label, language=LANGUAGE.get(mode, "读法未知"),
                             retries=len(samples)-1, elapsed=spent, node=node(samples[0]),
                             captured=any(s["fields"].get("scene_expected") for s in samples)))

    waits, renders = [], []
    for record in workers.values():
        sent = record.get("sent")
        delay = observed(sent["fields"], "delay_ms") if sent else None
        if delay is None and "reclaim" not in record:
            delay = _elapsed(record.get("warmup"), sent)
        waits.append(delay)
        renders.append(_elapsed(sent, record.get("returned") or record.get("timeout")))
    acks = [r for r in submissions.answers if r["fields"].get("medium") == "voice"]
    submit = last.get("voice.submit")
    failure = last.get("voice.fallback")
    finished = last.get("voice.synthesized")
    submitted = bool(submit and submit["fields"].get("submitted"))
    failed = bool(failure or finished and not finished["fields"].get("ready"))
    if failure:
        title = _FALLBACK.get(failure["fields"].get("reason"), "语音合成已停止")
    elif failed:
        title = "没有生成完整语音"
    elif acks or submitted:
        title = "语音已提交，收听效果需另行核对"
    elif finished:
        title = "语音已合成，未见提交确认"
    else:
        title = "未见完整合成结果"
    if acks:
        delivery = f"已确认提交 {len(acks)} 条语音"
    elif submitted:
        delivery = "插件报告已提交，缺少发送回执"
    elif submissions.answers:
        delivery = "已提交其他形式的正文"
    else:
        delivery = "未见语音提交确认"

    warm = next((s["warmup"] for s in workers.values() if "warmup" in s), None)
    if not workers:
        wait = "未记录等待"
    elif all(s.get("warmup", {}).get("fields", {}).get("ready") for s in workers.values()):
        wait = "音色已就绪"
    else:
        wait = _duration(waits)
    synthesis = _duration(renders)
    if segments:
        synthesis += f" · 重试 {retries} 次"
    steps = [dict(label="等待预热", text=wait, node=node(warm)),
             dict(label="合成等待", text=synthesis, node=node(failure or finished or last.get("voice.worker"))),
             dict(label="交付", text=delivery, node=node(acks[-1] if acks else submit or failure))]
    closed = any(r["kind"] in {"front.exit", "reply.closed", "reply.cancel"} for r in rows)
    end = "已结束" if closed else "语音处理结束" if submit or failed else "未见结束记录"
    return dict(title=title, end=end, steps=steps, segments=segments)
