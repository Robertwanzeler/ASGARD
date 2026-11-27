import json
import sqlite3
import sys
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from sync_greenran_ue_metrics_to_influx import _service_latency_comparison_points


class ServiceLatencyComparisonTests(unittest.TestCase):
    def test_baseline_uses_the_service_maximum_p95(self):
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.row_factory = sqlite3.Row
        conn.executescript(
            """
            CREATE TABLE energy_commands (
                timestamp INTEGER,
                power_percent REAL,
                applied_power_percent REAL
            );
            CREATE TABLE ue_metrics (
                timestamp INTEGER,
                device_type TEXT,
                latency_p95_us REAL,
                pdcp_provenance TEXT,
                tx_pdus INTEGER,
                rx_pdus INTEGER,
                latency_us REAL,
                jitter_us REAL,
                packet_loss_percent REAL,
                backlog_bytes INTEGER,
                throughput_kbps REAL
            );
            CREATE TABLE app3_snapshots (timestamp INTEGER, max_latency_ms REAL);
            INSERT INTO energy_commands VALUES (500, 100, 100), (800, 60, 60);
            INSERT INTO ue_metrics VALUES
                (700, 'camera', 1000, 'pdcp_real', 10, 10, 800, 10, 0, 0, 10),
                (750, 'camera', 5000, 'pdcp_real', 10, 10, 900, 10, 0, 0, 10),
                (950, 'camera', 7000, 'pdcp_real', 10, 10, 1000, 10, 0, 0, 10);
            """
        )

        with mock.patch("sync_greenran_ue_metrics_to_influx.time.time", return_value=1000):
            points = _service_latency_comparison_points(conn)

        camera_point = next(point for point in points if "service=camera" in point)
        self.assertIn("baseline_latency_ms=5.0", camera_point)
        self.assertIn("tasam_latency_ms=7.0", camera_point)

    def test_service_dashboard_compares_max_p95_for_baseline_and_tasam(self):
        dashboard_path = (
            ROOT
            / "ns-O-RAN-flexric/mmwave-LENA-oran/GUI/grafana/dashboards/per_UE_stats.json"
        )
        dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
        panels = {panel["id"]: panel for panel in dashboard["panels"]}

        for panel_id in (21, 22, 23):
            targets = {target["refId"]: target for target in panels[panel_id]["targets"]}
            self.assertIn('max("baseline_latency_ms")', targets["A"]["query"])
            self.assertIn('max("latency_p95_ms")', targets["B"]["query"])
            self.assertIn("P95 máximo", targets["A"]["alias"])
            self.assertIn("P95 máximo", targets["B"]["alias"])


if __name__ == "__main__":
    unittest.main()
