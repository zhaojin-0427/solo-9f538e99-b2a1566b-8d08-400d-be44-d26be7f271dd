"""SQLite 现场进度存储。

数据要点
--------
- trees/nodes 记录树和分枝关系；只允许叶节点（枝梢）打标。
- work_orders 记录每一张单（含重排产生的新单）。
- cuts 记录单上的剪口及领班回报：
    pending=待执行 / done=已剪完 / blocked=剪不了 / void=重排后旧单未执行的剪口作废。
- 停用位置与已剪结果都从 cuts 派生，无需单独建表。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from .planner import NORMAL

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS trees (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    note        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nodes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    tree_id     INTEGER NOT NULL REFERENCES trees(id) ON DELETE CASCADE,
    parent_id   INTEGER REFERENCES nodes(id) ON DELETE CASCADE,
    code        TEXT NOT NULL,
    mark        TEXT NOT NULL DEFAULT 'normal',
    seq         INTEGER NOT NULL DEFAULT 0,
    UNIQUE(tree_id, code)
);

CREATE TABLE IF NOT EXISTS work_orders (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    tree_id      INTEGER NOT NULL REFERENCES trees(id) ON DELETE CASCADE,
    principle    TEXT NOT NULL,
    version      INTEGER NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active',  -- active / completed / blocked / infeasible
    cut_count    INTEGER NOT NULL DEFAULT 0,
    healthy_loss INTEGER NOT NULL DEFAULT 0,
    reason       TEXT NOT NULL DEFAULT '',
    supersedes_id INTEGER REFERENCES work_orders(id),
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cuts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id  INTEGER NOT NULL REFERENCES work_orders(id) ON DELETE CASCADE,
    node_id        INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
    healthy_loss   INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending/done/blocked/void
    reported_at    TEXT,
    UNIQUE(work_order_id, node_id)
);
"""


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_db(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db(path):
    conn = get_db(path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


# ---------------- 树与节点 ----------------

def create_tree(conn, name, note=""):
    cur = conn.execute(
        "INSERT INTO trees(name, note, created_at) VALUES (?, ?, ?)",
        (name.strip(), note.strip(), now()),
    )
    conn.commit()
    return cur.lastrowid


def list_trees(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM trees ORDER BY id"
    ).fetchall()]


def get_tree(conn, tree_id):
    row = conn.execute("SELECT * FROM trees WHERE id = ?", (tree_id,)).fetchone()
    return dict(row) if row else None


def delete_tree(conn, tree_id):
    conn.execute("DELETE FROM trees WHERE id = ?", (tree_id,))
    conn.commit()


def list_nodes(conn, tree_id):
    rows = conn.execute(
        "SELECT * FROM nodes WHERE tree_id = ? ORDER BY seq, code, id",
        (tree_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def add_node(conn, tree_id, code, parent_code, mark=NORMAL):
    code = code.strip()
    parent_id = None
    if parent_code:
        row = conn.execute(
            "SELECT id FROM nodes WHERE tree_id = ? AND code = ?",
            (tree_id, parent_code.strip()),
        ).fetchone()
        if row is None:
            raise ValueError(f"母枝编码不存在：{parent_code}")
        parent_id = row["id"]
        # 母枝原来若是枝梢且打过非普通标记，新增分枝后不再是梢，标记清空为普通。
        conn.execute(
            "UPDATE nodes SET mark = 'normal' WHERE id = ? AND mark != 'normal'",
            (parent_id,),
        )
    seq_row = conn.execute(
        "SELECT COALESCE(MAX(seq), 0) + 1 AS next_seq FROM nodes WHERE tree_id = ?",
        (tree_id,),
    ).fetchone()
    conn.execute(
        "INSERT INTO nodes(tree_id, parent_id, code, mark, seq) VALUES (?, ?, ?, ?, ?)",
        (tree_id, parent_id, code, mark, seq_row["next_seq"]),
    )
    conn.commit()


def update_mark(conn, node_id, mark):
    node = conn.execute("SELECT * FROM nodes WHERE id = ?", (node_id,)).fetchone()
    if node is None:
        raise ValueError("枝条不存在")
    child = conn.execute(
        "SELECT 1 FROM nodes WHERE parent_id = ? LIMIT 1", (node_id,)
    ).fetchone()
    if child is not None:
        raise ValueError("只有枝梢（没有分枝的节点）才能打标")
    conn.execute("UPDATE nodes SET mark = ? WHERE id = ?", (mark, node_id))
    conn.commit()


def reset_tree(conn, tree_id):
    """清掉一棵树的全部现场进度（单子和回报），保留树体结构和标记。"""
    conn.execute(
        "DELETE FROM work_orders WHERE tree_id = ?", (tree_id,)
    )
    conn.commit()


# ---------------- 工单与剪口 ----------------

def latest_order(conn, tree_id):
    row = conn.execute(
        "SELECT * FROM work_orders WHERE tree_id = ? ORDER BY id DESC LIMIT 1",
        (tree_id,),
    ).fetchone()
    return dict(row) if row else None


def get_order(conn, order_id):
    row = conn.execute(
        "SELECT * FROM work_orders WHERE id = ?", (order_id,)
    ).fetchone()
    return dict(row) if row else None


def list_orders(conn, tree_id):
    return [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM work_orders WHERE tree_id = ? ORDER BY id", (tree_id,)
        ).fetchall()
    ]


def list_cuts(conn, order_id):
    rows = conn.execute(
        """
        SELECT c.*, n.code AS node_code
          FROM cuts c JOIN nodes n ON n.id = c.node_id
         WHERE c.work_order_id = ?
         ORDER BY c.id
        """,
        (order_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def get_cut(conn, cut_id):
    row = conn.execute(
        """
        SELECT c.*, n.code AS node_code, n.tree_id AS tree_id
          FROM cuts c JOIN nodes n ON n.id = c.node_id
         WHERE c.id = ?
        """,
        (cut_id,),
    ).fetchone()
    return dict(row) if row else None


def create_order(conn, tree_id, principle, plan, supersedes_id=None,
                 status="active", reason=""):
    version_row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM work_orders WHERE tree_id = ?",
        (tree_id,),
    ).fetchone()
    cur = conn.execute(
        """
        INSERT INTO work_orders(tree_id, principle, version, status, cut_count,
                                healthy_loss, reason, supersedes_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            tree_id, principle, version_row["v"], status, plan.cut_count,
            plan.healthy_loss, reason, supersedes_id, now(),
        ),
    )
    order_id = cur.lastrowid
    for c in plan.cuts:
        conn.execute(
            """
            INSERT INTO cuts(work_order_id, node_id, healthy_loss, status)
            VALUES (?, ?, ?, 'pending')
            """,
            (order_id, c.node_id, c.healthy_loss),
        )
    conn.commit()
    return order_id


def mark_infeasible_order(conn, tree_id, principle, reason):
    """无解时也留一张单，记录无解原因和仍待剪的枝梢。"""
    version_row = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 AS v FROM work_orders WHERE tree_id = ?",
        (tree_id,),
    ).fetchone()
    cur = conn.execute(
        """
        INSERT INTO work_orders(tree_id, principle, version, status, cut_count,
                                healthy_loss, reason, supersedes_id, created_at)
        VALUES (?, ?, ?, 'infeasible', 0, 0, ?, NULL, ?)
        """,
        (tree_id, principle, version_row["v"], reason, now()),
    )
    conn.commit()
    return cur.lastrowid


def report_cut(conn, cut_id, ok):
    """领班逐口回报。返回剪口记录；剪口必须属于当前有效单且尚未回报。"""
    cut = get_cut(conn, cut_id)
    if cut is None:
        raise ValueError("剪口不存在")
    order = get_order(conn, cut["work_order_id"])
    latest = latest_order(conn, cut["tree_id"])
    if latest is None or latest["id"] != order["id"] or order["status"] != "active":
        raise ValueError("该剪口不在当前有效单上，旧单回报已退回，请按新单作业")
    if cut["status"] != "pending":
        raise ValueError("该剪口已经回报过了")
    new_status = "done" if ok else "blocked"
    conn.execute(
        "UPDATE cuts SET status = ?, reported_at = ? WHERE id = ?",
        (new_status, now(), cut_id),
    )
    conn.commit()
    return cut, new_status


def supersede_order(conn, order_id, reason):
    """重排时把旧单未执行的剪口作废，已剪完的保留。"""
    conn.execute(
        "UPDATE cuts SET status = 'void' WHERE work_order_id = ? AND status = 'pending'",
        (order_id,),
    )
    conn.execute(
        "UPDATE work_orders SET status = 'blocked' WHERE id = ?",
        (order_id,),
    )
    conn.execute(
        "UPDATE work_orders SET reason = ? WHERE id = ?",
        (reason, order_id),
    )
    conn.commit()


def complete_order(conn, order_id):
    conn.execute(
        "UPDATE work_orders SET status = 'completed' WHERE id = ?", (order_id,)
    )
    conn.commit()


def progress_summary(conn, tree_id):
    """汇总现场进度：已剪位置、停用位置、各类剪口数。"""
    rows = conn.execute(
        """
        SELECT c.status AS status, COUNT(*) AS n
          FROM cuts c
          JOIN work_orders w ON w.id = c.work_order_id
         WHERE w.tree_id = ?
         GROUP BY c.status
        """,
        (tree_id,),
    ).fetchall()
    counts = {r["status"]: r["n"] for r in rows}
    done = [
        r["node_id"]
        for r in conn.execute(
            """
            SELECT c.node_id FROM cuts c
              JOIN work_orders w ON w.id = c.work_order_id
             WHERE w.tree_id = ? AND c.status = 'done'
            """,
            (tree_id,),
        ).fetchall()
    ]
    blocked = [
        r["node_id"]
        for r in conn.execute(
            """
            SELECT c.node_id FROM cuts c
              JOIN work_orders w ON w.id = c.work_order_id
             WHERE w.tree_id = ? AND c.status = 'blocked'
            """,
            (tree_id,),
        ).fetchall()
    ]
    return {
        "done_ids": done,
        "blocked_ids": blocked,
        "counts": counts,
    }
