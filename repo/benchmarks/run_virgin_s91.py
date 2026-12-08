"""Frozen blind BLS eclipsing binary discovery runner for 1,000 virgin S91 stars."""
from __future__ import annotations

import csv
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from vstar.bls_eb import BlsEbConfig, load_qlp_curve, analyze_qlp_target
from vstar.io import now, read_json, write_json, code_fingerprint
from qlp_transport import fetch_qlp_fits
from run_eb_bls_discovery import plot_candidate
import run_eb_bls_discovery

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "repo/runs/eb-bls-virgin-s91-2026-12-08"
CACHE = ROOT / "repo/data/eb-bls-virgin-s91-2026-12-08/fits"


def process_one(case: dict, cfg: BlsEbConfig) -> dict:
    tic = case["tic"]
    res_p = OUT / "results" / f"{tic}.json"
    if res_p.exists():
        return read_json(res_p)
    curves, dl_errs = [], []
    for sec in case["sectors"]:
        try:
            p, _ = fetch_qlp_fits(tic, sec, CACHE)
            curves.append(load_qlp_curve(p, cfg))
        except Exception as exc:
            dl_errs.append(f"S{sec}:{exc}")
    if not curves:
        res = {"tic": tic, "status": "download_failed", "detected": False, "errors": dl_errs}
    else:
        res = analyze_qlp_target(curves, cfg)
        if dl_errs:
            res["dl_errors"] = dl_errs
    write_json(res_p, res)
    return res


def main():
    targets_p = OUT / "targets.json"
    if not targets_p.exists():
        raise FileNotFoundError("Freeze targets.json via select_virgin_s91.py first!")
    manifest = read_json(targets_p)
    cases = manifest["cases"]
    cfg = BlsEbConfig()
    run_eb_bls_discovery.CACHE = CACHE

    print(f"=== Running frozen eb-bls-v2 on {len(cases)} VIRGIN S91 targets ===", flush=True)
    jobs = [(c["tic"], s) for c in cases for s in c["sectors"]]
    ok_dl, fail_dl = 0, 0
    with ThreadPoolExecutor(max_workers=16) as ex:
        futs = {ex.submit(fetch_qlp_fits, t, s, CACHE): (t, s) for t, s in jobs}
        for f in as_completed(futs):
            try:
                f.result(); ok_dl += 1
            except Exception as exc:
                fail_dl += 1
                if fail_dl <= 10:
                    print(f"  DL err {futs[f]}: {exc}", flush=True)
            if (ok_dl + fail_dl) % 100 == 0 or (ok_dl + fail_dl) == len(jobs):
                print(f"  Downloads: {ok_dl}/{len(jobs)} ok, {fail_dl} failed", flush=True)

    results = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(process_one, c, cfg): c for c in cases}
        done, det_count = 0, 0
        for f in as_completed(futs):
            c = futs[f]
            r = f.result()
            results[c["tic"]] = r
            done += 1
            if r.get("detected"):
                det_count += 1
                print(
                    f"  *** DETECTED VIRGIN EB TIC {c['tic']}: P={r['adopted_period_d']:.5f}d, "
                    f"depth={r['depth']*1000:.1f}ppt, SNR={r['snr']:.1f}, SDE={r['bls']['sde']:.1f}, "
                    f"ev={r['n_good_events']}, ap={r['products'].get('aperture_lag_over_sml')}",
                    flush=True,
                )
            if done % 100 == 0 or done == len(cases):
                print(f"  Analyzed: {done}/{len(cases)} (detected={det_count})", flush=True)

    detected_list, near_miss_list = [], []
    status_counts = {}
    with (OUT / "ledger.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "tic", "ra", "dec", "gal_b", "ecl_lat", "gaia_source_id", "gaia_g", "gaia_parallax", "gaia_ruwe",
            "status", "detected", "adopted_period_d", "period_alias_flag", "t0_btjd",
            "duration_d", "depth_ppt", "snr", "sde", "asymmetry", "n_good_events",
            "aperture_lag_over_sml", "bkg_jump_sigma", "centroid_shift_px", "failed_gates",
        ])
        for c in cases:
            r = results[c["tic"]]
            st = r.get("status", "unknown")
            status_counts[st] = status_counts.get(st, 0) + 1
            det = bool(r.get("detected"))
            prod = r.get("products") or {}
            bls = r.get("bls") or {}
            dep_ppt = r["depth"] * 1000.0 if r.get("depth") is not None else None
            w.writerow([
                c["tic"], c["ra"], c["dec"], c["gal_b"], c["ecl_lat"],
                c["gaia_source_id"], c["gaia_g"], c["gaia_parallax"], c["gaia_ruwe"],
                st, det, r.get("adopted_period_d"), r.get("period_alias_flag"), r.get("t0_btjd"),
                r.get("duration_d"), f"{dep_ppt:.2f}" if dep_ppt is not None else "",
                f"{r['snr']:.2f}" if r.get("snr") is not None else "",
                f"{bls['sde']:.2f}" if bls.get("sde") is not None else "",
                f"{r['asymmetry']:.2f}" if r.get("asymmetry") is not None else "",
                r.get("n_good_events", ""),
                f"{prod['aperture_lag_over_sml']:.3f}" if prod.get("aperture_lag_over_sml") is not None else "",
                f"{prod['bkg_jump_sigma']:.2f}" if prod.get("bkg_jump_sigma") is not None else "",
                f"{prod['centroid_shift_px']:.4f}" if prod.get("centroid_shift_px") is not None else "",
                ";".join(r.get("failed_gates") or []),
            ])
            if det:
                rec = {**c, **r}
                detected_list.append(rec)
                plot_candidate(c["tic"], c["sectors"], rec, cfg, OUT / "plots" / f"tic-{c['tic']}.png")
            elif st == "completed" and (r.get("snr") or 0) >= 15 and (bls.get("sde") or 0) >= 8 and (dep_ppt or 0) >= 8:
                near_miss_list.append({
                    "tic": c["tic"], "ra": c["ra"], "dec": c["dec"], "gaia_g": c["gaia_g"],
                    "adopted_period_d": r.get("adopted_period_d"), "depth_ppt": dep_ppt,
                    "snr": r.get("snr"), "sde": bls.get("sde"), "asymmetry": r.get("asymmetry"),
                    "failed_gates": r.get("failed_gates"),
                    "aperture_lag_over_sml": prod.get("aperture_lag_over_sml"),
                })

    summary = {
        "at": now(),
        "detector": "eb-bls-v2",
        "code_fingerprint": code_fingerprint(),
        "planned": len(cases),
        "status_counts": status_counts,
        "download_ok": ok_dl,
        "download_failed": fail_dl,
        "detected_count": len(detected_list),
        "near_miss_count": len(near_miss_list),
        "detected_tics": [x["tic"] for x in detected_list],
        "near_misses": near_miss_list,
    }
    write_json(OUT / "summary.json", summary)
    write_json(OUT / "candidates.json", {"at": now(), "detected": detected_list, "near_misses": near_miss_list})
    print("\n=== VIRGIN S91 DISCOVERY SUMMARY ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "near_misses"}, indent=2))


if __name__ == "__main__":
    main()
