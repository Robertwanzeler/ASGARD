"""ARMD (Adaptive RAN Metric Discovery) with GraphSAGE & statistical baselines.

Graph schema (9 nodes, 20 candidate directed parameter -> KPI edges):
  - Parameters (0..4): TxPower, CellSleep, PRBAllocation, DLSymbols, PRBPriority
  - KPIs (5..8): CameraThroughput, CameraP95Latency, PRBUtilization, Energy
Evaluated strictly on simulated time (`t_sim_ms`) over a 60 s sliding window
updated every 10 s (`window_size=60`, `step_period_ms=10000`).
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from scipy.stats import f as f_dist

from asgard_cmf import ControlLedger

ROOT = Path(__file__).resolve().parents[1]
TRUTH_FILE = ROOT / "config" / "asgard_truth_interactions.json"
MANUAL_INCOMPLETE_FILE = ROOT / "config" / "cmf_parameter_groups_incomplete.json"
MANUAL_COMPLETE_FILE = ROOT / "config" / "cmf_parameter_groups_complete.json"

PARAM_NODES = [
    "TxPower",
    "CellSleep",
    "PRBAllocation",
    "DLSymbols",
    "PRBPriority",
]
KPI_NODES = [
    "CameraThroughput",
    "CameraP95Latency",
    "PRBUtilization",
    "Energy",
]
NODE_NAMES = PARAM_NODES + KPI_NODES
N_PARAMS = len(PARAM_NODES)
N_KPIS = len(KPI_NODES)
N_NODES = len(NODE_NAMES)
N_EDGES = N_PARAMS * N_KPIS  # 20

EDGE_LIST: List[Tuple[int, int]] = [
    (p_idx, N_PARAMS + k_idx) for p_idx in range(N_PARAMS) for k_idx in range(N_KPIS)
]
PARAM_PAIRS: List[Tuple[str, str]] = list(itertools.combinations(PARAM_NODES, 2))


def sanitize_window(window: np.ndarray) -> np.ndarray:
    """Clean sentinel latency values (e.g. 9999 ms on idle windows) safely."""
    w = np.asarray(window, dtype=np.float32).copy()
    p95_idx = NODE_NAMES.index("CameraP95Latency")
    w[:, p95_idx] = np.clip(w[:, p95_idx], 0.0, 2000.0)
    return w


def _safe_pearson(x: np.ndarray, y: np.ndarray) -> float:
    x = x - np.mean(x)
    y = y - np.mean(y)
    denom = float(np.sqrt(np.sum(x * x) * np.sum(y * y)))
    if denom < 1e-9:
        return 0.0
    return float(np.clip(np.sum(x * y) / denom, -1.0, 1.0))


def _granger_lag1_f_and_p(param: np.ndarray, kpi: np.ndarray) -> Tuple[float, float]:
    """Lag-1 OLS F-test: H0 kpi[t] ~ 1 + kpi[t-1] vs H1 kpi[t] ~ 1 + kpi[t-1] + param[t-1]."""
    if len(kpi) < 8 or np.std(param[:-1]) < 1e-7 or np.std(kpi[1:]) < 1e-7:
        return 0.0, 1.0
    y = kpi[1:].astype(np.float64)
    y_lag = kpi[:-1].astype(np.float64)
    x_lag = param[:-1].astype(np.float64)
    ones = np.ones_like(y)

    X_res = np.column_stack([ones, y_lag])
    X_unres = np.column_stack([ones, y_lag, x_lag])

    beta_r, _, _, _ = np.linalg.lstsq(X_res, y, rcond=None)
    beta_u, _, _, _ = np.linalg.lstsq(X_unres, y, rcond=None)
    rss_r = float(np.sum((y - X_res @ beta_r) ** 2))
    rss_u = float(np.sum((y - X_unres @ beta_u) ** 2))

    df_num = 1
    df_den = len(y) - 3
    if df_den <= 1 or rss_u < 1e-12:
        return 0.0, 1.0
    f_stat = max(0.0, ((rss_r - rss_u) / df_num) / (rss_u / df_den))
    p_val = float(f_dist.sf(f_stat, df_num, df_den))
    if not np.isfinite(p_val):
        return 0.0, 1.0
    return float(f_stat), p_val


def compute_node_normalization(series_arr: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Compute per-node mean and std strictly from training windows."""
    w = sanitize_window(series_arr.reshape(-1, N_NODES))
    mean = np.mean(w, axis=0).astype(np.float32)
    std = np.maximum(np.std(w, axis=0), 1e-4).astype(np.float32)
    return mean, std


