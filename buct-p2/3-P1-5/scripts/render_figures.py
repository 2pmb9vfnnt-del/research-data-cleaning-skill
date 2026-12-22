#!/usr/bin/env python3
import argparse, copy, hashlib, json, math, platform, re, shutil, sqlite3
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
import numpy as np
import pandas as pd
import scipy
from scipy.stats import t as student_t

COLORS = ["#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9"]
MARKERS = ["o", "s", "^", "D", "v", "P"]
LINES = ["-", "--", ":", "-."]
ERRS = {"none", "sd", "sem", "ci95"}
BASE = {"id", "type", "source", "title", "filters", "missing"}
TYPE_KEYS = {
    "scatter": BASE | {"x", "y", "group", "x_label", "y_label", "x_scale", "y_scale"},
    "line": BASE | {"x", "y", "group", "x_label", "y_label", "x_scale", "y_scale", "line_order"},
    "histogram": BASE | {"x", "x_label", "x_scale", "bins"},
    "box": BASE | {"x", "y", "group", "order", "x_label", "y_label", "y_scale", "show_points"},
    "bar": BASE | {"x", "y", "group", "order", "x_label", "y_label", "stat", "error"},
    "heatmap": BASE | {"fields", "method"},
}


def save_json(path, value):
    def normal(x):
        if isinstance(x, np.generic):
            x = x.item()
        if isinstance(x, float) and not math.isfinite(x):
            return None
        if isinstance(x, pd.Timestamp):
            return x.isoformat()
        if isinstance(x, dict):
            return {str(k): normal(v) for k, v in x.items()}
        if isinstance(x, (list, tuple)):
            return [normal(v) for v in x]
        return x
    Path(path).write_text(json.dumps(normal(value), ensure_ascii=False, indent=2,
                                    allow_nan=False) + "\n", encoding="utf-8")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_source(source, base):
    if "rows" in source:
        return pd.DataFrame(source["rows"])
    raw = source.get("path", "")
    if not raw or re.match(r"^[a-z]+://", raw, re.I):
        raise ValueError("仅接受存在的本地文件或内联 rows")
    path = Path(raw)
    path = (base / path).resolve() if not path.is_absolute() else path.resolve()
    fmt = source.get("format", path.suffix.lower().lstrip("."))
    if fmt == "csv":
        return pd.read_csv(path, encoding=source.get("encoding", "utf-8-sig"))
    if fmt == "tsv":
        return pd.read_csv(path, sep="\t", encoding=source.get("encoding", "utf-8-sig"))
    if fmt == "json":
        return pd.DataFrame(json.loads(path.read_text(encoding="utf-8-sig")))
    if fmt in {"sqlite", "sqlite3", "db"}:
        query = source.get("query")
        if query is None:
            table = source.get("table")
            if not table or "\x00" in table:
                raise ValueError("SQLite 需要 table 或 query")
            query = 'SELECT * FROM "' + table.replace('"', '""') + '"'
        query = query.strip().rstrip(";").strip()
        if not re.match(r"^(SELECT|WITH)\b", query, re.I) or ";" in query or "\x00" in query:
            raise ValueError("SQLite 仅允许单条 SELECT/WITH 查询")
        con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            con.execute("PRAGMA query_only=ON")
            return pd.read_sql_query(query, con)
        finally:
            con.close()
    raise ValueError("不支持的数据格式: " + str(fmt))


def field_names(fig):
    names = [fig.get(k) for k in ("x", "y", "group")] + fig.get("fields", [])
    names += [r.get("field") for r in fig.get("filters", [])]
    return list(dict.fromkeys(n for n in names if n))


