"""CLI 集成、文字位置与状态持久化。"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from workbench.textutil import parse_cn_date, split_sentences

try:
    from ._support import PACKAGE, ROOT, open_bench
except ImportError:  # discover 以顶层模块方式加载
    from _support import PACKAGE, ROOT, open_bench


class TextUtilTests(unittest.TestCase):
    def test_parse_partial_and_full_dates(self):
        ref = parse_cn_date("x", "8月29日公布", "8月29日", default_year=2026)
        self.assertEqual(ref.iso, "2026-08-29")
        full = parse_cn_date("x", "2026年8月31日前毕业", "2026年8月31日", default_year=2026)
        self.assertEqual(full.iso, "2026-08-31")
        month_end = parse_cn_date("x", "我会在8月底拿证", "8月底", default_year=2026)
        self.assertEqual(month_end.iso, "2026-08-31")

    def test_split_sentences_keeps_newlines_and_offsets(self):
        text = "第一句。第二句；\n第三句。"
        sentences = split_sentences(text)
        self.assertEqual([part[2] for part in sentences], ["第一句。", "第二句；", "\n第三句。"])
        for start, end, part in sentences:
            self.assertEqual(text[start:end], part)


class CliIntegrationTests(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run(
            [sys.executable, "-I", "desk.py", str(PACKAGE), *args],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=ROOT,
        )

    def test_desk_view_runs_under_isolated_mode(self):
        payload = json.loads(self._run("desk").stdout)
        self.assertEqual(payload["deadline_iso"], "2026-08-30T18:00")
        slot_ids = [row["slot_id"] for row in payload["seat_ownership"]]
        self.assertEqual(slot_ids, ["S1", "S2", "S3"])

    def test_rules_view_exposes_amended_boundary_and_sources(self):
        payload = json.loads(self._run("rules", "north", "青棠岗位").stdout)
        education = payload["requirements"][0]
        self.assertEqual(education["conditions"][0]["params"]["boundary"], "2026-09-15")
        self.assertTrue(education["source"]["excerpt"])
        self.assertTrue(payload["amendments"])

    def test_receipt_trace_after_refresh_records_why_rescheduled(self):
        payload = json.loads(
            self._run("receipt", "r08", "--refresh-at", "2026-08-29T12:00").stdout
        )
        self.assertIn("甲已预约S1", payload["receipt_text"])
        event_types = [event["event_type"] for event in payload["events"]]
        self.assertEqual(event_types, ["needs_reschedule", "rescheduled"])
        replaced = next(item for item in payload["appointments"] if item["state"] == "replaced")
        self.assertTrue(any(ev["event"] == "needs_reschedule" for ev in replaced["history"]))

    def test_state_persistence_roundtrip(self):
        bench = open_bench()
        bench.refresh_scheduling(at="2026-08-29T12:00")
        with tempfile.TemporaryDirectory() as tmp:
            target = bench.state_dir = Path(tmp)
            written = bench.save_state()
            self.assertEqual(written, target / "workbench_state.json")
            payload = json.loads(written.read_text(encoding="utf-8"))
            self.assertIn("case-r04", payload["assessments"])
            self.assertEqual(payload["scheduling"]["slots"][0]["slot_id"], "S1")
            events = payload["scheduling"]["events"]
            self.assertTrue(any(item["event_type"] == "rescheduled" for item in events))

    def test_resume_restores_promises_and_events_across_processes(self):
        from workbench.workbench import Workbench

        with tempfile.TemporaryDirectory() as tmp:
            first = Workbench.open(PACKAGE, tmp)
            first.refresh_scheduling(at="2026-08-29T12:00")
            first.save_state()

            resumed = Workbench.resume(PACKAGE, tmp)
            trace = resumed.receipt_view("r08")
            event_types = [event["event_type"] for event in trace["events"]]
            self.assertEqual(event_types, ["needs_reschedule", "rescheduled"])
            held = [
                item for item in resumed.scheduling.appointments
                if item.state.value == "held"
            ]
            self.assertEqual([item.slot_id for item in held], ["S3"])
            # 恢复后再复查是幂等的：保留新座位，不会产生第二次改约
            resumed.refresh_scheduling(at="2026-08-29T15:00")
            self.assertEqual(
                [event["event_type"] for event in resumed.events_view()].count("rescheduled"),
                1,
            )
            self.assertIn("appointment_kept", [event["event_type"] for event in resumed.events_view()])


if __name__ == "__main__":
    unittest.main()
