#!/usr/bin/env python3
"""计划驱动的描述统计、组间比较、效应量与区间；不生成 result.json。"""
import argparse
import csv
import hashlib
import itertools
import json
import math
import platform
import re
import sqlite3
import sys
from pathlib import Path

import numpy as np
import scipy
from scipy import stats

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:
    plt = None


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def clean_name(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value))[:80] or "analysis"


def finite(x):
    return x is not None and math.isfinite(float(x))


def as_int(value, name, minimum=None):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not finite(value) or float(value) != int(value):
        raise ValueError(name + " 必须为整数")
    value = int(value)
    if minimum is not None and value < minimum:
        raise ValueError(name + " 不得小于 " + str(minimum))
    return value


def params(cfg):
    alpha = cfg.get("alpha")
    alpha = 0.05 if alpha is None else alpha
    if not finite(alpha) or not 0 < float(alpha) < 1:
        raise ValueError("alpha 必须为 (0,1) 内有限数")
    reps = cfg.get("bootstrap")
    reps = 1000 if reps is None else reps
    seed = cfg.get("seed")
    seed = 2026 if seed is None else seed
    return float(alpha), as_int(reps, "bootstrap", 0), as_int(seed, "seed")


def shapiro(x):
    if not 3 <= len(x) <= 5000:
        return {"status": "skipped", "n": len(x), "reason": "n 不在 3..5000"}
    if np.var(x, ddof=1) <= 0:
        return {"status": "skipped", "n": len(x), "reason": "方差为零"}
    try:
        r = stats.shapiro(x)
        if not (finite(r.statistic) and finite(r.pvalue)):
            return {"status": "failed", "n": len(x), "reason": "结果非有限"}
        return {"status": "ok", "n": len(x), "W": float(r.statistic), "p": float(r.pvalue)}
    except Exception as exc:
        return {"status": "failed", "n": len(x), "error": type(exc).__name__ + ": " + str(exc)}


def pooled_sd(x, y):
    if len(x) < 2 or len(y) < 2:
        return None
    v = ((len(x) - 1) * np.var(x, ddof=1) + (len(y) - 1) * np.var(y, ddof=1))
    v /= len(x) + len(y) - 2
    return math.sqrt(v) if v > 0 else None


def hedges_g(x, y):
    sp = pooled_sd(x, y)
    if sp is None:
        return None
    value = float((np.mean(x) - np.mean(y)) / sp * (1 - 3 / (4 * len(x) + 4 * len(y) - 9)))
    return value if finite(value) else None


def cohen_dz(z):
    if len(z) < 2:
        raise ValueError("配对差值少于两个")
    sd = float(np.std(z, ddof=1))
    if sd == 0:
        raise ValueError("配对差值标准差为零")
    value = float(np.mean(z) / sd)
    if not finite(value):
        raise ValueError("配对效应量非有限")
    return value


def boot_result(values, reps, alpha):
    if reps <= 0 or len(values) < min(50, reps):
        return {"low": None, "high": None, "valid": len(values), "ci_level": 1 - alpha}
    return {"low": float(np.quantile(values, alpha / 2)),
            "high": float(np.quantile(values, 1 - alpha / 2)),
            "valid": len(values), "ci_level": 1 - alpha}


def boot2(x, y, fn, reps, seed, alpha):
    values = []
    if reps > 0:
        rng = np.random.default_rng(seed)
        for _ in range(reps):
            a = x[rng.integers(0, len(x), len(x))]
            b = y[rng.integers(0, len(y), len(y))]
            try:
                v = fn(a, b)
                if finite(v):
                    values.append(float(v))
            except (ValueError, FloatingPointError, ZeroDivisionError):
                pass
    return boot_result(values, reps, alpha)


def boot1(x, fn, reps, seed, alpha):
    values = []
    if reps > 0:
        rng = np.random.default_rng(seed)
        for _ in range(reps):
            try:
                v = fn(x[rng.integers(0, len(x), len(x))])
                if finite(v):
                    values.append(float(v))
            except (ValueError, FloatingPointError, ZeroDivisionError):
                pass
    return boot_result(values, reps, alpha)


