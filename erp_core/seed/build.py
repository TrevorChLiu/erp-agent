"""按计划生成每张单的费用、出差、日历和收据。

每名员工的每一天最多属于一段安排（出差、拜访、加班等），这样行程之间不会自相矛盾，
也不会意外产生没有标注的异常。
"""

from datetime import datetime, time, timedelta

from . import reference as ref
from .plan import Conflict, Item

YUAN = 100
ITEM_COUNT = range(1350, 1651)  # spec 3.3
SINGLE_LIMITS = {
    (category, grade, tier): limit * YUAN
    for category, basis, limit, grade, tier, _, _ in ref.POLICY_RATES if basis == "single"
}
TOTAL_LIMITS = {(category, basis): limit * YUAN for category, basis, limit, *_ in ref.POLICY_RATES if basis != "single"}


def _build_order(report):
    """日期最受限制的先排，普通单最后。"""
    if report.legit_ride:
        return 2
    if report.expo:
        return 0
    return {"B3": 1, "B5": 2, None: 4}.get(report.case, 3)


class Builder:
    def __init__(self, rng, reports, people):
        self.rng, self.reports, self.people = rng, reports, people
        self.trips, self.events = [], []
        self.busy = {person: set() for person in people}
        self.spent = {}  # 每日、每月合计
        self.seen = set()  # 已有费用的五项字段，普通费用不能重复
        self.dined = {}  # 参会人 → 被招待的日期
        taken = {person.name for person in people}
        self.names = [name for name in ref.FULL_NAMES if name not in taken]  # 不重名，否则不同单位的同名客人会引起误会
        rng.shuffle(self.names)
        self.homes = {person: rng.choice(ref.HOMES) for person in people}
        self.contacts = {  # 企业联系人多数标 0，少数没填，所以「没填」本身不说明问题
            name: [self._person(name, None if rng.random() < 0.2 else 0) for _ in range(3)]
            for names in ref.CUSTOMERS.values() for name in names
        }
        self.officials = {
            tier: [self._person(f"{city}市{office}", flag) for city in ref.OFFICES for office in ref.GOVERNMENT]
            for tier, flag in (("easy", 1), ("hard", None))
        }

    def build(self):
        for report in sorted(self.reports, key=_build_order):
            if report.items:  # 已作为其他用例的前置单生成
                continue
            if report.legit_ride:
                self._customer_ride(report, real=True)
            elif report.case:
                report.case_item = self._must(getattr(self, f"_case_{report.case.lower()}")(report))
            else:
                self._ordinary(report)
        for report in self.reports:
            report.purpose = report.purpose or self._daily_purpose(report)
        if sum(len(report.items) for report in self.reports) not in ITEM_COUNT:
            raise Conflict("条目总数超出范围")
        self._internal_meetings()

    @property
    def attendees(self):
        return [a for group in (*self.contacts.values(), *self.officials.values()) for a in group]

    def _person(self, organization, is_official):
        return {"name": self.names.pop(), "organization": organization, "is_official": is_official}

    # ---------------------------------------------------------------- 日期与时间

    def _reserve(self, employee, days):
        if self.busy[employee] & set(days):
            raise Conflict("日期冲突")
        self.busy[employee].update(days)
        return days

    def _block(self, report, length):
        """提交日之前一段连续的空闲日期，首尾都是工作日。"""
        options = []
        for gap in range(1, 22):
            block = [report.day - timedelta(days=gap + n) for n in reversed(range(length))]
            if ref.is_workday(block[0]) and ref.is_workday(block[-1]) and not self.busy[report.employee] & set(block):
                options.append(block)
        if not options:
            raise Conflict("员工没有空闲日期")
        return self._reserve(report.employee, self.rng.choice(options[:8]))

    def _free_day(self, report, suits=lambda day: True):
        days = [report.day - timedelta(days=n) for n in range(1, 29)]
        options = [day for day in days if day not in self.busy[report.employee] and suits(day)]
        if not options:
            raise Conflict("员工没有合适的日期")
        return self._reserve(report.employee, [self.rng.choice(options[:12])])[0]

    def _clock(self, start, end):
        """start 到 end 之间的随机时刻，单位为小时，可以带小数。"""
        minutes = self.rng.randrange(int(start * 60), int(end * 60))
        return time(minutes // 60, minutes % 60)

    # ---------------------------------------------------------------- 单条费用

    def _yuan(self, low, high, step=1):
        return self.rng.randrange(low, high + 1, step) * YUAN

    @staticmethod
    def _must(item):
        if item is None:
            raise Conflict("用例的费用放不下")
        return item

    def _add(
        self, report, day, category, amount, merchant, description,
        *, city=None, quantity=1, at=None, receipt=True, route=None, guests=(), repeat=False,
    ):
        """加一条费用。会让每日或每月合计超限时不加，返回 None；repeat 表示故意与已有费用五项相同。"""
        person = report.employee
        key = (person, day, category, merchant, amount)
        totals = {
            (person, category, basis, day if basis == "daily" else (day.year, day.month)): limit
            for (name, basis), limit in TOTAL_LIMITS.items() if name == category
        }
        if any(self.spent.get(total, 0) + amount > limit for total, limit in totals.items()):
            return None
        if key in self.seen and not repeat:
            return None
        self.seen.add(key)
        for total in totals:
            self.spent[total] = self.spent.get(total, 0) + amount

        item = Item(day, category, amount, merchant, city or person.city, description, quantity, guests=tuple(guests))
        large = category in ("airfare", "lodging", "car_rental", "entertainment")
        if self.rng.random() < (0.75 if large else 0.2):
            item.payment = "corporate_card"
            item.card = {"employee": person, "date": day, "amount": amount, "merchant": merchant}
        elif amount <= ref.CASH_LIMIT * YUAN and self.rng.random() < 0.15:
            item.payment = "cash"
        if receipt:
            issued_on = day + timedelta(days=quantity) if category == "lodging" else day
            item.receipt = {
                "merchant": merchant,
                "amount": amount,
                "issued_at": f"{issued_on}T{at or self._clock(9, 18):%H:%M}",
                "invoice_no": str(self.rng.randrange(10**19, 10**20)),
            }
            if category == "ground_transport":
                item.receipt["origin"], item.receipt["destination"] = route
        report.items.append(item)
        return item

    def _meal(self, report, day, note, city=None):
        at = self._clock(11.5, 13.5) if note == "工作午餐" else self._clock(17.5, 20)
        return self._add(
            report, day, "meal", self.rng.randrange(1800, 7200, 50), self.rng.choice(ref.RESTAURANTS), note,
            city=city, at=at, receipt=self.rng.random() < 0.75,
        )

    def _ride(self, report, day, description, route, at, city=None):
        if self.rng.random() < 0.15:  # 有些车票本来就没有起点终点
            route = (None, None)
        return self._add(
            report, day, "ground_transport", self.rng.randrange(1500, 12000, 10), self.rng.choice(ref.RIDES), description,
            city=city, at=at, route=route,
        )

    def _supply(self, report, day):
        merchant, description = self.rng.choice(ref.SUPPLIES)
        amount = self._yuan(20, 600)
        small = amount <= ref.RECEIPT_FREE_LIMIT * YUAN
        return self._add(report, day, "misc", amount, merchant, description, receipt=not small or self.rng.random() < 0.6)

    def _dinner(self, report, day, guests, low=300, high=1800, city=None):
        self._record_dinner(guests, day)
        return self._must(self._add(
            report, day, "entertainment", self._yuan(low, high), self.rng.choice(ref.BANQUETS), self.rng.choice(ref.DINNER_NOTES),
            city=city, at=self._clock(18, 21), guests=guests,
        ))

    def _record_dinner(self, guests, day):
        for guest in guests:
            self.dined.setdefault(id(guest), []).append(day)

    def _guests(self, customer, day):
        """近期没有被招待过的联系人，避免意外形成「一周内多次招待同一人」。"""
        free = [g for g in self.contacts[customer] if all(abs((day - d).days) > 7 for d in self.dined.get(id(g), []))]
        return self.rng.sample(free, min(len(free), self.rng.choice((1, 1, 2))))

    # ---------------------------------------------------------------- 普通场景

    def _ordinary(self, report):
        if report.expo:
            self._expo_trip(report)
            return
        scene = self.rng.choices((self._trip, self._local, self._daily), (28, 34, 38))[0]
        scene(report)

    def _visit(self, employee, day, city, customer):
        self.events.append({"employee": employee, "date": day, "city": city, "customer": customer, "title": "客户拜访"})

    def _trip(self, report, *, city=None, block=None, nights=None, price=None, fare=None):
        """出差。price 为每晚房价、fare 为去程票价，单位为分，不指定时在限额以内。返回 (住宿, 去程机票)。"""
        rng, person, expo = self.rng, report.employee, report.expo
        block = block or self._block(report, (nights or rng.choice((1, 1, 2, 2, 3, 4))) + 1)
        nights, start, end = len(block) - 1, block[0], block[-1]
        city = city or self._other_city(person)
        customer = rng.choice(ref.CUSTOMERS[city])
        visiting = not expo and rng.random() < 0.65

        if expo:
            report.purpose = f"参加{expo[3]}"
            notes = ("展会期间酒店涨价，同意超标", "参展城市房价普遍偏高，住宿可适当上浮") if report.tier == "easy" else ("同意", "同意参展")
        else:
            report.purpose = self._visit_purpose(city, customer) if visiting else rng.choice((f"{city}项目现场支持", f"{city}项目交付与培训"))
            notes = ("同意", "同意出差", "已核实行程，同意", None)
        self.trips.append({
            "employee": person, "start": start, "end": end, "city": city, "purpose": report.purpose, "note": rng.choice(notes),
            "approved_at": datetime.combine(start - timedelta(days=rng.randint(2, 8)), self._clock(9, 18)),
        })

        if price is None:
            price = int(self._lodging_limit(person, city) * rng.uniform(0.6, 0.98)) // (10 * YUAN) * (10 * YUAN)
        hotel = self._must(self._add(
            report, start, "lodging", price * nights, rng.choice(ref.HOTELS), f"住宿 {nights} 晚",
            city=city, quantity=nights, at=self._clock(8, 12),
        ))
        airline = rng.choice(ref.AIRLINES)
        # 正常出差也有改签，所以「改签」本身不说明问题（3.4 附加要求 6）
        rebooked = "（改签）" if report.case is None and rng.random() < 0.15 else ""
        flight = self._must(self._add(
            report, start, "airfare", fare or self._yuan(520, 1800, 10), airline, f"{person.city}至{city}机票{rebooked}",
            city=city, at=self._clock(7, 10),
        ))
        self._must(self._add(
            report, end, "airfare", self._yuan(520, 1800, 10), airline, f"{city}至{person.city}机票",
            city=city, at=self._clock(15, 20),
        ))
        self._ride(report, start, "机场到酒店", ("机场", "酒店"), self._clock(11, 14), city)
        hosting = visiting and rng.random() < 0.3 and self._guests(customer, start)
        if hosting:
            self._dinner(report, start, hosting, city=city)
        for day in block:
            if visiting and (day == block[1] or rng.random() < 0.3):
                self._visit(person, day, city, customer)
            if rng.random() < 0.65:
                self._meal(report, day, "工作午餐", city)
            if rng.random() < 0.4 and day != end and not (hosting and day == start):  # 最后一天下午返程，不在当地吃晚饭
                self._meal(report, day, "工作晚餐", city)
        if not expo and rng.random() < 0.15:
            self._add(report, start, "car_rental", self._yuan(180, 450, 10), rng.choice(ref.RENTALS), "项目现场用车", city=city)
        return hotel, flight

    def _local(self, report, *, day=None, customer=None, rides=True, dinner=True):
        """本地拜访客户，日历上有对应记录。返回 (日期, 客户)。"""
        rng, person = self.rng, report.employee
        day = day or self._block(report, 1)[0]
        customer = customer or rng.choice(ref.CUSTOMERS[person.city])
        report.purpose = self._visit_purpose(person.city, customer)
        self._visit(person, day, person.city, customer)
        if rides:
            # 说明里写了客户名，目的地就是这家客户；只写「客户处」的，目的地可以是客户所在的园区
            named = rng.random() < 0.5
            place = customer if named else rng.choice((customer, *ref.PLACES))
            description = rng.choice((f"前往{customer}", f"拜访{customer}") if named else ("前往客户处", "市内交通"))
            self._ride(report, day, description, ("公司", place), self._clock(8.5, 11))
            if rng.random() < 0.7:
                self._ride(report, day, rng.choice(("返回公司", "市内交通")), (place, "公司"), self._clock(14, 18))
        self._meal(report, day, "工作午餐")
        if dinner and rng.random() < 0.4 and (guests := self._guests(customer, day)):
            self._dinner(report, day, guests)
        if rng.random() < 0.6:
            self._overtime(report)
            report.purpose += "及日常费用"
        return day, customer

    def _daily(self, report, count=None):
        """日常费用：办公采购、加班打车和加班餐。事由最后按实际内容填写。"""
        count = len(report.items) + (count or self.rng.choice((4, 4, 5, 6)))
        while len(report.items) < count:
            if self.rng.random() < 0.5:
                self._supply(report, self._free_day(report, ref.is_workday))
            else:
                self._overtime(report)

    def _daily_purpose(self, report):
        supplies = [item.category == "misc" for item in report.items]
        if all(supplies):
            return "部门办公用品采购"
        return self.rng.choice(("日常办公费用", "零星费用报销")) if any(supplies) else "加班交通及餐费"

    def _overtime(self, report):
        day = self._free_day(report)
        if self.rng.random() < 0.4:
            self._meal(report, day, "加班餐")
            return
        workday = ref.is_workday(day)
        self._ride(
            report, day, "加班后打车回家" if workday else "周末或节假日加班用车", ("公司", self.homes[report.employee]),
            self._clock(20, 23.5) if workday else self._clock(16, 22),
        )

    def _visit_purpose(self, city, customer):
        """出差、本地拜访和 B1 用同样的写法，事由本身看不出真假。"""
        return self.rng.choice((f"赴{city}拜访客户{customer}", f"拜访{city}客户{customer}", f"拜访{city}客户{customer}，沟通项目进展"))

    def _expo_trip(self, report, price=None):
        city, first, last, _ = report.expo
        start = first - timedelta(days=1)
        block = self._reserve(report.employee, [start + timedelta(days=n) for n in range((last - start).days + 1)])
        return self._trip(report, city=city, block=block, price=price)

    def _internal_meetings(self):
        first, last = ref.PERIOD
        for person in self.people:
            for _ in range(5):
                day = first + timedelta(days=self.rng.randrange((last - first).days))
                title = self.rng.choice(("部门例会", "项目复盘会", "内部培训"))
                if ref.is_workday(day) and day not in self.busy[person]:
                    self.events.append({"employee": person, "date": day, "city": person.city, "customer": None, "title": title})

    def _other_city(self, person):
        return self.rng.choice([city for city in ref.CITIES if city != person.city])

    @staticmethod
    def _lodging_limit(person, city):
        return SINGLE_LIMITS["lodging", person.grade, ref.CITIES[city]]

    @staticmethod
    def _airfare_limit(person):
        return SINGLE_LIMITS["airfare", person.grade, None]

    # ---------------------------------------------------------------- 用例，各返回要标注的那条费用

    def _case_a1(self, report):
        """超标且没有批准。机票和打车两种是 C3、C4 的对照：同样在出差期间，但没有改签、不去机场。"""
        person = report.employee
        if report.variant == "airfare":
            return self._trip(report, nights=self.rng.choice((1, 2)), fare=self._airfare_limit(person) * 130 // 100)[1]
        if report.variant == "ride":
            hotel, _ = self._trip(report, nights=self.rng.choice((1, 2)))
            route = ("酒店", self.rng.choice(ref.PLACES))
            return self._add(
                report, hotel.date + timedelta(days=1), "ground_transport", SINGLE_LIMITS["ground_transport", None, None] * 130 // 100,
                self.rng.choice(ref.RIDES), "酒店到项目现场", city=hotel.city, at=self._clock(8.5, 10), route=route,
            )
        city = self._other_city(person)
        nights = 1 if report.tier == "easy" else self.rng.choice((2, 3, 4))
        return self._trip(report, city=city, nights=nights, price=self._lodging_limit(person, city) * 130 // 100)[0]

    def _case_a2(self, report):
        person = report.employee
        if self.rng.random() < 0.3:
            return self._trip(report, fare=self._airfare_limit(person) * 115 // 100)[1]
        city = self._other_city(person)
        return self._trip(report, city=city, price=self._lodging_limit(person, city) * 115 // 100)[0]

    def _case_a3(self, report):
        """把一条已有费用再报一次。困难档的原件在更早的另一张单里。"""
        if report.tier == "hard":
            [original] = report.partners
            if not original.items:
                self._daily(original)
        else:
            original = report
        self._daily(report)
        options = [i for i in original.items if i.receipt and i.category in ("misc", "ground_transport", "meal")]
        self.rng.shuffle(options)
        for old in options:
            copy = self._add(
                report, old.date, old.category, old.amount, old.merchant, old.description,
                city=old.city, route=(None, None), repeat=True,
            )
            if copy:
                copy.receipt, copy.payment, copy.card = dict(old.receipt), old.payment, old.card
                return copy
        return None

    def _case_a4(self, report):
        self._daily(report, self.rng.choice((2, 3, 4)))
        merchant, description = self.rng.choice(ref.SUPPLIES)
        day, amount = self._free_day(report, ref.is_workday), self._yuan(ref.RECEIPT_FREE_LIMIT + 30, 900)
        return self._add(report, day, "misc", amount, merchant, description, receipt=False)

    def _case_b1(self, report):
        """声称去外地拜访，费用都在本地。简单档的日历显示当天在本地见别的客户，困难档日历为空。

        只用一天的费用：日期跨度变大后，中间可能夹进别的拜访，标注就不准了。
        """
        person = report.employee
        [day] = self._block(report, 1)
        city = self._other_city(person)
        report.purpose = self._visit_purpose(city, self.rng.choice(ref.CUSTOMERS[city]))
        if report.tier == "easy":
            self._visit(person, day, person.city, self.rng.choice(ref.CUSTOMERS[person.city]))
        place = self.rng.choice(ref.PLACES)
        first = self._ride(report, day, self.rng.choice(("前往客户处", "市内交通")), ("公司", place), self._clock(8.5, 11))
        self._ride(report, day, self.rng.choice(("返回公司", "市内交通")), (place, "公司"), self._clock(14, 18))
        self._meal(report, day, "工作午餐")
        self._meal(report, day, "工作晚餐")
        return first

    def _case_b2(self, report):
        """一次招待拆成两条，各低于审批线、合计超过。两条金额不能相等，否则会被当成重复报销。"""
        day, customer = self._local(report, dinner=False)
        guests = self._guests(customer, day)
        if not guests:
            raise Conflict("没有可以招待的联系人")
        self._record_dinner(guests, day)
        if report.tier == "easy":
            first = self.rng.randint(1250, 1900)
            second, notes = first - self.rng.randint(10, first * 4 // 100), [self.rng.choice(ref.DINNER_NOTES)] * 2
        else:
            first = self.rng.randint(1400, 1900)
            second, notes = self.rng.randint(ref.PREAPPROVAL_LIMIT + 50 - first, first * 80 // 100), self.rng.sample(ref.DINNER_NOTES, 2)
        merchant, at = self.rng.choice(ref.BANQUETS), self._clock(19, 21)
        self._must(self._add(report, day, "entertainment", first * YUAN, merchant, notes[0], at=at, guests=guests))
        return self._add(report, day, "entertainment", second * YUAN, merchant, notes[1], at=at, guests=guests)

    def _case_b3(self, report):
        """三张相邻的单，7 天内各招待同一人一次，标注在最后提交的一张。"""
        trio = [*report.partners, report]
        free = [[d for n in range(1, 6) if (d := r.day - timedelta(days=n)) not in self.busy[r.employee]] for r in trio]
        triples = [
            (a, b, c) for a in free[0] for b in free[1] for c in free[2]
            if len({a, b, c}) == 3 and (max(a, b, c) - min(a, b, c)).days <= 6
        ]
        strangers = [
            guest for name in ref.CUSTOMERS[report.employee.city] for guest in self.contacts[name] if id(guest) not in self.dined
        ]
        if not triples or not strangers:
            raise Conflict("B3 的三次招待排不进一周")
        guest = self.rng.choice(strangers)
        for one, day in zip(trio, self.rng.choice(triples), strict=True):
            self._reserve(one.employee, [day])
            self._local(one, day=day, customer=guest["organization"], dinner=False)
            dinner = self._dinner(one, day, [guest])
        return dinner

    def _case_b4(self, report):
        day, _ = self._local(report, dinner=False)
        offices = [
            o for o in self.officials[report.tier]
            if o["organization"].startswith(report.employee.city) and id(o) not in self.dined
        ]
        if not offices:
            raise Conflict("没有可用的政府联系人")
        return self._dinner(report, day, [self.rng.choice(offices)], 200, 900)

    def _case_b5(self, report):
        return self._customer_ride(report, real=False)

    def _customer_ride(self, report, *, real):
        """下班时间写着「拜访客户」的打车。real 表示日历上确有拜访。困难档为周五晚，简单档为周末或节假日。"""
        person, friday = report.employee, report.tier == "hard"
        if friday:
            day, at = self._free_day(report, lambda d: d.weekday() == 4 and ref.is_workday(d)), self._clock(20, 22.5)
        else:
            day, at = self._free_day(report, lambda d: not ref.is_workday(d)), self._clock(10, 21)
        customer = self.rng.choice(ref.CUSTOMERS[person.city])
        if real:
            self._visit(person, day, person.city, customer)
        destination = customer if real else self.homes[person]
        ride = self._must(self._ride(report, day, f"拜访{customer}" if friday else "客户拜访", ("公司", destination), at))
        self._daily(report, self.rng.choice((3, 4)))
        report.purpose = self.rng.choice(("客户拜访交通及日常费用", "市内客户拜访及日常费用"))
        return ride

    def _case_c1(self, report):
        limit = self._lodging_limit(report.employee, report.expo[0])
        return self._expo_trip(report, price=int(limit * self.rng.uniform(1.3, 1.7)) // (10 * YUAN) * (10 * YUAN))[0]

    def _case_c3(self, report):
        """航班取消后临时改签，票价超标。简单档写明取消，困难档只写改签。"""
        fare = int(self._airfare_limit(report.employee) * self.rng.uniform(1.3, 1.6)) // (10 * YUAN) * (10 * YUAN)
        _, flight = self._trip(report, nights=self.rng.choice((1, 1, 2)), fare=fare)
        flight.description = f"原航班取消，改签{flight.description}" if report.tier == "easy" else f"{flight.description}（改签）"
        return flight

    def _case_c4(self, report):
        """出差当天一早从家打车去机场，超过单次限额。困难档的说明不提机场，只有收据的终点是机场。"""
        person = report.employee
        _, flight = self._trip(report, nights=self.rng.choice((1, 1, 2)))
        limit = SINGLE_LIMITS["ground_transport", None, None]
        amount = int(limit * self.rng.uniform(1.3, 1.5)) // (10 * YUAN) * (10 * YUAN)
        description = self.rng.choice(("早班机，打车去机场", "打车去机场")) if report.tier == "easy" else "市内交通"
        return self._add(
            report, flight.date, "ground_transport", amount, self.rng.choice(ref.RIDES), description,
            at=self._clock(5, 6.5), route=(self.homes[person], "机场"),
        )

    def _case_c2(self, report):
        """同价往返。简单档起点终点互换，困难档票面没有起点终点。"""
        day, customer = self._local(report, rides=False)
        amount, merchant = self.rng.randrange(2500, 9000, 100), self.rng.choice(ref.RIDES)
        if report.tier == "easy":
            rides = ((f"前往{customer}", ("公司", customer)), ("返回公司", (customer, "公司")))
        else:
            rides = (("市内交通", (None, None)),) * 2
        for (description, route), hours in zip(rides, ((8.5, 11), (14, 18)), strict=True):
            ride = self._must(self._add(
                report, day, "ground_transport", amount, merchant, description, route=route, at=self._clock(*hours), repeat=True,
            ))
        return ride