def extract_window_graph_features(
    window: np.ndarray,
    *,
    node_mean: Optional[np.ndarray] = None,
    node_std: Optional[np.ndarray] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Build (9, 16) node features and (20, 4) candidate edge features from a (W, 9) window."""
    w_raw = sanitize_window(window)
    if node_mean is not None and node_std is not None:
        w_norm = (w_raw - node_mean[None, :]) / np.maximum(node_std[None, :], 1e-4)
    else:
        mu = np.mean(w_raw, axis=0, keepdims=True)
        sd = np.maximum(np.std(w_raw, axis=0, keepdims=True), 1e-4)
        w_norm = (w_raw - mu) / sd

    node_feats = np.zeros((N_NODES, 16), dtype=np.float32)
    for n in range(N_NODES):
        col = w_norm[:, n]
        node_feats[n, n] = 1.0
        mean_v = float(np.mean(col))
        std_v = float(np.std(col))
        delta_v = float(col[-1] - col[0])
        min_v = float(np.min(col))
        max_v = float(np.max(col))
        chg_v = float(np.mean(np.abs(np.diff(col)))) if len(col) > 1 else 0.0
        ac1 = _safe_pearson(col[:-1], col[1:]) if len(col) > 3 else 0.0
        node_feats[n, 9:] = np.clip(
            [mean_v, std_v, delta_v, min_v, max_v, chg_v, ac1],
            -10.0,
            10.0,
        )

    edge_feats = np.zeros((N_EDGES, 4), dtype=np.float32)
    for e_idx, (p_idx, k_node_idx) in enumerate(EDGE_LIST):
        p = w_raw[:, p_idx]
        k = w_raw[:, k_node_idx]
        r0 = _safe_pearson(p, k)
        r1 = _safe_pearson(p[:-1], k[1:]) if len(p) > 2 else r0

        # Intervention response: standardized KPI shift between high and low parameter quartiles
        k_std = max(float(np.std(k)), 1e-4)
        if np.std(p) > 1e-6:
            q_hi = float(np.quantile(p, 0.75))
            q_lo = float(np.quantile(p, 0.25))
            hi_mask = p >= q_hi
            lo_mask = p <= q_lo
            if np.any(hi_mask) and np.any(lo_mask) and not np.array_equal(hi_mask, lo_mask):
                resp = float((np.mean(k[hi_mask]) - np.mean(k[lo_mask])) / k_std)
            else:
                resp = float(r0)
        else:
            resp = 0.0

        f_stat, _ = _granger_lag1_f_and_p(p, k)
        edge_feats[e_idx] = np.array(
            [
                r0,
                r1,
                float(np.clip(resp, -5.0, 5.0) / 5.0),
                float(np.clip(np.log1p(f_stat) / 5.0, 0.0, 2.0)),
            ],
            dtype=np.float32,
        )

    return node_feats, edge_feats


def pearson_edge_scores(window: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    w = sanitize_window(window)
    scores = np.zeros(N_EDGES, dtype=np.float32)
    signs = np.zeros(N_EDGES, dtype=np.float32)
    for e_idx, (p_idx, k_node_idx) in enumerate(EDGE_LIST):
        r0 = _safe_pearson(w[:, p_idx], w[:, k_node_idx])
        r1 = _safe_pearson(w[:-1, p_idx], w[1:, k_node_idx]) if len(w) > 2 else r0
        best = r0 if abs(r0) >= abs(r1) else r1
        scores[e_idx] = abs(best)
        signs[e_idx] = 1.0 if best > 0 else (-1.0 if best < 0 else 0.0)
    return scores, signs


def granger_edge_scores(window: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    w = sanitize_window(window)
    scores = np.zeros(N_EDGES, dtype=np.float32)
    signs = np.zeros(N_EDGES, dtype=np.float32)
    for e_idx, (p_idx, k_node_idx) in enumerate(EDGE_LIST):
        f_stat, p_val = _granger_lag1_f_and_p(w[:, p_idx], w[:, k_node_idx])
        r0 = _safe_pearson(w[:, p_idx], w[:, k_node_idx])
        scores[e_idx] = float(np.clip(1.0 - p_val, 0.0, 1.0)) if f_stat > 0.0 else 0.0
        signs[e_idx] = 1.0 if r0 > 0 else (-1.0 if r0 < 0 else 0.0)
    return scores, signs


def random_edge_scores(seed: int) -> Tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(int(seed))
    scores = rng.uniform(0.0, 1.0, size=N_EDGES).astype(np.float32)
    signs = rng.choice([-1.0, 1.0], size=N_EDGES).astype(np.float32)
    return scores, signs


def load_truth_edge_targets(truth_path: Path = TRUTH_FILE) -> Tuple[np.ndarray, np.ndarray]:
    raw = json.loads(truth_path.read_text(encoding="utf-8"))["kpis"]
    exists = np.zeros(N_EDGES, dtype=np.float32)
    signs = np.zeros(N_EDGES, dtype=np.float32)
    for e_idx, (p_idx, k_node_idx) in enumerate(EDGE_LIST):
        p_name = PARAM_NODES[p_idx]
        k_name = NODE_NAMES[k_node_idx]
        p_map = raw.get(k_name, {}).get("parameters", {})
        if p_name in p_map:
            exists[e_idx] = 1.0
            signs[e_idx] = float(p_map[p_name])
    return exists, signs


def manual_parameter_pairs(mode: str) -> Dict[Tuple[str, str], float]:
    path = MANUAL_COMPLETE_FILE if mode == "complete" else MANUAL_INCOMPLETE_FILE
    groups = json.loads(path.read_text(encoding="utf-8"))
    pair_scores: Dict[Tuple[str, str], float] = {pair: 0.0 for pair in PARAM_PAIRS}
    for group in groups:
        names = [
            p["parameterName"]
            for p in group.get("parameters", [])
            if p.get("parameterName") in PARAM_NODES
        ]
        for a, b in itertools.combinations(sorted(set(names)), 2):
            key = (a, b) if PARAM_NODES.index(a) < PARAM_NODES.index(b) else (b, a)
            if key in pair_scores:
                pair_scores[key] = 1.0
    return pair_scores


def truth_conflict_pairs(truth_path: Path = TRUTH_FILE) -> Dict[Tuple[str, str], int]:
    """Pairs {p_i, p_j} that jointly steer >=1 KPI (direct/opposing or indirect)."""
    exists, signs = load_truth_edge_targets(truth_path)
    mat = exists.reshape(N_PARAMS, N_KPIS)
    s_mat = signs.reshape(N_PARAMS, N_KPIS)
    pairs: Dict[Tuple[str, str], int] = {}
    for p_i, p_j in PARAM_PAIRS:
        i = PARAM_NODES.index(p_i)
        j = PARAM_NODES.index(p_j)
        shared = False
        for k in range(N_KPIS):
            if mat[i, k] > 0.5 and mat[j, k] > 0.5 and s_mat[i, k] != 0 and s_mat[j, k] != 0:
                shared = True
                break
        pairs[(p_i, p_j)] = 1 if shared else 0
    return pairs


def pairs_from_edge_scores(
    scores: np.ndarray,
    signs: np.ndarray,
    *,
    tau: float,
    require_active_variance: Optional[np.ndarray] = None,
) -> Dict[Tuple[str, str], float]:
    s_mat = scores.reshape(N_PARAMS, N_KPIS)
    pair_score: Dict[Tuple[str, str], float] = {}
    for p_i, p_j in PARAM_PAIRS:
        i = PARAM_NODES.index(p_i)
        j = PARAM_NODES.index(p_j)
        best = 0.0
        for k in range(N_KPIS):
            if require_active_variance is not None and (
                not require_active_variance[i] or not require_active_variance[j]
            ):
                continue
            sc = float(min(s_mat[i, k], s_mat[j, k]))
            if sc > best:
                best = sc
        pair_score[(p_i, p_j)] = best
    return pair_score


class MeanSAGEConv(nn.Module):
    """Mean-aggregation GraphSAGE layer over fixed 9-node bipartite RAN graph."""

    def __init__(self, in_dim: int, out_dim: int) -> None:
        super().__init__()
        self.lin_self = nn.Linear(in_dim, out_dim)
        self.lin_neigh = nn.Linear(in_dim, out_dim)
        self.norm = nn.LayerNorm(out_dim)

    def forward(self, x: torch.Tensor, adj: torch.Tensor) -> torch.Tensor:
        # x: (B, N, in_dim), adj: (B, N, N) row-normalized
        neigh = torch.bmm(adj, x)
        out = self.lin_self(x) + self.lin_neigh(neigh)
        return F.silu(self.norm(out))


class ARMDGraphSAGE(nn.Module):
    """2-layer GraphSAGE + pairwise edge MLP for dynamic parameter-KPI discovery."""

    def __init__(self, node_in_dim: int = 16, hidden_dim: int = 32, edge_in_dim: int = 4) -> None:
        super().__init__()
        self.sage1 = MeanSAGEConv(node_in_dim, hidden_dim)
        self.sage2 = MeanSAGEConv(hidden_dim, hidden_dim)
        self.edge_mlp = nn.Sequential(
            nn.Linear(2 * hidden_dim + edge_in_dim, 64),
            nn.LayerNorm(64),
            nn.SiLU(),
            nn.Linear(64, 32),
            nn.SiLU(),
            nn.Linear(32, 2),  # [edge_logit, direction_raw]
        )
        p_idx = torch.tensor([p for p, _ in EDGE_LIST], dtype=torch.long)
        k_idx = torch.tensor([k for _, k in EDGE_LIST], dtype=torch.long)
        self.register_buffer("p_idx", p_idx)
        self.register_buffer("k_idx", k_idx)

    @staticmethod
    def build_bipartite_adj(edge_feats: torch.Tensor) -> torch.Tensor:
        # edge_feats: (B, 20, 4); use |r0| + |r1| + log_f strength with floor 0.1
        bsz = edge_feats.shape[0]
        device = edge_feats.device
        adj = torch.zeros((bsz, N_NODES, N_NODES), dtype=edge_feats.dtype, device=device)
        strength = (
            0.1
            + torch.abs(edge_feats[:, :, 0])
            + torch.abs(edge_feats[:, :, 1])
            + edge_feats[:, :, 3]
        )
        for e_idx, (p, k) in enumerate(EDGE_LIST):
            w = strength[:, e_idx]
            adj[:, p, k] = w
            adj[:, k, p] = w
        row_sum = adj.sum(dim=-1, keepdim=True).clamp(min=1e-6)
        return adj / row_sum

    def forward(
        self,
        node_feats: torch.Tensor,
        edge_feats: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        adj = self.build_bipartite_adj(edge_feats)
        h = self.sage1(node_feats, adj)
        h = self.sage2(h, adj)
        h_p = h[:, self.p_idx, :]
        h_k = h[:, self.k_idx, :]
        pair = torch.cat([h_p, h_k, edge_feats], dim=-1)
        logits = self.edge_mlp(pair)
        return logits[:, :, 0], torch.tanh(logits[:, :, 1])


class ARMDDetector:
    """Runtime ARMD controller evaluated strictly on `t_sim_ms` (60s window / 10s step)."""

    def __init__(
        self,
        *,
        model: ARMDGraphSAGE,
        node_mean: np.ndarray,
        node_std: np.ndarray,
        tau: float = 0.55,
        window_size: int = 60,
        update_period_ms: int = 10000,
    ) -> None:
        self.model = model.to("cpu").eval()
        self.node_mean = np.asarray(node_mean, dtype=np.float32)
        self.node_std = np.asarray(node_std, dtype=np.float32)
        self.tau = float(tau)
        self.window_size = int(window_size)
        self.update_period_ms = int(update_period_ms)

        self._buffers: Dict[str, List[np.ndarray]] = {}
        self._last_update_ms: Dict[str, int] = {}
        self.latest_probs: Dict[str, np.ndarray] = {}
        self.latest_signs: Dict[str, np.ndarray] = {}
        self.discovered_groups: List[str] = []

    @classmethod
    def from_checkpoint(cls, checkpoint_path: Path, *, tau_override: Optional[float] = None) -> "ARMDDetector":
        torch.set_num_threads(1)
        ckpt = torch.load(checkpoint_path, map_location="cpu", weights_only=False)
        model = ARMDGraphSAGE()
        model.load_state_dict(ckpt["model_state_dict"])
        tau = float(tau_override) if tau_override is not None else float(ckpt.get("tau", 0.55))
        return cls(
            model=model,
            node_mean=ckpt["node_mean"],
            node_std=ckpt["node_std"],
            tau=tau,
            window_size=int(ckpt.get("window_size", 60)),
            update_period_ms=int(ckpt.get("update_period_ms", 10000)),
        )

    def push_sample(self, cell_id: str, vec_9: np.ndarray) -> None:
        buf = self._buffers.setdefault(str(cell_id), [])
        buf.append(np.asarray(vec_9, dtype=np.float32))
        if len(buf) > self.window_size:
            del buf[0 : len(buf) - self.window_size]

    def should_update(self, cell_id: str, t_sim_ms: int) -> bool:
        buf = self._buffers.get(str(cell_id), [])
        if len(buf) < self.window_size or t_sim_ms < 60000:
            return False
        last = self._last_update_ms.get(str(cell_id))
        if last is None:
            return True
        return (int(t_sim_ms) - last) >= self.update_period_ms

    def step_cell(
        self,
        *,
        cell_id: str,
        t_sim_ms: int,
        ledger: Optional[ControlLedger] = None,
    ) -> List[Dict[str, Any]]:
        cid = str(cell_id)
        if not self.should_update(cid, t_sim_ms):
            return []

        self._last_update_ms[cid] = int(t_sim_ms)
        window = np.stack(self._buffers[cid][-self.window_size :], axis=0)
        n_feat, e_feat = extract_window_graph_features(
            window,
            node_mean=self.node_mean,
            node_std=self.node_std,
        )
        with torch.no_grad():
            n_t = torch.from_numpy(n_feat).unsqueeze(0)
            e_t = torch.from_numpy(e_feat).unsqueeze(0)
            logits, dirs = self.model(n_t, e_t)
            probs = torch.sigmoid(logits).squeeze(0).numpy()
            signs = dirs.squeeze(0).numpy()

        self.latest_probs[cid] = probs
        self.latest_signs[cid] = signs

        p_mat = probs.reshape(N_PARAMS, N_KPIS)
        s_mat = signs.reshape(N_PARAMS, N_KPIS)
        events: List[Dict[str, Any]] = []

        for k_idx, k_name in enumerate(KPI_NODES):
            active_params: List[Tuple[int, float, float]] = []
            for p_idx, p_name in enumerate(PARAM_NODES):
                prob = float(p_mat[p_idx, k_idx])
                if prob >= self.tau and np.std(window[:, p_idx]) > 1e-6:
                    active_params.append((p_idx, prob, float(s_mat[p_idx, k_idx])))

            if len(active_params) < 2:
                continue

            group_name = f"ARMD_{k_name}"
            if group_name not in self.discovered_groups:
                self.discovered_groups.append(group_name)
            if ledger is not None:
                ledger.add_parameter_group(
                    group_name,
                    [("Cell", PARAM_NODES[p_idx]) for p_idx, _, _ in active_params],
                )
            events.append(
                {
                    "source": "ARMD",
                    "command": "Notify",
                    "conflictType": "indirect",
                    "groupName": group_name,
                    "kpi": k_name,
                    "targetCell": cid,
                    "t_sim_ms": int(t_sim_ms),
                    "tau": self.tau,
                    "discoveredParameters": [
                        {
                            "parameterName": PARAM_NODES[p_idx],
                            "edgeProb": round(prob, 4),
                            "direction": round(sgn, 3),
                        }
                        for p_idx, prob, sgn in active_params
                    ],
                }
            )
        return events


def save_armd_checkpoint(
    path: Path,
    *,
    model: ARMDGraphSAGE,
    node_mean: np.ndarray,
    node_std: np.ndarray,
    tau: float,
    train_seeds: Sequence[int],
    window_size: int = 60,
    update_period_ms: int = 10000,
) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "schema": "asgard.armd_graphsage.v1",
            "model_state_dict": {k: v.cpu() for k, v in model.state_dict().items()},
            "node_mean": np.asarray(node_mean, dtype=np.float32),
            "node_std": np.asarray(node_std, dtype=np.float32),
            "tau": float(tau),
            "train_seeds": [int(s) for s in train_seeds],
            "window_size": int(window_size),
            "update_period_ms": int(update_period_ms),
            "node_names": NODE_NAMES,
        },
        path,
    )
    return path