def mean_two(x, y, method, reps, seed, alpha):
    if len(x) < 2 or len(y) < 2:
        raise ValueError("每组均值比较至少需要两个有效观测")
    nx, ny = len(x), len(y)
    vx, vy = np.var(x, ddof=1), np.var(y, ddof=1)
    diff = float(np.mean(x) - np.mean(y))
    if method == "student_t":
        sp = pooled_sd(x, y)
        if sp is None:
            raise ValueError("合并组内方差为零，Student t 不可用")
        se = sp * math.sqrt(1 / nx + 1 / ny)
        df = nx + ny - 2
        test = stats.ttest_ind(x, y, equal_var=True)
    else:
        if vx == 0 and vy == 0:
            raise ValueError("两组方差均为零，Welch t 不可用")
        se = math.sqrt(vx / nx + vy / ny)
        den = (vx / nx) ** 2 / (nx - 1) + (vy / ny) ** 2 / (ny - 1)
        if se == 0 or den == 0:
            raise ValueError("Welch 标准误或自由度为零")
        df = (vx / nx + vy / ny) ** 2 / den
        test = stats.ttest_ind(x, y, equal_var=False)
    if not (finite(test.statistic) and finite(test.pvalue)):
        raise ValueError("检验统计量或 p 值为非有限值")
    crit = stats.t.ppf(1 - alpha / 2, df)
    return {"statistic": float(test.statistic), "df": float(df), "p": float(test.pvalue),
            "mean_difference": diff, "alpha": alpha, "ci_level": 1 - alpha,
            "difference_ci": [float(diff - crit * se), float(diff + crit * se)],
            "hedges_g": hedges_g(x, y),
            "hedges_g_bootstrap_ci": boot2(x, y, hedges_g, reps, seed, alpha)}


def rank_biserial(x, y):
    ranks = stats.rankdata(np.concatenate([x, y]))
    u = float(np.sum(ranks[:len(x)]) - len(x) * (len(x) + 1) / 2)
    return 2 * u / (len(x) * len(y)) - 1


def hl_shift(x, y):
    return float(np.median(np.subtract.outer(x, y).ravel()))


def hl_estimate(x, y, reps, seed, alpha, warnings, label):
    if len(x) * len(y) > 100000:
        warnings.append(label + "：跨组差值超过 100000，Hodges–Lehmann 未计算")
        return None, {"low": None, "high": None, "valid": 0, "ci_level": 1 - alpha}
    return hl_shift(x, y), boot2(x, y, hl_shift, min(reps, 200), seed, alpha)


def distribution_two(x, y, reps, seed, alpha, warnings):
    test = stats.mannwhitneyu(x, y, alternative="two-sided", method="auto")
    if not (finite(test.statistic) and finite(test.pvalue)):
        raise ValueError("Mann–Whitney 结果非有限")
    hl, hl_ci = hl_estimate(x, y, reps, seed + 1, alpha, warnings, "Mann–Whitney")
    return {"statistic": float(test.statistic), "p": float(test.pvalue),
            "alpha": alpha, "ci_level": 1 - alpha,
            "rank_biserial": rank_biserial(x, y),
            "rank_biserial_bootstrap_ci": boot2(x, y, rank_biserial, reps, seed, alpha),
            "hodges_lehmann_shift": hl, "hl_bootstrap_ci": hl_ci}


def welch_anova(groups):
    if any(len(g) < 2 or np.var(g, ddof=1) <= 0 for g in groups):
        raise ValueError("Welch ANOVA 要求每组至少两个观测且组内方差大于零")
    n = np.array([len(g) for g in groups], dtype=float)
    means = np.array([np.mean(g) for g in groups])
    weights = n / np.array([np.var(g, ddof=1) for g in groups])
    sw = np.sum(weights)
    center = np.sum(weights * means) / sw
    k = len(groups)
    correction = np.sum((1 - weights / sw) ** 2 / (n - 1))
    f = np.sum(weights * (means - center) ** 2) / (k - 1)
    f /= 1 + 2 * (k - 2) * correction / (k * k - 1)
    df2 = (k * k - 1) / (3 * correction)
    p = float(stats.f.sf(f, k - 1, df2))
    if not (finite(f) and finite(df2) and finite(p)):
        raise ValueError("Welch ANOVA 结果非有限")
    return float(f), float(df2), p


def holm(results):
    ordered = sorted(range(len(results)), key=lambda i: results[i]["p_raw"])
    previous = 0.0
    m = len(results)
    for rank, i in enumerate(ordered):
        previous = max(previous, results[i]["p_raw"] * (m - rank))
        results[i]["p_holm"] = min(1.0, previous)


def dunn(groups, labels, reps, seed, alpha, warnings):
    all_values = np.concatenate(groups)
    n_total = len(all_values)
    ranks = stats.rankdata(all_values)
    _, counts = np.unique(all_values, return_counts=True)
    tie = np.sum(counts ** 3 - counts)
    variance = n_total * (n_total + 1) / 12 - tie / (12 * (n_total - 1))
    means, offset, pairs = [], 0, []
    for g in groups:
        means.append(np.mean(ranks[offset:offset + len(g)]))
        offset += len(g)
    z_index = 0
    for i, j in itertools.combinations(range(len(groups)), 2):
        se = math.sqrt(variance * (1 / len(groups[i]) + 1 / len(groups[j])))
        if se == 0:
            raise ValueError("秩方差为零，Dunn 比较不可用")
        z = (means[i] - means[j]) / se
        hl, hl_ci = hl_estimate(groups[i], groups[j], reps, seed + z_index + 1, alpha, warnings,
                                "Kruskal 事后 %s-%s" % (labels[i], labels[j]))
        pairs.append({"group_1": str(labels[i]), "group_2": str(labels[j]),
                      "z": float(z), "p_raw": float(2 * stats.norm.sf(abs(z))),
                      "median_difference": float(np.median(groups[i]) - np.median(groups[j])),
                      "hodges_lehmann_shift": hl, "hl_bootstrap_ci": hl_ci})
        z_index += 1
    holm(pairs)
    return pairs


