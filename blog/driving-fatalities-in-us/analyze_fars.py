#!/usr/bin/env python3
"""Reproducible 2026 re-analysis of NHTSA FARS (2015-2019) traffic fatalities.

Fixes five issues from the original 2021 post:
  1. Uses composite (STATE, CITY) GSA codes instead of CITY alone
     (fixing Boston/Las Vegas code collision: CITY=120).
  2. Uses consistent US Census Bureau Vintage 2019 city-proper populations
     (SUMLEV=162) instead of mixing metro areas with city-proper counts.
  3. Uses actual HOSP_HR/HOSP_MN fields (with midnight wraparound) instead of
     copying ARR_HOUR/ARR_MIN, and audits reporting completeness per city.
  4. Never drops crashes missing unrelated EMS/hospital fields before
     non-response-time analyses.
  5. Replaces zero-intercept NLS on positive shares and grouped Gaussian GLMs
     with Poisson GLMs (with log-population offset) and periodic Poisson
     harmonic regression with circular bootstrap confidence intervals.

Run via:
  uv run --with numpy --with scipy --with pandas --with matplotlib \
         --with statsmodels python analyze_fars.py
"""

from __future__ import annotations

import io
import math
import os
import urllib.request
import zipfile
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
import pandas as pd
import statsmodels.api as sm
import statsmodels.formula.api as smf

SCRIPT_DIR = Path(__file__).resolve().parent
FIG_DIR = SCRIPT_DIR / "figures"
CACHE_DIR = Path("/tmp/fars_cache")

YEARS = list(range(2015, 2020))

# Composite (STATE FIPS, GSA CITY code) keys -> city name
CITY_KEYS = {
    ("26", "1260"): "Detroit",
    ("36", "4170"): "NYC",
    ("17", "1670"): "Chicago",
    ("25", "120"): "Boston",
    ("48", "330"): "Austin",
}
CITY_ORDER = ["Detroit", "Austin", "Chicago", "Boston", "NYC"]
CITY_ONLY_MAP = {
    "1260": "Detroit",
    "4170": "NYC",
    "1670": "Chicago",
    "120": "Boston",
    "330": "Austin",
}

# Official US Census Bureau Vintage 2019 Incorporated Place (SUMLEV=162)
CITY_PROPER_POP = {
    "Detroit": {2015: 679410, 2016: 677143, 2017: 674631, 2018: 672977, 2019: 670031},
    "NYC": {2015: 8463049, 2016: 8469153, 2017: 8437478, 2018: 8390081, 2019: 8336817},
    "Chicago": {2015: 2724344, 2016: 2716723, 2017: 2711069, 2018: 2701423, 2019: 2693976},
    "Boston": {2015: 670491, 2016: 679848, 2017: 687788, 2018: 691147, 2019: 692600},
    "Austin": {2015: 921114, 2016: 939447, 2017: 951553, 2018: 962469, 2019: 978908},
}

# Original 2021 hardcoded populations (mixed metro + city-proper) for Before comparison
ORIG_POP_2021 = {
    "Detroit": {2015: 3648000, 2016: 3632000, 2017: 3616000, 2018: 3600000, 2019: 3571000},
    "NYC": {2015: 18648000, 2016: 18705000, 2017: 18762000, 2018: 18819000, 2019: 18805000},
    "Chicago": {2015: 9552550, 2016: 9533660, 2017: 9514110, 2018: 9484160, 2019: 9458540},
    "Boston": CITY_PROPER_POP["Boston"],
    "Austin": CITY_PROPER_POP["Austin"],
}

# Editorial Ruby & Gold / Viridian palette on warm crisp paper
CITY_COLORS = {
    "Detroit": "#C4192F",
    "Austin": "#D47A00",
    "Chicago": "#116344",
    "Boston": "#2F6690",
    "NYC": "#6B7280",
}
DRUNK_COLOR = "#0E3D2E"
SOBER_COLOR = "#C4192F"
INK = "#10231B"
MUTED = "#4B5D55"
GRID = "#E5E9E6"
COLL_ORDER = [
    "Single-Vehicle & Ped/Cyclist",
    "Angle",
    "Front-to-Rear",
    "Head-On",
    "Sideswipe",
    "Rear",
]
COLL_MODEL_TYPES = COLL_ORDER[:5]  # Exclude Rear (0 deaths in 3 cities)
COLL_COLORS = {
    "Single-Vehicle & Ped/Cyclist": "#C4192F",
    "Angle": "#D47A00",
    "Front-to-Rear": "#116344",
    "Head-On": "#2F6690",
    "Sideswipe": "#6B7280",
    "Rear": "#9CA3AF",
}

HOURS = np.arange(24, dtype=float)
OMEGA = 2.0 * math.pi / 24.0
X_HARM = np.column_stack([np.ones(24), np.cos(OMEGA * HOURS), np.sin(OMEGA * HOURS)])


def setup_style() -> None:
    plt.rcParams.update({
        "figure.facecolor": "#FFFFFF",
        "axes.facecolor": "#FFFFFF",
        "axes.edgecolor": "#C7D0CB",
        "axes.linewidth": 0.9,
        "axes.labelcolor": INK,
        "axes.titlesize": 12.5,
        "axes.titleweight": "bold",
        "axes.titlecolor": INK,
        "axes.titlepad": 10,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "xtick.labelsize": 9,
        "ytick.labelsize": 9,
        "text.color": INK,
        "font.family": "DejaVu Sans",
        "grid.color": GRID,
        "grid.linewidth": 0.8,
        "grid.linestyle": "--",
        "axes.grid": True,
        "axes.axisbelow": True,
        "legend.frameon": True,
        "legend.facecolor": "#FFFFFF",
        "legend.edgecolor": "#DDE3DF",
        "legend.fontsize": 8.5,
        "savefig.dpi": 180,
        "savefig.bbox": "tight",
        "savefig.pad_inches": 0.18,
    })


def style_axes(ax: plt.Axes, grid_axis: str = "y") -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(False)
    if grid_axis in ("x", "y", "both"):
        ax.grid(axis=grid_axis, color=GRID, linestyle="--", linewidth=0.8)


