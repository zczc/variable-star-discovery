"""Direct public S3/MAST QLP FITS transport with gzip compression, receipts, and disk guard."""
from __future__ import annotations

import gzip
import hashlib
import io
import os
import shutil
import time
from pathlib import Path
import requests
from astropy.io import fits
from vstar.io import now, read_json, write_json, sha256

MIN_FREE_BYTES = 3 * 1024 ** 3  # Hard stop if free space drops below 3 GiB


def qlp_s3_url(tic: int, sector: int) -> str:
    t16 = f"{int(tic):016d}"
    s4 = f"{int(sector):04d}"
    return (
        f"https://stpubdata.s3.us-east-1.amazonaws.com/mast/hlsp/qlp/"
        f"s{s4}/{t16[:4]}/{t16[4:8]}/{t16[8:12]}/{t16[12:16]}/"
        f"hlsp_qlp_tess_ffi_s{s4}-{t16}_tess_v01_llc.fits"
    )


def qlp_mast_url(tic: int, sector: int) -> str:
    t16 = f"{int(tic):016d}"
    s4 = f"{int(sector):04d}"
    return (
        f"https://archive.stsci.edu/hlsps/qlp/"
        f"s{s4}/{t16[:4]}/{t16[4:8]}/{t16[8:12]}/{t16[12:16]}/"
        f"hlsp_qlp_tess_ffi_s{s4}-{t16}_tess_v01_llc.fits"
    )


def qlp_filename(tic: int, sector: int) -> str:
    return f"hlsp_qlp_tess_ffi_s{int(sector):04d}-{int(tic):016d}_tess_v01_llc.fits.gz"


def fetch_qlp_fits(tic: int, sector: int, cache_dir: Path, attempts: int = 3) -> tuple[Path, dict]:
    """Download a QLP light curve FITS, verify header TIC/sector, store as .fits.gz + receipt."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    dest = cache_dir / qlp_filename(tic, sector)
    receipt_path = dest.with_suffix(".receipt.json")

    if dest.exists() and receipt_path.exists():
        rec = read_json(receipt_path)
        if rec.get("status") == "completed" and rec.get("tic") == int(tic) and rec.get("sector") == int(sector):
            if sha256(dest) == rec.get("sha256_gz"):
                return dest, rec

    free = shutil.disk_usage(cache_dir).free
    if free < MIN_FREE_BYTES:
        raise OSError(f"Disk free space {free / 1e9:.2f} GB below safety floor {MIN_FREE_BYTES / 1e9:.1f} GB")

    urls = [qlp_s3_url(tic, sector), qlp_mast_url(tic, sector)]
    last_err = None
    for url in urls:
        for attempt in range(1, attempts + 1):
            try:
                r = requests.get(url, timeout=(12, 45))
                if r.status_code == 404:
                    last_err = f"404 at {url}"
                    break
                r.raise_for_status()
                raw = r.content
                cl = r.headers.get("Content-Length")
                if cl and len(raw) != int(cl):
                    raise ValueError(f"Truncated download: got {len(raw)}, expected {cl}")

                # Validate FITS integrity and identity in memory
                with fits.open(io.BytesIO(raw), memmap=False) as hdul:
                    hdul.verify("exception")
                    h0 = hdul[0].header
                    if int(h0["TICID"]) != int(tic) or int(h0["SECTOR"]) != int(sector):
                        raise ValueError(
                            f"Header mismatch: got TIC={h0['TICID']} S={h0['SECTOR']}, expected TIC={tic} S={sector}"
                        )
                    if len(hdul) < 2 or hdul[1].data is None:
                        raise ValueError("Missing LIGHTCURVE table")
                    n_rows = len(hdul[1].data)

                raw_sha = hashlib.sha256(raw).hexdigest()
                tmp = dest.with_suffix(".gz.part")
                with gzip.open(tmp, "wb", compresslevel=6) as f:
                    f.write(raw)
                os.replace(tmp, dest)
                gz_sha = sha256(dest)
                rec = {
                    "at": now(),
                    "tic": int(tic),
                    "sector": int(sector),
                    "url": url,
                    "bytes_raw": len(raw),
                    "bytes_gz": dest.stat().st_size,
                    "sha256_raw": raw_sha,
                    "sha256_gz": gz_sha,
                    "n_rows": n_rows,
                    "status": "completed",
                }
                write_json(receipt_path, rec)
                return dest, rec
            except Exception as exc:
                last_err = str(exc)
                if attempt < attempts:
                    time.sleep(min(2 ** attempt, 6))
    raise RuntimeError(f"Failed fetching QLP TIC {tic} S{sector}: {last_err}")
