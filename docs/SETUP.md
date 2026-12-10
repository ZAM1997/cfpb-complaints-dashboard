# One-time setup (for you, the builder)

Do these once. Total time: about 45–60 minutes. Don't commit any key files.

## 1. Smoke-test the pipeline locally

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python pytest -q OR pytest -q                                           # should pass
python src/pipeline.py --months 3 --local           # calls the real CFPB API
```

Check the CSV files in `output/`. If the CFPB request fails or the product names
don't match, fix `fetch_complaints()` / `PRODUCTS` in `src/pipeline.py`. Fallback:
download the bulk CSV from the CFPB Consumer Complaint Database page and run
`python src/pipeline.py --csv path/to/complaints.csv --local`.

## 2. Create the Google Sheet and a service account

1. Create a blank Google Sheet (name it e.g. `cfpb-complaints-data`). Copy its ID
   from the URL: `docs.google.com/spreadsheets/d/<THIS_PART>/edit`.
2. In Google Cloud Console, create a project and enable the **Google Sheets API**.
3. Go to IAM & Admin → Service Accounts → create one → open it → Keys →
   Add key → JSON. A `.json` file downloads. Treat it like a password.
4. Open the JSON, copy the `client_email` value, and **share the Sheet with that
   email as Editor**.

## 3. Add GitHub secrets

Repo → Settings → Secrets and variables → Actions → New repository secret:

- `GOOGLE_CREDENTIALS`: paste the **entire** contents of the JSON key file
- `SHEET_ID`: the Sheet ID from step 2

Then delete the downloaded key file from your computer (or store it in a password manager).

## 4. First run

Actions tab → `refresh-data` → Run workflow. When it's green, the Sheet should
have four worksheets: `monthly_by_product`, `top_issues_12m`, `by_state_12m`, `run_log`.
Run it manually two or three times (and let a scheduled run happen) before you
showcase the green history.

## 5. Build the Looker Studio dashboard

1. Looker Studio → Create → Report → Add data → Google Sheets. Add **each worksheet
   as its own data source**.
2. Check field types: `month` should be a Date, `*_pct` fields should be Percent,
   `state` can be set to a Geo → Region type for the map.
3. Suggested layout:
   - Scorecards: complaints in last full month, timely-response %, relief %
   - Time series: complaints by month, broken down by product
   - Bar chart: top issues, with a product drop-down filter
   - Map or bar: complaints by state (last 12 months)
   - Footer: "Data last refreshed" (from `run_log`), source credit, and the caveat that
     counts are not adjusted for company size or population
4. Share → set to "Anyone with the link can view". Test the link in a private window.
   Remember: sharing a report doesn't automatically share its data source, so check
   the data credentials setting.
5. Look at the report's data freshness setting so the dashboard re-reads the Sheet
   at a sensible interval.

## 6. Before you show it to anyone

- Add 2–3 screenshots and a 90-second screen recording to `docs/`
- Fill in the live link and the "hours saved" line in the README
- Confirm the data source credit and caveats are on the dashboard
- Keep the repo active: GitHub may switch off scheduled workflows in public repos
  after a long stretch with no activity, so check the Actions tab now and then
