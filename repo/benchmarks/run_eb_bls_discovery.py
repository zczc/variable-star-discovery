"""Frozen blind BLS eclipsing binary discovery runner (eb-bls-discovery-2026-12-08)."""
from __future__ import annotations

import csv
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from vstar.bls_eb import BlsEbConfig, load_qlp_curve, analyze_qlp_target, _detrend_sector_series
from vstar.io import now, read_json, write_json, code_fingerprint
from qlp_transport import fetch_qlp_fits

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "repo/runs/eb-bls-discovery-2026-12-08"
CACHE = ROOT / "repo/data/eb-bls-discovery-2026-12-08/fits"


def plot_candidate(tic: int, sectors: list[int], res: dict, cfg: BlsEbConfig, out_png: Path):
    curves = []
    for s in sectors:
        p = CACHE / f"hlsp_qlp_tess_ffi_s{s:04d}-{tic:016d}_tess_v01_llc.fits.gz"
        if p.exists():
            curves.append(load_qlp_curve(p, cfg))
    if not curves:
        return
    t_all, y_all, sml_all, lag_all, sec_all = [], [], [], [], []
    for c in curves:
        y = _detrend_sector_series(c.time, c.flux, cfg)
        ys = _detrend_sector_series(c.time, c.sml_flux, cfg) if c.sml_flux is not None else np.full_like(y, np.nan)
        yl = _detrend_sector_series(c.time, c.lag_flux, cfg) if c.lag_flux is not None else np.full_like(y, np.nan)
        ok = np.isfinite(y)
        t_all.append(c.time[ok]); y_all.append(y[ok]); sml_all.append(ys[ok]); lag_all.append(yl[ok])
        sec_all.append(np.full(np.sum(ok), c.sector))
    t = np.concatenate(t_all); y = np.concatenate(y_all)
    ys = np.concatenate(sml_all); yl = np.concatenate(lag_all)
    sa = np.concatenate(sec_all)

    P = res["adopted_period_d"]
    t0 = res["t0_btjd"]
    dur = res["duration_d"]
    phase = ((t - t0 + 0.5 * P) % P) - 0.5 * P
    phase_norm = ((t - t0) / P) % 1.0

    fig, axes = plt.subplots(3, 1, figsize=(10, 9), constrained_layout=True)

    # Panel 1: Full multi-sector detrended light curve with predicted eclipses
    for s in sorted(set(sa.tolist())):
        m = sa == s
        axes[0].scatter(t[m], y[m] * 1000, s=1.5, alpha=0.6, label=f"S{s}")
    kmin = int(np.floor((t.min() - t0) / P))
    kmax = int(np.ceil((t.max() - t0) / P))
    for k in range(kmin, kmax + 1):
        tc = t0 + k * P
        if t.min() <= tc <= t.max():
            axes[0].axvline(tc, color="red", alpha=0.3, lw=0.9, ls="--")
    axes[0].set_title(
        f"TIC {tic} | P={P:.6f} d ({res['period_alias_flag']}) | depth={res['depth']*1000:.1f} ppt | "
        f"SNR={res['snr']:.1f} | SDE={res['bls']['sde']:.1f} | G={res.get('gaia_g', '?')}"
    )
    axes[0].set_xlabel("BTJD (days)")
    axes[0].set_ylabel("Rel. Flux (ppt)")
    axes[0].legend(loc="upper right", markerscale=4)

    # Panel 2: Full phase fold [0, 1] showing primary & any secondary eclipse
    axes[1].scatter(phase_norm, y * 1000, s=2, alpha=0.45, color="tab:blue")
    # Binned curve
    edges = np.linspace(0, 1, 101)
    bx, by = [], []
    for i in range(100):
        m = (phase_norm >= edges[i]) & (phase_norm < edges[i + 1])
        if np.sum(m) >= 5:
            bx.append(0.5 * (edges[i] + edges[i + 1]))
            by.append(np.median(y[m]) * 1000)
    axes[1].plot(bx, by, color="black", lw=1.4, label="Binned median")
    axes[1].set_xlabel("Orbital Phase (0 = Primary Minimum)")
    axes[1].set_ylabel("Rel. Flux (ppt)")
    axes[1].set_title("Full Phase-Folded Light Curve (Primary & Secondary Check)")
    axes[1].legend(loc="lower right")

    # Panel 3: Zoom on primary eclipse comparing small, optimal, and large QLP apertures
    win = max(3.0 * dur, 0.25)
    zm = np.abs(phase) <= win
    axes[2].scatter(phase[zm] * 24, y[zm] * 1000, s=5, alpha=0.4, color="tab:blue", label=f"DET ({res['products']['depth_det']*1000:.1f} ppt)")
    if np.any(np.isfinite(ys[zm])):
        axes[2].scatter(phase[zm] * 24, ys[zm] * 1000, s=4, alpha=0.3, color="tab:green", label=f"SML ({(res['products']['depth_sml'] or 0)*1000:.1f} ppt)")
    if np.any(np.isfinite(yl[zm])):
        axes[2].scatter(phase[zm] * 24, yl[zm] * 1000, s=4, alpha=0.3, color="tab:orange", label=f"LAG ({(res['products']['depth_lag'] or 0)*1000:.1f} ppt)")
    axes[2].set_xlabel("Hours from Primary Eclipse Center")
    axes[2].set_ylabel("Rel. Flux (ppt)")
    ap_r = res["products"].get("aperture_lag_over_sml")
    axes[2].set_title(f"Primary Eclipse Zoom & Multi-Aperture Blend Check (LAG/SML = {ap_r:.2f})" if ap_r else "Primary Eclipse Zoom")
    axes[2].legend(loc="lower right", markerscale=2)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=150)
    plt.close(fig)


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
        raise FileNotFoundError("Freeze targets.json via select_eb_bls_discovery.py first!")
    manifest = read_json(targets_p)
    cases = manifest["cases"]
    cfg = BlsEbConfig()

    print(f"=== Running frozen eb-bls-v2 on {len(cases)} targets (S96 & S97) ===", flush=True)
    jobs = [(c["tic"], s) for c in cases for s in c["sectors"]]
    ok_dl, fail_dl = 0, 0
    with ThreadPoolExecutor(max_workers=14) as ex:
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
        done = 0
        det_count = 0
        for f in as_completed(futs):
            c = futs[f]
            r = f.result()
            results[c["tic"]] = r
            done += 1
            if r.get("detected"):
                det_count += 1
                print(
                    f"  *** DETECTED TIC {c['tic']}: P={r['adopted_period_d']:.5f}d, "
                    f"depth={r['depth']*1000:.1f}ppt, SNR={r['snr']:.1f}, SDE={r['bls']['sde']:.1f}, "
                    f"ap_ratio={r['products'].get('aperture_lag_over_sml')}",
                    flush=True,
                )
            if done % 100 == 0 or done == len(cases):
                print(f"  Analyzed: {done}/{len(cases)} (detected={det_count})", flush=True)

    # Write ledger.csv, candidates.json, and candidate plots
    detected_list = []
    near_miss_list = []
    status_counts = {}
    with (OUT / "ledger.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "tic", "ra", "dec", "gaia_source_id", "gaia_g", "gaia_parallax", "gaia_ruwe",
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
                c["tic"], c["ra"], c["dec"], c["gaia_source_id"], c["gaia_g"], c["gaia_parallax"], c["gaia_ruwe"],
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
            elif st == "completed" and len(r.get("failed_gates") or []) == 1 and (r.get("snr") or 0) >= 12 and (bls.get("sde") or 0) >= 8:
                near_miss_list.append({
                    "tic": c["tic"], "ra": c["ra"], "dec": c["dec"], "gaia_g": c["gaia_g"],
                    "adopted_period_d": r.get("adopted_period_d"), "depth_ppt": dep_ppt,
                    "snr": r.get("snr"), "sde": bls.get("sde"), "failed_gates": r.get("failed_gates"),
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
    print("\n=== DISCOVERY BATCH SUMMARY ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "near_misses"}, indent=2))


if __name__ == "__main__":
    main()