def eta_squared(groups):
    values = np.concatenate(groups)
    total = np.sum((values - np.mean(values)) ** 2)
    if total == 0:
        return None
    within = sum(np.sum((g - np.mean(g)) ** 2) for g in groups)
    return float((total - within) / total)


def outlier_record(records, outcome):
    answer = {}
    for label, rs in records.items():
        values = np.array([r[outcome] for r in rs if r.get(outcome) is not None], dtype=float)
        if len(values) < 4:
            answer[label] = {"status": "skipped", "reason": "有效观测少于 4"}
            continue
        q1, q3 = np.quantile(values, [.25, .75])
        low, high = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
        answer[label] = {"q1": float(q1), "q3": float(q3),
                         "lower_fence": float(low), "upper_fence": float(high),
                         "source_rows": [r["_source_row"] for r in rs
                                         if r.get(outcome) is not None
                                         and (r[outcome] < low or r[outcome] > high)]}
    return answer


def paired_arrays(records, subject):
    if len(records) != 2:
        raise ValueError("配对比较要求恰好两组")
    if not subject:
        raise ValueError("配对比较必须提供 subject")
    maps, before, missing_rows = [], [], {}
    for label, rs in records.items():
        mapping, miss = {}, []
        for r in rs:
            key = r.get(subject)
            if key is None:
                miss.append(r.get("_source_row"))
                continue
            if key in mapping:
                raise ValueError("受试者 %s 在组 %s 出现多次（原始行 %s 与 %s），不能一对一配对"
                                 % (key, label, mapping[key].get("_source_row"), r.get("_source_row")))
            mapping[key] = r
        maps.append(mapping)
        before.append(len(mapping))
        if miss:
            missing_rows[str(label)] = miss
    keys0, keys1 = set(maps[0]), set(maps[1])
    common_keys = sorted(keys0 & keys1, key=str)
    unpaired = sorted(keys0 ^ keys1, key=str)
    common, incomplete = [], []
    for key in common_keys:
        if maps[0][key].get("_outcome") is None or maps[1][key].get("_outcome") is None:
            incomplete.append(key)
        else:
            common.append(key)
    if len(common) < 2:
        raise ValueError("完整配对少于两对")
    x = np.array([maps[0][k]["_outcome"] for k in common], dtype=float)
    y = np.array([maps[1][k]["_outcome"] for k in common], dtype=float)
    return {"x": x, "y": y, "common": common, "unpaired": unpaired, "incomplete": incomplete,
            "before": before, "missing_subject_rows": missing_rows}


def walsh_median(d):
    n = len(d)
    if n == 0 or n * (n + 1) // 2 > 100000:
        return None
    i, j = np.triu_indices(n)
    return float(np.median((d[i] + d[j]) / 2.0))


def matched_rank_biserial(d):
    d = d[d != 0]
    if not len(d):
        return None
    ranks = stats.rankdata(np.abs(d))
    return float(2 * np.sum(ranks[d > 0]) / np.sum(ranks) - 1)


def validate_comparison(method, k, design, target):
    if design == "paired":
        if k != 2:
            raise ValueError("配对比较要求恰好两组")
        if method not in ("paired_t", "wilcoxon"):
            raise ValueError("配对设计仅支持 paired_t 或 wilcoxon")
        if method == "paired_t" and target != "mean":
            raise ValueError("paired_t 要求 target=mean")
        if method == "wilcoxon" and target != "distribution":
            raise ValueError("wilcoxon 要求 target=distribution")
    else:
        allowed = {"welch_t", "student_t", "mann_whitney", "welch_anova", "anova", "kruskal"}
        if method not in allowed:
            raise ValueError("未知或不适用于独立设计的方法: " + str(method))
        if method in ("welch_t", "student_t", "welch_anova", "anova") and target != "mean":
            raise ValueError("均值类方法要求 target=mean")
        if method in ("mann_whitney", "kruskal") and target != "distribution":
            raise ValueError("秩类方法要求 target=distribution")


