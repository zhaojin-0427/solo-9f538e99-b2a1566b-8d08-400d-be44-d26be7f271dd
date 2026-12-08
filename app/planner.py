"""修枝方案规划（纯函数模块，不依赖 Flask / 数据库，便于单元测试）。

领域规则
--------
- 一棵树由若干枝条节点组成，父节点是着生母枝，子节点是分枝；无根的节点为树干。
- 只有枝梢（叶节点）需要打标：``to_cut`` 待剪、``protected`` 必留、``normal`` 普通健梢。
- 一个剪口落在某个节点上，会带走该枝条及其全部分枝（整棵子树）。
- 剪口可行的条件：该子树内不含任何必留梢，且该位置没有被领班停用。
- 一张单子必须覆盖全部仍在树上的待剪梢；剪口之间互不嵌套（天然构成反链）。

两种出单原则
------------
- ``min_cuts`` 剪口最少，并列时取损失健梢更少、位置编码更靠前的方案。
- ``min_loss`` 损失健梢最少，并列时取剪口更少、位置编码更靠前的方案。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

TO_CUT = "to_cut"
PROTECTED = "protected"
NORMAL = "normal"
VALID_MARKS = (TO_CUT, PROTECTED, NORMAL)

MIN_CUTS = "min_cuts"
MIN_LOSS = "min_loss"
VALID_PRINCIPLES = (MIN_CUTS, MIN_LOSS)


@dataclass
class PlannedCut:
    """规划出来的一个剪口。"""

    node_id: int
    code: str
    path: str
    healthy_loss: int  # 该剪口会一并带走的普通健梢数


@dataclass
class PlanResult:
    """一次规划的结果。"""

    feasible: bool
    principle: str
    cuts: list[PlannedCut] = field(default_factory=list)
    cut_count: int = 0
    healthy_loss: int = 0
    infeasible_tips: list[str] = field(default_factory=list)  # 无解时仍待剪的枝梢编码


def _build_index(nodes):
    """返回 children / parent / by_id，并保证子节点顺序稳定。"""
    children = defaultdict(list)
    parent = {}
    by_id = {}
    for n in nodes:
        nid = n["id"]
        by_id[nid] = n
        parent[nid] = n["parent_id"]
        children[n["parent_id"]].append(nid)
    for kids in children.values():
        kids.sort(key=lambda i: (by_id[i].get("seq", 0), by_id[i]["code"], i))
    roots = [n["id"] for n in nodes if n["parent_id"] is None]
    return children, parent, by_id, roots


def _live_view(nodes, done_ids):
    """剔除已剪子树后，得到仍在树上的节点视图及后序遍历顺序。"""
    children, parent, by_id, roots = _build_index(nodes)

    removed: set[int] = set()
    stack = [d for d in done_ids if d in by_id]
    while stack:
        x = stack.pop()
        if x in removed:
            continue
        removed.add(x)
        stack.extend(children[x])

    live = {n["id"] for n in nodes if n["id"] not in removed}

    post: list[int] = []
    walk = [r for r in roots if r in live]
    seen: set[int] = set()
    while walk:
        x = walk.pop()
        if x in seen:
            continue
        seen.add(x)
        post.append(x)
        walk.extend(c for c in children[x] if c in live)
    post.reverse()
    return children, parent, by_id, roots, live, post, removed


def plan(nodes, disabled_ids, done_ids, principle):
    """根据现状给出修剪方案。

    参数
    ----
    nodes: 节点字典列表，键含 id / parent_id / code / mark / seq。
    disabled_ids: 已被领班判定“剪不了”而停用的剪口位置。
    done_ids: 已报“剪完”的剪口位置（其子树已不存在）。
    principle: ``min_cuts`` 或 ``min_loss``。
    """
    if principle not in VALID_PRINCIPLES:
        raise ValueError(f"未知出单原则: {principle}")

    children, parent, by_id, roots, live, post, removed = _live_view(nodes, done_ids)
    disabled = set(disabled_ids)

    # 子树聚合量：safe=子树内无必留梢；pend=待剪梢数；hcnt=普通健梢数（只数叶梢）。
    safe: dict[int, bool] = {}
    pend: dict[int, int] = {}
    hcnt: dict[int, int] = {}
    for u in post:
        kids = [c for c in children[u] if c in live]
        node = by_id[u]
        is_tip = not kids
        safe[u] = node["mark"] != PROTECTED and all(safe[k] for k in kids)
        pend[u] = (1 if is_tip and node["mark"] == TO_CUT else 0) + sum(
            pend[k] for k in kids
        )
        hcnt[u] = (1 if is_tip and node["mark"] == NORMAL else 0) + sum(
            hcnt[k] for k in kids
        )

    # 自底向上 DP：每个节点记录 (剪口数, 健梢损失, 剪口集合)，无解记 None。
    dp: dict[int, tuple | None] = {}
    for u in post:
        kids = [c for c in children[u] if c in live]
        options = []

        # 方案一：不在 u 下剪，问题下放给各分枝。
        # 若 u 自身就是待剪梢，子分枝无法替它覆盖，此选项无效（只能靠 u 或祖先开口）。
        child_plans = [dp[k] for k in kids]
        if by_id[u]["mark"] != TO_CUT and all(p is not None for p in child_plans):
            cut_set: set[int] = set()
            cut_n = 0
            loss = 0
            for p in child_plans:
                cut_n += p[0]
                loss += p[1]
                cut_set |= p[2]
            options.append((cut_n, loss, frozenset(cut_set)))

        # 方案二：直接在 u 开口（须未停用且子树内无必留梢）。
        if u not in disabled and safe[u]:
            options.append((1, hcnt[u], frozenset({u})))

        if not options:
            dp[u] = None
            continue

        def sort_key(opt):
            cut_n, loss, chosen = opt
            code_key = "/".join(sorted(by_id[i]["code"] for i in chosen))
            if principle == MIN_CUTS:
                return (cut_n, loss, code_key)
            return (loss, cut_n, code_key)

        dp[u] = min(options, key=sort_key)

    # 多根森林：合并所有存活树干的解；任一树干无解则整树无解。
    live_roots = [r for r in roots if r in live]
    if not live_roots:
        root_solution = (0, 0, frozenset())
    elif any(dp[r] is None for r in live_roots):
        root_solution = None
    else:
        root_solution = (
            sum(dp[r][0] for r in live_roots),
            sum(dp[r][1] for r in live_roots),
            frozenset().union(*(dp[r][2] for r in live_roots)),
        )

    if root_solution is None:
        return PlanResult(
            feasible=False,
            principle=principle,
            infeasible_tips=_uncoverable_tips(by_id, parent, live, safe, disabled),
        )

    _, _, chosen = root_solution
    cut_nodes = sorted(chosen, key=lambda i: (by_id[i].get("seq", 0), by_id[i]["code"], i))
    cuts = [
        PlannedCut(
            node_id=i,
            code=by_id[i]["code"],
            path=_path_of(by_id, parent, i),
            healthy_loss=hcnt[i],
        )
        for i in cut_nodes
    ]
    return PlanResult(
        feasible=True,
        principle=principle,
        cuts=cuts,
        cut_count=len(cuts),
        healthy_loss=sum(c.healthy_loss for c in cuts),
    )


def _uncoverable_tips(by_id, parent, live, safe, disabled):
    """无解时找出已经无法被任何可行剪口覆盖的待剪梢。"""
    result = []
    for nid, node in by_id.items():
        if nid not in live or node["mark"] != TO_CUT:
            continue
        x = nid
        coverable = False
        while x is not None and x in live:
            if x not in disabled and safe[x]:
                coverable = True
                break
            x = parent[x]
        if not coverable:
            result.append(node["code"])
    return sorted(result)


def _path_of(by_id, parent, nid):
    chain = []
    x = nid
    while x is not None:
        chain.append(by_id[x]["code"])
        x = parent[x]
    chain.reverse()
    return " / ".join(chain)


def remaining_pending(nodes, done_ids):
    """仍在树上的待剪梢编码列表。"""
    _, _, by_id, _, live, _, _ = _live_view(nodes, done_ids)
    return sorted(
        by_id[i]["code"] for i in live if by_id[i]["mark"] == TO_CUT
    )


def verify_result(nodes, done_ids):
    """完工核对：返回 (是否全部待剪已去, 被误伤的必留梢编码列表)。"""
    _, _, by_id, _, live, _, removed = _live_view(nodes, done_ids)
    pending_left = [
        by_id[i]["code"] for i in live if by_id[i]["mark"] == TO_CUT
    ]
    protected_lost = sorted(
        by_id[i]["code"] for i in removed if by_id[i]["mark"] == PROTECTED
    )
    return (not pending_left), protected_lost
