#!/usr/bin/env python3
"""Plan-driven descriptive and group-comparison statistics; no result.json authoring."""
import argparse
import csv
import hashlib
import itertools
import json
import math
import platform
import re
import shutil
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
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

MEAN_METHODS = {"welch_t", "student_t", "welch_anova", "anova", "paired_t"}
DIST_METHODS = {"mann_whitney", "kruskal", "wilcoxon"}
MISSING_WARN, MISSING_HIGH = 0.20, 0.50
PAIR_LIMIT, SNAPSHOT_LIMIT, KEY_PREVIEW = 100000, 5 * 1024 * 1024, 100


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def clean_name(value):
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value))[:80] or "analysis"


def finite(x):
    return x is not None and math.isfinite(float(x))


def num(x):
    return float(x) if finite(x) else None


def require_finite(value, label):
    answer = num(value)
    if answer is None:
        raise ValueError(label + " 非有限")
    return answer


def validate_plan(plan):
    if not isinstance(plan, dict):
        raise ValueError("计划必须是 JSON 对象")
    source = plan.get("source")
    if not isinstance(source, dict) or not source.get("path"):
        raise ValueError("source.path 必填")
    if source.get("format") not in ("csv", "sqlite"):
        raise ValueError("source.format 必须为 csv 或 sqlite")
    if source.get("format") == "sqlite" and not source.get("table"):
        raise ValueError("SQLite 必须指定 table")
    columns = plan.get("columns")
    if not isinstance(columns, dict) or not columns:
        raise ValueError("columns 必填")
    for name, spec in columns.items():
        if not isinstance(spec, dict):
            raise ValueError("columns.%s 必须为对象" % name)
        kind = spec.get("type", "category")
        if kind not in ("number", "category", "date"):
            raise ValueError("columns.%s type 必须为 number、category 或 date" % name)
        if "missing" in spec and not isinstance(spec["missing"], list):
            raise ValueError("columns.%s missing 必须为数组" % name)
        if kind == "number" and "factor" in spec:
            if not finite(spec["factor"]) or float(spec["factor"]) <= 0:
                raise ValueError("columns.%s factor 必须为正的有限数" % name)
        if kind != "number" and "factor" in spec:
            raise ValueError("columns.%s factor 只适用于 number 字段" % name)
        if kind == "date" and "date_format" in spec and not isinstance(spec["date_format"], str):
            raise ValueError("columns.%s date_format 必须为字符串" % name)
        if kind != "date" and "date_format" in spec:
            raise ValueError("columns.%s date_format 只适用于 date 字段" % name)
    duplicates = plan.get("duplicates") or {}
    if not isinstance(duplicates, dict):
        raise ValueError("duplicates 必须为对象")
    action = duplicates.get("action", "retain")
    if action not in ("retain", "exclude_exact"):
        raise ValueError("duplicates.action 必须为 retain 或 exclude_exact")
    if action == "exclude_exact" and not duplicates.get("reason"):
        raise ValueError("exclude_exact 必须提供 reason")
    if plan.get("key") is not None:
        if not isinstance(plan["key"], list):
            raise ValueError("key 必须为字段数组")
        for field in plan["key"]:
            if field not in columns:
                raise ValueError("key 字段未在 columns 声明: " + str(field))
    describes = plan.get("describe", [])
    if not isinstance(describes, list):
        raise ValueError("describe 必须为数组")
    for job in describes:
        job = {"field": job} if isinstance(job, str) else job
        if not isinstance(job, dict) or job.get("field") not in columns:
            raise ValueError("describe.field 未在 columns 声明")
        if job.get("by") is not None and job["by"] not in columns:
            raise ValueError("describe.by 未在 columns 声明")
    comparisons = plan.get("comparisons", [])
    if not isinstance(comparisons, list):
        raise ValueError("comparisons 必须为数组")
    ids = set()
    for cfg in comparisons:
        if not isinstance(cfg, dict):
            raise ValueError("comparison 必须为对象")
        for name in ("id", "outcome", "group"):
            if not cfg.get(name):
                raise ValueError("comparison 缺少 " + name)
        if cfg["id"] in ids:
            raise ValueError("comparison id 重复: " + str(cfg["id"]))
        ids.add(cfg["id"])
        if cfg["outcome"] not in columns:
            raise ValueError("outcome 未在 columns 声明: " + str(cfg["outcome"]))
        if cfg["group"] not in columns:
            raise ValueError("group 未在 columns 声明: " + str(cfg["group"]))
        design = cfg.get("design", "independent")
        if design not in ("independent", "paired"):
            raise ValueError("design 必须为 independent 或 paired")
        if design == "paired":
            subject = cfg.get("subject")
            if not subject:
                raise ValueError("配对比较必须提供 subject")
            if subject not in columns:
                raise ValueError("subject 未在 columns 声明: " + str(subject))
        groups = cfg.get("groups")
        if groups is not None:
            if not isinstance(groups, list) or len(groups) < 2:
                raise ValueError("groups 必须为至少两项的数组")
            if any(item is None for item in groups):
                raise ValueError("groups 不允许 null 标签")
        alpha = float(cfg.get("alpha", 0.05))
        if not 0 < alpha < 1:
            raise ValueError("alpha 必须在 0 与 1 之间")
        bootstrap = cfg.get("bootstrap", 1000)
        if not isinstance(bootstrap, int) or isinstance(bootstrap, bool) or bootstrap < 0:
            raise ValueError("bootstrap 必须为非负整数")
        if not isinstance(cfg.get("seed", 2026), int) or isinstance(cfg.get("seed", 2026), bool):
            raise ValueError("seed 必须为整数")
    multiplicity = plan.get("multiplicity")
    if multiplicity is not None:
        if not isinstance(multiplicity, dict):
            raise ValueError("multiplicity 必须为对象")
        families = multiplicity.get("families")
        if not isinstance(families, list):
            raise ValueError("multiplicity.families 必须为数组")
        seen_names, seen_ids = set(), set()
        for family in families:
            if not isinstance(family, dict):
                raise ValueError("多重比较族必须为对象")
            name = family.get("name")
            if not isinstance(name, str) or not name.strip():
                raise ValueError("多重比较族缺少 name")
            if name in seen_names:
                raise ValueError("多重比较族 name 重复: " + name)
            seen_names.add(name)
            members = family.get("comparisons")
            if not isinstance(members, list) or len(members) < 2:
                raise ValueError("族 %s 至少需要两个比较" % name)
            for cid in members:
                if cid not in ids:
                    raise ValueError("族 %s 引用了未知比较: %s" % (name, cid))
                if cid in seen_ids:
                    raise ValueError("比较 %s 被多个族重复引用" % cid)
                seen_ids.add(cid)
            if "reason" in family and not isinstance(family["reason"], str):
                raise ValueError("族 %s 的 reason 必须为字符串" % name)


