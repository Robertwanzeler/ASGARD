"""Three decoupled black-box heuristic xApps emitting E2ControlMessage proposals.

xApps:
  1. XAppSlicer       -> PRBAllocation (%), DLSymbols (bp)
  2. XAppEnergySaver  -> TxPower (25..100%), CellSleep (0|1)
  3. XAppSLAGuard     -> TxPower (100%), PRBPriority (bp), CellSleep (0)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from asgard_cmf import E2ControlMessage


@dataclass(frozen=True)
class CellTelemetry:
    cell_id: str
    t_sim_ms: int
    cam_thr_mbps: float
    cam_p95_ms: float
    prb_util: float
    tx_power_pct: int
    cell_sleep: int
    dl_symbols_bp: int
    prb_alloc_pct: int
    prb_priority_bp: int
    sensor_delivery_ratio: float
    window_energy_j: float = 0.0


class XAppSlicer:
    """Adjusts PRBAllocation and DLSymbols proportionally to SLA deficit / headroom."""

    source = "xApp-Slicer"

    def __init__(
        self,
        *,
        thr_sla_mbps: float = 25.0,
        p95_sla_ms: float = 100.0,
        control_timespan_ms: int = 5000,
    ) -> None:
        self.thr_sla_mbps = float(thr_sla_mbps)
        self.p95_sla_ms = float(p95_sla_ms)
        self.control_timespan_ms = int(control_timespan_ms)

    def step(self, cells: Dict[str, CellTelemetry]) -> List[E2ControlMessage]:
        proposals: List[E2ControlMessage] = []
        for cid in sorted(cells):
            c = cells[cid]
            thr_def = max(0.0, (self.thr_sla_mbps - c.cam_thr_mbps) / self.thr_sla_mbps)
            lat_def = max(0.0, (c.cam_p95_ms - self.p95_sla_ms) / self.p95_sla_ms)
            deficit = thr_def + lat_def

            if deficit > 0.0:
                step_prb = max(10, int(round(30.0 * min(1.0, deficit))))
                step_sym = max(1000, int(round(3000.0 * min(1.0, deficit))))
                new_prb = min(90, max(c.prb_alloc_pct + step_prb, 70))
                new_sym = min(10000, max(c.dl_symbols_bp + step_sym, 8500))
            elif c.cam_thr_mbps < 27.8 or c.cam_p95_ms > 24.0:
                # Tight headroom -> proactively reserve slightly more symbols/PRBs
                new_prb = min(85, c.prb_alloc_pct + 10)
                new_sym = min(10000, c.dl_symbols_bp + 1000)
            elif c.cam_thr_mbps >= 28.5 and c.cam_p95_ms <= 20.0 and c.prb_util < 0.21:
                # Comfortable SLA under low load -> trim discretionary resources
                new_prb = max(30, c.prb_alloc_pct - 10)
                new_sym = max(4500, c.dl_symbols_bp - 1000)
            else:
                new_prb = c.prb_alloc_pct
                new_sym = c.dl_symbols_bp

            if new_prb != c.prb_alloc_pct:
                proposals.append(
                    E2ControlMessage(
                        source=self.source,
                        command="Modify",
                        targetParameter="PRBAllocation",
                        targetValue=int(new_prb),
                        targetCell=c.cell_id,
                        t_sim_ms=c.t_sim_ms,
                        controlTimespan=self.control_timespan_ms,
                        status="proposed",
                    )
                )
            if new_sym != c.dl_symbols_bp:
                proposals.append(
                    E2ControlMessage(
                        source=self.source,
                        command="Modify",
                        targetParameter="DLSymbols",
                        targetValue=int(new_sym),
                        targetCell=c.cell_id,
                        t_sim_ms=c.t_sim_ms,
                        controlTimespan=self.control_timespan_ms,
                        status="proposed",
                    )
                )
        return proposals


class XAppEnergySaver:
    """Reduces TxPower by 10% (or activates CellSleep) after K low-PRB windows."""

    source = "xApp-EnergySaver"

    def __init__(
        self,
        *,
        theta_low: float = 0.21,
        theta_high: float = 0.23,
        theta_sleep: float = 0.17,
        k_windows: int = 2,
        max_sleep_windows: int = 2,
        control_timespan_ms: int = 5000,
    ) -> None:
        self.theta_low = float(theta_low)
        self.theta_high = float(theta_high)
        self.theta_sleep = float(theta_sleep)
        self.k_windows = max(1, int(k_windows))
        self.max_sleep_windows = max(1, int(max_sleep_windows))
        self.control_timespan_ms = int(control_timespan_ms)
        self._low_streak: Dict[str, int] = {}
        self._sleep_streak: Dict[str, int] = {}

    def step(self, cells: Dict[str, CellTelemetry]) -> List[E2ControlMessage]:
        proposals: List[E2ControlMessage] = []
        for cid in sorted(cells):
            c = cells[cid]
            if c.cell_sleep == 1:
                sleep_streak = self._sleep_streak.get(cid, 0) + 1
                self._sleep_streak[cid] = sleep_streak
                if c.prb_util > self.theta_high or sleep_streak > self.max_sleep_windows:
                    self._low_streak[cid] = 0
                    self._sleep_streak[cid] = 0
                    proposals.append(
                        E2ControlMessage(
                            source=self.source,
                            command="Modify",
                            targetParameter="CellSleep",
                            targetValue=0,
                            targetCell=c.cell_id,
                            t_sim_ms=c.t_sim_ms,
                            controlTimespan=self.control_timespan_ms,
                            status="proposed",
                        )
                    )
                    proposals.append(
                        E2ControlMessage(
                            source=self.source,
                            command="Modify",
                            targetParameter="TxPower",
                            targetValue=60,
                            targetCell=c.cell_id,
                            t_sim_ms=c.t_sim_ms,
                            controlTimespan=self.control_timespan_ms,
                            status="proposed",
                        )
                    )
                else:
                    proposals.append(
                        E2ControlMessage(
                            source=self.source,
                            command="Modify",
                            targetParameter="CellSleep",
                            targetValue=1,
                            targetCell=c.cell_id,
                            t_sim_ms=c.t_sim_ms,
                            controlTimespan=self.control_timespan_ms,
                            status="proposed",
                        )
                    )
                continue

            self._sleep_streak[cid] = 0

            if c.prb_util > self.theta_high:
                self._low_streak[cid] = 0
                if c.tx_power_pct < 100:
                    new_pwr = min(100, c.tx_power_pct + 10)
                    proposals.append(
                        E2ControlMessage(
                            source=self.source,
                            command="Modify",
                            targetParameter="TxPower",
                            targetValue=int(new_pwr),
                            targetCell=c.cell_id,
                            t_sim_ms=c.t_sim_ms,
                            controlTimespan=self.control_timespan_ms,
                            status="proposed",
                        )
                    )
                continue

            if c.prb_util < self.theta_low:
                streak = self._low_streak.get(cid, 0) + 1
                self._low_streak[cid] = streak
                if streak >= self.k_windows:
                    if c.tx_power_pct > 25:
                        new_pwr = max(25, c.tx_power_pct - 10)
                        # Quantize to 5% steps supported by ns-3 PHY
                        new_pwr = 5 * round(new_pwr / 5)
                        proposals.append(
                            E2ControlMessage(
                                source=self.source,
                                command="Modify",
                                targetParameter="TxPower",
                                targetValue=int(new_pwr),
                                targetCell=c.cell_id,
                                t_sim_ms=c.t_sim_ms,
                                controlTimespan=self.control_timespan_ms,
                                status="proposed",
                            )
                        )
                    elif c.prb_util < self.theta_sleep:
                        self._sleep_streak[cid] = 1
                        proposals.append(
                            E2ControlMessage(
                                source=self.source,
                                command="Modify",
                                targetParameter="CellSleep",
                                targetValue=1,
                                targetCell=c.cell_id,
                                t_sim_ms=c.t_sim_ms,
                                controlTimespan=self.control_timespan_ms,
                                status="proposed",
                            )
                        )
            else:
                self._low_streak[cid] = 0
        return proposals


class XAppSLAGuard:
    """Raises TxPower and camera PRBPriority whenever camera SLA is violated."""

    source = "xApp-SLAGuard"

    def __init__(
        self,
        *,
        thr_sla_mbps: float = 25.0,
        p95_sla_ms: float = 100.0,
        control_timespan_ms: int = 5000,
    ) -> None:
        self.thr_sla_mbps = float(thr_sla_mbps)
        self.p95_sla_ms = float(p95_sla_ms)
        self.control_timespan_ms = int(control_timespan_ms)

    def step(self, cells: Dict[str, CellTelemetry]) -> List[E2ControlMessage]:
        proposals: List[E2ControlMessage] = []
        for cid in sorted(cells):
            c = cells[cid]
            violated = (c.cam_thr_mbps < self.thr_sla_mbps) or (c.cam_p95_ms > self.p95_sla_ms) or (c.cell_sleep == 1)
            if not violated:
                continue
            if c.cell_sleep == 1:
                proposals.append(
                    E2ControlMessage(
                        source=self.source,
                        command="Modify",
                        targetParameter="CellSleep",
                        targetValue=0,
                        targetCell=c.cell_id,
                        t_sim_ms=c.t_sim_ms,
                        controlTimespan=self.control_timespan_ms,
                        status="proposed",
                    )
                )
            if c.tx_power_pct < 100:
                proposals.append(
                    E2ControlMessage(
                        source=self.source,
                        command="Modify",
                        targetParameter="TxPower",
                        targetValue=100,
                        targetCell=c.cell_id,
                        t_sim_ms=c.t_sim_ms,
                        controlTimespan=self.control_timespan_ms,
                        status="proposed",
                    )
                )
            if c.prb_priority_bp < 9000:
                proposals.append(
                    E2ControlMessage(
                        source=self.source,
                        command="Modify",
                        targetParameter="PRBPriority",
                        targetValue=9000,
                        targetCell=c.cell_id,
                        t_sim_ms=c.t_sim_ms,
                        controlTimespan=self.control_timespan_ms,
                        status="proposed",
                    )
                )
        return proposals
