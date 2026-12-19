"""spec 第 8 节：政策检索。问题在实现检索之前写好，按员工和审计员的口吻，不照着条款原文措辞。"""

import pytest

from erp_core import policy_rag

# 员工会问的问题 → 应当找到的条款。spec 8 的验收：至少 18 个的正确条款排在前 3
EMPLOYEE_QUESTIONS = [
    ("去深圳出差，住酒店每晚最多能报多少？", "差旅政策 3.2"),
    ("P2 员工坐飞机的票价上限是多少？", "差旅政策 3.1"),
    ("报销多少钱以上必须附发票？", "费用政策 2.1"),
    ("可以用现金付款吗？有没有金额限制？", "费用政策 2.2"),
    ("晚上加班打车回家能报销吗？", "差旅政策 3.3"),
    ("周末出去见客户，打车费怎么算？", "差旅政策 3.3"),
    ("每天的餐费标准是多少？", "差旅政策 3.5"),
    ("加班餐可以报吗？", "差旅政策 3.5"),
    ("住宿超出标准，但是领导同意了，可以报吗？", "差旅政策 3.6"),
    ("去外地拜访客户需要先申请出差吗？", "差旅政策 3.7"),
    ("买办公用品每个月最多能报多少？", "费用政策 4.1"),
    ("请客户吃饭一次最多能花多少？", "招待政策 5.1"),
    ("招待费多少钱以上要提前审批？", "招待政策 5.2"),
    ("同一天在同一家饭店开了两张发票，算一次还是两次？", "招待政策 5.3"),
    ("请政府部门的人吃饭有什么特别规定？", "招待政策 5.4"),
    ("一周内请同一个客户吃了三次饭会怎样？", "招待政策 5.5"),
    ("审批人从来不驳回报销，会有什么后果？", "审批政策 6.1"),
    ("同一笔费用不小心报了两次怎么办？", "费用政策 1.3"),
    ("超标不到 10% 能不能报？", "费用政策 1.2"),
    ("出差期间租车每天最多多少钱？", "差旅政策 3.4"),
    # 以下四个在定下阈值之后才写，只测过一次，没有据此调整
    ("在上海住一晚，P1 的标准是多少？", "差旅政策 3.2"),
    ("没有收据的出租车费能报吗？", "费用政策 2.1"),
    ("一个月打车最多报多少？", "差旅政策 3.3"),
    ("部门经理坐飞机的标准是多少？", "差旅政策 3.1"),
]

# 审计 agent 判断时可能的查法
AUDITOR_QUERIES = [
    ("非工作时间以拜访客户为由打车，当天没有拜访记录", "差旅政策 3.3"),
    ("同日同商户两笔招待，合计超过事前审批金额", "招待政策 5.3"),
    ("参会人单位是税务局，没有注明身份", "招待政策 5.4"),
    ("出差申请的审批备注只写了同意，能否算批准超标", "差旅政策 3.6"),
    ("审批人审批量大、零驳回，下属超标比例高", "审批政策 6.1"),
    ("事由写去外地见客户，日历显示当天在本地", "差旅政策 3.7"),
]

# 政策里没有的问题，不能硬凑一个条款给出去
# 已知不足：「给客户买礼品可以报销吗？」政策没有规定，但会返回提到「招待客户」的餐饮条款
UNRELATED = ["公司年会在哪里办？", "年假一共有几天？", "怎么修改登录密码？", "高铁票能报吗？"]


def refs(question, k=3):
    return [clause.ref for clause in policy_rag.search(question, k)]


def test_employee_questions():
    misses = [(question, expected, refs(question)) for question, expected in EMPLOYEE_QUESTIONS if expected not in refs(question)]
    assert len(misses) <= len(EMPLOYEE_QUESTIONS) // 10, misses  # spec 8：命中率不低于 90%


@pytest.mark.parametrize("query, expected", AUDITOR_QUERIES)
def test_auditor_queries(query, expected):
    assert expected in refs(query)


@pytest.mark.parametrize("question", UNRELATED)
def test_unrelated_questions_find_nothing(question):
    assert policy_rag.search(question) == []


def test_results_carry_the_whole_clause():
    [first, *_] = policy_rag.search("住宿标准")
    clause = {c.ref: c for c in policy_rag.load_clauses()}[first.ref]
    assert (first.title, first.text) == (clause.title, clause.text), "一次检索拿到完整条款"
    assert 0 < first.score <= 1


def test_results_are_ordered_and_limited():
    found = policy_rag.search("招待 审批 公职人员", k=4)
    assert len(found) <= 4
    assert [c.score for c in found] == sorted((c.score for c in found), reverse=True)


def test_search_is_deterministic():
    assert policy_rag.search("加班打车") == policy_rag.search("加班打车")
