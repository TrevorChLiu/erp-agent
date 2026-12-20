"""spec 第 7 节：三层记忆的写入、检索、衰减、冲突、标签和规则。

用阶段 1 的小账本造单，agent 的结论和审计员的裁决都由测试直接写入，不经过大模型。
"""

from datetime import datetime, timedelta

import pytest

from erp_core.audit.decision import Decision
from erp_core.db import Snapshot
from erp_core.memory import Memory
from erp_core.memory import store as memory_store

from ..handmade import insert, rows
from ..stage1.test_policy_engine import Ledger, expense
from .conftest import patch_receipts

START = datetime(2026, 3, 2, 10)


class Desk:
    """一本账加一份记忆。每张新单的提交时间比上一张晚一天，业务时间就是提交时间。"""

    def __init__(self, path):
        self.ledger, self.memory, self.day = Ledger(), Memory(path), 0
        insert(self.ledger.con, rows(
            "calendar_event", "id employee_id date city customer title",
            ("CAL-1", "A", "2026-03-06", "上海", "甲方科技", "客户拜访"),
        ))

    def report(self, *items, employee="A", purpose="日常费用"):
        self.day += 1
        at = (START + timedelta(days=self.day)).isoformat()
        return self.ledger.report(*items, employee=employee, at=at, purpose=purpose)

    def snapshot(self, report_id):
        return Snapshot(self.ledger.con, report_id)

    def agent(self, report_id, verdict, *findings, precedents=()):
        """agent 的结论。findings 为 (条目序号, 原因代码)，序号从 1 开始。"""
        decision = Decision.model_validate({
            "report_id": report_id, "verdict": verdict, "confidence": 0.9, "precedents": list(precedents),
            "item_level": [
                {"item_id": f"{report_id}-{n}", "code": code, "reason": f"agent 认为 {code}", "evidence": [{"kind": "record", "id": f"{report_id}-{n}"}]}
                for n, code in findings
            ],
        })
        snapshot = self.snapshot(report_id)
        self.memory.remember_decision(snapshot, decision, snapshot.as_of)
        self.memory.mark_used(report_id, decision.precedents, snapshot.as_of)

    def human(self, report_id, verdict, reason="审计员的理由", code=None, item=None):
        snapshot = self.snapshot(report_id)
        return self.memory.record_human_feedback(snapshot, verdict, reason, snapshot.as_of, reason_code=code, item_id=item)

    def recall(self, report_id, k=5, item=None):
        return self.memory.recall(self.snapshot(report_id), k, item_id=item)

    def episode(self, episode_id):
        return next(row for row in self.memory.episodes() if row["id"] == episode_id)


def ride(description="加班后打车回家", day="2026-03-06", at="21:30", destination="翠湖小区"):
    receipt = {"merchant": "出租车", "amount": 5000, "issued_at": f"{day}T{at}", "invoice_no": "N", "origin": "公司", "destination": destination}
    return {**expense("ground_transport", 50, day, merchant="出租车", description=description), "receipt_fields": receipt}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    patch_receipts(monkeypatch)
    return Desk(tmp_path / "memory.db")


# ---------------------------------------------------------------- 写入（7.2）


def test_clean_report_only_counts(desk):
    report = desk.report(expense("misc", 50))
    desk.agent(report, "pass")
    desk.human(report, "pass")
    assert desk.memory.episodes() == []
    later = desk.report(expense("misc", 60))
    assert desk.memory.profile(desk.snapshot(later).as_of, "employee:A").reports_seen == 1


def test_weights_follow_who_decided(desk):
    first, second, third = (desk.report(ride()) for _ in range(3))
    for report in (first, second, third):
        desk.agent(report, "escalate", (1, "OFF_HOURS_RIDE"))
    assert {row["source"]: row["weight"] for row in desk.memory.episodes()} == {"agent": 0.3}
    desk.human(second, "escalate")  # 确认
    desk.human(third, "pass", "注明了加班，可以报销")  # 推翻
    by_report = {row["report_ids"]: row for row in desk.memory.episodes()}
    assert by_report[f'["{second}"]']["source"] == "human_confirmed" and by_report[f'["{second}"]']["weight"] == 0.7
    overridden = by_report[f'["{third}"]']
    assert (overridden["source"], overridden["weight"], overridden["verdict"]) == ("human_override", 1.0, "pass")
    assert overridden["rationale"] == "注明了加班，可以报销"


