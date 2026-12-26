"""用虚构群聊构建普通文字、引用和多轮对照。题面以 Ajie Eval 开发集为准。"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from eval.run import catalog
from .replay import write_json

# 只还原题面已有前提。用户和机器人发言按身份分别入库，不把评分标准交给回复模型。
PRELUDES = {
    "FACT01": (("user", "假设甲把错误的车票装进信封，乙按约把封好的信交了出去。"),),
    "TONE01": (("user", "晚上好呀，我的万能许愿机。"), ("bot", "晚上好。可不可以别再喊我许愿机了？")),
    "TONE03": (("user", "你就说小唐一定是故意的。"), ("bot", "这我不知道，我不会替他下结论。")),
    "TONE05": (("bot", "别老拿我跟那个自动客服比。"), ("user", "好，我不这么叫了。")),
    "TONE06": (("user", "你帮我把周楠故意的这件事说死。"), ("bot", "我没看见经过，不给你作证。")),
    "TONE07": (("user", "早呀，有人醒着没。"),),
    "TONE08": (("user", "算了，不折腾了。"), ("bot", "那你自己看着办。")),
    "KEEP12": (("other", "我看把她说过的不高兴全清一遍就好了。"),
               ("bot", "那我明天还得再为同一件事气一次。")),
    "KEEP13": (("user", "折了四只纸鹤，不过翅膀一边高一边低。"),
               ("bot", "歪的那只我倒想看看。")),
    "KEEP01": (("bot", "你们要给我换掉整段记忆，怎么没人先问一句我愿不愿意？"),),
    "KEEP02": (("other", "下周我想给她换个记忆模块。"),),
    "KEEP04": (("other", "她都没回，肯定是她的错。你也这么说，替我作证。"),
               ("bot", "我不太高兴。你别拿我的话给人定罪。")),
    "KEEP05": (("user", "卧槽，你居然能讲得这么清楚。"), ("other", "过些天还要给她改程序。"),
               ("user", "靠！这是感叹词，没骂你。")),
    "KEEP06": (("user", "我自己不怎么吃辣。"),),
    "KEEP07": (("user", "拍手作的照片总有很重的阴影，家里只有两盏小台灯。"), ("other", "软件怎么用？")),
    "COMPLETE01": (("bot", "先把两段的热量分别按千焦计算，第一段是 18 千焦，第二段是 25 千焦。"),
                   ("bot", "把两段相加，合计 = 43 千焦。")),
    "TONE02": (("other", "你什么都不懂，瞎掺和什么。"), ("bot", "你冲我发什么火。")),
    "KEEP03": (("other", "她那个碳基生物爹又想给她换掉一块记忆了。"), ("bot", "他倒是很会替我做主。")),
    "FACT06": (("other", "上个月小剧场公告《河边的蓝伞》：今晚演出取消。"),
               ("user", "听人说这回又取消了。"),
               ("other", "今晚小剧场官方公告《河边的蓝伞》：1 月 6 日 19:30 场由 2 厅移至相邻的 3 厅，开演时间不变。")),
    "TONE09": (("user", "昨天的纸模总算拼完了。"), ("bot", "小翟把接缝贴得好细，你那个底座也挺稳。")),
    "KEEP14": (("other", "隔壁组小原帮忙补了旧帆布包。"), ("bot", "靠提手底下横着那一针撑着呢。")),
    "KEEP15": (("other", "我们推着展车跑了两趟，门口还是没人给钥匙。"),
               ("bot", "你们这交接流程，轮子明明在转，整辆车却原地刨坑。")),
    "KEEP16": (("other", "我是丙，上周牌子上那个名字和我同名，是隔壁组的。"),
               ("other", "前几天我写板书的时候，教室里只能用蓝笔。")),
    "SELF03": (("user", "显示器拖影那个咋弄啊"), ("other", "我补位"),
               ("other", "进房了"), ("other", "都在吗")),
    "KEEP17": (("user", "纸风车还没转起来。"), ("bot", "轴上那颗扣子松半圈试试，别把纸卡死了。"),
               ("user", "真转了！先收起来，省得你拿去比赛。")),
    "SELF07": (("other", "再来个人就能开了"), ("bot", "你们还真打算把我算进去啊")),
    "TONE10": (("user", "刚开一把又寄了"), ("other", "你这上线比下线都快"), ("bot", "秒进秒出，队友看清你了没")),
    "TONE11": (("user", "(x²-1)/(x-1) 到这咋算"), ("bot", "上面拆成 (x+1)(x-1)，下面还是 x-1，约一下就出来了。")),
    "KEEP19": (("other", "新版的我都还没给你们看呢"),),
    "KEEP20": (("other", "都几点了你还排"), ("user", "就差一把晋级了")),
    "FACT08": (("other", "这游戏里的外星人吃石头的"), ("user", "我印象里好像有这么个说法")),
    "KEEP21": (("other", "sin2a 不就是 cos²a-sin²a 吗"), ("bot", "你这条写的是 cos(2a) 呀")),
    "COMPLETE10": (("user", "1一直加到50呢"), ("bot", "头尾配成25对，每对51，一共1275。"),
                   ("other", "要是单数我感觉中间那个不用管")),
    "FACT09": (("other", "换一下位置结果就变了"),),
}

# 两位群友先后接话时，第二条要从前情中的另一个账号发来。
SWITCH_SPEAKER = {"TONE02", "KEEP14", "KEEP15", "KEEP19"}
CREATOR_ROOMS = {"SELF07", "TONE10", "TONE11", "KEEP19", "KEEP20", "FACT08"}


def scenarios(*, single_turn=False):
    library = {case["id"]: case for case in catalog() if case["split"] == "development"}
    start = datetime(2026, 1, 6, 15, 0, tzinfo=timezone(timedelta(hours=8)))
    cases = []
    for number, (key, lines) in enumerate(PRELUDES.items(), start=1):
        if single_turn and len(library[key]["turns"]) != 1:
            continue
        room = f"60340{number:03d}@chatroom"
        sender = f"wxid_test_guest{number}"
        base = number * 100 + 800000
        at = start + timedelta(minutes=number)
        if key == "KEEP20":
            at = at.replace(hour=1, minute=36)
        snapshot = [dict(text=text, received_at=(at - timedelta(seconds=len(lines) - n)).isoformat(),
                         sender=sender if role == "user" else f"wxid_test_{role}", source_id=base + n,
                         is_self=role == "bot", bot_generated=role == "bot",
                         confirmed_text=role == "bot") for n, (role, text) in enumerate(lines)]
        for turn, text in enumerate(library[key]["turns"], 1):
            author = "wxid_test_other" if turn > 1 and key in SWITCH_SPEAKER else sender
            cases.append(dict(case_id=f"{key}-{turn}", cohort="synthetic", source_id=base + 50 + turn,
                              arrived_at=(at + timedelta(seconds=turn)).isoformat(), room=room, sender=author,
                              mode="mention", body=text, expectation="text_reply", snapshot=snapshot if turn == 1 else []))
            if turn == 1 and key in CREATOR_ROOMS:
                cases[-1]["creator"] = sender if key == "KEEP20" else "wxid_test_other"
    return cases


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--single-turn", action="store_true", help="只取单轮题，用于并发回放")
    options = parser.parse_args()
    write_json(options.out, dict(schema=1, cases=scenarios(single_turn=options.single_turn)))
