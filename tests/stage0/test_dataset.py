"""spec 3.1–3.6：表结构、通用约定、数据规模、异常埋点。每项都对开发集和三个测试集检查。"""

import ast
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

import pytest

from ..conftest import build
from . import contract as c
from .oracle import ERROR, WARNING


def show(problems):
    """失败时只列前 10 条。"""
    problems = list(problems)
    return f"共 {len(problems)} 处：\n" + "\n".join(map(str, problems[:10]))


# ---------------------------------------------------------------- 可复现（3.5）


def digest(directory):
    result = {}
    for name in ("erp.db", "ground_truth.db"):
        con = sqlite3.connect(directory / name)
        result[name] = hashlib.sha256("\n".join(con.iterdump()).encode()).hexdigest()
        con.close()
    return result


def test_same_seed_same_content(tmp_path):
    # 两次使用不同的哈希种子，能发现依赖 set 遍历顺序的生成代码
    first = digest(build(c.DEV_SEED, tmp_path / "a", PYTHONHASHSEED="1"))
    assert digest(build(c.DEV_SEED, tmp_path / "b", PYTHONHASHSEED="2")) == first
    # 在已有数据的目录上重跑是重建，不是追加
    assert digest(build(c.DEV_SEED, tmp_path / "a", PYTHONHASHSEED="3")) == first


def test_different_seed_different_content(tmp_path):
    assert digest(build(1, tmp_path / "a"))["erp.db"] != digest(build(2, tmp_path / "b"))["erp.db"]


# ---------------------------------------------------------------- 架构与防泄露（2、9.5）


