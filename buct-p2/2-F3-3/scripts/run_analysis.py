#!/usr/bin/env python3
"""Evidence-first statistical analysis runner. See SKILL.md for the protocol."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import platform
import re
import sqlite3
import sys
import traceback
from collections import defaultdict
from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
from itertools import combinations
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import scipy as sp
from scipy import stats

VERSION = "1.2.0"
BOOT = 1000
SRC = "__source_row"


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe(root: Path, rel) -> Path:
    if not rel:
        raise ValueError("data.path 缺失")
    p = (root / Path(str(rel))).resolve()
    p.relative_to(root.resolve())
    return p


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(text))


def _version(mod, dist):
    try:
        return str(mod.__version__)
    except Exception:
        try:
            return str(importlib_metadata.version(dist))
        except Exception:
            return "unavailable"


def _jsonable(o):
    if o is None or isinstance(o, (str, bool)):
        return o
    if isinstance(o, np.bool_):
        return bool(o)
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        v = float(o)
        return v if math.isfinite(v) else None
    if o is pd.NA or o is pd.NaT:
        return None
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return [_jsonable(v) for v in o.tolist()]
    return str(o)


def _holm(pvals):
    idx = [i for i, p in enumerate(pvals) if p is not None and np.isfinite(p)]
    if not idx:
        return [None] * len(pvals)
    order = sorted(idx, key=lambda i: pvals[i])
    m, out, running = len(order), [None] * len(pvals), 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * float(pvals[i])))
        out[i] = running
    return out


def _shapiro(v):
    v = np.asarray(v, dtype=float)
    n = v.size
    if n < 3:
        return None
    if n > 5000:
        v = v[np.linspace(0, n - 1, 5000).astype(int)]
    try:
        return float(stats.shapiro(v).pvalue)
    except Exception:
        return None


def _levene(groups):
    if len(groups) < 2 or any(len(g) < 2 for g in groups):
        return None
    try:
        return float(stats.levene(*groups, center="median").pvalue)
    except Exception:
        return None


def _describe(v, unit=None):
    v = np.asarray(v, dtype=float)
    n = int(v.size)
    if n == 0:
        return {"n": 0, "unit": unit}
    q1, q3 = np.quantile(v, [0.25, 0.75])
    return {
        "n": n, "unit": unit, "mean": float(np.mean(v)),
        "sd": float(np.std(v, ddof=1)) if n > 1 else None,
        "median": float(np.median(v)), "q1": float(q1), "q3": float(q3),
        "iqr": float(q3 - q1), "min": float(np.min(v)), "max": float(np.max(v)),
        "skew": float(stats.skew(v, bias=False)) if n > 2 else None,
        "kurtosis_excess": float(stats.kurtosis(v, bias=False)) if n > 3 else None,
    }


def _boot_ci(arrays, fn, seed, alpha, B=BOOT):
    rng = np.random.default_rng(int(seed))
    vals = []
    for _ in range(B):
        samples = [rng.choice(x, len(x), replace=True) for x in arrays]
        try:
            v = fn(*samples)
        except Exception:
            continue
        if v is not None and np.isfinite(v):
            vals.append(float(v))
    if len(vals) < max(20, B // 20):
        return [None, None]
    return [float(np.percentile(vals, 100 * alpha / 2)),
            float(np.percentile(vals, 100 * (1 - alpha / 2)))]


def _boot_paired_rows(x, y, fn, seed, alpha, B=BOOT):
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if x.shape != y.shape:
        raise ValueError("配对自助法要求 x 与 y 等长")
    n = x.size
    if n < 2:
        return [None, None]
    rng = np.random.default_rng(int(seed))
    vals = []
    for _ in range(B):
        idx = rng.integers(0, n, n)
        try:
            v = fn(x[idx], y[idx])
        except Exception:
            continue
        if v is not None and np.isfinite(v):
            vals.append(float(v))
    if len(vals) < max(20, B // 20):
        return [None, None]
    return [float(np.percentile(vals, 100 * alpha / 2)),
            float(np.percentile(vals, 100 * (1 - alpha / 2)))]


def _boot_rows(arr, fn, seed, alpha, B=BOOT):
    return _boot_ci([arr], lambda z: fn(z), seed, alpha, B)


def _mean_diff_ci(x, y, equal_var, alpha):
    x, y = np.asarray(x, float), np.asarray(y, float)
    nx, ny = len(x), len(y)
    mx, my = float(x.mean()), float(y.mean())
    vx, vy = float(x.var(ddof=1)), float(y.var(ddof=1))
    if equal_var:
        if nx + ny - 2 <= 0:
            return [None, None], None
        sp2 = ((nx - 1) * vx + (ny - 1) * vy) / (nx + ny - 2)
        se = math.sqrt(max(0.0, sp2) * (1 / nx + 1 / ny))
        df = nx + ny - 2
    else:
        a, b = vx / nx, vy / ny
        se = math.sqrt(a + b)
        den = (a * a) / (nx - 1) + (b * b) / (ny - 1)
        df = (a + b) ** 2 / den if den > 0 else nx + ny - 2
    if se <= 0:
        return [None, None], float(df)
    crit = float(stats.t.ppf(1 - alpha / 2, df))
    d = mx - my
    return [d - crit * se, d + crit * se], float(df)


def _hedges_g(x, y, alpha):
    x, y = np.asarray(x, float), np.asarray(y, float)
    nx, ny = len(x), len(y)
    vx, vy = float(x.var(ddof=1)), float(y.var(ddof=1))
    if nx + ny - 2 <= 0:
        return None, [None, None]
    sp = math.sqrt(max(0.0, ((nx - 1) * vx + (ny - 1) * vy) / (nx + ny - 2)))
    if sp <= 0:
        return None, [None, None]
    d = (float(x.mean()) - float(y.mean())) / sp
    j = 1 - 3 / (4 * (nx + ny) - 9)
    g = j * d
    se = math.sqrt((nx + ny) / (nx * ny) + g * g / (2 * (nx + ny)))
    z = float(stats.norm.ppf(1 - alpha / 2))
    return float(g), [float(g - z * se), float(g + z * se)]


def _rbc(x, y):
    U = stats.mannwhitneyu(x, y, alternative="two-sided").statistic
    return float(2 * U / (len(x) * len(y)) - 1)


def _paired_rbc(a, b):
    d = np.asarray(a, float) - np.asarray(b, float)
    nz = d[d != 0]
    if len(nz) == 0:
        return None
    r = stats.rankdata(np.abs(nz))
    return float((r[nz > 0].sum() - r[nz < 0].sum()) / r.sum())


def _welch_anova(groups):
    ns = np.array([len(g) for g in groups], float)
    means = np.array([g.mean() for g in groups], float)
    vars_ = np.array([g.var(ddof=1) for g in groups], float)
    k = len(groups)
    if k < 2 or np.any(vars_ <= 0):
        return None
    w = ns / vars_
    W = w.sum()
    mw = (w * means).sum() / W
    A = (w * (means - mw) ** 2).sum() / (k - 1)
    tmp = (((1 - w / W) ** 2) / (ns - 1)).sum()
    if tmp <= 0:
        return None
    B = 1 + 2 * (k - 2) / (k * k - 1) * tmp
    df2 = (k * k - 1) / (3 * tmp)
    F = A / B
    return float(F), float(k - 1), float(df2), float(stats.f.sf(F, k - 1, df2))


def _eta2(groups):
    allv = np.concatenate([np.asarray(g, float) for g in groups])
    gm = allv.mean()
    ssb = sum(len(g) * (np.mean(g) - gm) ** 2 for g in groups)
    sst = ((allv - gm) ** 2).sum()
    return None if sst <= 0 else float(ssb / sst)


def _eps2(groups):
    k, n = len(groups), sum(len(g) for g in groups)
    den = n - k
    if den <= 0:
        return None
    H = stats.kruskal(*groups).statistic
    return float(max(0.0, (H - k + 1) / den))


def _iqr_out_count(v):
    v = np.asarray(v, float)
    if v.size < 4:
        return 0
    q1, q3 = np.quantile(v, [0.25, 0.75])
    iqr = float(q3 - q1)
    if iqr <= 0:
        return 0
    return int(((v < q1 - 1.5 * iqr) | (v > q3 + 1.5 * iqr)).sum())


def _audit(df):
    n = len(df)
    miss = df.isna().sum()
    outliers = {}
    for c in df.columns:
        if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c]):
            s = pd.to_numeric(df[c], errors="coerce").dropna().to_numpy(float)
            if s.size >= 4:
                q1, q3 = np.quantile(s, [0.25, 0.75])
                iqr = float(q3 - q1)
                if iqr > 0:
                    lo, hi = float(q1 - 1.5 * iqr), float(q3 + 1.5 * iqr)
                    outliers[str(c)] = {
                        "lower": lo, "upper": hi,
                        "n_outside": int(((s < lo) | (s > hi)).sum()),
                    }
                else:
                    outliers[str(c)] = {"lower": float(q1), "upper": float(q3),
                                        "n_outside": 0}
    return {
        "rows": int(n), "columns": int(len(df.columns)),
        "dtypes": {str(c): str(df[c].dtype) for c in df.columns},
        "missing": {str(c): {"n": int(miss[c]),
                             "pct": float(miss[c] / n) if n else 0.0}
                    for c in df.columns},
        "duplicates_exact": int(df.duplicated().sum()),
        "outliers_iqr": outliers,
    }


def _write_artifacts(sub, missing_rows, outlier_rows, out, idx, aid):
    d = out / "cleaning"
    d.mkdir(parents=True, exist_ok=True)
    base = f"{idx:02d}_{_slug(aid)}"
    tab = d / f"{base}_clean.csv"
    sub.to_csv(tab, index=False)
    ex_rows = [{"source_row": int(r), "reason": "missing_value"} for r in missing_rows]
    ex_rows += [{"source_row": int(r), "reason": "iqr_outlier"} for r in outlier_rows]
    ex = d / f"{base}_excluded.csv"
    pd.DataFrame(ex_rows, columns=["source_row", "reason"]).to_csv(ex, index=False)
    return {
        "cleaned_table": {"path": str(tab.relative_to(out)), "rows": int(len(sub)),
                          "sha256": _sha(tab)},
        "exclusions": {"path": str(ex.relative_to(out)), "rows": int(len(ex_rows)),
                       "sha256": _sha(ex)},
    }


def _analysis_data(df, a, numeric=(), categorical=(), outlier_col=None,
                   out=None, idx=0, aid="", derived=None):
    if SRC not in df.columns:
        raise ValueError(f"内部缺少源行号列 {SRC}")
    numeric, categorical = list(numeric), list(categorical)
    cols = list(dict.fromkeys(numeric + categorical))
    absent = [c for c in cols if c not in df.columns]
    if absent:
        raise ValueError("缺少字段: " + ", ".join(map(str, absent)))
    sub = df[[SRC] + cols].copy()
    coerced = {}
    for c in numeric:
        before = int(sub[c].isna().sum())
        conv = pd.to_numeric(sub[c], errors="coerce")
        coerced[c] = max(0, int(conv.isna().sum()) - before)
        sub[c] = conv
    for c in categorical:
        sub[c] = sub[c].astype("string")
    if derived:
        for name, fn in derived.items():
            if name in sub.columns:
                raise ValueError(f"派生列名冲突: {name}")
            sub[name] = fn(sub)
    pol = str(a.get("outlier", "retain"))
    if pol not in ("retain", "exclude_iqr"):
        raise ValueError("outlier 仅支持 retain 或 exclude_iqr")
    if pol == "exclude_iqr" and (not outlier_col or outlier_col not in sub.columns):
        raise ValueError("该分析未定义可排除的异常值变量，不能使用 exclude_iqr")
    n_selected = len(sub)
    miss = sub[cols].isna().sum().to_dict()
    miss_mask = sub[cols].isna().any(axis=1)
    missing_rows = sub.loc[miss_mask, SRC].astype(int).tolist()
    sub = sub.loc[~miss_mask].copy()
    rec = {
        "n_input": int(len(df)), "n_selected": int(n_selected),
        "n_complete": int(len(sub)),
        "n_excluded_missing": int(len(missing_rows)),
        "missing_by_column": {str(c): int(miss[c]) for c in cols},
        "coerced_to_missing": {str(k): int(v) for k, v in coerced.items()},
        "outlier_policy": pol, "outlier_variable": outlier_col,
        "outliers_removed": 0,
    }
    outlier_rows = []
    if outlier_col and pol == "exclude_iqr" and len(sub) >= 4:
        s = sub[outlier_col].to_numpy(float)
        q1, q3 = np.quantile(s, [0.25, 0.75])
        iqr = float(q3 - q1)
        if iqr > 0:
            lo, hi = float(q1 - 1.5 * iqr), float(q3 + 1.5 * iqr)
            mask = (s >= lo) & (s <= hi)
            outlier_rows = sub.loc[~mask, SRC].astype(int).tolist()
            sub = sub.loc[mask].copy()
            rec["outliers_removed"] = int(len(outlier_rows))
            rec["outlier_bounds"] = [lo, hi]
    rec["n_analyzed"] = int(len(sub))
    sub = sub.reset_index(drop=True)
    if out is not None:
        rec["artifacts"] = _write_artifacts(
            sub, missing_rows, outlier_rows, out, idx, aid)
    return sub, rec


def _fig_error(res, exc):
    res["figure"] = None
    res["figure_error"] = f"{type(exc).__name__}: {exc}"
    res.setdefault("limitations", []).append(
        "图表生成失败，数值结果保留；请检查 Matplotlib 与字体环境。")
    if res.get("status") == "completed":
        res["status"] = "partial"


def _two_group(x, y, lx, ly, alpha, seed, unit=None):
    x, y = np.asarray(x, float), np.asarray(y, float)
    nx, ny = len(x), len(y)
    base = {"groups": [lx, ly], "n": {lx: nx, ly: ny}}
    if nx < 3 or ny < 3:
        return {**base, "status": "partial", "method": "insufficient_n",
                "test": {"p_value": None}, "effect": None, "assumptions": {},
                "limitations": ["每组完整观测不足 3 个。"]}
    mx, my = float(x.mean()), float(y.mean())
    vx, vy = float(x.var(ddof=1)), float(y.var(ddof=1))
    p1, p2 = _shapiro(x), _shapiro(y)
    lev = _levene([x, y])
    normal_ok = p1 is not None and p2 is not None and p1 >= alpha and p2 >= alpha
    clt = min(nx, ny) >= 30
    if vx == 0 and vy == 0:
        return {**base, "status": "partial", "method": "zero_variance",
                "test": {"p_value": None},
                "effect": {"mean_difference": {"estimate": mx - my, "ci": [None, None],
                                               "unit": unit}},
                "assumptions": {"shapiro_p": {lx: p1, ly: p2}, "levene_p": lev},
                "limitations": ["两组方差均为零，无法进行常规推断。"]}
    parametric = normal_ok or clt
    equal_var = lev is not None and lev >= alpha
    assumptions = {
        "shapiro_p": {lx: p1, ly: p2}, "levene_p": lev,
        "normality_decision": "normal" if normal_ok else (
            "large-sample CLT" if clt else "non-normal"),
        "variance_decision": "equal" if equal_var else "unequal/unknown",
    }
    if parametric:
        method = "Student t" if equal_var else "Welch t"
        tt = stats.ttest_ind(x, y, equal_var=equal_var)
        ci, df = _mean_diff_ci(x, y, equal_var, alpha)
        g, gci = _hedges_g(x, y, alpha)
        return {
            **base, "status": "completed", "method": method,
            "assumptions": assumptions,
            "test": {"name": method, "statistic": float(tt.statistic), "df": df,
                     "p_value": float(tt.pvalue), "alternative": "two-sided"},
            "effect": {
                "mean_difference": {"estimate": mx - my, "ci": ci, "unit": unit,
                                    "direction": f"{lx} minus {ly}"},
                "standardized": {"name": "Hedges g", "estimate": g, "ci": gci,
                                 "definition": "(mean first - mean second) / pooled SD, small-sample corrected"},
            },
        }
    U, p = stats.mannwhitneyu(x, y, alternative="two-sided")
    rbc = _rbc(x, y)
    rci = _boot_ci([x, y], _rbc, seed, alpha)
    md = float(np.median(x) - np.median(y))
    mci = _boot_ci([x, y], lambda u, v: np.median(u) - np.median(v),
                   seed + 17, alpha)
    return {
        **base, "status": "completed", "method": "Mann-Whitney U",
        "assumptions": assumptions,
        "test": {"name": "Mann-Whitney U", "statistic": float(U),
                 "p_value": float(p), "alternative": "two-sided"},
        "effect": {
            "median_difference": {"estimate": md, "ci": mci, "unit": unit,
                                  "direction": f"{lx} minus {ly}"},
            "rank_biserial": {"estimate": rbc, "ci": rci,
                              "definition": "positive means the first group tends to have larger values"},
        },
    }


def _multi(groups, labels, alpha, seed, unit=None):
    k, ns = len(groups), [len(g) for g in groups]
    base = {"groups": [{"label": l, "n": n, "summary": _describe(g, unit)}
                       for l, g, n in zip(labels, groups, ns)]}
    if k < 2 or any(n < 1 for n in ns):
        raise ValueError("多组比较需要至少两个组且每组至少 1 个完整观测")
    if any(n < 2 for n in ns):
        return {**base, "status": "partial", "method": "insufficient_n",
                "omnibus": {"p_value": None}, "effect": None,
                "assumptions": {}, "pairwise": [], "pairwise_multiplicity": None,
                "limitations": ["存在完整观测少于 2 的组，无法进行常规多组推断。"]}
    allv = np.concatenate(groups)
    if np.all(allv == allv[0]):
        return {**base, "status": "partial", "method": "zero_variance",
                "omnibus": {"p_value": None},
                "effect": {"eta_squared": {"estimate": 0.0, "ci": [None, None]}},
                "assumptions": {}, "pairwise": [],
                "pairwise_multiplicity": None,
                "limitations": ["所有观测相同，无法进行常规推断。"]}
    sps = [_shapiro(g) for g in groups]
    lev = _levene(groups)
    vs = [float(np.var(g, ddof=1)) for g in groups]
    normal_ok = all(p is not None and p >= alpha for p in sps)
    clt = min(ns) >= 30
    parametric = normal_ok or clt
    variance_ok = lev is not None and lev >= alpha and all(v > 0 for v in vs)
    if parametric and variance_ok:
        method = "One-way ANOVA"
    elif parametric and all(v > 0 for v in vs):
        method = "Welch ANOVA"
    else:
        method = "Kruskal-Wallis"
    assumptions = {
        "shapiro_p": {l: p for l, p in zip(labels, sps)}, "levene_p": lev,
        "normality_decision": "normal" if normal_ok else (
            "large-sample CLT" if clt else "non-normal"),
        "variance_decision": "equal" if variance_ok else "unequal/unknown",
    }
    limitations, fallback = [], False
    if any(n < 3 for n in ns):
        limitations.append("存在完整观测少于 3 的组，部分假设诊断或两两比较受限。")
    omnibus = {"name": method, "statistic": None, "df": None, "p_value": None}
    effect = None
    if method == "One-way ANOVA":
        grand = allv.mean()
        ssb = sum(len(g) * (g.mean() - grand) ** 2 for g in groups)
        ssw = sum(((g - g.mean()) ** 2).sum() for g in groups)
        dfb, dfw = k - 1, sum(ns) - k
        if ssw <= 0:
            method = "variance_zero"
            effect = {"eta_squared": {"estimate": 1.0 if ssb > 0 else 0.0,
                                      "ci": [None, None]}}
            limitations.append("组内变异为零，常规 ANOVA 推断不可用。")
        else:
            F = (ssb / dfb) / (ssw / dfw)
            omnibus = {"name": method, "statistic": float(F), "df": [dfb, dfw],
                       "p_value": float(stats.f.sf(F, dfb, dfw))}
            effect = {"eta_squared": {"estimate": float(ssb / (ssb + ssw)),
                                      "ci": _boot_ci(groups, _eta2, seed + 11, alpha)}}
    elif method == "Welch ANOVA":
        wa = _welch_anova(groups)
        if wa is None:
            method, fallback = "Kruskal-Wallis", True
            limitations.append("Welch ANOVA 无法计算，改用 Kruskal-Wallis。")
        else:
            F, df1, df2, p = wa
            omnibus = {"name": method, "statistic": F, "df": [df1, df2],
                       "p_value": p}
            effect = {"eta_squared": {
                "estimate": _eta2(groups),
                "ci": _boot_ci(groups, _eta2, seed + 11, alpha),
                "note": "方差不等时作为描述性解释比例"}}
    if method == "Kruskal-Wallis":
        try:
            H, p = stats.kruskal(*groups)
        except Exception as exc:
            raise ValueError(f"Kruskal-Wallis 无法执行: {exc}")
        omnibus = {"name": method, "statistic": float(H), "df": k - 1,
                   "p_value": float(p)}
        effect = {"epsilon_squared": {
            "estimate": _eps2(groups),
            "ci": _boot_ci(groups, _eps2, seed + 11, alpha)}}
    pairwise = []
    if k <= 6:
        for j, (i1, i2) in enumerate(combinations(range(k), 2)):
            pairwise.append(_two_group(
                groups[i1], groups[i2], labels[i1], labels[i2], alpha,
                seed + 101 + j * 13, unit))
        pa = _holm([x.get("test", {}).get("p_value") for x in pairwise])
        for pr, p_adj in zip(pairwise, pa):
            pr["p_holm"] = p_adj
    else:
        limitations.append("组数大于 6，未自动展开全部两两比较。")
    status = "partial" if (any(n < 3 for n in ns) or method == "variance_zero"
                           or fallback) else "completed"
    return {**base, "status": status, "method": method,
            "assumptions": assumptions, "omnibus": omnibus, "effect": effect,
            "pairwise": pairwise,
            "pairwise_multiplicity": {"method": "Holm", "n": len(pairwise)},
            "limitations": limitations}


def _paired(df, a, alpha, seed, fig_path, fig_rel, out, idx, aid, unit=None):
    idc, xc, yc = a.get("id"), a.get("x"), a.get("y")
    if not all([idc, xc, yc]):
        raise ValueError("配对分析需要 id、x、y")
    if idc not in df.columns:
        raise ValueError(f"缺少配对键字段: {idc}")
    raw_ids = df[idc].dropna().astype("string")
    if raw_ids.duplicated().any():
        raise ValueError(f"配对键 {idc} 存在重复值，需先人工确认配对关系")
    derived = {"__pair_diff": lambda s: s[xc].astype(float) - s[yc].astype(float)}
    sub, rec = _analysis_data(
        df, a, numeric=(xc, yc), categorical=(idc,), outlier_col="__pair_diff",
        derived=derived, out=out, idx=idx, aid=aid)
    if sub[idc].duplicated().any():
        raise ValueError(f"配对键 {idc} 存在重复值，需先人工确认配对关系")
    if len(sub) < 3:
        return {"status": "partial", "method": "insufficient_n",
                "test": {"p_value": None}, "effect": None, "cleaning": rec,
                "limitations": ["完整配对不足 3 对。"]}
    x, y = sub[xc].to_numpy(float), sub[yc].to_numpy(float)
    d = x - y
    sd_d = float(np.std(d, ddof=1))
    p_sh = _shapiro(d)
    res = {"n_pairs": int(len(d)), "cleaning": rec,
           "difference_summary": _describe(d, unit),
           "assumptions": {"shapiro_p": {"difference": p_sh}}}
    if sd_d == 0:
        res.update({
            "status": "partial", "method": "zero_variance",
            "test": {"p_value": None},
            "effect": {"mean_difference": {"estimate": float(d.mean()),
                                           "ci": [None, None], "unit": unit}},
            "limitations": ["配对差值方差为零，无法进行常规推断。"]})
        return res
    parametric = (p_sh is not None and p_sh >= alpha) or len(d) >= 30
    method = "Paired t" if parametric else "Wilcoxon signed-rank"
    res["method"] = method
    res["assumptions"]["normality_decision"] = (
        "normal" if (p_sh is not None and p_sh >= alpha)
        else ("large-sample CLT" if len(d) >= 30 else "non-normal"))
    if parametric:
        tt = stats.ttest_rel(x, y)
        se = sd_d / math.sqrt(len(d))
        crit = float(stats.t.ppf(1 - alpha / 2, len(d) - 1))
        md = float(d.mean())
        dz = md / sd_d
        dz_ci = _boot_paired_rows(
            x, y,
            lambda u, v: None if np.std(u - v, ddof=1) == 0
            else float(np.mean(u - v) / np.std(u - v, ddof=1)),
            seed, alpha)
        res["test"] = {"name": method, "statistic": float(tt.statistic),
                       "df": int(len(d) - 1), "p_value": float(tt.pvalue),
                       "alternative": "two-sided"}
        res["effect"] = {
            "mean_difference": {"estimate": md,
                                "ci": [md - crit * se, md + crit * se],
                                "unit": unit, "direction": f"{xc} minus {yc}"},
            "standardized": {"name": "Cohen dz", "estimate": float(dz),
                             "ci": dz_ci},
        }
    else:
        w = stats.wilcoxon(d, alternative="two-sided", zero_method="wilcox")
        rbc = _paired_rbc(x, y)
        rci = _boot_paired_rows(x, y, _paired_rbc, seed, alpha)
        md = float(np.median(d))
        mci = _boot_paired_rows(x, y, lambda u, v: float(np.median(u - v)),
                                seed + 17, alpha)
        res["test"] = {"name": method, "statistic": float(w.statistic),
                       "p_value": float(w.pvalue), "alternative": "two-sided"}
        res["effect"] = {
            "median_difference": {"estimate": md, "ci": mci, "unit": unit,
                                  "direction": f"{xc} minus {yc}"},
            "matched_rank_biserial": {"estimate": rbc, "ci": rci},
        }
    res["status"] = "completed"
    try:
        _hist_figure(d, fig_path, xc + " minus " + yc)
        res["figure"] = fig_rel
    except Exception as exc:
        _fig_error(res, exc)
    return res


def _corr_stat(a, b, method):
    if np.std(a) == 0 or np.std(b) == 0:
        return None
    return float(stats.pearsonr(a, b).statistic if method == "pearson"
                 else stats.spearmanr(a, b).statistic)


def _correlate(df, a, alpha, seed, fig_path, fig_rel, out, idx, aid):
    xc, yc = a.get("x"), a.get("y")
    if not xc or not yc:
        raise ValueError("相关分析需要 x、y")
    sub, rec = _analysis_data(df, a, numeric=(xc, yc), out=out, idx=idx, aid=aid)
    if len(sub) < 3:
        return {"status": "partial", "method": "insufficient_n",
                "test": {"p_value": None}, "effect": None, "cleaning": rec,
                "limitations": ["完整观测不足 3 个。"]}
    x, y = sub[xc].to_numpy(float), sub[yc].to_numpy(float)
    if np.ptp(x) == 0 or np.ptp(y) == 0:
        return {"status": "partial", "method": "constant_variable",
                "test": {"p_value": None}, "effect": None, "cleaning": rec,
                "assumptions": {"constant": {xc: bool(np.ptp(x) == 0),
                                             yc: bool(np.ptp(y) == 0)}},
                "limitations": ["至少一个变量为常量，相关系数和 p 值不可定义。"]}
    p1, p2 = _shapiro(x), _shapiro(y)
    outx, outy = _iqr_out_count(x), _iqr_out_count(y)
    normal_ok = p1 is not None and p2 is not None and p1 >= alpha and p2 >= alpha
    choice = str(a.get("method", "auto")).lower()
    if choice not in ("auto", "pearson", "spearman"):
        raise ValueError("correlate.method 仅支持 auto、pearson 或 spearman")
    if choice == "auto":
        use_pearson = normal_ok and outx == 0 and outy == 0
        reason = ("both margins approximately normal and no IQR outliers"
                  if use_pearson
                  else "normality check rejected or IQR outliers present; use rank correlation")
    else:
        use_pearson = choice == "pearson"
        reason = "explicitly requested"
    method = "Pearson" if use_pearson else "Spearman"
    pr = stats.pearsonr(x, y)
    sr = stats.spearmanr(x, y)
    test = pr if use_pearson else sr
    r = float(test.statistic)
    p = float(test.pvalue)
    key = "pearson_r" if use_pearson else "spearman_rho"
    ci = _boot_paired_rows(
        x, y,
        lambda u, v: _corr_stat(u, v, "pearson" if use_pearson else "spearman"),
        seed, alpha)
    res = {
        "status": "completed", "method": method, "cleaning": rec,
        "assumptions": {
            "shapiro_p": {xc: p1, yc: p2},
            "normality_decision": "normal" if normal_ok else "non-normal",
            "iqr_outliers": {xc: outx, yc: outy},
            "method_reason": reason,
            "linearity": "Pearson requires an approximately linear relation; inspect the scatter plot."
            if use_pearson
            else "Spearman estimates monotonic association; direction from sign of rho.",
        },
        "diagnostics": {
            "pearson_r": float(pr.statistic), "pearson_p": float(pr.pvalue),
            "spearman_rho": float(sr.statistic), "spearman_p": float(sr.pvalue),
        },
        "test": {"name": method + " correlation", "statistic": r, "p_value": p},
        "effect": {key: {"estimate": r, "ci": ci, "unit": None}},
    }
    limitations = []
    if choice == "pearson" and not (normal_ok and outx == 0 and outy == 0):
        limitations.append("显式指定 Pearson，但正态性或 IQR 异常检查未通过；结果仅作有条件的参数相关解释。")
    if len(x) < 10:
        limitations.append("有效样本少于 10，相关系数与自助法区间不稳定。")
    if ci[0] is None or ci[1] is None:
        limitations.append("自助法未能稳定估计相关系数区间。")
    if limitations:
        res["limitations"] = limitations
        if choice == "pearson" or ci[0] is None or ci[1] is None:
            res["status"] = "partial"
    try:
        _scatter_figure(x, y, xc, yc, fig_path)
        res["figure"] = fig_rel
    except Exception as exc:
        _fig_error(res, exc)
    return res


def _cramers_v_pairs(z):
    tab = pd.crosstab(pd.Series(z[:, 0]), pd.Series(z[:, 1]))
    if min(tab.shape) < 2:
        return None
    chi2 = stats.chi2_contingency(tab, correction=False)[0]
    n = tab.values.sum()
    if n <= 0:
        return None
    return float(math.sqrt(chi2 / (n * (min(tab.shape) - 1))))


def _associate(df, a, alpha, seed, out, idx, aid):
    ac, bc = a.get("x"), a.get("y")
    if not ac or not bc:
        raise ValueError("关联分析需要 x、y")
    sub, rec = _analysis_data(df, a, categorical=(ac, bc), out=out, idx=idx, aid=aid)
    if len(sub) < 2:
        return {"status": "partial", "cleaning": rec,
                "test": {"p_value": None}, "effect": None,
                "limitations": ["分类关联分析有效观测不足。"]}
    obs = pd.crosstab(sub[ac], sub[bc])
    if min(obs.shape) < 2:
        return {"status": "partial", "cleaning": rec,
                "test": {"p_value": None}, "effect": None,
                "table_shape": [int(obs.shape[0]), int(obs.shape[1])],
                "limitations": ["列联表退化，至少需要两个行水平和两个列水平。"]}
    chi2, p_chi, dof, exp = stats.chi2_contingency(obs, correction=False)
    n = int(obs.values.sum())
    v = float(math.sqrt(chi2 / (n * (min(obs.shape) - 1)))) if n > 0 else None
    arr = sub[[ac, bc]].to_numpy(dtype=str)
    vci = _boot_rows(arr, _cramers_v_pairs, seed, alpha)
    limitations = []
    status = "completed"
    low = float((exp < 5).mean())
    if obs.shape == (2, 2) and (exp < 5).any():
        odds, p_fisher = stats.fisher_exact(obs.to_numpy())
        test = {"name": "Fisher exact", "statistic": float(odds),
                "p_value": float(p_fisher),
                "reason": "2x2 table has an expected count below 5"}
    else:
        test = {"name": "Chi-square", "statistic": float(chi2), "df": int(dof),
                "p_value": float(p_chi)}
        if low > 0.2 or (exp < 1).any():
            status = "partial"
            limitations.append("列联表稀疏：期望频数小于 5 的单元格比例超过 20% 或存在期望频数小于 1，卡方近似可能不可靠。")
    if vci[0] is None or vci[1] is None:
        status = "partial"
        limitations.append("自助法未能稳定估计 Cramér's V 区间。")
    return {"status": status, "cleaning": rec, "test": test,
            "table_shape": [int(obs.shape[0]), int(obs.shape[1])],
            "sparsity": {"min_expected": float(exp.min()),
                         "expected_lt5_fraction": low},
            "effect": {"cramers_v": {"estimate": v, "ci": vci}},
            "limitations": limitations}


def _frequencies(df, a, out, idx, aid):
    col = a.get("column") or a.get("outcome")
    if not col or col not in df.columns:
        raise ValueError("频数分析需要有效列名")
    topn = int(a.get("top", 50))
    if topn < 1:
        raise ValueError("frequencies.top 必须为正整数")
    sub, rec = _analysis_data(df, a, categorical=(col,), out=out, idx=idx, aid=aid)
    vc = sub[col].dropna().astype(str).value_counts()
    counts = [{"value": str(k), "n": int(v)} for k, v in vc.head(topn).items()]
    return {"status": "completed", "cleaning": rec, "counts": counts,
            "n_distinct_values": int(len(vc)),
            "other_n": int(vc.iloc[topn:].sum()) if len(vc) > topn else 0}


def _hist_figure(v, path, xlabel):
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.hist(np.asarray(v, float), bins="auto", color="#4C78A8", edgecolor="white")
    ax.set_xlabel(str(xlabel))
    ax.set_ylabel("Count")
    ax.set_title(str(xlabel))
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def _box_figure(groups, labels, path, ylabel, title):
    fig, ax = plt.subplots(figsize=(6.5, 4))
    try:
        ax.boxplot(groups, tick_labels=labels)
    except TypeError:
        ax.boxplot(groups, labels=labels)
    rng = np.random.default_rng(7)
    for i, arr in enumerate(groups):
        x = i + 1 + rng.uniform(-0.06, 0.06, len(arr))
        ax.scatter(x, arr, s=12, alpha=0.45, color="#F58518")
    ax.set_ylabel(str(ylabel))
    ax.set_title(str(title))
    ax.tick_params(axis="x", rotation=20)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def _scatter_figure(x, y, xc, yc, path):
    fig, ax = plt.subplots(figsize=(5.5, 4.5))
    ax.scatter(x, y, s=18, alpha=0.7, color="#4C78A8")
    ax.set_xlabel(str(xc))
    ax.set_ylabel(str(yc))
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def _dispatch(df, a, idx, alpha, seed, units, out):
    if not isinstance(a, dict):
        raise ValueError("analysis 必须是对象")
    typ = str(a.get("type", "describe"))
    aid = str(a.get("id", f"a{idx + 1}"))
    fig_dir = out / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)
    fig_name = f"{idx:02d}_{_slug(aid)}.png"
    fig_path, fig_rel = fig_dir / fig_name, f"figures/{fig_name}"
    base = {"id": aid, "type": typ, "family": a.get("family")}
    if typ == "describe":
        outcome, group = a.get("outcome"), a.get("group")
        if not outcome:
            raise ValueError("describe 需要 outcome")
        unit = units.get(outcome)
        if group:
            sub, rec = _analysis_data(
                df, a, numeric=(outcome,), categorical=(group,),
                outlier_col=outcome, out=out, idx=idx, aid=aid)
            levels = sorted(sub[group].dropna().astype(str).unique())
            groups = [sub.loc[sub[group] == lv, outcome].to_numpy(float)
                      for lv in levels]
            summ = {"overall": _describe(sub[outcome].to_numpy(float), unit),
                    "by_group": [{"label": lv, "summary": _describe(g, unit)}
                                 for lv, g in zip(levels, groups)]}
            res = {**base, "status": "completed", "unit": unit, "summary": summ,
                   "cleaning": rec, "figure": None}
            if len(groups) >= 2:
                try:
                    _box_figure(groups, levels, fig_path, outcome,
                                f"{outcome} by {group}")
                    res["figure"] = fig_rel
                except Exception as exc:
                    _fig_error(res, exc)
            return res
        sub, rec = _analysis_data(df, a, numeric=(outcome,),
                                  outlier_col=outcome, out=out, idx=idx, aid=aid)
        vals = sub[outcome].to_numpy(float)
        res = {**base, "status": "completed", "unit": unit,
               "summary": _describe(vals, unit), "cleaning": rec, "figure": None}
        try:
            _hist_figure(vals, fig_path, outcome)
            res["figure"] = fig_rel
        except Exception as exc:
            _fig_error(res, exc)
        return res
    if typ == "frequencies":
        return {**base, **_frequencies(df, a, out, idx, aid)}
    if typ == "compare":
        outcome, group = a.get("outcome"), a.get("group")
        if not outcome or not group:
            raise ValueError("compare 需要 outcome 与 group")
        unit = units.get(outcome)
        sub, rec = _analysis_data(
            df, a, numeric=(outcome,), categorical=(group,),
            outlier_col=outcome, out=out, idx=idx, aid=aid)
        if a.get("labels") is not None:
            labels = [str(x) for x in a["labels"]]
            if len(set(labels)) != len(labels):
                raise ValueError("labels 中存在重复标签")
            missing = [l for l in labels if (sub[group] == l).sum() == 0]
            if missing:
                raise ValueError("labels 在有效数据中不存在: " + ", ".join(missing))
        else:
            labels = sorted(sub[group].dropna().astype(str).unique().tolist())
        groups = [sub.loc[sub[group] == l, outcome].to_numpy(float)
                  for l in labels]
        if len(groups) == 2:
            res = _two_group(groups[0], groups[1], labels[0], labels[1],
                             alpha, seed + idx * 1009, unit)
        elif len(groups) > 2:
            res = _multi(groups, labels, alpha, seed + idx * 1009, unit)
        else:
            raise ValueError("compare 至少需要两个有效组")
        res.update({**base, "cleaning": rec, "unit": unit, "figure": None})
        try:
            _box_figure(groups, labels, fig_path, outcome, f"{outcome} by {group}")
            res["figure"] = fig_rel
        except Exception as exc:
            _fig_error(res, exc)
        return res
    if typ == "paired":
        unit = a.get("unit") or units.get(a.get("x")) or units.get(a.get("y"))
        res = _paired(df, a, alpha, seed + idx * 1009, fig_path, fig_rel,
                      out, idx, aid, unit)
        res.update(base)
        res["unit"] = unit
        return res
    if typ == "correlate":
        res = _correlate(df, a, alpha, seed + idx * 1009, fig_path, fig_rel,
                         out, idx, aid)
        res.update(base)
        return res
    if typ == "associate":
        res = _associate(df, a, alpha, seed + idx * 1009, out, idx, aid)
        res.update(base)
        return res
    raise ValueError(f"不支持的 analysis.type: {typ}")


def _load_data(spec, root: Path):
    if not isinstance(spec, dict):
        raise ValueError("plan.data 必须是对象")
    fmt = str(spec.get("format", "")).lower()
    p = _safe(root, spec.get("path"))
    if not p.exists():
        raise FileNotFoundError(str(p))
    if fmt == "sqlite" or (not fmt and p.suffix.lower() in (".db", ".sqlite", ".sqlite3")):
        q = spec.get("query")
        if not isinstance(q, str) or not re.match(r"^\s*(SELECT|WITH)\b", q, re.I):
            raise ValueError("SQLite 仅允许 SELECT/WITH 只读查询")
        q = q.strip()
        if ";" in q.rstrip(";").strip():
            raise ValueError("SQLite 查询只能包含单条语句")
        con = sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)
        try:
            con.execute("PRAGMA query_only=ON")
            df = pd.read_sql_query(q, con)
        finally:
            con.close()
        return df, {"path": str(p), "kind": "sqlite", "sha256": _sha(p), "query": q}
    fmt = "csv" if not fmt else fmt
    if fmt not in ("csv", "tsv"):
        raise ValueError("仅支持 csv、tsv 或 sqlite 数据")
    opts = dict(spec.get("read") or {})
    allowed = {"sep", "delimiter", "dtype", "na_values", "encoding",
               "keep_default_na", "decimal", "thousands"}
    unknown = set(opts) - allowed
    if unknown:
        raise ValueError("read 中存在不支持的选项: " + ", ".join(sorted(unknown)))
    if "delimiter" in opts:
        if "sep" in opts:
            raise ValueError("sep 与 delimiter 不能同时指定")
        opts["sep"] = opts.pop("delimiter")
    if "sep" not in opts:
        opts["sep"] = "\t" if fmt == "tsv" else ","
    opts.setdefault("encoding", "utf-8-sig")
    return pd.read_csv(p, **opts), {"path": str(p), "kind": fmt, "sha256": _sha(p)}


def _primary_p(an):
    for key in ("test", "omnibus"):
        t = an.get(key)
        if isinstance(t, dict) and t.get("p_value") is not None:
            return float(t["p_value"])
    return None


def _add_unique(lst, x):
    if x and x not in lst:
        lst.append(str(x))


def _write(path: Path, result: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_jsonable(result), ensure_ascii=False, indent=2),
                    encoding="utf-8")


def _runtime(script_path: Path):
    return {
        "python": sys.version, "platform": platform.platform(),
        "numpy": _version(np, "numpy"), "pandas": _version(pd, "pandas"),
        "scipy": _version(sp, "scipy"),
        "matplotlib": _version(matplotlib, "matplotlib"),
        "script_sha256": _sha(script_path),
    }


def _coverage_spec(raw):
    if raw is None or raw == []:
        return None
    if not isinstance(raw, list):
        raise ValueError("task_coverage 必须是数组")
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"task_coverage[{i}] 必须是对象")
        step = item.get("task_step")
        if not isinstance(step, str) or not step.strip():
            raise ValueError(f"task_coverage[{i}].task_step 不能为空")
        analyses = item.get("analyses")
        if (not isinstance(analyses, list) or not analyses
                or not all(isinstance(x, str) and x.strip() for x in analyses)):
            raise ValueError(f"task_coverage[{i}].analyses 必须是非空字符串数组")
        out.append({"task_step": step.strip(),
                    "source": str(item.get("source", "")),
                    "analyses": [x.strip() for x in analyses]})
    return out


def main():
    ap = argparse.ArgumentParser(description="Evidence-first statistical analysis runner")
    ap.add_argument("--plan", default="/app/work/analysis_plan.json")
    ap.add_argument("--input", default="/input")
    ap.add_argument("--work", default="/app/work")
    ap.add_argument("--out", default="/app/output")
    args = ap.parse_args()
    input_root = Path(args.input).resolve()
    out = Path(args.out).resolve()
    work = Path(args.work).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    plan_path = Path(args.plan).resolve()
    script_path = Path(__file__).resolve()
    case_id = "unknown"
    result = None
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        if not isinstance(plan, dict):
            raise ValueError("analysis_plan.json 顶层必须是对象")
        if plan.get("missing_policy", "complete_case") != "complete_case":
            raise ValueError("当前脚本仅支持 missing_policy=complete_case")
        case_meta = {}
        cm_path = input_root / "case.json"
        if cm_path.exists():
            try:
                case_meta = json.loads(cm_path.read_text(encoding="utf-8"))
            except Exception:
                case_meta = {}
        case_id = str(plan.get("case_id") or case_meta.get("case_id")
                      or case_meta.get("id") or "unknown")
        alpha = float(plan.get("alpha", 0.05))
        if not (0 < alpha < 1):
            raise ValueError("alpha 必须在 (0,1)")
        threshold = float(plan.get("missing_max_fraction", 0.5))
        if not (0 <= threshold <= 1):
            raise ValueError("missing_max_fraction 必须在 [0,1]")
        seed = int(plan.get("seed", 20261222))
        units = plan.get("units") or {}
        if not isinstance(units, dict):
            raise ValueError("units 必须是对象")
        assumptions = plan.get("assumptions") or []
        extra_manual = plan.get("manual_confirmation") or []
        if not isinstance(assumptions, list) or not isinstance(extra_manual, list):
            raise ValueError("assumptions 与 manual_confirmation 必须是数组")
        plan_analyses = plan.get("analyses")
        if not isinstance(plan_analyses, list) or not plan_analyses:
            raise ValueError("analyses 必须是非空数组")
        task_coverage = _coverage_spec(plan.get("task_coverage"))
        analysis_ids = []
        for i, a in enumerate(plan_analyses):
            aid = str(a.get("id", f"a{i + 1}")) if isinstance(a, dict) else f"a{i + 1}"
            if isinstance(a, dict) and not a.get("id"):
                a["id"] = aid
            analysis_ids.append(aid)
        if len(set(analysis_ids)) != len(analysis_ids):
            raise ValueError("analyses.id 必须唯一")
        df_raw, data_source = _load_data(plan.get("data"), input_root)
        if SRC in df_raw.columns:
            raise ValueError(f"输入数据含保留列名 {SRC}，无法固化原始源行号")
        audit = _audit(df_raw)
        df_work = df_raw.copy()
        df_work.insert(0, SRC, np.arange(len(df_work)) + 1)
        snap_dir = out / "cleaning"
        snap_dir.mkdir(parents=True, exist_ok=True)
        snap_path = snap_dir / "original_snapshot.csv"
        df_work.to_csv(snap_path, index=False)
        snapshot_info = {"path": str(snap_path.relative_to(out)),
                         "rows": int(len(df_work)), "sha256": _sha(snap_path)}
        dedupe_spec = plan.get("dedupe") or {}
        mode = str(dedupe_spec.get("mode", "none"))
        if mode not in ("none", "exact", "keys"):
            raise ValueError("dedupe.mode 仅支持 none/exact/keys")
        dedupe_info = {"mode": mode, "rows_before": int(len(df_work)),
                       "rows_after": int(len(df_work)), "removed": 0}
        removed_rows = []
        if mode == "exact":
            content = [c for c in df_work.columns if c != SRC]
            mask = df_work.duplicated(subset=content, keep="first")
            removed_rows = df_work.loc[mask, SRC].astype(int).tolist()
            df_work = df_work.loc[~mask].copy()
        elif mode == "keys":
            keys = dedupe_spec.get("keys")
            if not isinstance(keys, list) or not keys:
                raise ValueError("dedupe.keys 不能为空")
            absent = [k for k in keys if k not in df_work.columns]
            if absent:
                raise ValueError("dedupe.keys 不存在: " + ", ".join(map(str, absent)))
            mask = df_work.duplicated(subset=keys, keep="first")
            removed_rows = df_work.loc[mask, SRC].astype(int).tolist()
            df_work = df_work.loc[~mask].copy()
            dedupe_info["keys"] = keys
        df_work = df_work.reset_index(drop=True)
        dedupe_info.update({"rows_after": int(len(df_work)),
                            "removed": int(len(removed_rows))})
        if removed_rows:
            ded_path = snap_dir / "dedupe_removed.csv"
            pd.DataFrame({"source_row": removed_rows,
                          "reason": f"duplicate_{mode}"}).to_csv(ded_path, index=False)
            dedupe_info["removed_source_rows"] = {
                "path": str(ded_path.relative_to(out)),
                "rows": int(len(removed_rows)), "sha256": _sha(ded_path)}
            dedupe_info["removed_source_rows_preview"] = removed_rows[:20]
        inputs = [data_source,
                  {"path": str(plan_path), "sha256": _sha(plan_path),
                   "role": "analysis_plan"},
                  {"path": str(script_path), "sha256": _sha(script_path),
                   "role": "analysis_script"}]
        for rel, role in (("case.json", "case_meta"), ("task.md", "task")):
            p = input_root / rel
            if p.exists():
                inputs.append({"path": str(p), "sha256": _sha(p), "role": role})
        analyses, errors, limitations, manual = [], [], [], []
        for i, a in enumerate(plan_analyses):
            aid = analysis_ids[i]
            try:
                an = _dispatch(df_work, a, i, alpha, seed, units, out)
            except Exception as exc:
                errors.append({"analysis_id": str(aid), "stage": "analysis",
                               "message": str(exc)})
                an = {"id": str(aid),
                      "type": a.get("type") if isinstance(a, dict) else None,
                      "status": "failed", "error": str(exc)}
            if an.get("figure_error"):
                errors.append({"analysis_id": str(aid), "stage": "figure",
                               "message": an["figure_error"]})
            c = an.get("cleaning") or {}
            n0 = c.get("n_selected", c.get("n_input", 0)) or 0
            nmiss = c.get("n_excluded_missing", c.get("n_missing", 0)) or 0
            if n0 > 0 and nmiss / n0 > threshold:
                frac = nmiss / n0
                _add_unique(limitations, f"分析 {aid} 完整案例排除比例 {frac:.3f} 超过阈值 {threshold}，缺失机制需确认。")
                _add_unique(manual, f"分析 {aid} 排除 {nmiss}/{n0} 个缺失记录，请确认缺失机制与结论稳健性。")
                an.setdefault("limitations", []).append("完整案例排除比例超过计划阈值。")
                an["missing_flag"] = {"excluded_fraction": frac, "threshold": threshold}
                if an.get("status") == "completed":
                    an["status"] = "partial"
            analyses.append(an)
        fam = defaultdict(list)
        for an in analyses:
            if an.get("family") and an.get("status") != "failed":
                p = _primary_p(an)
                if p is not None:
                    fam[str(an["family"])].append((an, p))
        for fname, items in fam.items():
            if len(items) > 1:
                adj = _holm([p for _, p in items])
                for (an, _), pa in zip(items, adj):
                    an["family_adjustment"] = {"family": fname, "method": "Holm",
                                               "p_adj": pa}
        coverage_issue = False
        if task_coverage is None:
            coverage_info = {"declared": False, "task_steps": 0,
                             "referenced_analyses": [],
                             "unreferenced_analyses": analysis_ids,
                             "invalid_references": [], "valid": False}
            _add_unique(limitations, "计划未声明 task_coverage，无法核验任务步骤到分析项的覆盖。")
            _add_unique(manual, "请在计划中补充 task_coverage，说明每个任务步骤对应的分析 id。")
            coverage_issue = True
        else:
            refs = set()
            for item in task_coverage:
                refs.update(item["analyses"])
            invalid = sorted(refs - set(analysis_ids))
            unreferenced = [aid for aid in analysis_ids if aid not in refs]
            coverage_info = {"declared": True, "task_steps": len(task_coverage),
                             "referenced_analyses": sorted(refs),
                             "unreferenced_analyses": unreferenced,
                             "invalid_references": invalid, "valid": not invalid}
            if invalid:
                coverage_issue = True
                _add_unique(limitations, "task_coverage 引用不存在的分析: " + ", ".join(invalid))
                _add_unique(manual, "请修正 task_coverage 中不存在的分析 id。")
        for an in analyses:
            for x in an.get("limitations") or []:
                _add_unique(limitations, x)
        unit_cols = set()
        for a in plan_analyses:
            if not isinstance(a, dict):
                continue
            typ = str(a.get("type", "describe"))
            keys = ("outcome", "group") if typ == "describe" else (
                ("outcome",) if typ == "compare" else (
                    ("x", "y") if typ in ("paired", "correlate") else ()))
            for k in keys:
                if a.get(k):
                    unit_cols.add(a[k])
        for col in sorted(unit_cols):
            if col not in units or units.get(col) in (None, ""):
                _add_unique(manual, f"未提供单位：{col}；需从数据字典或原始记录确认")
        for x in extra_manual:
            _add_unique(manual, x)
        if mode == "none" and audit["duplicates_exact"] > 0:
            _add_unique(limitations, "原始表存在完全重复行，未删除；是否属于重复记录需人工确认。")
        figures = []
        for an in analyses:
            if an.get("figure"):
                _add_unique(figures, an["figure"])
        changes = []
        if dedupe_info["removed"] > 0:
            changes.append({"action": "dedupe", **dedupe_info})
        for an in analyses:
            c = an.get("cleaning") or {}
            if c.get("outliers_removed"):
                changes.append({"action": "exclude_iqr", "analysis_id": an.get("id"),
                                "removed": c.get("outliers_removed"),
                                "bounds": c.get("outlier_bounds"),
                                "variable": c.get("outlier_variable"),
                                "artifacts": c.get("artifacts")})
        status = "partial" if (errors or coverage_issue or any(
            a.get("status") != "completed" for a in analyses)) else "completed"
        result = {
            "schema_version": "1.2", "skill_version": VERSION,
            "case_id": case_id, "status": status,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "runtime": _runtime(script_path), "inputs": inputs,
            "data_source": data_source, "plan": plan,
            "assumptions": assumptions, "audit": audit,
            "cleaning": {"original_snapshot": snapshot_info,
                         "dedupe": dedupe_info,
                         "missing_policy": "complete_case",
                         "missing_max_fraction": threshold},
            "analyses": analyses, "figures": figures, "errors": errors,
            "limitations": limitations, "manual_confirmation": manual,
            "change_log": changes,
            "quality_checks": {
                "analyses_requested": len(plan_analyses),
                "analyses_failed": sum(1 for a in analyses
                                       if a.get("status") == "failed"),
                "analyses_partial": sum(1 for a in analyses
                                        if a.get("status") == "partial"),
                "figure_errors": sum(1 for e in errors
                                     if e.get("stage") == "figure"),
                "dedupe_removed": dedupe_info["removed"],
                "figures_generated": len(figures),
                "coverage": coverage_info,
            },
        }
    except Exception as exc:
        result = {
            "schema_version": "1.2", "skill_version": VERSION,
            "case_id": case_id, "status": "failed",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "runtime": _runtime(script_path),
            "errors": [{"stage": "fatal", "message": str(exc),
                        "details": traceback.format_exc()}],
            "limitations": ["分析未完成；不得把缺失输出当作零结果。"],
            "manual_confirmation": [],
        }
    _write(out / "analysis_result.json", result)
    return 0 if result.get("status") != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
