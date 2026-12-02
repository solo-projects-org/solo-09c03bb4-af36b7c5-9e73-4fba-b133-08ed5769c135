"""依据引用图：建图、缺失引用/循环校验、追溯原件与路线摘要。

数据模型（与 CSV 对应）：
- 每个 CSV 行是某张照片下的一条“依据”，主键 (照片号, 依据号)。
- 第 5 列“引用依据号”列出同一张照片内、本依据所引用的其它依据号，可多条。
- 引用列为空的依据本身就是“原件”，其依据号即原件号。
- 沿引用边一直走到没有出边的节点，该节点的依据号就是“追溯所得原件号”。

多层转引（菱形/分层网状图）下，路线总数会按层数指数增长：几十条依据
即可对应几十万条甚至更多路线。本模块不再逐条展开路线，而是在 DAG 上
用动态规划直接算出“路线摘要”：
- ``originals``：从该节点可达的**全部**原件号（完整集合，配对判定仍用它）；
- 对每个原件给出**一条**确定的最短路线（并列最短时按依据号自然序选最小，
  与 CSV 行序、引用书写顺序无关）；
- 到每个原件的全部路线数 ``route_count``，以及相对“只列一条”省去的条数
  ``omitted``（= route_count - 1）。
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from typing import Iterable

sys.setrecursionlimit(10000)


@dataclass(frozen=True)
class Node:
    photo_no: str
    basis_no: str
    year_start: int
    year_end: int
    refs: tuple[str, ...]


@dataclass(frozen=True)
class RouteInfo:
    """从某个依据到一个原件的路线摘要（每个原件只保留一条最短路线）。"""

    original: str
    hops: int  # 最短路线的边数（节点数 - 1）
    route_count: int  # 从起点到该原件的全部不同路线数
    shortest_path: tuple[str, ...]  # 最短路线上的依据号：起点 … 原件
    missing_target: bool = False  # 终点是否为“引用目标缺失”的防御性终点

    @property
    def omitted(self) -> int:
        """展示最短 1 条时，相对全部路线省去的条数。"""
        return max(0, self.route_count - 1)

    def path_text(self) -> str:
        return format_path(self.shortest_path)

    def line_text(self) -> str:
        return format_route_line(self)


@dataclass(frozen=True)
class TraceSummary:
    """一个依据节点的完整追溯摘要。"""

    key: tuple[str, str]
    originals: tuple[str, ...]  # 全部可达原件号（自然序、去重）
    routes: tuple[RouteInfo, ...]  # 每个原件一条 RouteInfo（按原件自然序）
    total_routes: int  # 跨全部原件的路线总数
    omitted_routes: int  # 只展示每原件一条时，总共省去的路线条数

    def route_lines(self) -> list[str]:
        return [route.line_text() for route in self.routes]


def natural_key(value: str):
    """自然排序：ZP-2 排在 ZP-10 前面。"""
    return tuple(
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", str(value))
    )


def path_sort_key(path: Iterable[str]) -> tuple:
    """路线的确定性排序键：逐节点用自然序比较，与 CSV 行序无关。"""
    return tuple(natural_key(node) for node in path)


def route_rank(hops: int, path: tuple[str, ...]) -> tuple:
    """并列最短时的总序键：边数 → 自然序路线 → 原始号字典序（兜底全序）。

    三段都不依赖字典/列表遍历顺序，因此调换 CSV 行序（甚至引用书写顺序）
    后选出的仍是同一条路线。
    """
    return (hops, path_sort_key(path), tuple(str(node) for node in path))


def format_path(path: Iterable[str]) -> str:
    """把路线上的依据号序列渲染成 ``A → M → O`` 形式。"""
    return " → ".join(str(node) for node in path)


def format_route_line(route: RouteInfo) -> str:
    """渲染“每个原件一条最短路线 + 省去条数”的可读摘要行。"""
    base = route.path_text()
    if route.route_count <= 1 and not route.missing_target:
        # 只有唯一路线（本身即最短）时保持简洁，不追加计数说明
        return base
    note = (
        f"最短路线；到原件「{route.original}」共有 {route.route_count} 条路线，"
        f"仅列此 1 条，省去 {route.omitted} 条未展开"
    )
    if route.missing_target:
        note = "引用目标缺失，按引用号作为终点；" + note
    return f"{base}（{note}）"


def build_nodes(records: Iterable[dict]) -> dict[tuple[str, str], Node]:
    """把行记录（含 refs 列表）建成图节点字典。"""
    nodes: dict[tuple[str, str], Node] = {}
    for record in records:
        photo = str(record["photo_no"]).strip()
        basis = str(record["basis_no"]).strip()
        refs = tuple(
            str(ref).strip()
            for ref in record.get("refs", [])
            if str(ref).strip()
        )
        nodes[(photo, basis)] = Node(
            photo_no=photo,
            basis_no=basis,
            year_start=int(record["year_start"]),
            year_end=int(record["year_end"]),
            refs=refs,
        )
    return nodes


def find_cycles(nodes: dict[tuple[str, str], Node]) -> list[tuple[str, list[str]]]:
    """返回图中发现的环：(照片号, 环上依据号列表，首尾不重复)。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {key: WHITE for key in nodes}
    stack: list[tuple[str, str]] = []
    cycles: list[tuple[str, list[str]]] = []

    def dfs(key: tuple[str, str]) -> None:
        color[key] = GRAY
        stack.append(key)
        node = nodes[key]
        for ref in node.refs:
            target = (node.photo_no, ref)
            if target not in nodes:
                continue  # 缺失引用由 graph_errors 单独报告
            if color[target] == GRAY:
                start = stack.index(target)
                cycle_keys = stack[start:] + [target]
                cycles.append((target[0], [k[1] for k in cycle_keys]))
            elif color[target] == WHITE:
                dfs(target)
        stack.pop()
        color[key] = BLACK

    for key in nodes:
        if color[key] == WHITE:
            dfs(key)
    return cycles


