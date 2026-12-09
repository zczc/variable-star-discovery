# VSX New Star Form Draft — TIC 386780520 (Draft Only — Not Submitted)

> **Status**: Ready for user review and live VSX Check Name / Spot Check before any formal submission at https://vsx.aavso.org/.
> **Important transparency note**: This object appears in Heinze et al. (2018) ATLAS Table 4 (`J/AJ/156/241/table4`) as `ATO J208.8636-15.0712` with `Class = "dubious"`, `fp-period = ""` (not classified as a confirmed variable or eclipsing binary; raw Lomb-Scargle peak `ls-Pday = 1.094350 d`, half of the true orbital period). Per VSX practice, ATLAS `"dubious"` entries are not imported as known variables, and the ATLAS designation and prior entry are explicitly disclosed below in **Other Names** and **Remarks** for moderator review.

## Suggested VSX New Star Form Fields

- **Name**: *(Leave blank or use `TIC 386780520` / `2MASS J13552729-1504162` per VSX New Star naming conventions; do not invent an unregistered personal catalog prefix unless approved.)*
- **Constellation**: Vir *(Virgo; verify exact IAU boundary via live VSX form)*
- **Position (J2000.0, ICRS, Gaia DR3)**:
  - RA: `13 55 27.30` (`208.863737 deg`)
  - Dec: `-15 04 16.3` (`-15.071195 deg`)
- **Other Names**:
  - `TIC 386780520`
  - `2MASS J13552729-1504162`
  - `Gaia DR3 6301755722418994176`
  - `Gaia DR2 6301755718122867584`
  - `UCAC4 375-067308`
  - `ALLWISE J135527.29-150416.4`
  - `ATO J208.8636-15.0712` *(ATLAS Heinze et al. 2018, Class = "dubious")*
- **Variability Type**: `EA` *(detached circular eclipsing binary; flat-bottomed primary eclipse + shallow secondary eclipse at phase 0.50; minor ~3-4 mmag out-of-eclipse modulation consistent with spotted/ellipsoidal variation)*
- **Magnitude Range & Passband (VSX Sec. IV.c format, matching `Barlad V105` / `TIC 188835620`)**:
  - Max (catalog): `12.583` `V` (UCAC4 / APASS; also Gaia `G = 12.368`, TIC `Tmag = 11.868`)
  - Amplitude (in parentheses): `(0.047)` `TESS` (QLP SAP primary eclipse depth; `0.050 mag` in raw sky-subtracted center TESS pixel; secondary eclipse `0.0031 +/- 0.0002 mag` at phase `0.50`, noted in Remarks — do NOT add TESS amplitude directly to catalog `V` or `Tmag` to invent a calibrated Min!)
  - Combined VSX display: `12.58 V (0.047) TESS`
- **Epoch (Primary Minimum, HJD_UTC)**: `2460791.38871` (`+/- 0.00022 d`; converted via `astropy.time` from `BJD_TDB = 2460791.38955`, Δ = −72.64 s)
- **Period**: `2.188919` days (`+/- 0.000052 d`)
- **Eclipse Duration (`D`)**: `5.5%` of period (`T14 = 2.88 hr`, flat-bottom `T23 = 1.68 hr`)
- **Spectral Type / Stellar Parameters (TIC v8.2 / Gaia DR3)**: `Teff = 5828 K`, `R = 1.15 R_sun`, `d ~ 417-507 pc`, `BP-RP = 0.787` (solar-type G star primary; flat-bottomed ~4.5% eclipse with shallow 0.3% secondary indicates a small, cool low-mass stellar/M-dwarf companion)

## Suggested Remarks Text (English)

```
Detached circular eclipsing binary (EA) identified in TESS Sector 91 200-second QLP FFI photometry (first TESS sector observing this target; not covered in Sectors 1-82). Linear ephemeris fitted to 7 complete primary eclipses (cycles k=0, 1, 2, 7, 8, 9, 10; plus 1 partial eclipse at orbit re-entry) gives P = 2.188919 +/- 0.000052 d and Min I = BJD_TDB 2460791.38955 +/- 0.00022 d (RMS O-C = 38 s). Primary eclipses are flat-bottomed with depth 0.047 mag (QLP SAP; 0.050 mag in raw sky-subtracted central TESSCut pixel), total duration T14 = 2.88 hr (5.5% of period), and flat-bottom duration T23 = 1.68 hr. Even and odd primary depths agree within 0.6 ppt. A secondary eclipse is detected at phase 0.50 with depth 0.0031 +/- 0.0002 mag (SNR = 12.9), confirming the circular 2.188919 d orbital period.

Source attribution: TESSCut Sector 91 out-of-eclipse minus in-eclipse difference image peaks directly on TIC 386780520 (SNR = 184.0, centroid offset 0.18 px / 3.7"). Raw sky-subtracted pixel aperture depth decreases monotonically outward from the central target pixel (44.65 ppt in 1x1 center pixel, 44.30 ppt in 2x2, 44.02 ppt in 3x3, 42.67 ppt in 5x5, 38.24 ppt in outer ring). Gaia DR3 lists no neighbor brighter than G = 16.66 within 63" (nearest G = 16.66 at 40.4", contributing <1.9% flux, insufficient to cause a 4.5% eclipse) and none brighter than G = 14.5 within 125". Note that Gaia DR3 RUWE = 7.23 (and DR2 source_id 6301755718122867584 updated to DR3 6301755722418994176), which may indicate an unresolved sub-arcsecond physical companion (possible hierarchical triple), not a resolved field blend.

Prior catalog check: Absent from VSX (VizieR mirror, 126"), GCVS, SIMBAD, ExoFOP-TESS (no TOI/CTOI), Kostov et al. (2025) Table 2/3/4, Prsa et al. (2022), Fetherolf et al. (2023), Green et al. (2023), IJspeert et al. (2024), Boyle et al. (2026) TARS, Colman et al. (2024), Gaia DR3 Variability/NSS, ASAS-SN (V & g), ZTF (no DR24 points), CRTS, SuperWASP, KELT, K2, WDS, and SB9. Listed in Heinze et al. (2018, AJ 156, 241, Table 4) as ATO J208.8636-15.0712 with Class = "dubious" (no fitted period; raw Lomb-Scargle ls-Pday = 1.094350 d, equal to half the true orbital period).
```

## Pre-Submission User Checklist (Mandatory Before Clicking Submit)

1. Log in to https://vsx.aavso.org/ and run **live Check Name** (`TIC 386780520`, `2MASS J13552729-1504162`, `ATO J208.8636-15.0712`) and **live Spot Check** (`208.863737 -15.071195`, radius 2') to confirm zero recent additions since the VizieR mirror snapshot.
2. Upload `vsx-submission-figure.png` (contains full S91 light curve, phase-folded curve, primary/secondary eclipse zoom, and S91 TESSCut difference-image finder chart with N/E compass and scale bar).
3. Save as **Draft only** first, verify constellation and discoverer-credit field per moderator preference regarding ATLAS `"dubious"`, then submit if satisfied.