def apply_family(comparisons):
    families = {}
    for item in comparisons:
        fam = item.get("family")
        if fam is not None and item.get("status") == "success" and finite(item.get("p")):
            families.setdefault(str(fam), []).append(item)
    for items in families.values():
        ordered = sorted(items, key=lambda r: r["p"])
        m = len(items)
        previous = 0.0
        for rank, item in enumerate(ordered):
            previous = max(previous, item["p"] * (m - rank))
            item["p_holm_family"] = min(1.0, previous)
        for item in items:
            item["family_size"] = m


def compare(rows, cfg, warnings):
    outcome, group = cfg["outcome"], cfg["group"]
    design = cfg.get("design", "independent")
    target = cfg.get("target", "mean")
    alpha, reps, seed = params(cfg)
    labels = list(cfg.get("groups") or sorted({r.get(group) for r in rows if r.get(group) is not None}, key=str))
    if not labels:
        raise ValueError("没有可比较的分组标签")
    if len({str(g) for g in labels}) != len(labels):
        raise ValueError("groups 标签重复")
    records = {str(g): [dict(r, _outcome=r.get(outcome)) for r in rows
                        if r.get(group) == g and r.get("_analysis", True)] for g in labels}
    if len(records) < 2:
        raise ValueError("可比较组不足两组")
    n_group_missing = sum(1 for r in rows if r.get("_analysis", True) and r.get(group) is None)
    result = {"id": cfg["id"], "design": design, "outcome": outcome, "target": target,
              "unit": cfg.get("unit"), "family": cfg.get("family"),
              "groups": list(records), "direction": "group_1 - group_2",
              "alpha": alpha, "ci_level": 1 - alpha, "seed_used": seed,
              "bootstrap_requested": reps,
              "seed_note": "主 bootstrap 用 seed；独立 Mann–Whitney 与配对 Wilcoxon 的 Hodges–Lehmann bootstrap 用 seed+1；多组两两比较第 z 对（从 0 起）用 seed+z+1",
              "n_group_missing": n_group_missing,
              "n_valid": {g: sum(r["_outcome"] is not None for r in rs) for g, rs in records.items()},
              "n_missing": {g: sum(r["_outcome"] is None for r in rs) for g, rs in records.items()}}
    arrays = [np.array([r["_outcome"] for r in records[g] if r["_outcome"] is not None], float)
              for g in records]
    method = cfg.get("method")
    if design == "paired":
        method = method or "paired_t"
        validate_comparison(method, len(records), design, target)
        pdata = paired_arrays(records, cfg.get("subject"))
        x, y, common = pdata["x"], pdata["y"], pdata["common"]
        d = x - y
        n_miss_subj = sum(len(v) for v in pdata["missing_subject_rows"].values())
        result.update({"method": method, "n_pairs": len(common),
                       "n_before_pairing": pdata["before"],
                       "n_subject_missing": n_miss_subj,
                       "missing_subject_rows": {k: v[:50] for k, v in pdata["missing_subject_rows"].items()},
                       "missing_subject_rows_truncated": any(len(v) > 50 for v in pdata["missing_subject_rows"].values()),
                       "unpaired_subjects": [str(k) for k in pdata["unpaired"][:50]],
                       "n_unpaired": len(pdata["unpaired"]),
                       "unpaired_truncated": len(pdata["unpaired"]) > 50,
                       "incomplete_subjects": [str(k) for k in pdata["incomplete"][:50]],
                       "n_incomplete": len(pdata["incomplete"]),
                       "incomplete_truncated": len(pdata["incomplete"]) > 50,
                       "paired_subjects": [str(k) for k in common],
                       "difference_shapiro": shapiro(d)})
        if n_miss_subj:
            warnings.append("配对分析 %s 有 %d 行缺少受试者键，未参与配对" % (cfg["id"], n_miss_subj))
        if pdata["unpaired"]:
            warnings.append("配对分析 %s 有 %d 个失配受试者，已单列" % (cfg["id"], len(pdata["unpaired"])))
        if pdata["incomplete"]:
            warnings.append("配对分析 %s 有 %d 个受试者因一侧结局缺失未配对，已单列"
                            % (cfg["id"], len(pdata["incomplete"])))
        if method == "paired_t":
            if np.std(d, ddof=1) == 0:
                raise ValueError("配对差值方差为零，配对 t 不可用")
            test = stats.ttest_1samp(d, 0)
            if not (finite(test.statistic) and finite(test.pvalue)):
                raise ValueError("配对 t 结果非有限")
            mean_d = float(np.mean(d))
            se = np.std(d, ddof=1) / math.sqrt(len(d))
            crit = stats.t.ppf(1 - alpha / 2, len(d) - 1)
            result.update({"statistic": float(test.statistic), "df": len(d) - 1,
                           "p": float(test.pvalue), "mean_difference": mean_d,
                           "difference_ci": [float(mean_d - crit * se), float(mean_d + crit * se)],
                           "cohens_dz": cohen_dz(d),
                           "cohens_dz_bootstrap_ci": boot1(d, cohen_dz, reps, seed, alpha)})
        else:
            if not np.any(d != 0):
                raise ValueError("所有配对差值均为零，Wilcoxon 不可用")
            test = stats.wilcoxon(d, alternative="two-sided")
            if not (finite(test.statistic) and finite(test.pvalue)):
                raise ValueError("Wilcoxon 结果非有限")
            hl = walsh_median(d)
            if hl is None:
                hl_ci = {"low": None, "high": None, "valid": 0, "ci_level": 1 - alpha,
                         "reason": "Walsh 平均超过 100000，未计算"}
            else:
                hl_ci = boot1(d, walsh_median, min(reps, 200), seed + 1, alpha)
            result.update({"statistic": float(test.statistic), "p": float(test.pvalue),
                           "matched_rank_biserial": matched_rank_biserial(d),
                           "matched_rank_biserial_bootstrap_ci": boot1(
                               d, matched_rank_biserial, reps, seed, alpha),
                           "hodges_lehmann_shift": hl, "hl_bootstrap_ci": hl_ci})
        return result, (x, y)

    result["outliers"] = outlier_record(records, "_outcome")
    result["diagnostics"] = {"shapiro_by_group": {str(g): shapiro(a) for g, a in zip(records, arrays)}}
    if all(len(a) >= 2 for a in arrays):
        try:
            lev = stats.levene(*arrays, center="median")
            if finite(lev.statistic) and finite(lev.pvalue):
                result["diagnostics"]["levene_median"] = {"statistic": float(lev.statistic),
                                                           "p": float(lev.pvalue)}
            else:
                result["diagnostics"]["levene_median"] = {"status": "failed", "reason": "结果非有限"}
        except Exception as exc:
            result["diagnostics"]["levene_median"] = {"status": "failed",
                                                       "error": type(exc).__name__ + ": " + str(exc)}
    k = len(arrays)
    if method is None:
        method = ("welch_t" if k == 2 else "welch_anova") if target == "mean" else (
            "mann_whitney" if k == 2 else "kruskal")
    validate_comparison(method, k, design, target)
    result["method"] = method
    if method in ("welch_t", "student_t"):
        if k != 2:
            raise ValueError("两样本 t 不能用于三组及以上")
        result.update(mean_two(arrays[0], arrays[1], method, reps, seed, alpha))
    elif method == "mann_whitney":
        if k != 2:
            raise ValueError("Mann–Whitney 仅用于两独立组")
        result.update(distribution_two(arrays[0], arrays[1], reps, seed, alpha, warnings))
    elif method in ("welch_anova", "anova", "kruskal"):
        if k < 3:
            raise ValueError("多组方法要求至少三组")
        result["descriptive_eta_squared"] = eta_squared(arrays)
        if method == "welch_anova":
            f, df2, p = welch_anova(arrays)
            result.update({"statistic": f, "df": [k - 1, df2], "p": p})
        elif method == "anova":
            test = stats.f_oneway(*arrays)
            if not (finite(test.statistic) and finite(test.pvalue)):
                raise ValueError("ANOVA 结果非有限")
            result.update({"statistic": float(test.statistic),
                           "df": [k - 1, sum(map(len, arrays)) - k], "p": float(test.pvalue)})
        else:
            test = stats.kruskal(*arrays)
            if not (finite(test.statistic) and finite(test.pvalue)):
                raise ValueError("Kruskal–Wallis 结果非有限")
            total_n = sum(map(len, arrays))
            if total_n <= k:
                raise ValueError("Kruskal–Wallis 有效观测不足，无法计算效应量")
            epsilon = (test.statistic - k + 1) / (total_n - k)
            result.update({"statistic": float(test.statistic), "df": k - 1,
                           "p": float(test.pvalue), "epsilon_squared": float(epsilon)})
        pairs = []
        if method == "kruskal":
            pairs = dunn(arrays, list(records), reps, seed, alpha, warnings)
        else:
            pair_method = "student_t" if method == "anova" else "welch_t"
            for z, (i, j) in enumerate(itertools.combinations(range(k), 2)):
                item = mean_two(arrays[i], arrays[j], pair_method, reps, seed + z + 1, alpha)
                item.update({"group_1": list(records)[i], "group_2": list(records)[j],
                             "p_raw": item.pop("p")})
                pairs.append(item)
            holm(pairs)
        result["posthoc_family"] = "all_pairwise"
        result["posthoc"] = pairs
    else:
        raise ValueError("未知或不适用的 method: " + str(method))
    return result, arrays


