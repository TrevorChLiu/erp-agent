"""spec 第 8 节：政策文档完整、与数据库一致，并且是具体标准的唯一来源。"""

import re

import pytest

from deerflow_config.home import REPO, SKILL, SUBAGENTS
from erp_core import policy_rag
from erp_core.seed import reference as ref

from ..stage0.contract import CONVENTION_WORDS, EXPECTED

CLAUSES = {clause.ref: clause for clause in policy_rag.load_clauses()}
EVERYTHING = "\n".join(f"{c.ref} {c.title}\n{c.text}" for c in CLAUSES.values())
PROMPTS = {SKILL: (REPO / "skills" / SKILL / "SKILL.md").read_text(encoding="utf-8")}
PROMPTS |= {name: (REPO / "deerflow_config" / "prompts" / f"{name}.md").read_text(encoding="utf-8") for name in SUBAGENTS}


def test_clauses_are_complete():
    assert 15 <= len(CLAUSES) <= 20
    assert len(CLAUSES) == len(policy_rag.load_clauses()), "条款编号重复"
    for clause in CLAUSES.values():
        assert re.fullmatch(r"\S+政策 \d+\.\d+", clause.ref), clause.ref
        assert clause.title and len(clause.text) > 20, clause.ref


def test_every_reference_in_the_database_exists():
    used = {row[-1] for row in ref.POLICY_RATES} | {row[-1] for row in ref.POLICY_PARAMS}
    assert used <= CLAUSES.keys()


def amounts(text):
    """文中出现的金额，如「200 元」。"""
    return {int(number) for number in re.findall(r"(\d+) 元", text)}


def test_amounts_match_the_database():
    """数值条款里的每个金额都来自数据库，数据库里的每个限额都写进了对应条款。"""
    expected = {}
    for *_, limit, _, _, _, policy_ref in ref.POLICY_RATES:
        expected.setdefault(policy_ref, set()).add(limit)
    for _, value, policy_ref in ref.POLICY_PARAMS:
        expected.setdefault(policy_ref, set()).add(value)
    for policy_ref, numbers in expected.items():
        assert amounts(CLAUSES[policy_ref].text) == numbers, policy_ref


def table(policy_ref):
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in CLAUSES[policy_ref].text.splitlines() if line.startswith("|")]
    return {row[0]: row[1:] for row in rows[2:]}


def test_tables_by_grade_match_the_database():
    lodging = {(grade, tier): limit for category, _, limit, grade, tier, *_ in ref.POLICY_RATES if category == "lodging"}
    airfare = {grade: limit for category, _, limit, grade, *_ in ref.POLICY_RATES if category == "airfare"}
    assert table("差旅政策 3.2") == {g: [f"{lodging[g, 'tier1']} 元", f"{lodging[g, 'tier2']} 元"] for g in airfare}
    assert table("差旅政策 3.1") == {g: [f"{limit} 元"] for g, limit in airfare.items()}


def test_city_tiers_and_tolerance_match_the_database():
    lodging = CLAUSES["差旅政策 3.2"].text
    for tier, name in (("tier1", "一线城市"), ("tier2", "二线城市")):
        listed = re.search(rf"{name}：([^。；\n]+)", lodging).group(1)
        assert set(listed.split("、")) == {city for city, t in ref.CITIES.items() if t == tier}
    assert {int(n) for n in re.findall(r"(\d+)%", EVERYTHING)} == {ref.WARN_PCT, ref.ERROR_PCT}


@pytest.mark.parametrize("standard", [
    "不得以拆分方式规避审批", "必要的业务招待", "经事先批准",  # 需要判断的条款
    "20:00", "7 天", "3 次", "15 张", "2 倍", "机关",  # 从提示词移过来的标准
])
def test_document_holds_the_standards(standard):
    assert standard in EVERYTHING


@pytest.mark.parametrize("name", ["policy", *PROMPTS])
def test_unwritten_practice_stays_unwritten(name):
    """展会、改签、机场的放行是惯例，不在制度里，也不能写进提示词，只能靠记忆学会（3.4 附加要求 6）。"""
    text = EVERYTHING if name == "policy" else PROMPTS[name]
    assert not [word for word in CONVENTION_WORDS if word in text]
    assert not re.findall(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % "|".join(EXPECTED), text)


@pytest.mark.parametrize("name", PROMPTS)
def test_prompts_do_not_contain_standards(name):
    """提示词只写职责和方法。标准写在这里，没有政策检索的对照组就等于也有了政策。"""
    text = PROMPTS[name]
    numbers = re.findall(r"\d+(?:\.\d+)? ?(?:天|次|张|倍|点|元|%|小时)|\d+:\d\d", text)
    hints = re.findall("机关|拆分|分开开票|合并计算|其他员工|不同员工|从未驳回|零驳回|同意超标|节假日|周末", text)
    assert not numbers and not hints, (numbers, hints)
