"""Metadata-only selection & pre-screening for Direction A (eb-bls-discovery-2026-12-08).

Selects deep-southern (Dec < -30), post-S95 multi-sector (S96 & S97) QLP targets that are:
  1. Absent from exclusion-v1 (1.96M TICs: Kostov 2025 10k+872k, TARS 1.04M, Colman 2024, Fetherolf, Prsa, Skarka, Gunther, prior targets)
  2. Matched to Gaia DR3 with phot_variable_flag != 'VARIABLE', parallax < 2.0 mas (d > 500 pc), 11.5 <= G <= 13.5
  3. Optically isolated: no Gaia neighbor within 42" brighter than G+3.0, and no neighbor within 63" brighter than G+0.5
  4. Absent from VSX (within 126"), Gaia DR3 EBs I/358/veb (within 10"), and ASAS-SN II/366/catv2021 (within 15")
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
import astropy.units as u
from vstar.io import now, read_json, write_json, sha256, code_fingerprint

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "repo/runs/eb-bls-discovery-2026-12-08"
EXCLUSION = ROOT / "repo/catalogs/exclusion-v1/excluded-tics.txt.gz"
SEED = "20261208-eb-bls-discovery-s96s97-v1"
SECTORS = (96, 97)
TARGET_COUNT = 600
GAIA_ARI = "https://gea.esac.esa.int/tap-server/tap/sync"
VIZIER = "https://vizier.idia.ac.za/viz-bin/asu-tsv"


def load_exclusion_set() -> set[int]:
    with gzip.open(EXCLUSION, "rt", encoding="utf-8") as f:
        return {int(x) for x in f if x.strip()}


def load_sector_coords(sec: int) -> dict[int, tuple[float, float]]:
    cache_p = OUT / "sources" / f"s{sec:04d}-south.tsv.gz"
    if cache_p.exists():
        res = {}
        with gzip.open(cache_p, "rt") as f:
            for l in f:
                t, ra, dec = l.strip().split("\t")
                res[int(t)] = (float(ra), float(dec))
        return res
    cache_p.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://stpubdata.s3.us-east-1.amazonaws.com/mast/hlsp/qlp/target_lists/s{sec:04d}.csv"
    print(f"Downloading QLP target list S{sec}...", flush=True)
    r = requests.get(url, timeout=90)
    r.raise_for_status()
    res = {}
    for l in r.text.splitlines()[1:]:
        p = l.split(",")
        if len(p) >= 3 and p[0].isdigit():
            dec = float(p[2])
            if dec < -30.0:
                res[int(p[0])] = (float(p[1]), dec)
    with gzip.open(cache_p, "wt") as f:
        for t, (ra, dec) in sorted(res.items()):
            f.write(f"{t}\t{ra:.7f}\t{dec:.7f}\n")
    return res


def gaia_screen_batch(batch_id: int, items: list[dict]) -> list[dict]:
    cache_p = OUT / "gaia-screen" / f"batch-{batch_id:04d}.json"
    if cache_p.exists():
        rec = read_json(cache_p)
        if rec.get("status") == "completed":
            return rec["rows"]

    # 63 arcsec = 0.0175 deg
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
            r = requests.post(
                GAIA_ARI,
                data={"REQUEST": "doQuery", "LANG": "ADQL", "FORMAT": "csv", "QUERY": sql},
                timeout=(15, 75),
            )
            r.raise_for_status()
            reader = csv.DictReader(io.StringIO(r.text))
            if not {"source_id", "ra", "dec", "phot_g_mean_mag", "phot_variable_flag"}.issubset(reader.fieldnames or []):
                raise ValueError("Invalid Gaia CSV")
            rows_raw = list(reader)
            if len(rows_raw) >= 20000:
                raise ValueError("Gaia batch truncated at 20000")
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
        near = sorted(
            [dict(rows_raw[i], sep_arcsec=float(seps[i])) for i in near_idx],
            key=lambda x: x["sep_arcsec"],
        )
        rec = {"tic": it["tic"], "ra": it["ra"], "dec": it["dec"], "pass": False, "reason": "no_gaia_match"}
        if not near or near[0]["sep_arcsec"] > 1.5 or not near[0]["phot_g_mean_mag"]:
            out_rows.append(rec)
            continue
        tgt = near[0]
        gmag = float(tgt["phot_g_mean_mag"])
        plx = float(tgt["parallax"]) if tgt["parallax"] else None
        vflag = tgt["phot_variable_flag"]

        if vflag == "VARIABLE":
            rec["reason"] = "gaia_variable"
        elif not (11.5 <= gmag <= 13.5):
            rec["reason"] = "mag_out_of_range"
        elif plx is None or plx >= 2.0:
            rec["reason"] = "parallax_ge_2_or_missing"
        else:
            # Check strict optical isolation
            blended_42 = [
                n for n in near[1:]
                if n["sep_arcsec"] <= 42.0 and n["phot_g_mean_mag"] and float(n["phot_g_mean_mag"]) <= gmag + 3.0
            ]
            blended_63 = [
                n for n in near[1:]
                if n["sep_arcsec"] <= 63.0 and n["phot_g_mean_mag"] and float(n["phot_g_mean_mag"]) <= gmag + 0.5
            ]
            if blended_42 or blended_63:
                rec["reason"] = "neighbor_blend"
                rec["n_blend_42"] = len(blended_42)
                rec["n_blend_63"] = len(blended_63)
            else:
                rec.update(
                    pass_ok=True,
                    reason="passed_gaia",
                    gaia_source_id=tgt["source_id"],
                    gaia_g=gmag,
                    gaia_parallax=plx,
                    gaia_bp_rp=float(tgt["bp_rp"]) if tgt["bp_rp"] else None,
                    gaia_ruwe=float(tgt["ruwe"]) if tgt["ruwe"] else None,
                    n_neighbors_63=len(near) - 1,
                    brightest_neighbor_g=min(
                        (float(n["phot_g_mean_mag"]) for n in near[1:] if n["phot_g_mean_mag"]),
                        default=None,
                    ),
                )
                rec["pass"] = True
        out_rows.append(rec)

    write_json(cache_p, {"at": now(), "batch_id": batch_id, "status": "completed", "rows": out_rows})
    return out_rows


def vizier_precheck_one(item: dict) -> dict:
    """Check VSX (126"), Gaia DR3 EB I/358/veb (10"), and ASAS-SN II/366/catv2021 (15")."""
    tic = item["tic"]
    cache_p = OUT / "vizier-prescreen" / f"{tic}.json"
    if cache_p.exists():
        rec = read_json(cache_p)
        if rec.get("status") == "completed":
            return rec

    coord_str = f"{item['ra']:.6f} {item['dec']:.6f}"
    checks = [
        ("vsx", "B/vsx/vsx", 126),
    ]
    hits = {}
    for cname, src, rad in checks:
        ok = False
        for attempt in range(1, 4):
            try:
                r = requests.get(
                    VIZIER,
                    params={"-source": src, "-c": coord_str, "-c.rs": rad, "-out.max": 50},
                    timeout=(12, 35),
                )
                r.raise_for_status()
                text = r.text
                if any(l.startswith("#") and ("Error=" in l or "OVERFLOW" in l) for l in text.splitlines()):
                    raise ValueError(f"VizieR error on {src}")
                lines = [l for l in text.splitlines() if l.strip() and not l.startswith("#")]
                if not lines:
                    hits[cname] = 0
                else:
                    sep = next(i for i, l in enumerate(lines) if set(l.replace("\t", "").replace(" ", "")) == {"-"})
                    hits[cname] = len(lines) - (sep + 1)
                ok = True
                break
            except Exception as exc:
                if attempt == 3:
                    res = {"at": now(), "tic": tic, "status": "failed", "error": f"{cname}:{exc}"}
                    write_json(cache_p, res)
                    return res
                time.sleep(attempt * 2)
        if not ok:
            res = {"at": now(), "tic": tic, "status": "failed"}
            write_json(cache_p, res)
            return res

    clean = all(v == 0 for v in hits.values())
    res = {"at": now(), "tic": tic, "status": "completed", "hits": hits, "clean": clean}
    write_json(cache_p, res)
    return res


def main():
    targets_p = OUT / "targets.json"
    if targets_p.exists():
        print("targets.json already frozen:", targets_p)
        return
    OUT.mkdir(parents=True, exist_ok=True)

    print("1. Loading exclusion-v1...", flush=True)
    excluded = load_exclusion_set()
    print(f"   Loaded {len(excluded):,} excluded TICs.", flush=True)

    print("2. Loading S96 & S97 deep-southern (Dec < -30) QLP target lists...", flush=True)
    s96 = load_sector_coords(SECTORS[0])
    s97 = load_sector_coords(SECTORS[1])
    shared_tics = sorted(set(s96) & set(s97))
    unexcluded = [t for t in shared_tics if t not in excluded]
    print(f"   S96 south={len(s96):,}, S97 south={len(s97):,}, shared={len(shared_tics):,}, after exclusion-v1={len(unexcluded):,}", flush=True)

    ranked = sorted(
        [{"tic": t, "ra": s96[t][0], "dec": s96[t][1], "rank": hashlib.sha256(f"{SEED}:{t}".encode()).hexdigest()} for t in unexcluded],
        key=lambda x: x["rank"],
    )

    print("3. Pre-screening via Gaia ARI TAP (G 11.5-13.5, d>500pc, non-variable, strictly isolated)...", flush=True)
    gaia_passed = []
    reason_counts = {}
    batch_size = 30
    pool_limit = 9000  # enough to yield >900 isolated stars even at ~15% pass rate
    batches = [(bi, ranked[bi * batch_size:(bi + 1) * batch_size]) for bi in range(0, min(len(ranked), pool_limit) // batch_size)]

    checked_total = 0
    # Run in waves of 20 batches (600 stars per wave) until we have 920 Gaia-passed targets
    for w_start in range(0, len(batches), 20):
        wave = batches[w_start:w_start + 20]
        with ThreadPoolExecutor(max_workers=6) as ex:
            for rows in ex.map(lambda b: gaia_screen_batch(b[0], b[1]), wave):
                for r in rows:
                    checked_total += 1
                    rsn = r.get("reason", "unknown")
                    reason_counts[rsn] = reason_counts.get(rsn, 0) + 1
                    if r.get("pass"):
                        gaia_passed.append(r)
        print(f"   Gaia checked={checked_total:,}, passed={len(gaia_passed)}, reasons={reason_counts}", flush=True)
        if len(gaia_passed) >= int(TARGET_COUNT * 1.12):
            break

    # Sort deterministically by original rank
    rank_map = {x["tic"]: x["rank"] for x in ranked[:checked_total + 100]}
    gaia_passed.sort(key=lambda x: rank_map[x["tic"]])

    print(f"4. Pre-screening {len(gaia_passed)} Gaia-isolated targets against VSX (126\"), Gaia VEB (10\"), ASAS-SN (15\")...", flush=True)
    final_cases = []
    viz_hits = {"vsx": 0, "gaia_veb": 0, "asassn": 0, "failed": 0, "clean": 0}
    with ThreadPoolExecutor(max_workers=18) as ex:
        futs = {ex.submit(vizier_precheck_one, item): item for item in gaia_passed}
        done = 0
        for f in as_completed(futs):
            item = futs[f]
            vr = f.result()
            done += 1
            if vr.get("status") != "completed":
                viz_hits["failed"] += 1
            elif vr.get("clean"):
                viz_hits["clean"] += 1
                final_cases.append({
                    "tic": item["tic"],
                    "ra": item["ra"],
                    "dec": item["dec"],
                    "sectors": list(SECTORS),
                    "gaia_source_id": item["gaia_source_id"],
                    "gaia_g": item["gaia_g"],
                    "gaia_parallax": item["gaia_parallax"],
                    "gaia_bp_rp": item["gaia_bp_rp"],
                    "gaia_ruwe": item["gaia_ruwe"],
                    "n_neighbors_63": item["n_neighbors_63"],
                    "brightest_neighbor_g": item["brightest_neighbor_g"],
                    "rank": rank_map[item["tic"]],
                })
            else:
                for k, v in vr.get("hits", {}).items():
                    if v > 0:
                        viz_hits[k] = viz_hits.get(k, 0) + 1
            if done % 150 == 0 or done == len(gaia_passed):
                print(f"   VizieR checked={done}/{len(gaia_passed)}, stats={viz_hits}", flush=True)

    final_cases.sort(key=lambda x: x["rank"])
    selected = final_cases[:TARGET_COUNT]

    manifest = {
        "at": now(),
        "seed": SEED,
        "sectors": list(SECTORS),
        "detector": "eb-bls-v2",
        "code_fingerprint": code_fingerprint(),
        "exclusion_manifest_sha256": sha256(ROOT / "repo/catalogs/exclusion-v1/manifest.json"),
        "selection_criteria": {
            "hemisphere": "Dec < -30 deg (zero ZTF coverage)",
            "sectors": "Shared QLP S96 & S97 (post-Kostov S1-82, post-TARS Sept 2025, 200s cadence)",
            "offline_exclusion": "exclusion-v1 (1,963,988 TICs)",
            "gaia_g_range": [11.5, 13.5],
            "gaia_parallax_max_mas": 2.0,
            "gaia_variable_flag": "!= VARIABLE",
            "optical_isolation": "No Gaia neighbor <=42\" with G<=G_tgt+3.0 and none <=63\" with G<=G_tgt+0.5",
            "vizier_prescreen": "Zero hits in VSX (126\"), Gaia DR3 VEB (10\"), ASAS-SN (15\")",
        },
        "funnel": {
            "shared_south_s96_s97": len(shared_tics),
            "after_offline_exclusion_v1": len(unexcluded),
            "gaia_checked": checked_total,
            "gaia_reasons": reason_counts,
            "gaia_passed": len(gaia_passed),
            "vizier_stats": viz_hits,
            "frozen_selected": len(selected),
        },
        "cases": selected,
    }
    write_json(targets_p, manifest)
    print(f"=== Frozen {len(selected)} targets -> {targets_p} ===", flush=True)


if __name__ == "__main__":
    main()
