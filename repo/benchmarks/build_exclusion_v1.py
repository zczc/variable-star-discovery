"""Build the offline pre-screening exclusion index (exclusion-v1) for Direction A."""
import csv
import gzip
import hashlib
import io
import json
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import requests
from vstar.io import now, read_json, write_json, sha256

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "repo/catalogs/exclusion-v1"
VIZIER = "https://vizier.idia.ac.za/viz-bin/asu-tsv"


def vizier_fetch(name, params, timeout=180):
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
                raise ValueError(f"VizieR overflow or error for {name}")
            tmp = dest.with_suffix(".gz.part")
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                f.write(text)
            tmp.replace(dest)
            digest = sha256(dest)
            rec = {
                "at": now(),
                "name": name,
                "url": VIZIER,
                "params": params,
                "status_code": r.status_code,
                "bytes_gz": dest.stat().st_size,
                "sha256": digest,
                "status": "completed",
            }
            write_json(meta, rec)
            return dest, rec
        except Exception as exc:
            if attempt == 3:
                raise RuntimeError(f"Failed fetching {name}: {exc}") from exc
            time.sleep(attempt * 3)


def parse_vizier_tics(gz_path, col="TIC"):
    tics = set()
    rows = 0
    with gzip.open(gz_path, "rt", encoding="utf-8") as f:
        lines = [l for l in f if l.strip() and not l.startswith("#")]
    if not lines:
        return tics, 0
    header = [h.strip() for h in lines[0].split("\t")]
    if col not in header:
        raise ValueError(f"Column {col} not in {header}")
    idx = header.index(col)
    sep = next(
        i for i in range(1, min(6, len(lines)))
        if set(lines[i].replace("\t", "").replace(" ", "").strip()) == {"-"}
    )
    for line in lines[sep + 1:]:
        parts = line.split("\t")
        if idx < len(parts):
            raw = parts[idx].strip()
            if raw:
                tics.add(int(raw.removesuffix(".0")))
                rows += 1
    return tics, rows


def fetch_kostov_table2():
    # Fetch all 872,720 rows in disjoint TIC ranges to stay well under per-query limits
    ranges = [
        ("kostov2025-t2-01", "<100000000"),
        ("kostov2025-t2-02", "100000000..199999999"),
        ("kostov2025-t2-03", "200000000..299999999"),
        ("kostov2025-t2-04", "300000000..399999999"),
        ("kostov2025-t2-05", "400000000..499999999"),
        ("kostov2025-t2-06", ">=500000000"),
    ]

    def job(item):
        name, cond = item
        dest, rec = vizier_fetch(
            name,
            {"-source": "J/ApJS/279/50/table2", "-out": "TIC", "TIC": cond, "-out.max": 350000},
            timeout=180,
        )
        tics, rows = parse_vizier_tics(dest, "TIC")
        assert rows < 350000, f"Hit row cap in {name}: {rows}"
        print(f"  {name} ({cond}): {rows:,} rows ({len(tics):,} unique TICs)", flush=True)
        return name, tics, rows, rec

    all_tics = set()
    total_rows = 0
    recs = []
    with ThreadPoolExecutor(max_workers=3) as ex:
        for name, tics, rows, rec in ex.map(job, ranges):
            all_tics.update(tics)
            total_rows += rows
            recs.append({"name": name, "rows": rows, "sha256": rec["sha256"]})
    assert 1051 in all_tics and 4482 in all_tics and 8639 in all_tics, "Kostov table2 positive controls missing"
    assert total_rows == 872720, f"Expected 872720 rows in Kostov table2, got {total_rows}"
    return all_tics, total_rows, recs


