"""CFPB complaints pipeline: fetch -> clean -> check -> aggregate -> publish.

Pulls public consumer-complaint data from the CFPB Consumer Complaint
Database, runs data-quality checks, builds small summary tables, and either
writes them to a Google Sheet (which a Looker Studio dashboard reads) or to
local CSV files.

Usage
-----
    python src/pipeline.py --local --months 3          # quick local smoke test
    python src/pipeline.py --csv complaints.csv --local  # use a downloaded file
    python src/pipeline.py                              # publish to Google Sheets
                                                        # (needs env vars below)

Environment variables (only needed to publish to Google Sheets)
    GOOGLE_CREDENTIALS  the service-account key, as a JSON string
    SHEET_ID            the Google Sheet's ID (the long string in its URL)
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from datetime import datetime, timezone, date
from pathlib import Path
import calendar
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ----------------------------------------------------------------------------
# Configuration: change these to change the dashboard's scope
# ----------------------------------------------------------------------------
API_URL = (
    "https://www.consumerfinance.gov/data-research/consumer-complaints/search/api/v1/"
)

# Banking-related products. Credit reporting is left out on purpose: it is
# very large and would dominate every chart. Names must match the CFPB's
# product labels exactly.
PRODUCTS = [
    "Credit card",
    "Prepaid card",
    "Credit card or prepaid card",
    "Checking or savings account",
    "Mortgage",
    "Vehicle loan or lease",
    "Student loan",
]

MONTHS_BACK = 24  # how much history to load
TOP_ISSUES_PER_PRODUCT = 10
MIN_ROWS = 1_000  # fewer rows than this means something went wrong
MAX_DUPLICATE_SHARE = 0.05
MAX_DATA_AGE_DAYS = 45  # newest complaint must be this recent
OUTPUT_DIR = Path("output")

# Columns we keep (company names, ZIP codes, and complaint narratives are
# dropped on purpose: smaller data, less personal text, no company-level view).
KEEP_COLUMNS = [
    "complaint_id",
    "date_received",
    "product",
    "issue",
    "state",
    "submitted_via",
    "company_response_to_consumer",
    "timely_response",
]
REQUIRED_COLUMNS = KEEP_COLUMNS

RELIEF_RESPONSES = {
    "closed with monetary relief",
    "closed with non-monetary relief",
}


# ----------------------------------------------------------------------------
# Fetch
# ----------------------------------------------------------------------------
def normalize_column(name: str) -> str:
    """'Timely response?' -> 'timely_response'."""
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def month_start(months_back: int, today: datetime | None = None) -> pd.Timestamp:
    """First day of the month `months_back` months before the current month."""
    today = pd.Timestamp(today or datetime.now(timezone.utc)).tz_localize(None)
    return (today.to_period("M") - months_back).to_timestamp()



def _iter_month_ranges(months_back: int) -> list[tuple[str, str]]:
    """Yield (YYYY-MM-DD, YYYY-MM-DD) inclusive bounds for each month."""
    start = month_start(months_back)
    if isinstance(start, datetime):
        start = start.date()
    today = date.today()

    ranges: list[tuple[str, str]] = []
    year, month = start.year, start.month
    while (year, month) <= (today.year, today.month):
        last_day = calendar.monthrange(year, month)[1]
        chunk_start = date(year, month, 1)
        chunk_end = min(date(year, month, last_day), today)
        ranges.append((chunk_start.isoformat(), chunk_end.isoformat()))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return ranges


def fetch_complaints(months_back: int = MONTHS_BACK) -> pd.DataFrame:
    """Download complaints for PRODUCTS from the CFPB API as CSV in monthly chunks."""
    session = requests.Session()
    retry = Retry(
        total=4,
        backoff_factor=5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = "portfolio-complaints-pipeline (personal project)"

    product_params = [("product", p) for p in PRODUCTS]
    frames: list[pd.DataFrame] = []

    for chunk_min, chunk_max in _iter_month_ranges(months_back):
        params = [
            ("format", "csv"),
            ("no_aggs", "true"),
            ("date_received_min", chunk_min),
            ("date_received_max", chunk_max),
        ] + product_params

        resp = session.get(API_URL, params=params, timeout=(15, 600))
        if not resp.ok:
            print(
                f"CFPB API Error ({resp.status_code}) for {chunk_min}..{chunk_max}: {resp.text}",
                file=sys.stderr,
            )
        resp.raise_for_status()

        content_type = resp.headers.get("Content-Type", "")
        if "json" in content_type or resp.content[:1] == b"{":
            raise RuntimeError(
                "CFPB API returned JSON instead of CSV. Check the API parameters in "
                f"fetch_complaints(). Response started with: {resp.text[:200]!r}"
            )

        if resp.content.strip():
            frames.append(read_complaints_csv(io.BytesIO(resp.content)))

    if not frames:
        return pd.DataFrame()

    df = pd.concat(frames, ignore_index=True)
    if "Complaint ID" in df.columns:
        df = df.drop_duplicates(subset=["Complaint ID"], keep="last")
    return df


def read_complaints_csv(source) -> pd.DataFrame:
    """Read a complaints CSV (API export or bulk download) into a clean frame."""
    df = pd.read_csv(
        source,
        usecols=lambda c: normalize_column(c) in KEEP_COLUMNS,
        dtype=str,
        low_memory=False,
    )
    df.columns = [normalize_column(c) for c in df.columns]
    return df


# ----------------------------------------------------------------------------
# Clean + check
# ----------------------------------------------------------------------------
class DataQualityError(Exception):
    """Raised when the data fails a check, so the scheduled run fails loudly."""


def parse_dates(series: pd.Series) -> pd.Series:
    """Parse complaint dates into timezone-naive dates.

    The CFPB API can return plain dates ("2026-11-20") or timestamps with a
    timezone offset ("2026-11-20T00:00:00-05:00"). We keep the calendar date as
    written (the first 10 characters) so a timezone shift can never move a
    complaint into a different day or month. Anything else falls back to
    pandas' flexible parser.
    """
    text = series.astype("string").str.strip()
    parsed = pd.to_datetime(text.str[:10], format="%Y-%m-%d", errors="coerce")
    fallback = parsed.isna() & text.notna()
    if fallback.any():
        other = pd.to_datetime(text[fallback], errors="coerce", utc=True, format="mixed")
        parsed = parsed.where(~fallback, other.dt.tz_localize(None))
    return parsed


def clean(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Parse types, drop duplicates, and return (clean_df, stats)."""
    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise DataQualityError(f"Missing expected columns: {missing}")

    stats = {"rows_fetched": len(df)}
    df = df[REQUIRED_COLUMNS].copy()

    df["date_received"] = parse_dates(df["date_received"])
    bad_dates = int(df["date_received"].isna().sum())
    stats["rows_bad_date"] = bad_dates
    df = df.dropna(subset=["date_received"])

    before = len(df)
    df = df.drop_duplicates(subset="complaint_id")
    stats["duplicates_removed"] = before - len(df)

    for col in ["product", "issue", "state", "submitted_via",
                "company_response_to_consumer", "timely_response"]:
        df[col] = df[col].fillna("Unknown").str.strip()

    df["month"] = df["date_received"].dt.to_period("M").dt.to_timestamp()
    df["timely"] = df["timely_response"].str.lower().eq("yes")
    df["got_relief"] = df["company_response_to_consumer"].str.lower().isin(RELIEF_RESPONSES)
    return df, stats


