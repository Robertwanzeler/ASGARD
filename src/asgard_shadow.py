"""Shadow Predictor Ensemble (M=5 MLPs) for ASGARD Gate and A4 scoring.

Trains on GPU (CUDA) strictly on `train` transitions, executes deterministic
single-thread CPU batched inference for parallel ns-3 campaigns (S=4..6).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn

TARGET_KEYS = (
    "cam_thr_mbps",
    "cam_p95_ms",
    "sensor_delivery_ratio",
    "window_energy_j",
)


def encode_features_single(
    *,
    tel: Dict[str, float],
    prev_tel: Optional[Dict[str, float]],
    sens_deliv: float,
    action: Dict[str, int],
) -> np.ndarray:
    """Build exact 23-dim cell transition feature vector matching g2_train_dataset."""
    d_thr = float(tel["cam_thr_mbps"]) - float(prev_tel["cam_thr_mbps"]) if prev_tel else 0.0
    d_p95 = float(tel["cam_p95_ms"]) - float(prev_tel["cam_p95_ms"]) if prev_tel else 0.0
    d_prb = float(tel["prb_util"]) - float(prev_tel["prb_util"]) if prev_tel else 0.0

    c_pwr = float(tel["tx_power_pct"])
    c_slp = float(tel["cell_sleep"])
    c_prb = float(tel["prb_alloc_pct"])
    c_sym = float(tel["dl_symbols_bp"])
    c_pri = float(tel["prb_priority_bp"])

    a_pwr = float(action["tx_power_pct"])
    a_slp = float(action["cell_sleep"])
    a_prb = float(action["prb_alloc_pct"])
    a_sym = float(action["dl_symbols_bp"])
    a_pri = float(action["prb_priority_bp"])

    return np.array(
        [
            float(tel["cam_thr_mbps"]),
            float(min(float(tel["cam_p95_ms"]), 2000.0)),
            float(sens_deliv),
            float(tel["prb_util"]),
            float(tel["window_energy_j"]),
            c_pwr,
            c_slp,
            c_prb,
            c_sym,
            c_pri,
            d_thr,
            float(np.clip(d_p95, -2000.0, 2000.0)),
            d_prb,
            a_pwr,
            a_slp,
            a_prb,
            a_sym,
            a_pri,
            a_pwr - c_pwr,
            a_slp - c_slp,
            a_prb - c_prb,
            a_sym - c_sym,
            a_pri - c_pri,
        ],
        dtype=np.float32,
    )


def preprocess_features(X: np.ndarray) -> np.ndarray:
    """Clamp sentinel P95 inputs consistently between train and runtime inference."""
    out = np.asarray(X, dtype=np.float32).copy()
    out[:, 1] = np.clip(out[:, 1], 0.0, 2000.0)
    out[:, 11] = np.clip(out[:, 11], -2000.0, 2000.0)
    return out


def transform_targets(Y: np.ndarray) -> np.ndarray:
    """Map raw (thr, p95, sens, energy) -> log1p(clip(p95)) space for stable MSE."""
    out = np.asarray(Y, dtype=np.float32).copy()
    out[:, 1] = np.log1p(np.clip(out[:, 1], 0.0, 2000.0))
    return out


def inverse_transform_targets(Y_hat: np.ndarray) -> np.ndarray:
    """Invert transformed predictions back to physical units."""
    out = np.asarray(Y_hat, dtype=np.float32).copy()
    out[:, 0] = np.maximum(0.0, out[:, 0])
    out[:, 1] = np.expm1(np.clip(out[:, 1], 0.0, 8.0))
    out[:, 2] = np.clip(out[:, 2], 0.0, 1.0)
    out[:, 3] = np.maximum(0.0, out[:, 3])
    return out


class ShadowMLP(nn.Module):
    def __init__(self, in_dim: int = 23, hidden_dim: int = 64, out_dim: int = 4) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden_dim),
            nn.LayerNorm(hidden_dim),
            nn.SiLU(),
            nn.Linear(hidden_dim, hidden_dim),
            nn.LayerNorm(hidden_dim),
            nn.SiLU(),
            nn.Linear(hidden_dim, out_dim),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


class ShadowEnsemble:
    """Ensemble of M MLPs returning (mean, std) uncertainty estimates on CPU."""

    def __init__(
        self,
        *,
        models: List[ShadowMLP],
        x_mean: np.ndarray,
        x_std: np.ndarray,
        y_mean: np.ndarray,
        y_std: np.ndarray,
        e_ref_j: float = 1100.0,
    ) -> None:
        self.models = [m.to("cpu").eval() for m in models]
        self.x_mean = np.asarray(x_mean, dtype=np.float32)
        self.x_std = np.maximum(np.asarray(x_std, dtype=np.float32), 1e-4)
        self.y_mean = np.asarray(y_mean, dtype=np.float32)
        self.y_std = np.maximum(np.asarray(y_std, dtype=np.float32), 1e-4)
        self.e_ref_j = float(e_ref_j)

    @classmethod
    def from_checkpoint(cls, checkpoint_path: Path) -> "ShadowEnsemble":
        torch.set_num_threads(1)
        ckpt = torch.load(checkpoint_path, map_location="cpu", weights_only=False)
        in_dim = int(ckpt.get("in_dim", 23))
        hidden_dim = int(ckpt.get("hidden_dim", 64))
        out_dim = int(ckpt.get("out_dim", 4))
        models: List[ShadowMLP] = []
        for state in ckpt["member_state_dicts"]:
            m = ShadowMLP(in_dim=in_dim, hidden_dim=hidden_dim, out_dim=out_dim)
            m.load_state_dict(state)
            models.append(m)
        return cls(
            models=models,
            x_mean=ckpt["x_mean"],
            x_std=ckpt["x_std"],
            y_mean=ckpt["y_mean"],
            y_std=ckpt["y_std"],
            e_ref_j=float(ckpt.get("e_ref_j", 1100.0)),
        )

    def predict_batch(self, X: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float]:
        t0 = time.perf_counter()
        X_clean = preprocess_features(X)
        if not np.all(np.isfinite(X_clean)):
            raise ValueError("Non-finite input features supplied to ShadowEnsemble")
        X_norm = (X_clean - self.x_mean[None, :]) / self.x_std[None, :]
        x_t = torch.from_numpy(X_norm.astype(np.float32))

        member_preds: List[np.ndarray] = []
        with torch.no_grad():
            for model in self.models:
                y_norm = model(x_t).numpy()
                y_trans = y_norm * self.y_std[None, :] + self.y_mean[None, :]
                member_preds.append(inverse_transform_targets(y_trans))

        stack = np.stack(member_preds, axis=0)  # (M, B, 4)
        if not np.all(np.isfinite(stack)):
            raise FloatingPointError("ShadowEnsemble produced NaN/Inf predictions")
        mean = np.mean(stack, axis=0).astype(np.float32)
        std = np.std(stack, axis=0).astype(np.float32)
        wall_ms = (time.perf_counter() - t0) * 1000.0
        return mean, std, float(wall_ms)

    def predict_candidates(
        self,
        *,
        tel: Dict[str, float],
        prev_tel: Optional[Dict[str, float]],
        sens_deliv: float,
        actions: Sequence[Dict[str, int]],
    ) -> Tuple[List[Dict[str, float]], List[Dict[str, float]], float]:
        if not actions:
            return [], [], 0.0
        X = np.stack(
            [
                encode_features_single(
                    tel=tel,
                    prev_tel=prev_tel,
                    sens_deliv=sens_deliv,
                    action=act,
                )
                for act in actions
            ],
            axis=0,
        )
        mean, std, wall_ms = self.predict_batch(X)
        means = [
            {k: float(mean[i, j]) for j, k in enumerate(TARGET_KEYS)}
            for i in range(len(actions))
        ]
        stds = [
            {k: float(std[i, j]) for j, k in enumerate(TARGET_KEYS)}
            for i in range(len(actions))
        ]
        return means, stds, wall_ms


def save_shadow_checkpoint(
    path: Path,
    *,
    models: Sequence[ShadowMLP],
    x_mean: np.ndarray,
    x_std: np.ndarray,
    y_mean: np.ndarray,
    y_std: np.ndarray,
    e_ref_j: float,
    train_seeds: Sequence[int],
    in_dim: int = 23,
    hidden_dim: int = 64,
    out_dim: int = 4,
) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if models:
        inferred_in = int(models[0].net[0].in_features)
        inferred_hidden = int(models[0].net[0].out_features)
        inferred_out = int(models[0].net[-1].out_features)
    else:
        inferred_in, inferred_hidden, inferred_out = int(in_dim), int(hidden_dim), int(out_dim)
    torch.save(
        {
            "schema": "asgard.shadow_ensemble.v1",
            "in_dim": inferred_in,
            "hidden_dim": inferred_hidden,
            "out_dim": inferred_out,
            "member_state_dicts": [
                {k: v.cpu() for k, v in m.state_dict().items()} for m in models
            ],
            "x_mean": np.asarray(x_mean, dtype=np.float32),
            "x_std": np.asarray(x_std, dtype=np.float32),
            "y_mean": np.asarray(y_mean, dtype=np.float32),
            "y_std": np.asarray(y_std, dtype=np.float32),
            "e_ref_j": float(e_ref_j),
            "train_seeds": [int(s) for s in train_seeds],
        },
        path,
    )
    return path
