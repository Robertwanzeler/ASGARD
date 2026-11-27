import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from sync_greenran_ue_metrics_to_influx import (  # noqa: E402
    _article_kpi_anchor_epoch,
    _article_kpi_event_points,
    _article_kpi_ping_pong_events,
    _parse_article_kpi_csv,
    _article_kpi_trace_dir,
)


def _write_trace(directory, name, header, rows):
    path = directory / name
    lines = [header] + rows
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


class ParseArticleKpiCsvTests(unittest.TestCase):
    def test_parses_handover_rows_by_header(self):
        directory = Path(self.enterContext(_temp_dir()))
        _write_trace(
            directory, "ArticleKpiHandoverTrace.csv",
            "TimeSeconds,Imsi,SourceCellId,TargetCellId,Rnti",
            ["0.1806,15,14,2,3", "0.4546,11,10,2,4"],
        )
        parsed = _parse_article_kpi_csv(
            directory / "ArticleKpiHandoverTrace.csv"
        )
        self.assertEqual(len(parsed["rows"]), 2)
        self.assertEqual(parsed["skipped"], 0)
        self.assertEqual(parsed["rows"][0], {
            "time_s": 0.1806, "imsi": 15,
            "source_cell_id": 14, "target_cell_id": 2, "rnti": 3,
        })

    def test_malformed_rows_are_skipped_not_fabricated(self):
        directory = Path(self.enterContext(_temp_dir()))
        _write_trace(
            directory, "ArticleKpiRlfTrace.csv",
            "TimeSeconds,Imsi,CellId,LastSinrValue",
            ["1.0,7,3,1.5", "not-a-number", "2.0,8", "", "3.5,9,2,-0.25"],
        )
        parsed = _parse_article_kpi_csv(
            directory / "ArticleKpiRlfTrace.csv"
        )
        self.assertEqual(len(parsed["rows"]), 2)
        self.assertEqual(parsed["skipped"], 2)
        self.assertEqual(parsed["rows"][1]["last_sinr"], -0.25)

    def test_header_only_file_yields_zero_rows(self):
        directory = Path(self.enterContext(_temp_dir()))
        _write_trace(
            directory, "ArticleKpiRrcRejectTrace.csv",
            "TimeSeconds,Imsi,CellId,Rnti", [],
        )
        parsed = _parse_article_kpi_csv(
            directory / "ArticleKpiRrcRejectTrace.csv"
        )
        self.assertEqual(parsed["rows"], [])
        self.assertEqual(parsed["skipped"], 0)

    def test_missing_file_is_reported_not_fabricated(self):
        directory = Path(self.enterContext(_temp_dir()))
        parsed = _parse_article_kpi_csv(directory / "ArticleKpiRlfTrace.csv")
        self.assertEqual(parsed["rows"], [])
        self.assertFalse(parsed["present"])


class PingPongTests(unittest.TestCase):
    def test_detects_abab_sequence_per_imsi(self):
        handovers = [
            {"time_s": 10.0, "imsi": 5, "source_cell_id": 1, "target_cell_id": 2},
            {"time_s": 12.0, "imsi": 5, "source_cell_id": 2, "target_cell_id": 1},
        ]
        events = _article_kpi_ping_pong_events(handovers)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["imsi"], 5)
        self.assertEqual(events[0]["cell_id"], 1)
        self.assertEqual(events[0]["target_cell_id"], 2)
        self.assertEqual(events[0]["window_s"], 2.0)

    def test_no_ping_pong_for_one_way_or_three_cells(self):
        handovers = [
            {"time_s": 1.0, "imsi": 1, "source_cell_id": 1, "target_cell_id": 2},
            {"time_s": 2.0, "imsi": 1, "source_cell_id": 2, "target_cell_id": 3},
            {"time_s": 3.0, "imsi": 2, "source_cell_id": 1, "target_cell_id": 2},
        ]
        self.assertEqual(_article_kpi_ping_pong_events(handovers), [])

    def test_pair_must_be_consecutive_for_same_imsi(self):
        handovers = [
            {"time_s": 1.0, "imsi": 9, "source_cell_id": 1, "target_cell_id": 2},
            {"time_s": 1.5, "imsi": 9, "source_cell_id": 2, "target_cell_id": 3},
            {"time_s": 2.0, "imsi": 9, "source_cell_id": 3, "target_cell_id": 1},
        ]
        # 1->2 ... 3->1 não forma A→B→A consecutivo.
        self.assertEqual(_article_kpi_ping_pong_events(handovers), [])

    def test_sorted_by_time_before_pairing(self):
        handovers = [
            {"time_s": 5.0, "imsi": 3, "source_cell_id": 2, "target_cell_id": 1},
            {"time_s": 4.0, "imsi": 3, "source_cell_id": 1, "target_cell_id": 2},
        ]
        events = _article_kpi_ping_pong_events(handovers)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["window_s"], 1.0)


