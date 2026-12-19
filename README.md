# VCP Screener v1.1 (NSE, Core lane) - free setup

Data: NSE bhavcopy (primary) > BSE bhavcopy (secondary) > Yahoo Finance (backup, also seeds 2 years of history on first run).
Output: Google Sheet (via Apps Script web link, no Google Cloud) + Telegram. Runs free on GitHub Actions.

Secrets needed in GitHub: SHEET_URL, SHEET_SECRET, TG_TOKEN, TG_CHAT_ID.

Schedule: Mon-Fri 19:00 IST (daily scan); weekly scan also runs on Fridays.

Notes
- NSE sometimes blocks cloud servers. If so, the scanner falls back to BSE, then Yahoo, automatically.
- Splits/bonuses are detected from NSE's previous-close field and that stock's history is re-fetched from Yahoo.
- History is cached by GitHub. If the cache is lost, the next run re-seeds it from Yahoo.
- Settings are in CFG / TF at the top of vcp_scanner.py.
- Not yet included: IPO, Radar and Early Stage 2 lanes, ASM/GSM exclusion, base counting, config tab.