def load_local_catalogs():
    sources = {}
    all_tics = set()

    # 1. TARS (Boyle 2026)
    tars_zip = ROOT / "repo/runs/discovery-2000-2026-11-23/late-catalogs/tars-zenodo/tars_table_2.csv.zip"
    tars_tics = set()
    tars_rows = 0
    with zipfile.ZipFile(tars_zip) as zf:
        csv_name = next(n for n in zf.namelist() if n.endswith(".csv"))
        with zf.open(csv_name) as raw:
            reader = csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8"))
            idfield = next(f for f in reader.fieldnames if f.lower() in ("tic", "tic_id", "ticid"))
            for row in reader:
                tars_rows += 1
                val = row[idfield].strip().removesuffix(".0")
                if val:
                    tars_tics.add(int(val))
    sources["boyle2026_tars"] = {"rows": tars_rows, "unique_tics": len(tars_tics), "path": str(tars_zip.relative_to(ROOT))}
    all_tics.update(tars_tics)
    print(f"  boyle2026_tars: {tars_rows:,} rows ({len(tars_tics):,} unique TICs)", flush=True)

    # 2. Colman 2024
    colman_csv = ROOT / "repo/runs/discovery-2000-2026-11-23/late-catalogs/rotation2024-zenodo/complete.csv"
    colman_tics = set()
    colman_rows = 0
    with colman_csv.open(encoding="utf-8") as f:
        reader = csv.DictReader(f)
        idfield = next(f for f in reader.fieldnames if f.lower() in ("tic", "tic_id", "ticid"))
        for row in reader:
            colman_rows += 1
            val = row[idfield].strip().removesuffix(".0")
            if val:
                colman_tics.add(int(val))
    sources["colman2024_rotation"] = {"rows": colman_rows, "unique_tics": len(colman_tics), "path": str(colman_csv.relative_to(ROOT))}
    all_tics.update(colman_tics)
    print(f"  colman2024_rotation: {colman_rows:,} rows ({len(colman_tics):,} unique TICs)", flush=True)

    # 3. Fetherolf 2023 (from cached catalog-index.json)
    feth_idx = ROOT / "repo/runs/discovery-2000-2026-11-23/catalog-index.json"
    feth_tics = set()
    for tinfo in read_json(feth_idx)["tables"].values():
        for t in tinfo["tics"]:
            feth_tics.add(int(t))
    sources["fetherolf2023"] = {"unique_tics": len(feth_tics), "path": str(feth_idx.relative_to(ROOT))}
    all_tics.update(feth_tics)
    print(f"  fetherolf2023: {len(feth_tics):,} unique TICs", flush=True)

    # 4. Prsa 2022 TESS EBs
    eb_csv = ROOT / "repo/benchmarks/scale-validation-v01/catalogs/tess-ebs.csv"
    eb_tics = set()
    with eb_csv.open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            val = row.get("tess_id", "").strip()
            if val:
                eb_tics.add(int(val))
    sources["prsa2022_tess_ebs"] = {"unique_tics": len(eb_tics), "path": str(eb_csv.relative_to(ROOT))}
    all_tics.update(eb_tics)
    print(f"  prsa2022_tess_ebs: {len(eb_tics):,} unique TICs", flush=True)

    # 5. Skarka 2022 labelled variables
    skarka_txt = ROOT / "repo/benchmarks/labelled-validation-v01/sources/north-harvard.txt"
    skarka_tics = set()
    lines = [x for x in skarka_txt.read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")]
    for row in csv.DictReader(lines[3:], fieldnames=lines[0].split("\t"), delimiter="\t"):
        row = {k: v.strip() for k, v in row.items()}
        if row.get("VType") and row.get("Name"):
            skarka_tics.add(int(row["Name"]))
    sources["skarka2022_variables"] = {"unique_tics": len(skarka_tics), "path": str(skarka_txt.relative_to(ROOT))}
    all_tics.update(skarka_tics)
    print(f"  skarka2022_variables: {len(skarka_tics):,} unique TICs", flush=True)

    # 6. All prior project targets
    from select_scale_validation import previous_tics
    from search_discovery_batch import collect_tics
    prior = set(previous_tics())
    for folder in [ROOT / "repo/benchmarks", ROOT / "repo/runs"]:
        for name in ["targets.json", "blind-inputs.json", "input-manifest.json", "candidates.json", "pool.json"]:
            for p in folder.glob("*/" + name):
                collect_tics(read_json(p), prior)
    prior_ints = {int(str(x).strip()) for x in prior if str(x).strip().isdigit()}
    sources["prior_project_targets"] = {"unique_tics": len(prior_ints)}
    all_tics.update(prior_ints)
    print(f"  prior_project_targets: {len(prior_ints):,} unique TICs", flush=True)

    return all_tics, sources


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    print("=== Building exclusion-v1 ===", flush=True)
    all_tics = set()
    sources = {}

    # 1. Kostov 2025 table3 (full columns kept for validation benchmark!)
    d3, r3 = vizier_fetch(
        "kostov2025-table3",
        {"-source": "J/ApJS/279/50/table3", "-out": "TIC,RAJ2000,DEJ2000,Tmag,Per,T0-pri,Depth-pri,Dur-pri,T0-sec,Phase,Depth-sec,Dur-sec,Sect,RUWE,Teff", "-out.max": 20000},
    )
    t3, n3 = parse_vizier_tics(d3, "TIC")
    assert 8636 in t3 and n3 == 7936, f"Unexpected Kostov table3: {n3}"
    all_tics.update(t3)
    sources["kostov2025_table3_vetted_ebs"] = {"rows": n3, "unique_tics": len(t3), "sha256": r3["sha256"]}
    print(f"  kostov2025_table3: {n3:,} rows ({len(t3):,} unique TICs)", flush=True)

    # 2. Kostov 2025 table4 (2,065 known EBs)
    d4, r4 = vizier_fetch(
        "kostov2025-table4",
        {"-source": "J/ApJS/279/50/table4", "-out": "TIC,RAJ2000,DEJ2000,Per-TESS", "-out.max": 10000},
    )
    t4, n4 = parse_vizier_tics(d4, "TIC")
    assert 10507 in t4 and n4 == 2065, f"Unexpected Kostov table4: {n4}"
    all_tics.update(t4)
    sources["kostov2025_table4_known_ebs"] = {"rows": n4, "unique_tics": len(t4), "sha256": r4["sha256"]}
    print(f"  kostov2025_table4: {n4:,} rows ({len(t4):,} unique TICs)", flush=True)

    # 3. Kostov 2025 table2 (872,720 unvetted EB candidates)
    t2, n2, recs2 = fetch_kostov_table2()
    all_tics.update(t2)
    sources["kostov2025_table2_candidates"] = {"rows": n2, "unique_tics": len(t2), "parts": recs2}

    # 4. Gunther 2020 flares/rotators (J/AJ/159/60/table2)
    dg, rg = vizier_fetch(
        "gunther2020-table2",
        {"-source": "J/AJ/159/60/table2", "-out": "TIC", "-out.max": 50000},
    )
    tg, ng = parse_vizier_tics(dg, "TIC")
    assert 150145456 in tg and ng < 50000
    all_tics.update(tg)
    sources["gunther2020_flares"] = {"rows": ng, "unique_tics": len(tg), "sha256": rg["sha256"]}
    print(f"  gunther2020_table2: {ng:,} rows ({len(tg):,} unique TICs)", flush=True)

    # 6. Local catalogs
    local_tics, local_sources = load_local_catalogs()
    all_tics.update(local_tics)
    sources.update(local_sources)

    # Write sorted deduplicated TIC list
    out_gz = OUT / "excluded-tics.txt.gz"
    sorted_tics = sorted(all_tics)
    tmp = out_gz.with_suffix(".gz.part")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        for tic in sorted_tics:
            f.write(f"{tic}\n")
    tmp.replace(out_gz)

    manifest = {
        "at": now(),
        "version": "exclusion-v1",
        "total_unique_excluded_tics": len(sorted_tics),
        "excluded_tics_file": str(out_gz.relative_to(ROOT)),
        "excluded_tics_sha256": sha256(out_gz),
        "excluded_tics_bytes_gz": out_gz.stat().st_size,
        "sources": sources,
        "note": "Offline TIC exclusion index. Absence from this index is NOT proof of novelty; online Gaia DR3, VSX, ASAS-SN, ATLAS, ZTF, SIMBAD, TIC duplicate/split, and literature checks remain mandatory before any discovery claim.",
    }
    write_json(OUT / "manifest.json", manifest)
    print(f"=== Done! Total unique excluded TICs: {len(sorted_tics):,} ({out_gz.stat().st_size/1e6:.2f} MB gz) ===", flush=True)


if __name__ == "__main__":
    main()
