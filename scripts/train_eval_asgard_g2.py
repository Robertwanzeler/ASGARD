#!/usr/bin/env python3
"""Train ARMD (GraphSAGE) + Shadow Predictor on CUDA using strictly `train`,
benchmark baselines and calibrate (tau, z_margin) strictly on `val`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
from sklearn.metrics import roc_auc_score
from torch.utils.data import DataLoader, TensorDataset

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from asgard_armd import (
    N_EDGES,
    N_KPIS,
    N_NODES,
    N_PARAMS,
    PARAM_NODES,
    PARAM_PAIRS,
    ARMDGraphSAGE,
    compute_node_normalization,
    extract_window_graph_features,
    granger_edge_scores,
    load_truth_edge_targets,
    manual_parameter_pairs,
    pairs_from_edge_scores,
    pearson_edge_scores,
    random_edge_scores,
    save_armd_checkpoint,
    truth_conflict_pairs,
)
from asgard_gate import evaluate_offline_gate_counterfactuals
from asgard_manifest import sha256_file
from asgard_shadow import (
    ShadowEnsemble,
    ShadowMLP,
    preprocess_features,
    save_shadow_checkpoint,
    transform_targets,
)

SEEDS_FILE = ROOT / "config" / "asgard_seeds.json"


def _verify_zero_leakage(train_seeds: Sequence[int], val_seeds: Sequence[int]) -> None:
    parts = json.loads(SEEDS_FILE.read_text(encoding="utf-8"))["partitions"]
    tr_allowed = {int(s) for s in parts["train"]}
    va_allowed = {int(s) for s in parts["val"]}
    te_forbidden = {int(s) for s in parts["test"]} | {int(s) for s in parts["reserve"]}
    tr_set = {int(s) for s in train_seeds}
    va_set = {int(s) for s in val_seeds}
    if not tr_set.issubset(tr_allowed):
        raise RuntimeError(f"Non-train seed detected in train dataset: {sorted(tr_set - tr_allowed)}")
    if not va_set.issubset(va_allowed):
        raise RuntimeError(f"Non-val seed detected in val dataset: {sorted(va_set - va_allowed)}")
    if (tr_set | va_set) & te_forbidden:
        raise RuntimeError("Data leakage: test/reserve seeds present in G2 datasets")


def _binary_metrics(y_true: np.ndarray, y_score: np.ndarray, threshold: float) -> Dict[str, Any]:
    y_t = y_true.astype(int).ravel()
    y_p = (y_score.ravel() >= threshold).astype(int)
    tp = int(np.sum((y_t == 1) & (y_p == 1)))
    fp = int(np.sum((y_t == 0) & (y_p == 1)))
    fn = int(np.sum((y_t == 1) & (y_p == 0)))
    tn = int(np.sum((y_t == 0) & (y_p == 0)))
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    auroc = float(roc_auc_score(y_t, y_score.ravel())) if len(np.unique(y_t)) > 1 else 0.5
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "auroc": round(auroc, 4),
    }


def _build_armd_windows(
    series: np.ndarray,
    *,
    node_mean: np.ndarray,
    node_std: np.ndarray,
    stride: int,
    include_placebo: bool,
    rng_seed: int,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Extract (node_feats, edge_feats, y_edge, y_sign, active_param_mask) from (R, T, 3, 9)."""
    rng = np.random.default_rng(rng_seed)
    truth_exists, truth_signs = load_truth_edge_targets()
    edge_p_idx = np.array([p for p in range(N_PARAMS) for _ in range(N_KPIS)], dtype=np.int64)

    win_len = 60
    nf_list, ef_list, ye_list, ys_list, act_list = [], [], [], [], []
    n_runs, n_t, n_cells, _ = series.shape

    for r in range(n_runs):
        for c in range(n_cells):
            cell_seq = series[r, :, c, :]
            for end in range(win_len, n_t + 1, stride):
                w = cell_seq[end - win_len : end]
                active_p = np.std(w[:, :N_PARAMS], axis=0) > 1e-6
                active_e = active_p[edge_p_idx].astype(np.float32)

                nf, ef = extract_window_graph_features(w, node_mean=node_mean, node_std=node_std)
                nf_list.append(nf)
                ef_list.append(ef)
                ye_list.append(truth_exists * active_e)
                ys_list.append(truth_signs * active_e)
                act_list.append(active_p)

                if include_placebo:
                    w_perm = w.copy()
                    for k_col in range(N_PARAMS, N_NODES):
                        w_perm[:, k_col] = w_perm[rng.permutation(win_len), k_col]
                    nf_p, ef_p = extract_window_graph_features(
                        w_perm, node_mean=node_mean, node_std=node_std
                    )
                    nf_list.append(nf_p)
                    ef_list.append(ef_p)
                    ye_list.append(np.zeros(N_EDGES, dtype=np.float32))
                    ys_list.append(np.zeros(N_EDGES, dtype=np.float32))
                    act_list.append(active_p)

    return (
        np.stack(nf_list, axis=0),
        np.stack(ef_list, axis=0),
        np.stack(ye_list, axis=0),
        np.stack(ys_list, axis=0),
        np.stack(act_list, axis=0),
    )


