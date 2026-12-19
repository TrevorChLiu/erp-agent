"""情况描述之间的相似度：按相邻两个字切片后算余弦。

不依赖外部模型，结果完全可复现，几百条案例的规模也够快。要换成向量模型时，只需替换 vector 和 cosine。
"""

import math
import re
from collections import Counter

_NOISE = re.compile(r"[\s\d.,，。；;:：、()（）\-_/]+")


def vector(text):
    """相邻两个字为一片。去掉数字和标点，金额、日期、编号不同不影响相似度。"""
    cleaned = _NOISE.sub(" ", text)
    grams = Counter()
    for word in cleaned.split():
        grams.update(word[i : i + 2] for i in range(max(len(word) - 1, 1)))
    return dict(grams)


def cosine(a, b):
    if not a or not b:
        return 0.0
    dot = sum(count * b.get(gram, 0) for gram, count in a.items())
    return dot / (math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values())))
