"""多层转引追溯摘要的回归测试。

覆盖本次修复的核心契约：
- 几十条依据的分层网状图可直接算出路线摘要，不逐条展开路线（旧实现会
  产生几十万条路线字符串并 OOM/超时）；
- “追溯原件号”始终是完整原件集合，配对规则不变；
- 每个原件只给一条确定的最短路线，并注明路线总数与省去条数；
- 调换 CSV 行序后选出的路线与清单内容完全一致；
- 历史清单的预览/下载严格使用制表时保存的 csv_text。
"""

import io
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from app import create_app
from app.analysis import analyze_rows, build_checklist_csv
from app.csv_format import CHECKLIST_HEADERS, render_checklist
from app.graph import trace_route_summaries, build_nodes


def layered_family(prefix: str, width: int, layers: int) -> list[dict]:
    """生成一个全连接分层家族：每层 width 个节点，层间两两引用，末层为原件。"""
    rows: list[dict] = []
    for layer in range(layers):
        for w in range(width):
            basis = f"{prefix}-L{layer}-N{w:02d}"
            if layer == layers - 1:
                refs: list[str] = []
            else:
                refs = [f"{prefix}-L{layer + 1}-N{w2:02d}" for w2 in range(width)]
            rows.append(
                {
                    "photo_no": "P",
                    "basis_no": basis,
                    "year_start": 1900 + layer,
                    "year_end": 1930 + layer,
                    "refs": refs,
                }
            )
    rows.append(
        {
            "photo_no": "P",
            "basis_no": f"{prefix}-ENTRY",
            "year_start": 1900,
            "year_end": 2000,
            "refs": [f"{prefix}-L0-N{w:02d}" for w in range(width)],
        }
    )
    return rows


def two_family_rows(width: int = 8, layers: int = 6) -> list[dict]:
    return layered_family("FA", width, layers) + layered_family("FB", width, layers)


def rows_to_csv(rows: list[dict]) -> bytes:
    lines = ["照片号,依据号,起始年,结束年,引用依据号"]
    for r in rows:
        refs = ";".join(r["refs"])
        lines.append(
            f"{r['photo_no']},{r['basis_no']},{r['year_start']},"
            f"{r['year_end']},{refs}"
        )
    return ("\n".join(lines) + "\n").encode("utf-8")