def shapiro(x):
    if not 3 <= len(x) <= 5000:
        return {"status": "skipped", "n": len(x)}
    try:
        test = stats.shapiro(x)
        w_value, p_value = num(test.statistic), num(test.pvalue)
        if w_value is None or p_value is None:
            return {"status": "unavailable", "n": len(x)}
        return {"status": "ok", "n": len(x), "W": w_value, "p": p_value}
    except Exception as exc:
        return {"status": "failed", "n": len(x),
                "error_type": type(exc).__name__, "error": str(exc)}


def pooled_sd(x, y):
    if len(x) < 2 or len(y) < 2:
        return None
    value = ((len(x) - 1) * np.var(x, ddof=1) + (len(y) - 1) * np.var(y, ddof=1))
    value /= len(x) + len(y) - 2
    return math.sqrt(value) if value > 0 else None


def hedges_g(x, y):
    sp = pooled_sd(x, y)
    if sp is None:
        return None
    d = (np.mean(x) - np.mean(y)) / sp
    return float(d * (1 - 3 / (4 * len(x) + 4 * len(y) - 9)))


def boot2(x, y, fn, repeats, seed, alpha):
    outcome = {"low": None, "high": None, "valid": 0, "level": 1 - alpha}
    if repeats <= 0:
        return outcome
    rng = np.random.default_rng(seed)
    values = []
    for _ in range(repeats):
        a = x[rng.integers(0, len(x), len(x))]
        b = y[rng.integers(0, len(y), len(y))]
        try:
            value = fn(a, b)
            if finite(value):
                values.append(float(value))
        except (ValueError, FloatingPointError, ZeroDivisionError):
            pass
    if len(values) < min(50, repeats):
        outcome["valid"] = len(values)
        return outcome
    return {"low": float(np.quantile(values, alpha / 2)),
            "high": float(np.quantile(values, 1 - alpha / 2)),
            "valid": len(values), "level": 1 - alpha}


def boot1(x, fn, repeats, seed, alpha):
    outcome = {"low": None, "high": None, "valid": 0, "level": 1 - alpha}
    if repeats <= 0:
        return outcome
    rng = np.random.default_rng(seed)
    values = []
    for _ in range(repeats):
        try:
            value = fn(x[rng.integers(0, len(x), len(x))])
            if finite(value):
                values.append(float(value))
        except (ValueError, FloatingPointError, ZeroDivisionError):
            pass
    if len(values) < min(50, repeats):
        outcome["valid"] = len(values)
        return outcome
    return {"low": float(np.quantile(values, alpha / 2)),
            "high": float(np.quantile(values, 1 - alpha / 2)),
            "valid": len(values), "level": 1 - alpha}


def mean_two(x, y, method, repeats, seed, alpha):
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
        se = math.sqrt(vx / nx + vy / ny)
        den = (vx / nx) ** 2 / (nx - 1) + (vy / ny) ** 2 / (ny - 1)
        if se == 0 or den == 0:
            raise ValueError("两组方差均为零，Welch t 不可用")
        df = (vx / nx + vy / ny) ** 2 / den
        test = stats.ttest_ind(x, y, equal_var=False)
    statistic = require_finite(test.statistic, "检验统计量")
    p_value = require_finite(test.pvalue, "p 值")
    crit = require_finite(stats.t.ppf(1 - alpha / 2, df), "t 临界值")
    return {
        "statistic": statistic, "df": float(df), "p": p_value,
        "mean_difference": diff,
        "difference_ci": [float(diff - crit * se), float(diff + crit * se)],
        "hedges_g": hedges_g(x, y),
        "hedges_g_bootstrap_ci": boot2(x, y, hedges_g, repeats, seed, alpha),
    }


def rank_biserial(x, y):
    ranks = stats.rankdata(np.concatenate([x, y]))
    u = float(np.sum(ranks[:len(x)]) - len(x) * (len(x) + 1) / 2)
    return 2 * u / (len(x) * len(y)) - 1


def hl_shift(x, y):
    return float(np.median(np.subtract.outer(x, y).ravel()))


def walsh_median(values):
    n = len(values)
    if n == 0 or n * (n + 1) // 2 > PAIR_LIMIT:
        return None
    i, j = np.triu_indices(n)
    return float(np.median((values[i] + values[j]) / 2.0))


def distribution_two(x, y, repeats, seed, alpha, warnings):
    test = stats.mannwhitneyu(x, y, alternative="two-sided", method="auto")
    statistic = require_finite(test.statistic, "Mann-Whitney 统计量")
    p_value = require_finite(test.pvalue, "p 值")
    rb_ci = boot2(x, y, rank_biserial, repeats, seed, alpha)
    hl, hl_ci = None, {"low": None, "high": None, "valid": 0, "level": 1 - alpha}
    if len(x) * len(y) <= PAIR_LIMIT:
        hl = hl_shift(x, y)
        hl_ci = boot2(x, y, hl_shift, min(repeats, 200), seed + 1, alpha)
    else:
        warnings.append("跨组差值组合过多，Hodges–Lehmann 点估计与区间未计算")
    return {
        "statistic": statistic, "p": p_value,
        "rank_biserial": rank_biserial(x, y),
        "rank_biserial_bootstrap_ci": rb_ci,
        "hodges_lehmann_shift": hl, "hl_bootstrap_ci": hl_ci,
    }


