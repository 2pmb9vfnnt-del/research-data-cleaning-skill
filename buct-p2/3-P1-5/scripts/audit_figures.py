#!/usr/bin/env python3
import argparse, hashlib, json, math, platform, re, sqlite3, struct
import xml.etree.ElementTree as ET
from pathlib import Path
import matplotlib
import numpy as np
import pandas as pd
import scipy
from scipy.stats import t as student_t

ERRS = {"none", "sd", "sem", "ci95"}


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def digest_or_none(path):
    try:
        return digest(path) if Path(path).is_file() else None
    except OSError:
        return None


def close(a, b):
    if a is None or b is None:
        return a is None and b is None
    return math.isclose(float(a), float(b), rel_tol=1e-9, abs_tol=1e-9)


def load(source, root):
    path = (root / source["path"]).resolve()
    fmt = source.get("format", path.suffix.lstrip("."))
    if fmt == "csv":
        return pd.read_csv(path, encoding=source.get("encoding", "utf-8-sig"))
    if fmt == "tsv":
        return pd.read_csv(path, sep="\t", encoding=source.get("encoding", "utf-8-sig"))
    if fmt == "json":
        return pd.DataFrame(json.loads(path.read_text(encoding="utf-8-sig")))
    query = source.get("query")
    if query is None:
        query = 'SELECT * FROM "' + source["table"].replace('"', '""') + '"'
    query = query.strip().rstrip(";").strip()
    if not re.match(r"^(SELECT|WITH)\b", query, re.I) or ";" in query:
        raise ValueError("审计器拒绝非只读/多语句SQL")
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        con.execute("PRAGMA query_only=ON")
        return pd.read_sql_query(query, con)
    finally:
        con.close()


def used(fig):
    names = [fig.get(k) for k in ("x", "y", "group")] + fig.get("fields", [])
    names += [r["field"] for r in fig.get("filters", [])]
    return list(dict.fromkeys(n for n in names if n))


def project(spec, fig, raw):
    raw = raw.copy()
    raw.insert(0, "_row", np.arange(len(raw), dtype=int))
    dup = raw.drop(columns="_row").duplicated(keep="first")
    policy = spec["policy"]["duplicates"]
    if policy == "fail" and dup.any():
        raise ValueError("重复行策略被绕过")
    if policy == "drop_exact":
        raw = raw.loc[~dup].copy()
    fields, names = spec["fields"], used(fig)
    for name in names:
        role = fields[name]["role"]
        sent = spec["policy"].get("sentinels", {}).get(name, [])
        if sent:
            raw[name] = raw[name].replace(sent, np.nan)
        if role in {"continuous", "sequence"}:
            raw[name] = pd.to_numeric(raw[name], errors="raise")
        elif role == "datetime":
            raw[name] = pd.to_datetime(raw[name], errors="raise", format=fields[name].get("datetime_format"))
        else:
            raw[name] = raw[name].map(lambda x: x if pd.isna(x) else str(x))
    for rule in fig.get("filters", []):
        ser, op = raw[rule["field"]], rule["op"]
        if op == "in":
            mask = ser.isin(rule["value"])
        elif op in {"eq", "ne", "gt", "ge", "lt", "le"}:
            mask = {"eq": ser == rule["value"], "ne": ser != rule["value"],
                    "gt": ser > rule["value"], "ge": ser >= rule["value"],
                    "lt": ser < rule["value"], "le": ser <= rule["value"]}[op]
        else:
            raise ValueError("未知筛选符")
        raw = raw.loc[mask.fillna(False)].copy()
    miss = fig.get("missing", spec["policy"]["missing"])
    pair = fig["type"] == "heatmap" and miss == "pairwise"
    bad = raw[names].isna().any(axis=1)
    if miss == "exclude":
        raw = raw.loc[~bad].copy()
    elif miss == "fail" and bad.any():
        raise ValueError("缺失策略被绕过")
    elif not pair and miss != "fail":
        raise ValueError("未知缺失策略")
    if len(raw) == 0:
        raise ValueError("筛选后无数据")
    return raw


