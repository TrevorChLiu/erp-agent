"""确定性政策引擎（spec 第 5 节）。金额比较、重复判定、收据检查都在这里，不交给大模型。"""

from .engine import check_report
from .limits import PolicyConfigError
from .stats import approver_stats, employee_history

__all__ = ["PolicyConfigError", "approver_stats", "check_report", "employee_history"]
