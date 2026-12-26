"""两轮盲评有分歧时，只让第三票决定有争议的维度。"""
import argparse
from pathlib import Path
import secrets

from .compare import checked_rating, read, rows, score, write_rows


def prepare(directory):
    cases = {case["id"]: case for case in read(directory / "key.json")["cases"]}
    packets = {row["ticket"]: row for row in rows(directory / "review-1.jsonl")}
    review, links = [], {}
    for dispute in score(directory)["disputes"]:
        case = cases[dispute["id"]]
        first = case["rounds"][0]
        packet = packets[first["ticket"]]
        side = next(key for key in ("A", "B") if first[key] == dispute["side"])
        turn = dispute["turn"]
        ticket = secrets.token_hex(8)
        links[ticket] = dispute
        # 跨轮追问须保留此前实际回答。复核者不看后续问题、版本名和前两票。
        review.append(dict(ticket=ticket, context=packet["context"], turns=packet["turns"][:turn],
                           outputs=packet[side][:turn], expect=packet["expect"], avoid=packet["avoid"],
                           axes=case["axes"]))
    secrets.SystemRandom().shuffle(review)
    write_rows(directory / "review-3.jsonl", review)
    write_rows(directory / "links-3.jsonl", [links])
    write_rows(directory / "ratings-3.jsonl", (
        dict(ticket=row["ticket"], verdict=None, flags=[], style=dict.fromkeys(row["axes"]), note="")
        for row in review))
    return len(review)


def combine(marks, rating):
    a, b = marks
    third = checked_rating(rating, a["style"])
    if third["verdict"] is None:
        raise ValueError("第三票尚未判分")
    flags = [key for key in set(a["flags"] + b["flags"] + third["flags"])
             if sum(key in item["flags"] for item in (a, b, third)) >= 2]
    verdict = a["verdict"] if a["verdict"] == b["verdict"] else third["verdict"]
    style = {key: value if value == b["style"][key] else third["style"][key]
             for key, value in a["style"].items()}
    return dict(verdict="fail" if flags else verdict, flags=sorted(flags), style=style)


def resolve(directory):
    links, = rows(directory / "links-3.jsonl")
    current = score(directory)["disputes"]
    if list(links.values()) != current:
        raise ValueError("前两轮判分有变化，请在新目录重新复核")
    decisions = []
    for row in rows(directory / "ratings-3.jsonl"):
        dispute = links.pop(row.get("ticket"), None)
        if dispute is None:
            raise ValueError("第三票编号重复或不属于这次复核")
        decisions.append(dict(id=dispute["id"], side=dispute["side"], turn=dispute["turn"],
                              rating=combine(dispute["ratings"], row)))
    if links:
        raise ValueError("还有分歧未复核")
    write_rows(directory / "decisions.jsonl", decisions)
    return len(decisions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "resolve"))
    parser.add_argument("--dir", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            print(f"待复核 {prepare(args.dir)} 轮")
        else:
            print(f"已合并 {resolve(args.dir)} 轮复核，结果保存在 decisions.jsonl")
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