def welch_anova(groups):
    if any(len(g) < 2 or np.var(g, ddof=1) <= 0 for g in groups):
        raise ValueError("Welch ANOVA 要求每组至少两个观测且组内方差大于零")
    n = np.array([len(g) for g in groups], dtype=float)
    means = np.array([np.mean(g) for g in groups])
    weights = n / np.array([np.var(g, ddof=1) for g in groups])
    sw, k = np.sum(weights), len(groups)
    center = np.sum(weights * means) / sw
    correction = np.sum((1 - weights / sw) ** 2 / (n - 1))
    f_value = np.sum(weights * (means - center) ** 2) / (k - 1)
    f_value /= 1 + 2 * (k - 2) * correction / (k * k - 1)
    df2 = (k * k - 1) / (3 * correction)
    p_value = stats.f.sf(f_value, k - 1, df2)
    return (require_finite(f_value, "Welch ANOVA 统计量"),
            require_finite(df2, "Welch ANOVA 自由度"),
            require_finite(p_value, "p 值"))


def holm(results):
    ordered = sorted(range(len(results)), key=lambda i: results[i]["p_raw"])
    previous, m = 0.0, len(results)
    for rank, index in enumerate(ordered):
        previous = max(previous, results[index]["p_raw"] * (m - rank))
        results[index]["p_holm"] = min(1.0, previous)


def dunn(groups, labels):
    all_values = np.concatenate(groups)
    n_total = len(all_values)
    ranks = stats.rankdata(all_values)
    _, counts = np.unique(all_values, return_counts=True)
    tie = np.sum(counts ** 3 - counts)
    variance = n_total * (n_total + 1) / 12 - tie / (12 * (n_total - 1))
    means, offset, pairs = [], 0, []
    for group in groups:
        means.append(np.mean(ranks[offset:offset + len(group)]))
        offset += len(group)
    for i, j in itertools.combinations(range(len(groups)), 2):
        se = math.sqrt(variance * (1 / len(groups[i]) + 1 / len(groups[j])))
        if se == 0:
            raise ValueError("秩方差为零，Dunn 比较不可用")
        z_value = require_finite((means[i] - means[j]) / se, "Dunn z 值")
        pairs.append({"group_1": str(labels[i]), "group_2": str(labels[j]),
                      "z": z_value, "p_raw": float(2 * stats.norm.sf(abs(z_value)))})
    holm(pairs)
    return pairs


def eta_squared(groups):
    values = np.concatenate(groups)
    total = np.sum((values - np.mean(values)) ** 2)
    if total == 0:
        return None
    within = sum(np.sum((group - np.mean(group)) ** 2) for group in groups)
    return float((total - within) / total)


def outlier_record(records, outcome):
    answer = {}
    for label, rows in records.items():
        values = np.array([r[outcome] for r in rows if r.get(outcome) is not None], dtype=float)
        if len(values) < 4:
            answer[label] = {"status": "skipped", "reason": "有效观测少于 4"}
            continue
        q1, q3 = np.quantile(values, [.25, .75])
        low, high = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
        answer[label] = {
            "q1": float(q1), "q3": float(q3),
            "lower_fence": float(low), "upper_fence": float(high),
            "source_rows": [r["_source_row"] for r in rows
                            if r.get(outcome) is not None
                            and (r[outcome] < low or r[outcome] > high)],
        }
    return answer


def key_preview(keys):
    ordered = sorted(keys, key=str)
    return {"count": len(ordered), "truncated": len(ordered) > KEY_PREVIEW,
            "subjects": [str(key) for key in ordered[:KEY_PREVIEW]]}


def paired_arrays(records, subject):
    if len(records) != 2:
        raise ValueError("配对比较要求恰好两组")
    labels = list(records)
    maps, key_sets = [], []
    for rows in records.values():
        mapping, seen = {}, set()
        for row in rows:
            key = row.get(subject)
            if key is None:
                raise ValueError("受试者键缺失，不能确定配对集合")
            if key in seen:
                raise ValueError("受试者在同一组出现多次，不能一对一配对")
            seen.add(key)
            if row.get("_outcome") is not None:
                mapping[key] = row["_outcome"]
        maps.append(mapping)
        key_sets.append(seen)
    candidate = key_sets[0] | key_sets[1]
    common_set = set(maps[0]) & set(maps[1])
    common = sorted(common_set, key=str)
    if len(common) < 2:
        raise ValueError("完整配对少于两对")
    both = key_sets[0] & key_sets[1]
    unmatched = [key_sets[0] - key_sets[1], key_sets[1] - key_sets[0]]
    missing_side = [both - set(maps[0]), both - set(maps[1])]
    lost_any = both - common_set
    breakdown = {
        "candidate_subjects": len(candidate),
        "complete_pairs": len(common),
        "unmatched_subjects_total": len(unmatched[0]) + len(unmatched[1]),
        "outcome_missing_any_side": len(lost_any),
        "sum_equals_candidate": len(common) + len(unmatched[0]) + len(unmatched[1]) + len(lost_any)
                                == len(candidate),
    }
    if not breakdown["sum_equals_candidate"]:
        raise RuntimeError("配对损失分类未闭合")
    x = np.array([maps[0][key] for key in common], dtype=float)
    y = np.array([maps[1][key] for key in common], dtype=float)
    details = {
        "n_before_pairing": [len(key_sets[0]), len(key_sets[1])],
        "n_candidate_subjects": len(candidate),
        "unmatched_subjects": {labels[i]: key_preview(unmatched[i]) for i in range(2)},
        "outcome_missing_subjects": {labels[i]: key_preview(missing_side[i]) for i in range(2)},
        "pairing_loss_breakdown": breakdown,
    }
    return x, y, common, details


def matched_rank_biserial(differences):
    differences = differences[differences != 0]
    if not len(differences):
        return None
    ranks = stats.rankdata(np.abs(differences))
    return float(2 * np.sum(ranks[differences > 0]) / np.sum(ranks) - 1)


