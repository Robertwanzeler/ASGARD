"""TA-SAM: sequential Categorical PPO arbiter (gamma > 0, GAE) over Gate-admitted slots.

Replaces the gamma=0 Gaussian convex-weight bandit with a true sequential MDP policy:
- Discrete Categorical(logits) over the N_SLOTS=7 candidate actions (masked by Fail-Closed Gate).
- No redundant policy_veto head (`keep_current` and `last_safe` are explicit discrete slots).
- GAE (gamma=0.95, lambda=0.95) optimizing long-horizon energy + transition/ping-pong costs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import numpy as np
import torch
import torch.nn as nn
from torch.distributions import Categorical

from asgard_candidates import N_SLOTS

SLOT_DIM = 4 + 4 + 5 + 1 + N_SLOTS  # 21
CTX_DIM = 15
LOG_P95_SCALE = 7.6
NEG = -1e9


def slot_features(
    mean: np.ndarray,
    std: np.ndarray,
    act: np.ndarray,
    e_ref: float,
    is_cmf_resolved: Optional[np.ndarray] = None,
) -> np.ndarray:
    """mean/std: (...,4) [thr,p95,sens,energy]; act: (...,5). Returns (..., 14) (no one-hot)."""
    mean = np.asarray(mean, dtype=np.float32)
    std = np.asarray(std, dtype=np.float32)
    act = np.asarray(act, dtype=np.float32)
    m = np.stack(
        [
            mean[..., 0] / 50.0,
            np.log1p(np.clip(mean[..., 1], 0.0, 2000.0)) / LOG_P95_SCALE,
            mean[..., 2],
            mean[..., 3] / e_ref,
        ],
        axis=-1,
    )
    s = np.stack(
        [
            std[..., 0] / 5.0,
            np.clip(std[..., 1], 0.0, 500.0) / 100.0,
            std[..., 2] * 10.0,
            std[..., 3] / e_ref,
        ],
        axis=-1,
    )
    a = np.stack(
        [
            act[..., 0] / 100.0,
            act[..., 1],
            act[..., 2] / 100.0,
            act[..., 3] / 1e4,
            act[..., 4] / 1e4,
        ],
        axis=-1,
    )
    if is_cmf_resolved is None:
        cmf_f = np.zeros(mean.shape[:-1] + (1,), dtype=np.float32)
    else:
        cmf_f = np.asarray(is_cmf_resolved, dtype=np.float32)[..., None]
    return np.concatenate([m, s, a, cmf_f], axis=-1).astype(np.float32)


def add_slot_onehot(feat14: np.ndarray) -> np.ndarray:
    """feat14: (..., N_SLOTS, 14) -> (..., N_SLOTS, 21)."""
    eye = np.broadcast_to(np.eye(N_SLOTS, dtype=np.float32), feat14.shape[:-1] + (N_SLOTS,))
    return np.concatenate([feat14, eye], axis=-1).astype(np.float32)


def context_features(
    thr: np.ndarray,
    p95: np.ndarray,
    prb_util: np.ndarray,
    sens: np.ndarray,
    cur_act: np.ndarray,
    energy: np.ndarray,
    e_ref: float,
    armd_icd_count: Any = 0.0,
    ledger_blocked: Any = 0.0,
    armd_groups: Any = 0.0,
    prev_tx_delta: Any = 0.0,
    steps_since_switch: Any = 0.0,
) -> np.ndarray:
    cur_act = np.asarray(cur_act, dtype=np.float32)
    thr_a = np.asarray(thr, dtype=np.float32)
    icd_n = np.clip(np.broadcast_to(np.asarray(armd_icd_count, dtype=np.float32), thr_a.shape) / 3.0, 0.0, 1.0)
    blk_n = np.clip(np.broadcast_to(np.asarray(ledger_blocked, dtype=np.float32), thr_a.shape), 0.0, 1.0)
    grp_n = np.clip(np.broadcast_to(np.asarray(armd_groups, dtype=np.float32), thr_a.shape) / 4.0, 0.0, 1.0)
    txd_n = np.clip(np.broadcast_to(np.asarray(prev_tx_delta, dtype=np.float32), thr_a.shape) / 25.0, -1.0, 1.0)
    ssw_n = np.clip(np.broadcast_to(np.asarray(steps_since_switch, dtype=np.float32), thr_a.shape) / 10.0, 0.0, 1.0)
    return np.stack(
        [
            thr_a / 50.0,
            np.log1p(np.clip(np.asarray(p95, dtype=np.float32), 0.0, 2000.0)) / LOG_P95_SCALE,
            np.asarray(prb_util, dtype=np.float32),
            np.asarray(sens, dtype=np.float32),
            cur_act[..., 0] / 100.0,
            cur_act[..., 1],
            cur_act[..., 2] / 100.0,
            cur_act[..., 3] / 1e4,
            cur_act[..., 4] / 1e4,
            np.asarray(energy, dtype=np.float32) / e_ref,
            icd_n,
            blk_n,
            grp_n,
            txd_n,
            ssw_n,
        ],
        axis=-1,
    ).astype(np.float32)


class TASAMPolicy(nn.Module):
    def __init__(self, hidden: int = 64) -> None:
        super().__init__()
        self.enc = nn.Sequential(
            nn.Linear(SLOT_DIM + CTX_DIM, hidden),
            nn.LayerNorm(hidden),
            nn.SiLU(),
            nn.Linear(hidden, hidden),
            nn.SiLU(),
        )
        self.logit_head = nn.Linear(hidden, 1)
        self.value_head = nn.Sequential(
            nn.Linear(hidden + CTX_DIM, 64),
            nn.SiLU(),
            nn.Linear(64, 1),
        )

    def forward(
        self, ctx: torch.Tensor, slot: torch.Tensor, mask: torch.Tensor
    ) -> Tuple[torch.Tensor, torch.Tensor]:
        b, k, _ = slot.shape
        x = torch.cat([slot, ctx.unsqueeze(1).expand(b, k, CTX_DIM)], dim=-1)
        h = self.enc(x)
        logits = self.logit_head(h).squeeze(-1)
        logits = logits.masked_fill(mask < 0.5, NEG)
        mf = mask.unsqueeze(-1)
        pooled = (h * mf).sum(1) / mf.sum(1).clamp(min=1.0)
        value = self.value_head(torch.cat([pooled, ctx], dim=-1)).squeeze(-1)
        return logits, value

    def deterministic(
        self, ctx: torch.Tensor, slot: torch.Tensor, mask: torch.Tensor
    ) -> torch.Tensor:
        logits, _ = self.forward(ctx, slot, mask)
        return logits.argmax(dim=-1)

    def sample_action(
        self, ctx: torch.Tensor, slot: torch.Tensor, mask: torch.Tensor
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        logits, value = self.forward(ctx, slot, mask)
        dist = Categorical(logits=logits)
        idx = dist.sample()
        return idx, dist.log_prob(idx), value

    def evaluate_actions(
        self,
        ctx: torch.Tensor,
        slot: torch.Tensor,
        mask: torch.Tensor,
        action_idx: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
        logits, value = self.forward(ctx, slot, mask)
        dist = Categorical(logits=logits)
        return dist.log_prob(action_idx), dist.entropy(), value


def violation_hinge(thr: torch.Tensor, p95: torch.Tensor, sens: torch.Tensor) -> torch.Tensor:
    v = (
        torch.clamp((25.0 - thr) / 25.0, 0.0, 1.0)
        + torch.clamp((p95 - 100.0) / 100.0, 0.0, 1.0)
        + torch.clamp((0.95 - sens) / 0.10, 0.0, 1.0)
    )
    return torch.clamp(v, 0.0, 1.0)


def reward_fn(
    energy: torch.Tensor,
    viol: torch.Tensor,
    switched: torch.Tensor,
    ping_pong: torch.Tensor,
    *,
    e_ref: float,
    lam_e: float = 1.0,
    lam_s: float = 5.0,
    lam_sw: float = 0.02,
    lam_pp: float = 0.08,
) -> torch.Tensor:
    return -lam_e * energy / e_ref - lam_s * viol - lam_sw * switched - lam_pp * ping_pong


def compute_gae(
    rewards: torch.Tensor,
    values: torch.Tensor,
    dones: torch.Tensor,
    *,
    gamma: float = 0.95,
    gae_lambda: float = 0.95,
) -> Tuple[torch.Tensor, torch.Tensor]:
    """Compute GAE over flattened sequential trajectories ordered by time.

    Supports both 1D (N,) with `dones` marking episode ends and 2D (E, T).
    """
    if rewards.ndim == 2:
        e, t = rewards.shape
        adv = torch.zeros_like(rewards)
        gae = torch.zeros(e, device=rewards.device, dtype=rewards.dtype)
        for step in range(t - 1, -1, -1):
            next_v = values[:, step + 1] if step + 1 < t else torch.zeros(e, device=rewards.device, dtype=rewards.dtype)
            non_term = 1.0 - dones[:, step]
            delta = rewards[:, step] + gamma * next_v * non_term - values[:, step]
            gae = delta + gamma * gae_lambda * non_term * gae
            adv[:, step] = gae
        return adv, adv + values

    n = rewards.shape[0]
    adv = torch.zeros_like(rewards)
    gae = torch.zeros((), device=rewards.device, dtype=rewards.dtype)
    for step in range(n - 1, -1, -1):
        next_v = values[step + 1] if step + 1 < n else torch.zeros((), device=rewards.device, dtype=rewards.dtype)
        non_term = 1.0 - dones[step]
        delta = rewards[step] + gamma * next_v * non_term - values[step]
        gae = delta + gamma * gae_lambda * non_term * gae
        adv[step] = gae
    return adv, adv + values


def ppo_update(
    policy: TASAMPolicy,
    opt: torch.optim.Optimizer,
    data: Dict[str, torch.Tensor],
    *,
    epochs: int = 4,
    minibatch: int = 512,
    clip: float = 0.2,
    ent_coef: float = 0.01,
    vf_coef: float = 0.5,
) -> Dict[str, float]:
    n = data["ctx"].shape[0]
    adv = data["advantages"]
    adv = (adv - adv.mean()) / (adv.std() + 1e-6)
    returns = data["returns"]
    last: Dict[str, float] = {}
    for _ in range(epochs):
        perm = torch.randperm(n, device=data["ctx"].device)
        for s in range(0, n, minibatch):
            idx = perm[s : s + minibatch]
            lp, ent, val = policy.evaluate_actions(
                data["ctx"][idx], data["slot"][idx], data["mask"][idx], data["action_idx"][idx]
            )
            ratio = torch.exp(lp - data["logp_old"][idx])
            a = adv[idx]
            pg = -torch.min(ratio * a, torch.clamp(ratio, 1 - clip, 1 + clip) * a).mean()
            vf = ((val - returns[idx]) ** 2).mean()
            loss = pg + vf_coef * vf - ent_coef * ent.mean()
            opt.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(policy.parameters(), 1.0)
            opt.step()
            last = {
                "pg": float(pg.detach()),
                "vf": float(vf.detach()),
                "ent": float(ent.mean().detach()),
            }
    return last


def save_tasam_checkpoint(path: Path, policy: TASAMPolicy, meta: Dict[str, Any]) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "schema": "asgard.tasam.v3",
            "state_dict": {k: v.detach().cpu() for k, v in policy.state_dict().items()},
            "meta": meta,
        },
        path,
    )
    return path


def load_tasam_checkpoint(path: Path) -> Tuple[TASAMPolicy, Dict[str, Any]]:
    ckpt = torch.load(Path(path), map_location="cpu", weights_only=False)
    pol = TASAMPolicy()
    pol.load_state_dict(ckpt["state_dict"])
    return pol.eval(), dict(ckpt.get("meta", {}))
