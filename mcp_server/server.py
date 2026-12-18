"""把 erp_core 暴露为 MCP 工具（stdio）。

环境变量 ERP_DB_PATH 指定数据库，RUN_ID 标识这次运行（用于日志和审计结论）。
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

from erp_core import audit, db, models, policy_engine

log = logging.getLogger(__name__)
server = FastMCP("erp")


class ErrorDetail(BaseModel):
    code: Literal["NOT_FOUND", "INVALID_ARGUMENT", "INTERNAL"]
    message: str


class ToolError(BaseModel):
    error: ErrorDetail


def tool(function):
    """注册工具，错误转成 error 对象返回，不让异常中断 agent。"""

    @functools.wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except db.QueryError as error:
            return ToolError(error=ErrorDetail(code=error.code, message=error.message))
        except Exception:
            log.exception("%s 执行失败", function.__name__)
            return ToolError(error=ErrorDetail(code="INTERNAL", message="服务内部错误，请稍后重试"))

    return server.tool()(call)


def query(function):
    """注册只读的查询工具，并把每次调用记入日志，供提交结论时核对证据。"""

    @functools.wraps(function)
    def logged(**kwargs):
        try:
            result = function(**kwargs)
        except db.QueryError as error:
            call_log().record(function.__name__, kwargs, error=error.code)
            raise
        call_log().record(function.__name__, kwargs, result_json=to_json(result).decode())
        return result

    return tool(logged)


def connect(**options):
    return db.connect(os.environ["ERP_DB_PATH"], **options)


def call_log():
    return audit.CallLog.beside(os.environ["ERP_DB_PATH"], os.environ.get("RUN_ID", "manual"))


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
        return audit.submit_decision(db.Snapshot(con, report_id), call_log(), decision)


def main():
    path = os.environ.get("ERP_DB_PATH")
    if not path or not Path(path).is_file():
        sys.exit(f"ERP_DB_PATH 没有指向已有的数据库：{path!r}")
    server.run("stdio")


if __name__ == "__main__":
    main()
