#!/usr/bin/env python3
"""合成数组接口自测：不读取正式案例，不构成测评结果。"""
import importlib.util
from pathlib import Path

import numpy as np

CORE = Path(__file__).with_name("core_stats.py")
spec = importlib.util.spec_from_file_location("core_stats", CORE)
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)


def main():
    x = np.array([1., 2., 3., 4., 5., 6.])
    y = np.array([2., 3., 4., 5., 6., 7.])
    a = cs.mean_two(x, y, "welch_t", 200, 7, 0.05)
    b = cs.mean_two(x, y, "welch_t", 200, 7, 0.10)
    c = cs.mean_two(x, y, "welch_t", 200, 7, 0.05)
    assert a["ci_level"] == 0.95 and b["ci_level"] == 0.90
    assert b["difference_ci"][0] >= a["difference_ci"][0]
    assert b["difference_ci"][1] <= a["difference_ci"][1]
    assert a["difference_ci"] == c["difference_ci"]
    assert a["hedges_g_bootstrap_ci"] == c["hedges_g_bootstrap_ci"]
    for bad in ({"alpha": 1.5}, {"alpha": 0}, {"alpha": -0.1},
                {"bootstrap": -1}, {"seed": 1.5}):
        try:
            cs.params(bad)
            raise AssertionError("非法参数应失败: " + repr(bad))
        except ValueError:
            pass
    try:
        cs.validate_comparison("mann_whitney", 2, "independent", "mean")
        raise AssertionError("目标—方法不一致应失败")
    except ValueError:
        pass
    dup = {"pre": [{"subject": "a", "_outcome": 1.0, "_source_row": 1},
                   {"subject": "a", "_outcome": None, "_source_row": 2},
                   {"subject": "b", "_outcome": 2.0, "_source_row": 3}],
           "post": [{"subject": "a", "_outcome": 2.0, "_source_row": 4},
                    {"subject": "b", "_outcome": 3.0, "_source_row": 5}]}
    try:
        cs.paired_arrays(dup, "subject")
        raise AssertionError("含缺失结局的重复受试者键应失败")
    except ValueError:
        pass
    recs = {"pre": [{"subject": None, "_outcome": 9.0, "_source_row": 1},
                    {"subject": "a", "_outcome": None, "_source_row": 2},
                    {"subject": "b", "_outcome": 2.0, "_source_row": 3},
                    {"subject": "c", "_outcome": 4.0, "_source_row": 4}],
            "post": [{"subject": "a", "_outcome": 1.5, "_source_row": 5},
                     {"subject": "b", "_outcome": 2.5, "_source_row": 6},
                     {"subject": "c", "_outcome": 4.5, "_source_row": 7},
                     {"subject": "d", "_outcome": 6.0, "_source_row": 8}]}
    p = cs.paired_arrays(recs, "subject")
    assert p["common"] == ["b", "c"] and p["unpaired"] == ["d"]
    assert p["incomplete"] == ["a"]
    assert p["before"] == [3, 4]
    assert p["missing_subject_rows"]["pre"] == [1]
    assert len(p["x"]) == 2 and len(p["y"]) == 2
    assert cs.walsh_median(np.array([1., 2., 3.])) == 2.0
    pairs = cs.dunn([np.array([1., 2., 3.]), np.array([2., 3., 4.]), np.array([3., 4., 5.])],
                    ["a", "b", "c"], 50, 11, 0.05, [])
    assert len(pairs) == 3 and all("hl_bootstrap_ci" in q and "p_holm" in q for q in pairs)
    print("self_test ok")


if __name__ == "__main__":
    main()