def prepare(spec, fig, raw):
    fields, names = spec["fields"], field_names(fig)
    work = raw.copy()
    for name in names:
        if name not in fields or name not in work:
            raise ValueError("字段未声明或不存在: " + str(name))
        dec, role = fields[name], fields[name].get("role")
        if "label" not in dec or "unit" not in dec:
            raise ValueError("字段必须声明 label 和 unit: " + name)
        sent = spec["policy"].get("sentinels", {}).get(name, [])
        if sent:
            work[name] = work[name].replace(sent, np.nan)
        if role in {"continuous", "sequence"}:
            work[name] = pd.to_numeric(work[name], errors="raise")
        elif role == "datetime":
            work[name] = pd.to_datetime(work[name], errors="raise", format=dec.get("datetime_format"))
        elif role in {"category", "identifier"}:
            work[name] = work[name].map(lambda x: x if pd.isna(x) else str(x))
        else:
            raise ValueError("未知字段角色: " + str(role))
    flog = []
    for rule in fig.get("filters", []):
        ser, op, before = work[rule["field"]], rule["op"], len(work)
        if op == "in":
            mask = ser.isin(rule["value"])
        elif op in {"eq", "ne", "gt", "ge", "lt", "le"}:
            mask = {"eq": ser == rule["value"], "ne": ser != rule["value"],
                    "gt": ser > rule["value"], "ge": ser >= rule["value"],
                    "lt": ser < rule["value"], "le": ser <= rule["value"]}[op]
        else:
            raise ValueError("不支持的筛选: " + str(op))
        work = work.loc[mask.fillna(False)].copy()
        flog.append({"rule": rule, "before": before, "after": len(work)})
    missing = fig.get("missing", spec["policy"]["missing"])
    pair = fig["type"] == "heatmap" and missing == "pairwise"
    if missing not in {"fail", "exclude", "pairwise"} or (missing == "pairwise" and not pair):
        raise ValueError("missing 只能为 fail/exclude；热图另可用 pairwise")
    counts = {n: int(work[n].isna().sum()) for n in names}
    bad = work[names].isna().any(axis=1) if names else pd.Series(False, index=work.index)
    if missing == "fail" and bad.any():
        raise ValueError("所需字段存在缺失: " + str(counts))
    before = len(work)
    if missing == "exclude":
        work = work.loc[~bad].copy()
    for name in names:
        if fields[name]["role"] in {"continuous", "sequence"}:
            vals = work[name].to_numpy(dtype=float, na_value=np.nan)
            if np.isinf(vals).any():
                raise ValueError("字段含非有限值: " + name)
    if len(work) == 0:
        raise ValueError("筛选或缺失排除后无数据")
    quality = {"input_rows": len(raw), "filters": flog, "missing": missing,
               "missing_counts": counts, "missing_excluded": before - len(work),
               "retained_rows": len(work)}
    return work, quality


def cats(work, field, fig, cap):
    if not field:
        return [None]
    vals = list(dict.fromkeys(work[field].dropna().tolist()))
    order = fig.get("order", {}).get(field)
    if order is not None and (len(order) != len(vals) or set(order) != set(vals)):
        raise ValueError("类别顺序必须无重复地覆盖全部观测类别: " + field)
    vals = order or vals
    if len(vals) > cap:
        raise ValueError("类别数超过上限，需显式筛选或拆图: " + field)
    return vals


def lab(fields, name, fig, axis):
    if not name:
        return ""
    unit = fields[name]["unit"]
    return (fig.get(axis + "_label") or fields[name]["label"]) + (" (" + unit + ")" if unit else "")


def summary(vals, err):
    if err not in ERRS:
        raise ValueError("未知误差线定义: " + str(err))
    vals = np.asarray(vals, dtype=float)
    n = len(vals)
    mean = float(np.mean(vals)) if n else None
    sd = float(np.std(vals, ddof=1)) if n > 1 else None
    sem = sd / math.sqrt(n) if sd is not None else None
    low = high = None
    if n > 1 and err in {"sd", "sem"}:
        amount = sd if err == "sd" else sem
        low, high = mean - amount, mean + amount
    elif n > 1 and err == "ci95":
        half = float(student_t.ppf(0.975, n - 1)) * sem
        low, high = mean - half, mean + half
    return mean, n, sd, sem, low, high


def check_fig(fig, spec):
    fid, kind = fig.get("id", ""), fig.get("type")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", str(fid)) or kind not in TYPE_KEYS:
        raise ValueError("图 id 或图型无效")
    unknown = set(fig) - TYPE_KEYS[kind]
    if unknown:
        raise ValueError("存在未实现图工单字段: " + str(sorted(unknown)))
    if fig.get("source") not in spec.get("sources", {}):
        raise ValueError("图引用了不存在的源: " + str(fig.get("source")))
    if kind == "bar":
        stat, err = fig.get("stat", "mean"), fig.get("error", "none")
        if stat not in {"mean", "raw"}:
            raise ValueError("柱状图 stat 只能为 mean/raw: " + str(stat))
        if err not in ERRS:
            raise ValueError("柱状图 error 只能为 none/sd/sem/ci95: " + str(err))
        if stat == "raw" and (err != "none" or fig.get("group")):
            raise ValueError("raw 柱不得声明误差线或 group")