def run_checks(df: pd.DataFrame, stats: dict, today: datetime | None = None) -> None:
    """Fail the run (raise) if the data looks wrong."""
    today = pd.Timestamp(today or datetime.now(timezone.utc)).tz_localize(None)

    if len(df) < MIN_ROWS:
        raise DataQualityError(f"Only {len(df)} rows after cleaning (min {MIN_ROWS}).")

    total = max(stats["rows_fetched"], 1)
    dup_share = stats["duplicates_removed"] / total
    if dup_share > MAX_DUPLICATE_SHARE:
        raise DataQualityError(f"{dup_share:.1%} duplicate complaint IDs (max {MAX_DUPLICATE_SHARE:.0%}).")

    bad_share = stats["rows_bad_date"] / total
    if bad_share > 0.01:
        raise DataQualityError(f"{bad_share:.1%} rows have unreadable dates (max 1%).")

    latest = pd.Timestamp(df["date_received"].max())
    if latest.tzinfo is not None:
        latest = latest.tz_localize(None)
    age_days = (today - latest).days
    if age_days > MAX_DATA_AGE_DAYS:
        raise DataQualityError(f"Newest complaint is {age_days} days old (max {MAX_DATA_AGE_DAYS}).")

    if df["product"].nunique() < 2:
        raise DataQualityError("Fewer than 2 products found; product filter may be broken.")