def missing_gate(result, warnings):
    fractions = {}
    for label in result["n_valid"]:
        n_valid, n_missing = result["n_valid"][label], result["n_missing"][label]
        denom = n_valid + n_missing
        fractions[str(label)] = n_missing / denom if denom else None
    values = [value for value in fractions.values() if value is not None]
    if result.get("pairing_loss") is not None:
        values.append(result["pairing_loss"])
    worst = max(values) if values else 0.0
    result["missing_fraction"] = fractions
    if worst >= MISSING_HIGH:
        result["quality_flag"] = "high_missing"
        result["interpretation_limit"] = "descriptive_only"
        warnings.append("分析 %s 缺失或配对损失达到 %.0f%%，降级为描述性解释"
                        % (result.get("id"), worst * 100))
    elif worst >= MISSING_WARN:
        result["quality_flag"] = "elevated_missing"
        warnings.append("分析 %s 缺失或配对损失达到 %.0f%%，需核查"
                        % (result.get("id"), worst * 100))
    else:
        result["quality_flag"] = "ok"


def compare(rows, cfg, repeats, warnings):
    outcome, group = cfg["outcome"], cfg["group"]
    design, method, target = cfg.get("design", "independent"), cfg.get("method"), cfg.get("target")
    alpha = float(cfg.get("alpha", 0.05))
    if target is None:
        target = "distribution" if method in DIST_METHODS else "mean"
    if target not in ("mean", "distribution"):
        raise ValueError("target 必须为 mean 或 distribution")
    if method is not None:
        if design == "paired" and method not in ("paired_t", "wilcoxon"):
            raise ValueError("配对设计仅支持 paired_t 或 wilcoxon")
        if design == "independent" and method in ("paired_t", "wilcoxon"):
            raise ValueError("独立设计不能使用配对方法")
        if target == "mean" and method in DIST_METHODS:
            raise ValueError("均值目标不能使用分布方法")
        if target == "distribution" and method in MEAN_METHODS:
            raise ValueError("分布目标不能使用均值方法")
    if cfg.get("groups") is not None:
        labels = [str(item) for item in cfg["groups"]]
    else:
        labels = sorted({str(row.get(group)) for row in rows if row.get(group) is not None}, key=str)
    if len(set(labels)) != len(labels):
        raise ValueError("groups 标签重复")
    if len(labels) < 2:
        raise ValueError("可比较组不足两组")

    def same(value, label):
        return value is not None and str(value) == label

    records = {
        label: [dict(row, _outcome=row.get(outcome)) for row in rows
                if same(row.get(group), label) and row.get("_analysis", True)]
        for label in labels
    }
    empty = [label for label, items in records.items() if not items]
    if empty:
        raise ValueError("以下组无记录: " + ", ".join(empty))
    result = {
        "id": cfg["id"], "design": design, "target": target,
        "outcome": outcome, "unit": cfg.get("unit"), "groups": list(records),
        "direction": "group_1 - group_2", "alpha": alpha, "ci_level": 1 - alpha,
        "n_group_missing": sum(bool(row.get("_analysis", True)) and row.get(group) is None
                               for row in rows),
        "n_valid": {label: sum(r["_outcome"] is not None for r in items)
                    for label, items in records.items()},
        "n_missing": {label: sum(r["_outcome"] is None for r in items)
                      for label, items in records.items()},
    }

    if design == "paired":
        subject = cfg.get("subject")
        if not subject:
            raise ValueError("配对比较必须提供 subject")
        method = method or ("wilcoxon" if target == "distribution" else "paired_t")
        if target == "mean" and method != "paired_t":
            raise ValueError("均值配对目标必须使用 paired_t")
        if target == "distribution" and method != "wilcoxon":
            raise ValueError("分布配对目标必须使用 wilcoxon")
        x, y, common, details = paired_arrays(records, subject)
        differences = x - y
        candidates = details["n_candidate_subjects"]
        result.update({
            "method": method, "n_pairs": len(common),
            "pairing_loss": 1 - len(common) / candidates if candidates else None,
            "paired_subjects": [str(key) for key in common],
            "difference_shapiro": shapiro(differences),
        })
        result.update(details)
        if method == "paired_t":
            sd = np.std(differences, ddof=1)
            if sd == 0:
                raise ValueError("配对差值方差为零，配对 t 不可用")
            test = stats.ttest_1samp(differences, 0)
            statistic = require_finite(test.statistic, "配对 t 统计量")
            p_value = require_finite(test.pvalue, "p 值")
            se = sd / math.sqrt(len(differences))
            crit = require_finite(stats.t.ppf(1 - alpha / 2, len(differences) - 1), "t 临界值")
            mean_difference = float(np.mean(differences))
            result.update({
                "statistic": statistic, "df": len(differences) - 1, "p": p_value,
                "mean_difference": mean_difference,
                "difference_ci": [float(mean_difference - crit * se),
                                  float(mean_difference + crit * se)],
                "cohens_dz": float(mean_difference / sd),
                "cohens_dz_bootstrap_ci": boot1(
                    differences, lambda values: np.mean(values) / np.std(values, ddof=1),
                    repeats, cfg.get("seed", 2026), alpha),
            })
        else:
            test = stats.wilcoxon(differences, alternative="two-sided")
            result["hl_paired_shift"] = None
            result["hl_paired_ci"] = {"low": None, "high": None, "valid": 0, "level": 1 - alpha}
            if len(differences) * (len(differences) + 1) // 2 <= PAIR_LIMIT:
                result["hl_paired_shift"] = walsh_median(differences)
                result["hl_paired_ci"] = boot1(
                    differences, walsh_median, min(repeats, 200),
                    cfg.get("seed", 2026) + 1, alpha)
            else:
                warnings.append("配对 Walsh 平均组合过多，位置估计与区间未计算")
            result.update({
                "statistic": require_finite(test.statistic, "Wilcoxon 统计量"),
                "p": require_finite(test.pvalue, "p 值"),
                "matched_rank_biserial": matched_rank_biserial(differences),
                "matched_rank_biserial_bootstrap_ci": boot1(
                    differences, matched_rank_biserial, repeats, cfg.get("seed", 2026), alpha),
            })
        missing_gate(result, warnings)
        return result, (x, y)

    arrays = [np.array([r["_outcome"] for r in records[label] if r["_outcome"] is not None],
                       dtype=float) for label in labels]
    if any(len(values) < 2 for values in arrays):
        raise ValueError("独立比较要求每组至少两个有效观测")
    result["outliers"] = outlier_record(records, "_outcome")
    result["diagnostics"] = {
        "shapiro_by_group": {str(label): shapiro(values) for label, values in zip(labels, arrays)}
    }
    try:
        levene = stats.levene(*arrays, center="median")
        lev_stat, lev_p = num(levene.statistic), num(levene.pvalue)
        if lev_stat is None or lev_p is None:
            result["diagnostics"]["levene_median"] = {"status": "unavailable"}
        else:
            result["diagnostics"]["levene_median"] = {"statistic": lev_stat, "p": lev_p}
    except Exception as exc:
        result["diagnostics"]["levene_median"] = {
            "status": "failed", "error_type": type(exc).__name__, "error": str(exc)}

    k = len(arrays)
    if method is None:
        if target == "mean":
            method = "welch_t" if k == 2 else "welch_anova"
        else:
            method = "mann_whitney" if k == 2 else "kruskal"
    result["method"] = method
    if method in ("welch_t", "student_t", "mann_whitney"):
        if k != 2:
            raise ValueError("两样本方法只能用于两组")
        if method in ("welch_t", "student_t"):
            result.update(mean_two(arrays[0], arrays[1], method, repeats,
                                   cfg.get("seed", 2026), alpha))
        else:
            result.update(distribution_two(arrays[0], arrays[1], repeats,
                                           cfg.get("seed", 2026), alpha, warnings))
        missing_gate(result, warnings)
        return result, arrays
    if method in ("welch_anova", "anova", "kruskal"):
        if k < 3:
            raise ValueError("多组方法要求至少三组")
        if method in ("welch_anova", "anova"):
            result["descriptive_eta_squared"] = eta_squared(arrays)
        if method == "welch_anova":
            f_value, df2, p_value = welch_anova(arrays)
            result.update({"statistic": f_value, "df": [k - 1, df2], "p": p_value})
        elif method == "anova":
            test = stats.f_oneway(*arrays)
            result.update({
                "statistic": require_finite(test.statistic, "ANOVA 统计量"),
                "df": [k - 1, sum(map(len, arrays)) - k],
                "p": require_finite(test.pvalue, "p 值"),
            })
        else:
            test = stats.kruskal(*arrays)
            statistic = require_finite(test.statistic, "Kruskal-Wallis 统计量")
            n_total = sum(map(len, arrays))
            if n_total <= k:
                raise ValueError("Kruskal-Wallis 样本量不足")
            result.update({
                "statistic": statistic, "df": k - 1,
                "p": require_finite(test.pvalue, "p 值"),
                "epsilon_squared": max(0.0, min(1.0, (statistic - k + 1) / (n_total - k))),
            })
        pairs = []
        if method == "kruskal":
            pairs = dunn(arrays, labels)
        else:
            pair_method = "student_t" if method == "anova" else "welch_t"
            for index, (i, j) in enumerate(itertools.combinations(range(k), 2)):
                item = mean_two(arrays[i], arrays[j], pair_method, repeats,
                                cfg.get("seed", 2026) + index + 1, alpha)
                item.update({"group_1": labels[i], "group_2": labels[j],
                             "p_raw": item.pop("p")})
                pairs.append(item)
            holm(pairs)
        result["posthoc_family"] = "all_pairwise"
        result["posthoc"] = pairs
        missing_gate(result, warnings)
        return result, arrays
    raise ValueError("未知或不适用的 method: " + str(method))


