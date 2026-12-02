#!/usr/bin/env python3
"""SessionStart と UserPromptSubmit のフック: 今日の日付（日本時間）と、学習の知識との差を 1 行で差し込む。

AI の学習の知識は数年前で止まっている。その自覚が無いと、版・API・フラグ・モデルの名前・値段を記憶で書き、
「最新」を学習の時点の最新のまま答える（浦島太郎）。今日の日付と曜日を見せ、学習の締めから今までの差を
数えさせると、その間に出た物は知らない物だと気づける。学習の締めの月はモデルごとに違い、フックからは
分からないので、決め打ちしない。環境変数で渡されたときだけ差を数え、無ければ自分で思い出して数えさせる。

SessionStart では毎回出す。UserPromptSubmit では 10 ターンに 1 回と、日付が変わったときだけ出す
（毎ターン同じ文を出すとチャットが流れ、1 ターンの差し込みの目安を使う）。通知のターンには出さない。

環境変数:
  COMMON_SENSE_OFF=1        止める
  COMMON_SENSE_EVERY=N      UserPromptSubmit で出し直す間隔（既定 10 ターン）
  COMMON_SENSE_CUTOFF=YYYY-MM  学習の締めの月。あれば今との差を「約 N か月」「約 N 年 N か月」で出す
  COMMON_SENSE_STATE=dir    ターンの数と前に出した日付の置き場
"""

import os
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _cs  # noqa: E402

LIMIT = 200
WEEKDAYS = "月火水木金土日"
TAIL = "その間の版・モデル・API・値段・出来事は知らない物として、一次情報で確かめる（common-sense）"
SYSTEMISH = re.compile(r"^\s*<|wake reason|task-notification|SYSTEM NOTIFICATION|This session is being continued")


def gap(cutoff: str, now: datetime) -> str:
    """学習の締めの月（YYYY-MM）から今までの差。読めない値、今より先の月は空（思い出させる文にする）。"""
    m = re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])", cutoff.strip())
    if not m:
        return ""
    months = (now.year - int(m.group(1))) * 12 + now.month - int(m.group(2))
    if months < 0:
        return ""
    if months < 1:
        return "1か月未満"
    years, rest = divmod(months, 12)
    if not years:
        return f"約{months}か月"
    return f"約{years}年" + (f"{rest}か月" if rest else "")


def line(now: datetime, cutoff: str = "") -> str:
    head = f"今日は{now.year}年{now.month}月{now.day}日（{WEEKDAYS[now.weekday()]}曜日、日本時間）。"
    diff = gap(cutoff, now)
    if diff:
        y, mo = cutoff.strip().split("-")
        return f"{head}自分の学習は{y}年{int(mo)}月まで。今との差は{diff}。{TAIL}"
    return f"{head}自分の学習の締めを思い出し、今との差を「約N か月」「約N 年」で数える。{TAIL}"


def due(d: dict, day: str) -> bool:
    """今出すか。SessionStart は出す。UserPromptSubmit は、N ターンごとと、日付が変わったときだけ。"""
    ev = str(d.get("hook_event_name") or "")
    is_prompt = ev == "UserPromptSubmit" if ev else "prompt" in d
    sid = d.get("session_id")
    if not sid:
        return True  # セッションが分からなければ、間引かない
    st = _cs.load(sid, "today")
    turn = int(st.get("turn", 0)) + (1 if is_prompt else 0)
    try:
        every = max(1, int(os.environ.get("COMMON_SENSE_EVERY") or 10))
    except ValueError:
        every = 10
    show = (not is_prompt) or turn % every == 0 or (bool(st.get("day")) and st.get("day") != day)
    _cs.save(sid, "today", {"turn": turn, "day": day})
    return show


def main() -> int:
    if _cs.off():
        return 0
    d = _cs.read_event()
    if SYSTEMISH.search(str(d.get("prompt") or "")):
        return 0  # 通知のターンには出さない
    now = _cs.now()
    if due(d, now.strftime("%Y-%m-%d")):
        print(line(now, os.environ.get("COMMON_SENSE_CUTOFF") or "")[:LIMIT])
    return 0


if __name__ == "__main__":
    sys.exit(main())
