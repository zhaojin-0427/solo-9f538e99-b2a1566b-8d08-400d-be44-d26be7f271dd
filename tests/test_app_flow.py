"""Flask 端到端流程测试：建树录入 → 出单 → 逐口回报 → 受阻重排 → 完工 / 无解。"""

import pytest

from app import create_app
from app import db


@pytest.fixture()
def app(tmp_path):
    app = create_app(db_path=str(tmp_path / "test.db"))
    app.config["TESTING"] = True
    return app


@pytest.fixture()
def client(app):
    return app.test_client()


def _seed_demo_tree(app):
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        tid = db.create_tree(conn, "测试树", "")
        rows = [
            ("T", "", "normal"),
            ("A", "T", "normal"),
            ("B", "T", "normal"),
            ("A1", "A", "to_cut"),
            ("A2", "A", "to_cut"),
            ("A3", "A", "normal"),
            ("B1", "B", "normal"),
            ("B2", "B", "to_cut"),
            ("B3", "B", "to_cut"),
            ("B4", "B", "protected"),
            ("B1a", "B1", "to_cut"),
            ("B1b", "B1", "to_cut"),
        ]
        for code, parent, mark in rows:
            db.add_node(conn, tid, code, parent, mark)
        return tid


def test_full_happy_path_min_cuts(app, client):
    tid = _seed_demo_tree(app)

    # 出单：剪口最少
    resp = client.post(f"/trees/{tid}/plan", data={"principle": "min_cuts"})
    assert resp.status_code == 302
    order_id = int(resp.headers["Location"].rstrip("/").split("/")[-1])

    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        order = db.get_order(conn, order_id)
        cuts = db.list_cuts(conn, order_id)
        assert order["cut_count"] == 4
        assert order["healthy_loss"] == 1
        codes = [c["node_code"] for c in cuts]
        assert codes == ["A", "B1", "B2", "B3"]

    # 逐口报剪完
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        cut_ids = [c["id"] for c in db.list_cuts(conn, order_id)]
    for cid in cut_ids[:-1]:
        r = client.post(f"/cuts/{cid}/report", data={"result": "done"})
        assert r.status_code == 302
    # 最后一口报完应自动完工
    client.post(f"/cuts/{cut_ids[-1]}/report", data={"result": "done"})
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        assert db.get_order(conn, order_id)["status"] == "completed"
        summary = db.progress_summary(conn, tid)
        assert len(summary["done_ids"]) == 4

    # 完工后再出单：没有待剪 → 0 剪口的空方案
    resp = client.post(f"/trees/{tid}/plan", data={"principle": "min_cuts"})
    assert resp.status_code == 302
    new_oid = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        assert db.get_order(conn, new_oid)["cut_count"] == 0


def test_blocked_triggers_replan_and_old_reports_rejected(app, client):
    tid = _seed_demo_tree(app)
    resp = client.post(f"/trees/{tid}/plan", data={"principle": "min_cuts"})
    order1 = int(resp.headers["Location"].rstrip("/").split("/")[-1])

    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        cuts = db.list_cuts(conn, order1)
        a_cut = next(c for c in cuts if c["node_code"] == "A")
        b1_cut = next(c for c in cuts if c["node_code"] == "B1")

    # 先把 B1 报剪完（已剪结果须保留）
    client.post(f"/cuts/{b1_cut['id']}/report", data={"result": "done"})
    # A 报剪不了 → 自动停用 + 重排
    resp = client.post(f"/cuts/{a_cut['id']}/report", data={"result": "blocked"})
    assert resp.status_code == 302
    order2 = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    assert order2 != order1

    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        old = db.get_order(conn, order1)
        new = db.get_order(conn, order2)
        assert old["status"] == "blocked"
        assert new["status"] == "active"
        assert new["supersedes_id"] == order1

        old_cuts = {c["node_code"]: c["status"] for c in db.list_cuts(conn, order1)}
        # 已剪完保留；剪不了记 blocked；其余未执行的退回作废
        assert old_cuts["B1"] == "done"
        assert old_cuts["A"] == "blocked"
        assert old_cuts["B2"] == "void"

        new_cuts = db.list_cuts(conn, order2)
        new_codes = [c["node_code"] for c in new_cuts]
        # A 被停用，下放到 A1/A2；B1 已剪消失；仍需 B2、B3
        assert set(new_codes) == {"A1", "A2", "B2", "B3"}
        assert all(c["status"] == "pending" for c in new_cuts)

    # 旧单上的剪口再回报必须被拒绝（旧单回报退回）
    r = client.post(f"/cuts/{a_cut['id']}/report", data={"result": "done"})
    with client.session_transaction() as sess:
        flashes = [f[1] for f in sess["_flashes"]]
    assert any("旧单回报已退回" in f for f in flashes)

    # 把新单全部剪完 → 完工
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        ids = [c["id"] for c in db.list_cuts(conn, order2)]
    for cid in ids:
        client.post(f"/cuts/{cid}/report", data={"result": "done"})
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        assert db.get_order(conn, order2)["status"] == "completed"