def warnings_for(spec, fig, work, xcats, groups):
    out, mn = [], int(spec["policy"].get("min_n", 3))
    for cat in xcats:
        for g in groups:
            part = work.loc[work[fig["x"]] == cat]
            if g is not None:
                part = part.loc[part[fig["group"]] == g]
            n = len(part)
            c, gs = str(cat), (None if g is None else str(g))
            if n == 0:
                out.append({"code": "empty_cell", "category": c, "group": gs})
                continue
            if n < mn:
                out.append({"code": "small_n", "category": c, "group": gs, "n": n, "min_n": mn})
            if fig["type"] == "bar" and fig.get("error", "none") != "none" and n < 2:
                out.append({"code": "error_not_drawn", "category": c, "group": gs, "n": n})
    return out


def caption_for(fig, fields, quality, source_hash):
    kind, fid = fig["type"], fig["id"]
    text = ["图 " + fid + "。图型：" + kind + "。"]
    if kind == "heatmap":
        text.append("单元格为 " + fig.get("method", "pearson") + " 相关系数，n 为该变量对的完整观测数。")
    else:
        text.append("横轴：" + lab(fields, fig.get("x"), fig, "x") +
                    "；纵轴：" + lab(fields, fig.get("y"), fig, "y") + "。")
    if kind == "bar":
        if fig.get("stat", "mean") == "raw":
            text.append("每根柱绑定一个源行，柱高为原始观测值。")
        else:
            defs = {"none": "无误差线", "sd": "误差线为样本标准差（ddof=1）",
                    "sem": "误差线为均值标准误（SD/√n，ddof=1）",
                    "ci95": "误差线为均值的双侧95% Student-t置信区间"}
            text.append("柱高为算术均值；" + defs[fig.get("error", "none")] + "。")
    if kind == "box":
        text.append("箱体为线性插值四分位数，须为1.5×IQR内最远观测；散点显示保留原值。")
    if quality.get("warnings"):
        text.append("警告：本图记录 %d 条空组、小样本或未绘制误差线说明，详见 audit.json。" %
                    len(quality["warnings"]))
    text.append("输入 %d 行，本图保留 %d 行；缺失规则：%s。" %
                (quality["input_rows"], quality["retained_rows"], quality["missing"]))
    text.append("筛选与排除数量见 audit.json；源快照 SHA-256：" + source_hash + "。")
    return "".join(text)