def apply_families(comparisons, plan, warnings):
    families = (plan.get("multiplicity") or {}).get("families") or []
    by_id = {item.get("id"): item for item in comparisons}
    records = []
    for family in families:
        name = family["name"]
        adjusted, skipped, valid = [], [], []
        for cid in family["comparisons"]:
            item = by_id.get(cid)
            if item is None:
                skipped.append({"id": cid, "reason": "比较结果缺失"})
                continue
            if item.get("status") == "failed":
                skipped.append({"id": cid, "reason": "分析失败"})
                continue
            if item.get("interpretation_limit") == "descriptive_only":
                skipped.append({"id": cid, "reason": "高缺失已降级为描述性解释"})
                continue
            p_raw = num(item.get("p"))
            if p_raw is None:
                skipped.append({"id": cid, "reason": "主检验 p 不可用"})
                continue
            valid.append((cid, item, p_raw))
        if valid:
            ordered = sorted(range(len(valid)), key=lambda index: valid[index][2])
            previous, m = 0.0, len(valid)
            p_adjusted = [None] * m
            for rank, index in enumerate(ordered):
                previous = max(previous, valid[index][2] * (m - rank))
                p_adjusted[index] = min(1.0, previous)
            for (cid, item, p_raw), p_adj in zip(valid, p_adjusted):
                item["multiplicity_family"] = {
                    "name": name, "method": "holm", "family_size": m,
                    "p_raw": p_raw, "p_adjusted": p_adj,
                }
                adjusted.append({"id": cid, "p_raw": p_raw, "p_adjusted": p_adj})
        else:
            warnings.append("多重比较族 %s 无可用主检验 p，未作校正" % name)
        if skipped:
            warnings.append("多重比较族 %s 有 %d 个比较未纳入校正" % (name, len(skipped)))
        records.append({
            "name": name, "method": "holm",
            "comparisons": list(family["comparisons"]),
            "reason": family.get("reason"), "adjusted": adjusted, "skipped": skipped,
        })
    if len(comparisons) > 1 and not families:
        warnings.append("计划含多个比较但未声明 multiplicity.families，未作跨比较校正")
    return records


