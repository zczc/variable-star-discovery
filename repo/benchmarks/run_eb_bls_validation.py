"""Labelled QLP validation benchmark for eb-bls-v1 on S85 & S86 (200s cadence)."""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import requests
from vstar.bls_eb import BlsEbConfig, load_qlp_curve, analyze_qlp_target
from vstar.io import now, read_json, write_json, code_fingerprint
from qlp_transport import fetch_qlp_fits

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "repo/benchmarks/eb-bls-validation-v1"
CACHE = ROOT / "repo/data/eb-bls-validation-v1/fits"
SEED = "20261208-eb-bls-val-v1"
SECTORS = (85, 86)


def _rank(tic: int) -> str:
    return hashlib.sha256(f"{SEED}:{tic}".encode()).hexdigest()


def load_sector_tics(sec: int) -> set[int]:
    cache_p = OUT / "sources" / f"s{sec:04d}-tics.txt.gz"
    if cache_p.exists():
        with gzip.open(cache_p, "rt") as f:
            return {int(x) for x in f if x.strip()}
    cache_p.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://stpubdata.s3.us-east-1.amazonaws.com/mast/hlsp/qlp/target_lists/s{sec:04d}.csv"
    r = requests.get(url, timeout=90)
    r.raise_for_status()
    tics = set()
    for l in r.text.splitlines()[1:]:
        p = l.split(",")
        if p and p[0].isdigit():
            tics.add(int(p[0]))
    with gzip.open(cache_p, "wt") as f:
        for t in sorted(tics):
            f.write(f"{t}\n")
    return tics


def select_benchmark():
    manifest_p = OUT / "targets.json"
    if manifest_p.exists():
        return read_json(manifest_p)
    OUT.mkdir(parents=True, exist_ok=True)
    print("Loading S85 & S86 QLP target lists...", flush=True)
    shared = load_sector_tics(SECTORS[0]) & load_sector_tics(SECTORS[1])
    print(f"Shared S85 & S86 QLP TICs: {len(shared):,}", flush=True)

    # 1. Positives: Kostov 2025 table3 vetted EBs
    eb_pool = []
    with gzip.open(ROOT / "repo/catalogs/exclusion-v1/sources/kostov2025-table3.tsv.gz", "rt") as f:
        kl = [x for x in f if x.strip() and not x.startswith("#")]
    hdr = [h.strip() for h in kl[0].split("\t")]
    for line in kl[3:]:
        r = dict(zip(hdr, [x.strip() for x in line.split("\t")]))
        try:
            tic = int(r["TIC"])
            if tic not in shared:
                continue
            tmag = float(r["Tmag"])
            per = float(r["Per"])
            dep = float(r["Depth-pri"])
            if 11.0 <= tmag <= 13.5 and 1.0 <= per <= 15.0 and dep >= 15:
                eb_pool.append({
                    "tic": tic,
                    "label": "known_eb",
                    "ref_period_d": per,
                    "ref_depth_ppt": dep,
                    "tmag": tmag,
                    "sectors": list(SECTORS),
                    "rank": _rank(tic),
                })
        except Exception:
            pass
    eb_pool.sort(key=lambda x: x["rank"])

    # 2. Negatives: Skarka 2022 clean non-variables + sinusoidal rotators/pulsators
    skarka_txt = ROOT / "repo/benchmarks/labelled-validation-v01/sources/north-harvard.txt"
    lines = [x for x in skarka_txt.read_text().splitlines() if x.strip() and not x.startswith("#")]
    nonvar_pool = []
    rot_pool = []
    eb_tics = {x["tic"] for x in eb_pool}
    for r in csv.DictReader(lines[3:], fieldnames=lines[0].split("\t"), delimiter="\t"):
        r = {k: v.strip() for k, v in r.items()}
        if not r.get("Name") or not r["Name"].isdigit():
            continue
        tic = int(r["Name"])
        if tic not in shared or tic in eb_tics:
            continue
        vtype = r.get("VType", "")
        flag = r.get("Flag", "")
        if not vtype and not flag:
            nonvar_pool.append({
                "tic": tic,
                "label": "non_variable",
                "vtype": "",
                "sectors": list(SECTORS),
                "rank": _rank(tic),
            })
        elif vtype in ("ROT", "DSCT", "GDOR") and not flag:
            rot_pool.append({
                "tic": tic,
                "label": "non_eb_rotator_pulsator",
                "vtype": vtype,
                "sectors": list(SECTORS),
                "rank": _rank(tic),
            })
    nonvar_pool.sort(key=lambda x: x["rank"])
    rot_pool.sort(key=lambda x: x["rank"])

    cases = eb_pool[:30] + nonvar_pool[:30] + rot_pool[:15]
    manifest = {
        "at": now(),
        "seed": SEED,
        "sectors": list(SECTORS),
        "counts": {
            "known_eb": min(30, len(eb_pool)),
            "non_variable": min(30, len(nonvar_pool)),
            "non_eb_rotator_pulsator": min(15, len(rot_pool)),
        },
        "pool_sizes": {
            "known_eb": len(eb_pool),
            "non_variable": len(nonvar_pool),
            "non_eb_rotator_pulsator": len(rot_pool),
        },
        "cases": cases,
    }
    write_json(manifest_p, manifest)
    print(f"Selected validation benchmark: {manifest['counts']} (pools: {manifest['pool_sizes']})", flush=True)
    return manifest


