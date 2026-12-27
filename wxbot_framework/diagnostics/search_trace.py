"""将本轮可核对的联网、状态询问和提交记录投影到追踪首屏。"""


def lookup_summary(rows, index, submissions):
    last = {row["kind"]: row for row in rows}
    vote = last.get("front.public_vote")
    route = last.get("front.route")
    binding = last.get("public.bind")
    skipped = last.get("public.skip")
    follow = last.get("public.followup")
    used = last.get("front.adopt") or last.get("front.decision")
    mode = used["fields"].get("action") if used else None
    planned = route or vote
    selected = bool(planned and planned["fields"].get("selected"))
    calls = [r for r in rows if r["kind"] == "public.invoke"]
    results = [r for r in rows if r["kind"] == "public.close"]
    if not (selected or calls or results or skipped or follow or mode in {"delivery_status", "other_option"}):
        return None

    closed = last.get("reply.closed") or last.get("front.exit") or last.get("reply.cancel")
    notice = last.get("status.end")
    terminal = closed or (notice if follow else None)
    end = "已结束" if terminal else "未见结束记录"
    columns = []

    def add(label, value, row):
        columns.append(dict(label=label, text=value, node=index[id(row)]["id"] if row else None))

    if follow:
        reason = follow["fields"].get("reason")
        decision = {"search_status": "询问搜索进度", "wait_status": "追问等待时间", "retry": "要求重新搜索"}.get(reason, "关联查询")
        add("判断", decision, follow)
    elif selected:
        decision = "需要联网核实"
        if vote and vote["fields"].get("selected"):
            score, limit = (vote["fields"].get(k) for k in ("score", "threshold"))
            if score is not None and limit is not None:
                decision += f" · 得分 {score:g}，门槛 {limit:g}"
        add("判断", decision, vote or planned)
    elif mode in {"delivery_status", "other_option"}:
        add("判断", "核对分段发送记录" if mode == "delivery_status" else "旧记录未保留具体选项", used)
    else:
        add("判断", "走联网工具路径", planned or skipped or last.get("public.project") or (calls[0] if calls else results[-1]))

    states = [r["fields"].get("state") for r in results]
    empty_plan = next((r for r in rows if r["kind"] == "plan.begin" and r["fields"].get("count") == 0), None)
    if calls:
        n = len(calls)
        text = f"发起 {n} 次搜索"
        outcomes = {"result": "取得资料", "timeout": "超时", "empty": "返回为空", "failed": "执行失败", "cached": "复用缓存"}
        labels = [f"{label} {states.count(state)} 次" if n > 1 else label
                  for state, label in outcomes.items() if state in states]
        add("实际动作", " · ".join([text, *labels]), results[-1] if results else calls[0])
        if "result" in states:
            title = "取得了搜索资料" if submissions.answers else "查到了资料，未见正文提交确认"
        elif "timeout" in states:
            title = "搜索已发起，等待结果超时"
        elif "failed" in states:
            title = "搜索已发起，执行失败"
        elif "empty" in states:
            title = "搜索已执行，没有返回内容"
        else:
            title = "已经发起搜索，未见返回记录"
    elif follow and (follow["fields"].get("reason") != "retry" or not selected):
        state = follow["fields"].get("state")
        title = {"missing": "没找到与这次追问对应的搜索", "running": "追问时，原搜索还在等待结果",
                 "result": "追问时，原搜索已取得资料", "empty": "原搜索已结束，返回为空",
                 "planned": "追问时，原搜索尚未发起", "topic_missing": "原问题缺少可公开查询的主题",
                 "unavailable": "原提问的联网工具不可用", "timeout": "原搜索已超时", "failed": "原搜索执行失败"}.get(state, "查询之前的处理状态")
        add("实际动作", "仅说明状态，未重新搜索", follow)
    elif (skipped and skipped["fields"].get("reason") == "topic_missing") or (
            selected and binding and binding["fields"].get("chars") == 0 and empty_plan):
        title = "缺少可公开搜索的主题，搜索没有发起"
        add("实际动作", "可用工具 0 个 · 搜索 0 次" if empty_plan else "跳过工具规划，先澄清主题", empty_plan or skipped)
    elif skipped and skipped["fields"].get("reason") == "unavailable":
        title = "联网工具不可用，搜索没有发起"
        add("实际动作", "跳过工具规划，未访问外部服务", skipped)
    elif "cached" in states:
        title = "沿用已有资料，没有再次搜索"
        add("实际动作", "复用缓存", results[-1])
    elif mode in {"delivery_status", "other_option"} and not selected:
        if mode == "delivery_status":
            title = "核对的是答复有没有发出"
        else:
            title = "本轮关联了先前的提问" if used["fields"].get("target_ref") else "旧记录缺少这次选择的具体名称"
        model = last.get("model.attempt")
        receipt = submissions.receipt
        if closed and not submissions.acks:
            took = ""
            if receipt and receipt.get("run") == closed.get("run") and closed["monotonic_ns"] >= receipt["monotonic_ns"]:
                took = f" · 后台接收后 {(closed['monotonic_ns'] - receipt['monotonic_ns'])/1e9:.2f} 秒"
            title = "回复任务已结束，未见提交确认" + took
            if (model and closed.get("run") == model.get("run")
                    and model["fields"].get("status") == "returned" and model["monotonic_ns"] > closed["monotonic_ns"]):
                lag = (model["monotonic_ns"] - closed["monotonic_ns"]) / 1e9
                title = f"回复任务已结束，模型晚了 {lag:.2f} 秒返回" + took
        add("实际动作", "未见搜索调用", used)
    else:
        title = "选择了联网，未见搜索调用" if selected else "没有发起新的搜索"
        add("实际动作", "未调用搜索工具" if "plan.close" in last else "未见搜索调用", skipped or last.get("plan.close") or planned)

    acks = {role: row for (_, role, _), row in submissions.acks.items()}
    if submissions.answers:
        add("交付", f"正文已提交 {len(submissions.answers)} 段", submissions.answers[0])
    elif "status" in acks:
        add("交付", "已发状态说明，未见正文" if not follow else "已发状态说明", acks["status"])
    elif "progress" in acks:
        add("交付", "只确认了进度提醒", acks["progress"])
    else:
        add("交付", "未见提交确认", notice or closed or last.get("delivery.request"))
    return dict(title=title, end=end, steps=columns)
