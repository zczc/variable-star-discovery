"""Deep vetting, multi-sector ephemeris refinement, TESSCut difference-image pixel check,
and exhaustive novelty verification for Direction A EB candidates.
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import sys
import time
from pathlib import Path
import numpy as np
import requests
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.wcs import WCS
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from vstar.bls_eb import BlsEbConfig, load_qlp_curve, analyze_qlp_target, _detrend_sector_series
from vstar.io import now, read_json, write_json
from qlp_transport import fetch_qlp_fits

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "repo/runs/eb-bls-discovery-2026-12-08"
VET_DIR = OUT / "vetting"
VIZIER = "https://vizier.idia.ac.za/viz-bin/asu-tsv"


def query_mast_tic(tic: int) -> dict:
    """Query MAST TIC v8.2 for canonical/duplicate status, contratio, stellar params, Gaia ID."""
    req = {
        "service": "Mast.Catalogs.Tic.Cone",
        "format": "json",
        "params": {
            "columns": "ID,ra,dec,Tmag,GAIA,contratio,disposition,duplicate_id,Teff,logg,rad,mass,plx,d,TWOMASS,ALLWISE",
            "filters": [{"paramName": "ID", "values": [str(tic)]}],
        },
        "pagesize": 10,
        "page": 1,
    }
    # Use Filtered instead of Cone for exact ID lookup
    req["service"] = "Mast.Catalogs.Filtered.Tic"
    try:
        r = requests.post("https://mast.stsci.edu/api/v0/invoke", data={"request": json.dumps(req)}, timeout=30)
        r.raise_for_status()
        data = r.json().get("data", [])
        return {"status": "completed", "rows": data}
    except Exception as exc:
        return {"status": "failed", "error": str(exc), "rows": []}


def query_simbad(ra: float, dec: float, tic: int) -> dict:
    """Query SIMBAD TAP for object type, identifiers, and bibcodes within 15 arcsec."""
    adql = (
        f"SELECT basic.oid, basic.main_id, basic.otype, basic.otype_txt, "
        f"DISTANCE(POINT('ICRS', basic.ra, basic.dec), POINT('ICRS', {ra:.6f}, {dec:.6f}))*3600 AS sep_arcsec, "
        f"basic.nbref "
        f"FROM basic WHERE 1=CONTAINS(POINT('ICRS', basic.ra, basic.dec), CIRCLE('ICRS', {ra:.6f}, {dec:.6f}, 0.004167))"
    )
    for url in [
        "https://simbad.u-strasbg.fr/simbad/sim-tap/sync",
        "https://simbad.cds.unistra.fr/simbad/sim-tap/sync",
        "https://simbad.harvard.edu/simbad/sim-tap/sync",
    ]:
        try:
            r = requests.post(url, data={"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": adql}, timeout=25)
            if r.status_code == 200 and "main_id" in r.text:
                rows = list(csv.DictReader(io.StringIO(r.text)))
                bibs = []
                if rows:
                    oids = ",".join(str(x["oid"]) for x in rows[:5])
                    rb = requests.post(
                        url,
                        data={
                            "REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv",
                            "QUERY": f"SELECT h.oidref, r.bibcode, r.title FROM has_ref h JOIN ref r ON h.oidbibref=r.oidbib WHERE h.oidref IN ({oids})",
                        },
                        timeout=25,
                    )
                    if rb.status_code == 200 and "bibcode" in rb.text:
                        bibs = list(csv.DictReader(io.StringIO(rb.text)))
                return {"status": "completed", "endpoint": url, "objects": rows, "references": bibs}
        except Exception:
            continue
    return {"status": "failed", "objects": [], "references": []}


def query_vizier_exhaustive(ra: float, dec: float) -> dict:
    """Query all major variable/EB/pulsation catalogs via VizieR IDIA around target position."""
    coord = f"{ra:.6f} {dec:.6f}"
    catalogs = [
        ("vsx_126", "B/vsx/vsx", 126),
        ("gcvs_30", "B/gcvs/gcvs_cat", 30),
        ("kostov2025_t3_30", "J/ApJS/279/50/table3", 30),
        ("kostov2025_t4_30", "J/ApJS/279/50/table4", 30),
        ("kostov2025_t2_30", "J/ApJS/279/50/table2", 30),
        ("prsa2022_eb_30", "J/ApJS/258/16/tess-ebs", 30),
        ("fetherolf2023_t1_30", "J/ApJS/268/4/table1", 30),
        ("fetherolf2023_t2_30", "J/ApJS/268/4/table2", 30),
        ("fetherolf2023_t3_30", "J/ApJS/268/4/table3", 30),
        ("gaia_dr3_veb_15", "I/358/veb", 15),
        ("gaia_dr3_vclass_15", "I/358/vclassre", 15),
        ("asassn_15", "II/366/catv2021", 15),
        ("atlas_15", "J/AJ/156/241/table4", 15),
        ("chen2020_ztf_15", "J/ApJS/249/18/table2", 15),
        ("chen2020_ztf_susp_15", "J/ApJS/249/18/table3", 15),
        ("gunther2020_30", "J/AJ/159/60/table2", 30),
    ]
    out = {}
    for label, src, rad in catalogs:
        try:
            r = requests.get(VIZIER, params={"-source": src, "-c": coord, "-c.rs": rad, "-out.max": 25}, timeout=(12, 35))
            r.raise_for_status()
            text = r.text
            if any(l.startswith("#") and "Error=" in l for l in text.splitlines()):
                out[label] = {"status": "error", "raw": text[:300]}
                continue
            lines = [l for l in text.splitlines() if l.strip() and not l.startswith("#")]
            if not lines:
                out[label] = {"status": "completed", "count": 0, "rows": []}
            else:
                sep = next(i for i, l in enumerate(lines) if set(l.replace("\t", "").replace(" ", "")) == {"-"})
                hdr = [h.strip() for h in lines[0].split("\t")]
                rows = [dict(zip(hdr, [x.strip() for x in l.split("\t")])) for l in lines[sep + 1:]]
                out[label] = {"status": "completed", "count": len(rows), "rows": rows}
        except Exception as exc:
            out[label] = {"status": "failed", "error": str(exc)}
    return out


def find_all_qlp_sectors(tic: int) -> list[int]:
    """Query MAST CAOM for all available QLP sectors of this TIC."""
    req = {
        "service": "Mast.Caom.Filtered",
        "format": "json",
        "params": {
            "columns": "sequence_number,provenance_name,obs_id,t_min,t_max",
            "filters": [
                {"paramName": "target_name", "values": [str(tic)]},
                {"paramName": "provenance_name", "values": ["QLP"]},
            ],
        },
        "pagesize": 100,
        "page": 1,
    }
    try:
        r = requests.post("https://mast.stsci.edu/api/v0/invoke", data={"request": json.dumps(req)}, timeout=35)
        r.raise_for_status()
        rows = r.json().get("data", [])
        return sorted({int(x["sequence_number"]) for x in rows if x.get("sequence_number") is not None})
    except Exception:
        return []


def tesscut_diff_image(tic: int, ra: float, dec: float, sector: int, period: float, t0: float, duration: float, out_dir: Path) -> dict:
    """Fetch an 11x11 TESSCut FFI cutout and compute in-eclipse minus out-of-eclipse difference image."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tp_path = out_dir / f"tesscut-tic{tic}-s{sector:04d}.fits"
    if not tp_path.exists():
        url = "https://mast.stsci.edu/tesscut/api/v0.1/astrocut"
        r = requests.get(url, params={"ra": ra, "dec": dec, "y": 11, "x": 11, "sector": sector}, timeout=(20, 120))
        if r.status_code != 200 or len(r.content) < 5000:
            return {"status": "failed", "sector": sector, "http_status": r.status_code}
        # Astrocut returns a ZIP containing the target pixel FITS
        import zipfile
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            fits_name = next((n for n in zf.namelist() if n.endswith(".fits")), None)
            if not fits_name:
                return {"status": "failed", "sector": sector, "error": "no fits in zip"}
            tp_path.write_bytes(zf.read(fits_name))

    with fits.open(tp_path, memmap=False) as hdul:
        d = hdul[1].data
        wcs = WCS(hdul[2].header)
        t = np.asarray(d["TIME"], dtype=float)
        flux_cube = np.asarray(d["FLUX"], dtype=float)
        qual = np.asarray(d["QUALITY"], dtype=int)

    good = (qual == 0) & np.isfinite(t) & np.all(np.isfinite(flux_cube), axis=(1, 2))
    t = t[good]
    cube = flux_cube[good]
    if t.size < 50:
        return {"status": "failed", "sector": sector, "error": "few valid frames"}

    phase = ((t - t0 + 0.5 * period) % period) - 0.5 * period
    in_tr = np.abs(phase) <= 0.45 * duration
    out_tr = (np.abs(phase) >= 0.75 * duration) & (np.abs(phase) <= min(0.40 * period, 3.0 * duration))
    if np.sum(in_tr) < 5 or np.sum(out_tr) < 20:
        return {"status": "coverage_insufficient", "sector": sector, "n_in": int(np.sum(in_tr)), "n_out": int(np.sum(out_tr))}

    in_img = np.nanmedian(cube[in_tr], axis=0)
    out_img = np.nanmedian(cube[out_tr], axis=0)
    diff_img = out_img - in_img  # Positive where flux DROPPED during eclipse!

    # Pixel coordinates of target from WCS
    tx, ty = wcs.all_world2pix(ra, dec, 0)
    tx, ty = float(tx), float(ty)

    # Peak pixel and flux-weighted centroid of positive diff signal within 3 px of peak
    peak_y, peak_x = np.unravel_index(np.nanargmax(diff_img), diff_img.shape)
    yy, xx = np.indices(diff_img.shape)
    # SNR of difference image peak
    edge_mask = (np.abs(xx - peak_x) > 2) | (np.abs(yy - peak_y) > 2)
    bg_mad = float(1.4826 * np.nanmedian(np.abs(diff_img[edge_mask] - np.nanmedian(diff_img[edge_mask]))))
    peak_snr = float((diff_img[peak_y, peak_x] - np.nanmedian(diff_img[edge_mask])) / max(bg_mad, 1e-6))

    sub = (np.abs(xx - peak_x) <= 1) & (np.abs(yy - peak_y) <= 1) & (diff_img > 0)
    w = np.clip(diff_img[sub] - np.nanmedian(diff_img[edge_mask]), 0, None)
    if np.sum(w) > 0:
        cx = float(np.sum(xx[sub] * w) / np.sum(w))
        cy = float(np.sum(yy[sub] * w) / np.sum(w))
    else:
        cx, cy = float(peak_x), float(peak_y)
    offset_px = float(np.hypot(cx - tx, cy - ty))
    offset_arcsec = offset_px * 21.0

    # Save visual diff-image plot
    fig, axes = plt.subplots(1, 2, figsize=(9, 4.2), constrained_layout=True)
    im0 = axes[0].imshow(np.log10(np.clip(out_img - np.nanmin(out_img) + 1.0, 1.0, None)), origin="lower", cmap="viridis")
    axes[0].scatter([tx], [ty], marker="*", s=160, color="red", edgecolors="white", label=f"Target TIC {tic}")
    axes[0].set_title(f"S{sector} Out-of-Eclipse Mean (log)")
    axes[0].legend(loc="upper right")
    plt.colorbar(im0, ax=axes[0], shrink=0.8)

    im1 = axes[1].imshow(diff_img, origin="lower", cmap="inferno")
    axes[1].scatter([tx], [ty], marker="*", s=160, color="cyan", edgecolors="black", label="Target")
    axes[1].scatter([cx], [cy], marker="+", s=140, color="lime", lw=2, label=f"Diff centroid ({offset_px:.2f} px)")
    axes[1].set_title(f"S{sector} Out-minus-In Diff (SNR={peak_snr:.1f}, off={offset_arcsec:.1f}\")")
    axes[1].legend(loc="upper right")
    plt.colorbar(im1, ax=axes[1], shrink=0.8)
    fig.savefig(out_dir / f"diff-tic{tic}-s{sector:04d}.png", dpi=150)
    plt.close(fig)

    return {
        "status": "completed",
        "sector": sector,
        "n_in": int(np.sum(in_tr)),
        "n_out": int(np.sum(out_tr)),
        "target_xy": [tx, ty],
        "diff_peak_xy": [int(peak_x), int(peak_y)],
        "diff_centroid_xy": [cx, cy],
        "offset_px": offset_px,
        "offset_arcsec": offset_arcsec,
        "diff_peak_snr": peak_snr,
        "on_target_support": bool(offset_px <= 1.0 and peak_snr >= 5.0),
    }