def render_one(spec, fig, raw, out, source_hash):
    check_fig(fig, spec)
    fid, kind = fig["id"], fig["type"]
    work, quality = prepare(spec, fig, raw)
    fields, exp = spec["fields"], spec["export"]
    width, height, dpi = exp["width_mm"], exp["height_mm"], exp["dpi"]
    if dpi < 300 or exp.get("font_size", 8) < 6:
        raise ValueError("dpi 至少300且字号至少6 pt")
    plt.rcdefaults()
    plt.rcParams.update({"font.family": exp.get("font_family", ["DejaVu Sans"]),
                         "font.size": exp.get("font_size", 8), "svg.fonttype": "none",
                         "pdf.fonttype": 42, "axes.unicode_minus": False})
    f, ax = plt.subplots(figsize=(width / 25.4, height / 25.4), constrained_layout=True)
    ax.grid(True, color="#DDDDDD", linewidth=0.45, zorder=0)
    if fig.get("title"):
        ax.set_title(fig["title"])
    xs, ys = fig.get("x_scale", "linear"), fig.get("y_scale", "linear")
    if xs not in {"linear", "log"} or ys not in {"linear", "log"}:
        raise ValueError("坐标轴仅支持 linear/log")
    def check_log(pairs):
        for name, scale in pairs:
            if scale == "log":
                if fields[name]["role"] not in {"continuous", "sequence"}:
                    raise ValueError("对数轴只适用于数值字段: " + name)
                if (work[name].dropna() <= 0).any():
                    raise ValueError("对数轴存在非正值: " + name)
    gn = fig.get("group")
    if gn and fields[gn]["role"] != "category":
        raise ValueError("group 必须为 category 字段")
    groups = cats(work, gn, fig, spec["policy"]["max_categories"])
    elements, series, warnings = [], [], []

    if kind in {"scatter", "line"}:
        if not fig.get("x") or not fig.get("y"):
            raise ValueError("散点/折线图需要 x 和 y")
        if kind == "line" and fields[fig["x"]]["role"] not in {"continuous", "sequence", "datetime"}:
            raise ValueError("折线图 x 必须为连续、序列或日期字段")
        check_log([(fig["x"], xs), (fig["y"], ys)])
        for gi, gv in enumerate(groups):
            part = work if gv is None else work.loc[work[gn] == gv]
            if kind == "line":
                order = fig.get("line_order", "input")
                if order == "sort_x":
                    part = part.sort_values(fig["x"], kind="stable")
                elif order != "input":
                    raise ValueError("line_order 只能为 input/sort_x")
                elif not part[fig["x"]].is_monotonic_increasing:
                    raise ValueError("折线输入未单调排列，请显式 sort_x")
            gid = "%s:series:%d" % (fid, gi)
            if kind == "line":
                obj = ax.plot(part[fig["x"]], part[fig["y"]], color=COLORS[gi % len(COLORS)],
                              linestyle=LINES[gi % len(LINES)], marker=MARKERS[gi % len(MARKERS)],
                              label=str(gv) if gv is not None else None)[0]
            else:
                obj = ax.scatter(part[fig["x"]], part[fig["y"]], color=COLORS[gi % len(COLORS)],
                                 marker=MARKERS[gi % len(MARKERS)], s=25, edgecolor="black",
                                 linewidth=0.3, label=str(gv) if gv is not None else None)
            obj.set_gid(gid)
            series.append({"group": gv, "gid": gid, "color": COLORS[gi % len(COLORS)]})
            for _, row in part.iterrows():
                elements.append({"gid": gid, "row": int(row["_row"]), "x": row[fig["x"]],
                                 "y": float(row[fig["y"]]), "group": gv})
        if gn:
            ax.legend(frameon=False)
    elif kind == "histogram":
        if gn:
            raise ValueError("分组直方图请拆为单独图")
        if fields[fig["x"]]["role"] not in {"continuous", "sequence"}:
            raise ValueError("直方图 x 必须为数值字段")
        check_log([(fig["x"], xs)])
        vals, bins = work[fig["x"]].to_numpy(dtype=float), fig.get("bins")
        if not isinstance(bins, dict):
            raise ValueError("直方图必须显式声明 bins")
        edges = np.asarray(bins["edges"], dtype=float) if "edges" in bins else \
            np.histogram_bin_edges(vals, bins=bins.get("count"))
        if len(edges) < 2 or not np.all(np.diff(edges) > 0):
            raise ValueError("直方图边界必须严格递增")
        patches = ax.hist(vals, bins=edges, color=COLORS[0], edgecolor="black", alpha=0.7)[2]
        for i, patch in enumerate(patches):
            sel = work.loc[(work[fig["x"]] >= edges[i]) &
                           ((work[fig["x"]] < edges[i + 1]) if i + 2 < len(edges)
                            else (work[fig["x"]] <= edges[i + 1]))]
            gid = "%s:bin:%d" % (fid, i)
            patch.set_gid(gid)
            elements.append({"gid": gid, "left": float(edges[i]), "right": float(edges[i + 1]),
                             "count": len(sel), "rows": sel["_row"].astype(int).tolist()})
        outside = int(((vals < edges[0]) | (vals > edges[-1])).sum())
        if outside:
            quality["outside_bins"] = outside
            warnings.append({"code": "outside_bins", "n": outside})
        ax.set_ylabel("Count (observations)")
        ax.set_ylim(bottom=0)
    elif kind in {"box", "bar"}:
        if not fig.get("x") or not fig.get("y") or fields[fig["x"]]["role"] != "category":
            raise ValueError("箱线/柱状图需要分类 x 和数值 y")
        if fields[fig["y"]]["role"] not in {"continuous", "sequence"}:
            raise ValueError("箱线/柱状图 y 必须为数值字段")
        check_log([(fig["y"], ys)])
        xcats = cats(work, fig["x"], fig, spec["policy"]["max_categories"])
        stat, err = fig.get("stat", "mean"), fig.get("error", "none")
        warnings = warnings_for(spec, fig, work, xcats, groups)
        wg = 0.8 / len(groups)
        for xi, xc in enumerate(xcats):
            for gi, gv in enumerate(groups):
                part = work.loc[work[fig["x"]] == xc]
                if gv is not None:
                    part = part.loc[part[gn] == gv]
                vals, pos = part[fig["y"]].to_numpy(dtype=float), xi - 0.4 + wg * (gi + 0.5)
                gid = "%s:x%d:g%d" % (fid, xi, gi)
                if kind == "box":
                    if not len(vals):
                        continue
                    bp = ax.boxplot([vals], positions=[pos], widths=wg * 0.85,
                                    showfliers=False, patch_artist=True,
                                    boxprops={"facecolor": COLORS[gi % len(COLORS)], "alpha": 0.4})
                    bp["boxes"][0].set_gid(gid)
                    if fig.get("show_points", True):
                        offsets = np.linspace(-0.08 * wg, 0.08 * wg, len(vals))
                        ax.scatter(np.full(len(vals), pos) + offsets, vals, s=12,
                                   color=COLORS[gi % len(COLORS)], edgecolor="black", linewidth=0.25)
                    q1, med, q3 = np.percentile(vals, [25, 50, 75], method="linear")
                    iqr = q3 - q1
                    wlo = float(vals[vals >= q1 - 1.5 * iqr].min())
                    whi = float(vals[vals <= q3 + 1.5 * iqr].max())
                    elements.append({"gid": gid, "category": xc, "group": gv, "n": len(vals),
                                     "q1": q1, "median": med, "q3": q3, "min": float(vals.min()),
                                     "max": float(vals.max()), "whisker_low": wlo,
                                     "whisker_high": whi, "rows": part["_row"].astype(int).tolist()})
                elif stat == "raw":
                    for ri, (_, row) in enumerate(part.iterrows()):
                        rpos = xi - 0.35 + 0.7 * (ri + 0.5) / len(part)
                        rgid = "%s:x%d:r%d" % (fid, xi, ri)
                        patch = ax.bar([rpos], [row[fig["y"]]], width=0.6 / len(part),
                                       color=COLORS[0], edgecolor="black")[0]
                        patch.set_gid(rgid)
                        elements.append({"gid": rgid, "category": xc, "group": None,
                                         "value": float(row[fig["y"]]), "n": 1,
                                         "rows": [int(row["_row"])], "stat": "raw"})
                else:
                    mean, n, sd, sem, low, high = summary(vals, err)
                    if not n:
                        continue
                    patch = ax.bar([pos], [mean], width=wg * 0.9,
                                   color=COLORS[gi % len(COLORS)], edgecolor="black")[0]
                    patch.set_gid(gid)
                    error_gid = None
                    if low is not None:
                        error_gid = gid + ":error"
                        line = ax.plot([pos, pos], [low, high], color="black", linewidth=0.8)[0]
                        line.set_gid(error_gid)
                    ax.text(pos, max(0, mean), "n=%d" % n, ha="center", va="bottom",
                            fontsize=max(6, exp.get("font_size", 8) - 1))
                    elements.append({"gid": gid, "error_gid": error_gid, "category": xc,
                                     "group": gv, "value": mean, "n": n, "sd": sd, "sem": sem,
                                     "low": low, "high": high, "stat": "mean", "error": err,
                                     "rows": part["_row"].astype(int).tolist()})
        ax.set_xticks(range(len(xcats)), xcats)
        if gn:
            ax.legend(handles=[Line2D([0], [0], color=COLORS[i % len(COLORS)],
                                      marker=MARKERS[i % len(MARKERS)], linestyle="None",
                                      label=str(g)) for i, g in enumerate(groups)], frameon=False)
    else:
        names = fig.get("fields", [])
        if len(names) < 2 or len(set(names)) != len(names):
            raise ValueError("热图至少需两个不同字段")
        if any(fields[n]["role"] not in {"continuous", "sequence"} for n in names):
            raise ValueError("热图字段必须为数值字段")
        method = fig.get("method", "pearson")
        if method not in {"pearson", "spearman"}:
            raise ValueError("相关方法只能为 pearson/spearman")
        corr = work[names].corr(method=method, min_periods=2)
        counts = work[names].notna().astype(int).T.dot(work[names].notna().astype(int))
        cmap = matplotlib.colormaps["viridis"]
        for ri, rf in enumerate(names):
            for ci, cf in enumerate(names):
                val = corr.iloc[ri, ci]
                val = None if pd.isna(val) else float(val)
                normalized = 0.0 if val is None else (val + 1) / 2
                gid = "%s:r%d:c%d" % (fid, ri, ci)
                patch = Rectangle((ci, len(names) - 1 - ri), 1, 1,
                                  facecolor=cmap(normalized), edgecolor="white")
                ax.add_patch(patch)
                patch.set_gid(gid)
                ax.text(ci + 0.5, len(names) - 1 - ri + 0.5,
                        "NA" if val is None else "%.3f\nn=%d" % (val, counts.iloc[ri, ci]),
                        ha="center", va="center", fontsize=max(6, exp.get("font_size", 8) - 1))
                elements.append({"gid": gid, "row_field": rf, "column_field": cf,
                                 "value": val, "n": int(counts.iloc[ri, ci]),
                                 "fill": matplotlib.colors.to_hex(cmap(normalized))})
        labels = [fields[n]["label"] + (" (" + fields[n]["unit"] + ")" if fields[n]["unit"] else "")
                  for n in names]
        ax.set_xticks(np.arange(len(names)) + 0.5, labels, rotation=35, ha="right")
        ax.set_yticks(np.arange(len(names)) + 0.5, list(reversed(labels)))
        ax.set_xlim(0, len(names)); ax.set_ylim(0, len(names)); ax.set_aspect("equal"); ax.grid(False)
        scalar = matplotlib.cm.ScalarMappable(norm=matplotlib.colors.Normalize(-1, 1), cmap=cmap)
        f.colorbar(scalar, ax=ax, label=method.capitalize() + " correlation (unitless)")
    if kind != "heatmap":
        ax.set_xlabel(lab(fields, fig.get("x"), fig, "x"))
        if kind != "histogram":
            ax.set_ylabel(lab(fields, fig.get("y"), fig, "y"))
        ax.set_xscale(xs); ax.set_yscale(ys)
    quality["warnings"] = warnings
    f.canvas.draw()
    figdir = out / "figures"
    figdir.mkdir(exist_ok=True)
    artifacts = {}
    for ext in ("svg", "pdf", "png"):
        path = figdir / (fid + "." + ext)
        f.savefig(path, dpi=dpi if ext == "png" else None)
        artifacts[ext] = {"path": str(path.relative_to(out)), "sha256": sha(path)}
    plt.close(f)
    data_path = figdir / (fid + "_data.csv")
    work.to_csv(data_path, index=False)
    caption = caption_for(fig, fields, quality, source_hash)
    cap_path = figdir / (fid + "_caption.md")
    cap_path.write_text(caption + "\n", encoding="utf-8")
    return {"id": fid, "type": kind, "source": fig["source"], "quality": quality,
            "warnings": warnings, "axis": {"x": lab(fields, fig.get("x"), fig, "x"),
            "y": lab(fields, fig.get("y"), fig, "y"), "x_scale": xs, "y_scale": ys},
            "series": series, "elements": elements, "artifacts": artifacts,
            "data_csv": str(data_path.relative_to(out)), "data_sha256": sha(data_path),
            "caption_path": str(cap_path.relative_to(out)), "caption": caption,
            "export": {"width_mm": width, "height_mm": height, "dpi": dpi}}