# ----------------------------------------------------------------------------
# Aggregate
# ----------------------------------------------------------------------------
def build_tables(df: pd.DataFrame, stats: dict, today: datetime | None = None) -> dict[str, pd.DataFrame]:
    """Turn the clean complaint rows into the small tables the dashboard reads."""
    today = pd.Timestamp(today or datetime.now(timezone.utc)).tz_localize(None)
    this_month = today.to_period("M").to_timestamp()

    # Drop the current (partial) month so trend lines don't dip at the end.
    full = df[df["month"] < this_month]
    last_12_start = (this_month.to_period("M") - 12).to_timestamp()
    last_12 = full[full["month"] >= last_12_start]

    monthly = (
        full.groupby(["month", "product"])
        .agg(complaints=("complaint_id", "count"),
             timely_pct=("timely", "mean"),
             relief_pct=("got_relief", "mean"))
        .reset_index()
        .sort_values(["month", "product"])
    )
    monthly["month"] = monthly["month"].dt.strftime("%Y-%m-%d")

    issue_counts = (
        last_12.groupby(["product", "issue"]).size().rename("complaints").reset_index()
    )
    top_issues = (
        issue_counts.sort_values(["product", "complaints"], ascending=[True, False])
        .groupby("product")
        .head(TOP_ISSUES_PER_PRODUCT)
        .reset_index(drop=True)
    )

    by_state = (
        last_12.groupby("state")
        .agg(complaints=("complaint_id", "count"), relief_pct=("got_relief", "mean"))
        .reset_index()
        .sort_values("complaints", ascending=False)
    )

    run_log = pd.DataFrame([{
        "refreshed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "rows_fetched": stats["rows_fetched"],
        "duplicates_removed": stats["duplicates_removed"],
        "rows_bad_date": stats["rows_bad_date"],
        "rows_used": len(full),
        "first_month": full["month"].min().strftime("%Y-%m-%d"),
        "last_full_month": full["month"].max().strftime("%Y-%m-%d"),
        "checks": "passed",
    }])

    for t in (monthly, by_state):
        for col in ("timely_pct", "relief_pct"):
            if col in t:
                t[col] = t[col].round(4)

    return {
        "monthly_by_product": monthly,
        "top_issues_12m": top_issues,
        "by_state_12m": by_state,
        "run_log": run_log,
    }


# ----------------------------------------------------------------------------
# Publish
# ----------------------------------------------------------------------------
def write_local(tables: dict[str, pd.DataFrame], out_dir: Path = OUTPUT_DIR) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, table in tables.items():
        table.to_csv(out_dir / f"{name}.csv", index=False)
    print(f"Wrote {len(tables)} files to {out_dir}/")


def publish_to_sheets(tables: dict[str, pd.DataFrame], sheet_id: str, credentials_json: str) -> None:
    """Overwrite one worksheet per table in the target Google Sheet."""
    import gspread  # imported here so local runs/tests don't need credentials

    client = gspread.service_account_from_dict(json.loads(credentials_json))
    spreadsheet = client.open_by_key(sheet_id)

    for name, table in tables.items():
        values = [table.columns.tolist()] + table.astype(object).where(table.notna(), "").values.tolist()
        try:
            ws = spreadsheet.worksheet(name)
            ws.clear()
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title=name, rows=len(values) + 10, cols=len(values[0]) + 2)
        ws.update(values=values, range_name="A1", raw=False)  # raw=False: Sheets parses dates and numbers
        print(f"Published {name}: {len(table)} rows")


# ----------------------------------------------------------------------------
# Entry point
# ----------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--months", type=int, default=MONTHS_BACK, help="months of history to load")
    parser.add_argument("--csv", type=Path, help="read a local complaints CSV instead of calling the API")
    parser.add_argument("--local", action="store_true", help="write CSVs to output/ instead of Google Sheets")
    args = parser.parse_args(argv)

    raw = read_complaints_csv(args.csv) if args.csv else fetch_complaints(args.months)
    df, stats = clean(raw)
    run_checks(df, stats)
    tables = build_tables(df, stats)

    creds = os.environ.get("GOOGLE_CREDENTIALS")
    sheet_id = os.environ.get("SHEET_ID")
    if args.local or not (creds and sheet_id):
        if not args.local:
            print("GOOGLE_CREDENTIALS / SHEET_ID not set; writing local files instead.")
        write_local(tables)
    else:
        publish_to_sheets(tables, sheet_id, creds)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataQualityError as exc:
        print(f"DATA QUALITY CHECK FAILED: {exc}", file=sys.stderr)
        sys.exit(2)