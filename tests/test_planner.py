"""规划算法单元测试：两种原则、必留约束、停用重排、无解判定。"""

import pytest

from app import planner
from app.planner import (
    MIN_CUTS,
    MIN_LOSS,
    NORMAL,
    PROTECTED,
    TO_CUT,
    PlanResult,
    plan,
    verify_result,
)


def make_nodes(spec):
    """spec: [(id, parent_id, code, mark)]，seq 按给定顺序。"""
    return [
        {"id": i, "parent_id": p, "code": c, "mark": m, "seq": idx}
        for idx, (i, p, c, m) in enumerate(spec)
    ]


# 演示树（B4 为必留梢，挡住树干/B 枝上的粗放剪口）：
# T
# ├ A: A1(待剪) A2(待剪) A3(普通)
# └ B: B1(B1a待剪 B1b待剪) B2(待剪) B3(待剪) B4(必留)
DEMO = make_nodes([
    (1, None, "T", NORMAL),
    (2, 1, "A", NORMAL),
    (3, 1, "B", NORMAL),
    (4, 2, "A1", TO_CUT),
    (5, 2, "A2", TO_CUT),
    (6, 2, "A3", NORMAL),
    (7, 3, "B1", NORMAL),
    (8, 3, "B2", TO_CUT),
    (9, 3, "B3", TO_CUT),
    (12, 3, "B4", PROTECTED),
    (10, 7, "B1a", TO_CUT),
    (11, 7, "B1b", TO_CUT),
])


def cut_codes(result):
    return [c.code for c in result.cuts]


def test_min_cuts_principle_on_demo():
    r = plan(DEMO, disabled_ids=set(), done_ids=set(), principle=MIN_CUTS)
    assert r.feasible
    # A 一剪带走 A1/A2（损失 A3 一个健梢）；B1、B2、B3 各一剪 → 共 4 剪口
    assert cut_codes(r) == ["A", "B1", "B2", "B3"]
    assert r.cut_count == 4
    assert r.healthy_loss == 1
    assert all(isinstance(c, planner.PlannedCut) for c in r.cuts)
    assert r.cuts[0].path == "T / A"


def test_min_loss_principle_on_demo():
    r = plan(DEMO, disabled_ids=set(), done_ids=set(), principle=MIN_LOSS)
    assert r.feasible
    # 不损失任何普通健梢；B1 处一剪覆盖两个待剪梢且 0 损失，并列时优先少剪口
    assert r.cut_count == 5
    assert r.healthy_loss == 0
    assert cut_codes(r) == ["A1", "A2", "B1", "B2", "B3"]


def test_protected_tip_forbids_ancestor_cut():
    # A3 改成必留后，A 处不能开口，只能剪到梢
    nodes = [dict(n) for n in DEMO]
    nodes[5] = {**nodes[5], "mark": PROTECTED}
    r = plan(nodes, set(), set(), MIN_CUTS)
    assert r.feasible
    codes = cut_codes(r)
    assert "A" not in codes
    assert {"A1", "A2"}.issubset(codes)
    assert r.healthy_loss == 0


def test_infeasible_when_tocut_tip_itself_protected_path_only():
    # 待剪梢 x1 与必留梢 x2 同生在 X 下：X/T 都不能开口，
    # 再把 x1 自身位置停用后，x1 没有任何可行剪口 → 无解
    nodes = make_nodes([
        (1, None, "T", NORMAL),
        (2, 1, "X", NORMAL),
        (3, 2, "x1", TO_CUT),
        (4, 2, "x2", PROTECTED),
    ])
    r0 = plan(nodes, set(), set(), MIN_CUTS)
    assert r0.feasible
    assert cut_codes(r0) == ["x1"]
    r = plan(nodes, disabled_ids={3}, done_ids=set(), principle=MIN_CUTS)
    assert not r.feasible
    assert r.infeasible_tips == ["x1"]


def test_blocked_position_is_disabled_and_replan():
    # 剪口最少首选 A；A 报剪不了后停用，重排改为 A1、A2 两个剪口
    r1 = plan(DEMO, set(), set(), MIN_CUTS)
    assert "A" in cut_codes(r1)
    r2 = plan(DEMO, disabled_ids={2}, done_ids=set(), principle=MIN_CUTS)
    assert r2.feasible
    assert "A" not in cut_codes(r2)
    assert {"A1", "A2"}.issubset(cut_codes(r2))
    # B 侧不受影响
    assert {"B1", "B2", "B3"}.issubset(cut_codes(r2))
    assert r2.cut_count == 5


