"""果园修枝工单 Flask 应用。"""

from __future__ import annotations

import os

from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from . import db, planner

MARK_LABELS = {
    planner.TO_CUT: "待剪",
    planner.PROTECTED: "必留",
    planner.NORMAL: "普通健梢",
}
PRINCIPLE_LABELS = {
    planner.MIN_CUTS: "剪口最少",
    planner.MIN_LOSS: "损失健梢最少",
}

# 批量录入每行：编码, 母枝编码（树干留空）, 标记（待剪/必留/普通，可空）
MARK_CN = {
    "待剪": planner.TO_CUT,
    "必留": planner.PROTECTED,
    "普通": planner.NORMAL,
    "普通健梢": planner.NORMAL,
    "to_cut": planner.TO_CUT,
    "protected": planner.PROTECTED,
    "normal": planner.NORMAL,
}

DEMO_ROWS = [
    ("T", "", "普通"),
    ("A", "T", "普通"),
    ("B", "T", "普通"),
    ("A1", "A", "待剪"),
    ("A2", "A", "待剪"),
    ("A3", "A", "普通"),
    ("B1", "B", "普通"),
    ("B2", "B", "待剪"),
    ("B3", "B", "待剪"),
    ("B4", "B", "必留"),
    ("B1a", "B1", "待剪"),
    ("B1b", "B1", "待剪"),
]


