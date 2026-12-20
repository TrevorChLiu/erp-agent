"""spec 9.1：R 组只用政策引擎下结论。"""

import pytest

from erp_core import db
from eval import metrics, rules

from ..stage2.conftest import desk  # noqa: F401


@pytest.mark.parametrize("report_id, verdict, finding", [
    ("R-0010", "pass", None),
    ("R-0011", "return", ("I-0011", "OVER_LIMIT_ERROR")),
    ("R-0012", "pass", ("I-0012", "OVER_LIMIT_WARNING")),
    ("R-0013", "return", "DUPLICATE"),
    ("R-0014", "return", ("I-0014", "MISSING_RECEIPT")),
    ("R-0015", "escalate", ("I-0015", "OFFICIAL_ENTERTAINMENT")),
])
def test_engine_hits_map_to_a_verdict(desk, report_id, verdict, finding):  # noqa: F811
    [found] = rules.run(desk.path, [report_id])
    assert (found["verdict"], found["status"]) == (verdict, "ok")
    codes = {(f["item_id"], f["code"]) for f in found["findings"]}
    if finding is None:
        assert codes == set()
    elif isinstance(finding, str):
        assert {code for _, code in codes} == {finding}
    else:
        assert finding in codes


def test_rules_only_on_generated_data(data):
    """引擎抓得到 A 类和 B4 简单档，C 类全部误报，正常单没有误报。"""
    reports = [r["id"] for r in data.erp["expense_report"]]
    with db.connect(data.dir / "erp.db") as con:
        approvers = dict(con.execute("SELECT id, approver_id FROM expense_report").fetchall())
    found = metrics.summarize(rules.run(data.dir / "erp.db", reports), data.truth, approvers)
    assert all(found["recall"][code]["all"][0] == found["recall"][code]["all"][1] for code in ("A1", "A3", "A4"))
    assert found["a2_correct"][0] == found["a2_correct"][1]
    easy_b4 = sum(r["anomaly_code"] == "B4" and r["tier"] == "easy" for r in data.truth)
    assert found["b_recall"]["all"][0] == easy_b4
    assert found["c_false_alarm"]["all"][0] == found["c_false_alarm"]["all"][1]
    assert found["normal_false_alarm"][0] == 0
