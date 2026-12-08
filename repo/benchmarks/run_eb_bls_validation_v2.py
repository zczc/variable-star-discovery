"""Disjoint independent QLP validation benchmark for eb-bls-v2 (zero overlap with v1)."""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from vstar.bls_eb import BlsEbConfig, load_qlp_curve, analyze_qlp_target
from vstar.io import now, read_json, write_json, code_fingerprint
from qlp_transport import fetch_qlp_fits
from run_eb_bls_validation import load_sector_tics, period_match

ROOT = Path(__file__).resolve().parents[2]
V1_DIR = ROOT / "repo/benchmarks/eb-bls-validation-v1"
OUT = ROOT / "repo/benchmarks/eb-bls-validation-v2"
CACHE = ROOT / "repo/data/eb-bls-validation-v2/fits"
SEED = "20261208-eb-bls-val-v2"
SECTORS = (85, 86)


def _rank(tic: int) -> str:
    return hashlib.sha256(f"{SEED}:{tic}".encode()).hexdigest()


def select_benchmark():
    manifest_p = OUT / "targets.json"
    if manifest_p.exists():
        return read_json(manifest_p)
    OUT.mkdir(parents=True, exist_ok=True)
    v1_tics = {c["tic"] for c in read_json(V1_DIR / "targets.json")["cases"]}
    shared = load_sector_tics(SECTORS[0]) & load_sector_tics(SECTORS[1])

    eb_pool = []
    with gzip.open(ROOT / "repo/catalogs/exclusion-v1/sources/kostov2025-table3.tsv.gz", "rt") as f:
        kl = [x for x in f if x.strip() and not x.startswith("#")]
    hdr = [h.strip() for h in kl[0].split("\t")]
    for line in kl[3:]:
        r = dict(zip(hdr, [x.strip() for x in line.split("\t")]))
        try:
            tic = int(r["TIC"])
            if tic not in shared or tic in v1_tics:
                continue
            tmag, per, dep = float(r["Tmag"]), float(r["Per"]), float(r["Depth-pri"])
            if 11.0 <= tmag <= 13.5 and 1.0 <= per <= 15.0 and dep >= 15:
                eb_pool.append({
                    "tic": tic, "label": "known_eb", "ref_period_d": per,
                    "ref_depth_ppt": dep, "tmag": tmag, "sectors": list(SECTORS), "rank": _rank(tic),
                })
        except Exception:
            pass
    eb_pool.sort(key=lambda x: x["rank"])

    skarka_txt = ROOT / "repo/benchmarks/labelled-validation-v01/sources/north-harvard.txt"
    lines = [x for x in skarka_txt.read_text().splitlines() if x.strip() and not x.startswith("#")]
    nonvar_pool, rot_pool = [], []
    eb_tics = {x["tic"] for x in eb_pool}
    for r in csv.DictReader(lines[3:], fieldnames=lines[0].split("\t"), delimiter="\t"):
        r = {k: v.strip() for k, v in r.items()}
        if not r.get("Name") or not r["Name"].isdigit():
            continue
        tic = int(r["Name"])
        if tic not in shared or tic in v1_tics or tic in eb_tics:
            continue
        vtype, flag = r.get("VType", ""), r.get("Flag", "")
        if not vtype and not flag:
            nonvar_pool.append({"tic": tic, "label": "non_variable", "vtype": "", "sectors": list(SECTORS), "rank": _rank(tic)})
        elif vtype in ("ROT", "DSCT", "GDOR") and not flag:
            rot_pool.append({"tic": tic, "label": "non_eb_rotator_pulsator", "vtype": vtype, "sectors": list(SECTORS), "rank": _rank(tic)})
    nonvar_pool.sort(key=lambda x: x["rank"])
    rot_pool.sort(key=lambda x: x["rank"])

    cases = eb_pool[:30] + nonvar_pool[:30] + rot_pool[:15]
    assert not ({c["tic"] for c in cases} & v1_tics), "Overlap with v1!"
    manifest = {
        "at": now(), "seed": SEED, "sectors": list(SECTORS), "disjoint_from": "eb-bls-validation-v1",
        "counts": {"known_eb": min(30, len(eb_pool)), "non_variable": min(30, len(nonvar_pool)), "non_eb_rotator_pulsator": min(15, len(rot_pool))},
        "cases": cases,
    }
    write_json(manifest_p, manifest)
    print(f"Selected disjoint v2 validation benchmark: {manifest['counts']}", flush=True)
    return manifest


