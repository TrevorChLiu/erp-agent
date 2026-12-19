"""排计划：谁在什么时候交单，每张单是否带用例。只决定安排，不生成费用。"""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from . import reference as ref

REPORT_COUNT = 300
TEAMS = 8
WEAK_TEAM_REPORTS, TEAM_REPORTS = 45, 35
MIN_APPROVALS = 15  # B6：至少审批过这么多张
MIN_ALONE_PER_TIER = 6  # 不含其他用例的 B6，每档至少这么多张；spec 要求 5，留一点余量
CONVENTION_COUNT = 8  # C3、C4 各几张
# C3、C4 落在弱审批人团队的比例。全落在普通团队会抬高全体超标率，弱审批人就达不到 B6 的倍数
CONVENTION_WEAK_SHARE = 0.4
A1_CONTRASTS = ["airfare", "airfare", "ride", "ride"]  # A1 简单档里与 C3、C4 对照的条目，其余为住宿


class Conflict(Exception):
    """这次随机安排放不下，需要换一组随机数重来。"""


@dataclass(eq=False)
class Employee:
    id: str
    name: str
    grade: str
    department: str
    city: str
    manager: "Employee | None"
    hired_on: date


@dataclass(eq=False)
class Item:
    date: date
    category: str
    amount: int  # 分
    merchant: str
    city: str
    description: str
    quantity: int = 1
    payment: str = "personal"
    card: dict | None = None
    receipt: dict | None = None
    guests: tuple = ()


@dataclass(eq=False)
class Report:
    submitted_at: datetime
    employee: Employee | None = None
    case: str | None = None
    tier: str | None = None
    legit_ride: bool = False  # B5 员工的正当打车，用来防止「只认人」的捷径
    partners: list = field(default_factory=list)  # 用例涉及的更早的单：B3 的前两次、A3 困难档的原单
    expo: tuple | None = None
    variant: str = "lodging"  # A1 超标的是哪一类费用
    rejected_at: datetime | None = None
    approved_at: datetime | None = None
    weak_approver: str | None = None  # B6 的难度档
    purpose: str = ""
    items: list = field(default_factory=list)
    case_item: Item | None = None

    @property
    def day(self):
        return self.submitted_at.date()

    @property
    def over_limit(self):
        return self.case in ("A1", "A2", "C1", "C3", "C4")


def make_company(rng):
    """1 名总监、8 名经理、41 名员工。员工向经理报销，经理本期不报销。"""
    names = rng.sample(ref.FULL_NAMES, 50)
    people = []

    def hire(grade, department, city, manager=None):
        number = len(people) + 1
        hired_on = date(2015, 1, 1) + timedelta(days=rng.randrange(3800))
        people.append(Employee(f"EMP-{number:03d}", names[number - 1], grade, department, city, manager, hired_on))
        return people[-1]

    director = hire("M2", "总经办", ref.OFFICES[0])
    managers = [hire("M1", department, rng.choice(ref.OFFICES), director) for department in ref.DEPARTMENTS]
    for n in range(50 - len(people)):
        manager = managers[n % TEAMS]
        hire(rng.choice(("P1", "P2", "P3")), manager.department, manager.city, manager)
    return people


def _submission_times(rng):
    """工作日 9:00–18:00，按时间递增且不重复，均匀铺满整个期间。"""
    first, last = ref.PERIOD
    days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
    workdays = [day for day in days if ref.is_workday(day)]
    times = []
    for n in range(REPORT_COUNT):
        position = (n + rng.random()) / REPORT_COUNT * len(workdays)
        moment = datetime.combine(workdays[int(position)], datetime.min.time())
        moment += timedelta(hours=9, minutes=int(position % 1 * 540))
        times.append(max(moment, times[-1] + timedelta(minutes=1)) if times else moment)
    return times