def vet_candidate(cand: dict) -> dict:
    tic = int(cand["tic"])
    ra, dec = float(cand["ra"]), float(cand["dec"])
    out_dir = VET_DIR / f"tic-{tic}"
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"\n=== Vetting TIC {tic} (RA={ra:.5f}, Dec={dec:.5f}, P={cand['adopted_period_d']:.5f}d, depth={cand['depth']*1000:.1f}ppt) ===", flush=True)

    tic_info = query_mast_tic(tic)
    print("  MAST TIC:", tic_info.get("rows", [{}])[0] if tic_info.get("rows") else tic_info, flush=True)

    simbad = query_simbad(ra, dec, tic)
    print(f"  SIMBAD: status={simbad['status']}, objs={len(simbad['objects'])}, refs={len(simbad['references'])}", flush=True)

    vizier = query_vizier_exhaustive(ra, dec)
    viz_hits = {k: v["count"] for k, v in vizier.items() if v.get("count", 0) > 0}
    print(f"  VizieR hits: {viz_hits}", flush=True)

    all_secs = find_all_qlp_sectors(tic)
    print(f"  All available QLP sectors: {all_secs}", flush=True)

    # Download any additional sectors (up to 6 sectors) for multi-year ephemeris refinement
    extra_cache = ROOT / "repo/data/eb-bls-discovery-2026-12-08/extra-fits"
    cfg = BlsEbConfig()
    curves = []
    # Prefer existing S96, S97 plus earliest & middle sectors
    pick_secs = sorted(set(cand["sectors"] + all_secs[:2] + all_secs[-2:]))
    for s in pick_secs:
        base_p = ROOT / "repo/data/eb-bls-discovery-2026-12-08/fits" / f"hlsp_qlp_tess_ffi_s{s:04d}-{tic:016d}_tess_v01_llc.fits.gz"
        try:
            p = base_p if base_p.exists() else fetch_qlp_fits(tic, s, extra_cache)[0]
            curves.append(load_qlp_curve(p, cfg))
        except Exception as exc:
            print(f"    Sector {s} fetch failed: {exc}", flush=True)

    multi_sec_res = analyze_qlp_target(curves, cfg) if len(curves) >= 2 else None
    if multi_sec_res:
        print(
            f"  Multi-sector ({multi_sec_res['sectors']}): detected={multi_sec_res['detected']}, "
            f"P={multi_sec_res.get('adopted_period_d')}, depth={(multi_sec_res.get('depth') or 0)*1000:.1f}ppt, "
            f"SNR={multi_sec_res.get('snr'):.1f}, failed={multi_sec_res.get('failed_gates')}",
            flush=True,
        )

    # TESSCut difference-image check on S96 & S97
    P_use = (multi_sec_res or cand)["adopted_period_d"]
    t0_use = (multi_sec_res or cand)["t0_btjd"]
    dur_use = (multi_sec_res or cand)["duration_d"]
    pixel_checks = []
    for s in cand["sectors"]:
        pc = tesscut_diff_image(tic, ra, dec, s, P_use, t0_use, dur_use, out_dir)
        pixel_checks.append(pc)
        print(f"  TESSCut S{s}: {pc}", flush=True)

    report = {
        "at": now(),
        "tic": tic,
        "ra": ra,
        "dec": dec,
        "initial_detection": cand,
        "mast_tic": tic_info,
        "simbad": simbad,
        "vizier": vizier,
        "vizier_nonzero_hits": viz_hits,
        "all_qlp_sectors": all_secs,
        "multi_sector_analysis": multi_sec_res,
        "pixel_checks": pixel_checks,
    }
    write_json(out_dir / "vetting.json", report)
    return report


def main():
    cands_p = OUT / "candidates.json"
    data = read_json(cands_p)
    detected = data.get("detected", [])
    print(f"Vetting {len(detected)} detected EB candidates...", flush=True)
    summaries = []
    for c in detected:
        summaries.append(vet_candidate(c))
    write_json(VET_DIR / "all-vetting-summary.json", {"at": now(), "count": len(summaries), "reports": summaries})


if __name__ == "__main__":
    main()
