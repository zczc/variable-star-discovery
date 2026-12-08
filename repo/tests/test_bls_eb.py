"""Unit tests for the eb-bls-v1 detached eclipsing binary detector."""
import numpy as np
from vstar.bls_eb import BlsEbConfig, QlpSectorCurve, analyze_qlp_target


def _make_curve(tic, sector, t_start, period=None, depth=0.0, duration=0.12,
                sine_amp=0.0, sine_period=2.1, lag_scale=1.0, sml_scale=1.0,
                odd_depth=None, seed=42):
    rng = np.random.default_rng(seed + sector)
    # 25 days at 200-second cadence with a 1-day mid-sector downlink gap
    t1 = np.arange(t_start, t_start + 12.0, 200.0 / 86400.0)
    t2 = np.arange(t_start + 13.0, t_start + 25.0, 200.0 / 86400.0)
    t = np.concatenate([t1, t2])
    noise = rng.normal(0.0, 0.0025, size=t.size)
    # Smooth instrumental drift
    drift = 1.0 + 0.005 * np.sin(2 * np.pi * (t - t_start) / 9.0)
    signal = np.zeros_like(t)
    if sine_amp > 0:
        signal += sine_amp * np.sin(2 * np.pi * t / sine_period)
    if period is not None and depth > 0:
        t0 = 100.3
        k = np.round((t - t0) / period).astype(int)
        dt = np.abs(t - (t0 + k * period))
        in_e = dt <= 0.5 * duration
        d_arr = np.full_like(t, depth)
        if odd_depth is not None:
            d_arr[k % 2 == 1] = odd_depth
        # Trapezoidal/box dip
        signal[in_e] -= d_arr[in_e]

    flux = drift * (1.0 + signal + noise)
    sml = drift * (1.0 + signal * sml_scale + rng.normal(0.0, 0.0025, size=t.size))
    lag = drift * (1.0 + signal * lag_scale + rng.normal(0.0, 0.0025, size=t.size))
    return QlpSectorCurve(
        tic=tic,
        sector=sector,
        time=t,
        flux=flux,
        sap_flux=flux.copy(),
        sys_flux=flux.copy(),
        sml_flux=sml,
        lag_flux=lag,
        sap_x=rng.normal(100.0, 0.01, size=t.size),
        sap_y=rng.normal(200.0, 0.01, size=t.size),
        sap_bkg=rng.normal(50.0, 1.0, size=t.size),
        tmag=12.5,
        ra=100.0,
        dec=-55.0,
        cadence_s=200.0,
    )


def test_detects_clean_detached_eb():
    c1 = _make_curve(1001, 96, 4000.0, period=3.456, depth=0.045, duration=0.14)
    c2 = _make_curve(1001, 97, 4027.0, period=3.456, depth=0.045, duration=0.14)
    res = analyze_qlp_target([c1, c2])
    assert res["status"] == "completed"
    assert res["detected"] is True, res["failed_gates"]
    assert abs(res["adopted_period_d"] - 3.456) < 0.01
    assert res["depth"] > 0.035


def test_rejects_flat_noise():
    c1 = _make_curve(1002, 96, 4000.0, period=None, depth=0.0)
    c2 = _make_curve(1002, 97, 4027.0, period=None, depth=0.0)
    res = analyze_qlp_target([c1, c2])
    assert res["detected"] is False


def test_rejects_sinusoidal_rotator():
    c1 = _make_curve(1003, 96, 4000.0, sine_amp=0.025, sine_period=2.7)
    c2 = _make_curve(1003, 97, 4027.0, sine_amp=0.025, sine_period=2.7)
    res = analyze_qlp_target([c1, c2])
    assert res["detected"] is False
    assert any(g in res["failed_gates"] for g in ("symmetric_or_sinusoidal", "high_duty_cycle", "low_sde"))


def test_rejects_background_aperture_blend():
    # Eclipse is 3x deeper in the large aperture than small aperture -> off-target blend!
    c1 = _make_curve(1004, 96, 4000.0, period=2.8, depth=0.04, duration=0.12, sml_scale=0.5, lag_scale=2.2)
    c2 = _make_curve(1004, 97, 4027.0, period=2.8, depth=0.04, duration=0.12, sml_scale=0.5, lag_scale=2.2)
    res = analyze_qlp_target([c1, c2])
    assert res["detected"] is False
    assert "aperture_blend_suspect" in res["failed_gates"]


def test_odd_even_disambiguates_double_period():
    # True period = 6.0 d with primary=0.06 at even cycles and secondary=0.03 at odd cycles (half-period 3.0 d)
    c1 = _make_curve(1005, 96, 4000.0, period=3.0, depth=0.06, odd_depth=0.03, duration=0.12)
    c2 = _make_curve(1005, 97, 4027.0, period=3.0, depth=0.06, odd_depth=0.03, duration=0.12)
    res = analyze_qlp_target([c1, c2])
    assert res["detected"] is True, res["failed_gates"]
    assert abs(res["adopted_period_d"] - 6.0) < 0.02