def fetch_fars_year(year: int) -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = CACHE_DIR / f"FARS{year}NationalCSV.zip"
    if not zip_path.exists():
        url = f"https://static.nhtsa.gov/nhtsa/downloads/FARS/{year}/National/FARS{year}NationalCSV.zip"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        print(f"Downloading {url} -> {zip_path}")
        zip_path.write_bytes(urllib.request.urlopen(req, timeout=60).read())
    with zipfile.ZipFile(zip_path) as zf:
        acc_name = [n for n in zf.namelist() if n.lower().endswith("accident.csv")][0]
        with zf.open(acc_name) as f:
            use_cols = [
                "STATE", "CITY", "YEAR", "MONTH", "DAY",
                "HOUR", "MINUTE", "ARR_HOUR", "ARR_MIN",
                "HOSP_HR", "HOSP_MN", "FATALS", "DRUNK_DR", "MAN_COLL",
            ]
            df = pd.read_csv(
                io.TextIOWrapper(f, encoding="latin1"),
                usecols=lambda c: c.upper() in use_cols,
                low_memory=False,
            )
    df.columns = [c.upper() for c in df.columns]
    df["YEAR"] = year
    return df


def map_man_coll(v: int) -> str:
    if v == 0:
        return "Single-Vehicle & Ped/Cyclist"
    if v == 1:
        return "Front-to-Rear"
    if v == 2:
        return "Head-On"
    if v in (3, 4, 5, 6):
        return "Angle"
    if v in (7, 8):
        return "Sideswipe"
    if v in (9, 10):
        return "Rear"
    return "Unknown"


def elapsed_minutes(h0, m0, h1, m1, cap: int) -> float:
    if pd.isna(h0) or pd.isna(m0) or pd.isna(h1) or pd.isna(m1):
        return np.nan
    h0, m0, h1, m1 = int(h0), int(m0), int(h1), int(m1)
    if not (0 <= h0 <= 23 and 0 <= m0 <= 59 and 0 <= h1 <= 23 and 0 <= m1 <= 59):
        return np.nan
    delta = (h1 * 60 + m1 - (h0 * 60 + m0)) % 1440
    return float(delta) if delta <= cap else np.nan


def load_datasets() -> tuple[pd.DataFrame, pd.DataFrame]:
    frames = [fetch_fars_year(y) for y in YEARS]
    raw = pd.concat(frames, ignore_index=True)

    raw["STATE_KEY"] = raw["STATE"].astype(int).astype(str)
    raw["CITY_KEY"] = raw["CITY"].astype(int).astype(str)

    # 2021 buggy baseline: CITY code alone, mixed metro + city-proper denominators
    buggy = raw[raw["CITY_KEY"].isin(CITY_ONLY_MAP)].copy()
    buggy["city"] = buggy["CITY_KEY"].map(CITY_ONLY_MAP)
    buggy["pop"] = [ORIG_POP_2021[c][y] for c, y in zip(buggy["city"], buggy["YEAR"])]

    # 2026 corrected dataset: composite (STATE, CITY) + Census city-proper populations
    keys = list(zip(raw["STATE_KEY"], raw["CITY_KEY"]))
    raw["city"] = [CITY_KEYS.get(k) for k in keys]
    clean = raw[raw["city"].notna()].copy()
    clean["pop"] = [CITY_PROPER_POP[c][y] for c, y in zip(clean["city"], clean["YEAR"])]
    clean["coll_type"] = clean["MAN_COLL"].astype(int).map(map_man_coll)
    clean["drunk"] = clean["DRUNK_DR"].astype(int) > 0
    clean["hour_valid"] = clean["HOUR"].where((clean["HOUR"] >= 0) & (clean["HOUR"] <= 23))
    clean["night"] = clean["hour_valid"].apply(
        lambda h: np.nan if pd.isna(h) else (h >= 17 or h <= 5)
    )
    clean["ems_min"] = [
        elapsed_minutes(h0, m0, h1, m1, cap=180)
        for h0, m0, h1, m1 in zip(clean["HOUR"], clean["MINUTE"], clean["ARR_HOUR"], clean["ARR_MIN"])
    ]
    clean["hosp_min"] = [
        elapsed_minutes(h0, m0, h1, m1, cap=240)
        for h0, m0, h1, m1 in zip(clean["HOUR"], clean["MINUTE"], clean["HOSP_HR"], clean["HOSP_MN"])
    ]
    return buggy, clean


def fit_periodic_poisson_irls(y: np.ndarray, X: np.ndarray = X_HARM, max_iter: int = 25) -> np.ndarray:
    """Fast Newton/IRLS solver for Poisson log-link GLM on 24 hourly counts."""
    y = np.asarray(y, dtype=float)
    beta = np.array([math.log(max(y.mean(), 1e-6)), 0.0, 0.0], dtype=float)
    for _ in range(max_iter):
        eta = np.clip(X @ beta, -20.0, 20.0)
        mu = np.exp(eta)
        W = np.maximum(mu, 1e-9)
        XtWX = (X.T * W) @ X
        grad = X.T @ (y - mu)
        try:
            step = np.linalg.solve(XtWX, grad)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(XtWX + 1e-8 * np.eye(X.shape[1]), grad, rcond=None)[0]
        beta_new = beta + step
        if np.max(np.abs(step)) < 1e-11:
            beta = beta_new
            break
        beta = beta_new
    return beta


def beta_to_amp_peak(beta: np.ndarray) -> tuple[float, float]:
    amp = float(math.hypot(beta[1], beta[2]))
    phase_rad = math.atan2(beta[2], beta[1]) % (2.0 * math.pi)
    peak_hr = phase_rad * 24.0 / (2.0 * math.pi)
    return amp, peak_hr


def unwrap_to_axis(h: np.ndarray | float, start: float = 10.0) -> np.ndarray | float:
    """Map hour on [0, 24) to continuous [start, start + 24)."""
    return ((np.asarray(h) - start) % 24.0) + start


def circular_ci(phi_boot: np.ndarray, phi_hat: float, alpha: float = 0.05) -> tuple[float, float]:
    delta = ((phi_boot - phi_hat + 12.0) % 24.0) - 12.0
    lo, hi = np.percentile(delta, [100 * alpha / 2, 100 * (1 - alpha / 2)])
    return phi_hat + float(lo), phi_hat + float(hi)


