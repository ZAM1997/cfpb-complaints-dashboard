import io
from datetime import datetime

import pandas as pd
import pytest

import pipeline

TODAY = datetime(2026, 12, 10)

HEADER = (
    "Date received,Product,Sub-product,Issue,Sub-issue,Consumer complaint narrative,"
    "Company public response,Company,State,ZIP code,Tags,Consumer consent provided?,"
    "Submitted via,Date sent to company,Company response to consumer,Timely response?,"
    "Consumer disputed?,Complaint ID"
)


def make_csv(rows):
    """rows: (date, product, issue, state, via, response, timely, id)"""
    lines = [HEADER]
    for d, product, issue, state, via, resp, timely, cid in rows:
        lines.append(
            f'{d},{product},sub,{issue},,"some narrative",,Some Bank,{state},12345,,Consent provided,'
            f"{via},{d},{resp},{timely},N/A,{cid}"
        )
    return io.StringIO("\n".join(lines))


def sample_rows():
    return [
        ("2026-09-05", "Mortgage", "Trouble during payment process", "AL", "Web", "Closed with monetary relief", "Yes", "1"),
        ("2026-09-06", "Mortgage", "Trouble during payment process", "AL", "Web", "Closed with explanation", "Yes", "2"),
        ("2026-09-07", "Mortgage", "Closing on a mortgage", "TX", "Phone", "Closed with explanation", "No", "3"),
        ("2026-10-01", "Student loan", "Dealing with your lender", "TX", "Web", "Closed with non-monetary relief", "Yes", "4"),
        ("2026-10-02", "Student loan", "Dealing with your lender", "CA", "Web", "Closed with explanation", "Yes", "5"),
        # current (partial) month: must be excluded from monthly output
        ("2026-12-02", "Student loan", "Dealing with your lender", "CA", "Web", "In progress", "Yes", "6"),
    ]


@pytest.fixture
def loose_limits(monkeypatch):
    monkeypatch.setattr(pipeline, "MIN_ROWS", 5)


def test_normalize_column():
    assert pipeline.normalize_column("Timely response?") == "timely_response"
    assert pipeline.normalize_column("Complaint ID") == "complaint_id"


def test_read_drops_sensitive_and_unneeded_columns():
    df = pipeline.read_complaints_csv(make_csv(sample_rows()))
    assert set(df.columns) == set(pipeline.KEEP_COLUMNS)
    assert "company" not in df.columns
    assert "consumer_complaint_narrative" not in df.columns


def test_clean_removes_duplicates_and_bad_dates():
    rows = sample_rows() + [sample_rows()[0], ("not-a-date", "Mortgage", "x", "AL", "Web", "Closed", "Yes", "99")]
    df, stats = pipeline.clean(pipeline.read_complaints_csv(make_csv(rows)))
    assert stats["rows_fetched"] == 8
    assert stats["duplicates_removed"] == 1
    assert stats["rows_bad_date"] == 1
    assert len(df) == 6


def test_clean_fails_on_missing_columns():
    with pytest.raises(pipeline.DataQualityError):
        pipeline.clean(pd.DataFrame({"product": ["Mortgage"]}))


def test_checks_pass_on_good_data(loose_limits):
    df, stats = pipeline.clean(pipeline.read_complaints_csv(make_csv(sample_rows())))
    pipeline.run_checks(df, stats, today=TODAY)


def test_checks_fail_when_too_few_rows():
    df, stats = pipeline.clean(pipeline.read_complaints_csv(make_csv(sample_rows())))
    with pytest.raises(pipeline.DataQualityError, match="rows"):
        pipeline.run_checks(df, stats, today=TODAY)


def test_checks_fail_when_data_is_stale(loose_limits):
    df, stats = pipeline.clean(pipeline.read_complaints_csv(make_csv(sample_rows())))
    with pytest.raises(pipeline.DataQualityError, match="old"):
        pipeline.run_checks(df, stats, today=datetime(2027, 6, 1))


def test_checks_fail_on_many_duplicates(loose_limits):
    df, stats = pipeline.clean(pipeline.read_complaints_csv(make_csv(sample_rows())))
    stats["duplicates_removed"] = 50
    with pytest.raises(pipeline.DataQualityError, match="duplicate"):
        pipeline.run_checks(df, stats, today=TODAY)


def test_build_tables_values_and_partial_month_excluded():
    df, stats = pipeline.clean(pipeline.read_complaints_csv(make_csv(sample_rows())))
    t = pipeline.build_tables(df, stats, today=TODAY)

    monthly = t["monthly_by_product"]
    assert "2026-12-01" not in set(monthly["month"])  # partial month dropped

    sep_mortgage = monthly[(monthly["month"] == "2026-09-01") & (monthly["product"] == "Mortgage")].iloc[0]
    assert sep_mortgage["complaints"] == 3
    assert sep_mortgage["timely_pct"] == pytest.approx(2 / 3, abs=1e-3)
    assert sep_mortgage["relief_pct"] == pytest.approx(1 / 3, abs=1e-3)

    oct_student = monthly[(monthly["month"] == "2026-10-01") & (monthly["product"] == "Student loan")].iloc[0]
    assert oct_student["relief_pct"] == pytest.approx(0.5)

    by_state = t["by_state_12m"].set_index("state")
    assert by_state.loc["TX", "complaints"] == 2

    log = t["run_log"].iloc[0]
    assert log["rows_used"] == 5
    assert log["checks"] == "passed"


def test_top_issues_limited_per_product(monkeypatch):
    monkeypatch.setattr(pipeline, "TOP_ISSUES_PER_PRODUCT", 1)
    df, stats = pipeline.clean(pipeline.read_complaints_csv(make_csv(sample_rows())))
    top = pipeline.build_tables(df, stats, today=TODAY)["top_issues_12m"]
    assert top.groupby("product").size().max() == 1
    mortgage = top[top["product"] == "Mortgage"].iloc[0]
    assert mortgage["issue"] == "Trouble during payment process"


def test_write_local(tmp_path):
    df, stats = pipeline.clean(pipeline.read_complaints_csv(make_csv(sample_rows())))
    tables = pipeline.build_tables(df, stats, today=TODAY)
    pipeline.write_local(tables, out_dir=tmp_path)
    assert (tmp_path / "monthly_by_product.csv").exists()
    assert (tmp_path / "run_log.csv").exists()