def descriptive(rows, field, kind):
    valid = [r.get(field) for r in rows if r.get("_analysis", True) and r.get(field) is not None]
    answer = {"n": len(valid),
              "n_missing": sum(1 for r in rows if r.get("_analysis", True) and r.get(field) is None)}
    if kind == "number":
        if valid:
            x = np.array(valid, dtype=float)
            answer.update({"mean": float(np.mean(x)),
                           "sd": float(np.std(x, ddof=1)) if len(x) > 1 else None,
                           "median": float(np.median(x)),
                           "q1": float(np.quantile(x, .25)), "q3": float(np.quantile(x, .75)),
                           "iqr": float(np.quantile(x, .75) - np.quantile(x, .25)),
                           "min": float(np.min(x)), "max": float(np.max(x))})
    else:
        counts = {str(v): valid.count(v) for v in set(valid)}
        answer["frequencies"] = {k: {"count": c, "proportion": c / len(valid) if valid else None}
                                  for k, c in sorted(counts.items())}
    return answer


def load_source(source):
    path = str(Path(source["path"]).resolve())
    if source["format"] == "sqlite":
        con = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)
        try:
            table = str(source["table"]).replace('"', '""')
            cur = con.execute('SELECT * FROM "%s"' % table)
            header = [d[0] for d in cur.description]
            raw = [dict(zip(header, values)) for values in cur.fetchall()]
        finally:
            con.close()
    else:
        with open(path, "r", encoding=source.get("encoding", "utf-8-sig"), newline="") as f:
            if source.get("delimiter"):
                delimiter = source["delimiter"]
            else:
                sample = f.read(8192)
                f.seek(0)
                try:
                    delimiter = csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
                except csv.Error:
                    delimiter = ","
            reader = csv.DictReader(f, delimiter=delimiter)
            header = reader.fieldnames or []
            raw = list(reader)
    return path, header, raw


