#!/usr/bin/env python3
"""Independent arithmetic and delivery checks on synthetic, non-official fixtures."""
import hashlib
import json
import math
import subprocess
import sys
import tempfile
from pathlib import Path

from scipy import stats


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def run_tool(script, *args):
    return subprocess.run([sys.executable, str(script), *map(str, args)],
                          capture_output=True, text=True)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def welch_anova_reference(arrays):
    n = [len(a) for a in arrays]
    means = [sum(a) / len(a) for a in arrays]
    variances = [sum((v - m) ** 2 for v in a) / (len(a) - 1)
                 for a, m in zip(arrays, means)]
    weights = [ni / vi for ni, vi in zip(n, variances)]
    sw, k = sum(weights), len(arrays)
    center = sum(w * m for w, m in zip(weights, means)) / sw
    correction = sum((1 - w / sw) ** 2 / (ni - 1) for w, ni in zip(weights, n))
    f_value = sum(w * (m - center) ** 2 for w, m in zip(weights, means)) / (k - 1)
    f_value /= 1 + 2 * (k - 2) * correction / (k * k - 1)
    df2 = (k * k - 1) / (3 * correction)
    return f_value, df2, float(stats.f.sf(f_value, k - 1, df2))


def holm_reference(pairs):
    ordered = sorted(range(len(pairs)), key=lambda index: pairs[index][1])
    previous, result = 0.0, {}
    for rank, index in enumerate(ordered):
        previous = max(previous, pairs[index][1] * (len(pairs) - rank))
        result[pairs[index][0]] = min(1.0, previous)
    return result


def comparison_fingerprint(summary):
    keep = ("id", "p", "statistic", "df", "mean_difference", "hedges_g",
            "hedges_g_bootstrap_ci", "rank_biserial", "rank_biserial_bootstrap_ci",
            "hodges_lehmann_shift", "hl_bootstrap_ci", "posthoc", "multiplicity_family")
    return [{key: item.get(key) for key in keep} for item in summary["comparisons"]]