class EventPointsTests(unittest.TestCase):
    def test_points_use_anchor_plus_time_and_run_id_tag(self):
        directory = Path(self.enterContext(_temp_dir()))
        traces = directory / "ns3_traces"
        traces.mkdir()
        (directory / "wall_clock_status.json").write_text(
            '{"started_at": "2026-11-17T10:00:00-03:00"}', encoding="utf-8"
        )
        _write_trace(
            traces, "ArticleKpiHandoverTrace.csv",
            "TimeSeconds,Imsi,SourceCellId,TargetCellId,Rnti",
            ["2.5,15,14,2,3"],
        )
        built = _article_kpi_event_points(directory, run_id="meu_run")
        self.assertEqual(len(built["points"]), 1)
        line = built["points"][0]
        self.assertTrue(line.startswith(
            "greenran_article_kpi_events,event=handover,run_id=meu_run "
        ))
        expected_ts = int(round(
            (_article_kpi_anchor_epoch(directory) + 2.5) * 1_000_000_000
        ))
        self.assertTrue(line.endswith(f" {expected_ts}"))
        self.assertIn("imsi=15i", line)
        self.assertIn("cell=14i", line)
        self.assertIn("target_cell=2i", line)
        self.assertIn("rnti=3i", line)
        self.assertEqual(
            built["events"],
            {"rlf": 0, "rrc_reject": 0, "handover": 1},
        )
        self.assertEqual(
            built["skipped"],
            {"rlf": 0, "rrc_reject": 0, "handover": 0},
        )

    def test_ping_pong_event_is_derived_in_points(self):
        directory = Path(self.enterContext(_temp_dir()))
        traces = directory / "ns3_traces"
        traces.mkdir()
        (directory / "wall_clock_status.json").write_text(
            '{"started_at": "2026-11-17T10:00:00-03:00"}', encoding="utf-8"
        )
        _write_trace(
            traces, "ArticleKpiHandoverTrace.csv",
            "TimeSeconds,Imsi,SourceCellId,TargetCellId,Rnti",
            ["10.0,5,1,2,7", "12.0,5,2,1,8"],
        )
        built = _article_kpi_event_points(directory, run_id="pp_run")
        self.assertEqual(built["events"]["handover"], 2)
        self.assertEqual(built["events"]["ping_pong"], 1)
        pp_lines = [
            line for line in built["points"] if "event=ping_pong" in line
        ]
        self.assertEqual(len(pp_lines), 1)
        self.assertIn("imsi=5i", pp_lines[0])
        self.assertIn("cell=1i", pp_lines[0])
        self.assertIn("target_cell=2i", pp_lines[0])
        self.assertIn("window_s=2.0", pp_lines[0])

    def test_no_events_when_files_absent(self):
        directory = Path(self.enterContext(_temp_dir()))
        built = _article_kpi_event_points(directory, run_id="x")
        self.assertEqual(built["points"], [])
        self.assertEqual(built["events"], {})
        self.assertIsNone(built["trace_dir"])

    def test_empty_traces_produce_zero_points(self):
        directory = Path(self.enterContext(_temp_dir()))
        traces = directory / "ns3_traces"
        traces.mkdir()
        _write_trace(
            traces, "ArticleKpiRlfTrace.csv",
            "TimeSeconds,Imsi,CellId,LastSinrValue", [])
        _write_trace(
            traces, "ArticleKpiRrcRejectTrace.csv",
            "TimeSeconds,Imsi,CellId,Rnti", [])
        _write_trace(
            traces, "ArticleKpiHandoverTrace.csv",
            "TimeSeconds,Imsi,SourceCellId,TargetCellId,Rnti", [])
        (directory / "wall_clock_status.json").write_text(
            '{"started_at": "2026-11-17T10:00:00-03:00"}', encoding="utf-8"
        )
        built = _article_kpi_event_points(directory, run_id="vazio")
        self.assertEqual(built["points"], [])
        self.assertEqual(
            built["events"],
            {"rlf": 0, "rrc_reject": 0, "handover": 0},
        )

    def test_prefers_ns3_traces_over_ns3_energy(self):
        directory = Path(self.enterContext(_temp_dir()))
        (directory / "ns3_traces").mkdir()
        (directory / "ns3_energy").mkdir()
        self.assertEqual(
            _article_kpi_trace_dir(directory),
            directory / "ns3_traces",
        )

    def test_falls_back_to_ns3_energy_when_traces_dir_absent(self):
        directory = Path(self.enterContext(_temp_dir()))
        (directory / "ns3_energy").mkdir()
        self.assertEqual(
            _article_kpi_trace_dir(directory),
            directory / "ns3_energy",
        )

    def test_anchor_falls_back_to_csv_mtime(self):
        directory = Path(self.enterContext(_temp_dir()))
        traces = directory / "ns3_traces"
        traces.mkdir()
        _write_trace(
            traces, "ArticleKpiHandoverTrace.csv",
            "TimeSeconds,Imsi,SourceCellId,TargetCellId,Rnti", [])
        anchor = _article_kpi_anchor_epoch(directory)
        expected = (traces / "ArticleKpiHandoverTrace.csv").stat().st_mtime
        self.assertAlmostEqual(anchor, expected, delta=0.001)


import contextlib  # noqa: E402
import tempfile  # noqa: E402


@contextlib.contextmanager
def _temp_dir():
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp)


if __name__ == "__main__":
    unittest.main()
