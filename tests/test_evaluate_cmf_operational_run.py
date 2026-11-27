import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts.evaluate_cmf_operational_run import _read_cmf_and_power


class TestEvaluateCmfOperationalRun(unittest.TestCase):
    def test_energy_saving_uses_same_state_durations_and_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            connection = sqlite3.connect(run_dir / "rapp_data_lake.db")
            connection.executescript(
                """
                CREATE TABLE decisions_history (
                    id INTEGER PRIMARY KEY,
                    timestamp REAL,
                    rapp_cmf_result_json TEXT,
                    actuation_confirmed INTEGER,
                    live_power_percent REAL
                );
                CREATE TABLE extended_metrics (timestamp REAL);
                CREATE TABLE energy_commands (
                    id INTEGER PRIMARY KEY,
                    timestamp REAL,
                    timestamp_ns INTEGER,
                    power_percent REAL,
                    applied_power_percent REAL,
                    ru_count INTEGER,
                    mmwave_count INTEGER,
                    command TEXT
                );
                """
            )
            connection.execute(
                "INSERT INTO decisions_history VALUES (?, ?, ?, ?, ?)",
                (1, 11, json.dumps({
                    "classification": "direct",
                    "resolution": "warning_service_guard",
                    "resolution_applied": True,
                }), 0, 50.0),
            )
            connection.execute(
                "INSERT INTO extended_metrics VALUES (?)", (11,)
            )
            connection.execute(
                "INSERT INTO energy_commands VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (1, 1, 1_000_000_000, 50.0, None, 1, 1, "CMF_ACTION"),
            )
            connection.commit()
            connection.close()

            result = _read_cmf_and_power(run_dir)

        energy = result["energy_analysis"]
        self.assertEqual(energy["assessment"], "energy_savings_unconfirmed")
        self.assertGreater(energy["modeled_energy_saved_j"], 0)
        self.assertFalse(energy["application_confirmed"])
        self.assertEqual(result["cmf_classifications"], {"direct": 1})
        self.assertEqual(result["cmf_resolution_applied_decisions"], 1)

    def test_full_power_state_does_not_claim_energy_savings(self):
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp)
            connection = sqlite3.connect(run_dir / "rapp_data_lake.db")
            connection.executescript(
                """
                CREATE TABLE decisions_history (id INTEGER PRIMARY KEY, timestamp REAL);
                CREATE TABLE extended_metrics (timestamp REAL);
                CREATE TABLE energy_commands (
                    id INTEGER PRIMARY KEY, timestamp REAL, timestamp_ns INTEGER,
                    power_percent REAL, applied_power_percent REAL,
                    ru_count INTEGER, mmwave_count INTEGER, command TEXT
                );
                """
            )
            connection.execute("INSERT INTO decisions_history VALUES (1, 11)")
            connection.execute("INSERT INTO extended_metrics VALUES (11)")
            connection.execute(
                "INSERT INTO energy_commands VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (1, 1, 1_000_000_000, 100.0, 100.0, 1, 1, "INITIAL_OBSERVED_STATE"),
            )
            connection.commit()
            connection.close()

            result = _read_cmf_and_power(run_dir)

        energy = result["energy_analysis"]
        self.assertEqual(energy["assessment"], "no_energy_saving")
        self.assertAlmostEqual(energy["modeled_energy_saved_j"], 0.0)
        self.assertFalse(energy["application_confirmed"])


if __name__ == "__main__":
    unittest.main()
