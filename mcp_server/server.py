"""把 erp_core 的查询暴露为 MCP 工具（stdio）。数据库路径由环境变量 ERP_DB_PATH 指定。

工具的文档字符串会原样发给模型，是写给 agent 看的。
"""

import functools
import logging
import os
import sys
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel

from erp_core import db, models

log = logging.getLogger(__name__)
server = FastMCP("erp")


class ErrorDetail(BaseModel):
    code: Literal["NOT_FOUND", "INVALID_ARGUMENT", "INTERNAL"]
    message: str


class ToolError(BaseModel):
    error: ErrorDetail


def tool(function):
    """注册工具：每次调用单独开一个只读连接，错误转成 error 对象返回，不让异常中断 agent。"""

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


def connect():
    return db.connect(os.environ["ERP_DB_PATH"])


@tool
def get_report(report_id: str) -> models.Report | ToolError:
    """读取一张报销单：事由、全部费用条目、参会人和收据抽取结果。

    金额单位为元。住宿的 quantity 是晚数，amount 是总价。day_type 已考虑节假日和调休。
    receipt 为空表示没有收据；is_official 为空表示不确定是否公职人员。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_report()


@tool
def get_employee(employee_id: str) -> models.Employee | ToolError:
    """读取员工信息：职级、部门、常驻城市、直属上级。"""
    with connect() as con:
        return db.get_employee(con, employee_id)


@tool
def get_trips(report_id: str, date_from: str, date_to: str) -> list[models.Trip] | ToolError:
    """查询报销人在某段日期内的出差申请，只要有一天重叠就会返回。

    report_id 填正在审核的报销单。日期格式为 YYYY-MM-DD，首尾都包含。没有记录时返回空列表。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_trips(date_from, date_to)


@tool
def get_calendar(report_id: str, date_from: str, date_to: str) -> list[models.CalendarEvent] | ToolError:
    """查询报销人在某段日期内的日历，用来核对事由。customer 为空表示内部会议。

    report_id 填正在审核的报销单。日期格式为 YYYY-MM-DD，首尾都包含。没有记录时返回空列表。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_calendar(date_from, date_to)


@tool
def get_employee_history(report_id: str, months: int) -> models.EmployeeHistory | ToolError:
    """统计报销人最近几个月的费用，按月份和类别汇总，包含正在审核的这张单。

    report_id 填正在审核的报销单，months 为往前推的月数。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_employee_history(months)


@tool
def get_approver_stats(report_id: str) -> models.ApproverStats | ToolError:
    """查询这张单的审批人到目前为止的通过次数、驳回次数和驳回率（0–1）。"""
    with connect() as con:
        return db.Snapshot(con, report_id).get_approver_stats()


@tool
def get_attendee_history(report_id: str, attendee_id: str, days: int) -> list[models.AttendeeRecord] | ToolError:
    """查询某位参会人最近被公司哪些员工招待过，包含正在审核的这张单。

    report_id 填正在审核的报销单，days 为往前推的天数。
    """
    with connect() as con:
        return db.Snapshot(con, report_id).get_attendee_history(attendee_id, days)


def main():
    path = os.environ.get("ERP_DB_PATH")
    if not path or not Path(path).is_file():
        sys.exit(f"ERP_DB_PATH 没有指向已有的数据库：{path!r}")
    server.run("stdio")


if __name__ == "__main__":
    main()
