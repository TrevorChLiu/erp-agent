"""手写小数据的工具：答案可以提前算准。"""

import sqlite3

from .stage0.contract import REPO


def rows(table, columns, *values):
    """[(表名, {列: 值}), ...]，供 insert 使用。"""
    return [(table, dict(zip(columns.split(), row, strict=True))) for row in values]


def create_schema(con):
    con.executescript((REPO / "erp_core" / "schema.sql").read_text(encoding="utf-8"))


def insert(con, records):
    for table, row in records:
        con.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    con.commit()


def create_db(path, records):
    con = sqlite3.connect(path)
    create_schema(con)
    insert(con, records)
    con.close()
    return path