def process_case(case: dict, cfg: BlsEbConfig) -> dict:
    tic = case["tic"]
    res_path = OUT / "results" / f"{tic}.json"
    if res_path.exists():
        return read_json(res_path)
    curves = []
    dl_errors = []
    for sec in case["sectors"]:
        try:
            p, _ = fetch_qlp_fits(tic, sec, CACHE)
            curves.append(load_qlp_curve(p, cfg))
        except Exception as exc:
            dl_errors.append(f"S{sec}:{exc}")
    if not curves:
        res = {"tic": tic, "status": "download_failed", "detected": False, "errors": dl_errors}
    else:
        res = analyze_qlp_target(curves, cfg)
        if dl_errors:
            res["dl_errors"] = dl_errors
    # Save blind prediction (no truth label passed to detector!)
    write_json(res_path, res)
    return res


def period_match(pred: float, ref: float) -> str:
    if not pred or not ref:
        return "none"
    ratio = pred / ref
    if abs(ratio - 1.0) <= 0.02:
        return "exact"
    if abs(ratio - 2.0) <= 0.03:
        return "double_2P"
    if abs(ratio - 0.5) <= 0.02:
        return "half_0.5P"
    return f"other({ratio:.3f}x)"


def main():
    manifest = select_benchmark()
    cfg = BlsEbConfig()
    cases = manifest["cases"]
    print(f"Running eb-bls-v1 blind on {len(cases)} validation targets (12 download/compute workers)...", flush=True)

    # First download in parallel (12 threads), then analyze (8 workers)
    jobs = [(c["tic"], s) for c in cases for s in c["sectors"]]
    done_dl = 0
    failed_dl = 0
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = {ex.submit(fetch_qlp_fits, t, s, CACHE): (t, s) for t, s in jobs}
        for f in as_completed(futs):
            try:
                f.result()
                done_dl += 1
            except Exception as exc:
                failed_dl += 1
                print(f"  DL failed {futs[f]}: {exc}", flush=True)
            if (done_dl + failed_dl) % 30 == 0 or (done_dl + failed_dl) == len(jobs):
                print(f"  Downloads: {done_dl}/{len(jobs)} ok, {failed_dl} failed", flush=True)

    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(process_case, c, cfg): c["tic"] for c in cases}
        done = 0
        for f in as_completed(futs):
            tic = futs[f]
            results[tic] = f.result()
            done += 1
            if done % 15 == 0 or done == len(cases):
                print(f"  Analyzed: {done}/{len(cases)}", flush=True)

    # Score against labels AFTER blind predictions are saved
    summary = {"known_eb": {"tp": 0, "fn": 0, "fail": 0, "periods": {}},
               "non_variable": {"fp": 0, "tn": 0, "fail": 0},
               "non_eb_rotator_pulsator": {"fp": 0, "tn": 0, "fail": 0}}
    details = []
    for c in cases:
        r = results[c["tic"]]
        lbl = c["label"]
        det = bool(r.get("detected"))
        st = r.get("status")
        row = {
            "tic": c["tic"],
            "label": lbl,
            "status": st,
            "detected": det,
            "adopted_period_d": r.get("adopted_period_d"),
            "depth": r.get("depth"),
            "sde": r.get("bls", {}).get("sde") if isinstance(r.get("bls"), dict) else None,
            "snr": r.get("snr"),
            "asymmetry": r.get("asymmetry"),
            "failed_gates": r.get("failed_gates"),
            "ref_period_d": c.get("ref_period_d"),
            "ref_depth_ppt": c.get("ref_depth_ppt"),
            "vtype": c.get("vtype"),
        }
        if lbl == "known_eb":
            if st != "completed":
                summary[lbl]["fail"] += 1
            elif det:
                summary[lbl]["tp"] += 1
                pm = period_match(r.get("adopted_period_d"), c["ref_period_d"])
                row["period_match"] = pm
                summary[lbl]["periods"][pm] = summary[lbl]["periods"].get(pm, 0) + 1
            else:
                summary[lbl]["fn"] += 1
        else:
            if st != "completed":
                summary[lbl]["fail"] += 1
            elif det:
                summary[lbl]["fp"] += 1
            else:
                summary[lbl]["tn"] += 1
        details.append(row)

    tp = summary["known_eb"]["tp"]
    fp_nv = summary["non_variable"]["fp"]
    fp_rot = summary["non_eb_rotator_pulsator"]["fp"]
    fp_all = fp_nv + fp_rot
    prec = tp / (tp + fp_all) if (tp + fp_all) > 0 else 0.0
    rec = tp / (tp + summary["known_eb"]["fn"]) if (tp + summary["known_eb"]["fn"]) > 0 else 0.0

    report = {
        "at": now(),
        "detector": "eb-bls-v1",
        "code_fingerprint": code_fingerprint(),
        "summary": summary,
        "metrics": {
            "precision_vs_all_negatives": prec,
            "recall_on_known_eb": rec,
            "fpr_non_variable": fp_nv / max(1, fp_nv + summary["non_variable"]["tn"]),
            "fpr_rotator_pulsator": fp_rot / max(1, fp_rot + summary["non_eb_rotator_pulsator"]["tn"]),
        },
        "details": details,
    }
    write_json(OUT / "evaluation.json", report)
    print("\n=== EB-BLS-V1 VALIDATION SUMMARY ===")
    print(json.dumps({"summary": summary, "metrics": report["metrics"]}, indent=2))
    print("\n--- False Positives ---")
    for d in details:
        if d["label"] != "known_eb" and d["detected"]:
            print("  FP:", d)
    print("\n--- False Negatives (first 10) ---")
    fns = [d for d in details if d["label"] == "known_eb" and not d["detected"]]
    for d in fns[:10]:
        print("  FN:", {k: d[k] for k in ("tic", "ref_period_d", "ref_depth_ppt", "adopted_period_d", "depth", "sde", "snr", "asymmetry", "failed_gates")})


if __name__ == "__main__":
    main()
