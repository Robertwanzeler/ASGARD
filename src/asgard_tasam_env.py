"""Offline sequential surrogate environment for TA-SAM (Shadow Predictor + physical transition costs).

Groups stored transitions into contiguous `(seed, arm, cell)` trajectories ordered by `t_sim_ms`,
runs real `FaithfulCMF` + `Fail-Closed Gate` masking, accounts for physical `CellSleep` /
reconfiguration / ping-pong transition energy, and computes GAE (`gamma=0.95, lambda=0.95`).
Used ONLY for training/calibration (`train` / `val`).
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List, Tuple

import numpy as np
import torch

from asgard_candidates import ACTION_KEYS, N_SLOTS, build_candidate_slots
from asgard_cmf import FaithfulCMF
from asgard_gate import DEFAULT_SAFE_ACTION
from asgard_shadow import ShadowEnsemble
from asgard_tasam import (
    add_slot_onehot,
    compute_gae,
    context_features,
    reward_fn,
    slot_features,
    violation_hinge,
)
from asgard_xapps import CellTelemetry, XAppEnergySaver, XAppSLAGuard, XAppSlicer

SLEEP_TRANS_ENERGY_J = 180.0
RECONFIG_SWITCH_ENERGY_J = 45.0
PING_PONG_PENALTY_ENERGY_J = 60.0


class TorchShadow:
    """Batched torch re-implementation of ShadowEnsemble.predict_batch (same math)."""

    def __init__(self, ens: ShadowEnsemble, device: torch.device) -> None:
        self.device = device
        self.models = [copy.deepcopy(m).to(device).eval() for m in ens.models]
        self.x_mean = torch.tensor(ens.x_mean, device=device)
        self.x_std = torch.tensor(ens.x_std, device=device)
        self.y_mean = torch.tensor(ens.y_mean, device=device)
        self.y_std = torch.tensor(ens.y_std, device=device)

    @torch.no_grad()
    def predict(self, X: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
        X = X.clone()
        X[:, 1] = torch.clamp(X[:, 1], 0.0, 2000.0)
        X[:, 11] = torch.clamp(X[:, 11], -2000.0, 2000.0)
        xn = (X - self.x_mean) / self.x_std
        outs = []
        for m in self.models:
            y = m(xn) * self.y_std + self.y_mean
            y0 = torch.clamp(y[:, 0], min=0.0)
            y1 = torch.expm1(torch.clamp(y[:, 1], 0.0, 8.0))
            y2 = torch.clamp(y[:, 2], 0.0, 1.0)
            y3 = torch.clamp(y[:, 3], min=0.0)
            outs.append(torch.stack([y0, y1, y2, y3], dim=-1))
        st = torch.stack(outs, 0)
        return st.mean(0), st.std(0, unbiased=False)


def _row_to_cell(x: np.ndarray, cid: int) -> CellTelemetry:
    return CellTelemetry(
        cell_id=str(cid),
        t_sim_ms=0,
        cam_thr_mbps=float(x[0]),
        cam_p95_ms=float(min(x[1], 2000.0)),
        prb_util=float(x[3]),
        tx_power_pct=int(round(x[5])),
        cell_sleep=int(round(x[6])),
        dl_symbols_bp=int(round(x[8])),
        prb_alloc_pct=int(round(x[7])),
        prb_priority_bp=int(round(x[9])),
        sensor_delivery_ratio=float(x[2]),
        window_energy_j=float(x[4]),
    )


def build_states(
    X: np.ndarray,
    trans_cell: np.ndarray,
    shadow: TorchShadow,
    e_ref: float,
    *,
    use_gate_mask: bool = True,
) -> Dict[str, torch.Tensor]:
    n = X.shape[0]
    acts = np.zeros((n, N_SLOTS, 5), dtype=np.float32)
    valid_mask = np.zeros((n, N_SLOTS), dtype=np.float32)
    is_cmf_arr = np.zeros((n, N_SLOTS), dtype=np.float32)
    icd_counts = np.zeros(n, dtype=np.float32)
    ledger_blocked = np.zeros(n, dtype=np.float32)
    armd_groups = np.zeros(n, dtype=np.float32)
    safe = np.zeros((n, 5), dtype=np.float32)
    cur = np.zeros((n, 5), dtype=np.float32)
    for i in range(n):
        x = X[i]
        cid = str(int(trans_cell[i]))
        cell = _row_to_cell(x, int(cid))
        base = {
            "tx_power_pct": int(cell.tx_power_pct if cell.cell_sleep == 0 else 100),
            "cell_sleep": int(cell.cell_sleep),
            "prb_alloc_pct": int(cell.prb_alloc_pct),
            "dl_symbols_bp": int(cell.dl_symbols_bp),
            "prb_priority_bp": int(cell.prb_priority_bp),
        }
        ok = (
            cell.cell_sleep == 0
            and cell.cam_thr_mbps >= 25.0
            and cell.cam_p95_ms <= 100.0
            and cell.sensor_delivery_ratio >= 0.95
        )
        last_safe = dict(base) if ok else dict(DEFAULT_SAFE_ACTION)
        cells = {cid: cell}
        en = XAppEnergySaver()
        en._low_streak[cid] = en.k_windows
        if cell.cell_sleep == 1:
            en._sleep_streak[cid] = 1
        guard = XAppSLAGuard().step(cells)
        slicer = XAppSlicer().step(cells)
        energy = en.step(cells)
        armd_on = (i % 10) >= 3
        cmf = FaithfulCMF(
            resolution_policy="sla_first",
            groups_mode="complete" if armd_on else "incomplete",
        )
        resolved, cmf_events = cmf.process_message_batch(guard + slicer + energy, 0)
        icd_counts[i] = float(sum(1 for ev in cmf_events if ev.get("conflictType") == "indirect"))
        ledger_blocked[i] = 1.0 if any(m.status == "blocked" for m in resolved) else 0.0
        armd_groups[i] = 2.0 if armd_on else 0.0

        slots = build_candidate_slots(
            cid=cid,
            base_act=base,
            last_safe=last_safe,
            guard_msgs=guard,
            slicer_msgs=slicer,
            energy_msgs=energy,
            resolved_msgs=resolved,
        )
        for k, (_, act, valid, is_cmf) in enumerate(slots):
            acts[i, k] = [act[key] for key in ACTION_KEYS]
            valid_mask[i, k] = 1.0 if valid else 0.0
            is_cmf_arr[i, k] = 1.0 if is_cmf else 0.0
        safe[i] = [last_safe[key] for key in ACTION_KEYS]
        cur[i] = [base[key] for key in ACTION_KEYS]

    dev = shadow.device
    X_state = torch.tensor(X[:, :13], dtype=torch.float32, device=dev)
    acts_t = torch.tensor(acts, device=dev)
    cur_t = torch.tensor(cur, device=dev)
    xs = X_state.unsqueeze(1).expand(n, N_SLOTS, 13)
    x_full = torch.cat([xs, acts_t, acts_t - cur_t.unsqueeze(1)], dim=-1).reshape(n * N_SLOTS, 23)
    mean, std = shadow.predict(x_full)
    mean = mean.reshape(n, N_SLOTS, 4)
    std = std.reshape(n, N_SLOTS, 4)

    valid_mask_t = torch.tensor(valid_mask, device=dev)
    gate_safe = (mean[..., 0] >= 25.0) & (mean[..., 1] <= 100.0) & (mean[..., 2] >= 0.95)
    mask_t = valid_mask_t * gate_safe.float() if use_gate_mask else valid_mask_t
    has_admitted = mask_t.sum(dim=-1) >= 0.5

    feat14 = slot_features(mean.cpu().numpy(), std.cpu().numpy(), acts, e_ref, is_cmf_resolved=is_cmf_arr)
    slot = add_slot_onehot(feat14)
    ctx = context_features(
        X[:, 0],
        X[:, 1],
        X[:, 3],
        X[:, 2],
        cur,
        X[:, 4],
        e_ref,
        armd_icd_count=icd_counts,
        ledger_blocked=ledger_blocked,
        armd_groups=armd_groups,
    )

    return {
        "ctx": torch.tensor(ctx, device=dev),
        "slot": torch.tensor(slot, device=dev),
        "mask": mask_t,
        "valid_mask": valid_mask_t,
        "has_admitted": has_admitted,
        "actions": acts_t,
        "safe": torch.tensor(safe, device=dev),
        "cur": cur_t,
        "x_state": X_state,
        "slot_mean": mean,
    }


def build_episode_batches(
    ds: Dict[str, Any], shadow: TorchShadow, e_ref: float, *, use_gate_mask: bool = True
) -> Dict[str, Any]:
    """Group transitions into contiguous (E, T) episodes ordered by `(seed, arm, cell, t_ms)`."""
    st = build_states(ds["X"], ds["trans_cell"], shadow, e_ref, use_gate_mask=use_gate_mask)
    seeds = ds["trans_seed"]
    arms = ds["trans_arm"]
    cells = ds["trans_cell"]
    t_ms = ds["trans_t_ms"]

    groups: Dict[Tuple[int, str, int], List[int]] = {}
    for idx in range(len(seeds)):
        key = (int(seeds[idx]), str(arms[idx]), int(cells[idx]))
        groups.setdefault(key, []).append(idx)

    ep_indices: List[List[int]] = []
    for key in sorted(groups):
        idxs = sorted(groups[key], key=lambda i: int(t_ms[i]))
        ep_indices.append(idxs)

    t_len = min(len(g) for g in ep_indices)
    ep_idx_t = torch.tensor([g[:t_len] for g in ep_indices], device=shadow.device, dtype=torch.long)
    out: Dict[str, Any] = {"E": len(ep_indices), "T": t_len}
    for k, v in st.items():
        out[k] = v[ep_idx_t]
    return out


def _transition_costs(
    prev_act: torch.Tensor,
    chosen_act: torch.Tensor,
    prev_tx_sign: torch.Tensor,
    prev_slp_sign: torch.Tensor,
) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
    """Compute physical transition energy, switch/ping-pong flags, and updated signs."""
    tx_prev = torch.where(prev_act[:, 1] > 0.5, torch.zeros_like(prev_act[:, 0]), prev_act[:, 0])
    tx_new = torch.where(chosen_act[:, 1] > 0.5, torch.zeros_like(chosen_act[:, 0]), chosen_act[:, 0])
    sleep_ch = (chosen_act[:, 1] != prev_act[:, 1]).float()
    tx_ch = (tx_new != tx_prev).float()
    prb_ch = ((chosen_act[:, 2] != prev_act[:, 2]) | (chosen_act[:, 3] != prev_act[:, 3])).float()

    reconf_ch = torch.clamp((1.0 - sleep_ch) * torch.clamp(tx_ch + prb_ch, 0.0, 1.0), 0.0, 1.0)
    switched = torch.clamp(sleep_ch + reconf_ch, 0.0, 1.0)

    tx_delta = tx_new - tx_prev
    tx_sign = torch.sign(tx_delta)
    sleep_delta = chosen_act[:, 1] - prev_act[:, 1]
    sleep_sign = torch.sign(sleep_delta)

    pp_tx = (tx_sign != 0) & (prev_tx_sign != 0) & (tx_sign == -prev_tx_sign)
    pp_slp = (sleep_sign != 0) & (prev_slp_sign != 0) & (sleep_sign == -prev_slp_sign)
    ping_pong = (pp_tx | pp_slp).float()

    trans_e = (
        sleep_ch * SLEEP_TRANS_ENERGY_J
        + reconf_ch * RECONFIG_SWITCH_ENERGY_J
        + ping_pong * PING_PONG_PENALTY_ENERGY_J
    )
    new_tx_sign = torch.where(tx_sign != 0, tx_sign, prev_tx_sign)
    new_slp_sign = torch.where(sleep_sign != 0, sleep_sign, prev_slp_sign)
    return trans_e, switched, ping_pong, tx_delta, new_tx_sign, new_slp_sign


def rollout_episodes(
    policy: Any,
    ep: Dict[str, Any],
    shadow: TorchShadow,
    e_ref: float,
    *,
    explore: bool,
    gamma: float = 0.95,
    gae_lambda: float = 0.95,
    lam_s: float = 5.0,
    lam_sw: float = 0.02,
    lam_pp: float = 0.08,
    fixed_selector: Any = None,
) -> Tuple[Dict[str, torch.Tensor], Dict[str, float]]:
    """Run sequential episodes over (E, T) and return flattened PPO batch + summary metrics."""
    e, t_len = ep["E"], ep["T"]
    dev = ep["ctx"].device

    prev_tx_delta = torch.zeros(e, device=dev)
    steps_since_sw = torch.zeros(e, device=dev)
    prev_tx_sign = torch.zeros(e, device=dev)
    prev_slp_sign = torch.zeros(e, device=dev)

    ctx_list, slot_list, mask_list = [], [], []
    act_idx_list, lp_list, val_list, rew_list, done_list = [], [], [], [], []
    tot_energy, tot_viol, tot_hard, tot_sw, tot_pp, tot_fb = [], [], [], [], [], []

    for t in range(t_len):
        ctx_t = ep["ctx"][:, t].clone()
        ctx_t[:, 13] = torch.clamp(prev_tx_delta / 25.0, -1.0, 1.0)
        ctx_t[:, 14] = torch.clamp(steps_since_sw / 10.0, 0.0, 1.0)
        slot_t = ep["slot"][:, t]
        mask_t = ep["mask"][:, t]
        has_adm = ep["has_admitted"][:, t]
        acts_t = ep["actions"][:, t]
        safe_t = ep["safe"][:, t]
        cur_t = ep["cur"][:, t]
        xs_t = ep["x_state"][:, t]

        if fixed_selector is not None:
            idx, fb = fixed_selector(ep, t)
            lp = torch.zeros(e, device=dev)
            val = torch.zeros(e, device=dev)
        else:
            with torch.no_grad():
                if explore:
                    idx, lp, val = policy.sample_action(ctx_t, slot_t, mask_t)
                else:
                    idx = policy.deterministic(ctx_t, slot_t, mask_t)
                    lp = torch.zeros(e, device=dev)
                    _, val = policy.forward(ctx_t, slot_t, mask_t)
            fb = ~has_adm

        chosen_slot_act = acts_t.gather(1, idx.view(e, 1, 1).expand(e, 1, 5)).squeeze(1)
        a_final = torch.where(fb.unsqueeze(-1), safe_t, chosen_slot_act)

        x_full = torch.cat([xs_t, a_final, a_final - cur_t], dim=-1)
        mean, _ = shadow.predict(x_full)
        trans_e, switched, ping_pong, tx_delta, prev_tx_sign, prev_slp_sign = _transition_costs(
            cur_t, a_final, prev_tx_sign, prev_slp_sign
        )
        energy = mean[:, 3] + trans_e
        viol = violation_hinge(mean[:, 0], mean[:, 1], mean[:, 2])
        hard = ((mean[:, 0] < 25.0) | (mean[:, 1] > 100.0) | (mean[:, 2] < 0.95)).float()
        rew = reward_fn(
            energy, viol, switched, ping_pong,
            e_ref=e_ref, lam_e=1.0, lam_s=lam_s, lam_sw=lam_sw, lam_pp=lam_pp,
        )

        prev_tx_delta = tx_delta
        steps_since_sw = torch.where(switched > 0.5, torch.zeros_like(steps_since_sw), steps_since_sw + 1.0)
        done = torch.full((e,), 1.0 if t == t_len - 1 else 0.0, device=dev)

        if fixed_selector is None:
            ctx_list.append(ctx_t[has_adm])
            slot_list.append(slot_t[has_adm])
            mask_list.append(mask_t[has_adm])
            act_idx_list.append(idx[has_adm])
            lp_list.append(lp[has_adm])
        val_list.append(val)
        rew_list.append(rew)
        done_list.append(done)
        tot_energy.append(energy)
        tot_viol.append(viol)
        tot_hard.append(hard)
        tot_sw.append(switched)
        tot_pp.append(ping_pong)
        tot_fb.append(fb.float())

    rewards_2d = torch.stack(rew_list, dim=1)
    values_2d = torch.stack(val_list, dim=1)
    dones_2d = torch.stack(done_list, dim=1)
    adv_2d, ret_2d = compute_gae(rewards_2d, values_2d, dones_2d, gamma=gamma, gae_lambda=gae_lambda)

    batch: Dict[str, torch.Tensor] = {}
    if fixed_selector is None:
        adm_flat = ep["has_admitted"].permute(1, 0)  # (T, E) matching step-major append
        adv_flat = adv_2d.permute(1, 0)[adm_flat]
        ret_flat = ret_2d.permute(1, 0)[adm_flat]
        batch = {
            "ctx": torch.cat(ctx_list, dim=0),
            "slot": torch.cat(slot_list, dim=0),
            "mask": torch.cat(mask_list, dim=0),
            "action_idx": torch.cat(act_idx_list, dim=0),
            "logp_old": torch.cat(lp_list, dim=0),
            "advantages": adv_flat,
            "returns": ret_flat,
        }

    e_mean = torch.stack(tot_energy, dim=1).mean()
    v_mean = torch.stack(tot_viol, dim=1).mean()
    h_mean = torch.stack(tot_hard, dim=1).mean()
    sw_mean = torch.stack(tot_sw, dim=1).mean()
    pp_mean = torch.stack(tot_pp, dim=1).mean()
    fb_mean = torch.stack(tot_fb, dim=1).mean()
    j_ref = -(e_mean / e_ref) - 5.0 * v_mean - 0.02 * sw_mean - 0.08 * pp_mean
    metrics = {
        "energy_over_eref": float(e_mean / e_ref),
        "violation_hinge": float(v_mean),
        "violation_hard_rate": float(h_mean),
        "switch_rate": float(sw_mean),
        "ping_pong_rate": float(pp_mean),
        "gate_fallback_rate": float(fb_mean),
        "J_ref_reward": float(j_ref),
    }
    return batch, metrics


def _keep_selector(ep: Dict[str, Any], t: int) -> Tuple[torch.Tensor, torch.Tensor]:
    e = ep["E"]
    dev = ep["ctx"].device
    return torch.zeros(e, dtype=torch.long, device=dev), torch.zeros(e, dtype=torch.bool, device=dev)


def _a4_selector(e_ref: float):
    def sel(ep: Dict[str, Any], t: int) -> Tuple[torch.Tensor, torch.Tensor]:
        m = ep["slot_mean"][:, t]
        safe = (m[..., 0] >= 25.0) & (m[..., 1] <= 100.0) & (m[..., 2] >= 0.95) & (ep["mask"][:, t] > 0.5)
        head = torch.minimum(
            torch.clamp((m[..., 0] - 25.0) / 25.0, min=0.0),
            torch.minimum(
                torch.clamp((100.0 - m[..., 1]) / 100.0, min=0.0),
                torch.clamp((m[..., 2] - 0.95) / 0.05, min=0.0),
            ),
        )
        score = m[..., 3] / e_ref - 0.05 * head
        score = score.masked_fill(~safe, 1e9)
        return score.argmin(dim=-1), ~safe.any(dim=-1)

    return sel


def evaluate_policy(policy: Any, ep: Dict[str, Any], shadow: TorchShadow, e_ref: float) -> Dict[str, float]:
    policy.eval()
    _, metrics = rollout_episodes(policy, ep, shadow, e_ref, explore=False)
    return metrics


def evaluate_baselines(ep: Dict[str, Any], shadow: TorchShadow, e_ref: float) -> Dict[str, Dict[str, float]]:
    _, keep = rollout_episodes(None, ep, shadow, e_ref, explore=False, fixed_selector=_keep_selector)
    _, a4 = rollout_episodes(None, ep, shadow, e_ref, explore=False, fixed_selector=_a4_selector(e_ref))
    return {"keep_current": keep, "a4_rule": a4}