def process_case(case: dict, cfg: BlsEbConfig) -> dict:
    tic = case["tic"]
    res_path = OUT / "results" / f"{tic}.json"
    if res_path.exists():
        return read_json(res_path)
    curves, dl_errors = [], []
    for sec in case["sectors"]:
        try:
            p, _ = fetch_qlp_fits(tic, sec, CACHE)
            curves.append(load_qlp_curve(p, cfg))
        except Exception as exc:
            dl_errors.append(f"S{sec}:{exc}")
    res = {"tic": tic, "status": "download_failed", "detected": False, "errors": dl_errors} if not curves else analyze_qlp_target(curves, cfg)
    if dl_errors and curves:
        res["dl_errors"] = dl_errors
    write_json(res_path, res)
    return res


def main():
    manifest = select_benchmark()
    cfg = BlsEbConfig()
    cases = manifest["cases"]
    jobs = [(c["tic"], s) for c in cases for s in c["sectors"]]
    done_dl, failed_dl = 0, 0
    with ThreadPoolExecutor(max_workers=12) as ex:
        futs = {ex.submit(fetch_qlp_fits, t, s, CACHE): (t, s) for t, s in jobs}
        for f in as_completed(futs):
            try:
                f.result(); done_dl += 1
            except Exception as exc:
                failed_dl += 1; print(f"  DL failed {futs[f]}: {exc}", flush=True)
            if (done_dl + failed_dl) % 30 == 0 or (done_dl + failed_dl) == len(jobs):
                print(f"  Downloads: {done_dl}/{len(jobs)} ok, {failed_dl} failed", flush=True)

    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(process_case, c, cfg): c["tic"] for c in cases}
        done = 0
        for f in as_completed(futs):
            results[futs[f]] = f.result(); done += 1
            if done % 25 == 0 or done == len(cases):
                print(f"  Analyzed: {done}/{len(cases)}", flush=True)

    summary = {"known_eb": {"tp": 0, "fn": 0, "fail": 0, "periods": {}},
               "non_variable": {"fp": 0, "tn": 0, "fail": 0},
               "non_eb_rotator_pulsator": {"fp": 0, "tn": 0, "fail": 0}}
    details = []
    for c in cases:
        r = results[c["tic"]]; lbl = c["label"]; det = bool(r.get("detected")); st = r.get("status")
        row = {"tic": c["tic"], "label": lbl, "status": st, "detected": det,
               "adopted_period_d": r.get("adopted_period_d"), "depth": r.get("depth"),
               "sde": r.get("bls", {}).get("sde") if isinstance(r.get("bls"), dict) else None,
               "snr": r.get("snr"), "asymmetry": r.get("asymmetry"),
               "failed_gates": r.get("failed_gates"), "ref_period_d": c.get("ref_period_d"),
               "ref_depth_ppt": c.get("ref_depth_ppt"), "vtype": c.get("vtype")}
        if lbl == "known_eb":
            if st != "completed": summary[lbl]["fail"] += 1
            elif det:
                summary[lbl]["tp"] += 1
                pm = period_match(r.get("adopted_period_d"), c["ref_period_d"])
                row["period_match"] = pm
                summary[lbl]["periods"][pm] = summary[lbl]["periods"].get(pm, 0) + 1
            else: summary[lbl]["fn"] += 1
        else:
            if st != "completed": summary[lbl]["fail"] += 1
            elif det: summary[lbl]["fp"] += 1
            else: summary[lbl]["tn"] += 1
        details.append(row)

    tp = summary["known_eb"]["tp"]
    fp_nv, fp_rot = summary["non_variable"]["fp"], summary["non_eb_rotator_pulsator"]["fp"]
    fp_all = fp_nv + fp_rot
    report = {
        "at": now(), "detector": "eb-bls-v2", "code_fingerprint": code_fingerprint(),
        "summary": summary,
        "metrics": {
            "precision_vs_all_negatives": tp / (tp + fp_all) if (tp + fp_all) > 0 else 0.0,
            "recall_on_known_eb": tp / max(1, tp + summary["known_eb"]["fn"]),
            "fpr_non_variable": fp_nv / max(1, fp_nv + summary["non_variable"]["tn"]),
            "fpr_rotator_pulsator": fp_rot / max(1, fp_rot + summary["non_eb_rotator_pulsator"]["tn"]),
        },
        "details": details,
    }
    write_json(OUT / "evaluation.json", report)
    print("\n=== EB-BLS-V2 DISJOINT VALIDATION SUMMARY ===")
    print(json.dumps({"summary": summary, "metrics": report["metrics"]}, indent=2))
    for d in details:
        if d["label"] != "known_eb" and d["detected"]:
            print("  FP:", d)


if __name__ == "__main__":
    main()
