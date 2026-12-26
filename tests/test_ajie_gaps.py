import json
import unittest

from eval.gaps import review


def turn(key, *purposes, closed=None, models=(), direct=True):
    return {"id": key, "direct": direct, "closed": closed, "models": models,
            "events": [{"purpose": purpose, "status": "submitted"} for purpose in purposes]}


def writer(start, error=None):
    return {"purpose": "写回复", "start_ns": start, "error": error}


class MissingAnswerReviewTests(unittest.TestCase):
    def test_status_and_progress_do_not_count_as_answer(self):
        history = [turn(1, "progress"), turn(2, "status"), turn(3, "status", "progress"),
                   turn(4), turn(5, "answer", direct=False), turn(6, "answer")]
        report = review({"history": history}, [])
        self.assertEqual((report["直接艾特"], report["有首答提交"], report["缺少首答提交"]), (5, 1, 4))
        self.assertEqual(report["反馈分布"], {"仅进度": 1, "仅状态": 1, "进度和状态": 1, "均无": 1})

    def test_timeout_resolution_and_send_evidence_remain_distinct(self):
        stop = {"interrupted": True, "submitted": False}
        timeout = writer(1, "LLMTimeoutError")
        recovered = writer(2)
        history = [turn(1, closed=stop, models=[timeout]),
                   turn(2, closed=stop, models=[recovered, timeout]),
                   turn(3, closed={**stop, "stage": "准备发送文字"}, models=[recovered]),
                   turn(4, closed={**stop, "attempted": True, "reason": "not_submitted"}, models=[recovered]),
                   turn(5, closed={**stop, "attempted": True}),
                   turn(6, closed={"submitted": False}),
                   turn(7, closed={**stop, "reason": "superseded", "successor": 8})]
        labels = [row["归因"] for row in review({"history": history}, [])["逐条"]]
        self.assertEqual(labels, ["最后一次写回复超时后中断", "写回复曾超时，后续写回复成功后仍中断",
                                  "写回复完成，准备发送文字时中断", "有发送入口拒收记录",
                                  "有发送尝试，结果未确认", "关闭时未提交，原因待核实", "有后续轮次替换记录"])

    def test_same_sender_exact_reask_is_redacted_and_keeps_original_gap(self):
        body = "合成题目甲"
        first, wrong, nonmatch, answered = "PRIVATE-1", "PRIVATE-2", "PRIVATE-3", "PRIVATE-4"
        history = [turn(first, "status"), turn(wrong, "answer"), turn(nonmatch, "answer"), turn(answered, "answer")]
        snapshot = [{"source_id": first, "sender": "PERSON-1", "text": body,
                     "is_self": False, "bot_generated": False}]
        cases = [{"source_id": wrong, "sender": "PERSON-2", "body": body, "snapshot": snapshot},
                 {"source_id": nonmatch, "sender": "PERSON-1", "body": body + "乙", "snapshot": snapshot},
                 {"source_id": answered, "sender": "PERSON-1", "body": body, "snapshot": snapshot}]
        report = review({"history": history}, cases)
        self.assertEqual(report["缺少首答提交"], 1)
        self.assertEqual(report["逐条"], [{"序号": 1, "反馈": "仅状态",
                                        "归因": "同一发言人原文重问，后续轮次有答复提交", "重问序号": 4}])
        output = json.dumps(report, ensure_ascii=False)
        for private in ("PRIVATE-", "PERSON-", body):
            self.assertNotIn(private, output)


if __name__ == "__main__":
    unittest.main()