class RouteSummaryTests(unittest.TestCase):
    def test_layered_counts_and_shortest_summary(self):
        rows = layered_family("K", width=3, layers=4)  # 13 条依据
        summaries = trace_route_summaries(build_nodes(rows))
        entry = summaries[("P", "K-ENTRY")]
        # 末层 3 个原件全部可达、全部给全
        self.assertEqual(
            entry.originals,
            ("K-L3-N00", "K-L3-N01", "K-L3-N02"),
        )
        # 入口到每个固定原件：首跳 3 选 × 中间两层各 3 选 = 27 条路线
        for route in entry.routes:
            self.assertEqual(route.route_count, 27, route.original)
            self.assertEqual(route.hops, 4)  # ENTRY→L0→L1→L2→L3
            self.assertEqual(route.omitted, 26)
            # 并列最短按自然序稳定选 N00 链，最后一步才落到目标原件
            self.assertEqual(
                route.shortest_path[:-1],
                ("K-ENTRY", "K-L0-N00", "K-L1-N00", "K-L2-N00"),
            )
            self.assertEqual(route.shortest_path[-1], route.original)
            self.assertIn("最短路线", route.line_text())
            self.assertIn("省去 26 条", route.line_text())
        self.assertEqual(entry.total_routes, 3 * 27)
        self.assertEqual(entry.omitted_routes, entry.total_routes - len(entry.routes))

    def test_tie_break_independent_of_row_order(self):
        base = [
            {"photo_no": "P", "basis_no": "A", "year_start": 1900, "year_end": 2000,
             "refs": ["M1", "M2"]},
            {"photo_no": "P", "basis_no": "M1", "year_start": 1900, "year_end": 2000,
             "refs": ["O"]},
            {"photo_no": "P", "basis_no": "M2", "year_start": 1900, "year_end": 2000,
             "refs": ["O"]},
            {"photo_no": "P", "basis_no": "O", "year_start": 1900, "year_end": 2000,
             "refs": []},
        ]
        import random

        shuffled = base[:]
        random.Random(42).shuffle(shuffled)
        self.assertNotEqual([r["basis_no"] for r in base],
                            [r["basis_no"] for r in shuffled])

        a = analyze_rows(base)
        b = analyze_rows(shuffled)
        node_a = next(n for ph in a["photos"] for n in ph["nodes"] if n["basis_no"] == "A")
        node_b = next(n for ph in b["photos"] for n in ph["nodes"] if n["basis_no"] == "A")
        self.assertEqual(node_a["chains"], node_b["chains"])
        chosen = node_a["route_summary"]["routes"][0]["shortest_path"]
        self.assertEqual(chosen, ["A", "M1", "O"])  # 自然序最小的并列最短

        # 整条清单 CSV 也应在行序调换后字节一致
        csv_a, _ = build_checklist_csv(base)
        csv_b, _ = build_checklist_csv(shuffled)
        self.assertEqual(csv_a, csv_b)

    def test_all_originals_kept_in_pair_columns(self):
        rows = [
            {"photo_no": "P", "basis_no": "A", "year_start": 1900, "year_end": 2000,
             "refs": ["M"]},
            {"photo_no": "P", "basis_no": "M", "year_start": 1900, "year_end": 2000,
             "refs": ["O1", "O2"]},
            {"photo_no": "P", "basis_no": "O1", "year_start": 1900, "year_end": 2000, "refs": []},
            {"photo_no": "P", "basis_no": "O2", "year_start": 1900, "year_end": 2000, "refs": []},
            {"photo_no": "P", "basis_no": "B", "year_start": 1900, "year_end": 2000, "refs": ["O3"]},
            {"photo_no": "P", "basis_no": "O3", "year_start": 1900, "year_end": 2000, "refs": []},
        ]
        a = analyze_rows(rows)
        pair = next(p for p in a["pairs"] if p["basis_a"] == "A" and p["basis_b"] == "B")
        # A 的完整原件集合是 O1;O2，不能因为只展示最短路线而只剩一个
        self.assertEqual(pair["originals_a"], "O1;O2")
        self.assertEqual(pair["originals_b"], "O3")
        self.assertIn("O1", pair["chain_a"])
        self.assertIn("O2", pair["chain_a"])
        csv_text, _ = build_checklist_csv(rows)
        row = next(line for line in csv_text.splitlines() if line.startswith("P,需补查原件,A,B,"))
        self.assertIn("O1;O2", row)
        # 列数与既有 CSV 列保持一致（12 列）
        import csv as csv_mod

        parsed = list(csv_mod.reader(io.StringIO(csv_text)))
        self.assertEqual(parsed[0], CHECKLIST_HEADERS)
        self.assertTrue(all(len(r) == len(CHECKLIST_HEADERS) for r in parsed))

    def test_hundred_thousand_routes_summary_is_fast_and_compact(self):
        rows = two_family_rows(width=8, layers=6)  # 98 条依据，入口各 262144 条路线
        started = time.time()
        csv_text, stats = build_checklist_csv(rows)
        elapsed = time.time() - started
        self.assertLess(elapsed, 15.0, f"路线摘要计算超时：{elapsed:.1f}s")
        self.assertEqual(stats["basis_count"], 98)
        self.assertEqual(stats["pair_count"], 2457)
        # 摘要文本是有界的（KB~MB 级），绝不像旧实现那样展开几十万条路线
        self.assertLess(len(csv_text.encode("utf-8")), 8 * 1024 * 1024)
        self.assertIn("省去 32767 条", csv_text)
        self.assertIn("FA-L5-N07", csv_text)
        self.assertIn("FB-L5-N07", csv_text)

        analysis = analyze_rows(rows)
        entry = next(
            n for ph in analysis["photos"] for n in ph["nodes"]
            if n["basis_no"] == "FA-ENTRY"
        )
        self.assertEqual(entry["route_total"], 262144)
        self.assertEqual(entry["routes_omitted"], 262136)
        self.assertEqual(len(entry["originals"]), 8)
        # 页面/API 使用的 chains 每原件只有一条摘要行
        self.assertEqual(len(entry["chains"]), 8)


class HistoricalReportPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "web.db")
        self.app = create_app({"DB_PATH": self.db_path, "TESTING": True})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_and_download_use_saved_csv_text(self):
        sample = Path(__file__).resolve().parent.parent / "samples" / "sample_basis.csv"
        resp = self.client.post(
            "/api/upload",
            data={"file": (io.BytesIO(sample.read_bytes()), "sample_basis.csv")},
            content_type="multipart/form-data",
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        resp = self.client.post("/tabulate", data={})
        self.assertEqual(resp.status_code, 302)
        self.assertIn("/reports/1", resp.headers["Location"])

        # 模拟“制表当时保存的旧清单内容”：直接改写 reports.csv_text，
        # 其中含有快照里不存在的标记依据，验证预览/下载都以保存内容为准。
        legacy_csv = render_checklist(
            [
                {
                    "照片号": "LEGACY-P",
                    "核查状态": "需补查原件",
                    "依据号A": "LEGACY-A",
                    "依据号B": "LEGACY-B",
                    "重合起始年": 1900,
                    "重合结束年": 1910,
                    "重合年份区间": "1900-1910",
                    "追溯原件号A": "LEGACY-OA;LEGACY-OB",
                    "追溯原件号B": "LEGACY-OC",
                    "追溯路径A": "LEGACY-A → LEGACY-OA（旧版保存内容标记）",
                    "追溯路径B": "LEGACY-B → LEGACY-OC",
                    "说明": "历史清单按当时保存内容预览和下载",
                }
            ]
        )
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE reports SET csv_text=?, status='ready' WHERE id=1", (legacy_csv,))
        conn.commit()
        conn.close()

        page = self.client.get("/reports/1")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertIn("LEGACY-A", html)
        self.assertIn("LEGACY-B", html)
        self.assertIn("LEGACY-OA;LEGACY-OB", html)
        self.assertIn("旧版保存内容标记", html)
        # 保存内容里的待补证/对行都按 CSV 列渲染
        self.assertIn("LEGACY-P", html)

        download = self.client.get("/reports/1/download")
        self.assertEqual(download.status_code, 200)
        body = download.data.decode("utf-8-sig")
        self.assertEqual(body, legacy_csv)

    def test_new_report_preview_matches_its_download(self):
        sample = Path(__file__).resolve().parent.parent / "samples" / "sample_basis.csv"
        self.client.post(
            "/api/upload",
            data={"file": (io.BytesIO(sample.read_bytes()), "sample_basis.csv")},
            content_type="multipart/form-data",
        )
        self.client.post("/tabulate", data={})
        page = self.client.get("/reports/1").get_data(as_text=True)
        self.assertIn("YJ-01", page)
        self.assertIn("ZP-001", page)
        download = self.client.get("/reports/1/download").data.decode("utf-8-sig")
        self.assertIn("追溯路径A", download)
        # 预览表格行数应与下载 CSV 数据行一致（11 对 + 3 待补证 = 14 行）
        self.assertEqual(len(download.splitlines()) - 1, 14)


class StressWebSurfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "stress.db")
        self.app = create_app({"DB_PATH": self.db_path, "TESTING": True})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_upload_index_api_export_and_tabulate_on_multi_layer_graph(self):
        payload = rows_to_csv(two_family_rows())
        started = time.time()
        resp = self.client.post(
            "/api/upload",
            data={"file": (io.BytesIO(payload), "multi_layer.csv")},
            content_type="multipart/form-data",
        )
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:2000])
        upload_dt = time.time() - started
        self.assertLess(upload_dt, 20.0)
        state = resp.get_json()["state"]
        self.assertEqual(state["totals"]["basis_count"], 98)
        self.assertEqual(state["totals"]["pair_count"], 2457)
        entry = next(
            n for ph in state["photos"] for n in ph["nodes"]
            if n["basis_no"] == "FA-ENTRY"
        )
        self.assertEqual(entry["route_summary"]["route_total"], 262144)
        self.assertEqual(len(entry["originals"]), 8)
        # 上传 API 响应体保持有界（旧实现此处约 72MB，更大的图直接 OOM）
        self.assertLess(len(resp.data), 16 * 1024 * 1024)

        started = time.time()
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        self.assertLess(time.time() - started, 20.0)
        self.assertLess(len(page.data), 12 * 1024 * 1024)
        self.assertIn("省去 262136 条", html)
        for leaf in ("FA-L5-N00", "FA-L5-N07", "FB-L5-N00", "FB-L5-N07"):
            self.assertIn(leaf, html)

        resp = self.client.get("/api/state")
        self.assertEqual(resp.status_code, 200)
        self.assertLess(len(resp.data), 16 * 1024 * 1024)

        resp = self.client.get("/export.csv")
        self.assertEqual(resp.status_code, 200)
        export_text = resp.data.decode("utf-8-sig")
        self.assertIn("省去 32767 条", export_text)
        self.assertIn("FA-L5-N00;FA-L5-N01", export_text)

        resp = self.client.post("/tabulate", data={"download": "1"})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True)[:1000])
        report_csv = resp.data.decode("utf-8-sig")
        self.assertIn("省去 32767 条", report_csv)
        self.assertIn("FB-L5-N07", report_csv)

        # 制表记录页与详情页均可打开，详情预览来自保存的 CSV
        self.assertEqual(self.client.get("/reports").status_code, 200)
        detail = self.client.get("/reports/1")
        self.assertEqual(detail.status_code, 200)
        self.assertIn("省去 32767 条", detail.get_data(as_text=True))
        downloaded = self.client.get("/reports/1/download").data.decode("utf-8-sig")
        self.assertEqual(downloaded, report_csv)


if __name__ == "__main__":
    unittest.main()