def validate_plan(plan):
    source = plan.get("source", {})
    if source.get("format") not in ("csv", "sqlite"):
        raise ValueError("source.format 必须为 csv 或 sqlite")
    if source.get("format") == "sqlite" and not source.get("table"):
        raise ValueError("SQLite 计划必须提供 source.table")
    if source.get("delimiter") is not None and (not isinstance(source["delimiter"], str)
                                                or len(source["delimiter"]) != 1):
        raise ValueError("source.delimiter 必须为单字符")
    columns = plan.get("columns")
    if not isinstance(columns, dict) or not columns:
        raise ValueError("columns 必须为非空对象")
    for field, spec in columns.items():
        if not isinstance(spec, dict):
            raise ValueError("字段规格必须为对象: " + str(field))
        kind = spec.get("type", "category")
        if kind not in ("number", "category"):
            raise ValueError("字段类型必须为 number 或 category: " + str(field))
        if "missing" in spec and not isinstance(spec["missing"], list):
            raise ValueError("missing 必须为数组: " + str(field))
        if "factor" in spec:
            if kind != "number":
                raise ValueError("factor 仅用于数值字段: " + str(field))
            if spec.get("from_unit") is None or spec.get("unit") is None:
                raise ValueError("单位换算必须声明 from_unit 与 unit: " + str(field))
            if not finite(spec["factor"]) or float(spec["factor"]) <= 0:
                raise ValueError("换算因子必须为正有限数: " + str(field))
    key = plan.get("key", [])
    if not isinstance(key, list):
        raise ValueError("key 必须为数组")
    for item in key:
        if item not in columns:
            raise ValueError("key 字段不在 columns 中: " + str(item))
    dup = plan.get("duplicates", {})
    if dup.get("action", "retain") not in ("retain", "exclude_exact"):
        raise ValueError("duplicates.action 必须为 retain 或 exclude_exact")
    if dup.get("action") == "exclude_exact" and not dup.get("reason"):
        raise ValueError("exclude_exact 必须提供 reason")
    for job in plan.get("describe", []):
        if isinstance(job, str):
            field, by = job, None
        elif isinstance(job, dict):
            field, by = job.get("field"), job.get("by")
        else:
            raise ValueError("describe 项必须为字段名或对象")
        if field not in columns:
            raise ValueError("describe 字段不在 columns 中: " + str(field))
        if by is not None and by not in columns:
            raise ValueError("describe 分组字段不在 columns 中: " + str(by))
    ids = set()
    for cfg in plan.get("comparisons", []):
        if not isinstance(cfg, dict) or not cfg.get("id"):
            raise ValueError("comparisons 项必须包含 id")
        if cfg["id"] in ids:
            raise ValueError("comparisons.id 重复: " + str(cfg["id"]))
        ids.add(cfg["id"])
        for name in ("outcome", "group"):
            if cfg.get(name) not in columns:
                raise ValueError("comparison 字段不在 columns 中: " + str(cfg.get(name)))
        design = cfg.get("design", "independent")
        if design not in ("independent", "paired"):
            raise ValueError("design 必须为 independent 或 paired")
        if design == "paired":
            subject = cfg.get("subject")
            if not subject:
                raise ValueError("配对比较必须提供 subject: " + str(cfg["id"]))
            if subject not in columns:
                raise ValueError("配对 subject 字段不在 columns 中: " + str(subject))
        if cfg.get("target", "mean") not in ("mean", "distribution"):
            raise ValueError("target 必须为 mean 或 distribution: " + str(cfg["id"]))
        if "groups" in cfg and (not isinstance(cfg["groups"], list) or len(cfg["groups"]) < 2):
            raise ValueError("groups 必须为至少两项数组: " + str(cfg["id"]))
        params(cfg)