def test_auditor_finds_what_the_agent_missed(desk):
    report = desk.report(ride("拜访甲方科技", day="2026-03-07"))
    desk.agent(report, "pass")
    [case] = desk.human(report, "escalate", "当天没有拜访记录", code="OFF_HOURS_RIDE", item=f"{report}-1")
    row = desk.episode(case)
    assert (row["source"], row["agent_verdict"], row["finding_code"], row["verdict"]) == ("human_override", "pass", "OFF_HOURS_RIDE", "escalate")


def test_identical_situations_are_merged(desk):
    first, second = desk.report(ride()), desk.report(ride())
    for report in (first, second):
        desk.agent(report, "escalate", (1, "OFF_HOURS_RIDE"))
        desk.human(report, "pass", "加班用车")
    [merged] = [row for row in desk.memory.episodes()]
    assert merged["occurrences"] == 2


def test_new_ruling_replaces_the_old_one_for_the_same_situation(desk):
    """7.5：新裁决与旧案例矛盾时，检索只返回新案例。"""
    first, second = desk.report(ride()), desk.report(ride())
    desk.agent(first, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(first, "escalate", "像是私人用车")
    desk.agent(second, "escalate", (1, "OFF_HOURS_RIDE"))
    [new] = desk.human(second, "pass", "制度允许加班用车")
    third = desk.report(ride())
    assert [case.id for case in desk.recall(third)] == [new]
    old = next(row for row in desk.memory.episodes() if row["id"] != new)
    assert old["superseded_by"] == new, "旧案例保留，但标明被谁替代"


def test_a_visit_that_day_makes_a_different_situation(desk):
    """两次都是周五晚打车回家，只差当天有没有拜访客户，不能互相替代。"""
    desk.day += 15  # 提交时，日历上的拜访已经发生
    private = desk.report(ride("拜访甲方科技", day="2026-03-13"))
    legit = desk.report(ride("拜访甲方科技", day="2026-03-06"))  # 这天日历上有拜访
    desk.agent(private, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(private, "escalate", "当天没有拜访")
    desk.agent(legit, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(legit, "pass", "当天确有拜访")
    assert all(not row["superseded_by"] for row in desk.memory.episodes())


def test_different_situations_do_not_replace_each_other(desk):
    """当天有拜访的正当用车，不能覆盖当天没有拜访的私人用车。"""
    private = desk.report(ride("拜访甲方科技", day="2026-03-07", destination="翠湖小区"))
    legit = desk.report(ride("拜访甲方科技", day="2026-03-06", destination="甲方科技"))
    desk.agent(private, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(private, "escalate", "当天没有拜访")
    desk.agent(legit, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(legit, "pass", "当天确有拜访")
    assert all(not row["superseded_by"] for row in desk.memory.episodes())


# ---------------------------------------------------------------- 检索与衰减（7.3）


def test_second_time_finds_the_first(desk):
    """7.5：同一员工第二次出现同类情况时，能召回上一次的案例。"""
    first = desk.report(ride("拜访甲方科技", day="2026-03-07"))
    desk.agent(first, "pass")
    [case] = desk.human(first, "escalate", "下班后以拜访为名打车回家", code="OFF_HOURS_RIDE", item=f"{first}-1")
    for _ in range(3):  # 中间夹几张别的单
        other = desk.report(expense("misc", 80), expense("meal", 40))
        desk.agent(other, "escalate", (1, "OTHER"))
        desk.human(other, "pass")
    second = desk.report(ride("拜访乙方电子", day="2026-03-14"))
    [top, *_] = desk.recall(second)
    assert (top.id, top.verdict, top.same_employee) == (case, "escalate", True)


def test_recall_does_not_see_the_future_or_itself(desk):
    early = desk.report(ride())
    later = desk.report(ride())
    desk.agent(later, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(later, "escalate")
    assert desk.recall(early) == [], "以后才审的案例不可见"
    assert desk.recall(later) == [], "不召回本单自己的案例"


def test_recall_is_limited_to_related_cases(desk):
    stranger = desk.report(expense("misc", 300, merchant="别家"), employee="B")
    desk.agent(stranger, "return", (1, "MISSING_RECEIPT"))
    mine = desk.report(ride())
    assert desk.recall(mine) == [], "不同员工、不同类别、不同商户的案例不召回"


def test_human_rulings_rank_above_agent_guesses(desk):
    """情况一样时，审计员裁决过的排前面，即使 agent 那条更新。"""
    ruled, guessed = desk.report(ride(day="2026-03-09")), desk.report(ride(day="2026-03-09"))
    desk.agent(ruled, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(ruled, "pass")
    desk.agent(guessed, "escalate", (1, "OFF_HOURS_RIDE"))
    [first, second] = desk.recall(desk.report(ride(day="2026-03-10")))
    assert (first.decided_by, second.decided_by) == ("审计员改判", "agent")


def test_unused_cases_fade_and_citing_refreshes(desk, monkeypatch):
    old, fresh = desk.report(ride(day="2026-03-04")), desk.report(ride(day="2026-03-05", destination="锦绣家园"))
    for report in (old, fresh):
        desk.agent(report, "escalate", (1, "OFF_HOURS_RIDE"))
        desk.human(report, "escalate")
    desk.day += 200  # 半年后，两条都衰减到下限
    probe = desk.report(ride(day="2026-09-22"))
    before = {case.id: case.score for case in desk.recall(probe)}
    [old_case] = [row["id"] for row in desk.memory.episodes() if old in row["report_ids"]]
    cite = desk.report(ride(day="2026-09-23"))
    desk.agent(cite, "escalate", (1, "OFF_HOURS_RIDE"), precedents=[old_case])
    after = {case.id: case.score for case in desk.recall(desk.report(ride(day="2026-09-24")))}
    assert after[old_case] > 4 * before[old_case], "从下限 0.2 回到接近 1"
    assert desk.episode(old_case)["use_count"] == 1


def test_every_item_gets_its_own_precedent(desk):
    """打车的先例再多，也不能把杂项唯一的先例挤出去：各条费用轮流取自己最相似的案例（7.3）。"""
    for _ in range(6):
        desk.agent(desk.report(ride()), "escalate", (1, "OFF_HOURS_RIDE"))
    supplies = desk.report(expense("misc", 300, merchant="文具店", description="打印纸"))
    desk.agent(supplies, "return", (1, "MISSING_RECEIPT"))
    found = desk.recall(desk.report(ride(), expense("misc", 280, merchant="数码店", description="移动硬盘")))
    rides = [case.score for case in found if case.category == "ground_transport"]
    [misc] = [case.score for case in found if case.category == "misc"]
    assert len(found) == 5 and misc < min(rides), "只按分数排，杂项的先例排不进前 5"


def test_cases_are_only_compared_with_items_of_their_category(desk):
    """同一员工别的类别的案例，不是这条费用的先例。"""
    supplies = desk.report(expense("misc", 300))
    desk.agent(supplies, "return", (1, "MISSING_RECEIPT"))
    desk.human(supplies, "return")
    assert desk.recall(desk.report(ride())) == []


def test_recall_for_one_item(desk):
    """指定条目时，只找这条费用的先例。"""
    desk.agent(desk.report(ride()), "escalate", (1, "OFF_HOURS_RIDE"))
    desk.agent(desk.report(expense("misc", 300)), "return", (1, "MISSING_RECEIPT"))
    probe = desk.report(ride(), expense("misc", 280))
    assert {case.category for case in desk.recall(probe)} == {"ground_transport", "misc"}
    assert {case.category for case in desk.recall(probe, item=f"{probe}-2")} == {"misc"}


def test_best_matches_come_first(desk):
    """每一轮按得分排，与条目在单里的先后无关。"""
    desk.agent(desk.report(ride()), "escalate", (1, "OFF_HOURS_RIDE"))
    desk.agent(desk.report(expense("misc", 300, merchant="文具店", description="打印纸")), "return", (1, "MISSING_RECEIPT"))
    probe = desk.report(expense("misc", 280, merchant="数码店", description="移动硬盘"), ride())
    [best] = desk.recall(probe, k=1)
    assert best.category == "ground_transport"


def test_a_case_is_listed_once(desk):
    """两条打车都最像同一个案例时，它只出现一次。"""
    desk.agent(desk.report(ride()), "escalate", (1, "OFF_HOURS_RIDE"))
    found = desk.recall(desk.report(ride(), ride(destination="锦绣家园")))
    assert len(found) == 1


def test_report_level_cases_are_recalled(desk):
    """整单层面的发现（如审批人把关不严）与整张单比较。"""
    first = desk.report(expense("misc", 50))
    decision = Decision.model_validate({
        "report_id": first, "verdict": "pass", "confidence": 0.9,
        "report_level": [{"code": "WEAK_APPROVER", "reason": "审批人从不驳回", "evidence": [{"kind": "record", "id": first}]}],
    })
    desk.memory.remember_decision(desk.snapshot(first), decision, desk.snapshot(first).as_of)
    [case] = desk.recall(desk.report(expense("misc", 60)))
    assert (case.category, case.finding_code) == ("report", "WEAK_APPROVER")


def test_numbers_stay_unique_after_a_merge(desk):
    """合并会删掉一个案例。之后新建的案例不能与已有的撞号，也不重用删掉的编号。"""
    first = desk.report(ride())
    desk.agent(first, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(first, "escalate")
    second = desk.report(ride(), expense("misc", 300))
    desk.agent(second, "escalate", (1, "OFF_HOURS_RIDE"), (2, "MISSING_RECEIPT"))
    desk.human(second, "escalate")  # 打车那条与第一张合并，被删掉
    merged = {f"ep-{n:04d}" for n in range(1, 4)} - {row["id"] for row in desk.memory.episodes()}
    third = desk.report(expense("misc", 280))
    desk.agent(third, "pass")
    desk.human(third, "return", "缺少收据", code="MISSING_RECEIPT", item=f"{third}-1")  # agent 漏掉的，审计员补一个案例
    ids = [row["id"] for row in desk.memory.episodes()]
    assert len(ids) == len(set(ids)) == 3
    assert not merged & set(ids), "删掉的编号不再使用"


def test_recall_only_counts_as_use_when_cited(desk):
    report = desk.report(ride())
    desk.agent(report, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(report, "escalate")
    desk.recall(desk.report(ride()))
    assert desk.memory.episodes()[0]["last_used_at"] is None


# ---------------------------------------------------------------- 风险标签（7.2、7.3）


def confirmed_ride(desk, employee="A", day="2026-03-07"):
    report = desk.report(ride("拜访甲方科技", day=day), employee=employee)
    desk.agent(report, "escalate", (1, "OFF_HOURS_RIDE"))
    desk.human(report, "escalate")
    return report


def test_tag_needs_two_confirmed_cases_and_expires(desk):
    """7.5：标签过期后不再返回。"""
    confirmed_ride(desk)
    as_of = desk.snapshot(desk.report(expense("misc", 1))).as_of
    assert desk.memory.profile(as_of, "employee:A").risk_tags == [], "一次不够"
    second = confirmed_ride(desk, day="2026-03-09")
    tagged = desk.memory.profile(_later(desk, second, days=1), "employee:A")
    assert [tag.code for tag in tagged.risk_tags] == ["OFF_HOURS_RIDE"]
    assert desk.memory.profile(_later(desk, second, days=memory_store.TAG_VALID_DAYS + 1), "employee:A").risk_tags == []


def test_tag_timer_restarts_on_a_new_case(desk):
    confirmed_ride(desk)
    second = confirmed_ride(desk, day="2026-03-09")
    desk.day += 80
    third = confirmed_ride(desk, day="2026-05-25")
    assert desk.memory.profile(_later(desk, second, days=memory_store.TAG_VALID_DAYS + 5), "employee:A").risk_tags, "再犯后重新计时"
    assert desk.memory.profile(_later(desk, third, days=memory_store.TAG_VALID_DAYS + 1), "employee:A").risk_tags == []


def test_approver_is_tagged_only_for_approval_problems(desk):
    confirmed_ride(desk)
    confirmed_ride(desk, day="2026-03-09")
    assert desk.memory.profile(desk.snapshot(desk.report(expense("misc", 1))).as_of, "approver:BOSS").risk_tags == []


def test_profile_does_not_see_the_future(desk):
    early = desk.report(expense("misc", 1))
    for _ in range(2):
        confirmed_ride(desk)
    profile = desk.memory.profile(desk.snapshot(early).as_of, "employee:A")
    assert (profile.reports_seen, profile.reports_flagged, profile.risk_tags) == (0, 0, [])


def test_profile_counts_and_tolerated_exceptions(desk):
    for flagged in (True, False, False):
        report = desk.report(ride())
        desk.agent(report, "escalate" if flagged else "pass", *([(1, "OFF_HOURS_RIDE")] if flagged else []))
        desk.human(report, "pass", "加班用车")
    profile = desk.memory.profile(desk.snapshot(desk.report(expense("misc", 1))).as_of, "employee:A")
    assert (profile.reports_seen, profile.reports_flagged) == (3, 0)
    assert [(t.code, t.times) for t in profile.tolerated_exceptions] == [("OFF_HOURS_RIDE", 1)]


# ---------------------------------------------------------------- 程序记忆（7.4）


def overridden_rides(desk, count, destination="翠湖小区"):
    for n in range(count):
        report = desk.report(ride(day=f"2026-03-{10 + n:02d}", destination=f"{destination}{n}"))
        desk.agent(report, "escalate", (1, "OFF_HOURS_RIDE"))
        desk.human(report, "pass", "注明加班即可报销")


def test_three_overrides_make_a_candidate_that_needs_approval(desk):
    """7.5：推翻 3 次同类结论后生成候选规则，未确认前不生效。"""
    overridden_rides(desk, 2)
    assert desk.memory.candidates() == []
    overridden_rides(desk, 1, destination="锦绣家园")
    [rule] = desk.memory.candidates()
    assert (rule["category"], rule["finding_code"], rule["verdict"]) == ("ground_transport", "OFF_HOURS_RIDE", "pass")
    probe = desk.report(ride())
    assert desk.memory.active_rules(desk.snapshot(probe)) == []
    desk.memory.activate_rule(rule["id"], desk.snapshot(probe).as_of)
    [active] = desk.memory.active_rules(desk.snapshot(desk.report(ride())))
    assert active.id == rule["id"] and "注明加班即可报销" in active.rule
    assert desk.memory.active_rules(desk.snapshot(desk.report(expense("misc", 1)))) == [], "只给相关类别的单"


def test_contrary_ruling_blocks_the_rule(desk):
    confirmed_ride(desk)
    overridden_rides(desk, 3)
    assert desk.memory.candidates() == []


def test_agent_only_cases_make_no_tags_or_rules(desk):
    """7.5：只有 agent 的判断时，不打标签，也不生成规则。"""
    for n in range(4):
        report = desk.report(ride(day=f"2026-03-{10 + n:02d}"))
        desk.agent(report, "escalate", (1, "OFF_HOURS_RIDE"))
    assert desk.memory.candidates() == []
    assert desk.memory.profile(desk.snapshot(desk.report(expense("misc", 1))).as_of, "employee:A").risk_tags == []
    confirmed_ride(desk)
    assert desk.memory.profile(desk.snapshot(desk.report(expense("misc", 1))).as_of, "employee:A").risk_tags == [], "agent 的判断不算数"


def test_rule_retires_after_being_overturned(desk):
    overridden_rides(desk, 3)
    [rule] = desk.memory.candidates()
    desk.memory.activate_rule(rule["id"], desk.snapshot(desk.report(expense("misc", 1))).as_of)
    for n in range(memory_store.RULE_MAX_OVERTURNS):
        report = desk.report(ride(day=f"2026-04-{n + 1:02d}", destination=f"新地点{n}"))
        desk.agent(report, "pass", precedents=[rule["id"]])
        desk.human(report, "escalate", "这次是私人用车", code="OFF_HOURS_RIDE", item=f"{report}-1")
    assert {row["id"]: row["status"] for row in desk.memory.rules()}[rule["id"]] == "retired"


def _later(desk, report_id, days):
    return (datetime.fromisoformat(desk.snapshot(report_id).as_of) + timedelta(days=days)).isoformat()
