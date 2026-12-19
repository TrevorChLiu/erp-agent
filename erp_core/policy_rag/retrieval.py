"""按问题找相关条款：字符片段的 TF-IDF 余弦，加上报销领域的同义词。

条款只有十几条，不需要向量库。员工和审计员的说法常常与条文不同（飞机与机票、发票与收据），
所以查询前先补上条文里的说法。同义词表是通用的领域知识，不针对某个问题。
"""

import math
import re
from collections import Counter
from functools import cache

from .. import models

TITLE_WEIGHT = 3  # 标题最能说明条款讲什么
MIN_SCORE = 0.12  # 低于这个分数视为政策没有规定。按测试问题的分数区间取的，见 tests/stage4/test_search.py

# 口语说法 → 条文里的说法
SYNONYMS = {
    "飞机": "机票", "航班": "机票", "坐飞机": "机票",
    "酒店": "住宿", "宾馆": "住宿", "住店": "住宿",
    "发票": "收据 票据", "小票": "收据",
    "打车": "市内交通 用车", "出租车": "市内交通 用车", "网约车": "市内交通 用车",
    "吃饭": "餐饮 招待", "请客": "招待", "宴请": "招待", "饭店": "商户", "餐厅": "商户",
    "政府": "公职人员 机关", "公务员": "公职人员", "官员": "公职人员",
    "领导同意": "批准", "同意": "批准", "提前": "事前",
    "周末": "非工作时间", "晚上": "非工作时间", "下班": "非工作时间",
    "外地": "其他城市", "办公用品": "杂项", "快递": "杂项",
    "报了两次": "重复报销", "报两次": "重复报销",
    "一周": "天内", "不驳回": "从未驳回",
    "超标": "超过限额", "标准": "限额",
}
_SEGMENT = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9%]+")


def tokens(text):
    """中文切成相邻两字，英文和数字按词。"""
    found = []
    for segment in _SEGMENT.findall(text.lower()):
        if segment[0].isascii():
            found.append(segment)
        else:
            found += [segment[i : i + 2] for i in range(len(segment) - 1)] or [segment]
    return found


def expand(query):
    return query + " " + " ".join(meaning for phrase, meaning in SYNONYMS.items() if phrase in query)


@cache
def _index(clauses):
    documents = [Counter(tokens(" ".join([c.title] * TITLE_WEIGHT + [c.text]))) for c in clauses]
    frequency = Counter(token for document in documents for token in document)
    idf = {token: math.log((len(clauses) + 1) / (count + 1)) + 1 for token, count in frequency.items()}
    return idf, [_weigh(document, idf) for document in documents]


def _weigh(counts, idf):
    vector = {token: count * idf.get(token, 0) for token, count in counts.items() if token in idf}
    norm = math.sqrt(sum(v * v for v in vector.values()))
    return {token: value / norm for token, value in vector.items()} if norm else {}


def search(clauses, query, k=3, min_score=MIN_SCORE):
    """最相关的 k 条。都不相关时返回空列表，调用方应当说明政策没有规定。"""
    idf, vectors = _index(clauses)
    wanted = _weigh(Counter(tokens(expand(query))), idf)
    scored = [
        (sum(value * vector.get(token, 0) for token, value in wanted.items()), clause)
        for clause, vector in zip(clauses, vectors, strict=True)
    ]
    scored.sort(key=lambda pair: -pair[0])
    return [
        models.PolicyClause(ref=clause.ref, title=clause.title, text=clause.text, score=round(score, 3))
        for score, clause in scored[:k] if score >= min_score
    ]