def cats(work, field, fig, cap):
    if not field:
        return [None]
    vals = list(dict.fromkeys(work[field].dropna().tolist()))
    order = fig.get("order", {}).get(field)
    if order is not None and (len(order) != len(vals) or set(order) != set(vals)):
        raise ValueError("类别顺序无效")
    vals = order or vals
    if len(vals) > cap:
        raise ValueError("类别数超过上限")
    return vals


def check_decl(fig):
    if fig.get("type") != "bar":
        if "stat" in fig or "error" in fig:
            raise ValueError("非柱状图不得声明 stat/error")
        return
    stat, err = fig.get("stat", "mean"), fig.get("error", "none")
    if stat not in {"mean", "raw"}:
        raise ValueError("未知柱状图 stat: " + str(stat))
    if err not in ERRS:
        raise ValueError("未知误差线定义: " + str(err))
    if stat == "raw" and (err != "none" or fig.get("group")):
        raise ValueError("raw 柱不得声明误差线或 group")


def expected_warnings(spec, fig, work, xcats, groups):
    out, mn = set(), int(spec["policy"].get("min_n", 3))
    for cat in xcats:
        for g in groups:
            part = work.loc[work[fig["x"]] == cat]
            if g is not None:
                part = part.loc[part[fig["group"]] == g]
            n, gs = len(part), (None if g is None else str(g))
            c = str(cat)
            if n == 0:
                out.add(("empty_cell", c, gs, None))
            else:
                if n < mn:
                    out.add(("small_n", c, gs, n))
                if fig["type"] == "bar" and fig.get("error", "none") != "none" and n < 2:
                    out.add(("error_not_drawn", c, gs, None))
    return out


def warn_tuple(w):
    code = w.get("code")
    g = w.get("group")
    return (code, str(w.get("category")), None if g is None else str(g),
            w.get("n") if code == "small_n" else None)


def png_check(path, exp):
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ["PNG签名无效"]
    width, height = struct.unpack(">II", data[16:24])
    expected = [exp["width_mm"] / 25.4 * exp["dpi"], exp["height_mm"] / 25.4 * exp["dpi"]]
    errors = []
    if any(abs(a - b) > 2 for a, b in zip((width, height), expected)):
        errors.append("PNG像素尺寸与物理尺寸/dpi不符")
    pos = data.find(b"pHYs")
    if pos < 0:
        errors.append("PNG缺少pHYs分辨率元数据")
    else:
        xppm, yppm, unit = struct.unpack(">IIB", data[pos + 4:pos + 13])
        if unit != 1 or any(abs(ppm * 0.0254 - exp["dpi"]) > 0.1 for ppm in (xppm, yppm)):
            errors.append("PNG dpi元数据不符")
    return errors