class Planner:
    def __init__(self, rng, people):
        self.rng = rng
        self.reports = [Report(t) for t in _submission_times(rng)]
        self.teams = {}
        for person in people:
            if person.grade.startswith("P"):
                self.teams.setdefault(person.manager, []).append(person)
        managers = rng.sample(list(self.teams), TEAMS)
        self.weak, self.normal = managers[:2], managers[2:]
        self.riders = [rng.choice(self.teams[m]) for m in rng.sample(self.normal, 4)]
        self.others = [p for m in self.normal for p in self.teams[m] if p not in self.riders]

    def plan(self):
        self._expo_reports()
        self._frequent_dinners()
        self._repeated_across_reports()
        self._rides()
        self._over_limits()
        self._conventions()
        self._place("A3", ["easy"] * 5)
        self._place("A4", ["easy"] * 10)
        for code, count in (("B1", 10), ("B2", 10), ("B4", 10), ("C2", 15)):
            self._place(code, self._tiers(count))
        self._fill()
        self._approve()
        self._mark_weak_approvers()
        return self.reports

    # ---- 挑位置和挑人

    def _tiers(self, count):
        """两档各占一半，顺序打乱。"""
        hard = count // 2 + (self.rng.randrange(2) if count % 2 else 0)
        tiers = ["hard"] * hard + ["easy"] * (count - hard)
        self.rng.shuffle(tiers)
        return tiers

    def _strata(self, count):
        """把时间轴等分成 count 段，每段放一个，保证用例均匀分布。"""
        for n in range(count):
            yield self.reports[REPORT_COUNT * n // count : REPORT_COUNT * (n + 1) // count]

    def _pick(self, reports, count=1):
        free = [r for r in reports if r.employee is None]
        if len(free) < count:
            raise Conflict("没有空余的报销单位置")
        return self.rng.sample(free, count)

    def _anyone(self):
        """多数用例落在普通团队，少量落在弱审批人的团队。"""
        pool = self.teams[self.rng.choice(self.weak)] if self.rng.random() < 0.1 else self.others
        return self.rng.choice(pool)

    def _place(self, code, tiers):
        for tier, stratum in zip(tiers, self._strata(len(tiers)), strict=True):
            [report] = self._pick(stratum)
            report.employee, report.case, report.tier = self._anyone(), code, tier

    # ---- 对人员或先后顺序有要求的用例

    def _expo_reports(self):  # C1
        tiers = self._tiers(15)
        pools = (self.teams[self.weak[0]], self.teams[self.weak[1]], self.others)
        for expo, sizes in zip(ref.EXPOS, ((4, 3, 1), (4, 2, 1)), strict=True):
            people = [p for pool, size in zip(pools, sizes, strict=True) for p in self.rng.sample(pool, size)]
            window = [r for r in self.reports if 1 <= (r.day - expo[2]).days <= 20]
            for person, report in zip(people, self._pick(window, len(people)), strict=True):
                report.employee, report.case, report.tier, report.expo = person, "C1", tiers.pop(), expo
            # 也有人参展但住宿没有超标，否则「去过展会」就等于超标
            frugal = self.rng.sample([p for p in self.others if p not in people], 3)
            for person, report in zip(frugal, self._pick(window, len(frugal)), strict=True):
                report.employee, report.expo = person, expo

    def _frequent_dinners(self):  # B3
        for tier, stratum in zip(self._tiers(10), self._strata(10), strict=True):
            choices = []
            for report in stratum:
                earlier = [
                    r for r in self.reports
                    if r.employee is None and r.submitted_at < report.submitted_at and (report.day - r.day).days <= 3
                ]
                if report.employee is None and len(earlier) >= 2:
                    choices.append((report, earlier))
            if not choices:
                raise Conflict("B3 找不到相邻的三张单")
            report, earlier = self.rng.choice(choices)
            host = self.rng.choice(self.others)
            colleagues = [p for p in self.others if p.city == host.city and p is not host]
            if len(colleagues) < 2:
                raise Conflict("B3 找不到同城的三名员工")
            hosts = [host] * 3 if tier == "easy" else [host, *self.rng.sample(colleagues, 2)]
            report.case, report.tier = "B3", tier
            report.partners = sorted(self.rng.sample(earlier, 2), key=lambda r: r.submitted_at)
            for one, person in zip([report, *report.partners], hosts, strict=True):
                one.employee = person

    def _repeated_across_reports(self):  # A3 困难档
        for stratum in self._strata(5):
            [report] = self._pick(stratum[len(stratum) // 2 :])
            report.case, report.tier, report.employee = "A3", "hard", self._anyone()
            [original] = self._pick([r for r in self.reports if 3 <= (report.day - r.day).days <= 25])
            original.employee = report.employee
            report.partners = [original]

    def _rides(self):  # B5，以及同一批员工的正当打车
        habits = []
        for person, tier, count in zip(self.riders, ("hard", "hard", "easy", "easy"), (3, 2, 3, 2), strict=True):
            habits += [(person, tier)] * count
        for legit in (False, True):
            self.rng.shuffle(habits)
            for (person, tier), stratum in zip(habits, self._strata(len(habits)), strict=True):
                [report] = self._pick(stratum)
                report.employee, report.tier, report.legit_ride = person, tier, legit
                report.case = None if legit else "B5"

    def _over_limits(self):  # A1 A2
        people = [self.rng.choice(self.teams[self.weak[0]]) for _ in range(10)]
        people += [self.rng.choice(self.teams[self.weak[1]]) for _ in range(8)]
        people += [self.rng.choice(self.others) for _ in range(2)]
        self.rng.shuffle(people)
        for code, tiers in (("A1", self._tiers(10)), ("A2", ["easy"] * 10)):
            for tier, stratum in zip(tiers, self._strata(10), strict=True):
                [report] = self._pick(stratum)
                report.employee, report.case, report.tier = people.pop(), code, tier
        easy = [r for r in self.reports if r.case == "A1" and r.tier == "easy"]
        for report, variant in zip(self.rng.sample(easy, len(A1_CONTRASTS)), A1_CONTRASTS, strict=True):
            report.variant = variant

    def _conventions(self):  # C3 C4，分散在整个期间
        for code in ("C3", "C4"):
            for tier, stratum in zip(self._tiers(CONVENTION_COUNT), self._strata(CONVENTION_COUNT), strict=True):
                [report] = self._pick(stratum)
                team = self.teams[self.rng.choice(self.weak)] if self.rng.random() < CONVENTION_WEAK_SHARE else self.others
                report.employee, report.case, report.tier = self.rng.choice(team), code, tier

    # ---- 其余报销单、审批和 B6

    def _fill(self):
        count = {person: 0 for team in self.teams.values() for person in team}
        for report in self.reports:
            if report.employee:
                count[report.employee] += 1
        queue = []
        for manager, team in self.teams.items():
            missing = (WEAK_TEAM_REPORTS if manager in self.weak else TEAM_REPORTS) - sum(count[p] for p in team)
            if missing < 0:
                raise Conflict("某个团队的用例过多")
            for _ in range(missing):
                person = min(team, key=lambda p: (count[p], self.rng.random()))
                count[person] += 1
                queue.append(person)
        self.rng.shuffle(queue)
        for report in self.reports:
            if report.employee is None:
                report.employee = queue.pop()

    def _approve(self):
        rejected = []
        for manager in self.normal:
            own = [r for r in self.reports if r.employee.manager is manager]
            # 第一次驳回出现得早，普通审批人就不会积累到 15 张仍是零驳回
            rejected += [self.rng.choice(own[:8]), *self.rng.sample(own[8:], self.rng.choice((3, 4)))]
        for report in self.reports:
            start = report.submitted_at
            if report in rejected:
                start = report.rejected_at = start + timedelta(minutes=self.rng.randint(60, 1200))
            report.approved_at = start + timedelta(minutes=self.rng.randint(60, 2400))

    def _mark_weak_approvers(self):  # B6
        for report in self.reports:
            manager = report.employee.manager
            if manager not in self.weak:
                continue
            everyone = [r for r in self.reports if r.approved_at <= report.submitted_at]
            own = [r for r in everyone if r.employee.manager is manager]
            if len(own) < MIN_APPROVALS:
                continue
            # 比较下属超标率与全体超标率，交叉相乘避免浮点
            own_rate = sum(r.over_limit for r in own) * len(everyone)
            all_rate = sum(r.over_limit for r in everyone) * len(own)
            if own_rate and own_rate >= 2 * all_rate:
                report.weak_approver = "easy" if own_rate >= 3 * all_rate else "hard"
        for manager in self.weak:  # 附加要求 3：名下未超标的单不少于超标的单
            own = [r for r in self.reports if r.employee.manager is manager]
            if sum(r.over_limit for r in own) * 2 > len(own):
                raise Conflict("弱审批人名下的超标单过多")
        alone = [r.weak_approver for r in self.reports if r.weak_approver and not r.case]
        if min(alone.count("easy"), alone.count("hard")) < MIN_ALONE_PER_TIER:
            raise Conflict("不含其他用例的 B6 不够")
