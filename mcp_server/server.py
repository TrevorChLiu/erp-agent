"""把 erp_core 暴露为 MCP 工具（stdio）。

环境变量 ERP_DB_PATH 指定数据库，RUN_ID 标识这次运行（用于日志和审计结论），
AUDIT_GROUP 指定实验组（spec 9.1），MEMORY_DB_PATH 指定记忆库，只有 G2 使用。
某组不能用的工具不注册，而不是注册后返回错误。
工具的文档字符串会原样发给模型，是写给 agent 看的。
"""

import functools
import logging
import os
import sys
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, WithJsonSchema
from pydantic_core import to_json

from erp_core import audit, db, models, policy_engine, policy_rag
from erp_core.memory import Memory

log = logging.getLogger(__name__)
server = FastMCP("erp")
GROUP = os.environ.get("AUDIT_GROUP", "G0")
WITH_POLICY = ("G1", "G2")
WITH_MEMORY = ("G2",)
ENTITY_TYPES = ("employee", "approver", "attendee", "merchant")


class ErrorDetail(BaseModel):
    code: Literal["NOT_FOUND", "INVALID_ARGUMENT", "INTERNAL"]
    message: str


class ToolError(BaseModel):
    error: ErrorDetail


def tool(function, groups=None):
    """注册工具，错误转成 error 对象返回，不让异常中断 agent。groups 不含当前实验组时不注册，但函数照常可以调用。"""

    @functools.wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except db.QueryError as error:
            return ToolError(error=ErrorDetail(code=error.code, message=error.message))
        except Exception:
            log.exception("%s 执行失败", function.__name__)
            return ToolError(error=ErrorDetail(code="INTERNAL", message="服务内部错误，请稍后重试"))

    return server.tool()(call) if groups is None or GROUP in groups else call


def query(function=None, *, groups=None):
    """注册只读的查询工具，并把每次调用记入日志，供提交结论时核对证据。"""
    if function is None:
        return lambda inner: query(inner, groups=groups)

    @functools.wraps(function)
    def logged(**kwargs):
        try:
            result = function(**kwargs)
        except db.QueryError as error:
            call_log().record(function.__name__, kwargs, error=error.code)
            raise
        call_log().record(function.__name__, kwargs, result_json=to_json(result).decode())
        return result

    return tool(logged, groups)


def connect(**options):
    return db.connect(os.environ["ERP_DB_PATH"], **options)


def call_log():
    return audit.CallLog.beside(os.environ["ERP_DB_PATH"], os.environ.get("RUN_ID", "manual"))


def memory():
    """只有带记忆的实验组才读写记忆。每次调用时读环境变量，方便测试切换。"""
    if os.environ.get("AUDIT_GROUP", "G0") in WITH_MEMORY and os.environ.get("MEMORY_DB_PATH"):
        return Memory(os.environ["MEMORY_DB_PATH"])
    return None


def require_memory():
    store = memory()
    if store is None:
        raise db.QueryError("INVALID_ARGUMENT", "这次运行没有开启记忆")
    return store


@query
def get_report(report_id: str) -> models.Report | ToolError:
    """读取一张报销单：事由、全部费用条目、参会人和收据抽取结果。

    金额单位为元。住宿的 quantity 是晚数，amount 是总价。day_type 已考虑节假日和调休。
    receipt 为空表示没有收据；is_official 为空表示不确定是否公职人员。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_report()


@query
def get_item(report_id: str, item_id: str) -> models.Item | ToolError:
    """读取单条费用，包括更早报销单里的。用来比较 check_report 报告的重复费用。

    report_id 填正在审核的报销单，不是这条费用所属的单。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_item(item_id)


@query
def get_employee(employee_id: str) -> models.Employee | ToolError:
    """读取员工信息：职级、部门、常驻城市、直属上级。"""
    with connect() as con:
        return db.get_employee(con, employee_id)


@query
def get_trips(report_id: str, date_from: str, date_to: str) -> list[models.Trip] | ToolError:
    """查询报销人在某段日期内的出差申请，只要有一天重叠就会返回。

    report_id 填正在审核的报销单。日期格式为 YYYY-MM-DD，首尾都包含。没有记录时返回空列表。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_trips(date_from, date_to)


@query
def get_calendar(report_id: str, date_from: str, date_to: str) -> list[models.CalendarEvent] | ToolError:
    """查询报销人在某段日期内的日历，用来核对事由。customer 为空表示内部会议。

    report_id 填正在审核的报销单。日期格式为 YYYY-MM-DD，首尾都包含。没有记录时返回空列表。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_calendar(date_from, date_to)


@query
def get_employee_history(report_id: str, months: int) -> models.EmployeeHistory | ToolError:
    """统计报销人最近几个月的费用，按月份和类别汇总，包含正在审核的这张单。

    report_id 填正在审核的报销单，months 为往前推的月数。rule_hit_count 是其中违反过政策规则的条数。
    """
    with connect() as con:
        return policy_engine.employee_history(db.Snapshot(con, report_id), months)


@query
def get_approver_stats(report_id: str) -> models.ApproverStats | ToolError:
    """查询这张单的审批人到目前为止的审批情况，用来判断审批是否流于形式。比率都是 0–1。

    over_limit_rate 是他批准的单中有费用单笔超标的比例，overall_over_limit_rate 是全公司的同一比例，用来对照。
    """
    with connect() as con:
        return policy_engine.approver_stats(db.Snapshot(con, report_id))


