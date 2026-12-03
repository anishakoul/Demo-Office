"""Checks the quickstart's ✓ checkpoints against the latest pipeline run.   python verify_checkpoints.py"""
import glob
import json
import os
import re
import sys

import pandas as pd

from core.config import PROFILES_DIR, STTM_DIR, BRONZE_DIR, SILVER_DIR, GOLD_DIR, REPORTS_DIR, DATA_DIR

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"  {'✓' if ok else '✗'} {name}" + (f"  ({detail})" if detail else ""))


def latest(pattern):
    files = glob.glob(str(pattern))
    return max(files, key=os.path.getmtime) if files else None


print("Step 1 — setup")
check("data/ subdirectories exist", all((DATA_DIR / d).is_dir() for d in
      ["profiles", "sttm", "bronze_layer", "silver_layer", "gold_layer", "reports", "audit_logs"]))

print("Step 3 — profiler")
pp = latest(PROFILES_DIR / "profile_combined_*.json")
if pp:
    prof = json.load(open(pp))
    check("mixed_date_formats flag on transaction_date",
          "mixed_date_formats" in prof["tables"]["sales_data"]["columns"]["transaction_date"]["quality_flags"])
    check("join keys include product_id and store_id", {"product_id", "store_id"} <= set(prof["candidate_join_keys"]))
else:
    check("profile JSON exists", False)

print("Step 4 — Bronze STTM")
bs = latest(STTM_DIR / "sttm_bronze_*.csv")
if bs:
    d = pd.read_csv(bs)
    check("8 required columns", len(d.columns) == 8)
    check("two metadata_inject rows per source table",
          (d[d.transformation_type == "metadata_inject"].groupby("source_table").size() == 2).all())

print("Step 5 — Bronze layer")
bf = sorted(glob.glob(str(BRONZE_DIR / "*.parquet")), key=os.path.getmtime)[-3:]
check("3 Bronze parquet files", len(bf) == 3)
sb = next((f for f in bf if "sales_data" in f), None)
if sb:
    b = pd.read_parquet(sb)
    check("row count == source CSV", len(b) == len(pd.read_csv("raw_files/sales_data.csv")), f"{len(b)} rows")
    check("_load_timestamp present", "_load_timestamp" in b.columns)

print("Step 6 — Silver layer")
sf = sorted(glob.glob(str(SILVER_DIR / "*.parquet")), key=os.path.getmtime)[-3:]
check("3 Silver parquet files", len(sf) == 3)
ss = next((f for f in sf if "sales_data" in f), None)
if ss:
    s = pd.read_parquet(ss)
    check("all dates are YYYY-MM-DD", s.transaction_date.astype(str).str.match(r"^\d{4}-\d{2}-\d{2}$").all())
    check("pk_sales_data_silver_id starts at 1", s["pk_sales_data_silver_id"].iloc[0] == 1)
    check("row count <= Bronze (dedup)", len(s) <= len(b), f"{len(s)} rows")
    check("categories normalized", set(s.category) <= {"Electronics", "Apparel", "Beauty", "Sports", "Home & Kitchen"},
          str(sorted(set(s.category))))
    check("segments normalized", set(s.customer_segment) <= {"Premium", "Budget", "Standard", "Loyal"})

print("Step 7 — Gold layer")
gf = sorted(glob.glob(str(GOLD_DIR / "*.parquet")), key=os.path.getmtime)[-1:]
check("1 Gold parquet file", len(gf) == 1)
if gf:
    g = pd.read_parquet(gf[0])
    check("aggregated (far fewer rows than Silver)", len(g) < len(s), f"{len(g)} rows")
    check("total_revenue column present", any("revenue" in c for c in g.columns))
    check("pk_gold_id starts at 1", g["pk_gold_id"].iloc[0] == 1)

print("Step 8 — report")
rp = latest(REPORTS_DIR / "report_*.html")
if rp:
    h = open(rp, encoding="utf-8").read()
    check("HTML report created", True, os.path.basename(rp))
    check("Plotly chart present", "plotly-graph-div" in h)
    check("Executive summary present", "Executive Summary" in h)
    check("Data table present", "data-table" in h)
else:
    check("HTML report created", False)

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