def test_done_subtree_removed_and_coverage_shrinks():
    # 已在 B2 剪完：B2 子树消失，方案不再覆盖它
    r = plan(DEMO, disabled_ids=set(), done_ids={8}, principle=MIN_CUTS)
    assert r.feasible
    codes = cut_codes(r)
    assert "B2" not in codes
    assert "A" in codes
    assert r.cut_count == 3
    # 完工核对：还有待剪残留 → 未完成
    done, lost = verify_result(DEMO, {8})
    assert done is False
    assert lost == []


def test_verify_completed_and_protected_damage_detection():
    # 全量方案剪完后核对通过
    r = plan(DEMO, set(), set(), MIN_CUTS)
    done_ids = {c.node_id for c in r.cuts}
    ok, protected_lost = verify_result(DEMO, done_ids)
    assert ok is True
    assert protected_lost == []

    # 直接在含必留梢的子树开口会被核对出来（记录层防护）
    nodes = [dict(n) for n in DEMO]
    nodes[5] = {**nodes[5], "mark": PROTECTED}  # A3 必留
    ok, protected_lost = verify_result(nodes, {2})  # 在 A 开口
    assert ok is False
    assert protected_lost == ["A3"]


def test_blocked_every_cover_becomes_infeasible():
    # 孤立待剪梢 x1 的所有可行位置（x1、X、T）都停用 → 无解并列出该梢
    nodes = make_nodes([
        (1, None, "T", NORMAL),
        (2, 1, "X", NORMAL),
        (3, 2, "x1", TO_CUT),
    ])
    r = plan(nodes, disabled_ids={3, 2, 1}, done_ids=set(), principle=MIN_LOSS)
    assert not r.feasible
    assert r.infeasible_tips == ["x1"]
    assert r.cuts == []


def test_no_pending_tips_means_empty_plan():
    nodes = make_nodes([
        (1, None, "T", NORMAL),
        (2, 1, "a", NORMAL),
        (3, 1, "b", PROTECTED),
    ])
    r = plan(nodes, set(), set(), MIN_CUTS)
    assert r.feasible
    assert r.cut_count == 0
    assert r.healthy_loss == 0


def test_min_loss_never_prefers_bundling_healthy_tips():
    # 根处一剪：1 剪口且损失 1 健梢；只剪 a：1 剪口 0 损失
    # min_cuts 下两者剪口数并列，取损失更小的 a；min_loss 同样取 a
    nodes = make_nodes([
        (1, None, "T", NORMAL),
        (2, 1, "a", TO_CUT),
        (3, 1, "b", NORMAL),
    ])
    rc = plan(nodes, set(), set(), MIN_CUTS)
    assert cut_codes(rc) == ["a"]
    assert rc.healthy_loss == 0
    rl = plan(nodes, set(), set(), MIN_LOSS)
    assert cut_codes(rl) == ["a"]
    assert rl.healthy_loss == 0


def test_min_cuts_bundles_when_healthy_tip_is_under_tocut_only_branch():
    # b 也是待剪：根处一剪覆盖两梢，损失 1 个普通健梢 c，剪口最少优先
    nodes = make_nodes([
        (1, None, "T", NORMAL),
        (2, 1, "a", TO_CUT),
        (3, 1, "b", TO_CUT),
        (4, 1, "c", NORMAL),
    ])
    rc = plan(nodes, set(), set(), MIN_CUTS)
    assert cut_codes(rc) == ["T"]
    assert rc.cut_count == 1
    assert rc.healthy_loss == 1
    rl = plan(nodes, set(), set(), MIN_LOSS)
    assert cut_codes(rl) == ["a", "b"]
    assert rl.cut_count == 2
    assert rl.healthy_loss == 0


def test_invalid_principle_rejected():
    with pytest.raises(ValueError):
        plan(DEMO, set(), set(), "whatever")


def test_forest_with_two_roots_covers_both():
    # 两棵独立树干（森林）：两个根的待剪梢都必须被覆盖
    nodes = make_nodes([
        (1, None, "T1", NORMAL),
        (2, 1, "a1", TO_CUT),
        (3, None, "T2", NORMAL),
        (4, 3, "b1", TO_CUT),
        (5, 3, "b2", PROTECTED),
    ])
    r = plan(nodes, set(), set(), MIN_CUTS)
    assert r.feasible
    # T1 下无健梢，在 T1 开口 0 损失 1 剪口；
    # b1 与必留梢 b2 同枝，T2 不能剪，只能剪 b1 本身
    assert cut_codes(r) == ["T1", "b1"]
    assert r.cut_count == 2