def fmt_clock(hour: float) -> str:
    h = hour % 24.0
    hh = int(math.floor(h))
    mm = int(round((h - hh) * 60))
    if mm == 60:
        hh = (hh + 1) % 24
        mm = 0
    suffix = "AM" if hh < 12 else "PM"
    h12 = hh % 12 or 12
    return f"{h12}:{mm:02d} {suffix}"


def main() -> None:
    setup_style()
    FIG_DIR.mkdir(parents=True, exist_ok=True)
    for old_png in FIG_DIR.glob("*.png"):
        old_png.unlink()

    buggy, clean = load_datasets()
    print("\n=== DATASET SUMMARY (2015-2019) ===")
    print(f"Total clean fatal crashes: {len(clean):,} | total fatalities: {int(clean['FATALS'].sum()):,}")
    print(f"Valid HOUR rows: {int(clean['hour_valid'].notna().sum()):,} ({100*clean['hour_valid'].notna().mean():.1f}%)")

    # 1. Annual fatality rates (Before vs After)
    b_rates = (
        buggy.groupby(["city", "YEAR"], as_index=False)["FATALS"].sum()
        .assign(pop=lambda d: [ORIG_POP_2021[c][y] for c, y in zip(d["city"], d["YEAR"])])
        .assign(rate=lambda d: 1e6 * d["FATALS"] / d["pop"])
    )
    c_rates = (
        clean.groupby(["city", "YEAR"], as_index=False)["FATALS"].sum()
        .assign(pop=lambda d: [CITY_PROPER_POP[c][y] for c, y in zip(d["city"], d["YEAR"])])
        .assign(rate=lambda d: 1e6 * d["FATALS"] / d["pop"])
    )

    print("\n=== FIGURE 1: BEFORE (2021 BUGGY) VS AFTER (2026 CORRECTED) ===")
    b_means, c_means = {}, {}
    for city in CITY_ORDER:
        br = b_rates[b_rates["city"] == city].sort_values("YEAR")
        cr = c_rates[c_rates["city"] == city].sort_values("YEAR")
        b_means[city] = br["rate"].mean()
        c_means[city] = cr["rate"].mean()
        print(
            f"  {city:<8} 2021_avg={b_means[city]:5.1f}/M  ->  2026_avg={c_means[city]:5.1f}/M "
            f"| counts={cr['FATALS'].tolist()} | rates={[round(x, 1) for x in cr['rate'].tolist()]}"
        )

    # Extra check: Las Vegas contamination in Boston 2015-2019
    lv_check = buggy[(buggy["city"] == "Boston") & (buggy["STATE_KEY"] == "32")]["FATALS"].sum()
    ma_check = buggy[(buggy["city"] == "Boston") & (buggy["STATE_KEY"] == "25")]["FATALS"].sum()
    print(f"  Boston CITY=120 breakdown (2015-2019): MA={int(ma_check)}, NV(Las Vegas)={int(lv_check)}")

    # Figure 1: Before vs After
    fig, axes = plt.subplots(1, 2, figsize=(11.2, 4.7), sharey=True)
    ymax = max(b_rates["rate"].max(), c_rates["rate"].max()) * 1.12
    for ax, df_plot, title, means in [
        (axes[0], b_rates, "2021 Original (CITY only + mixed metro/city pop)", b_means),
        (axes[1], c_rates, "2026 Corrected (STATE+CITY + city-proper pop)", c_means),
    ]:
        style_axes(ax, "y")
        for city in CITY_ORDER:
            sub = df_plot[df_plot["city"] == city].sort_values("YEAR")
            ax.plot(
                sub["YEAR"], sub["rate"],
                color=CITY_COLORS[city], marker="o", markersize=5.5, linewidth=2.3,
                label=city,
            )
            last_y = sub["rate"].iloc[-1]
            # Slight vertical nudges solely where lines finish very close
            dy = 0.0
            if ax is axes[0]:
                if city == "Chicago":
                    dy = 4.5
                elif city == "NYC":
                    dy = -5.5
            else:
                if city == "Boston":
                    dy = 4.0
                elif city == "NYC":
                    dy = -5.0
            ax.text(
                2019.12, last_y + dy, f"{city} ({means[city]:.1f})",
                va="center", ha="left", fontsize=8.3, fontweight="bold",
                color=CITY_COLORS[city],
            )
        ax.set_title(title, fontsize=10.8, fontweight="bold")
        ax.set_xticks(YEARS)
        ax.set_xlim(2014.85, 2020.95)
        ax.set_ylim(0, ymax)
        ax.set_xlabel("Year")
    axes[0].set_ylabel("Traffic Fatalities per Million Residents")
    fig.suptitle(
        "Figure 1: How Fixing the Denominator & City Code Reverses the Ranking",
        fontsize=13, fontweight="bold", y=1.02,
    )
    fig.text(
        0.5, -0.02,
        "Source: NHTSA FARS (2015–2019) & US Census Bureau Vintage 2019 Incorporated Place estimates. Right labels show 5-year annual average.",
        ha="center", fontsize=8, color=MUTED,
    )
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig1_before_after_rates.png")
    plt.close(fig)

    # 2. Collision types + Poisson GLM with log(pop) offset
    all_grid = pd.MultiIndex.from_product(
        [CITY_ORDER, YEARS, COLL_ORDER], names=["city", "YEAR", "coll_type"]
    ).to_frame(index=False)
    coll_agg = (
        clean[clean["coll_type"].isin(COLL_ORDER)]
        .groupby(["city", "YEAR", "coll_type"], as_index=False)["FATALS"].sum()
    )
    coll_df = all_grid.merge(coll_agg, on=["city", "YEAR", "coll_type"], how="left")
    coll_df["FATALS"] = coll_df["FATALS"].fillna(0).astype(int)
    coll_df["pop"] = [CITY_PROPER_POP[c][y] for c, y in zip(coll_df["city"], coll_df["YEAR"])]
    coll_df["rate"] = 1e6 * coll_df["FATALS"] / coll_df["pop"]

    print("\n=== COLLISION TYPE 5-YR AVG FATALITIES PER MILLION ===")
    for city in CITY_ORDER:
        tot_pop = sum(CITY_PROPER_POP[city].values())
        vals = {}
        for ct in COLL_ORDER:
            s = coll_df[(coll_df["city"] == city) & (coll_df["coll_type"] == ct)]["FATALS"].sum()
            vals[ct] = round(1e6 * s / tot_pop, 1)
        print(f"  {city:<8} {vals}")

    # Figure 2: Collision types over time by city
    fig, axes = plt.subplots(1, 5, figsize=(13.5, 4.1), sharey=True)
    for ax, city in zip(axes, CITY_ORDER):
        style_axes(ax, "y")
        sub_c = coll_df[coll_df["city"] == city]
        for ct in COLL_ORDER:
            s = sub_c[sub_c["coll_type"] == ct].sort_values("YEAR")
            ax.plot(
                s["YEAR"], s["rate"],
                color=COLL_COLORS[ct], marker="o", markersize=3.8, linewidth=1.8,
                label=ct,
            )
        ax.set_title(city, fontsize=10.5, fontweight="bold")
        ax.set_xticks([2015, 2017, 2019])
        ax.set_xticklabels(["'15", "'17", "'19"])
        ax.set_ylim(0, coll_df["rate"].max() * 1.1)
    axes[0].set_ylabel("Fatalities per Million Residents")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=6, bbox_to_anchor=(0.5, -0.06), frameon=False, fontsize=8.3)
    fig.suptitle("Figure 2: Annual Fatalities per Million by Collision Type (2015–2019)", fontsize=13, fontweight="bold", y=1.02)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig2_collision_types.png")
    plt.close(fig)

    # Poisson GLM per collision type (reference = NYC, offset = log(pop))
    print("\n=== FIGURE 3: POISSON GLM IRR vs NYC (OFFSET = log(pop)) ===")
    irr_rows = []
    for ct in COLL_MODEL_TYPES:
        sub = coll_df[coll_df["coll_type"] == ct].copy()
        sub["year_c"] = sub["YEAR"] - 2017
        model = smf.glm(
            formula='FATALS ~ C(city, Treatment(reference="NYC")) + year_c',
            data=sub,
            family=sm.families.Poisson(),
            offset=np.log(sub["pop"]),
        ).fit()
        disp = model.pearson_chi2 / model.df_resid
        print(f"  [{ct}] total={int(sub['FATALS'].sum())} | Pearson chi2/df = {disp:.2f}")
        ci = model.conf_int()
        for city in ["Detroit", "Austin", "Chicago", "Boston"]:
            term = f'C(city, Treatment(reference="NYC"))[T.{city}]'
            b = model.params[term]
            lo, hi = ci.loc[term]
            irr_rows.append({
                "coll_type": ct, "city": city,
                "irr": math.exp(b), "ci_lo": math.exp(lo), "ci_hi": math.exp(hi),
                "p": model.pvalues[term], "disp": disp,
            })
            print(f"    {city:<8} IRR={math.exp(b):5.2f}  95%CI=[{math.exp(lo):5.2f}, {math.exp(hi):5.2f}]  p={model.pvalues[term]:.2e}")
    irr_df = pd.DataFrame(irr_rows)

    # Figure 3: Forest plot of Poisson IRRs (log scale)
    fig, axes = plt.subplots(1, 4, figsize=(12.6, 4.4), sharey=True, sharex=True)
    y_pos = np.arange(len(COLL_MODEL_TYPES))[::-1]
    for ax, city in zip(axes, ["Detroit", "Austin", "Chicago", "Boston"]):
        style_axes(ax, "x")
        ax.axvline(1.0, color=INK, linestyle="--", linewidth=1.1, alpha=0.7)
        sub = irr_df[irr_df["city"] == city].set_index("coll_type").loc[COLL_MODEL_TYPES]
        for yi, (ct, row) in zip(y_pos, sub.iterrows()):
            ax.plot([row["ci_lo"], row["ci_hi"]], [yi, yi], color=CITY_COLORS[city], linewidth=2.2)
            ax.scatter([row["irr"]], [yi], color=CITY_COLORS[city], s=48, zorder=4)
            ax.text(
                row["ci_hi"] * 1.12, yi, f"{row['irr']:.1f}×",
                va="center", ha="left", fontsize=7.8, color=INK,
            )
        ax.set_xscale("log")
        ax.set_xticks([0.25, 1, 5, 25])
        ax.xaxis.set_minor_locator(mticker.NullLocator())
        ax.get_xaxis().set_major_formatter(mticker.FuncFormatter(lambda v, _: f"{v:g}×"))
        ax.tick_params(axis="x", labelsize=8.2)
        ax.set_xlim(0.14, 95)
        ax.set_title(f"{city} vs. NYC", fontsize=10.5, fontweight="bold", color=CITY_COLORS[city])
        ax.set_yticks(y_pos)
        ax.set_yticklabels(COLL_MODEL_TYPES, fontsize=8.8)
    fig.suptitle(
        "Figure 3: Collision-Type Incidence Rate Ratios vs. NYC (Poisson GLM, 95% CI)",
        fontsize=12.8, fontweight="bold", y=1.02,
    )
    fig.text(
        0.5, -0.02,
        "Model: FATALS ~ city + year_c + offset(log(population)), fit separately per collision type. 'Rear' excluded (0 deaths in Detroit, Chicago, and NYC).",
        ha="center", fontsize=8, color=MUTED,
    )
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig3_poisson_irr.png")
    plt.close(fig)

    # 3. Response times & missingness audit
    print("\n=== FIGURE 4: EMS & HOSPITAL ARRIVAL COMPLETENESS & MEDIAN MINUTES ===")
    comp_rows = []
    for city in CITY_ORDER:
        sub = clean[clean["city"] == city]
        n_tot = len(sub)
        n_ems = int(sub["ems_min"].notna().sum())
        n_hosp = int(sub["hosp_min"].notna().sum())
        ems_med = sub["ems_min"].median() if n_ems else np.nan
        ems_iqr = tuple(sub["ems_min"].quantile([0.25, 0.75])) if n_ems else (np.nan, np.nan)
        hosp_med = sub["hosp_min"].median() if n_hosp else np.nan
        hosp_iqr = tuple(sub["hosp_min"].quantile([0.25, 0.75])) if n_hosp else (np.nan, np.nan)
        comp_rows.append({
            "city": city, "n_tot": n_tot,
            "n_ems": n_ems, "pct_ems": 100 * n_ems / n_tot, "ems_med": ems_med,
            "n_hosp": n_hosp, "pct_hosp": 100 * n_hosp / n_tot, "hosp_med": hosp_med,
        })
        print(
            f"  {city:<8} crashes={n_tot:<4} | EMS: {n_ems:<3} ({100*n_ems/n_tot:4.1f}%) med={ems_med:.1f}m IQR=[{ems_iqr[0]:.0f},{ems_iqr[1]:.0f}]"
            f" | HOSP: {n_hosp:<3} ({100*n_hosp/n_tot:4.1f}%) med={hosp_med if not pd.isna(hosp_med) else -1:.1f}m"
        )
    comp_df = pd.DataFrame(comp_rows)

    fig, axes = plt.subplots(1, 2, figsize=(11.6, 4.5), gridspec_kw={"width_ratios": [1.0, 1.25]})
    # Left panel: reporting completeness
    ax = axes[0]
    style_axes(ax, "x")
    yc = np.arange(len(CITY_ORDER))[::-1]
    h_bar = 0.35
    ax.barh(yc + h_bar / 2, comp_df["pct_ems"], height=h_bar, color="#2F6690", label="EMS scene arrival (ARR_HOUR)")
    ax.barh(yc - h_bar / 2, comp_df["pct_hosp"], height=h_bar, color="#D47A00", label="Hospital arrival (HOSP_HR)")
    for yi, r in zip(yc, comp_df.itertuples()):
        ax.text(r.pct_ems + 1.5, yi + h_bar / 2, f"{r.pct_ems:.1f}%", va="center", fontsize=8, color=INK)
        ax.text(r.pct_hosp + 1.5, yi - h_bar / 2, f"{r.pct_hosp:.1f}%", va="center", fontsize=8, color=INK)
    ax.set_yticks(yc)
    ax.set_yticklabels([f"{r.city} (n={r.n_tot})" for r in comp_df.itertuples()], fontsize=9)
    ax.set_xlim(0, 94)
    ax.set_xlabel("% of Fatal Crashes with Valid Timestamp")
    ax.set_title("Timestamp Reporting Completeness", fontsize=10.8, fontweight="bold")
    ax.legend(loc="lower right", fontsize=8)

    # Right panel: distributions for cities with >= 10% hospital OR >= 15% EMS (Austin, Boston, NYC)
    ax = axes[1]
    style_axes(ax, "x")
    rt_cities = ["Austin", "Boston", "NYC"]
    y_rt = np.arange(len(rt_cities))[::-1]
    ems_data = [clean[(clean["city"] == c) & clean["ems_min"].notna()]["ems_min"].values for c in rt_cities]
    hosp_data = [clean[(clean["city"] == c) & clean["hosp_min"].notna()]["hosp_min"].values for c in rt_cities]
    bp1 = ax.boxplot(
        ems_data, positions=y_rt + 0.18, orientation="horizontal", widths=0.28, showfliers=False,
        patch_artist=True, boxprops=dict(facecolor="#2F6690", alpha=0.82, edgecolor=INK),
        medianprops=dict(color="#FFFFFF", linewidth=1.8),
        whiskerprops=dict(color=INK), capprops=dict(color=INK),
    )
    bp2 = ax.boxplot(
        hosp_data, positions=y_rt - 0.18, orientation="horizontal", widths=0.28, showfliers=False,
        patch_artist=True, boxprops=dict(facecolor="#D47A00", alpha=0.82, edgecolor=INK),
        medianprops=dict(color="#FFFFFF", linewidth=1.8),
        whiskerprops=dict(color=INK), capprops=dict(color=INK),
    )
    for i, (yi, c, ed, hd) in enumerate(zip(y_rt, rt_cities, ems_data, hosp_data)):
        ems_cap_hi = float(bp1["caps"][2 * i + 1].get_xdata()[0])
        hosp_cap_hi = float(bp2["caps"][2 * i + 1].get_xdata()[0])
        ax.text(ems_cap_hi + 1.6, yi + 0.18, f"med {np.median(ed):.0f}m (n={len(ed)})", va="center", fontsize=7.6, color="#2F6690", fontweight="bold")
        ax.text(hosp_cap_hi + 1.6, yi - 0.18, f"med {np.median(hd):.0f}m (n={len(hd)})", va="center", fontsize=7.6, color="#9C5E00", fontweight="bold")
    ax.set_yticks(y_rt)
    ax.set_yticklabels(rt_cities, fontsize=9.5, fontweight="bold")
    ax.set_xlim(0, 84)
    ax.set_xlabel("Minutes from Crash (outliers hidden, midnight-safe)")
    ax.set_title("Elapsed Time Distributions (Adequate-Coverage Cities)", fontsize=10.8, fontweight="bold")
    fig.suptitle(
        "Figure 4: Response Times Are Too Incomplete in Detroit & Chicago to Rule Out Differences",
        fontsize=12.6, fontweight="bold", y=1.02,
    )
    fig.text(
        0.5, -0.02,
        "Detroit has 21 valid EMS times (4.0%) and 0 hospital times (0.0%); Chicago has 77 EMS (12.4%) and 2 hospital (0.3%). Full-table na.omit() is never used.",
        ha="center", fontsize=8, color=MUTED,
    )
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig4_response_times_missingness.png")
    plt.close(fig)

    # 4. Day/Night vs Drunk/Sober (no full-table dropna; only valid HOUR)
    valid_hr = clean[clean["hour_valid"].notna()].copy()
    valid_hr["drunk_lbl"] = np.where(valid_hr["drunk"], "Drunk", "Sober")
    valid_hr["night_lbl"] = np.where(valid_hr["night"].astype(bool), "Night (6 PM–5:59 AM)*", "Day (6 AM–4:59 PM)*")
    # Match original definition explicitly: HOUR >= 17 | HOUR <= 5 => Night (5 PM - 5:59 AM)
    valid_hr["night_lbl"] = np.where(valid_hr["night"].astype(bool), "Night (5 PM–5:59 AM)", "Day (6 AM–4:59 PM)")

    # Share stats check for prose
    late_night = valid_hr[(valid_hr["hour_valid"] >= 22) | (valid_hr["hour_valid"] <= 4)]
    day_other = valid_hr[(valid_hr["hour_valid"] >= 5) & (valid_hr["hour_valid"] <= 21)]
    ln_drunk_pct = 100 * late_night.loc[late_night["drunk"], "FATALS"].sum() / late_night["FATALS"].sum()
    do_drunk_pct = 100 * day_other.loc[day_other["drunk"], "FATALS"].sum() / day_other["FATALS"].sum()
    print(f"\n=== DRUNK INVOLVEMENT BY TIME WINDOW ===")
    print(f"  10 PM–4:59 AM: {ln_drunk_pct:.1f}% drunk | 5 AM–9:59 PM: {do_drunk_pct:.1f}% drunk")

    dn_agg = (
        valid_hr.groupby(["city", "YEAR", "drunk_lbl", "night_lbl"], as_index=False)["FATALS"].sum()
    )
    dn_grid = pd.MultiIndex.from_product(
        [CITY_ORDER, YEARS, ["Drunk", "Sober"], ["Day (6 AM–4:59 PM)", "Night (5 PM–5:59 AM)"]],
        names=["city", "YEAR", "drunk_lbl", "night_lbl"],
    ).to_frame(index=False)
    dn_df = dn_grid.merge(dn_agg, on=["city", "YEAR", "drunk_lbl", "night_lbl"], how="left")
    dn_df["FATALS"] = dn_df["FATALS"].fillna(0).astype(int)
    dn_df["pop"] = [CITY_PROPER_POP[c][y] for c, y in zip(dn_df["city"], dn_df["YEAR"])]
    dn_df["rate"] = 1e6 * dn_df["FATALS"] / dn_df["pop"]

    # Figure 5: 2x2 facet grid
    fig, axes = plt.subplots(2, 2, figsize=(10.5, 6.4), sharex=True, sharey=True)
    for r_idx, dl in enumerate(["Drunk", "Sober"]):
        for c_idx, nl in enumerate(["Day (6 AM–4:59 PM)", "Night (5 PM–5:59 AM)"]):
            ax = axes[r_idx, c_idx]
            style_axes(ax, "y")
            sub_p = dn_df[(dn_df["drunk_lbl"] == dl) & (dn_df["night_lbl"] == nl)]
            for city in CITY_ORDER:
                s = sub_p[sub_p["city"] == city].sort_values("YEAR")
                ax.plot(s["YEAR"], s["rate"], color=CITY_COLORS[city], marker="o", markersize=4.5, linewidth=2.0, label=city)
            ax.set_title(f"{dl} · {nl}", fontsize=10.2, fontweight="bold")
            ax.set_xticks(YEARS)
            if c_idx == 0:
                ax.set_ylabel("Fatalities per Million")
            if r_idx == 1:
                ax.set_xlabel("Year")
    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=5, bbox_to_anchor=(0.5, -0.02), frameon=False, fontsize=9)
    fig.suptitle("Figure 5: Fatalities per Million by City — Drunk/Sober × Day/Night", fontsize=13, fontweight="bold", y=1.01)
    fig.tight_layout(rect=[0, 0.03, 1, 0.98])
    fig.savefig(FIG_DIR / "fig5_drunk_night_rates.png")
    plt.close(fig)

    # Figure 6: Within-city composition
    print("\n=== FIGURE 6: WITHIN-CITY COMPOSITION (ALL VALID-HOUR FATALITIES) ===")
    comp_cats = [
        ("Sober & Day", False, False, "#E3A638"),
        ("Sober & Night", False, True, "#C4192F"),
        ("Drunk & Day", True, False, "#5B8DB8"),
        ("Drunk & Night", True, True, "#0E3D2E"),
    ]
    fig, axes = plt.subplots(1, 5, figsize=(13.0, 4.0), sharey=True)
    for ax, city in zip(axes, CITY_ORDER):
        style_axes(ax, "y")
        sub = valid_hr[valid_hr["city"] == city]
        tot = sub["FATALS"].sum()
        pcts = []
        colors = []
        xlabels = []
        for lbl, dr, nt, col in comp_cats:
            val = sub[(sub["drunk"] == dr) & (sub["night"].astype(bool) == nt)]["FATALS"].sum()
            pcts.append(100.0 * val / tot)
            colors.append(col)
            xlabels.append(lbl)
        print(f"  {city:<8} n={int(tot):<4} " + "  ".join(f"{l}={p:.1f}%" for l, p in zip(xlabels, pcts)))
        bars = ax.bar(range(4), pcts, color=colors, width=0.72)
        for b, p in zip(bars, pcts):
            ax.text(b.get_x() + b.get_width() / 2, p + 1.2, f"{p:.1f}%", ha="center", va="bottom", fontsize=7.6, color=INK)
        ax.set_xticks(range(4))
        ax.set_xticklabels(xlabels, rotation=32, ha="right", fontsize=7.8)
        ax.set_title(f"{city}\n(n = {int(tot):,})", fontsize=10, fontweight="bold")
        ax.set_ylim(0, 66)
    axes[0].set_ylabel("Share of City Fatalities (%)")
    axes[0].yaxis.set_major_formatter(mticker.PercentFormatter(decimals=0))
    fig.suptitle("Figure 6: Within-City Share of Fatalities by Impairment & Time of Day (2015–2019)", fontsize=12.8, fontweight="bold", y=1.03)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig6_within_city_shares.png")
    plt.close(fig)

    # 5. Hourly rates & Periodic Poisson GLM
    hr_grid = pd.MultiIndex.from_product([CITY_ORDER, range(24)], names=["city", "hour"]).to_frame(index=False)
    hr_city = valid_hr.groupby(["city", valid_hr["hour_valid"].astype(int)], as_index=False)["FATALS"].sum()
    hr_city.columns = ["city", "hour", "FATALS"]
    hr_city = hr_grid.merge(hr_city, on=["city", "hour"], how="left").fillna({"FATALS": 0})
    hr_city["tot_pop"] = hr_city["city"].map(lambda c: sum(CITY_PROPER_POP[c].values()))
    hr_city["rate"] = 1e6 * hr_city["FATALS"] / hr_city["tot_pop"]  # avg annual fatalities per M per hour

    # Figure 7: Hourly rates with rush hours & periodic Poisson fit
    h_dense = np.linspace(0, 23, 240)
    X_dense = np.column_stack([np.ones_like(h_dense), np.cos(OMEGA * h_dense), np.sin(OMEGA * h_dense)])
    fig, ax = plt.subplots(figsize=(10.5, 4.9))
    style_axes(ax, "y")
    ax.axvspan(6, 10, color="#DDE3DF", alpha=0.55, zorder=0, label="Rush hour (6–10 AM, 4–8 PM)")
    ax.axvspan(16, 20, color="#DDE3DF", alpha=0.55, zorder=0)
    for city in CITY_ORDER:
        sub = hr_city[hr_city["city"] == city].sort_values("hour")
        y = sub["FATALS"].values.astype(float)
        tot_pop_m = sub["tot_pop"].iloc[0] / 1e6
        beta = fit_periodic_poisson_irls(y)
        mu_dense = np.exp(X_dense @ beta) / tot_pop_m
        ax.plot(sub["hour"], sub["rate"], color=CITY_COLORS[city], alpha=0.45, linewidth=1.2)
        ax.scatter(sub["hour"], sub["rate"], color=CITY_COLORS[city], s=18, alpha=0.7)
        ax.plot(h_dense, mu_dense, color=CITY_COLORS[city], linewidth=2.3, label=city)
    ax.set_xticks(range(0, 24, 3))
    ax.set_xticklabels([f"{h:02d}:00" for h in range(0, 24, 3)])
    ax.set_xlim(-0.4, 23.4)
    ax.set_ylim(0, hr_city["rate"].max() * 1.15)
    ax.set_xlabel("Hour of Day")
    ax.set_ylabel("Annual Fatalities per Million per Hour")
    ax.set_title("Figure 7: Hourly Fatalities per Million by City with Periodic Poisson Fit", fontsize=12.6, fontweight="bold")
    ax.legend(ncol=3, loc="upper left", fontsize=8.3)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig7_hourly_rates.png")
    plt.close(fig)

    # 6. Periodic Poisson GLM per (city, drunk) + statsmodels cross-check + 2,000 multinomial bootstraps
    rng = np.random.default_rng(42)
    N_BOOT = 2000
    print("\n=== FIGURES 8–10: PERIODIC POISSON GLM (VERIFIED vs STATSMODELS) + 2,000 BOOTSTRAPS ===")
    glm_results = {}
    boot_store = {}
    max_diff = 0.0

    for city in CITY_ORDER:
        for drunk in (False, True):
            sub = valid_hr[(valid_hr["city"] == city) & (valid_hr["drunk"] == drunk)]
            counts = (
                sub.groupby(sub["hour_valid"].astype(int))["FATALS"].sum()
                .reindex(range(24), fill_value=0)
                .values.astype(int)
            )
            beta = fit_periodic_poisson_irls(counts)
            # Verify IRLS matches statsmodels.GLM exactly
            sm_fit = sm.GLM(counts, X_HARM, family=sm.families.Poisson()).fit()
            diff = float(np.max(np.abs(beta - sm_fit.params)))
            max_diff = max(max_diff, diff)
            assert diff < 1e-8, f"IRLS mismatch for {city}/{drunk}: {diff}"

            amp_hat, peak_hat = beta_to_amp_peak(beta)
            total_n = int(counts.sum())
            probs = counts / total_n

            # 2,000 multinomial bootstraps
            boot_counts = rng.multinomial(total_n, probs, size=N_BOOT)
            amps_b = np.empty(N_BOOT)
            peaks_b = np.empty(N_BOOT)
            for i in range(N_BOOT):
                bb = fit_periodic_poisson_irls(boot_counts[i])
                amps_b[i], peaks_b[i] = beta_to_amp_peak(bb)
            amp_lo, amp_hi = np.percentile(amps_b, [2.5, 97.5])
            pk_lo, pk_hi = circular_ci(peaks_b, peak_hat)

            glm_results[(city, drunk)] = {
                "counts": counts, "n": total_n, "beta": beta,
                "amp": amp_hat, "amp_lo": float(amp_lo), "amp_hi": float(amp_hi),
                "rr_peak_trough": math.exp(2.0 * amp_hat),
                "peak": peak_hat, "pk_lo": pk_lo, "pk_hi": pk_hi,
                "dev_ratio": sm_fit.pearson_chi2 / sm_fit.df_resid,
            }
            boot_store[(city, drunk)] = (amps_b, peaks_b)
            lbl = "Drunk" if drunk else "Sober"
            print(
                f"  {city:<8} {lbl:<5} n={total_n:<4} | A={amp_hat:.3f} [{amp_lo:.3f}, {amp_hi:.3f}] "
                f"(peak/trough={math.exp(2*amp_hat):.2f}x) | peak={peak_hat:5.2f}h ({fmt_clock(peak_hat)}) "
                f"95%CI=[{fmt_clock(pk_lo)}, {fmt_clock(pk_hi)}] | chi2/df={sm_fit.pearson_chi2/sm_fit.df_resid:.2f}"
            )
    print(f"  Max |IRLS - statsmodels.GLM| parameter diff across all 10 models: {max_diff:.2e}")

    # Figure 8: Conditional hourly share (Drunk vs Sober) + fitted Periodic Poisson curves
    fig, axes = plt.subplots(1, 5, figsize=(13.5, 4.0), sharey=True)
    for ax, city in zip(axes, CITY_ORDER):
        style_axes(ax, "y")
        for drunk, col, lbl in [(False, SOBER_COLOR, "Sober"), (True, DRUNK_COLOR, "Drunk")]:
            res = glm_results[(city, drunk)]
            obs_share = res["counts"] / res["n"]
            fit_share = np.exp(X_dense @ res["beta"]) / np.exp(X_HARM @ res["beta"]).sum()
            ax.plot(HOURS, obs_share, color=col, alpha=0.38, linewidth=1.1)
            ax.plot(h_dense, fit_share, color=col, linewidth=2.2, label=lbl)
        ax.set_title(city, fontsize=10.5, fontweight="bold")
        ax.set_xticks([0, 6, 12, 18, 23])
        ax.set_xticklabels(["0", "6", "12", "18", "23"])
        ax.set_xlabel("Hour")
        ax.yaxis.set_major_formatter(mticker.PercentFormatter(xmax=1.0, decimals=0))
        ax.set_ylim(0, 0.275)
    axes[0].set_ylabel("Conditional Share of Fatalities")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="lower center", ncol=2, bbox_to_anchor=(0.5, -0.06), frameon=False, fontsize=9)
    fig.suptitle("Figure 8: Conditional Hourly Fatality Share — Drunk vs. Sober with Periodic Poisson Fit", fontsize=12.6, fontweight="bold", y=1.03)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig8_drunk_vs_sober_hourly.png")
    plt.close(fig)

    # Figure 9: 2-panel Amplitude & Circular Peak Hour (with 95% bootstrap CIs)
    fig, axes = plt.subplots(1, 2, figsize=(11.8, 4.7), sharey=True)
    yc = np.arange(len(CITY_ORDER))[::-1]
    offset_map = {False: -0.15, True: 0.15}

    # Left: Amplitude A
    ax = axes[0]
    style_axes(ax, "x")
    for city, yi in zip(CITY_ORDER, yc):
        for drunk, col in [(False, SOBER_COLOR), (True, DRUNK_COLOR)]:
            r = glm_results[(city, drunk)]
            y_p = yi + offset_map[drunk]
            ax.plot([r["amp_lo"], r["amp_hi"]], [y_p, y_p], color=col, linewidth=2.3)
            ax.scatter([r["amp"]], [y_p], color=col, s=50, zorder=4)
            ax.text(
                r["amp_hi"] + 0.04, y_p, f"{r['amp']:.2f} ({r['rr_peak_trough']:.1f}×)",
                va="center", ha="left", fontsize=7.5, color=col,
            )
    ax.set_yticks(yc)
    ax.set_yticklabels(CITY_ORDER, fontsize=9.8, fontweight="bold")
    ax.set_xlim(0, 3.85)
    ax.set_xticks([0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0])
    ax.set_xlabel("Harmonic Amplitude A  (peak-to-trough ratio = e²ᴬ)")
    ax.set_title("Seasonality Amplitude (95% Bootstrap CI)", fontsize=10.8, fontweight="bold")

    # Right: Circular Peak Hour on continuous 12:00 -> 00:00 -> 06:00 axis ([10, 34))
    ax = axes[1]
    style_axes(ax, "x")
    for city, yi in zip(CITY_ORDER, yc):
        for drunk, col, lbl in [(False, SOBER_COLOR, "Sober"), (True, DRUNK_COLOR, "Drunk")]:
            r = glm_results[(city, drunk)]
            y_p = yi + offset_map[drunk]
            p_hat_u = float(unwrap_to_axis(r["peak"], start=10.0))
            lo_u = p_hat_u + (r["pk_lo"] - r["peak"])
            hi_u = p_hat_u + (r["pk_hi"] - r["peak"])
            ax.plot([lo_u, hi_u], [y_p, y_p], color=col, linewidth=2.3, label=lbl if yi == yc[0] else None)
            ax.scatter([p_hat_u], [y_p], color=col, s=50, zorder=4)
    ax.axvline(24.0, color=MUTED, linestyle=":", linewidth=1.1)
    ax.set_xlim(11.5, 31.5)
    ax.set_xticks([12, 15, 18, 21, 24, 27, 30])
    ax.set_xticklabels(["12 PM", "3 PM", "6 PM", "9 PM", "12 AM", "3 AM", "6 AM"])
    ax.set_xlabel("Estimated Peak Hour (midnight-centered circular axis)")
    ax.set_title("Peak Fatality Hour (95% Circular Bootstrap CI)", fontsize=10.8, fontweight="bold")
    ax.legend(loc="lower left", fontsize=8.6)
    fig.suptitle(
        "Figure 9: Periodic Poisson GLM — Drunk Driving Peaks Near Midnight with Far Larger Amplitude",
        fontsize=12.4, fontweight="bold", y=1.02,
    )
    fig.text(
        0.5, -0.02,
        "Model: log E[y_h] = β₀ + β₁ cos(2πh/24) + β₂ sin(2πh/24), 2,000 multinomial resamples per (city, impairment) group. Boston drunk n = 32.",
        ha="center", fontsize=8, color=MUTED,
    )
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig9_harmonic_amplitude_peak.png")
    plt.close(fig)

    # Figure 10: Amplitude vs Peak Hour bootstrap scatter (showing phase uncertainty as A -> 0)
    fig, axes = plt.subplots(1, 5, figsize=(13.6, 3.9), sharey=True, sharex=True)
    for ax, city in zip(axes, CITY_ORDER):
        style_axes(ax, "both")
        for drunk, col, lbl in [(False, SOBER_COLOR, "Sober"), (True, DRUNK_COLOR, "Drunk")]:
            amps_b, peaks_b = boot_store[(city, drunk)]
            peaks_u = unwrap_to_axis(peaks_b, start=10.0)
            ax.scatter(peaks_u, amps_b, color=col, s=5.5, alpha=0.18, edgecolors="none", label=lbl)
        ax.axvline(24.0, color=MUTED, linestyle=":", linewidth=0.9)
        ax.set_title(city, fontsize=10.5, fontweight="bold")
        ax.set_xlim(10, 34)
        ax.set_xticks([12, 18, 24, 30])
        ax.set_xticklabels(["12p", "6p", "12a", "6a"], fontsize=8)
        ax.set_xlabel("Peak Hour")
        ax.set_ylim(0, 2.85)
    axes[0].set_ylabel("Harmonic Amplitude A")
    leg = fig.legend(
        [
            plt.Line2D([0], [0], marker="o", color="w", markerfacecolor=SOBER_COLOR, markersize=7, label="Sober"),
            plt.Line2D([0], [0], marker="o", color="w", markerfacecolor=DRUNK_COLOR, markersize=7, label="Drunk"),
        ],
        ["Sober", "Drunk"],
        loc="lower center", ncol=2, bbox_to_anchor=(0.5, -0.06), frameon=False, fontsize=9,
    )
    fig.suptitle("Figure 10: Bootstrap Amplitude vs. Peak Hour — Phase Uncertainty Explodes as A → 0", fontsize=12.6, fontweight="bold", y=1.03)
    fig.tight_layout()
    fig.savefig(FIG_DIR / "fig10_amplitude_phase_uncertainty.png")
    plt.close(fig)

    print("\nWrote 10 figures to", FIG_DIR)


if __name__ == "__main__":
    main()