def run(spec_path, out):
    spec_path, out = Path(spec_path).resolve(), Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    (out / "sources").mkdir(exist_ok=True)
    spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    pol = spec.get("policy")
    if not isinstance(pol, dict) or pol.get("missing") not in {"fail", "exclude"} or \
       pol.get("duplicates") not in {"fail", "keep", "drop_exact"}:
        raise ValueError("policy.missing 或 policy.duplicates 无效")
    mn = pol.get("min_n", 3)
    if not isinstance(mn, int) or mn < 1:
        raise ValueError("policy.min_n 必须为正整数")
    frozen = copy.deepcopy(spec)
    sources, raw_frames = {}, {}
    for name, source in spec["sources"].items():
        if "rows" in source:
            snap = out / "sources" / (name + ".json")
            save_json(snap, source["rows"])
            frozen["sources"][name] = {"format": "json", "path": str(snap.relative_to(out))}
        else:
            path = Path(source["path"])
            path = (spec_path.parent / path).resolve() if not path.is_absolute() else path.resolve()
            suffix = path.suffix or "." + source.get("format", "csv")
            snap = out / "sources" / (name + suffix)
            shutil.copy2(path, snap)
            frozen["sources"][name] = dict(source, path=str(snap.relative_to(out)))
        raw = read_source(frozen["sources"][name], out)
        raw.insert(0, "_row", np.arange(len(raw), dtype=int))
        n0, mask = len(raw), raw.drop(columns="_row").duplicated(keep="first")
        dup, policy = int(mask.sum()), pol["duplicates"]
        if policy == "fail" and dup:
            raise ValueError("源 %s 存在完全重复行，请显式选择 keep/drop_exact" % name)
        if policy == "drop_exact":
            raw = raw.loc[~mask].copy()
        extract = out / "sources" / (name + "_extract.csv")
        raw.to_csv(extract, index=False)
        sources[name] = {"snapshot": str(snap.relative_to(out)), "sha256": sha(snap),
                         "query": source.get("query"), "table": source.get("table"),
                         "initial_rows": n0, "exact_duplicates": dup, "duplicate_policy": policy,
                         "extract_csv": str(extract.relative_to(out)), "extract_sha256": sha(extract)}
        raw_frames[name] = raw
    save_json(out / "frozen_spec.json", frozen)
    for script in ("render_figures.py", "audit_figures.py"):
        src = Path(__file__).resolve().parent / script
        if src.is_file():
            shutil.copy2(src, out / script)
    audit = {"case_id": spec.get("case_id"), "frozen_spec_sha256": sha(out / "frozen_spec.json"),
             "software": {"python": platform.python_version(), "numpy": np.__version__,
                          "pandas": pd.__version__, "matplotlib": matplotlib.__version__,
                          "scipy": scipy.__version__}, "sources": sources, "figures": [], "errors": []}
    save_json(out / "audit.json", audit)
    for fig in spec.get("figures", []):
        try:
            item = render_one(frozen, fig, raw_frames[fig["source"]], out, sources[fig["source"]]["sha256"])
            audit["figures"].append(item)
        except Exception as exc:
            audit["errors"].append({"figure_id": fig.get("id"), "error": str(exc)})
        save_json(out / "audit.json", audit)
    render_status = "complete" if audit["figures"] and not audit["errors"] else (
        "partial" if audit["figures"] else "failed")
    result_status = "partial" if audit["figures"] else "failed"
    save_json(out / "run.json", {"status": render_status, "figure_count": len(audit["figures"]),
                                 "error_count": len(audit["errors"])})
    save_json(out / "result.json", {
        "case_id": spec.get("case_id"), "status": result_status,
        "main_result": {"figures": [f["artifacts"] for f in audit["figures"]]},
        "sources": sources, "uncertainty": [e["error"] for e in audit["errors"]] +
            (["独立机器审计、目视验收和最终契约合并尚未完成"] if audit["figures"] else ["未生成可用图件"]),
        "changes": {"policy": spec["policy"], "details": "见audit.json逐图quality"},
        "checks": {"machine": "not_performed", "visual": "not_performed"},
        "artifacts": {"audit": "audit.json", "spec": "frozen_spec.json"}})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    try:
        run(args.spec, args.out)
    except Exception as exc:
        out = Path(args.out).resolve()
        out.mkdir(parents=True, exist_ok=True)
        cid = None
        try:
            cid = json.loads(Path(args.spec).read_text(encoding="utf-8-sig")).get("case_id")
        except Exception:
            pass
        save_json(out / "result.json", {"case_id": cid, "status": "failed", "main_result": None,
                                        "sources": [], "uncertainty": [str(exc)], "changes": [],
                                        "checks": {"machine": "not_performed", "visual": "not_performed"},
                                        "error": str(exc)})
        raise


if __name__ == "__main__":
    main()
