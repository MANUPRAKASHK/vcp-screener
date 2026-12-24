name: VCP Scan
on:
  schedule:
    - cron: "30 13 * * 1-6"   # 19:00 IST Mon-Sat (Saturday also runs the weekly scan)
  workflow_dispatch:
    inputs:
      force_weekly:
        description: "Run weekly scan too (true/false)"
        default: "false"
      asof_date:
        description: "Optional replay date YYYY-MM-DD (leave empty for a normal scan)"
        default: ""
jobs:
  scan:
    runs-on: ubuntu-latest
    timeout-minutes: 90
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.11" }
      - uses: actions/cache@v4
        with:
          path: history.csv.gz
          key: hist-${{ github.run_id }}
          restore-keys: hist-
      - run: pip install -r requirements.txt
      - run: python vcp_scanner.py ${{ github.event.inputs.force_weekly == 'true' && '--force-weekly' || '' }} ${{ github.event.inputs.asof_date && format('--asof {0}', github.event.inputs.asof_date) || '' }}
        env:
          SHEET_URL: ${{ secrets.SHEET_URL }}
          SHEET_SECRET: ${{ secrets.SHEET_SECRET }}
          TG_TOKEN: ${{ secrets.TG_TOKEN }}
          TG_CHAT_ID: ${{ secrets.TG_CHAT_ID }}

