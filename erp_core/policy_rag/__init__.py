"""政策文档（spec 第 8 节）。文档负责解释，金额比较由 policy_engine 负责。"""

import re
from functools import cache
from pathlib import Path
from typing import NamedTuple

from . import retrieval

DOCUMENT = Path(__file__).with_name("policy.md")


class Clause(NamedTuple):
    ref: str  # 条款编号，如「差旅政策 3.2」
    title: str
    text: str


def search(query, k=3):
    """最相关的 k 条完整条款，都不相关时返回空列表。"""
    return retrieval.search(load_clauses(), query, k)


@cache
def load_clauses():
    """按条款切分，一条一块，不按字数切，保证读到的总是完整条款。"""
    parts = re.split(r"^## (\S+ \d+\.\d+) (.+)$", DOCUMENT.read_text(encoding="utf-8"), flags=re.M)
    return tuple(Clause(ref, title.strip(), text.strip()) for ref, title, text in zip(parts[1::3], parts[2::3], parts[3::3], strict=True))
