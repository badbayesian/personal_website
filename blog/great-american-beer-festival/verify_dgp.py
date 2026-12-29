#!/usr/bin/env python3
"""Verify the Great American Beer Festival (GABF) data-generating process.

Checks whether rising medal shares for Wild/Sour Beers and IPAs reflect
changing judge preferences or simply the Brewers Association adding more
award categories (each awarding ~2.3-2.5 medals per year).

Run via:
  uv run --with numpy --with pandas --with matplotlib python verify_dgp.py
"""

from __future__ import annotations

import re
import urllib.request
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent
FIG_DIR = SCRIPT_DIR / "figures"
CACHE_DIR = Path("/tmp/gabf_cache")
URL = "https://raw.githubusercontent.com/rfordatascience/tidytuesday/master/data/2020/2020-10-20/beer_awards.csv"

INK = "#10231B"
MUTED = "#4B5D55"
GRID = "#E5E9E6"


def load_awards() -> pd.DataFrame:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    csv_path = CACHE_DIR / "beer_awards.csv"
    if not csv_path.exists():
        req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
        csv_path.write_bytes(urllib.request.urlopen(req, timeout=30).read())
    return pd.read_csv(csv_path)


def map_style(cat: str) -> str:
    """Clean, consistent style mapping that keeps Pale Lagers separate from Pale Ales."""
    c = str(cat).lower().replace("-", " ")
    if re.search(r"gose|wild|fruit|brett|sour|lambic|gueuze|berliner|flanders|faro|field beer", c):
        return "Wild/Sour Beers"
    if re.search(r"india pale ale|\bipa\b|india black|cascadian dark", c):
        return "India Pale Ales"
    if re.search(r"stout", c):
        return "Stouts"
    if re.search(r"porter", c):
        return "Porters"
    if re.search(r"bock|doppelbock|eisbock|maibock|weizenbock", c):
        return "Bocks"
    if re.search(r"dark lager|marzen|maerzen|oktoberfest|dunkel|schwarzbier|vienna|rauchbier|amber lager", c):
        return "Dark Lagers"
    if re.search(r"pils|light lager|american.*lager|helles|dortmunder|zwickelbier|kellerbier|malt liquor|pale lager|india pale lager|\bipl\b|dry lager|european.*lager|export", c):
        return "Pale Lagers"
    if re.search(r"wheat|hefeweizen|witbier|weiss|kristallweizen|dunkelweizen", c):
        return "Wheat Beers"
    if re.search(r"brown ale|altbier|mild ale", c):
        return "Brown Ales"
    if re.search(r"barley\s*wine|old ale|scotch ale|strong ale|quadrupel|tripel|imperial red", c):
        return "Strong Ales"
    if re.search(r"dark ale|dubbel|roggen|scottish ale|winter warmer|abbey", c):
        return "Dark Ales"
    if re.search(r"cream ale|california common|steam beer|braggot|biere de champagne|biere brut", c):
        return "Hybrid Beers"
    if re.search(r"pale ale|bitter|esb|blonde|golden ale|amber ale|red ale|kolsch|koelsch|saison|farmhouse|biere de garde|belgian.*ale", c):
        return "Pale Ales"
    return "Specialty Beers"


