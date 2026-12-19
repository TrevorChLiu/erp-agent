"""把一张单或一条费用写成文字，用来比较两个案例像不像。

只写情况本身：类别、说明、商户、城市、时间、路线、事由、当天的出差和客户拜访。
不写金额和编号，否则同类情况也会显得不像。当天有没有拜访、车开去哪里必须写，否则正当的加班用车和私人用车会被当成同一种情况。
"""

CATEGORY_NAMES = {
    "meal": "餐饮", "lodging": "住宿", "airfare": "机票", "car_rental": "租车",
    "ground_transport": "市内交通", "entertainment": "招待", "misc": "杂项",
}
DAY_NAMES = {"workday": "工作日", "weekend": "周末", "holiday": "节假日"}


def describe_item(report, item, trips, events):
    parts = [
        CATEGORY_NAMES.get(item.category, item.category), item.description, item.merchant, item.city,
        DAY_NAMES[item.day_type], f"事由 {report.purpose}",
    ]
    if item.receipt and item.receipt.issued_at[11:13] >= "20":
        parts.append("晚上")
    if item.receipt and item.receipt.destination:
        parts.append(f"路线 {item.receipt.origin} 到 {item.receipt.destination}")
    trips = [trip for trip in trips if trip.start_date <= item.date <= trip.end_date]
    visits = [event.customer for event in events if event.date == item.date and event.customer]
    parts += [f"出差 {trip.purpose} 备注 {trip.approval_note or '无'}" for trip in trips] or ["当天没有出差"]
    parts += [f"当天拜访 {customer}" for customer in visits] or ["当天没有客户拜访"]
    parts += [f"客人 {guest.organization}" for guest in item.attendees]
    return " ".join(parts)


def describe_report(report):
    return f"事由 {report.purpose} " + " ".join(CATEGORY_NAMES.get(item.category, item.category) for item in report.items)


def entities_of(report, item=None):
    """案例涉及的员工、审批人、商户和客人，用于过滤和画像。"""
    entities = {f"employee:{report.employee_id}", f"approver:{report.approver_id}"}
    for one in [item] if item else report.items:
        entities.add(f"merchant:{one.merchant}")
        entities.update(f"attendee:{guest.id}" for guest in one.attendees)
    return sorted(entities)
