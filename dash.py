"""Dashboard data: market health, action list, setup score, warnings."""
import pandas as pd, yfinance as yf

def results_date(sym):
    try:
        d = [x for x in yf.Ticker(sym + ".NS").calendar.get("Earnings Date", []) if x >= pd.Timestamp.today().date()]
        return str(d[0]) if d else ""
    except Exception: return ""

def run(inp, daily, store, results, sectors, push, send):
    n500 = yf.download("^CRSLDX", period="2y", progress=False, auto_adjust=True)["Close"].squeeze().dropna()
    above = lambda n: round(100 * pd.Series([d.Close.iloc[-1] > d.Close.iloc[-n:].mean()
                                             for d in daily.values() if len(d) >= n]).mean())
    ma50, ma200, last = n500.iloc[-50:].mean(), n500.iloc[-200:].mean(), n500.iloc[-1]
    health = "Bullish" if last > ma50 > ma200 else "Weak" if last < ma200 else "Caution"
    market = [["Key", "Value"], ["Market", health], ["Nifty500", round(float(last), 1)],
              ["Above_50DMA_pct", above(50)], ["Above_200DMA_pct", above(200)], ["Data_date", str(store.date.max().date())]]

    r3 = pd.Series({s: d.Close.iloc[-1] / d.Close.iloc[-64] - 1 for s, d in daily.items() if len(d) > 63}, dtype=float)
    rank = r3.rank(pct=True)
    index3 = float(n500.iloc[-1] / n500.iloc[-64] - 1)
    ind = __import__("extras").index_list("niftytotalmarket_")
    phase = {r[0]: r[5] for r in sectors or []}

    picks = {}
    for mode, rows in results.items():
        for r in rows:
            if r["Signal"] != "Watchlist":
                picks.setdefault(r["Symbol"], (f"{mode} {r['Signal']}", r.get("Pivot", r.get("Ceiling")), r["Stop"]))
    for a in inp.get("alerts", []):
        try: picks[str(a["stock"]).strip().upper()] = ("My Alerts", float(a["entry"]), float(a["sl"]))
        except (ValueError, TypeError): pass

    out = []
    for sym, (source, entry, stop) in picks.items():
        g = store[store.symbol == sym].sort_values("date")
        if len(g) < 60 or not entry: continue
        c, v = g.Close, g.Volume
        close, prev = float(c.iloc[-1]), float(c.iloc[-2])
        dist = (close / entry - 1) * 100
        avg = v.iloc[-51:-1].mean()
        volx = round(float(v.iloc[-1] / avg), 2) if avg else 0
        dry = bool(v.iloc[-11:-1].mean() < 0.8 * avg)
        action = ("Stoploss hit" if close < stop else "Triggered" if close > entry and prev <= entry
                  else "Above entry" if close > entry else "Failed breakout" if (c.iloc[-6:-1] > entry).any()
                  else "Near entry" if dist >= -3 else "Waiting")
        warn = []
        if dist > 5: warn.append(f"Extended {dist:.0f}%")
        gap = (float(g.Open.iloc[-1]) / prev - 1) * 100
        if gap >= 3: warn.append(f"Gap up {gap:.0f}%")
        ph = phase.get(ind.get(sym), "")
        rs = round((float(r3.get(sym, index3)) - index3) * 100, 1)
        score = (40 * float(rank.get(sym, 0.5)) + {"Leading": 20, "Improving": 15, "Weakening": 8}.get(ph, 0)
                 + (15 if abs(dist) <= 3 else 8 if abs(dist) <= 6 else 0)
                 + (15 if (dist > 0 and volx >= 1.5) or (dist <= 0 and dry) else 5)
                 + (10 if close > c.iloc[-50:].mean() > c.iloc[-200:].mean() else 0)
                 - (15 if dist > 5 else 0))
        out.append([sym, source, action, max(0, round(score)), round(close, 2), round(float(entry), 2),
                    round(float(stop), 2), round(dist, 1), rs, volx, "Yes" if dry else "No",
                    ", ".join(warn), ind.get(sym, ""), ph, ""])
    out.sort(key=lambda r: -r[3])
    for r in [r for r in out if r[2] != "Waiting"][:40]: r[14] = results_date(r[0])
    head = ["Symbol", "Source", "Action", "Score", "Close", "Entry", "Stop", "Dist_pct", "RS_vs_N500_3M",
            "VolX", "Vol_dry", "Warnings", "Sector", "Phase", "Results_date"]
    push({"Dash Data": [head] + out, "Dash Market": market})
    act = [r for r in out if r[2] in ("Triggered", "Near entry", "Failed breakout", "Stoploss hit")
           and (r[1] == "My Alerts" or r[3] >= 70)][:20]
    send(f"<b>Daily action</b> | Market: {health}\n" + ("\n".join(
        f"{r[0]}: {r[2]} @ {r[4]} (score {r[3]}) {r[11]}" for r in act) or "Nothing to act on."))