def check_values(spec, fig, work, item):
    kind, elems = item["type"], item.get("elements", [])
    errors = []
    def req(ok, msg):
        if not ok:
            errors.append(item["id"] + ": " + msg)
    if kind != fig["type"]:
        return [item["id"] + ": 报告图型与工单不一致"]
    if kind in {"bar", "box", "histogram", "heatmap"}:
        gids = [e.get("gid") for e in elems]
        req(all(isinstance(g, str) for g in gids) and len(set(gids)) == len(gids), "元素gid缺失或重复")
    if kind in {"scatter", "line"}:
        rows = [e.get("row") for e in elems]
        req(len(rows) == len(work) and len(set(rows)) == len(rows), "点数量或源行唯一性不一致")
        by = {int(e["row"]): e for e in elems if isinstance(e.get("row"), int)}
        for _, row in work.iterrows():
            e = by.get(int(row["_row"]))
            if e is None:
                req(False, "缺少源行点")
                continue
            role = spec["fields"][fig["x"]]["role"]
            xok = pd.Timestamp(e.get("x")) == pd.Timestamp(row[fig["x"]]) if role == "datetime" else \
                close(e.get("x"), row[fig["x"]]) if role in {"continuous", "sequence"} else \
                str(e.get("x")) == str(row[fig["x"]])
            req(xok and close(e.get("y"), row[fig["y"]]), "点值与源行不一致")
            if fig.get("group"):
                req(str(e.get("group")) == str(row[fig["group"]]), "点分组与源行不一致")
    elif kind == "bar":
        stat, err = fig.get("stat", "mean"), fig.get("error", "none")
        if stat == "raw":
            req(len(elems) == len(work), "原值柱数量与源行不一致")
            seen = set()
            for bar in elems:
                rows = bar.get("rows", [])
                req(bar.get("stat") == "raw" and bar.get("group") is None and len(rows) == 1 and
                    bar.get("n") == 1, "原值柱必须且只能绑定一个源行")
                if len(rows) != 1:
                    continue
                rid = int(rows[0])
                req(rid not in seen, "原值柱重复绑定源行")
                seen.add(rid)
                hit = work.loc[work["_row"] == rid]
                if len(hit) != 1:
                    req(False, "原值柱绑定到不存在的源行")
                    continue
                row = hit.iloc[0]
                req(str(row[fig["x"]]) == str(bar.get("category")) and
                    close(bar.get("value"), row[fig["y"]]), "原值柱类别或数值与绑定源行不一致")
            req(seen == set(work["_row"].astype(int)), "原值柱未覆盖全部保留源行")
        else:
            xcats = cats(work, fig["x"], fig, spec["policy"]["max_categories"])
            groups = cats(work, fig.get("group"), fig, spec["policy"]["max_categories"])
            expected = {}
            for xc in xcats:
                for gv in groups:
                    part = work.loc[work[fig["x"]] == xc]
                    if gv is not None:
                        part = part.loc[part[fig["group"]] == gv]
                    if len(part):
                        expected[(xc, gv)] = part
            got = {}
            for bar in elems:
                key = (bar.get("category"), bar.get("group"))
                req(key not in got, "柱元素重复")
                got[key] = bar
            req(set(got) == set(expected), "均值柱未覆盖应有分类/分组")
            for key, part in expected.items():
                bar = got.get(key)
                if not bar:
                    continue
                vals = part[fig["y"]].to_numpy(dtype=float)
                n, mean = len(vals), float(np.mean(vals))
                sd = float(np.std(vals, ddof=1)) if n > 1 else None
                sem = sd / math.sqrt(n) if sd is not None else None
                low = high = None
                if n > 1 and err in {"sd", "sem"}:
                    amount = sd if err == "sd" else sem
                    low, high = mean - amount, mean + amount
                elif n > 1 and err == "ci95":
                    half = float(student_t.ppf(0.975, n - 1)) * sem
                    low, high = mean - half, mean + half
                req(bar.get("stat") == "mean" and bar.get("error") == err and
                    set(bar.get("rows", [])) == set(part["_row"].astype(int)), "柱统计口径或源行不一致")
                req(bar.get("n") == n and close(bar.get("value"), mean) and close(bar.get("sd"), sd) and
                    close(bar.get("sem"), sem) and close(bar.get("low"), low) and
                    close(bar.get("high"), high), "柱均值/误差线复算不一致")
                req((bar.get("error_gid") is not None) == (low is not None), "误差线图元存在性不一致")
            gotw = {warn_tuple(w) for w in item.get("warnings", [])}
            req(expected_warnings(spec, fig, work, xcats, groups) <= gotw,
                "空组、小样本或未绘制误差线警告不完整")
    elif kind == "box":
        xcats = cats(work, fig["x"], fig, spec["policy"]["max_categories"])
        groups = cats(work, fig.get("group"), fig, spec["policy"]["max_categories"])
        expected = {}
        for xc in xcats:
            for gv in groups:
                part = work.loc[work[fig["x"]] == xc]
                if gv is not None:
                    part = part.loc[part[fig["group"]] == gv]
                if len(part):
                    expected[(xc, gv)] = part
        got = {}
        for box in elems:
            key = (box.get("category"), box.get("group"))
            req(key not in got, "箱线元素重复")
            got[key] = box
        req(set(got) == set(expected), "箱线未覆盖应有分类/分组")
        for key, part in expected.items():
            box = got.get(key)
            if not box:
                continue
            vals = part[fig["y"]].to_numpy(dtype=float)
            q1, med, q3 = np.percentile(vals, [25, 50, 75], method="linear")
            iqr = q3 - q1
            wlo = float(vals[vals >= q1 - 1.5 * iqr].min())
            whi = float(vals[vals <= q3 + 1.5 * iqr].max())
            req(box.get("n") == len(vals) and set(box.get("rows", [])) == set(part["_row"].astype(int)),
                "箱线源行不一致")
            req(all(close(a, b) for a, b in zip((q1, med, q3, vals.min(), vals.max(), wlo, whi),
                (box.get("q1"), box.get("median"), box.get("q3"), box.get("min"),
                 box.get("max"), box.get("whisker_low"), box.get("whisker_high")))),
                "箱线四分位数或须复算不一致")
        gotw = {warn_tuple(w) for w in item.get("warnings", [])}
        req(expected_warnings(spec, fig, work, xcats, groups) <= gotw, "箱线空组或小样本警告不完整")
    elif kind == "histogram":
        vals, bins = work[fig["x"]].to_numpy(dtype=float), fig.get("bins")
        edges = np.asarray(bins["edges"], dtype=float) if "edges" in bins else \
            np.histogram_bin_edges(vals, bins=bins.get("count"))
        req(len(elems) == len(edges) - 1, "直方图柱数不一致")
        by = {e.get("gid"): e for e in elems}
        for i in range(len(edges) - 1):
            e = by.get("%s:bin:%d" % (fig["id"], i))
            if e is None:
                req(False, "缺少直方图分箱")
                continue
            sel = work.loc[(work[fig["x"]] >= edges[i]) &
                           ((work[fig["x"]] < edges[i + 1]) if i + 2 < len(edges)
                            else (work[fig["x"]] <= edges[i + 1]))]
            req(close(e.get("left"), edges[i]) and close(e.get("right"), edges[i + 1]) and
                e.get("count") == len(sel) and set(e.get("rows", [])) == set(sel["_row"].astype(int)),
                "直方图边界、计数或源行不一致")
    elif kind == "heatmap":
        names = fig.get("fields", [])
        method = fig.get("method", "pearson")
        corr = work[names].corr(method=method, min_periods=2)
        counts = work[names].notna().astype(int).T.dot(work[names].notna().astype(int))
        cmap = matplotlib.colormaps["viridis"]
        got = {e.get("gid"): e for e in elems}
        req(len(got) == len(elems) == len(names) ** 2, "热图单元格不全或重复")
        for ri, rf in enumerate(names):
            for ci, cf in enumerate(names):
                e = got.get("%s:r%d:c%d" % (fig["id"], ri, ci))
                if e is None:
                    req(False, "缺少热图单元格")
                    continue
                val = corr.iloc[ri, ci]
                val = None if pd.isna(val) else float(val)
                fill = matplotlib.colors.to_hex(cmap(0.0 if val is None else (val + 1) / 2))
                req(e.get("row_field") == rf and e.get("column_field") == cf and
                    close(e.get("value"), val) and e.get("n") == int(counts.iloc[ri, ci]) and
                    e.get("fill") == fill, "相关系数、样本量或填充色不一致")
    return errors


