"""审计结论的格式与原因代码（spec 6.3、6.4）。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SEVERITY = {"pass": 0, "return": 1, "escalate": 2}
MIN_CONFIDENCE = 0.6  # 低于这个置信度一律升级人工

# 原因代码 → 对结论的影响。pass 表示不改变结论，或抵消了规则命中
ITEM_EFFECTS = {
    "OVER_LIMIT_ERROR": "return",
    "OVER_LIMIT_WARNING": "pass",
    "DUPLICATE": "return",
    "MISSING_RECEIPT": "return",
    "ITINERARY_MISMATCH": "escalate",
    "SPLIT_EXPENSE": "escalate",
    "FREQUENT_ENTERTAINMENT": "escalate",
    "OFFICIAL_ENTERTAINMENT": "escalate",
    "OFF_HOURS_RIDE": "escalate",
    "APPROVED_EXCEPTION": "pass",
    "LEGIT_REPEAT": "pass",
    "OTHER": "escalate",
}
REPORT_EFFECTS = {"WEAK_APPROVER": "pass", "OTHER": "escalate"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(_Strict):
    kind: Literal["record", "absence", "stat"] = Field(
        description="record：一条查到过的记录；absence：查过某段日期，没有记录；stat：工具算出的统计"
    )
    id: str | None = Field(None, description="kind 为 record 时必填，即工具返回的编号，以 I-、T-、CAL-、RC-、EMP- 等开头")
    source: Literal["trips", "calendar", "approver_stats", "employee_history"] | None = Field(
        None, description="absence 填 trips（没有出差申请）或 calendar（没有客户拜访）；stat 填 approver_stats 或 employee_history"
    )
    date_from: str | None = Field(None, description="kind 为 absence 时必填，YYYY-MM-DD")
    date_to: str | None = Field(None, description="kind 为 absence 时必填，YYYY-MM-DD")

    @model_validator(mode="after")
    def _complete(self):
        if self.kind == "record" and not self.id:
            raise ValueError("record 证据要写 id")
        if self.kind == "absence" and not (self.source in ("trips", "calendar") and self.date_from and self.date_to):
            raise ValueError("absence 证据的 source 为 trips 或 calendar，并写明 date_from 和 date_to")
        if self.kind == "stat" and self.source not in ("approver_stats", "employee_history"):
            raise ValueError("stat 证据的 source 为 approver_stats 或 employee_history")
        return self


class Finding(_Strict):
    reason: str = Field(min_length=1, description="一两句话说明理由，写给审计员看")
    evidence: list[Evidence] = Field(min_length=1)
    policy_ref: str | None = Field(None, description="政策条款编号，只能用工具返回过的")


class ItemFinding(Finding):
    item_id: str
    code: Literal[tuple(ITEM_EFFECTS)]


class ReportFinding(Finding):
    code: Literal[tuple(REPORT_EFFECTS)]


class Decision(_Strict):
    report_id: str
    verdict: Literal["pass", "return", "escalate"] = Field(description="pass 通过，return 退回，escalate 升级人工")
    confidence: float = Field(ge=0, le=1, description=f"对结论的把握，低于 {MIN_CONFIDENCE} 必须升级人工")
    report_level: list[ReportFinding] = Field([], description="针对整张单或审批人的发现")
    item_level: list[ItemFinding] = Field([], description="针对某条费用的发现")
    precedents: list[str] = Field([], description="引用的历史案例编号，没有就留空")
    questions_for_employee: list[str] = Field([], description="需要员工补充说明的问题，没有就留空")

    @model_validator(mode="after")
    def _explained(self):
        if self.verdict != "pass" and not self.findings:
            raise ValueError("退回或升级人工时，至少要有一条发现")
        return self

    @property
    def findings(self):
        return [*self.item_level, *self.report_level]


def effect_of(finding):
    return (ITEM_EFFECTS if isinstance(finding, ItemFinding) else REPORT_EFFECTS)[finding.code]


def expected_verdict(decision):
    """多条发现取最严重的；把握不足时升级人工。"""
    if decision.confidence < MIN_CONFIDENCE:
        return "escalate"
    return max((effect_of(finding) for finding in decision.findings), key=SEVERITY.get, default="pass")


def tool_schema():
    """给大模型看的参数说明。展开 $ref，因为它嵌在工具参数里时引用会失效。"""
    schema = Decision.model_json_schema()
    definitions = schema.pop("$defs")

    def inline(node: Any):
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(definitions[node["$ref"].rsplit("/", 1)[-1]])
            return {key: inline(value) for key, value in node.items()}
        return [inline(value) for value in node] if isinstance(node, list) else node

    return inline(schema)