def test_replan_infeasible_lists_remaining_pending(app, client):
    # 构造：X 下两个梢，待剪 x1 与必留 x2 同枝 → X/T 均不能开口，
    # x1 自身是唯一可行位置；该位置被停用后即无解。
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        tid = db.create_tree(conn, "无解树", "")
        db.add_node(conn, tid, "T", "", "normal")
        db.add_node(conn, tid, "X", "T", "normal")
        db.add_node(conn, tid, "x1", "X", "to_cut")
        db.add_node(conn, tid, "x2", "X", "protected")

    # 初次出单：唯一可行剪口在 x1 本身
    resp = client.post(f"/trees/{tid}/plan", data={"principle": "min_cuts"})
    oid = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        assert [c["node_code"] for c in db.list_cuts(conn, oid)] == ["x1"]

    # x1 也剪不了 → 所有祖先位置都被必留梢挡住 → 无解单，列出仍待剪的 x1
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        cut_id = db.list_cuts(conn, oid)[0]["id"]
    resp = client.post(f"/cuts/{cut_id}/report", data={"result": "blocked"})
    infeasible_oid = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        order = db.get_order(conn, infeasible_oid)
        assert order["status"] == "infeasible"
        assert "x1" in order["reason"]
        page = client.get(f"/orders/{infeasible_oid}").data.decode()
        assert "无解" in page and "x1" in page


def test_blocked_until_infeasible_then_reported(app, client):
    # 单梢待剪：高位剪口 0 损失且剪口数相同，优先最高位 T；
    # 依次停用 T、X、x1 三个可行位置后无解。
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        tid = db.create_tree(conn, "链状树", "")
        db.add_node(conn, tid, "T", "", "normal")
        db.add_node(conn, tid, "X", "T", "normal")
        db.add_node(conn, tid, "x1", "X", "to_cut")

    def current_order_cuts(oid):
        with app.app_context():
            conn = db.get_db(app.config["DB_PATH"])
            return db.list_cuts(conn, oid)

    resp = client.post(f"/trees/{tid}/plan", data={"principle": "min_cuts"})
    o1 = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    cuts = current_order_cuts(o1)
    assert [c["node_code"] for c in cuts] == ["T"]
    resp = client.post(f"/cuts/{cuts[0]['id']}/report", data={"result": "blocked"})
    o2 = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    cuts = current_order_cuts(o2)
    assert [c["node_code"] for c in cuts] == ["X"]
    resp = client.post(f"/cuts/{cuts[0]['id']}/report", data={"result": "blocked"})
    o3 = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    cuts = current_order_cuts(o3)
    assert [c["node_code"] for c in cuts] == ["x1"]
    resp = client.post(f"/cuts/{cuts[0]['id']}/report", data={"result": "blocked"})
    o4 = int(resp.headers["Location"].rstrip("/").split("/")[-1])
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        order = db.get_order(conn, o4)
        assert order["status"] == "infeasible"
        assert "x1" in order["reason"]
        # 历史三张单全部保留
        assert len(db.list_orders(conn, tid)) == 4
        summary = db.progress_summary(conn, tid)
        assert set(summary["blocked_ids"]) == {1, 2, 3}


def test_bulk_import_and_mark_change(app, client):
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        tid = db.create_tree(conn, "批量树", "")
    text = "T,,普通\nA,T,待剪\nB,T,必留\n"
    r = client.post(f"/trees/{tid}/bulk", data={"bulk_text": text})
    assert r.status_code == 302
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        nodes = db.list_nodes(conn, tid)
        assert [n["code"] for n in nodes] == ["T", "A", "B"]
        a = next(n for n in nodes if n["code"] == "A")
        assert a["mark"] == "to_cut"
        b_id = next(n["id"] for n in nodes if n["code"] == "B")
        node_id = a["id"]

    # 改标
    client.post(f"/nodes/{node_id}/mark", data={"mark": "protected"})
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        assert conn.execute(
            "SELECT mark FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()["mark"] == "protected"

    # 给 B 追加分枝后，B 不再是梢，标记被重置为 normal
    client.post(f"/trees/{tid}/nodes",
                data={"code": "B1", "parent_code": "B", "mark": "to_cut"})
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        assert conn.execute(
            "SELECT mark FROM nodes WHERE id = ?", (b_id,)
        ).fetchone()["mark"] == "normal"

    # 坏数据：两个树干
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        tid2 = db.create_tree(conn, "坏树", "")
    r = client.post(f"/trees/{tid2}/bulk", data={"bulk_text": "R1,,\nR2,,\n"})
    with client.session_transaction() as sess:
        assert any("树干" in f[1] for f in sess["_flashes"])

    # 坏数据：孤立成环（A→B→C→A），没有节点能从树干到达，不得写入任何节点
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        tid3 = db.create_tree(conn, "环树", "")
    r = client.post(
        f"/trees/{tid3}/bulk",
        data={"bulk_text": "T,,\nA,B,\nB,C,\nC,A,\n"},
    )
    with client.session_transaction() as sess:
        assert any("环" in f[1] or "无法从树干到达" in f[1] for f in sess["_flashes"])
    with app.app_context():
        conn = db.get_db(app.config["DB_PATH"])
        assert db.list_nodes(conn, tid3) == []


def test_demo_button_and_pages_render(app, client):
    assert client.get("/").status_code == 200
    r = client.post("/demo")
    tid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    assert client.get(f"/trees/{tid}").status_code == 200
    r = client.post(f"/trees/{tid}/plan", data={"principle": "min_loss"})
    oid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    page = client.get(f"/orders/{oid}").data.decode()
    assert "损失健梢最少" in page
    assert "剪口位置" in page