def audit(root):
    root = Path(root).resolve()
    errors = []
    try:
        spec = json.loads((root / "frozen_spec.json").read_text(encoding="utf-8-sig"))
        report = json.loads((root / "audit.json").read_text(encoding="utf-8-sig"))
    except Exception as exc:
        return ["无法读取冻结工单或审计清单: " + str(exc)]
    if digest(root / "frozen_spec.json") != report.get("frozen_spec_sha256"):
        errors.append("冻结工单哈希不一致")
    if report.get("case_id") != spec.get("case_id"):
        errors.append("审计清单 case_id 与冻结工单不一致")
    for e in report.get("errors", []):
        errors.append("渲染期错误: " + str(e.get("error", e) if isinstance(e, dict) else e))
    sw = report.get("software", {})
    cur = {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__,
           "matplotlib": matplotlib.__version__, "scipy": scipy.__version__}
    for key, val in cur.items():
        if not sw.get(key):
            errors.append("审计清单缺少软件版本: " + key)
        elif sw.get(key) != val:
            errors.append("软件版本与渲染时不一致: " + key)
    frames = {}
    for name, source in spec["sources"].items():
        try:
            info = report["sources"][name]
            snap = root / info["snapshot"]
            if not snap.is_file() or digest(snap) != info["sha256"]:
                errors.append("源快照缺失或哈希不一致: " + name)
            frames[name] = load(source, root)
        except Exception as exc:
            errors.append("源 %s 重读失败: %s" % (name, exc))
    spec_figs = spec.get("figures", [])
    if not isinstance(spec_figs, list):
        errors.append("冻结工单 figures 必须是数组")
        spec_figs = []
    report_figs = report.get("figures", [])
    if not isinstance(report_figs, list):
        errors.append("审计清单 figures 必须是数组")
        report_figs = []
    if any(not isinstance(item, dict) for item in report_figs):
        errors.append("审计图集存在非对象项")
    spec_ids = [f.get("id") for f in spec_figs if isinstance(f, dict)]
    rep_ids = [item.get("id") for item in report_figs if isinstance(item, dict)]
    if len(rep_ids) != len(set(rep_ids)):
        errors.append("审计图集存在重复图id")
    if set(rep_ids) != set(spec_ids):
        errors.append("审计图集与冻结工单图集不一致")
    if not spec_ids:
        errors.append("冻结工单未声明图件")
    elif not rep_ids:
        errors.append("审计清单未包含任何图件")
    by_id = {f["id"]: f for f in spec_figs if isinstance(f, dict) and "id" in f}
    for item in report_figs:
        try:
            fig = by_id[item["id"]]
            check_decl(fig)
            if item["source"] != fig["source"]:
                raise ValueError("报告源与工单不一致")
            work = project(spec, fig, frames[fig["source"]])
            data = pd.read_csv(root / item["data_csv"])
            if data["_row"].astype(int).tolist() != work["_row"].astype(int).tolist() or \
               digest(root / item["data_csv"]) != item["data_sha256"]:
                errors.append(item["id"] + ": 逐图CSV源行或哈希不一致")
            errors += check_values(spec, fig, work, item)
            for artifact in item["artifacts"].values():
                path = root / artifact["path"]
                if not path.is_file() or digest(path) != artifact["sha256"]:
                    errors.append(item["id"] + ": 图件缺失或哈希不一致")
            svg = ET.parse(root / item["artifacts"]["svg"]["path"]).getroot()
            ids = {e.attrib.get("id") for e in svg.iter() if e.attrib.get("id")}
            expected = {e.get("gid") for e in item["elements"]}
            expected |= {e.get("error_gid") for e in item["elements"] if e.get("error_gid")}
            actual = {g for g in ids if g.startswith(item["id"] + ":")}
            if expected != actual or None in expected:
                errors.append(item["id"] + ": SVG图元集合与声明不一致")
            if not any(e.tag.endswith("text") for e in svg.iter()):
                errors.append(item["id"] + ": SVG不含可编辑文本")
            if not (root / item["artifacts"]["pdf"]["path"]).read_bytes().startswith(b"%PDF-"):
                errors.append(item["id"] + ": PDF签名无效")
            errors += [item["id"] + ": " + e for e in png_check(
                root / item["artifacts"]["png"]["path"], item["export"])]
            cap = (root / item["caption_path"]).read_text(encoding="utf-8")
            if item["caption"] not in cap or "SHA-256" not in cap:
                errors.append(item["id"] + ": 图注与声明不一致")
        except Exception as exc:
            errors.append(str(item.get("id")) + ": 独立复算失败: " + str(exc))
    return errors


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--report", required=True)
    args = parser.parse_args()
    root = Path(args.out).resolve()
    errors = audit(root)
    result = {"status": "passed" if not errors else "failed", "errors": errors,
              "audit_sha256": digest_or_none(root / "audit.json"),
              "frozen_spec_sha256": digest_or_none(root / "frozen_spec.json"),
              "scope": ["源行与逐图CSV", "点值、原值柱唯一源行绑定、均值柱整组统计",
                        "直方图/箱线含whisker/相关及热图填充色复算", "预期图元全集与SVG图元集合",
                        "空组、小样本与误差线警告", "图注、PDF签名、PNG像素与dpi、文件哈希",
                        "审计图集与冻结工单图集一致性"],
              "not_established": ["任务语义完整覆盖", "缩栏后无裁切", "灰度与色觉障碍可读性",
                                  "分组柱和箱线的填充纹理或点形与图例一致性",
                                  "PDF字体嵌入", "跨环境逐字节一致"]}
    Path(args.report).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "error_count": len(errors)}, ensure_ascii=False))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