@query
def get_attendee_history(report_id: str, attendee_id: str, days: int) -> list[models.AttendeeRecord] | ToolError:
    """查询某位参会人最近被公司哪些员工招待过，包含正在审核的这张单。

    report_id 填正在审核的报销单，days 为往前推的天数。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_attendee_history(attendee_id, days)


@query
def check_report(report_id: str) -> models.PolicyCheck | ToolError:
    """用政策规则检查一张报销单。金额、重复和收据的判断以这里为准，不要自己计算。

    violations：超过限额的费用。level 为 error 表示超过错误线，warning 表示只超过警告线。
        amount 是参与比较的金额：住宿为每晚单价，每日或每月限额为累计额；threshold 是被越过的那条线。
    duplicates：[本单条目, 更早的条目]，两条的金额、日期、币种、类别、商户完全相同。
    missing_receipts：超过免收据额度却没有收据的条目。
    review_flags：需要人工关注的条目，official_attendee 表示招待了公职人员。
    routing_hints：建议是否做上下文核查和历史模式检查，以及原因。

    命中规则不等于违规，可能有合理解释；没有命中也不代表没有问题。
    """
    with connect() as con:
        return policy_engine.check_report(db.Snapshot(con, report_id))


@tool
def submit_decision(
    decision: Annotated[dict, WithJsonSchema(audit.tool_schema())],
) -> audit.SubmitResult | ToolError:
    """提交审计结论。每张单最后都要提交一次。

    代码会核对格式、证据，以及与 check_report 是否一致。accepted 为 true 表示已保存。
    accepted 为 false 时，按 errors 修正后再提交一次；final 为 true 时不要再提交。
    """
    report_id = decision.get("report_id")
    if not isinstance(report_id, str):
        raise db.QueryError("INVALID_ARGUMENT", "decision 缺少 report_id")
    with connect(writable=True) as con:
        return audit.submit_decision(db.Snapshot(con, report_id), call_log(), decision, memory())


@query(groups=WITH_POLICY)
def search_policy(query: str, k: int = 3) -> list[models.PolicyClause] | ToolError:
    """按问题查公司报销政策，返回最相关的几条完整条款和编号。结果为空表示政策没有规定。

    query 用自然语言写要判断的情况，例如「非工作时间以拜访客户为由打车」。引用条款时，把 ref 写进结论的 policy_ref。
    """
    if not query.strip() or k < 1:
        raise db.QueryError("INVALID_ARGUMENT", "query 不能为空，k 应为正整数")
    return policy_rag.search(query, k)


@query(groups=WITH_MEMORY)
def recall_similar_cases(report_id: str, k: int = 5, item_id: str | None = None) -> list[models.RecalledCase] | ToolError:
    """查找与这张单相似的历史案例，包括审计员的最终裁决和理由。只包含这张单提交之前审过的。

    不指定 item_id 时，每条费用各找几个同类别的先例；指定 item_id 时只找这一条费用的先例，适合对某条费用有疑问时用。
    decided_by 为「审计员改判」或「审计员确认」的案例比 agent 自己的判断可靠。情况与本单相同时可以参照，
    并把案例编号写进结论的 precedents；情况不同时不要参照。
    """
    if k < 1:
        raise db.QueryError("INVALID_ARGUMENT", f"k 应为正整数，收到 {k}")
    memory = require_memory()
    with connect() as con:
        snapshot = db.Snapshot(con, report_id)
        if item_id is not None and item_id not in {item.id for item in snapshot.get_report().items}:
            raise db.QueryError("INVALID_ARGUMENT", f"{item_id} 不是 {report_id} 的条目")
        return memory.recall(snapshot, k, item_id)


@query(groups=WITH_MEMORY)
def get_entity_profile(report_id: str, entity_type: str, entity_id: str) -> models.EntityProfile | ToolError:
    """查询员工、审批人、参会人或商户的画像：有效的风险标签、审过几张单、被标出过几张、被审计员放行过的例外。

    entity_type 为 employee、approver、attendee 或 merchant；merchant 的 entity_id 填商户名。
    """
    if entity_type not in ENTITY_TYPES:
        raise db.QueryError("INVALID_ARGUMENT", f"entity_type 应为 {'、'.join(ENTITY_TYPES)} 之一")
    with connect() as con:
        snapshot = db.Snapshot(con, report_id)
        return require_memory().profile(snapshot.as_of, f"{entity_type}:{entity_id}")


@query(groups=WITH_MEMORY)
def get_active_rules(report_id: str) -> list[models.Rule] | ToolError:
    """查询从审计员以往裁决中归纳、已经确认启用的规则，只返回与这张单的费用类别相关的。

    规则是参考，不能代替核对记录。依据某条规则下结论时，把规则编号写进 precedents。
    """
    with connect() as con:
        return require_memory().active_rules(db.Snapshot(con, report_id))


def main():
    path = os.environ.get("ERP_DB_PATH")
    if not path or not Path(path).is_file():
        sys.exit(f"ERP_DB_PATH 没有指向已有的数据库：{path!r}")
    server.run("stdio")


if __name__ == "__main__":
    main()
