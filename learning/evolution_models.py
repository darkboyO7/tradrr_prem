"""Governed Model Zoo, PyTorch Sequence Bridge, Meta-Stacker & Advisory Filter.

Provides clean, deterministic, zero-leakage training and evaluation primitives for
the Autonomous Evolution Engine across cycles:
- Regularized LightGBM, XGBoost, HistGradientBoosting, ExtraTrees
- Asymmetric Binary Directional Classifiers & 3-Class Directional Classifiers
- Subprocess PyTorch Suite (ResMLP, Causal1DTCN, GRU, DenoisingAutoencoder)
  executed inside D:\\ant_neural_research\\environment\\.venv_neural
- ValFit-only Probability Calibration & Meta-Stacker
- ValFit-only Secondary Correctness Meta-Labeler
- Read-only DualMind Advisory Critique Evaluator (zero execution authority)
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import tempfile
from typing import Any
import warnings

import numpy as np
import pandas as pd
from sklearn.ensemble import ExtraTreesClassifier, HistGradientBoostingClassifier
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import RobustScaler

from core.logging import get_logger
from neural_intelligence.dualmind_adapter import NeuralAdvisoryContext

logger = get_logger("evolution_models")

NEURAL_VENV_PYTHON = Path(r"D:\ant_neural_research\environment\.venv_neural\Scripts\python.exe")


@dataclass
class ScaledFeatureMatrices:
    """Train-fitted preprocessing matrices without cross-split leakage."""

    scaler: RobustScaler
    medians: np.ndarray
    feature_names: list[str]
    X_train: np.ndarray
    X_val_fit: np.ndarray
    X_val_select: np.ndarray
    X_holdout: np.ndarray


def prepare_train_fitted_matrices(
    df: pd.DataFrame,
    feature_cols: list[str],
) -> ScaledFeatureMatrices:
    """Fit median imputer and RobustScaler STRICTLY on TRAIN rows, then transform all splits."""
    m_tr = df["split_v3"] == "TRAIN"
    m_vf = df["split_v3"] == "VAL_FIT"
    m_vs = df["split_v3"] == "VAL_SELECT"
    m_ho = df["split_v3"] == "LOCKED_HOLDOUT"

    raw_tr = df.loc[m_tr, feature_cols].to_numpy(dtype=np.float64)
    medians = np.nanmedian(raw_tr, axis=0)
    medians = np.where(np.isfinite(medians), medians, 0.0)

    def _clean(part_df: pd.DataFrame) -> np.ndarray:
        arr = part_df[feature_cols].to_numpy(dtype=np.float64)
        nan_mask = ~np.isfinite(arr)
        if nan_mask.any():
            arr = arr.copy()
            r_idx, c_idx = np.where(nan_mask)
            arr[r_idx, c_idx] = medians[c_idx]
        return arr

    X_tr_clean = _clean(df.loc[m_tr])
    scaler = RobustScaler(quantile_range=(5.0, 95.0))
    X_tr = np.clip(scaler.fit_transform(X_tr_clean), -8.0, 8.0).astype(np.float32)
    X_vf = np.clip(scaler.transform(_clean(df.loc[m_vf])), -8.0, 8.0).astype(np.float32)
    X_vs = np.clip(scaler.transform(_clean(df.loc[m_vs])), -8.0, 8.0).astype(np.float32)
    X_ho = np.clip(scaler.transform(_clean(df.loc[m_ho])), -8.0, 8.0).astype(np.float32)

    return ScaledFeatureMatrices(
        scaler=scaler,
        medians=medians,
        feature_names=list(feature_cols),
        X_train=X_tr,
        X_val_fit=X_vf,
        X_val_select=X_vs,
        X_holdout=X_ho,
    )


def _predict_binary_to_three_class(p_up: np.ndarray, neutral_prior: float = 0.0) -> np.ndarray:
    """Convert binary P(UP) in [0,1] cleanly to [P(SELL), P(NEUTRAL), P(BUY)] summing to 1.0."""
    p_up_clip = np.clip(p_up, 1e-6, 1.0 - 1e-6)
    n_p = np.clip(float(neutral_prior), 0.0, 0.5)
    scale = 1.0 - n_p
    p_buy = scale * p_up_clip
    p_sell = scale * (1.0 - p_up_clip)
    p_neu = np.full_like(p_up_clip, n_p)
    return np.column_stack([p_sell, p_neu, p_buy])


def train_gbdt_suite(
    mats: ScaledFeatureMatrices,
    df: pd.DataFrame,
    *,
    mode: str = "multiclass_v2",
    random_state: int = 42,
) -> dict[str, dict[str, np.ndarray]]:
    """Train diverse gradient-boosted & tree models strictly on TRAIN rows."""
    import lightgbm as lgb
    import xgboost as xgb
    warnings.filterwarnings("ignore", category=UserWarning, module="lightgbm")

    m_tr = df["split_v3"] == "TRAIN"
    y_tr_mc = df.loc[m_tr, "target_class"].to_numpy(dtype=int)
    y_tr_bin = df.loc[m_tr, "target_sign_up"].to_numpy(dtype=int)

    X_tr = mats.X_train
    X_vf = mats.X_val_fit
    X_vs = mats.X_val_select
    X_ho = mats.X_holdout
    y_vf_mc = df.loc[df["split_v3"] == "VAL_FIT", "target_class"].to_numpy(dtype=int)
    y_vf_bin = df.loc[df["split_v3"] == "VAL_FIT", "target_sign_up"].to_numpy(dtype=int)

    results: dict[str, dict[str, np.ndarray]] = {}

    if mode == "multiclass_v2":
        lgbm = lgb.LGBMClassifier(
            objective="multiclass",
            num_class=3,
            n_estimators=260,
            learning_rate=0.03,
            num_leaves=31,
            max_depth=6,
            subsample=0.80,
            colsample_bytree=0.80,
            min_child_samples=40,
            reg_alpha=0.5,
            reg_lambda=2.0,
            n_jobs=4,
            random_state=random_state,
            verbose=-1,
        )
        lgbm.fit(
            X_tr,
            y_tr_mc,
            eval_X=X_vf,
            eval_y=y_vf_mc,
            callbacks=[lgb.early_stopping(30, verbose=False)],
        )
        results["LightGBM_MC"] = {
            "val_fit": lgbm.predict_proba(X_vf),
            "val_select": lgbm.predict_proba(X_vs),
            "holdout": lgbm.predict_proba(X_ho),
            "feature_importances": lgbm.feature_importances_.astype(float),
        }
        return results

    # Full diverse multi-model directional suite (3-class + binary directional heads)
    lgbm_mc = lgb.LGBMClassifier(
        objective="multiclass",
        num_class=3,
        n_estimators=320,
        learning_rate=0.025,
        num_leaves=31,
        max_depth=6,
        subsample=0.80,
        colsample_bytree=0.75,
        min_child_samples=50,
        reg_alpha=1.0,
        reg_lambda=3.0,
        n_jobs=4,
        random_state=random_state,
        verbose=-1,
    )
    lgbm_mc.fit(
        X_tr,
        y_tr_mc,
        eval_X=X_vf,
        eval_y=y_vf_mc,
        callbacks=[lgb.early_stopping(35, verbose=False)],
    )
    results["LightGBM_MC"] = {
        "val_fit": lgbm_mc.predict_proba(X_vf),
        "val_select": lgbm_mc.predict_proba(X_vs),
        "holdout": lgbm_mc.predict_proba(X_ho),
        "feature_importances": lgbm_mc.feature_importances_.astype(float),
    }

    lgbm_bin = lgb.LGBMClassifier(
        objective="binary",
        n_estimators=320,
        learning_rate=0.025,
        num_leaves=31,
        max_depth=6,
        subsample=0.80,
        colsample_bytree=0.75,
        min_child_samples=50,
        reg_alpha=1.0,
        reg_lambda=3.0,
        n_jobs=4,
        random_state=random_state + 1,
        verbose=-1,
    )
    lgbm_bin.fit(
        X_tr,
        y_tr_bin,
        eval_X=X_vf,
        eval_y=y_vf_bin,
        callbacks=[lgb.early_stopping(35, verbose=False)],
    )
    results["LightGBM_DirBin"] = {
        "val_fit": _predict_binary_to_three_class(lgbm_bin.predict_proba(X_vf)[:, 1]),
        "val_select": _predict_binary_to_three_class(lgbm_bin.predict_proba(X_vs)[:, 1]),
        "holdout": _predict_binary_to_three_class(lgbm_bin.predict_proba(X_ho)[:, 1]),
        "feature_importances": lgbm_bin.feature_importances_.astype(float),
    }

    xgb_bin = xgb.XGBClassifier(
        objective="binary:logistic",
        eval_metric="logloss",
        n_estimators=320,
        learning_rate=0.025,
        max_depth=5,
        subsample=0.80,
        colsample_bytree=0.75,
        min_child_weight=25,
        reg_alpha=1.0,
        reg_lambda=4.0,
        early_stopping_rounds=35,
        n_jobs=4,
        random_state=random_state + 2,
    )
    xgb_bin.fit(X_tr, y_tr_bin, eval_set=[(X_vf, y_vf_bin)], verbose=False)
    results["XGBoost_DirBin"] = {
        "val_fit": _predict_binary_to_three_class(xgb_bin.predict_proba(X_vf)[:, 1]),
        "val_select": _predict_binary_to_three_class(xgb_bin.predict_proba(X_vs)[:, 1]),
        "holdout": _predict_binary_to_three_class(xgb_bin.predict_proba(X_ho)[:, 1]),
        "feature_importances": xgb_bin.feature_importances_.astype(float),
    }

    hgb_bin = HistGradientBoostingClassifier(
        max_iter=240,
        learning_rate=0.03,
        max_leaf_nodes=25,
        min_samples_leaf=60,
        l2_regularization=4.0,
        early_stopping=True,
        validation_fraction=0.12,
        random_state=random_state + 3,
    )
    hgb_bin.fit(X_tr, y_tr_bin)
    results["HistGB_DirBin"] = {
        "val_fit": _predict_binary_to_three_class(hgb_bin.predict_proba(X_vf)[:, 1]),
        "val_select": _predict_binary_to_three_class(hgb_bin.predict_proba(X_vs)[:, 1]),
        "holdout": _predict_binary_to_three_class(hgb_bin.predict_proba(X_ho)[:, 1]),
    }

    et_bin = ExtraTreesClassifier(
        n_estimators=180,
        max_depth=10,
        min_samples_leaf=45,
        max_features="sqrt",
        n_jobs=4,
        random_state=random_state + 4,
    )
    et_bin.fit(X_tr, y_tr_bin)
    results["ExtraTrees_DirBin"] = {
        "val_fit": _predict_binary_to_three_class(et_bin.predict_proba(X_vf)[:, 1]),
        "val_select": _predict_binary_to_three_class(et_bin.predict_proba(X_vs)[:, 1]),
        "holdout": _predict_binary_to_three_class(et_bin.predict_proba(X_ho)[:, 1]),
    }

    return results


def _build_per_symbol_sequences(
    df: pd.DataFrame,
    X_all: np.ndarray,
    seq_len: int = 16,
) -> np.ndarray:
    """Build causal lookback sequences [N, seq_len, F] strictly within each symbol series."""
    n_rows, n_feats = X_all.shape
    seqs = np.zeros((n_rows, seq_len, n_feats), dtype=np.float32)

    for _sym, grp in df.groupby("canonical_symbol", sort=False):
        idxs = grp.index.to_numpy(dtype=int)
        order = np.argsort(pd.to_datetime(grp["timestamp"], utc=True).to_numpy())
        idxs = idxs[order]
        X_sym = X_all[idxs]
        if len(X_sym) == 0:
            continue
        pad_prefix = np.repeat(X_sym[0:1], seq_len - 1, axis=0)
        padded = np.vstack([pad_prefix, X_sym])
        # Vectorized zero-copy sliding window view along time axis
        windows = np.lib.stride_tricks.sliding_window_view(padded, window_shape=seq_len, axis=0)
        # windows has shape [len(X_sym), n_feats, seq_len]; transpose to [N, seq_len, n_feats]
        seqs[idxs] = np.swapaxes(windows, 1, 2)
    return seqs


_NEURAL_SUBPROCESS_SCRIPT = r'''
import json, sys, numpy as np, torch, torch.nn as nn
from torch.utils.data import DataLoader, TensorDataset

torch.set_num_threads(4)
torch.manual_seed(42)
np.random.seed(42)

data_path = sys.argv[1]
out_path = sys.argv[2]
d = np.load(data_path)

X_tr = d["X_tr"].astype(np.float32)
X_vf = d["X_vf"].astype(np.float32)
X_vs = d["X_vs"].astype(np.float32)
X_ho = d["X_ho"].astype(np.float32)
y_tr = d["y_tr"].astype(np.int64)
y_vf = d["y_vf"].astype(np.int64)
normal_tr = d["normal_tr"].astype(bool)

S_tr = d["S_tr"].astype(np.float32)
S_vf = d["S_vf"].astype(np.float32)
S_vs = d["S_vs"].astype(np.float32)
S_ho = d["S_ho"].astype(np.float32)

in_dim = X_tr.shape[1]

class ResMLPDir(nn.Module):
    def __init__(self, f_dim, hid=96, drop=0.25):
        super().__init__()
        self.inp = nn.Sequential(nn.Linear(f_dim, hid), nn.LayerNorm(hid), nn.GELU(), nn.Dropout(drop))
        self.b1 = nn.Sequential(nn.Linear(hid, hid), nn.LayerNorm(hid), nn.GELU(), nn.Dropout(drop), nn.Linear(hid, hid))
        self.head = nn.Linear(hid, 2)
    def forward(self, x):
        h = self.inp(x)
        h = h + 0.5 * self.b1(h)
        return self.head(h)

class CausalConv1DBlock(nn.Module):
    def __init__(self, ch, dil, k=3, drop=0.2):
        super().__init__()
        self.pad = (k - 1) * dil
        self.conv = nn.Conv1d(ch, ch, kernel_size=k, dilation=dil)
        self.norm = nn.BatchNorm1d(ch)
        self.act = nn.GELU()
        self.drop = nn.Dropout(drop)
    def forward(self, x):
        xp = nn.functional.pad(x, (self.pad, 0))
        y = self.drop(self.act(self.norm(self.conv(xp))))
        return x + 0.5 * y

class CausalTCNDir(nn.Module):
    def __init__(self, f_dim, ch=48):
        super().__init__()
        self.proj = nn.Conv1d(f_dim, ch, kernel_size=1)
        self.t1 = CausalConv1DBlock(ch, 1)
        self.t2 = CausalConv1DBlock(ch, 2)
        self.t3 = CausalConv1DBlock(ch, 4)
        self.head = nn.Linear(ch, 2)
    def forward(self, seq):
        x = self.proj(seq.transpose(1, 2))
        x = self.t3(self.t2(self.t1(x)))
        return self.head(x[:, :, -1])

class GRUDir(nn.Module):
    def __init__(self, f_dim, hid=48):
        super().__init__()
        self.gru = nn.GRU(f_dim, hid, num_layers=2, batch_first=True, dropout=0.2)
        self.head = nn.Linear(hid, 2)
    def forward(self, seq):
        out, _ = self.gru(seq)
        return self.head(out[:, -1, :])

class DAENet(nn.Module):
    def __init__(self, f_dim, hid=32, lat=10):
        super().__init__()
        self.enc = nn.Sequential(nn.Linear(f_dim, hid), nn.GELU(), nn.Linear(hid, lat))
        self.dec = nn.Sequential(nn.Linear(lat, hid), nn.GELU(), nn.Linear(hid, f_dim))
    def forward(self, x):
        return self.dec(self.enc(x))

def fit_classifier(model, tr_x, tr_y, vf_x, vf_y, epochs=8, lr=1.8e-3, bs=1024):
    if len(tr_x) > 36000:
        # Keep most recent 36k chronological training bars to bound CPU time while keeping latest regime
        tr_x = tr_x[-36000:]
        tr_y = tr_y[-36000:]
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2e-3)
    loss_fn = nn.CrossEntropyLoss()
    dl = DataLoader(TensorDataset(torch.from_numpy(tr_x), torch.from_numpy(tr_y)), batch_size=bs, shuffle=True)
    best_loss = float("inf")
    best_sd = {k: v.cpu().clone() for k, v in model.state_dict().items()}
    vxt = torch.from_numpy(vf_x)
    vyt = torch.from_numpy(vf_y)
    for _ in range(epochs):
        model.train()
        for xb, yb in dl:
            opt.zero_grad()
            loss = loss_fn(model(xb), yb)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()
        model.eval()
        with torch.no_grad():
            vl = float(loss_fn(model(vxt), vyt).item())
        if vl < best_loss:
            best_loss = vl
            best_sd = {k: v.cpu().clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best_sd)
    model.eval()
    return model

def infer_p_up(model, arr, bs=1024):
    model.eval()
    probs = []
    with torch.no_grad():
        for i in range(0, len(arr), bs):
            logits = model(torch.from_numpy(arr[i:i+bs]))
            p = torch.softmax(logits, dim=-1)[:, 1].numpy()
            probs.append(p)
    return np.concatenate(probs) if probs else np.zeros(0, dtype=np.float32)

mlp = fit_classifier(ResMLPDir(in_dim), X_tr, y_tr, X_vf, y_vf, epochs=10)
tcn = fit_classifier(CausalTCNDir(in_dim), S_tr, y_tr, S_vf, y_vf, epochs=7)
gru = fit_classifier(GRUDir(in_dim), S_tr, y_tr, S_vf, y_vf, epochs=7)

# Denoising Autoencoder fit strictly on normal-vol TRAIN rows
dae_tr = X_tr[normal_tr] if normal_tr.sum() >= 100 else X_tr
dae = DAENet(in_dim)
opt_d = torch.optim.AdamW(dae.parameters(), lr=2e-3, weight_decay=1e-4)
dl_d = DataLoader(TensorDataset(torch.from_numpy(dae_tr)), batch_size=512, shuffle=True)
best_d = float("inf")
best_d_sd = {k: v.cpu().clone() for k, v in dae.state_dict().items()}
vf_t = torch.from_numpy(X_vf)
for _ in range(14):
    dae.train()
    for (xb,) in dl_d:
        opt_d.zero_grad()
        rec = dae(xb + 0.08 * torch.randn_like(xb))
        loss = torch.mean((rec - xb) ** 2)
        loss.backward()
        opt_d.step()
    dae.eval()
    with torch.no_grad():
        vl = float(torch.mean((dae(vf_t) - vf_t) ** 2).item())
    if vl < best_d:
        best_d = vl
        best_d_sd = {k: v.cpu().clone() for k, v in dae.state_dict().items()}
dae.load_state_dict(best_d_sd)
dae.eval()

def dae_mse(arr):
    out = []
    with torch.no_grad():
        for i in range(0, len(arr), 1024):
            xt = torch.from_numpy(arr[i:i+1024])
            out.append(torch.mean((dae(xt) - xt) ** 2, dim=1).numpy())
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)

mse_vf = dae_mse(X_vf)
vf_sorted = np.sort(mse_vf)

def mse_to_cdf(arr):
    raw = dae_mse(arr)
    return (np.searchsorted(vf_sorted, raw, side="right") / max(1.0, float(len(vf_sorted)))).astype(np.float32)

np.savez_compressed(
    out_path,
    mlp_vf=infer_p_up(mlp, X_vf), mlp_vs=infer_p_up(mlp, X_vs), mlp_ho=infer_p_up(mlp, X_ho),
    tcn_vf=infer_p_up(tcn, S_vf), tcn_vs=infer_p_up(tcn, S_vs), tcn_ho=infer_p_up(tcn, S_ho),
    gru_vf=infer_p_up(gru, S_vf), gru_vs=infer_p_up(gru, S_vs), gru_ho=infer_p_up(gru, S_ho),
    dae_vf=mse_to_cdf(X_vf), dae_vs=mse_to_cdf(X_vs), dae_ho=mse_to_cdf(X_ho),
)
'''


_EXPORTABLE_NEURAL_SUBPROCESS_SCRIPT = r'''
import json, sys
from pathlib import Path
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from torch.utils.data import DataLoader, TensorDataset

torch.set_num_threads(4)
torch.manual_seed(42)
np.random.seed(42)

data_path = sys.argv[1]
out_path = sys.argv[2]
export_dir = Path(sys.argv[3])
export_dir.mkdir(parents=True, exist_ok=True)
d = np.load(data_path)

X_tr = d["X_tr"].astype(np.float32)
X_vf = d["X_vf"].astype(np.float32)
X_vs = d["X_vs"].astype(np.float32)
X_ho = d["X_ho"].astype(np.float32)
y_tr = d["y_tr"].astype(np.int64)
y_vf = d["y_vf"].astype(np.int64)
w_tr = d["w_tr"].astype(np.float32)
normal_tr = d["normal_tr"].astype(bool)

S_tr = d["S_tr"].astype(np.float32)
S_vf = d["S_vf"].astype(np.float32)
S_vs = d["S_vs"].astype(np.float32)
S_ho = d["S_ho"].astype(np.float32)
in_dim = int(X_tr.shape[1])


class _ExportResBlock(nn.Module):
    def __init__(self, hid: int, drop: float = 0.25) -> None:
        super().__init__()
        self.norm = nn.LayerNorm(hid)
        self.fc1 = nn.Linear(hid, hid)
        self.act = nn.SiLU()
        self.drop1 = nn.Dropout(drop)
        self.fc2 = nn.Linear(hid, hid)
        self.drop2 = nn.Dropout(drop)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = self.drop1(self.act(self.fc1(self.norm(x))))
        h = self.drop2(self.fc2(h))
        return x + h


class ExportResMLP(nn.Module):
    def __init__(self, f_dim: int, hid: int = 64, num_blocks: int = 2, drop: float = 0.25) -> None:
        super().__init__()
        self.in_proj = nn.Sequential(nn.Linear(f_dim, hid), nn.SiLU())
        self.blocks = nn.ModuleList([_ExportResBlock(hid, drop=drop) for _ in range(num_blocks)])
        self.out_norm = nn.LayerNorm(hid)
        self.cls_head = nn.Linear(hid, 2)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = self.in_proj(x)
        for blk in self.blocks:
            h = blk(h)
        return self.cls_head(self.out_norm(h))


class _ExportCausalConvBlock(nn.Module):
    def __init__(self, in_ch: int, out_ch: int, k: int = 3, dil: int = 1, drop: float = 0.20) -> None:
        super().__init__()
        self.pad = (k - 1) * dil
        self.conv1 = nn.Conv1d(in_ch, out_ch, k, dilation=dil)
        self.act1 = nn.SiLU()
        self.drop1 = nn.Dropout(drop)
        self.conv2 = nn.Conv1d(out_ch, out_ch, k, dilation=dil)
        self.act2 = nn.SiLU()
        self.drop2 = nn.Dropout(drop)
        self.res = nn.Conv1d(in_ch, out_ch, 1) if in_ch != out_ch else None

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = self.drop1(self.act1(self.conv1(F.pad(x, (self.pad, 0)))))
        h = self.drop2(self.act2(self.conv2(F.pad(h, (self.pad, 0)))))
        res = self.res(x) if self.res is not None else x
        return h + res


class ExportCausalTCN(nn.Module):
    def __init__(self, f_dim: int, ch: int = 32, levels: int = 3, k: int = 3, drop: float = 0.20) -> None:
        super().__init__()
        layers = []
        c_in = f_dim
        for lvl in range(levels):
            layers.append(_ExportCausalConvBlock(c_in, ch, k=k, dil=2**lvl, drop=drop))
            c_in = ch
        self.network = nn.ModuleList(layers)
        self.norm = nn.LayerNorm(ch)
        self.cls_head = nn.Linear(ch, 2)

    def forward(self, seq: torch.Tensor) -> torch.Tensor:
        h = seq.transpose(1, 2)
        for blk in self.network:
            h = blk(h)
        return self.cls_head(self.norm(h[:, :, -1]))


class ExportGRU(nn.Module):
    def __init__(self, f_dim: int, hid: int = 40, drop: float = 0.20) -> None:
        super().__init__()
        self.rnn = nn.GRU(f_dim, hid, num_layers=1, batch_first=True)
        self.drop = nn.Dropout(drop)
        self.norm = nn.LayerNorm(hid)
        self.cls_head = nn.Linear(hid, 2)

    def forward(self, seq: torch.Tensor) -> torch.Tensor:
        out, _ = self.rnn(seq)
        return self.cls_head(self.norm(self.drop(out[:, -1, :])))


class ExportDAE(nn.Module):
    def __init__(self, f_dim: int, hid: int = 24, lat: int = 8, drop: float = 0.10) -> None:
        super().__init__()
        self.encoder = nn.Sequential(nn.Linear(f_dim, hid), nn.SiLU(), nn.Dropout(drop), nn.Linear(hid, lat), nn.SiLU())
        self.decoder = nn.Sequential(nn.Linear(lat, hid), nn.SiLU(), nn.Linear(hid, f_dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.decoder(self.encoder(x))


def fit_cls(model: nn.Module, tr_x: np.ndarray, tr_y: np.ndarray, tr_w: np.ndarray, vf_x: np.ndarray, vf_y: np.ndarray, epochs: int = 12, lr: float = 1.6e-3, bs: int = 256) -> nn.Module:
    if len(tr_x) > 36000:
        tr_x, tr_y, tr_w = tr_x[-36000:], tr_y[-36000:], tr_w[-36000:]
    opt = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=2.5e-3)
    loss_fn = nn.CrossEntropyLoss(reduction="none")
    dl = DataLoader(TensorDataset(torch.from_numpy(tr_x), torch.from_numpy(tr_y), torch.from_numpy(tr_w)), batch_size=bs, shuffle=True)
    best_loss = float("inf")
    best_sd = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    vxt, vyt = torch.from_numpy(vf_x), torch.from_numpy(vf_y)
    eval_fn = nn.CrossEntropyLoss()
    for _ in range(epochs):
        model.train()
        for xb, yb, wb in dl:
            opt.zero_grad()
            l_vec = loss_fn(model(xb), yb)
            loss = torch.mean(l_vec * wb)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            opt.step()
        model.eval()
        with torch.no_grad():
            vl = float(eval_fn(model(vxt), vyt).item())
        if vl < best_loss:
            best_loss = vl
            best_sd = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
    model.load_state_dict(best_sd)
    model.eval()
    return model


def fit_temp(logits_vf: np.ndarray, y_vf_arr: np.ndarray) -> float:
    best_t, best_nll = 1.0, float("inf")
    z = logits_vf.astype(np.float64)
    for t in (0.65, 0.85, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0):
        zs = z / t
        zs = zs - np.max(zs, axis=1, keepdims=True)
        e = np.exp(zs)
        p = np.clip(e / np.sum(e, axis=1, keepdims=True), 1e-9, 1.0)
        nll = float(-np.mean(np.log(p[np.arange(len(y_vf_arr)), y_vf_arr])))
        if nll < best_nll:
            best_nll, best_t = nll, t
    return float(best_t)


def infer_logits(model: nn.Module, arr: np.ndarray, bs: int = 512) -> np.ndarray:
    model.eval()
    outs = []
    with torch.no_grad():
        for i in range(0, len(arr), bs):
            outs.append(model(torch.from_numpy(arr[i:i+bs])).cpu().numpy())
    return np.concatenate(outs, axis=0) if outs else np.zeros((0, 2), dtype=np.float32)


def probs_up(logits: np.ndarray, temp: float) -> np.ndarray:
    if len(logits) == 0:
        return np.zeros(0, dtype=np.float32)
    z = logits.astype(np.float64) / max(temp, 1e-6)
    z = z - np.max(z, axis=1, keepdims=True)
    e = np.exp(z)
    p = e / np.sum(e, axis=1, keepdims=True)
    return p[:, 1].astype(np.float32)


def export_npz(model: nn.Module, path: Path) -> None:
    sd = {k: v.detach().cpu().numpy().astype(np.float32) for k, v in model.state_dict().items()}
    np.savez_compressed(path, **sd)


mlp = fit_cls(ExportResMLP(in_dim), X_tr, y_tr, w_tr, X_vf, y_vf, epochs=12)
tcn = fit_cls(ExportCausalTCN(in_dim), S_tr, y_tr, w_tr, S_vf, y_vf, epochs=9)
gru = fit_cls(ExportGRU(in_dim), S_tr, y_tr, w_tr, S_vf, y_vf, epochs=9)

t_mlp = fit_temp(infer_logits(mlp, X_vf), y_vf)
t_tcn = fit_temp(infer_logits(tcn, S_vf), y_vf)
t_gru = fit_temp(infer_logits(gru, S_vf), y_vf)

dae_tr = X_tr[normal_tr] if normal_tr.sum() >= 80 else X_tr
dae = ExportDAE(in_dim)
opt_d = torch.optim.AdamW(dae.parameters(), lr=2e-3, weight_decay=1e-4)
dl_d = DataLoader(TensorDataset(torch.from_numpy(dae_tr)), batch_size=min(256, max(16, len(dae_tr))), shuffle=True)
best_d = float("inf")
best_d_sd = {k: v.detach().cpu().clone() for k, v in dae.state_dict().items()}
vf_t = torch.from_numpy(X_vf)
for _ in range(14):
    dae.train()
    for (xb,) in dl_d:
        opt_d.zero_grad()
        loss = torch.mean((dae(xb + 0.08 * torch.randn_like(xb)) - xb) ** 2)
        loss.backward()
        opt_d.step()
    dae.eval()
    with torch.no_grad():
        vl = float(torch.mean((dae(vf_t) - vf_t) ** 2).item())
    if vl < best_d:
        best_d, best_d_sd = vl, {k: v.detach().cpu().clone() for k, v in dae.state_dict().items()}
dae.load_state_dict(best_d_sd)
dae.eval()


def dae_mse(arr: np.ndarray) -> np.ndarray:
    out = []
    with torch.no_grad():
        for i in range(0, len(arr), 512):
            xt = torch.from_numpy(arr[i:i+512])
            out.append(torch.mean((dae(xt) - xt) ** 2, dim=1).cpu().numpy())
    return np.concatenate(out) if out else np.zeros(0, dtype=np.float32)


mse_vf = dae_mse(X_vf)
vf_sorted = np.sort(mse_vf)


def mse_to_cdf(arr: np.ndarray) -> np.ndarray:
    return (np.searchsorted(vf_sorted, dae_mse(arr), side="right") / max(1.0, float(len(vf_sorted)))).astype(np.float32)


export_npz(mlp, export_dir / "resmlp_weights.npz")
export_npz(tcn, export_dir / "causal_tcn_weights.npz")
export_npz(gru, export_dir / "gru_weights.npz")
export_npz(dae, export_dir / "dae_weights.npz")

export_meta = {
    "models": {
        "RESMLP": {"weights_file": "resmlp_weights.npz", "config": {"num_blocks": 2, "temperature": t_mlp}},
        "CAUSAL_TCN": {"weights_file": "causal_tcn_weights.npz", "config": {"levels": 3, "temperature": t_tcn}},
        "GRU": {"weights_file": "gru_weights.npz", "config": {"temperature": t_gru}},
        "DAE": {"weights_file": "dae_weights.npz", "config": {}, "p90_mse": float(np.percentile(mse_vf, 90)) if len(mse_vf) else 0.5, "p98_mse": float(np.percentile(mse_vf, 98)) if len(mse_vf) else 1.0},
    }
}
(export_dir / "neural_models_config.json").write_text(json.dumps(export_meta, indent=2), encoding="utf-8")

np.savez_compressed(
    out_path,
    mlp_vf=probs_up(infer_logits(mlp, X_vf), t_mlp), mlp_vs=probs_up(infer_logits(mlp, X_vs), t_mlp), mlp_ho=probs_up(infer_logits(mlp, X_ho), t_mlp),
    tcn_vf=probs_up(infer_logits(tcn, S_vf), t_tcn), tcn_vs=probs_up(infer_logits(tcn, S_vs), t_tcn), tcn_ho=probs_up(infer_logits(tcn, S_ho), t_tcn),
    gru_vf=probs_up(infer_logits(gru, S_vf), t_gru), gru_vs=probs_up(infer_logits(gru, S_vs), t_gru), gru_ho=probs_up(infer_logits(gru, S_ho), t_gru),
    dae_vf=mse_to_cdf(X_vf), dae_vs=mse_to_cdf(X_vs), dae_ho=mse_to_cdf(X_ho),
)
'''


def train_neural_suite_subprocess(
    mats: ScaledFeatureMatrices,
    df: pd.DataFrame,
    *,
    seq_len: int = 16,
    export_weights_dir: Path | str | None = None,
    sample_weight: np.ndarray | None = None,
) -> dict[str, Any]:
    """Train ResMLP, Causal1DTCN, GRU, and DAE cleanly in isolated neural venv."""
    if not NEURAL_VENV_PYTHON.exists():
        raise FileNotFoundError(f"Neural venv not found: {NEURAL_VENV_PYTHON}")

    m_tr = (df["split_v3"] == "TRAIN").to_numpy()
    m_vf = (df["split_v3"] == "VAL_FIT").to_numpy()
    m_vs = (df["split_v3"] == "VAL_SELECT").to_numpy()
    m_ho = (df["split_v3"] == "LOCKED_HOLDOUT").to_numpy()

    # Reconstruct full scaled matrix cleanly in df index order
    full_X = np.zeros((len(df), len(mats.feature_names)), dtype=np.float32)
    full_X[m_tr] = mats.X_train
    full_X[m_vf] = mats.X_val_fit
    full_X[m_vs] = mats.X_val_select
    full_X[m_ho] = mats.X_holdout

    seqs_all = _build_per_symbol_sequences(df, full_X, seq_len=seq_len)
    y_tr = df.loc[m_tr, "target_sign_up"].to_numpy(dtype=np.int64)
    y_vf = df.loc[m_vf, "target_sign_up"].to_numpy(dtype=np.int64)
    w_tr = (
        np.asarray(sample_weight, dtype=np.float32)
        if sample_weight is not None and len(sample_weight) == len(y_tr)
        else np.ones(len(y_tr), dtype=np.float32)
    )
    normal_tr = (df.loc[m_tr, "regime_v2"].astype(str) != "HIGH_VOLATILITY").to_numpy()

    with tempfile.TemporaryDirectory(prefix="jarvis_neural_evo_", ignore_cleanup_errors=True) as tmpdir:
        tmp = Path(tmpdir)
        in_npz = tmp / "neural_in.npz"
        out_npz = tmp / "neural_out.npz"
        script_file = tmp / "train_neural.py"
        if export_weights_dir is not None:
            exp_path = Path(export_weights_dir)
            exp_path.mkdir(parents=True, exist_ok=True)
            script_file.write_text(_EXPORTABLE_NEURAL_SUBPROCESS_SCRIPT, encoding="utf-8")
            cmd = [str(NEURAL_VENV_PYTHON), str(script_file), str(in_npz), str(out_npz), str(exp_path)]
        else:
            script_file.write_text(_NEURAL_SUBPROCESS_SCRIPT, encoding="utf-8")
            cmd = [str(NEURAL_VENV_PYTHON), str(script_file), str(in_npz), str(out_npz)]

        np.savez_compressed(
            in_npz,
            X_tr=mats.X_train,
            X_vf=mats.X_val_fit,
            X_vs=mats.X_val_select,
            X_ho=mats.X_holdout,
            y_tr=y_tr,
            y_vf=y_vf,
            w_tr=w_tr,
            normal_tr=normal_tr,
            S_tr=seqs_all[m_tr],
            S_vf=seqs_all[m_vf],
            S_vs=seqs_all[m_vs],
            S_ho=seqs_all[m_ho],
        )

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=600,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Neural training subprocess failed: {proc.stderr[-800:]}")

        with np.load(out_npz) as res:
            models = {
                "ResMLP_DirBin": {
                    "val_fit": _predict_binary_to_three_class(res["mlp_vf"]),
                    "val_select": _predict_binary_to_three_class(res["mlp_vs"]),
                    "holdout": _predict_binary_to_three_class(res["mlp_ho"]),
                },
                "Causal1DTCN_DirBin": {
                    "val_fit": _predict_binary_to_three_class(res["tcn_vf"]),
                    "val_select": _predict_binary_to_three_class(res["tcn_vs"]),
                    "holdout": _predict_binary_to_three_class(res["tcn_ho"]),
                },
                "GRUSeq_DirBin": {
                    "val_fit": _predict_binary_to_three_class(res["gru_vf"]),
                    "val_select": _predict_binary_to_three_class(res["gru_vs"]),
                    "holdout": _predict_binary_to_three_class(res["gru_ho"]),
                },
            }
            dae_scores = {
                "val_fit": np.array(res["dae_vf"], dtype=np.float64),
                "val_select": np.array(res["dae_vs"], dtype=np.float64),
                "holdout": np.array(res["dae_ho"], dtype=np.float64),
            }
        return {"models": models, "dae_anomaly": dae_scores}


def fit_meta_stacker_and_correctness_filter(
    model_outputs: dict[str, dict[str, np.ndarray]],
    df: pd.DataFrame,
    dae_scores: dict[str, np.ndarray] | None = None,
    *,
    random_state: int = 42,
    regime_conditioned: bool = False,
    fusion_mode: str = "logistic",
    specialist_meta: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fit primary probability stacker + secondary P(correct) meta-labeler STRICTLY on VAL_FIT."""
    import lightgbm as lgb

    model_names = sorted(model_outputs.keys())
    s_meta = specialist_meta or {}
    m_vf = df["split_v3"] == "VAL_FIT"
    m_vs = df["split_v3"] == "VAL_SELECT"
    m_ho = df["split_v3"] == "LOCKED_HOLDOUT"

    y_vf_up = df.loc[m_vf, "target_sign_up"].to_numpy(dtype=int)

    def _p_up_matrix(split_key: str) -> np.ndarray:
        cols = []
        for nm in model_names:
            p = model_outputs[nm][split_key]
            # Convert P(BUY) relative to (P(BUY)+P(SELL)) so 3-class & binary blend seamlessly
            denom = np.clip(p[:, 2] + p[:, 0], 1e-6, None)
            cols.append(p[:, 2] / denom)
        return np.column_stack(cols)

    P_vf = _p_up_matrix("val_fit")
    P_vs = _p_up_matrix("val_select")
    P_ho = _p_up_matrix("holdout")

    # Regularized logistic meta-stacker fitted ONLY on VAL_FIT
    stacker = LogisticRegression(C=0.25, max_iter=500, random_state=random_state)
    stacker.fit(P_vf, y_vf_up)
    # Compute per-expert strictly OOS VAL_FIT Brier & accuracy so every expert earns influence honestly
    n_models = max(1, len(model_names))
    expert_briers = np.array([float(np.mean((P_vf[:, i] - y_vf_up) ** 2)) for i in range(n_models)], dtype=float)
    expert_accs = np.array([float(np.mean((P_vf[:, i] >= 0.5).astype(int) == y_vf_up) * 100.0) for i in range(n_models)], dtype=float)
    b_shift = expert_briers - float(np.min(expert_briers))
    w_raw = np.exp(-25.0 * np.clip(b_shift, 0.0, 0.25))
    w_brier = w_raw / np.maximum(1e-12, float(np.sum(w_raw)))
    # Shrink toward uniform prior (0.80 earned Brier weight + 0.20 uniform stability floor)
    w_brier = 0.80 * w_brier + 0.20 * (1.0 / n_models)

    # Full correlation matrix & correlation-adjusted effective independent expert counts (ALL vs BASE_POOL)
    if n_models >= 2 and P_vf.shape[0] >= 30:
        stds = np.std(P_vf, axis=0)
        valid_cols = stds > 1e-8
        corr_full = np.eye(n_models, dtype=float)
        if int(valid_cols.sum()) >= 2:
            cm_v = np.corrcoef(P_vf[:, valid_cols], rowvar=False)
            cm_v = np.nan_to_num(cm_v, nan=0.0, posinf=0.0, neginf=0.0)
            k_v = cm_v.shape[0]
            eff_experts = float((k_v * k_v) / max(1e-9, float(np.sum(cm_v * cm_v))))
            idx_v = np.where(valid_cols)[0]
            for a_i, ia in enumerate(idx_v):
                for b_i, ib in enumerate(idx_v):
                    corr_full[ia, ib] = float(cm_v[a_i, b_i])
        else:
            eff_experts = 1.0
    else:
        corr_full = np.eye(n_models, dtype=float)
        eff_experts = float(n_models)

    base_idx = [i for i, nm in enumerate(model_names) if str((s_meta.get(nm) or {}).get("pathway_type", "BASE_POOL")) != "INDEPENDENT_ALPHA"]
    if len(base_idx) >= 2 and P_vf.shape[0] >= 30:
        cm_b = corr_full[np.ix_(base_idx, base_idx)]
        kb = len(base_idx)
        base_eff_experts = float((kb * kb) / max(1e-9, float(np.sum(cm_b * cm_b))))
    else:
        base_eff_experts = eff_experts

    # Leave-one-out marginal Brier contribution & correlation-aware orthogonal weights (STRICTLY VAL_FIT)
    pool_brier_all = float(np.mean((P_vf @ w_brier - y_vf_up) ** 2))
    marginal_contributions: dict[str, dict[str, Any]] = {}
    excluded_experts: list[str] = []
    active_orth_specialists: list[str] = []
    raw_orth = np.zeros(n_models, dtype=float)

    for i, nm in enumerate(model_names):
        meta_i = s_meta.get(nm) or {}
        ptype = str(meta_i.get("pathway_type", "BASE_POOL"))
        dom = str(meta_i.get("domain", "FULL_PANEL"))
        ref_cols = base_idx if (ptype == "INDEPENDENT_ALPHA" and base_idx) else [j for j in range(n_models) if j != i]
        abs_corrs = [abs(corr_full[i, j]) for j in ref_cols] if ref_cols else [0.0]
        mean_abs_corr = float(np.mean(abs_corrs))
        max_abs_corr = float(np.max(abs_corrs))
        orth_score = float(np.clip(1.0 - max_abs_corr, 0.0, 1.0))

        # Leave-one-out delta: positive => including expert i lowered VAL_FIT Brier!
        if n_models >= 2:
            w_loo = w_brier.copy()
            w_loo[i] = 0.0
            s_loo = float(np.sum(w_loo))
            if s_loo > 1e-12:
                w_loo /= s_loo
                loo_brier = float(np.mean((P_vf @ w_loo - y_vf_up) ** 2))
                loo_delta = loo_brier - pool_brier_all
            else:
                loo_delta = 0.0
        else:
            loo_delta = 0.0

        # Penalize negative-contribution or strictly uninformative experts honestly
        neg_contrib = (expert_briers[i] > 0.2512) and (loo_delta < -0.00005)
        weak_no_gain = (expert_briers[i] >= 0.2500) and (loo_delta <= 0.0)
        redundant_flag = max_abs_corr >= 0.85
        eff_dup = float(sum(max(0.0, abs(corr_full[i, j]) - 0.15) for j in range(n_models) if j != i))
        if neg_contrib:
            p_status = "EXCLUDED_NEGATIVE_CONTRIB"
            excluded_experts.append(nm)
            raw_orth[i] = 0.0
        elif ptype == "INDEPENDENT_ALPHA" and weak_no_gain:
            # Never let uncorrelated coin-flip/worse noise hijack blend weight!
            p_status = "EXCLUDED_NO_SKILL_GAIN"
            excluded_experts.append(nm)
            raw_orth[i] = 0.0
        else:
            skill = float(np.exp(-40.0 * np.clip(b_shift[i], 0.0, 0.25)))
            skill_mult = 0.20 if weak_no_gain else 1.0
            # Bounded mild redundancy penalty so uncorrelated weak specialists cannot steal >15-20%
            raw_orth[i] = skill * skill_mult / max(1.0, 1.0 + 0.35 * eff_dup)
            if ptype == "INDEPENDENT_ALPHA":
                if redundant_flag:
                    p_status = "DOWN_WEIGHTED_REDUNDANT"
                else:
                    p_status = "ACTIVE_ORTHOGONAL"
                    active_orth_specialists.append(nm)
            else:
                p_status = "DOWN_WEIGHTED_REDUNDANT" if (redundant_flag or weak_no_gain) else "ACTIVE_CORE"

        marginal_contributions[nm] = {
            "pathway_type": ptype,
            "domain": dom,
            "feature_count": int(meta_i.get("feature_count", 0) or 0),
            "val_fit_brier": round(float(expert_briers[i]), 5),
            "val_fit_acc_pct": round(float(expert_accs[i]), 2),
            "corr_to_base_mean": round(mean_abs_corr, 4),
            "corr_to_base_max": round(max_abs_corr, 4),
            "domain_orthogonality": round(orth_score, 4),
            "loo_brier_delta": round(float(loo_delta), 6),
            "participation_status": p_status,
        }

    if float(np.sum(raw_orth)) > 1e-12:
        w_orth = raw_orth / float(np.sum(raw_orth))
    else:
        w_orth = w_brier.copy()

    use_w_base = w_orth if fusion_mode == "orthogonal_specialist" else w_brier
    for i, nm in enumerate(model_names):
        marginal_contributions[nm]["weight"] = round(float(use_w_base[i]), 4)
        marginal_contributions[nm]["orth_weight"] = round(float(w_orth[i]), 4)

    expert_fusion_weights = {
        nm: {
            "weight": round(float(use_w_base[i]), 4),
            "orth_weight": round(float(w_orth[i]), 4),
            "val_fit_brier": round(float(expert_briers[i]), 5),
            "val_fit_acc_pct": round(float(expert_accs[i]), 2),
            "domain_orthogonality": marginal_contributions[nm]["domain_orthogonality"],
            "participation_status": marginal_contributions[nm]["participation_status"],
        }
        for i, nm in enumerate(model_names)
    }

    # Shrunk per-macro-regime expert reliability matrix strictly from VAL_FIT (n/(n+150) prior shrinkage)
    def _macro_regime_group(sub_df: pd.DataFrame) -> np.ndarray:
        n_sub = len(sub_df)
        out_g = np.full(n_sub, "SIDEWAYS", dtype=object)
        if "regime_v2" in sub_df.columns:
            reg_s = sub_df["regime_v2"].astype(str).to_numpy()
            out_g[np.isin(reg_s, ["TRENDING_BULL", "TRENDING_BEAR"])] = "DIRECTIONAL_TREND"
            out_g[reg_s == "HIGH_VOLATILITY"] = "VOL_SHOCK_BREAK"
        if "s23_trend_exhaustion_risk" in sub_df.columns:
            exh_v = pd.to_numeric(sub_df["s23_trend_exhaustion_risk"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            out_g[exh_v >= 1.1] = "EXHAUSTION_REVERSAL"
        if "s22_shock_z20" in sub_df.columns:
            sh_v = np.abs(pd.to_numeric(sub_df["s22_shock_z20"], errors="coerce").fillna(0.0).to_numpy(dtype=float))
            out_g[sh_v >= 2.0] = "VOL_SHOCK_BREAK"
        return out_g

    g_vf = _macro_regime_group(df.loc[m_vf])
    g_vs = _macro_regime_group(df.loc[m_vs])
    g_ho = _macro_regime_group(df.loc[m_ho])

    regime_expert_weights: dict[str, np.ndarray] = {}
    regime_expert_reliability: dict[str, dict[str, Any]] = {}
    active_mask_orth = (w_orth > 0.0).astype(float)
    for rg in ("DIRECTIONAL_TREND", "EXHAUSTION_REVERSAL", "VOL_SHOCK_BREAK", "SIDEWAYS"):
        gm = g_vf == rg
        n_g = int(gm.sum())
        if n_g >= 80:
            rb = np.array([float(np.mean((P_vf[gm, i] - y_vf_up[gm]) ** 2)) for i in range(n_models)], dtype=float)
            rw_raw = np.exp(-40.0 * np.clip(rb - float(np.min(rb)), 0.0, 0.25))
            if fusion_mode == "orthogonal_specialist":
                rw_raw = rw_raw * active_mask_orth
                for i in range(n_models):
                    eff_dup = float(sum(max(0.0, abs(corr_full[i, j]) - 0.15) for j in range(n_models) if j != i))
                    rw_raw[i] = rw_raw[i] / max(1.0, 1.0 + 0.35 * eff_dup)
            rw_norm = rw_raw / np.maximum(1e-12, float(np.sum(rw_raw))) if float(np.sum(rw_raw)) > 1e-12 else use_w_base
            shrink = n_g / (n_g + 150.0)
            w_reg = shrink * rw_norm + (1.0 - shrink) * use_w_base
            best_i = int(np.argmin(rb))
            regime_expert_weights[rg] = w_reg
            regime_expert_reliability[rg] = {
                "n_val_fit": n_g,
                "shrinkage_weight": round(shrink, 3),
                "best_expert": model_names[best_i],
                "best_brier": round(float(rb[best_i]), 5),
                "weights": {model_names[i]: round(float(w_reg[i]), 4) for i in range(n_models)},
            }
        else:
            regime_expert_weights[rg] = use_w_base
            regime_expert_reliability[rg] = {
                "n_val_fit": n_g,
                "shrinkage_weight": 0.0,
                "best_expert": model_names[int(np.argmin(expert_briers))],
                "best_brier": round(float(np.min(expert_briers)), 5),
                "weights": {model_names[i]: round(float(use_w_base[i]), 4) for i in range(n_models)},
            }

    best_overall_idx = int(np.argmin(expert_briers))
    best_expert_name = model_names[best_overall_idx]
    best_expert_reliability = {
        "name": best_expert_name,
        "val_fit_brier": round(float(expert_briers[best_overall_idx]), 5),
        "val_fit_acc_pct": round(float(expert_accs[best_overall_idx]), 2),
        "weight": round(float(use_w_base[best_overall_idx]), 4),
    }

    if fusion_mode in ("regime_specialist", "orthogonal_specialist"):
        def _apply_reg_blend(P_mat: np.ndarray, g_arr: np.ndarray) -> np.ndarray:
            out_p = np.zeros(len(P_mat), dtype=float)
            for rg_k, w_k in regime_expert_weights.items():
                mk = g_arr == rg_k
                if mk.any():
                    out_p[mk] = P_mat[mk] @ w_k
            return np.clip(out_p, 1e-4, 1.0 - 1e-4)

        raw_up_vf = _apply_reg_blend(P_vf, g_vf)
        raw_up_vs = _apply_reg_blend(P_vs, g_vs)
        raw_up_ho = _apply_reg_blend(P_ho, g_ho)
    elif fusion_mode == "brier_weighted":
        raw_up_vf = np.clip(P_vf @ w_brier, 1e-4, 1.0 - 1e-4)
        raw_up_vs = np.clip(P_vs @ w_brier, 1e-4, 1.0 - 1e-4)
        raw_up_ho = np.clip(P_ho @ w_brier, 1e-4, 1.0 - 1e-4)
    else:
        raw_up_vf = stacker.predict_proba(P_vf)[:, 1]
        raw_up_vs = stacker.predict_proba(P_vs)[:, 1]
        raw_up_ho = stacker.predict_proba(P_ho)[:, 1]

    if regime_conditioned and "regime_v2" in df.columns:
        def _reg_bucket(ser: pd.Series) -> np.ndarray:
            return np.where(ser.astype(str).str.upper().str.contains("TREND"), "TRENDING", "NON_TRENDING")

        b_vf = _reg_bucket(df.loc[m_vf, "regime_v2"])
        b_vs = _reg_bucket(df.loc[m_vs, "regime_v2"])
        b_ho = _reg_bucket(df.loc[m_ho, "regime_v2"])
        for bucket in ("TRENDING", "NON_TRENDING"):
            bm_vf = b_vf == bucket
            if int(bm_vf.sum()) >= 120 and int(y_vf_up[bm_vf].sum()) >= 15 and int((1 - y_vf_up[bm_vf]).sum()) >= 15:
                grp_stacker = LogisticRegression(C=0.20, max_iter=500, random_state=random_state + 17)
                grp_stacker.fit(P_vf[bm_vf], y_vf_up[bm_vf])
                raw_up_vf[bm_vf] = 0.65 * grp_stacker.predict_proba(P_vf[bm_vf])[:, 1] + 0.35 * raw_up_vf[bm_vf]
                bm_vs = b_vs == bucket
                if bm_vs.any():
                    raw_up_vs[bm_vs] = 0.65 * grp_stacker.predict_proba(P_vs[bm_vs])[:, 1] + 0.35 * raw_up_vs[bm_vs]
                bm_ho = b_ho == bucket
                if bm_ho.any():
                    raw_up_ho[bm_ho] = 0.65 * grp_stacker.predict_proba(P_ho[bm_ho])[:, 1] + 0.35 * raw_up_ho[bm_ho]

    # Calibrate via Isotonic Regression fitted on VAL_FIT (split CV 2 halves inside VAL_FIT to avoid overfit)
    n_vf = len(raw_up_vf)
    half = max(1, n_vf // 2)
    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.01, y_max=0.99)
    if half >= 40 and int(np.unique(y_vf_up[:half]).size) >= 2:
        iso.fit(raw_up_vf[:half], y_vf_up[:half])
        cal_up_vf = iso.transform(raw_up_vf)
        cal_up_vs = iso.transform(raw_up_vs)
        cal_up_ho = iso.transform(raw_up_ho)
    else:
        cal_up_vf = raw_up_vf
        cal_up_vs = raw_up_vs
        cal_up_ho = raw_up_ho

    # Secondary Meta-Labeler: predicts P(primary call is directionally right) on VAL_FIT second half
    meta_feats_cols = [
        "natr_14",
        "adx_norm_14",
        "volatility_ratio_14_50",
        "er_20",
        "chop_14",
        "htf_trend_dir",
        "rel_zscore_12",
        "mkt_dispersion_4",
    ]
    avail_meta = [c for c in meta_feats_cols if c in df.columns]

    def _build_meta_X(split_df: pd.DataFrame, P_mat: np.ndarray, p_up: np.ndarray, split_key: str) -> np.ndarray:
        conf = np.maximum(p_up, 1.0 - p_up)
        disagree = np.std(P_mat, axis=1)
        sign_agree = np.abs(np.mean(P_mat > 0.5, axis=1) - 0.5) * 2.0
        dae = dae_scores[split_key] if (dae_scores and split_key in dae_scores) else np.zeros(len(p_up))
        base = split_df[avail_meta].to_numpy(dtype=np.float64) if avail_meta else np.zeros((len(p_up), 0))
        base = np.nan_to_num(base, nan=0.0, posinf=0.0, neginf=0.0)
        return np.column_stack([conf, disagree, sign_agree, dae, base])

    X_meta_vf = _build_meta_X(df.loc[m_vf], P_vf, cal_up_vf, "val_fit")
    X_meta_vs = _build_meta_X(df.loc[m_vs], P_vs, cal_up_vs, "val_select")
    X_meta_ho = _build_meta_X(df.loc[m_ho], P_ho, cal_up_ho, "holdout")

    primary_dir_vf = (cal_up_vf >= 0.5).astype(int)
    y_correct_vf = (primary_dir_vf == y_vf_up).astype(int)

    # Fit meta-correctness ranker ONLY on VAL_FIT (strict out-of-sample from TRAIN)
    meta_clf = lgb.LGBMClassifier(
        objective="binary",
        n_estimators=120,
        learning_rate=0.03,
        max_depth=3,
        num_leaves=8,
        min_child_samples=60,
        reg_lambda=5.0,
        n_jobs=4,
        random_state=random_state + 99,
        verbose=-1,
    )
    if len(np.unique(y_correct_vf[half:])) >= 2 and len(y_correct_vf[half:]) >= 30:
        meta_clf.fit(X_meta_vf[half:], y_correct_vf[half:])
        p_corr_vf = meta_clf.predict_proba(X_meta_vf)[:, 1]
        p_corr_vs = meta_clf.predict_proba(X_meta_vs)[:, 1]
        p_corr_ho = meta_clf.predict_proba(X_meta_ho)[:, 1]
    else:
        p_corr_vf = np.full(len(X_meta_vf), 0.55)
        p_corr_vs = np.full(len(X_meta_vs), 0.55)
        p_corr_ho = np.full(len(X_meta_ho), 0.55)

    return {
        "model_names": model_names,
        "stack_weights": use_w_base.tolist() if fusion_mode in ("brier_weighted", "regime_specialist", "orthogonal_specialist") else stacker.coef_.ravel().tolist(),
        "fusion_mode": str(fusion_mode),
        "expert_fusion_weights": expert_fusion_weights,
        "effective_expert_count": round(eff_experts, 3),
        "base_pool_effective_expert_count": round(base_eff_experts, 3),
        "marginal_contributions": marginal_contributions,
        "active_orthogonal_specialists": active_orth_specialists,
        "excluded_experts": excluded_experts,
        "best_expert_name": best_expert_name,
        "best_expert_reliability": best_expert_reliability,
        "regime_expert_reliability": regime_expert_reliability,
        "regime_conditioned": bool(regime_conditioned),
        "probs": {
            "val_fit": _predict_binary_to_three_class(cal_up_vf),
            "val_select": _predict_binary_to_three_class(cal_up_vs),
            "holdout": _predict_binary_to_three_class(cal_up_ho),
        },
        "meta_correct_prob": {
            "val_fit": p_corr_vf,
            "val_select": p_corr_vs,
            "holdout": p_corr_ho,
        },
        "disagreement": {
            "val_fit": np.std(P_vf, axis=1),
            "val_select": np.std(P_vs, axis=1),
            "holdout": np.std(P_ho, axis=1),
        },
    }


def apply_dualmind_advisory_critique(
    df_split: pd.DataFrame,
    probas: np.ndarray,
    disagreement: np.ndarray | None = None,
    dae_anomaly: np.ndarray | None = None,
    *,
    max_disagreement: float = 0.14,
    max_anomaly: float = 0.96,
    veto_extreme_counter_htf: bool = True,
) -> tuple[np.ndarray, list[NeuralAdvisoryContext]]:
    """Run read-only DualMind advisory risk-veto simulation.

    STRICT GOVERNANCE: DualMind can only critique / suggest ABSTAIN (veto risky/conflicting
    setups); it NEVER approves trades, generates BUY/SELL opposite the quant signal, issues
    risk tokens, or submits orders.
    """
    keep_mask = np.ones(len(df_split), dtype=bool)
    p_buy = probas[:, 2]
    p_sell = probas[:, 0]
    side_buy = p_buy >= p_sell
    dis = disagreement if disagreement is not None else np.zeros(len(df_split))
    anom = dae_anomaly if dae_anomaly is not None else np.zeros(len(df_split))

    htf_dir = df_split["htf_trend_dir"].to_numpy(dtype=float) if "htf_trend_dir" in df_split.columns else np.zeros(len(df_split))
    vol_ratio = df_split["volatility_ratio_14_50"].to_numpy(dtype=float) if "volatility_ratio_14_50" in df_split.columns else np.ones(len(df_split))

    sample_advisories: list[NeuralAdvisoryContext] = []
    for i in range(len(df_split)):
        veto_reason = "NONE"
        abstained = False
        if anom[i] > max_anomaly:
            abstained = True
            veto_reason = "OOD_OR_DATA_FAULT"
        elif dis[i] > max_disagreement:
            abstained = True
            veto_reason = "ENSEMBLE_DISAGREEMENT"
        elif vol_ratio[i] >= 2.2:
            abstained = True
            veto_reason = "EXTREME_VOLATILITY_SPIKE"
        elif veto_extreme_counter_htf and ((side_buy[i] and htf_dir[i] < -0.5) or ((not side_buy[i]) and htf_dir[i] > 0.5)):
            abstained = True
            veto_reason = "DUALMIND_HTF_CONFLICT"

        if abstained:
            keep_mask[i] = False

        if i < 5:
            row = df_split.iloc[i]
            action_str = "ABSTAIN" if abstained else ("BUY" if side_buy[i] else "SELL")
            conf_val = float(max(p_buy[i], p_sell[i]))
            sample_advisories.append(
                NeuralAdvisoryContext(
                    prediction_id=f"dm_adv_{i}",
                    instrument=str(row.get("canonical_symbol", "UNKNOWN")),
                    market=str(row.get("market", "UNKNOWN")),
                    timeframe=str(row.get("timeframe", "1h")),
                    neural_action=action_str,
                    abstained=abstained,
                    abstention_reason=veto_reason,
                    calibrated_confidence=round(min(1.0, max(0.0, conf_val)), 4),
                    model_disagreement=round(min(1.0, max(0.0, float(dis[i]))), 4),
                    anomaly_score=round(min(1.0, max(0.0, float(anom[i]))), 4),
                    regime=str(row.get("regime_v2", "UNKNOWN")),
                    feature_schema_version="FEATURES-v3.0.0",
                )
            )
    return keep_mask, sample_advisories