def main():
    core = Path(__file__).with_name("core_stats.py")
    audit = Path(__file__).with_name("audit_delivery.py")
    checks, failures = [], []

    def check(name, condition, detail=None):
        checks.append({"check": name, "ok": bool(condition), "detail": detail})
        if not condition:
            failures.append(name)

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        csv_path = root / "synthetic.csv"
        csv_path.write_text(
            "subject,arm,score,visit\n"
            "S1,A,10,2024-01-01\n"
            "S2,A,14,2024-01-02\n"
            "S3,A,,2024-02-30\n"
            "S4,A,20,2024-01-04\n"
            "S1,B,12,2024-01-05\n"
            "S2,B,NA,2024-01-06\n"
            "S3,B,NA,2024-01-07\n"
            "S5,B,18,2024-01-08\n"
            "S6,B,20,2024-01-09\n"
            "S6,A,24,2024-01-10\n",
            encoding="utf-8")
        plan = {
            "source": {"path": str(csv_path), "format": "csv", "encoding": "utf-8"},
            "columns": {
                "subject": {"type": "category"}, "arm": {"type": "category"},
                "score": {"type": "number", "missing": ["NA"], "unit": "u"},
                "visit": {"type": "date", "date_format": "%Y-%m-%d"},
            },
            "key": ["subject", "arm"], "duplicates": {"action": "retain"},
            "describe": [{"field": "score", "by": "arm"}, {"field": "visit"}],
            "comparisons": [
                {"id": "paired", "design": "paired", "outcome": "score", "group": "arm",
                 "groups": ["A", "B"], "subject": "subject", "target": "mean",
                 "bootstrap": 200, "seed": 7},
                {"id": "indep", "design": "independent", "outcome": "score", "group": "arm",
                 "groups": ["A", "B"], "target": "mean", "bootstrap": 300, "seed": 8},
            ],
        }
        plan_path = root / "plan.json"
        write_json(plan_path, plan)
        out = root / "out"
        run = run_tool(core, "--plan", plan_path, "--out", out)
        check("core_exit_zero", run.returncode == 0, run.stderr[-500:])
        if run.returncode != 0:
            print(json.dumps({"passed": False, "checks": checks}, ensure_ascii=False, indent=2))
            raise SystemExit(1)
        summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
        by_id = {item["id"]: item for item in summary["comparisons"]}
        paired, indep = by_id["paired"], by_id["indep"]

        check("paired_loss", math.isclose(paired["pairing_loss"], 4 / 6, rel_tol=1e-12),
              paired["pairing_loss"])
        check("unmatched_classification",
              paired["unmatched_subjects"]["A"]["subjects"] == ["S4"]
              and paired["unmatched_subjects"]["B"]["subjects"] == ["S5"],
              paired["unmatched_subjects"])
        missing_a = set(paired["outcome_missing_subjects"]["A"]["subjects"])
        missing_b = set(paired["outcome_missing_subjects"]["B"]["subjects"])
        check("outcome_missing_classification",
              missing_a == {"S3"} and missing_b == {"S2", "S3"},
              {"A": sorted(missing_a), "B": sorted(missing_b)})
        breakdown = paired["pairing_loss_breakdown"]
        check("loss_breakdown", breakdown["complete_pairs"] == 2
              and breakdown["candidate_subjects"] == 6
              and breakdown["unmatched_subjects_total"] == 2
              and breakdown["outcome_missing_any_side"] == 2
              and breakdown["sum_equals_candidate"], breakdown)
        check("paired_degraded", paired["status"] == "degraded"
              and paired["interpretation_limit"] == "descriptive_only", paired["status"])

        x, y = [10.0, 14.0, 20.0, 24.0], [12.0, 18.0, 20.0]
        nx, ny = len(x), len(y)
        mean_x, mean_y = sum(x) / nx, sum(y) / ny
        var_x = sum((v - mean_x) ** 2 for v in x) / (nx - 1)
        var_y = sum((v - mean_y) ** 2 for v in y) / (ny - 1)
        diff = mean_x - mean_y
        se = math.sqrt(var_x / nx + var_y / ny)
        df = (var_x / nx + var_y / ny) ** 2 / ((var_x / nx) ** 2 / (nx - 1)
                                               + (var_y / ny) ** 2 / (ny - 1))
        t_stat = diff / se
        p_value = 2 * stats.t.sf(abs(t_stat), df)
        pooled = math.sqrt(((nx - 1) * var_x + (ny - 1) * var_y) / (nx + ny - 2))
        g = diff / pooled * (1 - 3 / (4 * nx + 4 * ny - 9))
        check("welch_recompute",
              math.isclose(indep["mean_difference"], diff, rel_tol=1e-12)
              and math.isclose(indep["statistic"], t_stat, rel_tol=1e-10)
              and math.isclose(indep["df"], df, rel_tol=1e-10)
              and math.isclose(indep["p"], p_value, rel_tol=1e-8),
              {"mean_difference": indep["mean_difference"], "t": indep["statistic"],
               "df": indep["df"], "p": indep["p"]})
        check("hedges_g_recompute", math.isclose(indep["hedges_g"], g, rel_tol=1e-10),
              indep["hedges_g"])

        date_item = next(item for item in summary["describe"] if item["field"] == "visit")
        check("strict_date", date_item["min"] == "2024-01-01"
              and date_item["max"] == "2024-01-10", [date_item.get("min"), date_item.get("max")])
        changes = [json.loads(line) for line in
                   (out / "changes.jsonl").read_text(encoding="utf-8").splitlines() if line]
        check("invalid_date_recorded", any(item.get("field") == "visit"
                                           and item.get("action") == "conversion_failed"
                                           and item.get("source_row") == 3 for item in changes))
        check("description_figure", bool(date_item.get("figure"))
              and bool(date_item.get("figure_reason"))
              and Path(date_item["figure"]).is_file(), date_item.get("figure_reason"))

        manifest_path = out / "seal" / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        listed = {item["path"]: item for item in manifest["files"]}
        check("seal_required", all(rel in listed for rel in manifest["required"].values()),
              manifest["required"])
        check("seal_hashes", all((out / rel).is_file()
                                 and digest(out / rel) == item["sha256"]
                                 for rel, item in listed.items()))
        check("source_snapshot", manifest["source"].get("snapshot") in listed
              and listed[manifest["source"]["snapshot"]]["sha256"] == manifest["source"]["sha256"])

        clean_csv = root / "paired_clean.csv"
        clean_csv.write_text(
            "subject,period,value\n"
            "P1,pre,10\nP1,post,11\nP2,pre,10\nP2,post,8\n"
            "P3,pre,10\nP3,post,7\nP4,pre,10\nP4,post,5\n",
            encoding="utf-8")
        clean_plan = {
            "source": {"path": str(clean_csv), "format": "csv", "encoding": "utf-8"},
            "columns": {
                "subject": {"type": "category"}, "period": {"type": "category"},
                "value": {"type": "number", "unit": "u"},
            },
            "describe": [{"field": "value", "by": "period"}],
            "comparisons": [{
                "id": "paired_rank", "design": "paired", "outcome": "value",
                "group": "period", "groups": ["pre", "post"], "subject": "subject",
                "target": "distribution", "bootstrap": 50, "seed": 21,
            }],
        }
        clean_plan_path = root / "paired_clean_plan.json"
        write_json(clean_plan_path, clean_plan)
        clean_out = root / "paired_out"
        run = run_tool(core, "--plan", clean_plan_path, "--out", clean_out)
        check("paired_wilcoxon_exit_zero", run.returncode == 0, run.stderr[-500:])
        if run.returncode == 0:
            clean_summary = json.loads((clean_out / "summary.json").read_text(encoding="utf-8"))
            rank = clean_summary["comparisons"][0]
            check("paired_wilcoxon_walsh",
                  rank["n_pairs"] == 4 and math.isclose(rank["hl_paired_shift"], 2.25,
                                                        rel_tol=1e-12)
                  and math.isclose(rank["matched_rank_biserial"], 0.8, rel_tol=1e-12)
                  and math.isclose(rank["p"], 0.25, rel_tol=1e-8),
                  {"walsh": rank.get("hl_paired_shift"),
                   "r": rank.get("matched_rank_biserial"), "p": rank.get("p")})
            check("paired_bootstrap_ci",
                  rank["hl_paired_ci"]["valid"] == 50
                  and rank["hl_paired_ci"]["level"] == 0.95
                  and rank["hl_paired_ci"]["low"] <= rank["hl_paired_ci"]["high"],
                  rank.get("hl_paired_ci"))
            check("paired_figure", bool(rank.get("figure"))
                  and Path(rank["figure"]).is_file(), rank.get("figure"))

        multi_csv = root / "multi.csv"
        multi_csv.write_text(
            "group,value\n"
            "G1,1\nG1,2\nG1,3\nG1,4\n"
            "G2,2\nG2,4\nG2,6\nG2,8\n"
            "G3,5\nG3,6\nG3,7\nG3,9\n",
            encoding="utf-8")
        multi_plan = {
            "source": {"path": str(multi_csv), "format": "csv", "encoding": "utf-8"},
            "columns": {"group": {"type": "category"}, "value": {"type": "number", "unit": "u"}},
            "describe": [{"field": "value", "by": "group"}],
            "comparisons": [
                {"id": "multi_value", "design": "independent", "outcome": "value",
                 "group": "group", "groups": ["G1", "G2", "G3"], "target": "mean",
                 "bootstrap": 100, "seed": 11},
                {"id": "g1_g2_rank", "design": "independent", "outcome": "value",
                 "group": "group", "groups": ["G1", "G2"], "target": "distribution",
                 "bootstrap": 100, "seed": 12},
            ],
            "multiplicity": {"families": [{
                "name": "primary", "comparisons": ["multi_value", "g1_g2_rank"],
                "reason": "synthetic family check",
            }]},
        }
        multi_plan_path = root / "multi_plan.json"
        write_json(multi_plan_path, multi_plan)
        multi_out = root / "multi_out"
        run = run_tool(core, "--plan", multi_plan_path, "--out", multi_out)
        check("multi_exit_zero", run.returncode == 0, run.stderr[-500:])
        if run.returncode == 0:
            multi_summary = json.loads((multi_out / "summary.json").read_text(encoding="utf-8"))
            multi = {item["id"]: item for item in multi_summary["comparisons"]}["multi_value"]
            arrays = [[1.0, 2.0, 3.0, 4.0], [2.0, 4.0, 6.0, 8.0], [5.0, 6.0, 7.0, 9.0]]
            f_ref, df2_ref, p_ref = welch_anova_reference(arrays)
            values = [v for array in arrays for v in array]
            total = sum((v - sum(values) / len(values)) ** 2 for v in values)
            within = sum(sum((v - sum(array) / len(array)) ** 2 for v in array)
                         for array in arrays)
            eta_ref = (total - within) / total
            check("welch_anova_recompute",
                  math.isclose(multi["statistic"], f_ref, rel_tol=1e-10)
                  and math.isclose(multi["df"][1], df2_ref, rel_tol=1e-10)
                  and math.isclose(multi["p"], p_ref, rel_tol=1e-8)
                  and math.isclose(multi["descriptive_eta_squared"], eta_ref, rel_tol=1e-10),
                  {"F": multi.get("statistic"), "df2": multi.get("df")[1],
                   "p": multi.get("p"), "eta": multi.get("descriptive_eta_squared")})
            posthoc = multi["posthoc"]
            post_ref = holm_reference([
                (str(item["group_1"]) + "|" + str(item["group_2"]), item["p_raw"])
                for item in posthoc
            ])
            check("posthoc_holm_recompute",
                  len(posthoc) == 3
                  and math.isclose(posthoc[0]["mean_difference"], -2.5, rel_tol=1e-12)
                  and all(math.isclose(item["p_holm"],
                                       post_ref[str(item["group_1"]) + "|" + str(item["group_2"])],
                                       rel_tol=1e-12) for item in posthoc),
                  [item.get("p_holm") for item in posthoc])
            family = multi_summary["multiplicity_families"]
            primary = {item["id"]: item for item in multi_summary["comparisons"]}
            fam_ref = holm_reference([("multi_value", primary["multi_value"]["p"]),
                                      ("g1_g2_rank", primary["g1_g2_rank"]["p"])])
            check("family_holm_recompute",
                  len(family) == 1 and family[0]["method"] == "holm"
                  and len(family[0]["adjusted"]) == 2
                  and all(math.isclose(primary[cid]["multiplicity_family"]["p_adjusted"],
                                       fam_ref[cid], rel_tol=1e-12)
                          for cid in ("multi_value", "g1_g2_rank")),
                  family)
            multi_out2 = root / "multi_out_again"
            run2 = run_tool(core, "--plan", multi_plan_path, "--out", multi_out2)
            check("bootstrap_rerun_reproducible",
                  run2.returncode == 0
                  and json.loads((multi_out / "summary.json").read_text(encoding="utf-8"))
                  and comparison_fingerprint(multi_summary)
                  == comparison_fingerprint(json.loads(
                      (multi_out2 / "summary.json").read_text(encoding="utf-8"))))
            dirty = root / "dirty_out"
            dirty.mkdir()
            (dirty / "stale.txt").write_text("old artifact", encoding="utf-8")
            dirty_run = run_tool(core, "--plan", multi_plan_path, "--out", dirty)
            check("refuse_nonempty_output",
                  dirty_run.returncode != 0
                  and "必须为空" in (dirty_run.stdout + dirty_run.stderr)
                  and not (dirty / "summary.json").exists()
                  and (dirty / "stale.txt").is_file(), dirty_run.stdout[-300:])

        case_path = root / "case.json"
        write_json(case_path, {"case_id": "demo",
                               "output_contract": {"fields": ["metric", "note"]}})
        result_path = root / "result.json"
        result = {"case_id": "demo", "status": "success",
                  "sources": ["synthetic selfcheck evidence"],
                  "uncertainty": ["非正式夹具，不代表正式案例"],
                  "change_summary": "none", "metric": 1, "note": 2, "artifacts": {}}
        write_json(result_path, result)
        audit_run = run_tool(audit, case_path, result_path, multi_out)
        check("audit_valid_structure", audit_run.returncode == 0
              and json.loads(audit_run.stdout).get("valid_structure") is True,
              audit_run.stdout[-500:])
        missing_path = root / "result_missing.json"
        missing = dict(result)
        missing.pop("note")
        write_json(missing_path, missing)
        audit_missing = run_tool(audit, case_path, missing_path, multi_out)
        check("audit_detects_missing_field",
              audit_missing.returncode == 1
              and any("缺少契约字段: note" in error
                      for error in json.loads(audit_missing.stdout).get("errors", [])),
              audit_missing.stdout[-500:])
        tamper = root / "tamper_out"
        (tamper / "seal").mkdir(parents=True)
        write_json(tamper / "summary.json", {"status": "success", "source": {"sha256": "abc"}})
        write_json(tamper / "seal" / "manifest.json", {
            "required": {"summary": "summary.json"},
            "source": {"sha256": "abc", "snapshot": None},
            "files": [{"path": "summary.json", "sha256": "0" * 64, "bytes": 1}],
        })
        audit_tamper = run_tool(audit, case_path, result_path, tamper)
        check("audit_detects_hash_tamper",
              audit_tamper.returncode == 1
              and any("封存哈希不匹配" in error
                      for error in json.loads(audit_tamper.stdout).get("errors", [])),
              audit_tamper.stdout[-500:])

    report = {"passed": not failures, "failed": failures, "checks": checks,
              "scope": "合成数据实现自查，不代表正式案例或统计方法适当性认证"}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