def _collect_raw_windows(
    series: np.ndarray,
    *,
    stride: int,
    include_placebo: bool,
    rng_seed: int,
) -> List[np.ndarray]:
    rng = np.random.default_rng(rng_seed)
    win_len = 60
    n_runs, n_t, n_cells, _ = series.shape
    windows: List[np.ndarray] = []
    for r in range(n_runs):
        for c in range(n_cells):
            cell_seq = series[r, :, c, :]
            for end in range(win_len, n_t + 1, stride):
                w = cell_seq[end - win_len : end]
                windows.append(w)
                if include_placebo:
                    w_perm = w.copy()
                    for k_col in range(N_PARAMS, N_NODES):
                        w_perm[:, k_col] = w_perm[rng.permutation(win_len), k_col]
                    windows.append(w_perm)
    return windows


def train_armd(
    *,
    train_npz: Dict[str, Any],
    val_npz: Dict[str, Any],
    device: torch.device,
    out_ckpt: Path,
) -> Dict[str, Any]:
    series_tr = train_npz["series"]
    node_mean, node_std = compute_node_normalization(series_tr)

    # Split train runs 85/15 for internal early stopping (still purely within `train` seeds)
    n_runs = series_tr.shape[0]
    n_hold = max(2, int(round(0.15 * n_runs)))
    tr_sub = series_tr[:-n_hold]
    tr_es = series_tr[-n_hold:]

    nf_tr, ef_tr, ye_tr, ys_tr, _ = _build_armd_windows(
        tr_sub, node_mean=node_mean, node_std=node_std, stride=2, include_placebo=True, rng_seed=20261
    )
    nf_es, ef_es, ye_es, ys_es, _ = _build_armd_windows(
        tr_es, node_mean=node_mean, node_std=node_std, stride=5, include_placebo=True, rng_seed=20262
    )

    torch.manual_seed(2026)
    model = ARMDGraphSAGE().to(device)
    opt = torch.optim.AdamW(model.parameters(), lr=2e-3, weight_decay=1e-4)
    bce = nn.BCEWithLogitsLoss()

    ds_tr = TensorDataset(
        torch.from_numpy(nf_tr),
        torch.from_numpy(ef_tr),
        torch.from_numpy(ye_tr),
        torch.from_numpy(ys_tr),
    )
    loader = DataLoader(ds_tr, batch_size=64, shuffle=True)

    best_es = float("inf")
    best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    nf_es_t = torch.from_numpy(nf_es).to(device)
    ef_es_t = torch.from_numpy(ef_es).to(device)
    ye_es_t = torch.from_numpy(ye_es).to(device)

    for _epoch in range(50):
        model.train()
        for nf_b, ef_b, ye_b, ys_b in loader:
            nf_b, ef_b, ye_b, ys_b = (
                nf_b.to(device),
                ef_b.to(device),
                ye_b.to(device),
                ys_b.to(device),
            )
            opt.zero_grad()
            logits, dirs = model(nf_b, ef_b)
            loss_edge = bce(logits, ye_b)
            mask = ye_b > 0.5
            loss_dir = (
                nn.functional.mse_loss(dirs[mask], ys_b[mask])
                if torch.any(mask)
                else torch.tensor(0.0, device=device)
            )
            loss = loss_edge + 0.25 * loss_dir
            loss.backward()
            opt.step()

        model.eval()
        with torch.no_grad():
            es_logits, _ = model(nf_es_t, ef_es_t)
            es_loss = float(bce(es_logits, ye_es_t).item())
            if es_loss < best_es:
                best_es = es_loss
                best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    model.load_state_dict(best_state)
    model_cpu = model.to("cpu").eval()

    # Strict evaluation & tau calibration on `val`
    series_va = val_npz["series"]
    arms_va = [str(a) for a in val_npz["series_arms"]]
    non_static_idx = [i for i, a in enumerate(arms_va) if a != "B0"]
    series_va_active = series_va[non_static_idx]

    nf_va, ef_va, ye_va, _, act_va = _build_armd_windows(
        series_va_active,
        node_mean=node_mean,
        node_std=node_std,
        stride=10,
        include_placebo=False,
        rng_seed=20263,
    )
    with torch.no_grad():
        logits_va, signs_va = model_cpu(torch.from_numpy(nf_va), torch.from_numpy(ef_va))
        armd_probs = torch.sigmoid(logits_va).numpy()
        armd_signs = signs_va.numpy()

    # Collect baseline scores over the exact same val windows (stride 10 -> aligned with 10s updates)
    raw_windows: List[np.ndarray] = []
    win_len = 60
    n_runs_a, n_t_a, n_cells_a, _ = series_va_active.shape
    for r in range(n_runs_a):
        for c in range(n_cells_a):
            seq = series_va_active[r, :, c, :]
            for end in range(win_len, n_t_a + 1, 10):
                raw_windows.append(seq[end - win_len : end])

    pear_scores, pear_signs = [], []
    gran_scores, gran_signs = [], []
    rand_scores, rand_signs = [], []
    for idx, w in enumerate(raw_windows):
        ps, pg = pearson_edge_scores(w)
        gs, gg = granger_edge_scores(w)
        rs, rg = random_edge_scores(seed=9000 + idx)
        pear_scores.append(ps)
        pear_signs.append(pg)
        gran_scores.append(gs)
        gran_signs.append(gg)
        rand_scores.append(rs)
        rand_signs.append(rg)

    pear_s = np.stack(pear_scores, axis=0)
    pear_g = np.stack(pear_signs, axis=0)
    gran_s = np.stack(gran_scores, axis=0)
    gran_g = np.stack(gran_signs, axis=0)
    rand_s = np.stack(rand_scores, axis=0)
    rand_g = np.stack(rand_signs, axis=0)

    # Calibrate tau on val for Parameter-Pair conflict discovery (and cross-group recovery)
    pair_truth_map = truth_conflict_pairs()
    pair_truth_vec = np.array([pair_truth_map[p] for p in PARAM_PAIRS], dtype=np.int64)
    # Cross-group pairs specifically omitted by cmf_parameter_groups_incomplete.json
    manual_inc = manual_parameter_pairs("incomplete")
    manual_cmp = manual_parameter_pairs("complete")
    cross_mask = np.array([manual_inc[p] == 0.0 and pair_truth_map[p] == 1 for p in PARAM_PAIRS])

    def eval_pair_discovery(
        edge_sc: np.ndarray,
        edge_sg: np.ndarray,
        tau: float,
    ) -> Dict[str, Any]:
        y_true_all, y_score_all = [], []
        cross_tp, cross_tot = 0, 0
        for i in range(len(raw_windows)):
            pmap = pairs_from_edge_scores(
                edge_sc[i], edge_sg[i], tau=tau, require_active_variance=act_va[i]
            )
            sc = np.array([pmap[p] for p in PARAM_PAIRS], dtype=np.float32)
            # Truth restricted to pairs where both parameters actively varied or in overall static truth
            y_true_all.append(pair_truth_vec)
            y_score_all.append(sc)
            cross_tp += int(np.sum((sc >= tau)[cross_mask]))
            cross_tot += int(np.sum(cross_mask))
        yt = np.concatenate(y_true_all)
        ys = np.concatenate(y_score_all)
        m = _binary_metrics(yt, ys, threshold=tau)
        m["omitted_cross_group_recall"] = round(cross_tp / cross_tot, 4) if cross_tot else 0.0
        return m

    best_tau = 0.55
    best_obj = (-1.0, -1.0)
    for tau_cand in [0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80]:
        pm = eval_pair_discovery(armd_probs, armd_signs, tau_cand)
        em = _binary_metrics(ye_va, armd_probs, tau_cand)
        obj = (pm["f1"] + em["f1"], pm["omitted_cross_group_recall"])
        if obj > best_obj:
            best_obj = obj
            best_tau = float(tau_cand)

    # Also evaluate manual baselines on the same val windows
    manual_inc_vec = np.array([manual_inc[p] for p in PARAM_PAIRS], dtype=np.float32)
    manual_cmp_vec = np.array([manual_cmp[p] for p in PARAM_PAIRS], dtype=np.float32)
    yt_rep = np.tile(pair_truth_vec, len(raw_windows))
    man_inc_rep = np.tile(manual_inc_vec, len(raw_windows))
    man_cmp_rep = np.tile(manual_cmp_vec, len(raw_windows))

    armd_edge_metrics = _binary_metrics(ye_va, armd_probs, best_tau)
    # Include placebo rejection test on B0 + shuffled val windows symmetrically across all scorers
    b0_idx = [i for i, a in enumerate(arms_va) if a == "B0"]
    null_series = series_va[b0_idx] if b0_idx else series_va_active[:1]
    nf_neg, ef_neg, ye_neg, _, _ = _build_armd_windows(
        null_series,
        node_mean=node_mean,
        node_std=node_std,
        stride=10,
        include_placebo=True,
        rng_seed=20264,
    )
    raw_neg = _collect_raw_windows(
        null_series, stride=10, include_placebo=True, rng_seed=20264
    )
    nf_comb = np.concatenate([nf_va, nf_neg], axis=0)
    ef_comb = np.concatenate([ef_va, ef_neg], axis=0)
    ye_comb = np.concatenate([ye_va, ye_neg], axis=0)
    with torch.no_grad():
        probs_comb = torch.sigmoid(
            model_cpu(torch.from_numpy(nf_comb), torch.from_numpy(ef_comb))[0]
        ).numpy()
    pear_comb = np.concatenate(
        [pear_s, np.stack([pearson_edge_scores(w)[0] for w in raw_neg], axis=0)], axis=0
    )
    gran_comb = np.concatenate(
        [gran_s, np.stack([granger_edge_scores(w)[0] for w in raw_neg], axis=0)], axis=0
    )
    rand_comb = np.concatenate(
        [rand_s, np.stack([random_edge_scores(19000 + i)[0] for i in range(len(raw_neg))], axis=0)],
        axis=0,
    )

    baselines = {
        "ARMD_GraphSAGE": {
            "tau": best_tau,
            "edge_active_windows": armd_edge_metrics,
            "edge_with_null_windows": _binary_metrics(ye_comb, probs_comb, best_tau),
            "pair_discovery": eval_pair_discovery(armd_probs, armd_signs, best_tau),
        },
        "Pearson": {
            "threshold": 0.30,
            "edge_active_windows": _binary_metrics(ye_va, pear_s, 0.30),
            "edge_with_null_windows": _binary_metrics(ye_comb, pear_comb, 0.30),
            "pair_discovery": eval_pair_discovery(pear_s, pear_g, 0.30),
        },
        "Granger": {
            "threshold": 0.95,
            "edge_active_windows": _binary_metrics(ye_va, gran_s, 0.95),
            "edge_with_null_windows": _binary_metrics(ye_comb, gran_comb, 0.95),
            "pair_discovery": eval_pair_discovery(gran_s, gran_g, 0.95),
        },
        "Random": {
            "threshold": 0.50,
            "edge_active_windows": _binary_metrics(ye_va, rand_s, 0.50),
            "edge_with_null_windows": _binary_metrics(ye_comb, rand_comb, 0.50),
            "pair_discovery": eval_pair_discovery(rand_s, rand_g, 0.50),
        },
        "Manual_Incomplete": {
            "pair_discovery": {
                **_binary_metrics(yt_rep, man_inc_rep, 0.5),
                "omitted_cross_group_recall": 0.0,
            }
        },
        "Manual_Complete": {
            "pair_discovery": {
                **_binary_metrics(yt_rep, man_cmp_rep, 0.5),
                "omitted_cross_group_recall": 1.0,
            }
        },
    }

    save_armd_checkpoint(
        out_ckpt,
        model=model_cpu,
        node_mean=node_mean,
        node_std=node_std,
        tau=best_tau,
        train_seeds=[int(s) for s in train_npz["series_seeds"]],
    )
    return {
        "checkpoint": str(out_ckpt),
        "checkpoint_sha256": sha256_file(out_ckpt),
        "train_windows": int(len(nf_tr)),
        "val_active_windows": int(len(nf_va)),
        "best_es_bce": round(best_es, 4),
        "baselines_on_val": baselines,
    }


