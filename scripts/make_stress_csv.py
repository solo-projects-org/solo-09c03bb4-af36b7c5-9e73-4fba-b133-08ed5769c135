#!/usr/bin/env python3
"""生成“多层转引”压力 CSV，用于验收追溯摘要修复。

一张照片 P 下有 FA/FB 两条互不相交的六层全连接引用家族：
每层 width 个节点，相邻层两两引用，最后一层为空引用（原件），
家族入口引用第 0 层全部节点。默认 width=8、layers=6 时共 98 条依据，
每个入口到每个固定原件有 32768 条路线、跨 8 个原件共 262144 条路线
（旧实现会逐条展开这些路线，可能 OOM/超时；修复后只算摘要）。

用法：
    python3 scripts/make_stress_csv.py /tmp/multi_layer.csv
    python3 scripts/make_stress_csv.py /tmp/multi_layer_shuffled.csv --shuffle-seed 1234
    curl -F "file=@/tmp/multi_layer.csv" http://localhost:8000/api/upload
"""

from __future__ import annotations

import argparse
import random
import sys


def family_lines(prefix: str, width: int, layers: int) -> list[str]:
    lines: list[str] = []
    for layer in range(layers):
        for w in range(width):
            basis = f"{prefix}-L{layer}-N{w:02d}"
            year_start = 1900 + layer
            year_end = year_start + 30
            if layer == layers - 1:
                lines.append(f"P,{basis},{year_start},{year_end},")
            else:
                refs = ";".join(
                    f"{prefix}-L{layer + 1}-N{w2:02d}" for w2 in range(width)
                )
                lines.append(f"P,{basis},{year_start},{year_end},{refs}")
    entry_refs = ";".join(f"{prefix}-L0-N{w:02d}" for w in range(width))
    lines.append(f"P,{prefix}-ENTRY,1900,2000,{entry_refs}")
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", help="输出 CSV 路径")
    parser.add_argument("--width", type=int, default=8, help="每层节点数（默认 8）")
    parser.add_argument("--layers", type=int, default=6, help="层数，含末层原件（默认 6）")
    parser.add_argument(
        "--shuffle-seed",
        type=int,
        default=0,
        help=">0 时用该随机种子调换 CSV 数据行顺序（表头不变），用于行序稳定性核对",
    )
    args = parser.parse_args()

    body = family_lines("FA", args.width, args.layers) + family_lines(
        "FB", args.width, args.layers
    )
    if args.shuffle_seed:
        random.Random(args.shuffle_seed).shuffle(body)

    with open(args.output, "w", encoding="utf-8", newline="") as f:
        f.write("照片号,依据号,起始年,结束年,引用依据号\n")
        f.write("\n".join(body) + "\n")

    entry_per_original = args.width ** (args.layers - 1)  # 入口 → 某个固定末层原件
    entry_total = entry_per_original * args.width  # 入口 → 全部末层原件的路线总数
    print(
        f"已写出 {args.output}：{len(body)} 条依据；"
        f"每个入口到每个原件 {entry_per_original} 条路线、"
        f"每入口合计 {entry_total} 条路线"
        + (f"；行序已按种子 {args.shuffle_seed} 打乱" if args.shuffle_seed else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
