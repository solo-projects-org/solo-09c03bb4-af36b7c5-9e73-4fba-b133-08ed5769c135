"""整册核查分析：逐张照片枚举依据对并生成核查清单。

入选依据对的两个必要条件（同时满足）：
1. 两条依据的年份区间（含首尾）有交集：max(起) <= min(止)；
2. 各自沿引用图追溯到的原件集合互不重叠（交集为空）。

追溯结果分两层使用：
- ``originals`` 是**完整**的可达原件号集合，配对判定与“追溯原件号”列都用它，
  多层转引下也不会截断；
- 路径展示只取“每个原件一条确定的最短路线”，并附路线总数与省去条数
  （见 :mod:`app.graph` 的路线摘要 DP，不逐条展开路线）。

没有任何入选依据对的照片，在清单中输出一行“待补证”标记。
"""

from __future__ import annotations

import json
from typing import Any

from .csv_format import STATUS_PAIR, STATUS_PENDING, render_checklist
from .graph import RouteInfo, build_nodes, natural_key, trace_route_summaries


def _coerce_records(rows: list[dict | Any]) -> list[dict]:
    """兼容 SQLite Row、快照 JSON 字典（refs_json）与已带 refs 的字典。"""
    records: list[dict] = []
    for row in rows:
        if hasattr(row, "keys") and not isinstance(row, dict):
            row = dict(row)
        record = dict(row)
        if "refs" not in record or record["refs"] is None:
            raw = record.get("refs_json") or "[]"
            if isinstance(raw, str):
                try:
                    record["refs"] = json.loads(raw)
                except json.JSONDecodeError:
                    record["refs"] = []
            else:
                record["refs"] = raw
        records.append(record)
    return records


def _route_detail(route: RouteInfo) -> dict[str, Any]:
    """结构化的单原件最短路线摘要（供 /api/state 等 JSON 消费方使用）。"""
    return {
        "original": route.original,
        "hops": route.hops,
        "route_count": route.route_count,
        "omitted": route.omitted,
        "shortest_path": list(route.shortest_path),
    }


def _trace_payload(summary) -> dict[str, Any]:
    """节点级路线摘要的 JSON 安全结构（渲染文本见节点的 ``chains``）。"""
    return {
        "originals": list(summary.originals),
        "route_total": summary.total_routes,
        "shown_routes": len(summary.routes),
        "routes_omitted": summary.omitted_routes,
        "routes": [_route_detail(route) for route in summary.routes],
    }


