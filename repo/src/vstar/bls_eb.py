"""BLS detached eclipsing binary detector and QLP multi-aperture vetter (eb-bls-v1).

Kept strictly separate from the sealed v4 periodic detector and prior baselines.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterable
import numpy as np
from astropy.io import fits
from astropy.timeseries import BoxLeastSquares
from scipy.ndimage import median_filter


@dataclass(frozen=True)
class BlsEbConfig:
    min_period_d: float = 0.8
    max_period_d: float = 20.0
    durations_d: tuple[float, ...] = (0.04, 0.06, 0.09, 0.13, 0.18, 0.25, 0.34)
    max_duty_cycle: float = 0.15
    orbit_gap_d: float = 0.30
    edge_trim_d: float = 0.15
    detrend_window_d: float = 1.6
    bkg_sigma_clip: float = 8.0
    pos_outlier_sigma: float = 6.0
    # Hard vetting thresholds
    min_sde: float = 8.0
    min_depth: float = 0.012
    min_snr: float = 12.0
    min_asymmetry: float = 2.5
    min_depth_over_sigma: float = 3.0
    min_events: int = 3
    min_event_snr: float = 3.5
    min_event_depth_frac: float = 0.45
    max_event_mad_frac: float = 0.35
    min_sap_depth_ratio: float = 0.50
    max_aperture_lag_over_sml: float = 1.35
    max_bkg_jump_sigma: float = 5.0
    require_multi_sector_if_available: bool = True


@dataclass
class QlpSectorCurve:
    tic: int
    sector: int
    time: np.ndarray
    flux: np.ndarray
    sap_flux: np.ndarray
    sys_flux: np.ndarray | None
    sml_flux: np.ndarray | None
    lag_flux: np.ndarray | None
    sap_x: np.ndarray | None
    sap_y: np.ndarray | None
    sap_bkg: np.ndarray | None
    tmag: float | None
    ra: float | None
    dec: float | None
    cadence_s: float


def _robust_mad(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    if x.size == 0:
        return np.nan
    med = np.median(x)
    return float(1.4826 * np.median(np.abs(x - med)))


def _running_median_detrend(time: np.ndarray, flux: np.ndarray, window_d: float) -> np.ndarray:
    """Eclipse-preserving iterative running-median detrending on a continuous segment."""
    n = time.size
    if n < 15:
        med = np.nanmedian(flux)
        return flux / med if np.isfinite(med) and med > 0 else np.ones_like(flux)
    dt = float(np.nanmedian(np.diff(time)))
    if not np.isfinite(dt) or dt <= 0:
        dt = 200.0 / 86400.0
    win = max(15, int(round(window_d / dt)))
    if win % 2 == 0:
        win += 1
    win = min(win, n if n % 2 == 1 else n - 1)
    if win < 5:
        med = np.nanmedian(flux)
        return flux / med

    # Pass 1: initial running median
    trend = median_filter(flux, size=win, mode="nearest")
    resid = flux - trend
    mad = _robust_mad(resid)
    if not np.isfinite(mad) or mad <= 0:
        return flux / np.where(trend > 0, trend, np.nanmedian(flux))

    # Pass 2: mask deep downward excursions (>2.5 MAD below trend) and re-interpolate continuum
    in_dip = resid < -2.5 * mad
    if np.any(in_dip) and np.sum(~in_dip) >= 10:
        clean_t = time[~in_dip]
        clean_f = flux[~in_dip]
        interp_f = np.interp(time, clean_t, clean_f)
        trend = median_filter(interp_f, size=win, mode="nearest")

    trend = np.where(np.isfinite(trend) & (trend > 0), trend, np.nanmedian(flux))
    return flux / trend


def _detrend_sector_series(time: np.ndarray, flux: np.ndarray, cfg: BlsEbConfig) -> np.ndarray:
    """Detrend each continuous orbit segment separately; returns relative flux (baseline ~ 0)."""
    out = np.full_like(flux, np.nan, dtype=float)
    valid = np.isfinite(time) & np.isfinite(flux) & (flux > 0)
    idx = np.flatnonzero(valid)
    if idx.size < 20:
        return out
    t_v = time[idx]
    splits = np.flatnonzero(np.diff(t_v) > cfg.orbit_gap_d) + 1
    groups = np.split(idx, splits)
    for grp in groups:
        if grp.size < 20:
            continue
        norm = _running_median_detrend(time[grp], flux[grp], cfg.detrend_window_d)
        out[grp] = norm - 1.0
    return out


def load_qlp_curve(path: Path, cfg: BlsEbConfig | None = None) -> QlpSectorCurve:
    """Load and clean a single-sector QLP light curve FITS file."""
    cfg = cfg or BlsEbConfig()
    with fits.open(path, memmap=False) as hdul:
        h0 = hdul[0].header
        d = hdul[1].data
        cols = set(hdul[1].columns.names)

        tic = int(h0["TICID"])
        sector = int(h0["SECTOR"])
        tmag = float(h0["TESSMAG"]) if "TESSMAG" in h0 and h0["TESSMAG"] is not None else None
        ra = float(h0["RA_OBJ"]) if "RA_OBJ" in h0 and h0["RA_OBJ"] is not None else None
        dec = float(h0["DEC_OBJ"]) if "DEC_OBJ" in h0 and h0["DEC_OBJ"] is not None else None

        time = np.asarray(d["TIME"], dtype=float)
        qual = np.asarray(d["QUALITY"], dtype=int) if "QUALITY" in cols else np.zeros(len(time), dtype=int)

        if "DET_FLUX" in cols:
            primary_col = "DET_FLUX"
            sml_col = "DET_FLUX_SML" if "DET_FLUX_SML" in cols else None
            lag_col = "DET_FLUX_LAG" if "DET_FLUX_LAG" in cols else None
        elif "KSPSAP_FLUX" in cols:
            primary_col = "KSPSAP_FLUX"
            sml_col = "KSPSAP_FLUX_SML" if "KSPSAP_FLUX_SML" in cols else None
            lag_col = "KSPSAP_FLUX_LAG" if "KSPSAP_FLUX_LAG" in cols else None
        else:
            raise ValueError(f"Unsupported QLP flux columns: {sorted(cols)}")

        flux = np.asarray(d[primary_col], dtype=float)
        sap = np.asarray(d["SAP_FLUX"], dtype=float) if "SAP_FLUX" in cols else flux.copy()
        sys_f = np.asarray(d["SYS_RM_FLUX"], dtype=float) if "SYS_RM_FLUX" in cols else None
        sml_f = np.asarray(d[sml_col], dtype=float) if sml_col else None
        lag_f = np.asarray(d[lag_col], dtype=float) if lag_col else None
        sap_x = np.asarray(d["SAP_X"], dtype=float) if "SAP_X" in cols else None
        sap_y = np.asarray(d["SAP_Y"], dtype=float) if "SAP_Y" in cols else None
        sap_bkg = np.asarray(d["SAP_BKG"], dtype=float) if "SAP_BKG" in cols else None

    # Sort by time and apply basic mask
    order = np.argsort(time)
    time, qual, flux, sap = time[order], qual[order], flux[order], sap[order]
    sys_f = sys_f[order] if sys_f is not None else None
    sml_f = sml_f[order] if sml_f is not None else None
    lag_f = lag_f[order] if lag_f is not None else None
    sap_x = sap_x[order] if sap_x is not None else None
    sap_y = sap_y[order] if sap_y is not None else None
    sap_bkg = sap_bkg[order] if sap_bkg is not None else None

    good = (qual == 0) & np.isfinite(time) & np.isfinite(flux) & (flux > 0)
    if sap_bkg is not None:
        bkg_fin = sap_bkg[good & np.isfinite(sap_bkg)]
        if bkg_fin.size > 30:
            bkg_med = np.median(bkg_fin)
            bkg_mad = _robust_mad(bkg_fin)
            if np.isfinite(bkg_mad) and bkg_mad > 0:
                good &= (~np.isfinite(sap_bkg)) | (sap_bkg <= bkg_med + cfg.bkg_sigma_clip * bkg_mad)

    # Trim orbit edges around data gaps to kill momentum-dump / downlink ramps
    good_idx = np.flatnonzero(good)
    if good_idx.size > 30:
        t_g = time[good_idx]
        splits = np.flatnonzero(np.diff(t_g) > cfg.orbit_gap_d) + 1
        keep = np.zeros(time.size, dtype=bool)
        for grp in np.split(good_idx, splits):
            if grp.size < 20:
                continue
            tg = time[grp]
            if tg[-1] - tg[0] <= 2.5 * cfg.edge_trim_d:
                continue
            in_bounds = (tg >= tg[0] + cfg.edge_trim_d) & (tg <= tg[-1] - cfg.edge_trim_d)
            keep[grp[in_bounds]] = True
        good &= keep

    time = time[good]
    flux = flux[good]
    sap = sap[good]
    sys_f = sys_f[good] if sys_f is not None else None
    sml_f = sml_f[good] if sml_f is not None else None
    lag_f = lag_f[good] if lag_f is not None else None
    sap_x = sap_x[good] if sap_x is not None else None
    sap_y = sap_y[good] if sap_y is not None else None
    sap_bkg = sap_bkg[good] if sap_bkg is not None else None

    dt_s = float(np.nanmedian(np.diff(time)) * 86400.0) if time.size > 2 else np.nan
    return QlpSectorCurve(
        tic=tic,
        sector=sector,
        time=time,
        flux=flux,
        sap_flux=sap,
        sys_flux=sys_f,
        sml_flux=sml_f,
        lag_flux=lag_f,
        sap_x=sap_x,
        sap_y=sap_y,
        sap_bkg=sap_bkg,
        tmag=tmag,
        ra=ra,
        dec=dec,
        cadence_s=dt_s,
    )


def _measure_phase_depth(
    time: np.ndarray,
    rel_flux: np.ndarray,
    period: float,
    t0: float,
    duration: float,
) -> tuple[float, float, int]:
    """Measure eclipse depth, error, and in-transit count for a relative flux series."""
    valid = np.isfinite(time) & np.isfinite(rel_flux)
    if np.sum(valid) < 20:
        return np.nan, np.nan, 0
    t = time[valid]
    y = rel_flux[valid]
    phase = ((t - t0 + 0.5 * period) % period) - 0.5 * period
    in_tr = np.abs(phase) <= 0.45 * duration
    out_tr = (np.abs(phase) >= 0.75 * duration) & (np.abs(phase) <= min(0.40 * period, 3.0 * duration))
    if np.sum(out_tr) < 10:
        out_tr = np.abs(phase) >= 0.75 * duration
    n_in = int(np.sum(in_tr))
    if n_in < 3 or np.sum(out_tr) < 10:
        return np.nan, np.nan, n_in
    ooe_med = float(np.median(y[out_tr]))
    ooe_sig = _robust_mad(y[out_tr])
    in_med = float(np.median(y[in_tr]))
    depth = ooe_med - in_med
    err = float(ooe_sig / np.sqrt(n_in)) if np.isfinite(ooe_sig) and ooe_sig > 0 else np.nan
    return float(depth), err, n_in


def _measure_individual_events(
    time: np.ndarray,
    rel_flux: np.ndarray,
    sector_arr: np.ndarray,
    period: float,
    t0: float,
    duration: float,
    ooe_sigma: float,
) -> list[dict]:
    """Measure every predicted eclipse event individually across all sectors."""
    k_min = int(np.floor((time[0] - t0) / period))
    k_max = int(np.ceil((time[-1] - t0) / period))
    events = []
    half_core = 0.45 * duration
    side_in = 0.75 * duration
    side_out = min(0.40 * period, max(2.5 * duration, 0.25))
    for k in range(k_min, k_max + 1):
        tc = t0 + k * period
        dt = time - tc
        in_core = np.abs(dt) <= half_core
        n_in = int(np.sum(in_core))
        if n_in < 4:
            continue
        before = (dt >= -side_out) & (dt <= -side_in)
        after = (dt >= side_in) & (dt <= side_out)
        n_b, n_a = int(np.sum(before)), int(np.sum(after))
        if n_b < 4 and n_a < 4:
            continue
        if n_b >= 4 and n_a >= 4:
            t1, t2 = float(np.median(dt[before])), float(np.median(dt[after]))
            y1, y2 = float(np.median(rel_flux[before])), float(np.median(rel_flux[after]))
            base = y1 + (y2 - y1) * (dt[in_core] - t1) / (t2 - t1)
            depth = float(np.median(base - rel_flux[in_core]))
        else:
            side = before if n_b >= n_a else after
            depth = float(np.median(rel_flux[side]) - np.median(rel_flux[in_core]))
        snr = float(depth / (ooe_sigma / np.sqrt(n_in))) if ooe_sigma > 0 else 0.0
        sec = int(np.median(sector_arr[in_core]))
        events.append({
            "cycle": int(k),
            "parity": int(k % 2),
            "tc": float(tc),
            "sector": sec,
            "n_in": n_in,
            "n_before": n_b,
            "n_after": n_a,
            "depth": depth,
            "snr": snr,
        })
    return events


def _search_secondary(
    time: np.ndarray,
    rel_flux: np.ndarray,
    period: float,
    t0: float,
    duration: float,
    ooe_sigma: float,
) -> dict:
    """Search phase [0.12, 0.88] for a secondary eclipse of similar duration."""
    phase = ((time - t0) / period) % 1.0
    best = {"phase": None, "depth": 0.0, "snr": 0.0, "n_in": 0}
    dur_phi = max(0.01, min(0.10, duration / period))
    grid = np.linspace(0.12, 0.88, 153)
    ooe = (phase > max(0.08, 1.2 * dur_phi)) & (phase < min(0.92, 1.0 - 1.2 * dur_phi))
    base_med = float(np.median(rel_flux[ooe])) if np.sum(ooe) > 20 else 0.0
    for phi in grid:
        in_sec = np.abs(phase - phi) <= 0.45 * dur_phi
        n_in = int(np.sum(in_sec))
        if n_in < 5:
            continue
        depth = float(base_med - np.median(rel_flux[in_sec]))
        snr = float(depth / (ooe_sigma / np.sqrt(n_in))) if ooe_sigma > 0 else 0.0
        if snr > best["snr"]:
            best = {"phase": float(phi), "depth": depth, "snr": snr, "n_in": n_in}
    return best


def _run_bls_search(time: np.ndarray, rel_flux: np.ndarray, sigma: float, cfg: BlsEbConfig) -> tuple[dict, np.ndarray, np.ndarray]:
    """Run BLS over single/adjacent baseline or per-sector + joint refinement for wide gaps."""
    span = float(time[-1] - time[0])
    max_p = min(cfg.max_period_d, 0.48 * span)
    if max_p <= cfg.min_period_d * 1.1:
        raise ValueError("Insufficient time baseline for BLS search")

    durations = np.array([d for d in cfg.durations_d if d < cfg.max_duty_cycle * cfg.min_period_d + 0.05], dtype=float)
    if durations.size == 0:
        durations = np.array([0.05, 0.10, 0.16], dtype=float)

    err = np.full_like(rel_flux, max(sigma, 1e-4))
    bls = BoxLeastSquares(time, rel_flux, err)

    # Check if there is a huge gap (>80 d) that would blow up autoperiod grid
    gaps = np.diff(time)
    if span <= 90.0:
        periods = bls.autoperiod(durations, minimum_period=cfg.min_period_d, maximum_period=max_p, frequency_factor=3.0)
        if periods.size > 60000:
            periods = np.geomspace(cfg.min_period_d, max_p, 45000)
        res = bls.power(periods, durations, objective="snr")
    else:
        # Coarse search on dense uniform frequency grid across segments, then refine top peaks
        # Split into contiguous blocks separated by >60 d
        splits = np.flatnonzero(gaps > 60.0) + 1
        blocks = np.split(np.arange(time.size), splits)
        cand_periods = []
        for blk in blocks:
            tb = time[blk]
            yb = rel_flux[blk]
            sp = float(tb[-1] - tb[0])
            if blk.size < 100 or sp < 2.2 * cfg.min_period_d:
                continue
            mp = min(cfg.max_period_d, 0.48 * sp)
            bls_b = BoxLeastSquares(tb, yb, np.full_like(yb, max(sigma, 1e-4)))
            pb = bls_b.autoperiod(durations, minimum_period=cfg.min_period_d, maximum_period=mp, frequency_factor=2.5)
            if pb.size > 35000:
                pb = np.geomspace(cfg.min_period_d, mp, 30000)
            rb = bls_b.power(pb, durations, objective="snr")
            # Take top 15 distinct local peaks per block
            order = np.argsort(rb.power)[::-1]
            picked = []
            for idx in order:
                p_i = float(rb.period[idx])
                if all(abs(p_i - q) / q > 0.015 for q in picked):
                    picked.append(p_i)
                    if len(picked) >= 15:
                        break
            cand_periods.extend(picked)
            cand_periods.extend([2.0 * p for p in picked if 2.0 * p <= cfg.max_period_d])
            cand_periods.extend([0.5 * p for p in picked if 0.5 * p >= cfg.min_period_d])

        # Also add a moderate global background grid for SDE estimation
        bg_periods = np.geomspace(cfg.min_period_d, max_p, 12000)
        fine_grids = [bg_periods]
        for p0 in cand_periods:
            # Fine frequency window +/- 1.5% around p0 with resolution ~ 0.1 * min_dur / span
            f0 = 1.0 / p0
            df = min(0.005 / span, 0.0005 * f0)
            f_lo = max(1.0 / max_p, f0 * 0.985)
            f_hi = min(1.0 / cfg.min_period_d, f0 * 1.015)
            n_pts = min(1500, max(100, int((f_hi - f_lo) / df)))
            fine_grids.append(1.0 / np.linspace(f_hi, f_lo, n_pts))
        periods = np.unique(np.concatenate(fine_grids))
        periods = periods[(periods >= cfg.min_period_d) & (periods <= max_p)]
        res = bls.power(periods, durations, objective="snr")

    power = np.asarray(res.power, dtype=float)
    per = np.asarray(res.period, dtype=float)
    dur = np.asarray(res.duration, dtype=float)
    t0_arr = np.asarray(res.transit_time, dtype=float)
    depth_arr = np.asarray(res.depth, dtype=float)

    # Filter physically valid duty cycle
    valid_p = np.isfinite(power) & (dur / per <= cfg.max_duty_cycle) & (depth_arr > 0)
    if not np.any(valid_p):
        raise ValueError("No valid BLS peaks within duty-cycle limit")

    # Compute SDE against robust local/global power baseline
    fin_pow = power[valid_p]
    p_med = float(np.median(fin_pow))
    p_mad = _robust_mad(fin_pow)
    if not np.isfinite(p_mad) or p_mad <= 0:
        p_mad = float(np.std(fin_pow)) or 1.0

    best_idx = int(np.flatnonzero(valid_p)[np.argmax(power[valid_p])])
    peak_power = float(power[best_idx])
    sde = float((peak_power - p_med) / p_mad)

    best = {
        "period_d": float(per[best_idx]),
        "t0_btjd": float(t0_arr[best_idx]),
        "duration_d": float(dur[best_idx]),
        "bls_depth": float(depth_arr[best_idx]),
        "bls_power_snr": peak_power,
        "sde": sde,
        "power_median": p_med,
        "power_mad": p_mad,
    }
    return best, per, power


def analyze_qlp_target(curves: Iterable[QlpSectorCurve], cfg: BlsEbConfig | None = None) -> dict:
    """Run full eb-bls-v1 BLS detection and vetting on one TIC's QLP sector curves."""
    cfg = cfg or BlsEbConfig()
    curves = sorted(list(curves), key=lambda c: c.sector)
    if not curves:
        return {"status": "failed", "reason": "no_curves", "detected": False}

    tic = curves[0].tic
    sectors = [c.sector for c in curves]

    t_list, y_list, sap_list, sys_list, sml_list, lag_list = [], [], [], [], [], []
    sx_list, sy_list, bkg_list, sec_list = [], [], [], []

    for c in curves:
        if c.time.size < 50:
            continue
        y_det = _detrend_sector_series(c.time, c.flux, cfg)
        y_sap = _detrend_sector_series(c.time, c.sap_flux, cfg)
        y_sys = _detrend_sector_series(c.time, c.sys_flux, cfg) if c.sys_flux is not None else np.full_like(y_det, np.nan)
        y_sml = _detrend_sector_series(c.time, c.sml_flux, cfg) if c.sml_flux is not None else np.full_like(y_det, np.nan)
        y_lag = _detrend_sector_series(c.time, c.lag_flux, cfg) if c.lag_flux is not None else np.full_like(y_det, np.nan)

        # Clip extreme positive spikes (flares/cosmic rays) only; never clip downward eclipses
        mad = _robust_mad(y_det)
        ok = np.isfinite(y_det)
        if np.isfinite(mad) and mad > 0:
            ok &= y_det <= cfg.pos_outlier_sigma * mad

        if np.sum(ok) < 40:
            continue
        t_list.append(c.time[ok])
        y_list.append(y_det[ok])
        sap_list.append(y_sap[ok])
        sys_list.append(y_sys[ok])
        sml_list.append(y_sml[ok])
        lag_list.append(y_lag[ok])
        sx_list.append(c.sap_x[ok] - np.nanmedian(c.sap_x[ok]) if c.sap_x is not None else np.full(np.sum(ok), np.nan))
        sy_list.append(c.sap_y[ok] - np.nanmedian(c.sap_y[ok]) if c.sap_y is not None else np.full(np.sum(ok), np.nan))
        bkg_norm = (
            (c.sap_bkg[ok] - np.nanmedian(c.sap_bkg[ok])) / max(_robust_mad(c.sap_bkg[ok]), 1e-6)
            if c.sap_bkg is not None else np.full(np.sum(ok), np.nan)
        )
        bkg_list.append(bkg_norm)
        sec_list.append(np.full(np.sum(ok), c.sector, dtype=int))

    if not t_list:
        return {"tic": tic, "sectors": sectors, "status": "failed", "reason": "insufficient_clean_points", "detected": False}

    time = np.concatenate(t_list)
    rel_flux = np.concatenate(y_list)
    rel_sap = np.concatenate(sap_list)
    rel_sys = np.concatenate(sys_list)
    rel_sml = np.concatenate(sml_list)
    rel_lag = np.concatenate(lag_list)
    dx = np.concatenate(sx_list)
    dy = np.concatenate(sy_list)
    bkg_z = np.concatenate(bkg_list)
    sec_arr = np.concatenate(sec_list)

    order = np.argsort(time)
    time, rel_flux, rel_sap, rel_sys = time[order], rel_flux[order], rel_sap[order], rel_sys[order]
    rel_sml, rel_lag, dx, dy, bkg_z, sec_arr = rel_sml[order], rel_lag[order], dx[order], dy[order], bkg_z[order], sec_arr[order]

    # Out-of-eclipse scatter estimate (exclude deep negative tail)
    init_mad = _robust_mad(rel_flux)
    ooe_mask = rel_flux > -3.0 * init_mad if init_mad > 0 else np.ones_like(rel_flux, dtype=bool)
    ooe_sigma = _robust_mad(rel_flux[ooe_mask])
    if not np.isfinite(ooe_sigma) or ooe_sigma <= 0:
        return {"tic": tic, "sectors": sectors, "status": "failed", "reason": "zero_scatter", "detected": False}

    try:
        best, _, _ = _run_bls_search(time, rel_flux, ooe_sigma, cfg)
    except Exception as exc:
        return {"tic": tic, "sectors": sectors, "status": "failed", "reason": f"bls_error:{exc}", "detected": False}

    period = best["period_d"]
    t0 = best["t0_btjd"]
    duration = best["duration_d"]

    # Measure eclipse depth & SNR cleanly from folded curve
    depth, depth_err, n_in = _measure_phase_depth(time, rel_flux, period, t0, duration)
    snr = float(depth / depth_err) if np.isfinite(depth) and np.isfinite(depth_err) and depth_err > 0 else 0.0
    duty_cycle = float(duration / period)

    # Downward asymmetry check on phase-folded bins of eclipse width (kills sinusoids without penalizing unbinned 200s noise)
    fold_phase = ((time - t0 + 0.5 * period) % period) - 0.5 * period
    n_bins = max(12, min(80, int(round(period / max(duration, 0.03)))))
    bin_edges = np.linspace(-0.5 * period, 0.5 * period, n_bins + 1)
    bin_meds = []
    for bi in range(n_bins):
        m = (fold_phase >= bin_edges[bi]) & (fold_phase < bin_edges[bi + 1])
        if np.sum(m) >= 5:
            bin_meds.append(float(np.median(rel_flux[m])))
    max_folded_pos = max(max(bin_meds) if bin_meds else 0.0, 0.0)
    asymmetry = float(depth / max(max_folded_pos, 0.5 * ooe_sigma, 1e-4)) if np.isfinite(depth) else 0.0
    depth_over_sigma = float(depth / ooe_sigma) if np.isfinite(depth) else 0.0

    # Individual event consistency & odd/even check
    events = _measure_individual_events(time, rel_flux, sec_arr, period, t0, duration, ooe_sigma)
    good_events = [
        e for e in events
        if e["snr"] >= cfg.min_event_snr and np.isfinite(depth) and e["depth"] >= cfg.min_event_depth_frac * depth
    ]
    event_depths = np.array([e["depth"] for e in events], dtype=float)
    event_mad_frac = float(_robust_mad(event_depths) / max(float(np.median(event_depths)), 1e-4)) if event_depths.size >= 3 else np.nan
    sectors_with_events = sorted({e["sector"] for e in good_events})

    # Odd vs even parity check for 2P alias disambiguation
    even_d = [e["depth"] for e in events if e["parity"] == 0]
    odd_d = [e["depth"] for e in events if e["parity"] == 1]
    odd_even_diff_frac = None
    period_alias_flag = "primary_P"
    adopted_period = period
    if len(even_d) >= 2 and len(odd_d) >= 2:
        med_e, med_o = float(np.median(even_d)), float(np.median(odd_d))
        max_eo = max(abs(med_e), abs(med_o), 1e-4)
        odd_even_diff_frac = float(abs(med_e - med_o) / max_eo)
        sig_eo = ooe_sigma / np.sqrt(max(1, min(len(even_d), len(odd_d)) * max(1, n_in // max(len(events), 1))))
        if odd_even_diff_frac >= 0.25 and abs(med_e - med_o) >= 3.5 * sig_eo:
            period_alias_flag = "odd_even_differ_prefer_2P"
            adopted_period = 2.0 * period

    # Secondary eclipse check at adopted_period
    secondary = _search_secondary(time, rel_flux, adopted_period, t0, duration, ooe_sigma)

    # Multi-product & multi-aperture blend vetting
    depth_sap, _, _ = _measure_phase_depth(time, rel_sap, period, t0, duration)
    depth_sys, _, _ = _measure_phase_depth(time, rel_sys, period, t0, duration)
    depth_sml, err_sml, _ = _measure_phase_depth(time, rel_sml, period, t0, duration)
    depth_lag, err_lag, _ = _measure_phase_depth(time, rel_lag, period, t0, duration)

    sap_ratio = float(depth_sap / depth) if np.isfinite(depth_sap) and np.isfinite(depth) and depth > 0 else np.nan
    aperture_ratio = (
        float(depth_lag / depth_sml)
        if np.isfinite(depth_lag) and np.isfinite(depth_sml) and depth_sml > 0.002
        else np.nan
    )
    aperture_blend_suspect = False
    if np.isfinite(depth_lag) and np.isfinite(depth_sml):
        ap_err = np.sqrt((err_sml if np.isfinite(err_sml) else 0.0) ** 2 + (err_lag if np.isfinite(err_lag) else 0.0) ** 2)
        if np.isfinite(aperture_ratio) and aperture_ratio > cfg.max_aperture_lag_over_sml and (depth_lag - depth_sml) > 3.0 * max(ap_err, 1e-4):
            aperture_blend_suspect = True

    # Background and centroid check during eclipse
    phase = ((time - t0 + 0.5 * period) % period) - 0.5 * period
    in_tr = np.abs(phase) <= 0.45 * duration
    out_tr = (np.abs(phase) >= 0.75 * duration) & (np.abs(phase) <= min(0.40 * period, 3.0 * duration))
    if np.sum(out_tr) < 10:
        out_tr = np.abs(phase) >= 0.75 * duration

    bkg_in = float(np.nanmedian(bkg_z[in_tr])) if np.any(np.isfinite(bkg_z[in_tr])) else np.nan
    bkg_out = float(np.nanmedian(bkg_z[out_tr])) if np.any(np.isfinite(bkg_z[out_tr])) else np.nan
    bkg_jump = float(abs(bkg_in - bkg_out)) if np.isfinite(bkg_in) and np.isfinite(bkg_out) else 0.0

    dx_shift = float(np.nanmedian(dx[in_tr]) - np.nanmedian(dx[out_tr])) if np.any(np.isfinite(dx[in_tr])) and np.any(np.isfinite(dx[out_tr])) else np.nan
    dy_shift = float(np.nanmedian(dy[in_tr]) - np.nanmedian(dy[out_tr])) if np.any(np.isfinite(dy[in_tr])) and np.any(np.isfinite(dy[out_tr])) else np.nan
    centroid_shift_px = float(np.hypot(dx_shift, dy_shift)) if np.isfinite(dx_shift) and np.isfinite(dy_shift) else np.nan

    # Evaluate hard vetting gates
    failed_gates = []
    if best["sde"] < cfg.min_sde:
        failed_gates.append("low_sde")
    if not np.isfinite(depth) or depth < cfg.min_depth:
        failed_gates.append("shallow_depth")
    if snr < cfg.min_snr:
        failed_gates.append("low_snr")
    if duty_cycle > cfg.max_duty_cycle:
        failed_gates.append("high_duty_cycle")
    if asymmetry < cfg.min_asymmetry:
        failed_gates.append("symmetric_or_sinusoidal")
    if depth_over_sigma < cfg.min_depth_over_sigma:
        failed_gates.append("low_depth_over_sigma")
    if len(good_events) < cfg.min_events:
        failed_gates.append("too_few_consistent_events")
    if cfg.require_multi_sector_if_available and len(set(sec_arr.tolist())) >= 2 and len(sectors_with_events) < 2:
        failed_gates.append("single_sector_only")
    if period_alias_flag == "primary_P" and np.isfinite(event_mad_frac) and event_mad_frac > cfg.max_event_mad_frac:
        failed_gates.append("inconsistent_event_depths")
    if not np.isfinite(sap_ratio) or sap_ratio < cfg.min_sap_depth_ratio:
        failed_gates.append("missing_in_sap")
    if aperture_blend_suspect:
        failed_gates.append("aperture_blend_suspect")
    if bkg_jump > cfg.max_bkg_jump_sigma:
        failed_gates.append("background_correlated")

    detected = len(failed_gates) == 0

    return {
        "tic": tic,
        "sectors": sorted(set(sec_arr.tolist())),
        "tmag": curves[0].tmag,
        "ra": curves[0].ra,
        "dec": curves[0].dec,
        "n_points": int(time.size),
        "baseline_d": float(time[-1] - time[0]),
        "ooe_sigma": float(ooe_sigma),
        "status": "completed",
        "detected": detected,
        "failed_gates": failed_gates,
        "bls": best,
        "adopted_period_d": float(adopted_period),
        "period_alias_flag": period_alias_flag,
        "t0_btjd": float(t0),
        "duration_d": float(duration),
        "duty_cycle": duty_cycle,
        "depth": float(depth) if np.isfinite(depth) else None,
        "depth_err": float(depth_err) if np.isfinite(depth_err) else None,
        "snr": snr,
        "asymmetry": asymmetry,
        "depth_over_sigma": depth_over_sigma,
        "n_measured_events": len(events),
        "n_good_events": len(good_events),
        "sectors_with_events": sectors_with_events,
        "event_mad_frac": float(event_mad_frac) if np.isfinite(event_mad_frac) else None,
        "odd_even_diff_frac": odd_even_diff_frac,
        "secondary": secondary,
        "products": {
            "depth_det": float(depth) if np.isfinite(depth) else None,
            "depth_sap": float(depth_sap) if np.isfinite(depth_sap) else None,
            "depth_sys": float(depth_sys) if np.isfinite(depth_sys) else None,
            "depth_sml": float(depth_sml) if np.isfinite(depth_sml) else None,
            "depth_lag": float(depth_lag) if np.isfinite(depth_lag) else None,
            "sap_ratio": float(sap_ratio) if np.isfinite(sap_ratio) else None,
            "aperture_lag_over_sml": float(aperture_ratio) if np.isfinite(aperture_ratio) else None,
            "aperture_blend_suspect": aperture_blend_suspect,
            "bkg_jump_sigma": bkg_jump,
            "centroid_shift_px": float(centroid_shift_px) if np.isfinite(centroid_shift_px) else None,
        },
        "events": events,
    }