def clean_rows(raw, header, plan):
    specs = plan.get("columns", {})
    markers = {f: {""} | {str(x).strip() for x in s.get("missing", [])} for f, s in specs.items()}
    rows, changes = [], []
    for i, original in enumerate(raw, 1):
        row = {"_source_row": i, "_analysis": True, "_flags": []}
        for field, spec in specs.items():
            value = original.get(field)
            if value is None or str(value).strip() in markers[field]:
                row[field] = None
                row["_flags"].append("missing:" + field)
                changes.append({"source_row": i, "field": field, "original": str(value),
                                "action": "missing", "value": None})
                continue
            if spec.get("type", "category") == "number":
                try:
                    value = float(str(value).strip())
                    if not math.isfinite(value):
                        raise ValueError("非有限数值")
                    if "factor" in spec:
                        old = value
                        factor = float(spec["factor"])
                        value *= factor
                        if not math.isfinite(value):
                            raise ValueError("换算后非有限")
                        row["_flags"].append("converted:" + field)
                        changes.append({"source_row": i, "field": field, "original": old,
                                        "action": "multiply", "factor": factor,
                                        "from_unit": spec.get("from_unit"),
                                        "unit": spec.get("unit"), "value": value})
                    row[field] = value
                except (ValueError, TypeError):
                    row[field] = None
                    row["_flags"].append("conversion_failed:" + field)
                    changes.append({"source_row": i, "field": field, "original": str(value),
                                    "action": "conversion_failed", "value": None})
            else:
                row[field] = str(value)
        rows.append(row)
    seen, duplicate_rows = {}, []
    for row, original in zip(rows, raw):
        signature = tuple(original.get(h) for h in header)
        if signature in seen:
            duplicate_rows.append(row["_source_row"])
            row["_flags"].append("exact_duplicate")
            if plan.get("duplicates", {}).get("action") == "exclude_exact":
                if not plan["duplicates"].get("reason"):
                    raise ValueError("exclude_exact 必须提供 reason")
                row["_analysis"] = False
                changes.append({"source_row": row["_source_row"], "action": "exclude_exact_duplicate",
                                "first_source_row": seen[signature],
                                "reason": plan["duplicates"]["reason"]})
        else:
            seen[signature] = row["_source_row"]
    key_report = []
    if plan.get("key"):
        keys = {}
        for row in rows:
            key = tuple(row.get(k) for k in plan["key"])
            if None not in key:
                keys.setdefault(key, []).append(row["_source_row"])
        key_report = [{"key": [str(v) for v in key], "source_rows": rs}
                      for key, rs in keys.items() if len(rs) > 1]
    return rows, changes, duplicate_rows, key_report