def train_shadow(
    *,
    train_npz: Dict[str, Any],
    val_npz: Dict[str, Any],
    device: torch.device,
    out_ckpt: Path,
    n_members: int = 5,
    epochs: int = 120,
) -> Dict[str, Any]:
    X_tr_raw = preprocess_features(train_npz["X"])
    Y_tr_raw = train_npz["Y"].astype(np.float32)
    Y_tr_trans = transform_targets(Y_tr_raw)

    x_mean = np.mean(X_tr_raw, axis=0).astype(np.float32)
    x_std = np.maximum(np.std(X_tr_raw, axis=0), 1e-4).astype(np.float32)
    y_mean = np.mean(Y_tr_trans, axis=0).astype(np.float32)
    y_std = np.maximum(np.std(Y_tr_trans, axis=0), 1e-4).astype(np.float32)

    X_tr_norm = (X_tr_raw - x_mean[None, :]) / x_std[None, :]
    Y_tr_norm = (Y_tr_trans - y_mean[None, :]) / y_std[None, :]

    e_ref_j = float(np.median(Y_tr_raw[:, 3]))
    loss_weights = torch.tensor([1.5, 1.5, 1.5, 1.0], dtype=torch.float32, device=device)

    models: List[ShadowMLP] = []
    n_tr = len(X_tr_norm)

    for m_idx in range(n_members):
        seed = 101 + m_idx
        torch.manual_seed(seed)
        rng = np.random.default_rng(seed)
        boot_idx = rng.integers(0, n_tr, size=n_tr)

        xb = torch.from_numpy(X_tr_norm[boot_idx])
        yb = torch.from_numpy(Y_tr_norm[boot_idx])
        loader = DataLoader(TensorDataset(xb, yb), batch_size=128, shuffle=True)

        model = ShadowMLP(in_dim=X_tr_norm.shape[1], hidden_dim=64, out_dim=4).to(device)
        opt = torch.optim.AdamW(model.parameters(), lr=1.5e-3, weight_decay=1e-4)
        sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=epochs)

        for _ in range(epochs):
            model.train()
            for x_batch, y_batch in loader:
                x_batch, y_batch = x_batch.to(device), y_batch.to(device)
                opt.zero_grad()
                pred = model(x_batch)
                loss = torch.mean(((pred - y_batch) ** 2) * loss_weights)
                loss.backward()
                opt.step()
            sched.step()

        models.append(model.to("cpu").eval())

    save_shadow_checkpoint(
        out_ckpt,
        models=models,
        x_mean=x_mean,
        x_std=x_std,
        y_mean=y_mean,
        y_std=y_std,
        e_ref_j=e_ref_j,
        train_seeds=[int(s) for s in train_npz["series_seeds"]],
    )

    ensemble = ShadowEnsemble.from_checkpoint(out_ckpt)
    X_val = val_npz["X"].astype(np.float32)
    Y_val = val_npz["Y"].astype(np.float32)
    mean_v, std_v, wall_v = ensemble.predict_batch(X_val)

    # Error metrics (clamp sentinel 9999 ms to 2000 ms for comparable RMSE/MAE)
    Y_val_eval = Y_val.copy()
    Y_val_eval[:, 1] = np.clip(Y_val_eval[:, 1], 0.0, 2000.0)
    names = ["cam_thr_mbps", "cam_p95_ms", "sensor_delivery_ratio", "cell_energy_j"]
    reg_metrics: Dict[str, Dict[str, float]] = {}
    for j, name in enumerate(names):
        err = mean_v[:, j] - Y_val_eval[:, j]
        reg_metrics[name] = {
            "mae": round(float(np.mean(np.abs(err))), 4),
            "rmse": round(float(np.sqrt(np.mean(err * err))), 4),
        }

    # SLA violation AUROC strictly on val using uncertainty-adjusted risk margin
    true_viol = ((Y_val[:, 0] < 25.0) | (Y_val[:, 1] > 100.0) | (Y_val[:, 2] < 0.95)).astype(int)
    cont_risk = np.maximum.reduce(
        [
            (25.0 - (mean_v[:, 0] - std_v[:, 0])) / 25.0,
            ((mean_v[:, 1] + std_v[:, 1]) - 100.0) / 100.0,
            (0.95 - (mean_v[:, 2] - std_v[:, 2])) / 0.10,
        ]
    )
    viol_auroc = float(roc_auc_score(true_viol, cont_risk)) if len(np.unique(true_viol)) > 1 else 0.5

    # Calibrate z_margin strictly on val counterfactuals
    sweep: List[Dict[str, Any]] = []
    for z in [0.0, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0]:
        sweep.append(
            evaluate_offline_gate_counterfactuals(
                predictor=ensemble, X=X_val, Y=Y_val, z_margin=z
            )
        )

    # Select z_margin maximizing violation F1 subject to reasonable false veto rate (<= 0.12)
    feasible = [s for s in sweep if s["false_veto_rate"] <= 0.12]
    chosen = max(feasible or sweep, key=lambda s: (s["f1"], s["violation_recall"]))

    return {
        "checkpoint": str(out_ckpt),
        "checkpoint_sha256": sha256_file(out_ckpt),
        "train_transitions": int(len(X_tr_raw)),
        "val_transitions": int(len(X_val)),
        "val_true_violations": int(np.sum(true_viol)),
        "e_ref_j": round(e_ref_j, 3),
        "val_regression": reg_metrics,
        "val_sla_violation_auroc": round(viol_auroc, 4),
        "val_batch_wall_ms": round(wall_v, 3),
        "z_margin_sweep": sweep,
        "chosen_z_margin": float(chosen["z_margin"]),
        "chosen_gate_val_metrics": chosen,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--train-npz",
        type=Path,
        default=ROOT / "runs" / "g2_train_interventions" / "g2_train_dataset.npz",
    )
    parser.add_argument(
        "--val-npz",
        type=Path,
        default=ROOT / "runs" / "g2_val_calibration" / "g2_val_dataset.npz",
    )
    parser.add_argument("--models-dir", type=Path, default=ROOT / "models")
    args = parser.parse_args()

    train_npz = dict(np.load(args.train_npz, allow_pickle=False))
    val_npz = dict(np.load(args.val_npz, allow_pickle=False))
    _verify_zero_leakage(train_npz["series_seeds"], val_npz["series_seeds"])

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[G2-Train] Training on device={device} (CUDA available={torch.cuda.is_available()})", flush=True)

    args.models_dir.mkdir(parents=True, exist_ok=True)
    armd_report = train_armd(
        train_npz=train_npz,
        val_npz=val_npz,
        device=device,
        out_ckpt=args.models_dir / "armd_graphsage.pt",
    )
    shadow_report = train_shadow(
        train_npz=train_npz,
        val_npz=val_npz,
        device=device,
        out_ckpt=args.models_dir / "shadow_predictor.pt",
    )

    calibration = {
        "schema": "asgard.g2_calibration.v1",
        "armd_tau": armd_report["baselines_on_val"]["ARMD_GraphSAGE"]["tau"],
        "gate_z_margin": shadow_report["chosen_z_margin"],
        "near_rt_budget_ms": 10.0,
        "e_ref_j": shadow_report["e_ref_j"],
        "armd_ckpt_sha256": armd_report["checkpoint_sha256"],
        "shadow_ckpt_sha256": shadow_report["checkpoint_sha256"],
    }
    cal_path = args.models_dir / "g2_calibration.json"
    cal_path.write_text(json.dumps(calibration, indent=2) + "\n", encoding="utf-8")

    report = {
        "schema": "asgard.g2_training_report.v1",
        "device_used": str(device),
        "armd": armd_report,
        "shadow": shadow_report,
        "calibration": calibration,
    }
    rep_path = args.models_dir / "g2_training_report.json"
    rep_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"[G2-Train] Saved models & report to {args.models_dir} | "
        f"ARMD_tau={calibration['armd_tau']} AUROC_shadow={shadow_report['val_sla_violation_auroc']} "
        f"z_margin={calibration['gate_z_margin']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