def create_app(db_path=None):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "demo-secret-key")
    app.config["DB_PATH"] = db_path or os.environ.get(
        "PRUNING_DB", "/data/pruning.db"
    )

    os.makedirs(os.path.dirname(app.config["DB_PATH"]) or ".", exist_ok=True)
    db.init_db(app.config["DB_PATH"])

    def conn():
        if "conn" not in g:
            g.conn = db.get_db(app.config["DB_PATH"])
        return g.conn

    @app.teardown_appcontext
    def _close(_exc):
        c = g.pop("conn", None)
        if c is not None:
            c.close()

    @app.template_filter("mark_label")
    def _mark_label(m):
        return MARK_LABELS.get(m, m)

    @app.template_filter("principle_label")
    def _principle_label(p):
        return PRINCIPLE_LABELS.get(p, p)

    # ---------------- 首页 / 树列表 ----------------

    @app.route("/")
    def index():
        trees = db.list_trees(conn())
        return render_template("index.html", trees=trees)

    @app.route("/trees/new", methods=["POST"])
    def new_tree():
        name = request.form.get("name", "").strip()
        note = request.form.get("note", "").strip()
        if not name:
            flash("请填写树名", "error")
            return redirect(url_for("index"))
        try:
            tid = db.create_tree(conn(), name, note)
        except Exception as exc:  # 重名等
            flash(f"建树失败：{exc}", "error")
            return redirect(url_for("index"))
        return redirect(url_for("tree_detail", tree_id=tid))

    @app.route("/trees/<int:tree_id>")
    def tree_detail(tree_id):
        tree = db.get_tree(conn(), tree_id)
        if tree is None:
            abort(404)
        nodes = db.list_nodes(conn(), tree_id)
        orders = db.list_orders(conn(), tree_id)
        summary = db.progress_summary(conn(), tree_id)
        latest = db.latest_order(conn(), tree_id)
        latest_cuts = db.list_cuts(conn(), latest["id"]) if latest else []
        by_id = {n["id"]: n for n in nodes}
        child_map = {}
        roots = []
        for n in nodes:
            child_map.setdefault(n["parent_id"], []).append(n)
            if n["parent_id"] is None:
                roots.append(n)

        # 已剪位置的全部后代都已随剪口去除，页面上统一置灰。
        gone_ids = set()
        walk = list(summary["done_ids"])
        while walk:
            cur = walk.pop()
            if cur in gone_ids:
                continue
            gone_ids.add(cur)
            walk.extend(k["id"] for k in child_map.get(cur, []))

        def render_branch(n, depth=0):
            kids = child_map.get(n["id"], [])
            is_tip = not kids
            if n["id"] in summary["done_ids"]:
                state = "done"
            elif n["id"] in gone_ids:
                state = "gone"
            elif any(n["id"] == c["node_id"] for c in latest_cuts):
                c = next(c for c in latest_cuts if c["node_id"] == n["id"])
                state = c["status"]
            else:
                state = "normal"
            return {
                "node": n,
                "depth": depth,
                "is_tip": is_tip,
                "state": state,
                "kids": [render_branch(k, depth + 1) for k in kids],
            }

        tree_view = [render_branch(r) for r in roots]
        return render_template(
            "tree.html",
            tree=tree,
            tree_view=tree_view,
            orders=orders,
            latest=latest,
            latest_cuts=latest_cuts,
            summary=summary,
            by_id=by_id,
            mark_labels=MARK_LABELS,
        )

    @app.route("/trees/<int:tree_id>/delete", methods=["POST"])
    def tree_delete(tree_id):
        if db.get_tree(conn(), tree_id) is None:
            abort(404)
        db.delete_tree(conn(), tree_id)
        flash("树及其全部工单已删除", "ok")
        return redirect(url_for("index"))

    @app.route("/trees/<int:tree_id>/reset", methods=["POST"])
    def tree_reset(tree_id):
        if db.get_tree(conn(), tree_id) is None:
            abort(404)
        db.reset_tree(conn(), tree_id)
        flash("现场进度已清空，树体和标记保留", "ok")
        return redirect(url_for("tree_detail", tree_id=tree_id))

    # ---------------- 枝条录入 ----------------

    @app.route("/trees/<int:tree_id>/nodes", methods=["POST"])
    def add_node_route(tree_id):
        if db.get_tree(conn(), tree_id) is None:
            abort(404)
        code = request.form.get("code", "").strip()
        parent_code = request.form.get("parent_code", "").strip()
        mark = request.form.get("mark", planner.NORMAL)
        if not code:
            flash("枝条编码不能为空", "error")
            return redirect(url_for("tree_detail", tree_id=tree_id))
        if mark not in planner.VALID_MARKS:
            mark = planner.NORMAL
        try:
            db.add_node(conn(), tree_id, code, parent_code, mark)
        except Exception as exc:
            flash(f"录入失败：{exc}", "error")
        return redirect(url_for("tree_detail", tree_id=tree_id))

    @app.route("/trees/<int:tree_id>/bulk", methods=["POST"])
    def bulk_import(tree_id):
        if db.get_tree(conn(), tree_id) is None:
            abort(404)
        if db.list_nodes(conn(), tree_id):
            flash("批量录入只能用于空树，请逐枝追加或新建一棵树", "error")
            return redirect(url_for("tree_detail", tree_id=tree_id))
        text = request.form.get("bulk_text", "")
        parsed, errors = _parse_bulk(text)
        if errors:
            for e in errors:
                flash(e, "error")
            return redirect(url_for("tree_detail", tree_id=tree_id))
        try:
            for code, parent_code, mark in parsed:
                db.add_node(conn(), tree_id, code, parent_code, mark)
            flash(f"已批量录入 {len(parsed)} 个枝条", "ok")
        except Exception as exc:
            flash(f"批量录入失败：{exc}", "error")
        return redirect(url_for("tree_detail", tree_id=tree_id))

    @app.route("/nodes/<int:node_id>/mark", methods=["POST"])
    def set_mark(node_id):
        node = conn().execute(
            "SELECT * FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()
        if node is None:
            abort(404)
        mark = request.form.get("mark", planner.NORMAL)
        if mark not in planner.VALID_MARKS:
            flash("标记不合法", "error")
        else:
            try:
                db.update_mark(conn(), node_id, mark)
            except ValueError as exc:
                flash(str(exc), "error")
        return redirect(url_for("tree_detail", tree_id=node["tree_id"]))

    # ---------------- 出单 / 回报 / 重排 ----------------

    @app.route("/trees/<int:tree_id>/plan", methods=["POST"])
    def make_plan(tree_id):
        tree = db.get_tree(conn(), tree_id)
        if tree is None:
            abort(404)
        principle = request.form.get("principle", planner.MIN_CUTS)
        if principle not in planner.VALID_PRINCIPLES:
            flash("出单原则不合法", "error")
            return redirect(url_for("tree_detail", tree_id=tree_id))

        nodes = db.list_nodes(conn(), tree_id)
        if not nodes:
            flash("请先录入枝条再出单", "error")
            return redirect(url_for("tree_detail", tree_id=tree_id))

        latest = db.latest_order(conn(), tree_id)
        if latest and latest["status"] == "active":
            flash("当前已有进行中的单子；如遇剪不了请在单上回报，系统会自动重排", "error")
            return redirect(url_for("order_detail", order_id=latest["id"]))

        summary = db.progress_summary(conn(), tree_id)
        result = planner.plan(
            nodes, summary["blocked_ids"], summary["done_ids"], principle
        )
        if result.feasible:
            oid = db.create_order(
                conn(), tree_id, principle, result,
                supersedes_id=latest["id"] if latest else None,
            )
            flash(
                f"已按「{PRINCIPLE_LABELS[principle]}」出单：{result.cut_count} 个剪口，"
                f"预计一并带走 {result.healthy_loss} 个普通健梢",
                "ok",
            )
            return redirect(url_for("order_detail", order_id=oid))

        reason = "仍待剪枝梢无可行剪口：" + "、".join(result.infeasible_tips)
        oid = db.mark_infeasible_order(conn(), tree_id, principle, reason)
        flash("无解：" + reason, "error")
        return redirect(url_for("order_detail", order_id=oid))

    @app.route("/orders/<int:order_id>")
    def order_detail(order_id):
        order = db.get_order(conn(), order_id)
        if order is None:
            abort(404)
        tree = db.get_tree(conn(), order["tree_id"])
        cuts = db.list_cuts(conn(), order_id)
        nodes = db.list_nodes(conn(), order["tree_id"])
        by_id = {n["id"]: n for n in nodes}
        parent_map = {n["id"]: n["parent_id"] for n in nodes}
        for c in cuts:
            c["path"] = planner._path_of(by_id, parent_map, c["node_id"])
        prev_order = None
        if order["supersedes_id"]:
            prev_order = db.get_order(conn(), order["supersedes_id"])
        return render_template(
            "order.html",
            tree=tree,
            order=order,
            cuts=cuts,
            prev_order=prev_order,
            principle_labels=PRINCIPLE_LABELS,
        )

    @app.route("/cuts/<int:cut_id>/report", methods=["POST"])
    def report_cut(cut_id):
        cut = db.get_cut(conn(), cut_id)
        if cut is None:
            abort(404)
        ok = request.form.get("result") == "done"
        order_id = cut["work_order_id"]
        order = db.get_order(conn(), order_id)
        tree_id = order["tree_id"]
        try:
            _, status = db.report_cut(conn(), cut_id, ok)
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("order_detail", order_id=order_id))

        if status == "done":
            # 检查是否全部剪完。
            order = db.get_order(conn(), order_id)
            pending = conn().execute(
                "SELECT COUNT(*) AS n FROM cuts WHERE work_order_id = ? AND status = 'pending'",
                (order_id,),
            ).fetchone()["n"]
            if pending == 0:
                nodes = db.list_nodes(conn(), tree_id)
                summary = db.progress_summary(conn(), tree_id)
                ok_verify, protected_lost = planner.verify_result(
                    nodes, summary["done_ids"]
                )
                if ok_verify and not protected_lost:
                    db.complete_order(conn(), order_id)
                    flash("全部剪口回报完成，核对通过：待剪梢已去尽，必留梢全部保留", "ok")
                else:
                    flash(
                        "回报完成但核对异常：待剪残留或误伤必留梢 "
                        + "、".join(protected_lost),
                        "error",
                    )
            else:
                flash("已记录剪完", "ok")
            return redirect(url_for("order_detail", order_id=order_id))

        # status == blocked：停用该剪口，旧单未执行剪口退回，按现状重排。
        blocked_cut = db.get_cut(conn(), cut_id)
        reason = f"剪口 {blocked_cut['node_code']} 报剪不了，停用该位置并重排"
        db.supersede_order(conn(), order_id, reason)
        nodes = db.list_nodes(conn(), tree_id)
        summary = db.progress_summary(conn(), tree_id)
        result = planner.plan(
            nodes, summary["blocked_ids"], summary["done_ids"], order["principle"]
        )
        if result.feasible:
            new_id = db.create_order(
                conn(), tree_id, order["principle"], result,
                supersedes_id=order_id, reason=reason,
            )
            flash(
                reason + f"；新单（沿用「{PRINCIPLE_LABELS[order['principle']]}」原则）"
                f"共 {result.cut_count} 个剪口，预计带走 {result.healthy_loss} 个普通健梢",
                "ok",
            )
            return redirect(url_for("order_detail", order_id=new_id))

        reason2 = "重排无解，仍待剪枝梢：" + "、".join(result.infeasible_tips)
        new_id = db.mark_infeasible_order(
            conn(), tree_id, order["principle"], reason2
        )
        flash(reason2, "error")
        return redirect(url_for("order_detail", order_id=new_id))

    # ---------------- 演示数据 ----------------

    @app.route("/demo", methods=["POST"])
    def load_demo():
        existing = conn().execute(
            "SELECT id FROM trees WHERE name = ?", ("示范树-01",)
        ).fetchone()
        if existing:
            return redirect(url_for("tree_detail", tree_id=existing["id"]))
        tid = db.create_tree(conn(), "示范树-01", "内置演示：两种原则会给出不同单子")
        for code, parent_code, mark_cn in DEMO_ROWS:
            db.add_node(
                conn(), tid, code, parent_code, MARK_CN[mark_cn]
            )
        flash("已载入示范树，可直接选择原则出单", "ok")
        return redirect(url_for("tree_detail", tree_id=tid))

    return app


