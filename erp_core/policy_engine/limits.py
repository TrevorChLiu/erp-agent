"""限额表：一条费用适用哪些限额，金额处在哪一档。金额单位为分，全程整数。"""

from enum import IntEnum


class PolicyConfigError(Exception):
    """政策配置缺失或有歧义。不能当作合规，所以直接报错。"""


class Level(IntEnum):
    OK = 0
    WARNING = 1
    ERROR = 2


class Policy:
    def __init__(self, con):
        self.rates = con.execute("SELECT * FROM policy_rate").fetchall()
        self.params = {row["key"]: row for row in con.execute("SELECT * FROM policy_param")}
        self._found = {}

    def rates_for(self, expense):
        """适用的限额，{口径: 限额行}。限额行里为空的条件表示不限。"""
        key = tuple(expense[name] for name in ("category", "grade", "city_tier", "attendee_type"))
        if key not in self._found:
            self._found[key] = self._match(*key)
        return self._found[key]

    def _match(self, category, grade, city_tier, attendee_type):
        found = {}
        for rate in self.rates:
            if (
                rate["category"] == category
                and rate["grade_band"] in (None, grade)
                and rate["city_tier"] in (None, city_tier)
                and rate["attendee_type"] in (None, attendee_type)
            ):
                if rate["basis"] in found:
                    raise PolicyConfigError(f"{category} 的 {rate['basis']} 限额匹配到多行：{found[rate['basis']]['id']}、{rate['id']}")
                found[rate["basis"]] = rate
        if not found:
            raise PolicyConfigError(f"没有适用的限额：类别 {category}，职级 {grade}，城市等级 {city_tier}，参会人 {attendee_type}")
        return found

    def single_level(self, expense):
        """单笔口径的档位，住宿按每晚比较。"""
        rate = self.rates_for(expense).get("single")
        return level_of(expense["amount_cents"], rate, expense["quantity"]) if rate else Level.OK

    def param(self, key):
        if key not in self.params:
            raise PolicyConfigError(f"缺少政策参数 {key}")
        return self.params[key]


def level_of(cents, rate, quantity=1):
    """严格大于才算越线。两边同乘 100 和数量，避免除法和浮点数。"""
    scaled, limit = cents * 100, rate["limit_cents"] * quantity
    if scaled > limit * (100 + rate["error_pct"]):
        return Level.ERROR
    if scaled > limit * (100 + rate["warn_pct"]):
        return Level.WARNING
    return Level.OK