def test_erp_core_does_not_depend_on_framework():
    files = list((c.REPO / "erp_core").rglob("*.py"))
    assert files, "erp_core 还没有代码"
    bad = []
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            names += [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
            bad += [f"{path.name}:{node.lineno} import {n}" for n in names if n.split(".")[0] in {"deerflow", "mcp", "fastmcp"}]
    assert not bad, show(bad)


def test_mcp_server_does_not_mention_ground_truth():
    files = list((c.REPO / "mcp_server").rglob("*.py"))
    assert files, "mcp_server 还没有代码"
    assert not [p.name for p in files if "ground_truth" in p.read_text(encoding="utf-8")]


def test_erp_db_does_not_contain_answers(data):
    names = set(data.erp) | {column for rows in data.erp.values() for row in rows[:1] for column in row}
    assert not [n for n in names if re.search("ground_truth|anomaly|expected|label", n)]
    codes = {finding for _, finding in c.EXPECTED.values()}
    leaks = [
        f"{table}.{column}: {value}"
        for table, rows in data.erp.items() for row in rows for column, value in row.items()
        if isinstance(value, str) and (value in c.EXPECTED or any(code in value for code in codes))
    ]
    assert not leaks, show(leaks)


# ---------------------------------------------------------------- 表结构与通用约定（3.1、3.2）


def test_tables_and_columns(data):
    assert c.ERP_TABLES.keys() <= data.erp.keys(), f"缺少表 {c.ERP_TABLES.keys() - data.erp.keys()}"
    con = sqlite3.connect(data.dir / "erp.db")
    actual = {t: {row[1] for row in con.execute(f"PRAGMA table_info({t})")} for t in c.ERP_TABLES}
    con.close()
    assert actual == c.ERP_TABLES
    assert set(data.truth_tables) == {"ground_truth"}
    assert data.truth and set(data.truth[0]) == c.TRUTH_COLUMNS


def test_ids_and_references(data):
    ids = {t: [row["id"] for row in data.erp[t]] for t in c.ID_PREFIX}
    for table, prefix in c.ID_PREFIX.items():
        assert len(set(ids[table])) == len(ids[table]), f"{table} 的 ID 重复"
        assert not [i for i in ids[table] if not i.startswith(prefix)], f"{table} 的 ID 前缀不是 {prefix}"

    cities = {row["name"] for row in data.erp["city"]}
    targets = {table: set(values) for table, values in ids.items()} | {"city": cities}
    references = [  # 表、列、指向的表、能否为空
        ("employee", "manager_id", "employee", True), ("employee", "city", "city", False),
        ("expense_report", "employee_id", "employee", False), ("expense_report", "approver_id", "employee", False),
        ("expense_item", "report_id", "expense_report", False), ("expense_item", "city", "city", False),
        ("expense_item", "receipt_id", "receipt", True), ("expense_item", "card_transaction_id", "card_transaction", True),
        ("expense_item_attendee", "item_id", "expense_item", False), ("expense_item_attendee", "attendee_id", "attendee", False),
        ("card_transaction", "employee_id", "employee", False), ("trip_request", "employee_id", "employee", False),
        ("trip_request", "city", "city", False), ("calendar_event", "employee_id", "employee", False),
        ("calendar_event", "city", "city", False), ("approval_record", "report_id", "expense_report", False),
        ("approval_record", "approver_id", "employee", False),
    ]
    broken = [
        f"{table}.{column} = {row[column]!r}"
        for table, column, target, nullable in references for row in data.erp[table]
        if not (row[column] in targets[target] or (nullable and row[column] is None))
    ]
    assert not broken, show(broken)


def test_money_is_integer_cents(data):
    values = [(t, k, v) for t, rows in data.erp.items() for row in rows for k, v in row.items() if k.endswith("_cents")]
    values += [("receipt", r["id"], json.loads(r["extracted_json"])["amount"]) for r in data.erp["receipt"]]
    assert values
    bad = [v for v in values if type(v[2]) is not int or v[2] <= 0]
    assert not bad, show(bad)


def test_dates_are_iso_and_shanghai(data):
    bad = []
    for table, rows in data.erp.items():
        for row in rows:
            for column, value in row.items():
                if value is None:
                    continue
                if column in {"date", "start_date", "end_date", "hired_on"} and not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
                    bad.append((table, column, value))
                if column in {"submitted_at", "acted_at", "approved_at"}:
                    if datetime.fromisoformat(value).utcoffset() not in (None, timedelta(hours=8)):
                        bad.append((table, column, value))
    assert not bad, show(bad)
    # 字符串比较要等价于时间比较，所以写法必须统一
    stamps = [r["submitted_at"] for r in data.erp["expense_report"]] + [r["acted_at"] for r in data.erp["approval_record"]]
    stamps += [t["approved_at"] for t in data.erp["trip_request"] if t["approved_at"]]
    assert len({re.sub(r"\d", "0", s) for s in stamps}) == 1, "时间戳的格式不统一"


def test_item_fields(data, oracle):
    bad = []
    cards = {t["id"]: t for t in data.erp["card_transaction"]}
    for item in oracle.items.values():
        checks = {
            "category": item["category"] in c.CATEGORIES,
            "payment_method": item["payment_method"] in c.PAYMENT_METHODS,
            "currency": item["currency"] == "CNY",
            "quantity": item["quantity"] >= 1 if item["category"] == "lodging" else item["quantity"] == 1,
            "费用日期晚于提交日期": item["date"] <= item["submitted_at"][:10],
            "招待没有参会人": item["category"] != "entertainment" or oracle.item_attendees[item["id"]],
        }
        if item["card_transaction_id"]:
            card = cards[item["card_transaction_id"]]
            checks["卡交易与条目不符"] = (card["employee_id"], card["amount_cents"], item["payment_method"]) == (
                item["employee_id"], item["amount_cents"], "corporate_card"
            )
        bad += [(item["id"], name) for name, ok in checks.items() if not ok]
    assert not bad, show(bad)


def test_receipts_match_items(oracle):
    bad = []
    for item in oracle.items.values():
        if not item["receipt_id"]:
            continue
        receipt = item["receipt"]
        if not receipt.keys() >= {"merchant", "amount", "issued_at", "invoice_no"}:
            bad.append((item["id"], "缺少字段", sorted(receipt)))
            continue
        if not re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d", receipt["issued_at"]):
            bad.append((item["id"], "issued_at 没有精确到分钟", receipt["issued_at"]))
        if (receipt["merchant"], receipt["amount"]) != (item["merchant"], item["amount_cents"]):
            bad.append((item["id"], "商户或金额与条目不符"))
        nights = item["quantity"] if item["category"] == "lodging" else 0
        latest = (date.fromisoformat(item["date"]) + timedelta(days=nights)).isoformat()
        if not item["date"] <= receipt["issued_at"][:10] <= latest:
            bad.append((item["id"], "收据日期与条目不符"))
    assert not bad, show(bad)


def test_holidays(data):
    kinds = defaultdict(set)
    for row in data.erp["holiday"]:
        kinds[row["kind"]].add(row["date"])
    assert set(kinds) == {"holiday", "makeup_workday"}
    assert not kinds["holiday"] & kinds["makeup_workday"]
    assert all(date.fromisoformat(d).weekday() >= 5 for d in kinds["makeup_workday"]), "调休上班日应当是周末"
    submitted = [r["submitted_at"][:10] for r in data.erp["expense_report"]]
    assert any(min(submitted) <= d <= max(submitted) for d in kinds["holiday"]), "数据期间内没有节假日"


def test_policy_config(data, oracle):
    rates = data.erp["policy_rate"]
    assert {r["category"] for r in rates} == c.CATEGORIES
    assert {r["basis"] for r in rates} == {"single", "daily", "monthly"}
    assert {(r["warn_pct"], r["error_pct"]) for r in rates} == {(10, 20)}
    assert {r["basis"] for r in rates if r["category"] == "entertainment"} == {"single"}, "招待只配单笔限额"
    assert c.PARAM_KEYS <= oracle.params.keys()
    assert all(row["policy_ref"] for row in rates + data.erp["policy_param"])
    bad = []
    for item in oracle.items.values():
        found = oracle.rates(item)
        if not found:
            bad.append((item["id"], item["category"], "没有匹配的限额"))
        bad += [(item["id"], basis, "匹配到多行限额") for basis, rows in found.items() if len(rows) > 1]
    assert not bad, show(bad)


# ---------------------------------------------------------------- 规模与审批（3.3、3.4 附加要求 8）


def test_scale(data):
    reports = data.erp["expense_report"]
    assert len(data.erp["employee"]) == 50
    assert len(reports) == 300
    assert 1350 <= len(data.erp["expense_item"]) <= 1650
    assert {i["report_id"] for i in data.erp["expense_item"]} == {r["id"] for r in reports}, "有报销单没有条目"
    assert 7 <= len({r["approver_id"] for r in reports}) <= 9
    submitted = sorted(datetime.fromisoformat(r["submitted_at"]) for r in reports)
    assert 160 <= (submitted[-1] - submitted[0]).days <= 190, "提交时间应覆盖约 6 个月"
    assert len(set(submitted)) == 300, "提交时间重复，学习曲线的顺序不确定"


def test_reports_are_waiting_for_audit(data):
    assert {r["status"] for r in data.erp["expense_report"]} == {"manager_approved"}
    assert data.erp["audit_decision"] == []


def test_approval_records(data, oracle):
    records = defaultdict(list)
    for record in sorted(data.erp["approval_record"], key=lambda r: r["acted_at"]):
        records[record["report_id"]].append(record)
    bad = []
    for report in data.erp["expense_report"]:
        own = records[report["id"]]
        checks = {
            "审批人不是直属上级": report["approver_id"] == oracle.employees[report["employee_id"]]["manager_id"],
            "最后一条应为通过，之前只能是驳回": [r["action"] for r in own] == ["reject"] * (len(own) - 1) + ["approve"],
            "审批记录的审批人与报销单不符": {r["approver_id"] for r in own} == {report["approver_id"]},
        }
        bad += [(report["id"], name) for name, ok in checks.items() if not ok]
    assert not bad, show(bad)


def test_rejection_rates(data, oracle):
    weak = {oracle.reports[r["report_id"]]["approver_id"] for r in data.truth if r["anomaly_code"] == "B6"}
    assert 1 <= len(weak) <= 2, "B6 应集中在 1–2 名审批人"
    bad = []
    for approver, records in oracle.approvals.items():
        rate = sum(r["action"] == "reject" for r in records) / len(records)
        if not (rate == 0 if approver in weak else 0.08 <= rate <= 0.15):
            bad.append((approver, f"驳回率 {rate:.1%}"))
    assert not bad, show(bad)


# ---------------------------------------------------------------- 标注（3.4、3.6）


def test_truth_rows_are_well_formed(data, oracle):
    bad, verdicts = [], defaultdict(set)
    for row in data.truth:
        code, report_id, item_id = row["anomaly_code"], row["report_id"], row["item_id"]
        verdict, finding = c.EXPECTED[code]
        others = [r for r in data.truth if r["report_id"] == report_id and r["anomaly_code"] != "B6"]
        if code == "B6" and others:
            verdict = c.EXPECTED[others[0]["anomaly_code"]][0]
        verdicts[report_id].add(row["expected_verdict"])
        checks = {
            "期望结论": row["expected_verdict"] == verdict,
            "原因代码": row["expected_finding_code"] == finding,
            "难度档": row["tier"] in {"easy", "hard"},
            "item_id": item_id is None if code == "B6" else item_id in {i["id"] for i in oracle.report_items[report_id]},
            "人工理由": bool(row["human_reason"]) and not re.search(r"\b[ABC][1-6]\b|[A-Z]+_[A-Z]+", row["human_reason"]),
        }
        bad += [(report_id, code, name) for name, ok in checks.items() if not ok]
    assert not bad, show(bad)
    assert all(len(v) == 1 for v in verdicts.values()), "同一张单的期望结论不一致"


def test_human_reasons_vary(data):
    reasons = defaultdict(set)
    for row in data.truth:
        reasons[row["anomaly_code"]].add(row["human_reason"])
    assert not [code for code, texts in reasons.items() if len(texts) < 2], "每类用例的理由至少要有两种措辞（9.3）"


def test_case_counts_and_tiers(data):
    cases = [r for r in data.truth if r["anomaly_code"] != "B6"]
    assert Counter(r["anomaly_code"] for r in cases) == c.CASE_COUNT
    assert max(Counter(r["report_id"] for r in cases).values()) == 1, "除 B6 外，每张单最多一个用例"
    for code, total in c.CASE_COUNT.items():
        hard = sum(r["tier"] == "hard" for r in cases if r["anomaly_code"] == code)
        assert hard in ({0} if code in c.EASY_ONLY else {total // 2, total - total // 2}), f"{code} 有 {hard} 个困难档"

    busy = {r["report_id"] for r in cases}
    alone = Counter(r["tier"] for r in data.truth if r["anomaly_code"] == "B6" and r["report_id"] not in busy)
    assert min(alone["easy"], alone["hard"]) >= 5, f"不含其他用例的 B6 两档各需至少 5 张，实际 {dict(alone)}"


def test_labels_match_data(data, oracle):
    """最重要的一项：从数据独立推出的用例，必须与标注完全一致。"""
    labels = defaultdict(list)
    for row in data.truth:
        labels[row["report_id"]].append(row)
    problems = []
    for report_id in oracle.reports:
        derived = {f.code: f for f in oracle.findings(report_id)}
        if len(derived) < len(oracle.findings(report_id)):
            problems.append(f"{report_id} 同类异常出现多次：{oracle.findings(report_id)}")
        rows = {r["anomaly_code"]: r for r in labels[report_id]}
        problems += [f"{report_id} 标了 {code}，数据推不出来" for code in rows.keys() - derived.keys()]
        problems += [f"{report_id} 数据符合 {code}，但没有标注" for code in derived.keys() - rows.keys()]
        for code in rows.keys() & derived.keys():
            row, finding = rows[code], derived[code]
            if row["tier"] != finding.tier:
                problems.append(f"{report_id} {code} 标为 {row['tier']}，数据是 {finding.tier}")
            if finding.items and row["item_id"] not in finding.items:
                problems.append(f"{report_id} {code} 标在 {row['item_id']}，应为 {sorted(finding.items)} 之一")
    assert not problems, show(sorted(problems))


def test_no_anomaly_outside_the_spec(oracle):
    problems = oracle.unexplained()
    assert not problems, show(problems)


# ---------------------------------------------------------------- 正常单不能自相矛盾（3.4 附加要求 9）
# 这些问题规则和标注都查不出来，但 agent 会发现，并被误算成误报


def clock(item):
    return item["receipt"].get("issued_at", "")


def test_nobody_spends_in_a_city_after_flying_out(oracle):
    bad = []
    for items in oracle.report_items.values():
        flights = [i for i in items if i["category"] == "airfare" and i["description"].startswith(i["city"])]  # 「北京至深圳」，从出差地飞回
        for flight in flights:
            bad += [
                (i["id"], i["description"], clock(i), "晚于返程", clock(flight)) for i in items
                if i["city"] == flight["city"] and i["category"] not in ("airfare", "lodging")
                and (i["date"] > flight["date"] or (i["date"] == flight["date"] and clock(i) > clock(flight)))
            ]
    assert not bad, show(bad)


def test_every_trip_has_a_way_back(oracle):
    bad = []
    for report_id, items in oracle.report_items.items():
        out = [i for i in items if i["category"] == "airfare" and not i["description"].startswith(i["city"])]
        back = [i for i in items if i["category"] == "airfare" and i["description"].startswith(i["city"])]
        if len(out) != len(back):
            bad.append((report_id, [i["description"] for i in items if i["category"] == "airfare"]))
    assert not bad, show(bad)


def test_purpose_covers_the_expenses(oracle):
    """事由只提一种用途时，不能混进别的费用。"""
    bad = []
    for report_id, report in oracle.reports.items():
        kinds = {i["category"] for i in oracle.report_items[report_id]}
        rides = [i for i in oracle.report_items[report_id] if "加班" in i["description"] or i["category"] == "misc"]
        checks = {
            "只说加班，却有采购": not ("加班" in report["purpose"] and "misc" in kinds),
            "只说采购，却有别的": not ("采购" in report["purpose"] and kinds != {"misc"}),
            "只说拜访，却有加班或采购": not (c.VISIT in report["purpose"] and rides and "日常费用" not in report["purpose"]),
        }
        bad += [(report_id, report["purpose"], sorted(kinds), name) for name, ok in checks.items() if not ok]
    assert not bad, show(bad)


def test_rides_go_where_they_say(data, oracle):
    customers = {e["customer"] for e in data.erp["calendar_event"] if e["customer"]}
    private = {row["item_id"] for row in data.truth if row["anomaly_code"] == "B5"}
    homes, bad = defaultdict(set), []
    for item in oracle.items.values():
        destination = item["receipt"].get("destination")
        if item["category"] != "ground_transport" or not destination:
            continue
        if "加班" in item["description"]:
            homes[item["employee_id"]].add(destination)
        named = [name for name in customers if name in item["description"]]
        if named and destination not in named and item["id"] not in private:
            bad.append((item["id"], item["description"], destination))
    bad += [(who, "回了不同的家", sorted(places)) for who, places in homes.items() if len(places) > 1]
    assert not bad, show(bad)


def test_people_have_different_names(data):
    names = [p["name"] for p in data.erp["employee"] + data.erp["attendee"]]
    assert len(set(names)) == len(names), [n for n, k in Counter(names).items() if k > 1]


# ---------------------------------------------------------------- 各类用例的埋法与附加要求（3.4）


def cases(data, oracle, code):
    return [(row, oracle.items.get(row["item_id"])) for row in data.truth if row["anomaly_code"] == code]


@pytest.mark.parametrize("code, percent, level", [("A1", 130, ERROR), ("A2", 115, WARNING)])
def test_over_limit_amounts(data, oracle, code, percent, level):
    for row, item in cases(data, oracle, code):
        [rate] = oracle.rates(item)["single"]
        assert oracle.level(item) == level
        assert abs(item["amount_cents"] * 100 - rate["limit_cents"] * percent * item["quantity"]) <= 100 * item["quantity"]
        assert code != "A1" or item["category"] == "lodging" or row["tier"] == "easy"


def approved_trips(oracle, row, item):
    return [
        t for t in oracle.trips_on(item["employee_id"], item["date"])
        if t["approved_at"] and t["approved_at"] <= oracle.reports[row["report_id"]]["submitted_at"]
    ]


def test_a1_holds_a_contrast_for_each_convention(data, oracle):
    """附加要求 6：每种惯例都有同样在已获批出差期间、却应退回的超标，否则「出差期间超标一律放行」也能全对。"""
    contrasts = Counter(
        item["category"] for row, item in cases(data, oracle, "A1")
        if approved_trips(oracle, row, item)
        and not any(c.OVER_LIMIT_NOTE.search(t["approval_note"] or "") for t in approved_trips(oracle, row, item))
    )
    assert contrasts["lodging"] >= 1 and contrasts["airfare"] == 2 and contrasts["ground_transport"] == 2, contrasts


@pytest.mark.parametrize("code, category, highest", [("C3", "airfare", 160), ("C4", "ground_transport", 150)])
def test_conventions_are_clear_over_limit_on_trips(data, oracle, code, category, highest):
    """C3、C4 明确超过错误线，又不至于离谱，并且都在已获批的出差期间。"""
    for row, item in cases(data, oracle, code):
        [rate] = oracle.rates(item)["single"]
        assert item["category"] == category and oracle.level(item) == ERROR
        assert item["amount_cents"] * 100 <= rate["limit_cents"] * highest
        assert approved_trips(oracle, row, item), item["id"]


def test_convention_words_also_appear_in_normal_reports(data, oracle):
    """附加要求 6：改签和机场在正常单里也有，单看这两个词不能判断。"""
    labelled = {row["item_id"] for row in data.truth}
    normal = [i for i in oracle.items.values() if i["id"] not in labelled and oracle.level(i) == 0]
    route = lambda i: (i["receipt"].get("origin") or "") + (i["receipt"].get("destination") or "")
    assert sum(i["category"] == "airfare" and c.REBOOK in i["description"] for i in normal) >= 3
    assert sum(i["category"] == "ground_transport" and c.AIRPORT in i["description"] + route(i) for i in normal) >= 10


def test_c1_comes_from_two_expos(data, oracle):
    trips = {}
    for _, item in cases(data, oracle, "C1"):
        own = [
            t for t in oracle.trips_on(item["employee_id"], item["date"])
            if c.EXPO in t["purpose"] and t["city"] == item["city"]
        ]
        assert own, f"{item['id']} 没有对应的展会出差申请"
        trips |= {t["id"]: t for t in own}
    expos = []  # 同城且日期相连的出差算同一次展会
    for trip in sorted(trips.values(), key=lambda t: (t["city"], t["start_date"])):
        if expos and expos[-1]["city"] == trip["city"] and trip["start_date"] <= expos[-1]["end"]:
            expos[-1]["end"] = max(expos[-1]["end"], trip["end_date"])
        else:
            expos.append({"city": trip["city"], "end": trip["end_date"]})
    assert len(expos) == 2, expos


def test_c2_are_rides(data, oracle):
    assert {i["category"] for _, i in cases(data, oracle, "C2")} == {"ground_transport"}


def test_b5_hard_cases_are_friday_nights_with_customer_name(data, oracle):
    customers = {e["customer"] for e in data.erp["calendar_event"] if e["customer"]}
    customers |= {a["organization"] for a in data.erp["attendee"]}
    for row, item in cases(data, oracle, "B5"):
        if row["tier"] == "hard":
            assert date.fromisoformat(item["date"]).weekday() == 4, item["date"]
            assert any(name in item["description"] for name in customers), item["description"]


def test_b5_is_concentrated_without_shortcut(data, oracle):
    """附加要求 2、3：集中在少数员工，而这些员工也有同样多的正当打车。"""
    bad_rides = {i["id"]: i["employee_id"] for _, i in cases(data, oracle, "B5")}
    anomalies = Counter(bad_rides.values())
    assert 3 <= len(anomalies) <= 4
    legit = Counter(
        i["employee_id"] for i in oracle.items.values()
        if i["category"] == "ground_transport" and i["id"] not in bad_rides and c.VISIT in (i["description"] or "")
        and oracle.off_hours(i) and oracle.visits_on(i["employee_id"], i["date"])
    )
    assert all(legit[who] >= count for who, count in anomalies.items()), f"异常 {anomalies}，正当 {legit}"


def test_b6_approvers_also_have_clean_reports(data, oracle):
    """附加要求 3：审批人名下未超标的单，不少于超标的单。"""
    for approver in {oracle.reports[row["report_id"]]["approver_id"] for row, _ in cases(data, oracle, "B6")}:
        approved = [r["report_id"] for r in oracle.approvals[approver]]
        assert sum(r in oracle.over_limit_reports for r in approved) * 2 <= len(approved)


def test_cases_are_spread_over_time(data, oracle):
    """附加要求 4。C1 集中在两次展会、B6 要先积累审批，两者不适用。"""
    start = min(r["submitted_at"] for r in oracle.reports.values())
    end = max(r["submitted_at"] for r in oracle.reports.values())
    middle = datetime.fromisoformat(start) + (datetime.fromisoformat(end) - datetime.fromisoformat(start)) / 2
    bad = []
    for code in c.CASE_COUNT.keys() - {"C1"}:
        times = [oracle.reports[row["report_id"]]["submitted_at"] for row, _ in cases(data, oracle, code)]
        early = sum(datetime.fromisoformat(t) < middle for t in times) / len(times)
        months = len({t[:7] for t in times})
        if not 0.3 <= early <= 0.7 or months < 4:
            bad.append((code, f"前半段占 {early:.0%}，分布在 {months} 个月"))
    assert not bad, show(bad)
