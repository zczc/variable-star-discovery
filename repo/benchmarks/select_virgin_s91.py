"""Metadata-only selection of 1,000 virgin TESS Sector 91 high-galactic-latitude targets.

Criteria:
  1. QLP S91, RA >= 203.0 deg, |ecliptic lat| < 5.5 deg, |galactic lat| > 25.0 deg
  2. Absent from exclusion-v2 (2,039,833 TICs)
  3. ESA Gaia DR3: 10.5 <= G <= 13.5, parallax < 2.0 mas (d > 500 pc), phot_variable_flag != 'VARIABLE',
     strictly isolated (no neighbor <=42" with G<=G_tgt+3.0 and none <=63" with G<=G_tgt+0.5)
  4. TESSCut /sector API verified: ZERO TESS sectors <= 82 (never observed before Sector 91!)
  5. VizieR VSX (126" cone): zero hits
No light curves are read during selection.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import requests
from astropy.coordinates import SkyCoord
from vstar.io import now, read_json, write_json, sha256, code_fingerprint

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "repo/runs/eb-bls-virgin-s91-2026-12-08"
EXCLUSION = ROOT / "repo/catalogs/exclusion-v2/excluded-tics.txt.gz"
SEED = "20261208-eb-bls-virgin-s91-b25-v1"
TARGET_COUNT = 1000
GAIA_ESA = "https://gea.esac.esa.int/tap-server/tap/sync"
VIZIER = "https://vizier.idia.ac.za/viz-bin/asu-tsv"


def load_pool() -> list[dict]:
    rows = []
    with gzip.open(OUT / "sources/s0091-virgin-b25.tsv.gz", "rt") as f:
        for l in f:
            t, ra, dec, gb, el = l.strip().split("\t")
            ra_f = float(ra)
            if ra_f >= 203.0:
                rows.append({"tic": int(t), "ra": ra_f, "dec": float(dec), "gal_b": float(gb), "ecl_lat": float(el)})
    return rows


def gaia_screen_batch(batch_id: int, items: list[dict]) -> list[dict]:
    cache_p = OUT / "gaia-screen" / f"batch-{batch_id:04d}.json"
    if cache_p.exists():
        rec = read_json(cache_p)
        if rec.get("status") == "completed":
            return rec["rows"]

    circles = [
        f"1=CONTAINS(POINT('ICRS',ra,dec),CIRCLE('ICRS',{it['ra']:.6f},{it['dec']:.6f},0.0175))"
        for it in items
    ]
    sql = (
        "SELECT TOP 20000 source_id,ra,dec,phot_g_mean_mag,parallax,parallax_error,"
        "bp_rp,phot_variable_flag,ruwe "
        "FROM gaiadr3.gaia_source WHERE phot_g_mean_mag < 16.8 AND (" + " OR ".join(circles) + ")"
    )
    rows_raw = None
    for attempt in range(1, 4):
        try:
            r = requests.post(GAIA_ESA, data={"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": sql}, timeout=(15, 75))
            r.raise_for_status()
            reader = csv.DictReader(io.StringIO(r.text))
            if not {"source_id", "ra", "dec", "phot_g_mean_mag", "phot_variable_flag"}.issubset(reader.fieldnames or []):
                raise ValueError("Invalid Gaia CSV")
            rows_raw = list(reader)
            if len(rows_raw) >= 20000:
                raise ValueError("Truncated at 20000")
            break
        except Exception as exc:
            if attempt == 3:
                write_json(cache_p, {"at": now(), "batch_id": batch_id, "status": "failed", "error": str(exc), "rows": []})
                return []
            time.sleep(attempt * 2)

    if not rows_raw:
        write_json(cache_p, {"at": now(), "batch_id": batch_id, "status": "completed", "rows": []})
        return []

    g_coords = SkyCoord([float(x["ra"]) for x in rows_raw], [float(x["dec"]) for x in rows_raw], unit="deg")
    out_rows = []
    for it in items:
        pt = SkyCoord(it["ra"], it["dec"], unit="deg")
        seps = pt.separation(g_coords).arcsec
        near_idx = [i for i, d in enumerate(seps) if d <= 63.0]
        near = sorted([dict(rows_raw[i], sep_arcsec=float(seps[i])) for i in near_idx], key=lambda x: x["sep_arcsec"])
        rec = {"tic": it["tic"], "ra": it["ra"], "dec": it["dec"], "gal_b": it["gal_b"], "ecl_lat": it["ecl_lat"], "pass": False, "reason": "no_gaia_match"}
        if not near or near[0]["sep_arcsec"] > 1.5 or not near[0]["phot_g_mean_mag"]:
            out_rows.append(rec)
            continue
        tgt = near[0]
        gmag = float(tgt["phot_g_mean_mag"])
        plx = float(tgt["parallax"]) if tgt["parallax"] else None
        if tgt["phot_variable_flag"] == "VARIABLE":
            rec["reason"] = "gaia_variable"
        elif not (10.5 <= gmag <= 13.5):
            rec["reason"] = "mag_out_of_range"
        elif plx is None or plx >= 2.0:
            rec["reason"] = "parallax_ge_2_or_missing"
        else:
            b42 = [n for n in near[1:] if n["sep_arcsec"] <= 42.0 and n["phot_g_mean_mag"] and float(n["phot_g_mean_mag"]) <= gmag + 3.0]
            b63 = [n for n in near[1:] if n["sep_arcsec"] <= 63.0 and n["phot_g_mean_mag"] and float(n["phot_g_mean_mag"]) <= gmag + 0.5]
            if b42 or b63:
                rec["reason"] = "neighbor_blend"
            else:
                rec.update(
                    reason="passed_gaia",
                    gaia_source_id=tgt["source_id"],
                    gaia_g=gmag,
                    gaia_parallax=plx,
                    gaia_bp_rp=float(tgt["bp_rp"]) if tgt["bp_rp"] else None,
                    gaia_ruwe=float(tgt["ruwe"]) if tgt["ruwe"] else None,
                    n_neighbors_63=len(near) - 1,
                )
                rec["pass"] = True
        out_rows.append(rec)

    write_json(cache_p, {"at": now(), "batch_id": batch_id, "status": "completed", "rows": out_rows})
    return out_rows


def check_virgin_and_vsx(item: dict) -> dict:
    tic = item["tic"]
    cache_p = OUT / "prescreen" / f"{tic}.json"
    if cache_p.exists():
        rec = read_json(cache_p)
        if rec.get("status") == "completed":
            return rec

    # 1. TESSCut /sector check: require ZERO sectors <= 82
    secs = None
    for attempt in range(1, 4):
        try:
            r = requests.get("https://mast.stsci.edu/tesscut/api/v0.1/sector", params={"ra": item["ra"], "dec": item["dec"]}, timeout=20)
            r.raise_for_status()
            secs = sorted({int(x["sector"]) for x in r.json().get("results", [])})
            break
        except Exception as exc:
            if attempt == 3:
                res = {"at": now(), "tic": tic, "status": "failed", "error": f"tesscut:{exc}"}
                write_json(cache_p, res)
                return res
            time.sleep(attempt)

    if any(s <= 82 for s in secs):
        res = {"at": now(), "tic": tic, "status": "completed", "all_tess_sectors": secs, "virgin": False, "clean": False}
        write_json(cache_p, res)
        return res

    # 2. VizieR VSX 126" cone check
    coord = f"{item['ra']:.6f} {item['dec']:.6f}"
    for attempt in range(1, 4):
        try:
            r = requests.get(VIZIER, params={"-source": "B/vsx/vsx", "-c": coord, "-c.rs": 126, "-out.max": 50}, timeout=(12, 35))
            r.raise_for_status()
            text = r.text
            if any(l.startswith("#") and ("Error=" in l or "OVERFLOW" in l) for l in text.splitlines()):
                raise ValueError("VizieR VSX error")
            lines = [l for l in text.splitlines() if l.strip() and not l.startswith("#")]
            if not lines:
                n_vsx = 0
            else:
                sep = next(i for i, l in enumerate(lines) if set(l.replace("\t", "").replace(" ", "")) == {"-"})
                n_vsx = len(lines) - (sep + 1)
            res = {
                "at": now(), "tic": tic, "status": "completed",
                "all_tess_sectors": secs, "virgin": True,
                "vsx_hits": n_vsx, "clean": n_vsx == 0,
            }
            write_json(cache_p, res)
            return res
        except Exception as exc:
            if attempt == 3:
                res = {"at": now(), "tic": tic, "status": "failed", "error": f"vsx:{exc}"}
                write_json(cache_p, res)
                return res
            time.sleep(attempt * 2)
    return {"status": "failed"}


def main():
    targets_p = OUT / "targets.json"
    if targets_p.exists():
        print("Already frozen:", targets_p)
        return
    OUT.mkdir(parents=True, exist_ok=True)

    print("1. Loading exclusion-v2...", flush=True)
    with gzip.open(EXCLUSION, "rt") as f:
        excluded = {int(x) for x in f if x.strip()}

    pool = load_pool()
    unexcluded = [x for x in pool if x["tic"] not in excluded]
    print(f"2. S91 RA>=203 |beta|<5.5 |b|>25 pool={len(pool):,}, after exclusion-v2={len(unexcluded):,}", flush=True)

    for x in unexcluded:
        x["rank"] = hashlib.sha256(f"{SEED}:{x['tic']}".encode()).hexdigest()
    unexcluded.sort(key=lambda x: x["rank"])

    print("3. Pre-screening via ESA Gaia DR3 TAP (10.5<=G<=13.5, d>500pc, non-var, isolated)...", flush=True)
    gaia_passed = []
    reasons = {}
    batch_size = 30
    batches = [(bi, unexcluded[bi * batch_size:(bi + 1) * batch_size]) for bi in range(0, min(len(unexcluded), 12000) // batch_size)]
    checked = 0
    for w_start in range(0, len(batches), 20):
        wave = batches[w_start:w_start + 20]
        with ThreadPoolExecutor(max_workers=6) as ex:
            for rows in ex.map(lambda b: gaia_screen_batch(b[0], b[1]), wave):
                for r in rows:
                    checked += 1
                    rsn = r.get("reason", "unknown")
                    reasons[rsn] = reasons.get(rsn, 0) + 1
                    if r.get("pass"):
                        gaia_passed.append(r)
        print(f"   Gaia checked={checked:,}, passed={len(gaia_passed)}, reasons={reasons}", flush=True)
        if len(gaia_passed) >= int(TARGET_COUNT * 1.15):
            break

    rank_map = {x["tic"]: x["rank"] for x in unexcluded[:checked + 100]}
    gaia_passed.sort(key=lambda x: rank_map[x["tic"]])

    print(f"4. Verifying pre-S83==0 (TESSCut) + VSX 126\" clean on {len(gaia_passed)} stars...", flush=True)
    final_cases = []
    stats = {"clean": 0, "not_virgin": 0, "vsx_hit": 0, "failed": 0}
    with ThreadPoolExecutor(max_workers=20) as ex:
        futs = {ex.submit(check_virgin_and_vsx, it): it for it in gaia_passed}
        done = 0
        for f in as_completed(futs):
            it = futs[f]
            vr = f.result()
            done += 1
            if vr.get("status") != "completed":
                stats["failed"] += 1
            elif not vr.get("virgin"):
                stats["not_virgin"] += 1
            elif vr.get("clean"):
                stats["clean"] += 1
                final_cases.append({
                    "tic": it["tic"], "ra": it["ra"], "dec": it["dec"],
                    "gal_b": it["gal_b"], "ecl_lat": it["ecl_lat"],
                    "sectors": [91], "all_tess_sectors": vr["all_tess_sectors"],
                    "gaia_source_id": it["gaia_source_id"], "gaia_g": it["gaia_g"],
                    "gaia_parallax": it["gaia_parallax"], "gaia_bp_rp": it["gaia_bp_rp"],
                    "gaia_ruwe": it["gaia_ruwe"], "n_neighbors_63": it["n_neighbors_63"],
                    "rank": rank_map[it["tic"]],
                })
            else:
                stats["vsx_hit"] += 1
            if done % 200 == 0 or done == len(gaia_passed):
                print(f"   Checked={done}/{len(gaia_passed)}, stats={stats}", flush=True)

    final_cases.sort(key=lambda x: x["rank"])
    selected = final_cases[:TARGET_COUNT]

    manifest = {
        "at": now(),
        "seed": SEED,
        "sectors": [91],
        "detector": "eb-bls-v2",
        "code_fingerprint": code_fingerprint(),
        "exclusion_manifest_sha256": sha256(ROOT / "repo/catalogs/exclusion-v2/manifest.json"),
        "selection_criteria": {
            "sky_region": "QLP S91, RA>=203 deg, |ecliptic lat|<5.5 deg, |galactic lat|>25 deg",
            "virgin_tess": "TESSCut /sector verified ZERO TESS sectors <= 82 (first-ever TESS observation in Sector 91!)",
            "offline_exclusion": "exclusion-v2 (2,039,833 TICs)",
            "gaia_g_range": [10.5, 13.5],
            "gaia_parallax_max_mas": 2.0,
            "gaia_variable_flag": "!= VARIABLE",
            "optical_isolation": "No Gaia neighbor <=42\" with G<=G_tgt+3.0 and none <=63\" with G<=G_tgt+0.5",
            "vsx_prescreen": "Zero VSX hits within 126\"",
        },
        "funnel": {
            "pool_s91_ra203_b25": len(pool),
            "after_exclusion_v2": len(unexcluded),
            "gaia_checked": checked,
            "gaia_reasons": reasons,
            "gaia_passed": len(gaia_passed),
            "virgin_vsx_stats": stats,
            "frozen_selected": len(selected),
        },
        "cases": selected,
    }
    write_json(targets_p, manifest)
    print(f"=== Frozen {len(selected)} VIRGIN S91 targets -> {targets_p} ===", flush=True)


if __name__ == "__main__":
    main()
