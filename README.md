# Consumer Complaints Dashboard: a self-updating report

![tests](https://github.com/YOUR-USERNAME/cfpb-complaints-dashboard/actions/workflows/tests.yml/badge.svg)
![refresh](https://github.com/YOUR-USERNAME/cfpb-complaints-dashboard/actions/workflows/refresh.yml/badge.svg)

**Live dashboard:** [add your Looker Studio link here]

A dashboard that refreshes itself every week. It replaces the manual routine of
downloading a public dataset, cleaning it in a spreadsheet, rebuilding the same
charts, and hoping nothing broke. [Add your honest estimate, e.g. "Saves roughly 2–3 hours a month of manual reporting."]

![Dashboard screenshot](docs/dashboard.png)

## The problem

Teams that report on recurring data (complaints, tickets, orders, loans) often rebuild
the same report by hand every month. It's slow, easy to get wrong, and nobody notices
when the source data changes shape.

## What this does

1. **Fetches** the last 24 months of consumer-complaint data for banking products from
   the public CFPB Consumer Complaint Database.
2. **Checks the data** before publishing: required columns, duplicate IDs, unreadable
   dates, a minimum row count, and data freshness. If a check fails, the run fails
   loudly and the dashboard keeps showing the last good data.
3. **Builds small summary tables**: monthly complaints by product (with timely-response
   and relief rates), top issues, and complaints by state.
4. **Publishes** the tables to a Google Sheet, which the Looker Studio dashboard reads.
5. **Runs on a schedule** with GitHub Actions (every Monday), with a run log so you
   can see when the data was last refreshed.

```
CFPB public API ──> Python pipeline ──> data quality checks ──> Google Sheet ──> Looker Studio dashboard
                    (GitHub Actions, weekly)        └─ fail loudly if something looks wrong
```

## What the dashboard shows

- Complaint volume by month and product
- Timely-response rate and share of complaints closed with relief
- Top issues for each product (last 12 months)
- Complaints by state (last 12 months)

## Design choices worth knowing

- **Complete months only.** The current month is left out so trend lines don't drop at the end.
- **No company-level view and no complaint narratives.** The pipeline drops company
  names, ZIP codes, and free-text narratives. It keeps the data small and avoids
  personal text. (Company counts also need adjusting for company size to be fair.)
- **Counts are not adjusted for population or company size**, and recent months can be
  revised upward as complaints are published (companies have up to 15 days to respond).
- **Tested.** The cleaning, checks, and aggregation logic has unit tests that run on every push.

## Run it yourself

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
python src/pipeline.py --months 3 --local     # writes CSVs to output/
```

To publish to your own Google Sheet, see [docs/SETUP.md](docs/SETUP.md).

## Project layout

```
src/pipeline.py              fetch → clean → check → aggregate → publish
tests/test_pipeline.py       unit tests (cleaning, checks, aggregation)
.github/workflows/           weekly refresh + tests on every push
docs/SETUP.md                one-time Google Sheet and GitHub secrets setup
```

## Data source

[CFPB Consumer Complaint Database](https://www.consumerfinance.gov/data-research/consumer-complaints/), public data from the U.S. Consumer Financial Protection Bureau.
This is an independent personal project and is not affiliated with or endorsed by the CFPB.

## Tools

Python (pandas, requests, gspread), GitHub Actions, Google Sheets, Looker Studio, pytest.
