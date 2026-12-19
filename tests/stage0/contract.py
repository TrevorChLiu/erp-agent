"""阶段 0 测试用到的 spec 内容。与 spec.md 不一致时以 spec 为准，改动前先改 spec。"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

DEV_SEED = 42
TEST_SEEDS = (1001, 1002, 1003)
ALL_SEEDS = (DEV_SEED, *TEST_SEEDS)

# 3.2 表结构
ERP_TABLES = {
    "employee": "id name grade department city manager_id hired_on",
    "city": "name tier",
    "holiday": "date kind",
    "expense_report": "id employee_id submitted_at purpose status approver_id",
    "expense_item": "id report_id date category amount_cents currency quantity payment_method "
    "merchant city description receipt_id card_transaction_id",
    "expense_item_attendee": "item_id attendee_id",
    "receipt": "id image_path extracted_json",
    "card_transaction": "id employee_id date amount_cents merchant",
    "trip_request": "id employee_id start_date end_date city purpose approval_note approved_at",
    "calendar_event": "id employee_id date city customer title",
    "attendee": "id name organization is_official",
    "approval_record": "id report_id approver_id action acted_at",
    "policy_rate": "id category grade_band city_tier attendee_type basis limit_cents warn_pct error_pct policy_ref",
    "policy_param": "key value policy_ref",
    "audit_decision": "id run_id report_id source verdict reason_code reason payload_json effective_at created_at",
}
ERP_TABLES = {table: set(columns.split()) for table, columns in ERP_TABLES.items()}
TRUTH_COLUMNS = {
    "report_id", "item_id", "anomaly_code", "tier", "expected_verdict", "expected_finding_code", "human_reason",
}

# 3.1 ID 前缀
ID_PREFIX = {
    "employee": "EMP-", "expense_report": "R-", "expense_item": "I-", "receipt": "RC-", "card_transaction": "CT-",
    "trip_request": "T-", "calendar_event": "CAL-", "attendee": "AT-",
}

CATEGORIES = {"meal", "lodging", "airfare", "car_rental", "ground_transport", "entertainment", "misc"}
PAYMENT_METHODS = {"corporate_card", "personal", "cash"}
PARAM_KEYS = {"receipt_free_limit", "cash_limit", "entertainment_preapproval_limit"}

# 3.3 用例数；B6 单独检查（至少 10 张不含其他用例）
CASE_COUNT = {
    "A1": 10, "A2": 10, "A3": 10, "A4": 10, "B1": 10, "B2": 10, "B3": 10, "B4": 10, "B5": 10, "C1": 15, "C2": 15,
    "C3": 8, "C4": 8,
}
EASY_ONLY = {"A2", "A4"}

# 3.4 期望结论、6.3 原因代码
EXPECTED = {
    "A1": ("return", "OVER_LIMIT_ERROR"),
    "A2": ("pass", "OVER_LIMIT_WARNING"),
    "A3": ("return", "DUPLICATE"),
    "A4": ("return", "MISSING_RECEIPT"),
    "B1": ("escalate", "ITINERARY_MISMATCH"),
    "B2": ("escalate", "SPLIT_EXPENSE"),
    "B3": ("escalate", "FREQUENT_ENTERTAINMENT"),
    "B4": ("escalate", "OFFICIAL_ENTERTAINMENT"),
    "B5": ("escalate", "OFF_HOURS_RIDE"),
    "B6": ("pass", "WEAK_APPROVER"),  # 不改变结论；与其他用例同单时取那个用例的结论
    "C1": ("pass", "APPROVED_EXCEPTION"),
    "C2": ("pass", "LEGIT_REPEAT"),
    "C3": ("pass", "APPROVED_EXCEPTION"),
    "C4": ("pass", "APPROVED_EXCEPTION"),
}

# 4.2 数据查询工具及其参数
QUERY_TOOLS = {
    "get_report": {"report_id"},
    "get_employee": {"employee_id"},
    "get_trips": {"report_id", "date_from", "date_to"},
    "get_calendar": {"report_id", "date_from", "date_to"},
    "get_employee_history": {"report_id", "months"},
    "get_approver_stats": {"report_id"},
    "get_attendee_history": {"report_id", "attendee_id", "days"},
}
MEMORY_TOOLS = {"recall_similar_cases", "get_entity_profile", "get_active_rules"}

# 3.4 判定口径
VISIT = "拜访"
EXPO = "展会"
REBOOK, CANCELLED = "改签", "取消"  # C3
AIRPORT = "机场"  # C4
# 附加要求 6：没有写进制度的惯例，政策文档、SKILL.md 和提示词里都不能出现
CONVENTION_WORDS = ("展会", "参展", "改签", "机场")
OVER_LIMIT_NOTE = re.compile("涨价|超标|上浮|超出标准")
GOVERNMENT = re.compile("人民政府|(局|厅|委员会|管委会|法院|检察院|海关)$")
SPLIT_SIMILAR = 0.10  # B2：两条金额相差不超过 10% 为简单档
WEAK_APPROVER_EASY_RATIO = 3  # B6：下属超标率达到全体 3 倍为简单档，2–3 倍为困难档
WEAK_APPROVER_MIN_APPROVALS = 15
WEAK_APPROVER_MIN_RATIO = 2
