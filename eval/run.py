"""本地核对清单、导出无答案题面、生成盲评材料、测量冻结回执。全程离线。"""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re
from statistics import median

HERE = Path(__file__).resolve().parent
LOCAL = HERE.parent / ".runtime" / "eval-20261226"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def catalog():
    cases = [json.loads(s) for s in (HERE / "cases.jsonl").read_text(encoding="utf8").splitlines()]
    tasks = (HERE.parent / "BACKLOG.md").read_text(encoding="utf8")
    linked = {}
    for part in re.split(r"(?m)^- \[[ xX]\] \*\*", tasks)[1:]:
        issue = part.split(" · ")[0]
        for name in re.findall(r"[A-Z]+[0-9]{2}", part.split("关联用例")[1].splitlines()[0]):
            if name in linked:
                raise ValueError("重复挂接 " + name)
            linked[name] = issue
    if len(cases) != len(linked) or {c["id"]: c["issue"] for c in cases} != linked:
        raise ValueError("待办与用例编号不一致")
    for c in cases:
        if c["split"] not in {"development", "holdout"} or not all(c.values()) or not all(c["turns"]):
            raise ValueError("用例缺项 " + c["id"])
    return cases


def submitted(case, purpose):
    return [r for r in case["receipts"] if r["purpose"] == purpose and r["status"] == "submitted"]


def output_turns(case, outputs, partial=False):
    """单轮任务可连续交付多个事件，多轮任务须逐轮包装事件。"""
    if not isinstance(outputs, list):
        raise ValueError("答卷 outputs 需要数组 " + case["id"])
    total = len(case["turns"])
    if total == 1 and len(outputs) > 1 and all(isinstance(item, dict) and item.get("kind") for item in outputs):
        return [{"events": outputs}]
    if len(outputs) > total or (not partial and len(outputs) != total):
        raise ValueError("答卷轮次不符 " + case["id"])
    return outputs


def check_local(cases):
    index = read(LOCAL / "index.json")
    scenes = read(LOCAL / "scenes.json")["cases"]
    by_id = {c["source_id"]: c for c in scenes}
    dev = {c["id"] for c in cases if c["split"] == "development"}
    buckets = {}
    for case in cases:
        for i in index["refs"].get(case["id"], []):
            if i not in by_id or case["id"] not in by_id[i]["issues"]:
                raise ValueError("真实上下文缺失 " + case["id"])
            if buckets.setdefault(i, case["split"]) != case["split"]:
                raise ValueError("不同分组引用了同一现场")
    if set(index["refs"]) - {c["id"] for c in cases}:
        raise ValueError("现场索引指向未知题目")
    for c in scenes:
        if any(x["source_id"] >= c["source_id"] or x["received_at"] > c["arrived_at"] for x in c["snapshot"]):
            raise ValueError("快照包含未来消息")
    reserved = {i for name, ids in index["refs"].items() if name not in dev for i in ids}
    manifest = read(LOCAL / "mentions.json")["cases"]
    for c in manifest:
        prior = {x.get(key) for x in c["snapshot"] for key in ("source_id", "reply_to")}
        if c["mode"] != "mention" or c != by_id.get(c["source_id"]) or (prior | {c["source_id"]}) & reserved:
            raise ValueError("回放仅收开发集内可重建的文字艾特")
        if not submitted(c, "answer") or submitted(c, "progress"):
            raise ValueError("不可把进度作为文字参考答案")
    print("冻结原消息", len(scenes), "关联改写题", len(index["refs"]))
    upfront = [x for x in index["history"] if x["direct"]]
    gaps = [x["id"] for x in upfront if not any(e["purpose"] == "answer" and e["status"] == "submitted"
                                               for e in x["events"])]
    types = Counter("明确状态" if submitted(by_id[i], "status") else
                    "只有进度" if submitted(by_id[i], "progress") else "待核" for i in gaps)
    print("艾特", len(upfront), "未匹配首答", len(gaps), dict(types))
    notices = [c for c in scenes if submitted(c, "progress")]
    times, images, lost = [], [], []
    for c in notices:
        progress = submitted(c, "progress")
        answer, status = submitted(c, "answer"), submitted(c, "status")
        if len(progress) != 1 or any(r["id"] <= progress[0]["id"] for r in answer + status):
            raise ValueError("重复或迟到进度 " + c["case_id"])
        delta = datetime.fromisoformat(progress[0]["created_at"]) - datetime.fromisoformat(c["arrived_at"])
        times.append(delta.total_seconds())
        if not answer and not status:
            lost.append(c["case_id"])
        if answer and answer[0]["kind"] == "image":
            images.append(progress[0]["output"])
    print("进度", len(notices), "后台首次提示中位秒", round(median(times), 2), "只见进度", lost)
    print("图片完成", len(images), "提示带收到", sum("收到" in x for x in images))
    proof = index["proof"]
    if ([r["ordinal"] for r in proof] != [0, 1]
            or not all(r["state"] == "observed" and r["status"] == "submitted" and r["text"].endswith(r["output"])
                       for r in proof)
            or "5440" not in proof[1]["output"] or not index["short_context"].rstrip().endswith("Q =")):
        raise ValueError("分段原文、回执、回显或短上下文不符")
    print("完整交付与摘要裁切证据相符，正向反馈组", len(index["praise"]))
    results = LOCAL / "offline-check" / "events.jsonl"
    if results.exists():
        events = [json.loads(line) for line in results.read_text(encoding="utf8").splitlines()]
        ends = [x for x in events if x["kind"] == "end"]
        if Counter(x["case_id"] for x in ends) != Counter(c["case_id"] for c in manifest):
            raise ValueError("隔离回放终态缺失或重复")
        print("历史回放严格正文对照", dict(Counter(x["status"] for x in ends)))
        print("需要逐条复核", [x["case_id"] for x in ends if x["status"] != "ok"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("development", "holdout"), default="development")
    parser.add_argument("--id", help="只选一题，保留题另加 --split holdout")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--local", action="store_true")
    mode.add_argument("--questions", action="store_true")
    mode.add_argument("--review", type=Path, help="读取本机候选 JSONL，将输入和评判要求合并供盲评")
    args = parser.parse_args()
    cases = catalog()
    if args.local:
        check_local(cases)
        return
    selected = [c for c in cases if c["split"] == args.split and (not args.id or args.id == c["id"])]
    if not selected:
        parser.error("所选分组无该用例")
    if args.questions:
        for c in selected:
            print(json.dumps({k: c[k] for k in ("id", "kind", "context", "turns")}, ensure_ascii=False))
    elif args.review:
        candidates = {}
        for line in args.review.read_text(encoding="utf-8-sig").splitlines():
            item = json.loads(line)
            if item["id"] in candidates:
                parser.error("重复答卷 " + item["id"])
            candidates[item["id"]] = item["outputs"]
        if set(candidates) != {c["id"] for c in selected}:
            parser.error("答卷范围与选题不符")
        for c in selected:
            try:
                outputs = output_turns(c, candidates[c["id"]])
            except ValueError as exc:
                parser.error(str(exc))
            print(json.dumps(dict(c, outputs=outputs), ensure_ascii=False))
    elif args.id:
        print(json.dumps(selected[0], ensure_ascii=False, indent=2))
    else:
        print("题目", len(cases), "待办", len({c["issue"] for c in cases}), "分组", dict(Counter(c["split"] for c in cases)))
        print(args.split, dict(Counter(c["kind"] for c in selected)))


if __name__ == "__main__":
    main()