def analyze_rows(rows: list[dict | Any]) -> dict[str, Any]:
    records = _coerce_records(rows)
    nodes = build_nodes(records)
    summaries = trace_route_summaries(nodes)

    photo_numbers = sorted({key[0] for key in nodes}, key=natural_key)
    pair_records: list[dict] = []
    pending: list[dict] = []
    photo_details: list[dict] = []

    for photo in photo_numbers:
        keys = sorted(
            (key for key in nodes if key[0] == photo),
            key=lambda key: natural_key(key[1]),
        )
        photo_pairs: list[dict] = []

        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                key_a, key_b = keys[i], keys[j]
                node_a = nodes[key_a]
                node_b = nodes[key_b]
                summary_a = summaries[key_a]
                summary_b = summaries[key_b]
                overlap_start = max(node_a.year_start, node_b.year_start)
                overlap_end = min(node_a.year_end, node_b.year_end)
                if overlap_start > overlap_end:
                    continue  # 年份区间无交集（含首尾判定）

                # 年代互证：继续按“完整原件集合”判定互不重叠
                originals_a = set(summary_a.originals)
                originals_b = set(summary_b.originals)
                if originals_a & originals_b:
                    continue  # 追溯到同一原件，不构成独立证据链冲突

                photo_pairs.append(
                    {
                        "photo_no": photo,
                        "basis_a": node_a.basis_no,
                        "basis_b": node_b.basis_no,
                        "year_a": f"{node_a.year_start}-{node_a.year_end}",
                        "year_b": f"{node_b.year_start}-{node_b.year_end}",
                        "overlap_start": overlap_start,
                        "overlap_end": overlap_end,
                        "overlap_range": f"{overlap_start}-{overlap_end}",
                        # 原件号给全：完整可达集合，分号连接，顺序确定
                        "originals_a": ";".join(summary_a.originals),
                        "originals_b": ";".join(summary_b.originals),
                        # 路径只列每原件一条最短路线 + 省去条数
                        "chain_a": " | ".join(summary_a.route_lines()),
                        "chain_b": " | ".join(summary_b.route_lines()),
                    }
                )

        pair_records.extend(photo_pairs)

        node_details = [
            {
                "basis_no": nodes[key].basis_no,
                "year_start": nodes[key].year_start,
                "year_end": nodes[key].year_end,
                "year_range": f"{nodes[key].year_start}-{nodes[key].year_end}",
                "refs": list(nodes[key].refs),
                "is_original": not nodes[key].refs,
                # 完整原件集合（不随最短路线折叠而截断）
                "originals": list(summaries[key].originals),
                # 压缩后的追溯路径：每个原件一条最短路线摘要
                "chains": summaries[key].route_lines(),
                "route_total": summaries[key].total_routes,
                "routes_omitted": summaries[key].omitted_routes,
                "route_summary": _trace_payload(summaries[key]),
            }
            for key in keys
        ]

        if photo_pairs:
            photo_details.append(
                {
                    "photo_no": photo,
                    "basis_count": len(keys),
                    "has_pairs": True,
                    "nodes": node_details,
                    "pairs": photo_pairs,
                }
            )
        else:
            pending.append({"photo_no": photo, "basis_count": len(keys)})
            photo_details.append(
                {
                    "photo_no": photo,
                    "basis_count": len(keys),
                    "has_pairs": False,
                    "nodes": node_details,
                    "pairs": [],
                }
            )

    return {
        "photo_count": len(photo_numbers),
        "basis_count": len(nodes),
        "pair_count": len(pair_records),
        "pending_count": len(pending),
        "pairs": pair_records,
        "pending": pending,
        "photos": photo_details,
    }


def checklist_dicts(analysis: dict[str, Any]) -> list[dict[str, str]]:
    """把分析结果转成与 CHECKLIST_HEADERS 对齐的行记录（长表，逐对一行）。"""
    records: list[dict[str, str]] = []
    for pair in analysis["pairs"]:
        records.append(
            {
                "照片号": pair["photo_no"],
                "核查状态": STATUS_PAIR,
                "依据号A": pair["basis_a"],
                "依据号B": pair["basis_b"],
                "重合起始年": pair["overlap_start"],
                "重合结束年": pair["overlap_end"],
                "重合年份区间": pair["overlap_range"],
                "追溯原件号A": pair["originals_a"],
                "追溯原件号B": pair["originals_b"],
                "追溯路径A": pair["chain_a"],
                "追溯路径B": pair["chain_b"],
                "说明": "年份区间相交且追溯原件互不重叠，需调阅双方原件补查",
            }
        )
    for item in analysis["pending"]:
        records.append(
            {
                "照片号": item["photo_no"],
                "核查状态": STATUS_PENDING,
                "依据号A": "",
                "依据号B": "",
                "重合起始年": "",
                "重合结束年": "",
                "重合年份区间": "",
                "追溯原件号A": "",
                "追溯原件号B": "",
                "追溯路径A": "",
                "追溯路径B": "",
                "说明": f"现有依据 {item['basis_count']} 条，未发现满足条件的依据对，需补充依据或原件线索",
            }
        )
    return records


def build_checklist_csv(rows: list[dict | Any]) -> tuple[str, dict[str, int]]:
    """从依据行直接生成清单 CSV 与统计。"""
    analysis = analyze_rows(rows)
    csv_text = render_checklist(checklist_dicts(analysis))
    stats = {
        "photo_count": analysis["photo_count"],
        "basis_count": analysis["basis_count"],
        "pair_count": analysis["pair_count"],
        "pending_count": analysis["pending_count"],
    }
    return csv_text, stats
