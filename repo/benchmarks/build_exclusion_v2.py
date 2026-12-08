"""Upgrade exclusion-v1 -> exclusion-v2 by adding Green 2023 (ellipsoidal) & IJspeert 2024 (OBAF EBs)."""
from __future__ import annotations

import gzip
import time
from pathlib import Path
import requests
from vstar.io import now, read_json, write_json, sha256
from build_exclusion_v1 import parse_vizier_tics

ROOT = Path(__file__).resolve().parents[2]
V1 = ROOT / "repo/catalogs/exclusion-v1"
OUT = ROOT / "repo/catalogs/exclusion-v2"
VIZIER = "https://vizier.idia.ac.za/viz-bin/asu-tsv"


def vizier_fetch(name: str, params: dict, timeout: int = 180):
    dest = OUT / "sources" / f"{name}.tsv.gz"
    meta = OUT / "sources" / f"{name}.receipt.json"
    if dest.exists() and meta.exists():
        m = read_json(meta)
        if m.get("status") == "completed" and sha256(dest) == m.get("sha256"):
            return dest, m
    dest.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 4):
        try:
            r = requests.get(VIZIER, params=params, timeout=(15, timeout))
            r.raise_for_status()
            text = r.text
            if "QUERY_STATUS\tOVERFLOW" in text or any(l.startswith("#") and "Error=" in l for l in text.splitlines()):
                raise ValueError(f"VizieR error/overflow on {name}")
            tmp = dest.with_suffix(".gz.part")
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                f.write(text)
            tmp.replace(dest)
            rec = {
                "at": now(), "name": name, "url": VIZIER, "params": params,
                "status_code": r.status_code, "bytes_gz": dest.stat().st_size,
                "sha256": sha256(dest), "status": "completed",
            }
            write_json(meta, rec)
            return dest, rec
        except Exception as exc:
            if attempt == 3:
                raise RuntimeError(f"Failed {name}: {exc}") from exc
            time.sleep(attempt * 3)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    print("=== Building exclusion-v2 ===", flush=True)
    with gzip.open(V1 / "excluded-tics.txt.gz", "rt") as f:
        all_tics = {int(x) for x in f if x.strip()}
    print(f"  Loaded exclusion-v1: {len(all_tics):,} TICs", flush=True)

    added = {}
    # 1. Green et al. (2023) J/MNRAS/522/29/table3 (15,000 TESS ellipsoidal candidates)
    dg, rg = vizier_fetch("green2023-table3", {"-source": "J/MNRAS/522/29/table3", "-out": "TIC", "-out.max": 50000})
    tg, ng = parse_vizier_tics(dg, "TIC")
    assert 31601301 in tg and ng < 50000, f"Green 2023 positive control failed ({ng})"
    all_tics.update(tg)
    added["green2023_ellipsoidal"] = {"rows": ng, "unique_tics": len(tg), "sha256": rg["sha256"]}
    print(f"  green2023_ellipsoidal: {ng:,} rows ({len(tg):,} unique TICs)", flush=True)

    # 2. IJspeert et al. (2024) J/A+A/691/A242/obaf-eb1 (OBAF TESS EBs)
    di, ri = vizier_fetch("ijspeert2024-obaf-eb1", {"-source": "J/A+A/691/A242/obaf-eb1", "-out": "TIC", "-out.max": 100000})
    ti, ni = parse_vizier_tics(di, "TIC")
    assert ni < 100000 and ni > 10000, f"Unexpected IJspeert 2024 count: {ni}"
    all_tics.update(ti)
    added["ijspeert2024_obaf_ebs"] = {"rows": ni, "unique_tics": len(ti), "sha256": ri["sha256"]}
    print(f"  ijspeert2024_obaf_ebs: {ni:,} rows ({len(ti):,} unique TICs)", flush=True)

    # 3. Also add the 535 S96-S97 targets just screened
    s96_t = {c["tic"] for c in read_json(ROOT / "repo/runs/eb-bls-discovery-2026-12-08/targets.json")["cases"]}
    all_tics.update(s96_t)
    added["prior_eb_bls_s96s97"] = {"unique_tics": len(s96_t)}

    out_gz = OUT / "excluded-tics.txt.gz"
    sorted_tics = sorted(all_tics)
    tmp = out_gz.with_suffix(".gz.part")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        for tic in sorted_tics:
            f.write(f"{tic}\n")
    tmp.replace(out_gz)

    manifest = {
        "at": now(),
        "version": "exclusion-v2",
        "base_version": "exclusion-v1",
        "base_manifest_sha256": sha256(V1 / "manifest.json"),
        "total_unique_excluded_tics": len(sorted_tics),
        "excluded_tics_file": str(out_gz.relative_to(ROOT)),
        "excluded_tics_sha256": sha256(out_gz),
        "excluded_tics_bytes_gz": out_gz.stat().st_size,
        "added_sources": added,
    }
    write_json(OUT / "manifest.json", manifest)
    print(f"=== Done! exclusion-v2 total unique TICs: {len(sorted_tics):,} ===", flush=True)


if __name__ == "__main__":
    main()