def descriptive(rows, field, kind):
    valid = [row.get(field) for row in rows
             if row.get("_analysis", True) and row.get(field) is not None]
    n_missing = sum(row.get("_analysis", True) and row.get(field) is None for row in rows)
    answer = {"n": len(valid), "n_missing": n_missing}
    denom = answer["n"] + answer["n_missing"]
    answer["missing_fraction"] = answer["n_missing"] / denom if denom else None
    if kind == "number" and valid:
        values = np.array(valid, dtype=float)
        q1, q3 = np.quantile(values, [.25, .75])
        answer.update({
            "mean": float(np.mean(values)),
            "sd": float(np.std(values, ddof=1)) if len(values) > 1 else None,
            "median": float(np.median(values)),
            "q1": float(q1), "q3": float(q3), "iqr": float(q3 - q1),
            "min": float(np.min(values)), "max": float(np.max(values)),
        })
    elif kind == "date" and valid:
        answer.update({"min": min(valid), "max": max(valid)})
    elif kind != "number":
        counts = Counter(valid)
        answer["frequencies"] = {
            str(key): {"count": count, "proportion": count / len(valid) if valid else None}
            for key, count in sorted(counts.items(), key=lambda pair: str(pair[0]))
        }
    return answer


def load_source(source):
    path = str(Path(source["path"]).resolve())
    if source["format"] == "sqlite":
        connection = sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True)
        try:
            table = str(source["table"]).replace('"', '""')
            cursor = connection.execute('SELECT * FROM "%s"' % table)
            header = [item[0] for item in cursor.description]
            raw = [dict(zip(header, values)) for values in cursor.fetchall()]
        finally:
            connection.close()
    else:
        with open(path, "r", encoding=source.get("encoding", "utf-8-sig"), newline="") as handle:
            if source.get("delimiter"):
                delimiter = source["delimiter"]
            else:
                sample = handle.read(8192)
                handle.seek(0)
                try:
                    delimiter = csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
                except csv.Error:
                    delimiter = ","
            reader = csv.DictReader(handle, delimiter=delimiter)
            header = reader.fieldnames or []
            raw = list(reader)
    if len(header) != len(set(header)):
        raise ValueError("数据源存在重复列名")
    return path, header, raw


def clean_rows(raw, header, plan):
    specs = plan.get("columns", {})
    missing_map = {
        field: {""} | {str(item).strip() for item in spec.get("missing", [])
                         if item is not None}
        for field, spec in specs.items()
    }
    rows, changes = [], []
    for index, original in enumerate(raw, 1):
        row = {"_source_row": index, "_analysis": True, "_flags": []}
        for field, spec in specs.items():
            value = original.get(field)
            token = "" if value is None else str(value).strip()
            if value is None or token in missing_map[field]:
                row[field] = None
                row["_flags"].append("missing:" + field)
                changes.append({"source_row": index, "field": field,
                                "original": None if value is None else str(value),
                                "action": "missing", "value": None})
                continue
            kind = spec.get("type", "category")
            if kind == "number":
                try:
                    number = float(token)
                    if not math.isfinite(number):
                        raise ValueError("非有限数值")
                    if "factor" in spec:
                        factor = float(spec["factor"])
                        old = number
                        number *= factor
                        row["_flags"].append("converted:" + field)
                        changes.append({"source_row": index, "field": field, "original": old,
                                        "action": "multiply", "factor": factor, "value": number})
                    row[field] = number
                except (ValueError, TypeError):
                    row[field] = None
                    row["_flags"].append("conversion_failed:" + field)
                    changes.append({"source_row": index, "field": field,
                                    "original": str(value), "action": "conversion_failed",
                                    "value": None})
            elif kind == "date":
                try:
                    fmt = spec.get("date_format", "%Y-%m-%d")
                    parsed = datetime.strptime(token, fmt).date()
                    if parsed.strftime(fmt) != token:
                        raise ValueError("日期不符合声明的严格格式")
                    row[field] = parsed.isoformat()
                except (ValueError, TypeError):
                    row[field] = None
                    row["_flags"].append("conversion_failed:" + field)
                    changes.append({"source_row": index, "field": field,
                                    "original": str(value), "action": "conversion_failed",
                                    "value": None})
            else:
                row[field] = str(value)
        rows.append(row)

    action = plan.get("duplicates", {}).get("action", "retain")
    seen, duplicate_rows = {}, []
    for row, original in zip(rows, raw):
        signature = tuple(str(original.get(field)) for field in header)
        if signature in seen:
            duplicate_rows.append(row["_source_row"])
            row["_flags"].append("exact_duplicate")
            if action == "exclude_exact":
                row["_analysis"] = False
                changes.append({"source_row": row["_source_row"],
                                "action": "exclude_exact_duplicate",
                                "first_source_row": seen[signature],
                                "reason": plan["duplicates"]["reason"]})
        else:
            seen[signature] = row["_source_row"]
    key_report = []
    if plan.get("key"):
        keys = {}
        for row in rows:
            key = tuple(row.get(field) for field in plan["key"])
            if all(value is not None for value in key):
                keys.setdefault(key, []).append(row["_source_row"])
        key_report = [{"key": [str(value) for value in key], "source_rows": source_rows}
                      for key, source_rows in keys.items() if len(source_rows) > 1]
    return rows, changes, duplicate_rows, key_report