def main() -> None:
    plt.rcParams.update({
        "figure.facecolor": "#FFFFFF",
        "axes.facecolor": "#FFFFFF",
        "axes.edgecolor": "#C7D0CB",
        "axes.labelcolor": INK,
        "text.color": INK,
        "font.family": "DejaVu Sans",
        "savefig.dpi": 180,
        "savefig.bbox": "tight",
        "savefig.pad_inches": 0.18,
    })

    df = load_awards()
    df["style"] = df["category"].apply(map_style)

    # Annual totals
    yr_totals = df.groupby("year").agg(
        total_medals=("medal", "count"),
        total_cats=("category", "nunique"),
    ).reset_index()
    yr_totals["medals_per_cat"] = yr_totals["total_medals"] / yr_totals["total_cats"]

    # Annual (year, style) shares
    ys = df.groupby(["year", "style"]).agg(
        medals=("medal", "count"),
        cats=("category", "nunique"),
    ).reset_index().merge(yr_totals, on="year")
    ys["medal_share"] = ys["medals"] / ys["total_medals"]
    ys["cat_share"] = ys["cats"] / ys["total_cats"]

    # Overall fit
    x = ys["cat_share"].values
    y = ys["medal_share"].values
    r = float(np.corrcoef(x, y)[0, 1])
    slope, intercept = np.polyfit(x, y, 1)
    r2 = r * r

    print("=== GABF CATEGORY-SLOT DGP SUMMARY ===")
    print(f"Total award rows: {len(df):,} | years: {df['year'].min()}-{df['year'].max()}")
    print(f"Medals/category range across years: {yr_totals['medals_per_cat'].min():.2f} to {yr_totals['medals_per_cat'].max():.2f} (mean {yr_totals['medals_per_cat'].mean():.2f})")
    print(f"Across all {len(ys)} (year, style) pairs: r = {r:.4f}, R² = {r2:.4f}, slope = {slope:.3f}, intercept = {intercept:.4f}")

    # Key milestone years
    print("\nDistinct categories & medals:")
    for yr in [1987, 1990, 2000, 2005, 2010, 2015, 2019, 2020]:
        row = yr_totals[yr_totals["year"] == yr].iloc[0]
        print(f"  {yr}: medals={int(row['total_medals']):3d}, categories={int(row['total_cats']):3d}, medals/cat={row['medals_per_cat']:.2f}")

    print("\nKey style shares (1990 vs 2020):")
    for st in ["Wild/Sour Beers", "India Pale Ales", "Pale Lagers", "Specialty Beers"]:
        sub = ys[ys["style"] == st].set_index("year")
        for yr in [1990, 2000, 2010, 2020]:
            if yr in sub.index:
                rr = sub.loc[yr]
                print(f"  {st:<16} {yr}: cat_share={100*rr['cat_share']:4.1f}% ({int(rr['cats']):2d}/{int(rr['total_cats'])}) | medal_share={100*rr['medal_share']:4.1f}% ({int(rr['medals']):2d}/{int(rr['total_medals'])})")

    # 2-panel editorial figure
    FIG_DIR.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(1, 2, figsize=(11.8, 4.6), gridspec_kw={"width_ratios": [1.22, 1.0]})

    # Left: time series of Category Share (dashed) vs Medal Share (solid)
    ax = axes[0]
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(axis="y", color=GRID, linestyle="--", linewidth=0.8)
    focus = [
        ("Wild/Sour Beers", "#C4192F"),
        ("India Pale Ales", "#D47A00"),
        ("Pale Lagers", "#116344"),
    ]
    for st, col in focus:
        s = ys[(ys["style"] == st) & (ys["year"] >= 1990)].sort_values("year")
        ax.plot(s["year"], 100 * s["medal_share"], color=col, linewidth=2.1, label=f"{st} (medals)")
        ax.plot(s["year"], 100 * s["cat_share"], color=col, linewidth=1.6, linestyle="--", alpha=0.8, label=f"{st} (categories)")
    ax.set_xlabel("Year")
    ax.set_ylabel("Share of Annual GABF Total (%)")
    ax.set_title("Medal Share Tracks Category-Slot Share (1990–2020)", fontsize=10.8, fontweight="bold")
    ax.set_xlim(1990, 2020)
    ax.set_ylim(0, 37.5)
    ax.legend(ncol=2, fontsize=7.2, loc="upper left", frameon=True, edgecolor="#DDE3DF")

    # Right: scatter of all (year, style) pairs vs y = x
    ax = axes[1]
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, color=GRID, linestyle="--", linewidth=0.8)
    lim = 32
    ax.plot([0, lim], [0, lim], color=INK, linestyle="--", linewidth=1.1, label="y = x (exact proportionality)")
    ax.scatter(100 * x, 100 * y, color="#2F6690", alpha=0.45, s=22, edgecolors="none")
    ax.text(
        1.5, 27.5,
        f"R² = {r2:.3f}\nslope = {slope:.3f}\nn = {len(ys)} (year, style) cells",
        fontsize=8.8, fontweight="bold", color=INK,
        bbox=dict(boxstyle="round,pad=0.35", facecolor="#F9F7F0", edgecolor="#C7D0CB"),
    )
    ax.set_xlim(0, lim)
    ax.set_ylim(0, lim)
    ax.set_xlabel("Share of Distinct Award Categories (%)")
    ax.set_ylabel("Share of Total Medals Awarded (%)")
    ax.set_title("Category Share Explains Nearly All Medal Share", fontsize=10.8, fontweight="bold")
    ax.legend(loc="lower right", fontsize=8, frameon=True, edgecolor="#DDE3DF")

    fig.suptitle(
        "GABF Awards Are Mechanically Pinned to Category Counts (~2.3–2.5 Medals/Category)",
        fontsize=12.6, fontweight="bold", y=1.02,
    )
    fig.text(
        0.5, -0.02,
        "Source: TidyTuesday GABF Winners (1987–2020, 4,970 medals). Styles mapped consistently with Pale Lagers separated from Pale Ales.",
        ha="center", fontsize=8, color=MUTED,
    )
    fig.tight_layout()
    out_path = FIG_DIR / "dgp_category_vs_medal_share.png"
    fig.savefig(out_path)
    plt.close(fig)
    print("\nWrote", out_path)


if __name__ == "__main__":
    main()