def render(path, comparison, data, unit, seed):
    if plt is None:
        return "matplotlib 不可用"
    fig = None
    try:
        fig, ax = plt.subplots(figsize=(7, 4.8))
        if comparison["design"] == "paired":
            x, y = data
            for a, b in zip(x, y):
                ax.plot([0, 1], [a, b], color="#78909C", alpha=.45, linewidth=.7)
            ax.scatter(np.zeros(len(x)), x, s=12)
            ax.scatter(np.ones(len(y)), y, s=12)
            ax.set_xticks([0, 1])
            ax.set_xticklabels(comparison["groups"])
            ax.set_title("%s：%d 个完整配对" % (comparison["id"], len(x)))
        else:
            labels = comparison["groups"]
            ax.boxplot(data, showfliers=True)
            ax.set_xticks(range(1, len(labels) + 1))
            ax.set_xticklabels(labels)
            rng = np.random.default_rng(seed)
            for i, values in enumerate(data, 1):
                jitter = rng.uniform(-.08, .08, len(values))
                ax.scatter(np.full(len(values), i) + jitter, values, s=9, alpha=.45)
            ax.set_title("%s：%s" % (comparison["id"], comparison["outcome"]))
        ax.set_ylabel(comparison["outcome"] + ("（%s）" % unit if unit else "（单位未确认）"))
        fig.tight_layout()
        fig.savefig(path, dpi=150)
        return None
    except Exception as exc:
        return type(exc).__name__ + ": " + str(exc)
    finally:
        if fig is not None:
            plt.close(fig)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    (out / "figures").mkdir(parents=True, exist_ok=True)
    plan_path = Path(args.plan).resolve()
    try:
        plan_text = plan_path.read_text(encoding="utf-8")
        plan = json.loads(plan_text)
        (out / "plan.json").write_text(plan_text, encoding="utf-8")
        validate_plan(plan)
        path, header, raw = load_source(plan["source"])
    except Exception as exc:
        summary = {"status": "failed", "error_type": type(exc).__name__, "error": str(exc)}
        (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                          encoding="utf-8")
        print(json.dumps({"status": "failed", "summary": str(out / "summary.json")}, ensure_ascii=False))
        raise SystemExit(2)
    rows, changes, duplicate_rows, key_report = clean_rows(raw, header, plan)
    warnings, descriptions, comparisons, seeds = [], [], [], []
    for job in plan.get("describe", []):
        job = {"field": job} if isinstance(job, str) else job
        field, by = job["field"], job.get("by")
        kind = plan["columns"][field].get("type", "category")
        item = {"field": field, "unit": plan["columns"][field].get("unit")}
        if by:
            item["by"] = by
            item["groups"] = {str(g): descriptive([r for r in rows if r.get(by) == g], field, kind)
                              for g in sorted({r.get(by) for r in rows if r.get(by) is not None}, key=str)}
        else:
            item.update(descriptive(rows, field, kind))
        descriptions.append(item)
    for cfg in plan.get("comparisons", []):
        cfg = dict(cfg)
        cfg["unit"] = plan["columns"][cfg["outcome"]].get("unit")
        try:
            a, r, s = params(cfg)
            seeds.append({"id": cfg["id"], "alpha": a, "bootstrap": r, "seed": s})
        except Exception:
            pass
        try:
            result, data = compare(rows, cfg, warnings)
            result["status"] = "success"
            figure = out / "figures" / (clean_name(cfg["id"]) + ".png")
            error = render(figure, result, data, cfg["unit"], int(cfg.get("seed", 2026)))
            if error is None and figure.exists():
                result["figure"] = str(figure)
                result["figure_sha256"] = sha256(figure)
            else:
                result["figure"] = None
                warnings.append(cfg["id"] + ": " + (error or "图像文件未生成"))
        except Exception as exc:
            result = {"id": cfg.get("id"), "status": "failed",
                      "error_type": type(exc).__name__, "error": str(exc)}
            warnings.append("分析 %s 失败：%s" % (cfg.get("id"), exc))
        comparisons.append(result)
    apply_family(comparisons)
    if not comparisons:
        warnings.append("计划未包含比较分析")
    status = "partial" if any(c["status"] == "failed" for c in comparisons) else "success"
    summary = {"status": status, "plan_snapshot": str(out / "plan.json"),
               "source": {"path": path, "sha256": sha256(path),
                          "format": plan["source"]["format"]},
               "n_raw": len(raw), "n_analysis": sum(r["_analysis"] for r in rows),
               "exact_duplicate_source_rows": duplicate_rows, "key_duplicates": key_report,
               "describe": descriptions, "comparisons": comparisons, "warnings": warnings}
    fields = ["_source_row", "_analysis", "_flags"] + list(plan.get("columns", {}))
    raw_fields = ["_raw_" + f for f in plan.get("columns", {})]
    with open(out / "rows.csv", "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields + raw_fields)
        writer.writeheader()
        for row, original in zip(rows, raw):
            output = {k: ";".join(row[k]) if k == "_flags" else row.get(k) for k in fields}
            for field in plan.get("columns", {}):
                output["_raw_" + field] = original.get(field)
            writer.writerow(output)
    with open(out / "changes.jsonl", "w", encoding="utf-8") as f:
        for change in changes:
            f.write(json.dumps(change, ensure_ascii=False, allow_nan=False) + "\n")
    environment = {"python": platform.python_version(), "numpy": np.__version__,
                   "scipy": scipy.__version__,
                   "matplotlib": matplotlib.__version__ if plt else None,
                   "plan_sha256": sha256(plan_path), "source_sha256": sha256(path),
                   "script_sha256": sha256(Path(__file__).resolve()),
                   "comparison_seeds": seeds, "command": sys.argv}
    (out / "environment.json").write_text(json.dumps(environment, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False),
                                       encoding="utf-8")
    print(json.dumps({"status": status, "summary": str(out / "summary.json"),
                      "failed_analyses": sum(c["status"] == "failed" for c in comparisons)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