def render_comparison(path, comparison, data, unit, seed):
    if plt is None:
        return "matplotlib 不可用"
    fig, ax = plt.subplots(figsize=(7, 4.8))
    if comparison["design"] == "paired":
        x, y = data
        for first, second in zip(x, y):
            ax.plot([0, 1], [first, second], color="#78909C", alpha=.45, linewidth=.7)
        ax.scatter(np.zeros(len(x)), x, s=12)
        ax.scatter(np.ones(len(y)), y, s=12)
        try:
            ax.set_xticks([0, 1], [str(item) for item in comparison["groups"]])
        except TypeError:
            ax.set_xticks([0, 1])
            ax.set_xticklabels([str(item) for item in comparison["groups"]])
        ax.set_title("%s：%d 个完整配对" % (comparison["id"], len(x)))
        ax.set_ylabel(comparison["outcome"] + ("（%s）" % unit if unit else "（单位未确认）"))
    else:
        labels = [str(item) for item in comparison["groups"]]
        try:
            ax.boxplot(data, tick_labels=labels, showfliers=True)
        except TypeError:
            ax.boxplot(data, labels=labels, showfliers=True)
        rng = np.random.default_rng(seed)
        for index, values in enumerate(data, 1):
            ax.scatter(np.full(len(values), index) + rng.uniform(-.08, .08, len(values)),
                       values, s=9, alpha=.45)
        ax.set_title("%s：%s" % (comparison["id"], comparison["outcome"]))
        ax.set_ylabel(comparison["outcome"] + ("（%s）" % unit if unit else "（单位未确认）"))
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return None


def describe_plot(path, field, unit, item, rows, by, kind, seed):
    if plt is None:
        raise RuntimeError("matplotlib 不可用")
    usable = [row for row in rows if row.get("_analysis", True)]
    fig, ax = plt.subplots(figsize=(7, 4.8))
    if kind == "number" and by:
        labels, arrays = [], []
        for label in sorted({row.get(by) for row in usable if row.get(by) is not None}, key=str):
            vals = [row[field] for row in usable
                    if row.get(by) == label and row.get(field) is not None]
            if vals:
                labels.append(str(label))
                arrays.append(np.array(vals, dtype=float))
        if not arrays:
            plt.close(fig)
            raise ValueError("无有效观测用于描述绘图")
        try:
            ax.boxplot(arrays, tick_labels=labels, showfliers=True)
        except TypeError:
            ax.boxplot(arrays, labels=labels, showfliers=True)
        rng = np.random.default_rng(seed)
        for index, values in enumerate(arrays, 1):
            ax.scatter(index + rng.uniform(-.08, .08, len(values)), values, s=9, alpha=.45)
        ax.set_xlabel(by)
        ax.set_ylabel(field + ("（%s）" % unit if unit else "（单位未确认）"))
        reason = "按 %s 分组的箱线图叠加个体点，用于同时查看中心、离散与离群" % by
    elif kind == "number":
        values = np.array([row[field] for row in usable if row.get(field) is not None], dtype=float)
        if not len(values):
            plt.close(fig)
            raise ValueError("无有效观测用于描述绘图")
        ax.hist(values, bins=min(20, max(5, int(math.sqrt(len(values))) + 1)), color="#78909C")
        ax.axvline(float(np.median(values)), color="#C62828", linestyle="--")
        ax.set_xlabel(field + ("（%s）" % unit if unit else "（单位未确认）"))
        ax.set_ylabel("频数")
        reason = "直方图并标注中位数，用于查看位置、离散与分布形态"
    else:
        values = [row[field] for row in usable if row.get(field) is not None]
        if not values:
            plt.close(fig)
            raise ValueError("无有效观测用于描述绘图")
        counts = Counter(values)
        keys = sorted(counts, key=str) if kind != "date" else sorted(counts)
        positions = np.arange(len(keys))
        ax.bar(positions, [counts[key] for key in keys], color="#78909C")
        if kind == "date" and len(keys) > 12:
            ax.set_xticks([positions[0], positions[-1]])
            ax.set_xticklabels([str(keys[0]), str(keys[-1])])
            reason = "按 ISO 日期绘制记录数条形图；日期过多，仅标注首末日期"
        else:
            ax.set_xticks(positions)
            ax.set_xticklabels([str(key) for key in keys], rotation=45, ha="right")
            reason = "按日期绘制记录数条形图" if kind == "date" else "分类频数条形图"
        ax.set_xlabel(field)
        ax.set_ylabel("频数")
    title_n = item.get("n") if not by else "分组"
    ax.set_title("%s 描述图（n=%s）" % (field, title_n))
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return reason