def graph_errors(nodes: dict[tuple[str, str], Node]) -> list[str]:
    """合并后全图校验：缺失引用 + 循环。返回中文错误列表（空=通过）。"""
    errors: list[str] = []
    for (photo, basis), node in sorted(nodes.items(), key=lambda kv: natural_key(kv[0][0])):
        for ref in node.refs:
            if (photo, ref) not in nodes:
                errors.append(
                    f"照片「{photo}」的依据「{basis}」引用了同照片内不存在的依据号「{ref}」"
                    f"（缺失引用；合并后该依据仍不存在）"
                )
    for photo, cycle in find_cycles(nodes):
        chain = " → ".join(cycle)
        errors.append(f"照片「{photo}」的依据引用存在循环：{chain}（循环引用）")
    return errors


def trace_route_summaries(
    nodes: dict[tuple[str, str], Node],
) -> dict[tuple[str, str], TraceSummary]:
    """对每个节点直接计算路线摘要（不展开任何路线列表）。

    入库数据已经过无环、引用完整校验；这里的递归 DP 对异常图做防御性终止：
    遇到正在求值的回边时，把该回边按一个终点候选合并，保证不会无限递归。

    计数与最短选择都不依赖 ``nodes``/``refs`` 的遍历顺序：
    路线数是求和（与顺序无关），并列最短用 :func:`path_sort_key` 取最小。
    """
    cache: dict[tuple[str, str], TraceSummary] = {}
    active: set[tuple[str, str]] = set()

    # 每个原件的累加器：hops / route_count / 最优最短路径
    def empty_acc() -> dict[str, dict]:
        return {}

    def merge_candidate(
        acc: dict[str, dict],
        original: str,
        hops: int,
        count: int,
        path: tuple[str, ...],
        *,
        missing: bool = False,
    ) -> None:
        current = acc.get(original)
        if current is None:
            acc[original] = {
                "hops": hops,
                "count": count,
                "path": path,
                "missing": missing,
                "rank": route_rank(hops, path),
            }
            return
        current["count"] += count
        # 并列最短：按 route_rank 取确定的最小路线（与遍历顺序无关）
        candidate_rank = route_rank(hops, path)
        if candidate_rank < current["rank"]:
            current["hops"] = hops
            current["path"] = path
            current["rank"] = candidate_rank
            current["missing"] = current["missing"] or missing

    def summarize(key: tuple[str, str]) -> TraceSummary:
        cached = cache.get(key)
        if cached is not None:
            return cached
        node = nodes[key]

        # 引用列为空 → 本行即原件，原件号就是本依据号；唯一零边路线
        if not node.refs:
            route = RouteInfo(
                original=node.basis_no,
                hops=0,
                route_count=1,
                shortest_path=(node.basis_no,),
            )
            summary = TraceSummary(
                key=key,
                originals=(node.basis_no,),
                routes=(route,),
                total_routes=1,
                omitted_routes=0,
            )
            cache[key] = summary
            return summary

        acc = empty_acc()
        active.add(key)
        try:
            for ref in node.refs:
                target = (node.photo_no, ref)
                if target not in nodes:
                    # 防御：引用目标缺失（正常导入已整批退回，不会入库）。
                    # 把缺失的引用号作为终点，贡献一条路线。
                    merge_candidate(
                        acc,
                        ref,
                        hops=1,
                        count=1,
                        path=(node.basis_no, ref),
                        missing=True,
                    )
                    continue
                if target in active:
                    # 防御循环：回边不再递归，按目标号作为终点候选终止。
                    merge_candidate(
                        acc,
                        ref,
                        hops=1,
                        count=1,
                        path=(node.basis_no, ref),
                        missing=False,
                    )
                    continue
                sub = summarize(target)
                for sub_route in sub.routes:
                    merge_candidate(
                        acc,
                        sub_route.original,
                        hops=sub_route.hops + 1,
                        count=sub_route.route_count,
                        path=(node.basis_no,) + sub_route.shortest_path,
                        missing=sub_route.missing_target,
                    )
        finally:
            active.discard(key)

        routes = tuple(
            RouteInfo(
                original=original,
                hops=data["hops"],
                route_count=data["count"],
                shortest_path=data["path"],
                missing_target=data["missing"],
            )
            for original, data in sorted(acc.items(), key=lambda kv: natural_key(kv[0]))
        )
        totals = sum(route.route_count for route in routes)
        summary = TraceSummary(
            key=key,
            originals=tuple(route.original for route in routes),
            routes=routes,
            total_routes=totals,
            omitted_routes=max(0, totals - len(routes)),
        )
        cache[key] = summary
        return summary

    # 按确定顺序驱动一次，确保所有节点都有摘要（递归内部也会按需填充）
    for key in sorted(nodes, key=lambda k: (natural_key(k[0]), natural_key(k[1]))):
        summarize(key)
    return cache


# 语义化别名，便于调用方按“路线摘要”命名使用
trace_summaries = trace_route_summaries


def trace_originals(
    nodes: dict[tuple[str, str], Node],
) -> tuple[
    dict[tuple[str, str], tuple[str, ...]],
    dict[tuple[str, str], list[str]],
]:
    """兼容旧接口：返回每个节点的完整原件号集合与**压缩后**的可读路线行。

    第二返回值不再是“逐条展开的全部路线”，而是每个原件一条最短路线摘要
    （含省去条数说明），顺序按原件自然序，渲染结果对 CSV 行序稳定。
    """
    summaries = trace_route_summaries(nodes)
    originals: dict[tuple[str, str], tuple[str, ...]] = {}
    chains: dict[tuple[str, str], list[str]] = {}
    for key, summary in summaries.items():
        originals[key] = summary.originals
        chains[key] = summary.route_lines()
    return originals, chains