def _parse_bulk(text):
    """解析批量文本。每行 ``编码,母枝编码,标记``，母枝与标记可空。"""
    parsed = []
    errors = []
    seen = set()
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.replace("，", ",").split(",")]
        if len(parts) > 3:
            errors.append(f"第 {lineno} 行字段过多：{line}")
            continue
        code = parts[0] if parts else ""
        parent_code = parts[1] if len(parts) > 1 else ""
        mark_cn = parts[2] if len(parts) > 2 else ""
        if not code:
            errors.append(f"第 {lineno} 行缺少枝条编码")
            continue
        if code in seen:
            errors.append(f"第 {lineno} 行编码重复：{code}")
            continue
        seen.add(code)
        mark = planner.NORMAL
        if mark_cn:
            mark = MARK_CN.get(mark_cn)
            if mark is None:
                errors.append(f"第 {lineno} 行标记无法识别：{mark_cn}")
                continue
        parsed.append((code, parent_code, mark))
    if errors:
        return [], errors
    codes = {p[0] for p in parsed}
    for code, parent_code, _ in parsed:
        if parent_code and parent_code not in codes:
            errors.append(f"枝条 {code} 的母枝 {parent_code} 未在录入内容中找到")
    roots = [p[0] for p in parsed if not p[1]]
    if len(roots) != 1:
        errors.append(f"必须恰好有一个树干（无母枝的节点），当前有 {len(roots)} 个")
    if not errors:
        # 从唯一树干向下遍历：走不到的节点意味着成环或挂在子图之外。
        kids = {}
        for code, parent_code, _ in parsed:
            kids.setdefault(parent_code, []).append(code)
        seen = set()
        stack = [roots[0]]
        while stack:
            cur = stack.pop()
            if cur in seen:  # 防御：环或重复挂载
                continue
            seen.add(cur)
            stack.extend(kids.get(cur, []))
        missing = codes - seen
        if missing:
            errors.append("存在环状母枝引用或无法从树干到达的枝条：" + "、".join(sorted(missing)))
    return ([] if errors else parsed), errors
