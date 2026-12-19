"""Zero-Pickle Pure-NumPy Neural Inference Engine (NI-07+).

Executes trained NI-04/NI-05/NI-06 neural models (`ResMLP`, `CausalTCN`,
`CompactGRU`, `CompactLSTM`, `DenoisingAutoencoder`) deterministically in
Python 3.12+ and Python 3.14+ using only NumPy (`allow_pickle=False`), without
requiring PyTorch or ONNX Runtime inside production JARVIS environments.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np


def _sigmoid(x: np.ndarray) -> np.ndarray:
    x_c = np.clip(x, -60.0, 60.0)
    return 1.0 / (1.0 + np.exp(-x_c))


def _silu(x: np.ndarray) -> np.ndarray:
    return x * _sigmoid(x)


def _layer_norm(x: np.ndarray, weight: np.ndarray, bias: np.ndarray, eps: float = 1e-5) -> np.ndarray:
    mean = np.mean(x, axis=-1, keepdims=True)
    var = np.var(x, axis=-1, keepdims=True)
    return ((x - mean) / np.sqrt(var + eps)) * weight + bias


def _linear(x: np.ndarray, weight: np.ndarray, bias: np.ndarray) -> np.ndarray:
    return x @ weight.T + bias


def softmax_with_temperature(logits: np.ndarray, temperature: float = 1.0) -> np.ndarray:
    z = np.asarray(logits, dtype=np.float64) / max(float(temperature), 1e-6)
    z = z - np.max(z, axis=-1, keepdims=True)
    e = np.exp(z)
    return e / np.sum(e, axis=-1, keepdims=True)


def load_safe_npz_weights(weights_path: Path | str) -> dict[str, np.ndarray]:
    """Load strictly non-pickled numeric weight tensors from `.npz`."""
    p = Path(weights_path)
    with np.load(p, allow_pickle=False) as archive:
        return {k: np.asarray(archive[k], dtype=np.float32) for k in archive.files}


def _causal_conv1d(x_b_c_t: np.ndarray, weight: np.ndarray, bias: np.ndarray, *, dilation: int) -> np.ndarray:
    """Strictly causal 1D convolution with left-zero-padding only."""
    b_sz, in_ch, seq_len = x_b_c_t.shape
    out_ch, w_in, k_sz = weight.shape
    if w_in != in_ch:
        raise ValueError(f"Conv1d channel mismatch: input {in_ch} vs weight {w_in}")
    pad = (k_sz - 1) * dilation
    if pad > 0:
        padded = np.pad(x_b_c_t, ((0, 0), (0, 0), (pad, 0)), mode="constant", constant_values=0.0)
    else:
        padded = x_b_c_t

    out = np.broadcast_to(bias.reshape(1, out_ch, 1), (b_sz, out_ch, seq_len)).copy()
    for k_idx in range(k_sz):
        start = k_idx * dilation
        sl = padded[:, :, start : start + seq_len]  # (B, in_ch, T)
        w_k = weight[:, :, k_idx]  # (out_ch, in_ch)
        out += np.einsum("oi,bit->bot", w_k, sl)
    return out


class PureNumPyNeuralModel:
    """Zero-pickle pure-NumPy executor for validated NI architectures."""

    SUPPORTED_ARCHITECTURES = frozenset({"RESMLP", "CAUSAL_TCN", "GRU", "LSTM", "DAE"})

    def __init__(self, *, architecture: str, weights: dict[str, np.ndarray], config: dict[str, Any]) -> None:
        self.architecture = str(architecture).upper()
        if self.architecture not in self.SUPPORTED_ARCHITECTURES:
            raise ValueError(f"Unsupported architecture '{self.architecture}'")
        self.weights = weights
        self.config = dict(config)
        self.temperature = float(self.config.get("temperature", 1.0))

    @classmethod
    def from_npz(cls, *, architecture: str, weights_path: Path | str, config: dict[str, Any]) -> "PureNumPyNeuralModel":
        return cls(architecture=architecture, weights=load_safe_npz_weights(weights_path), config=config)

    def forward_raw(self, x: np.ndarray) -> np.ndarray:
        arr = np.asarray(x, dtype=np.float32)
        if not np.isfinite(arr).all():
            raise ValueError("Input tensor contains non-finite NaN or Inf values.")
        if self.architecture == "RESMLP":
            return self._forward_resmlp(arr)
        if self.architecture == "CAUSAL_TCN":
            return self._forward_tcn(arr)
        if self.architecture == "LSTM":
            return self._forward_lstm(arr)
        if self.architecture == "GRU":
            return self._forward_gru(arr)
        if self.architecture == "DAE":
            return self._forward_dae_reconstruction(arr)
        raise ValueError(f"Unsupported architecture '{self.architecture}'")

    def predict_proba(self, x: np.ndarray) -> np.ndarray:
        if self.architecture == "DAE":
            raise TypeError("DAE produces reconstruction error scores via score_anomaly(), not class probabilities.")
        logits = self.forward_raw(x)
        return softmax_with_temperature(logits, self.temperature)

    def score_anomaly(self, x: np.ndarray) -> np.ndarray:
        if self.architecture != "DAE":
            raise TypeError(f"Architecture '{self.architecture}' does not compute reconstruction anomaly scores.")
        arr = np.asarray(x, dtype=np.float32)
        if arr.ndim == 1:
            arr = arr[None, :]
        rec = self._forward_dae_reconstruction(arr)
        return np.mean((rec - arr) ** 2, axis=-1).astype(float)

    def _forward_resmlp(self, x: np.ndarray) -> np.ndarray:
        if x.ndim == 1:
            x = x[None, :]
        w = self.weights
        h = _silu(_linear(x, w["in_proj.0.weight"], w["in_proj.0.bias"]))
        n_blocks = int(self.config.get("num_blocks", 2))
        for idx in range(n_blocks):
            prefix = f"blocks.{idx}"
            z = _layer_norm(h, w[f"{prefix}.norm.weight"], w[f"{prefix}.norm.bias"])
            z = _silu(_linear(z, w[f"{prefix}.fc1.weight"], w[f"{prefix}.fc1.bias"]))
            z = _linear(z, w[f"{prefix}.fc2.weight"], w[f"{prefix}.fc2.bias"])
            h = h + z
        h = _layer_norm(h, w["out_norm.weight"], w["out_norm.bias"])
        return _linear(h, w["cls_head.weight"], w["cls_head.bias"])

    def _forward_tcn(self, x: np.ndarray) -> np.ndarray:
        if x.ndim == 2:
            x = x[None, :, :]
        w = self.weights
        levels = int(self.config.get("levels", 3))
        h = np.transpose(x, (0, 2, 1))  # (B, F, T)
        for lvl in range(levels):
            dil = 2**lvl
            prefix = f"network.{lvl}"
            y = _silu(_causal_conv1d(h, w[f"{prefix}.conv1.weight"], w[f"{prefix}.conv1.bias"], dilation=dil))
            y = _silu(_causal_conv1d(y, w[f"{prefix}.conv2.weight"], w[f"{prefix}.conv2.bias"], dilation=dil))
            if f"{prefix}.res.weight" in w:
                res = _causal_conv1d(h, w[f"{prefix}.res.weight"], w[f"{prefix}.res.bias"], dilation=1)
            else:
                res = h
            h = y + res
        last = h[:, :, -1]  # (B, C)
        last = _layer_norm(last, w["norm.weight"], w["norm.bias"])
        return _linear(last, w["cls_head.weight"], w["cls_head.bias"])

    def _forward_lstm(self, x: np.ndarray) -> np.ndarray:
        if x.ndim == 2:
            x = x[None, :, :]
        w = self.weights
        b_sz, t_len, _ = x.shape
        w_ih = w["rnn.weight_ih_l0"]
        w_hh = w["rnn.weight_hh_l0"]
        b_ih = w["rnn.bias_ih_l0"]
        b_hh = w["rnn.bias_hh_l0"]
        hid = w_hh.shape[1]

        h_t = np.zeros((b_sz, hid), dtype=np.float32)
        c_t = np.zeros((b_sz, hid), dtype=np.float32)
        x_proj = x @ w_ih.T + (b_ih + b_hh)
        for t in range(t_len):
            gates = x_proj[:, t, :] + (h_t @ w_hh.T)
            i_g = _sigmoid(gates[:, :hid])
            f_g = _sigmoid(gates[:, hid : 2 * hid])
            g_g = np.tanh(gates[:, 2 * hid : 3 * hid])
            o_g = _sigmoid(gates[:, 3 * hid :])
            c_t = f_g * c_t + i_g * g_g
            h_t = o_g * np.tanh(c_t)

        last = _layer_norm(h_t, w["norm.weight"], w["norm.bias"])
        return _linear(last, w["cls_head.weight"], w["cls_head.bias"])

    def _forward_gru(self, x: np.ndarray) -> np.ndarray:
        if x.ndim == 2:
            x = x[None, :, :]
        w = self.weights
        b_sz, t_len, _ = x.shape
        w_ih = w["rnn.weight_ih_l0"]
        w_hh = w["rnn.weight_hh_l0"]
        b_ih = w["rnn.bias_ih_l0"]
        b_hh = w["rnn.bias_hh_l0"]
        hid = w_hh.shape[1]

        h_t = np.zeros((b_sz, hid), dtype=np.float32)
        x_proj = x @ w_ih.T + b_ih
        for t in range(t_len):
            gx = x_proj[:, t, :]
            gh = h_t @ w_hh.T + b_hh
            r_g = _sigmoid(gx[:, :hid] + gh[:, :hid])
            z_g = _sigmoid(gx[:, hid : 2 * hid] + gh[:, hid : 2 * hid])
            n_g = np.tanh(gx[:, 2 * hid :] + r_g * gh[:, 2 * hid :])
            h_t = (1.0 - z_g) * n_g + z_g * h_t

        last = _layer_norm(h_t, w["norm.weight"], w["norm.bias"])
        return _linear(last, w["cls_head.weight"], w["cls_head.bias"])

    def _forward_dae_reconstruction(self, x: np.ndarray) -> np.ndarray:
        if x.ndim == 1:
            x = x[None, :]
        w = self.weights
        z = _silu(_linear(x, w["encoder.0.weight"], w["encoder.0.bias"]))
        z = _silu(_linear(z, w["encoder.3.weight"], w["encoder.3.bias"]))
        h = _silu(_linear(z, w["decoder.0.weight"], w["decoder.0.bias"]))
        return _linear(h, w["decoder.2.weight"], w["decoder.2.bias"])


def apply_linear_calibrator(probas: np.ndarray, *, coef: np.ndarray, intercept: np.ndarray) -> np.ndarray:
    """Apply saved multinomial logistic recalibrator over log-probabilities."""
    z = np.log(np.clip(np.asarray(probas, dtype=np.float64), 1e-6, 1.0))
    logits = z @ np.asarray(coef, dtype=np.float64).T + np.asarray(intercept, dtype=np.float64)
    logits = logits - np.max(logits, axis=-1, keepdims=True)
    e = np.exp(logits)
    return e / np.sum(e, axis=-1, keepdims=True)
