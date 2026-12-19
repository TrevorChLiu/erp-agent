import json

from ..stage1.test_policy_engine import Ledger


def patch_receipts(monkeypatch):
    """小账本里的收据只有编号。补上内容；ride() 给的开票时间和路线优先，情况描述要用到。"""
    original = Ledger.report

    def report_with_receipts(self, *items, **kwargs):
        fields = [item.pop("receipt_fields", None) for item in items]
        report_id = original(self, *items, **kwargs)
        for n, (item, receipt) in enumerate(zip(items, fields, strict=True), 1):
            receipt = receipt or {"merchant": item["merchant"], "amount": item["amount_cents"], "issued_at": f"{item['date']}T12:00", "invoice_no": "N"}
            self.con.execute("UPDATE receipt SET extracted_json = ? WHERE id = ?", (json.dumps(receipt, ensure_ascii=False), f"RC-{report_id}-{n}"))
        self.con.commit()
        return report_id

    monkeypatch.setattr(Ledger, "report", report_with_receipts)