def seal_run(out, source_path, plan_path, summary, started_at, failed=False):
    seal = out / "seal"
    seal.mkdir(parents=True, exist_ok=True)
    if plan_path.is_file():
        shutil.copy2(plan_path, seal / "plan.json")
    shutil.copy2(Path(__file__).resolve(), seal / "core_stats.py")
    source = {"path": str(source_path) if source_path else None,
              "sha256": None, "bytes": None, "snapshot": None}
    if source_path and Path(source_path).is_file():
        src = Path(source_path)
        source["sha256"] = sha256(src)
        source["bytes"] = src.stat().st_size
        if src.stat().st_size <= SNAPSHOT_LIMIT:
            snapshot = seal / ("source_snapshot" + src.suffix.lower())
            shutil.copy2(src, snapshot)
            source["snapshot"] = "seal/" + snapshot.name
        else:
            source["snapshot_note"] = "超过5MB，仅封存来源哈希与路径"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    log = {"command": sys.argv, "started_at": started_at, "logged_at": now,
           "status": summary.get("status"), "warnings": summary.get("warnings", []),
           "failed": failed}
    (seal / "run.log").write_text(
        json.dumps(log, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    manifest_path = seal / "manifest.json"
    files = [{"path": path.relative_to(out).as_posix(), "sha256": sha256(path),
              "bytes": path.stat().st_size}
             for path in sorted(out.rglob("*"))
             if path.is_file() and path != manifest_path]
    required = {"script": "seal/core_stats.py", "summary": "summary.json",
                "run_log": "seal/run.log"}
    if (seal / "plan.json").is_file():
        required["plan"] = "seal/plan.json"
    if not failed:
        required.update({"rows": "rows.csv", "changes": "changes.jsonl",
                         "environment": "environment.json"})
    manifest = {"created_at": now, "required": required, "source": source, "files": files}
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    return str(manifest_path)


def main():
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    parser = argparse.ArgumentParser()
    parser.add_argument("--plan", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    if out.exists():
        if not out.is_dir():
            print(json.dumps({"status": "failed",
                              "error": "输出路径不是目录: " + str(out)}, ensure_ascii=False))
            raise SystemExit(2)
        if any(out.iterdir()):
            print(json.dumps({"status": "failed",
                              "error": "--out 目录必须为空，以免旧产物混入本次封存: " + str(out)},
                             ensure_ascii=False))
            raise SystemExit(2)
    out.mkdir(parents=True, exist_ok=True)
    (out / "figures").mkdir(exist_ok=True)
    plan_path = Path(args.plan).resolve()
    path = None
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        validate_plan(plan)
        path, header, raw = load_source(plan["source"])
        rows, changes, duplicate_rows, key_report = clean_rows(raw, header, plan)
    except Exception as exc:
        summary = {"status": "failed", "error_type": type(exc).__name__, "error": str(exc),
                   "source": {"path": str(plan_path)},
                   "warnings": ["输入或计划不可用，未执行分析"]}
        (out / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        manifest = seal_run(out, path, plan_path, summary, started_at, failed=True)
        print(json.dumps({"status": "failed", "summary": str(out / "summary.json"),
                          "seal": manifest, "error": str(exc)}, ensure_ascii=False))
        raise SystemExit(1)

    warnings, descriptions, comparisons = [], [], []
    analysis_failed = False
    for index, original_job in enumerate(plan.get("describe", []), 1):
        job = {"field": original_job} if isinstance(original_job, str) else dict(original_job)
        try:
            field, by = job["field"], job.get("by")
            spec = plan["columns"][field]
            kind = spec.get("type", "category")
            item = {"field": field, "unit": spec.get("unit")}
            if by:
                item["by"] = by
                item["by_missing"] = sum(bool(row.get("_analysis", True)) and row.get(by) is None
                                         for row in rows)
                item["groups"] = {
                    str(group): descriptive(
                        [row for row in rows if row.get(by) == group], field, kind)
                    for group in sorted({row.get(by) for row in rows
                                         if row.get(by) is not None}, key=str)
                }
            else:
                item.update(descriptive(rows, field, kind))
            descriptions.append(item)
            fractions = ([value.get("missing_fraction") for value in item["groups"].values()]
                         if by else [item.get("missing_fraction")])
            worst = max([value for value in fractions if value is not None] or [0.0])
            if worst >= MISSING_WARN:
                warnings.append("描述统计 %s 缺失比例达到 %.0f%%，需核查"
                                % (field, worst * 100))
            figure = out / "figures" / ("desc_%02d_%s.png" % (index, clean_name(field)))
            try:
                item["figure"] = str(figure)
                item["figure_reason"] = describe_plot(
                    figure, field, spec.get("unit"), item, rows, by, kind,
                    int(job.get("seed", 2026)))
            except Exception as exc:
                item["figure"] = None
                item["figure_note"] = "图形未生成: " + str(exc)
                warnings.append("描述图 %s 未生成：%s" % (field, exc))
        except Exception as exc:
            analysis_failed = True
            descriptions.append({
                "field": job.get("field") if isinstance(job, dict) else str(original_job),
                "status": "failed", "error_type": type(exc).__name__, "error": str(exc),
            })
            warnings.append("描述统计失败：%s" % exc)

    for index, original_cfg in enumerate(plan.get("comparisons", []), 1):
        cfg = dict(original_cfg)
        try:
            if plan["columns"][cfg["outcome"]].get("type", "category") != "number":
                raise ValueError("比较的 outcome 必须为 number 字段")
            cfg["unit"] = plan["columns"][cfg["outcome"]].get("unit")
            result, data = compare(rows, cfg, int(cfg.get("bootstrap", 1000)), warnings)
            result["status"] = "degraded" if result.get("quality_flag") == "high_missing" else "success"
            figure = out / "figures" / ("%02d_%s.png" % (index, clean_name(cfg["id"])))
            try:
                error = render_comparison(figure, result, data, cfg["unit"],
                                          int(cfg.get("seed", 2026)))
            except Exception as exc:
                error = "图形渲染失败: " + str(exc)
            result["figure"] = str(figure) if error is None else None
            if error:
                result["figure_note"] = error
                warnings.append(cfg["id"] + ": " + error)
        except Exception as exc:
            analysis_failed = True
            result = {"id": cfg.get("id"), "status": "failed",
                      "error_type": type(exc).__name__, "error": str(exc)}
            warnings.append("分析 %s 失败：%s" % (cfg.get("id"), exc))
        comparisons.append(result)

    family_records = apply_families(comparisons, plan, warnings)
    status = "partial" if analysis_failed or any(
        item["status"] in ("failed", "degraded") for item in comparisons) else "success"
    summary = {
        "status": status, "source": {"path": path, "sha256": sha256(path)},
        "n_raw": len(raw), "n_analysis": sum(row["_analysis"] for row in rows),
        "exact_duplicate_source_rows": duplicate_rows, "key_duplicates": key_report,
        "describe": descriptions, "comparisons": comparisons, "warnings": warnings,
        "multiplicity_families": family_records,
    }
    fields = ["_source_row", "_analysis", "_flags"] + list(plan.get("columns", {}))
    with open(out / "rows.csv", "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: ";".join(row[key]) if key == "_flags" else row.get(key)
                             for key in fields})
    with open(out / "changes.jsonl", "w", encoding="utf-8") as handle:
        for change in changes:
            handle.write(json.dumps(change, ensure_ascii=False, allow_nan=False) + "\n")
    environment = {
        "python": platform.python_version(), "numpy": np.__version__,
        "scipy": scipy.__version__,
        "matplotlib": matplotlib.__version__ if plt else None,
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "plan_sha256": sha256(plan_path), "source_sha256": sha256(path),
        "script_sha256": sha256(Path(__file__).resolve()), "command": sys.argv,
    }
    (out / "environment.json").write_text(
        json.dumps(environment, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    manifest = seal_run(out, Path(path), plan_path, summary, started_at)
    print(json.dumps({
        "status": status, "summary": str(out / "summary.json"), "seal": manifest,
        "failed_analyses": sum(item["status"] == "failed" for item in comparisons),
        "degraded_analyses": sum(item["status"] == "degraded" for item in comparisons),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
