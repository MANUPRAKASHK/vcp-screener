"""My Alerts, Top 25 by cap size, sector strength, surveillance flag."""
import os, io, json, requests, pandas as pd, yfinance as yf

H = {"User-Agent": "Mozilla/5.0"}
IDX = "https://nsearchives.nseindia.com/content/indices/ind_{}list.csv"

def nse_csv(url):
    """Use a copy saved in the repository if present (NSE blocks cloud servers)."""
    name = url.rsplit("/", 1)[-1]
    if os.path.exists(name): df = pd.read_csv(name)
    else:
        t = requests.get(url, headers=H, timeout=30); t.raise_for_status()
        df = pd.read_csv(io.StringIO(t.text))
    df.columns = [c.strip() for c in df.columns]
    return df

def sheet(action, **data):
    url = os.getenv("SHEET_URL")
    if not url: return {}
    body = dict(secret=os.getenv("SHEET_SECRET"), action=action, **data)
    r = requests.post(url, data=json.dumps(body), headers={"Content-Type": "text/plain"}, timeout=120)
    return r.json()

def apply_settings(inp, cfg):
    for k, v in inp.get("settings", {}).items():
        try: cfg[k] = int(float(v)) if k in ("TOP_N", "UNIVERSE_SIZE") else float(v)
        except ValueError: print("Bad setting ignored:", k, v)

def index_list(name):
    try:
        return nse_csv(IDX.format(name)).set_index("Symbol")["Industry"].to_dict()
    except Exception as e:
        print("Index list unavailable:", name, e); return {}

def stocks_only(symbols):
    """Drop ETFs and liquid funds. NSE's equity list does not include them."""
    out = [s for s in symbols if not (s.endswith(("BEES", "ETF")) or s.startswith("LIQUID"))]
    try:
        listed = set(nse_csv("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv")["SYMBOL"].str.strip())
        out = [s for s in out if s in listed]
    except Exception as e:
        print("Equity list unavailable, filtering ETFs by name only:", e)
    return out

def surveillance():
    """Best effort: NSE often blocks cloud servers. None means unknown."""
    try:
        s = requests.Session(); s.headers.update(H)
        s.get("https://www.nseindia.com", timeout=20)
        out = {}
        for kind in ("ASM", "GSM"):
            j = s.get(f"https://www.nseindia.com/api/report{kind}", timeout=20).json()
            stack = [j]
            while stack:
                x = stack.pop()
                if isinstance(x, list): stack += x
                elif isinstance(x, dict):
                    if "symbol" in x: out[x["symbol"]] = kind
                    stack += [v for v in x.values() if isinstance(v, (list, dict))]
        return out or None
    except Exception as e:
        print("ASM/GSM unavailable:", e); return None

def mcap_cr(sym):
    try: return round(yf.Ticker(sym + ".NS").fast_info["marketCap"] / 1e7)
    except Exception: return None

def top_list(results, daily, cfg):
    large, mid, small, total = (index_list(n) for n in
        ("nifty100", "niftymidcap150", "niftysmallcap250", "niftytotalmarket_"))
    rets = pd.Series({s: d.Close.iloc[-1] / d.Close.iloc[-127] - 1 for s, d in daily.items() if len(d) > 127}, dtype=float)
    sec = rets.groupby(rets.index.map(lambda s: total.get(s))).median()
    sec_rank = sec.rank(ascending=False).astype(int).to_dict()
    flags = surveillance()
    best = {}
    order = {"Breakout": 0, "Setup": 1, "Near Pivot": 1, "Retest": 2}
    for mode, rows in results.items():
        for r in rows:
            if r["Signal"] not in order: continue
            s = r["Symbol"]
            vol = r.get("Breakout_VolX", r.get("BO_VolX")) or 0
            score = r["RS_Rank"] + 5 * min(vol, 3) - 2 * r["Risk_pct"]
            key = (order[r["Signal"]], -score)
            if s not in best or key < best[s][0]:
                best[s] = (key, mode, r, vol)
    out, count = [], {}
    for s, (key, mode, r, vol) in sorted(best.items(), key=lambda x: x[1][0]):
        if not (large or mid or small): cap = "Unclassified"
        else: cap = "Large" if s in large else "Mid" if s in mid else "Small" if s in small else "Micro"
        if cap == "Large" or count.get(cap, 0) >= cfg.get("TOP_N", 25): continue
        if flags and s in flags: continue
        m = mcap_cr(s)
        if m is not None and m < cfg.get("MIN_MCAP_CR", 100): continue
        count[cap] = count.get(cap, 0) + 1
        ind = total.get(s)
        out.append([s, cap, f"{mode} {r['Signal']}", r["Close"], r.get("Pivot", r.get("Ceiling")), r["Stop"],
                    r["Risk_pct"], r["RS_Rank"], vol, ind or "", sec_rank.get(ind, ""),
                    "Unknown" if flags is None else "Clear", m or "", False])
    out.sort(key=lambda x: ["Mid", "Small", "Micro", "Unclassified"].index(x[1]))
    head = ["Symbol", "Cap", "Signal", "Close", "Entry", "Stop", "Risk_pct", "RS_Rank", "VolX",
            "Sector", "Sector_Rank", "ASM_GSM", "MCap_Cr", "Track"]
    return [head] + out

def mark(bar, entry, sl):
    if bar is None: return "⬜"
    if bar.Close < sl: return "❌"
    if bar.Close > entry: return "✅"
    if bar.Low <= sl: return "🟠"
    if bar.High >= entry: return "🟡"
    return "⬜"

def bars(d):
    """Last completed daily, weekly and monthly bar."""
    last = d.index[-1]
    nxt = last + pd.offsets.BDay(1)
    agg = dict(Open="first", High="max", Low="min", Close="last")
    w = d.resample("W-FRI").agg(agg).dropna()
    m = d.groupby(d.index.to_period("M")).agg(agg)
    today = pd.Timestamp.utcnow().tz_localize(None) + pd.Timedelta(hours=5.5)
    if w.index[-1] > last and today.weekday() < 5: w = w.iloc[:-1]
    if nxt.month == last.month and today.month == last.month: m = m.iloc[:-1]
    return d.iloc[-1], (w.iloc[-1] if len(w) else None), (m.iloc[-1] if len(m) else None)

def my_alerts(rows, store, passing, send):
    updates, log, msgs = [], [], []
    for row in rows:
        sym = str(row["stock"]).strip().upper()
        try: entry, sl = float(row["entry"]), float(row["sl"])
        except (ValueError, TypeError): continue
        g = store[store.symbol == sym]
        if g.empty:
            updates.append(dict(row=row["row"], stock=row["stock"], values=["", "", "", "", "", "", "No data"]))
            continue
        d = g.set_index(pd.DatetimeIndex(g.date)).sort_index()
        marks = [mark(b, entry, sl) for b in bars(d)]
        # an old week or month below SL no longer matters if price is now above it
        now = d.Close.iloc[-1]
        marks = [marks[0]] + ["⬜" if x in ("❌", "🟠") and now > sl else x for x in marks[1:]]
        avg = d.Volume.iloc[-21:-1].mean()
        volx = round(float(d.Volume.iloc[-1] / avg), 2) if avg else ""
        close = round(float(d.Close.iloc[-1]), 2)
        confirmed = [n for n, x in zip(("Daily", "Weekly", "Monthly"), marks) if x == "✅"]
        status = ("Stoploss hit" if marks[0] == "❌" else "Stoploss touched" if marks[0] == "🟠"
                  else f"{confirmed[-1]} entry confirmed" if confirmed
                  else "Entry touched" if marks[0] == "🟡" else "Waiting")
        updates.append(dict(row=row["row"], stock=row["stock"],
                            values=marks + [close, volx, "Yes" if sym in passing else "No", status]))
        for name, old, new in zip(("Daily", "Weekly", "Monthly"), row["marks"], marks):
            if new != old and new != "⬜":
                what = {"✅": f"closed above entry {entry}", "🟡": f"touched entry {entry}",
                        "❌": f"closed below SL {sl}", "🟠": f"touched SL {sl}"}[new]
                msgs.append(f"{new} <b>{sym}</b> {name}: {what} | close {close} | vol {volx}x")
                log.append([str(d.index[-1].date()), sym, name, what, close, volx])
    if msgs: send("<b>My Alerts</b>\n" + "\n".join(msgs))
    sheet("write", updates=updates, log=log)

def sector_tab(daily, push, send):
    ind = index_list("niftytotalmarket_")
    def roc(n, back=0):
        return pd.Series({s: (d.Close.iloc[-1-back] / d.Close.iloc[-1-back-n] - 1) * 100
                          for s, d in daily.items() if s in ind and len(d) > n + back}, dtype=float)
    r4, r13, prev = roc(20), roc(63), roc(20, 5)
    if r4.empty: return
    g = lambda x: x.groupby(x.index.map(ind.get)).median()
    a, b, c = g(r4), g(r13), g(prev)
    market = r4.median()
    rows = []
    for sec in a.sort_values(ascending=False).index:
        x, y, chg = a[sec], b.get(sec, 0), a[sec] - c.get(sec, a[sec])
        phase = ("Leading" if x > 0 and y > 0 and chg >= 0 else "Improving" if x > 0 and y <= 0
                 else "Weakening" if y > 0 else "Lagging")
        best = r4[r4.index.map(ind.get) == sec].nlargest(3).index
        rows.append([sec, round(x, 1), round(y, 1), round(chg, 1), round(x - market, 1), phase, ", ".join(best)])
    push({"Sector Rotation": [["Sector", "ROC_4W", "ROC_13W", "Change_1W", "Vs_Market", "Phase", "Top_3"]] + rows})
    if pd.Timestamp.utcnow().weekday() >= 5:
        send("<b>Top sectors (4W ROC)</b>\n" + "\n".join(f"{r[0]}: {r[1]}% ({r[5]})" for r in rows[:5]))
    return rows

def performance(old, results, store, push):
    rows = [r[:5] for r in old if r and r[0]]
    px = {s: g.set_index(pd.DatetimeIndex(g.date)).sort_index() for s, g in store.groupby("symbol")}
    today = store.date.max()
    for mode, found in results.items():
        for r in found:
            if r["Signal"] != "Breakout": continue
            if any(x[1] == r["Symbol"] and x[2] == mode and (today - pd.Timestamp(x[0])).days < 30 for x in rows):
                continue
            rows.append([str(today.date()), r["Symbol"], mode, r["Close"], r["Stop"]])
    if not rows: return
    out, stats = [], {}
    for date, sym, mode, close, stop in rows:
        d = px.get(sym)
        after = d[d.index > pd.Timestamp(date)] if d is not None else []
        pct = lambda v: round((v / float(close) - 1) * 100, 1)
        rets = [pct(after.Close.iloc[n-1]) if len(after) >= n else "" for n in (5, 20, 60)]
        now = pct(after.Close.iloc[-1]) if len(after) else ""
        hit = "Yes" if len(after) and (after.Low <= float(stop)).any() else "No"
        out.append([date, sym, mode, close, stop, len(after)] + rets + [now, hit])
        stats.setdefault(mode, []).append((rets[1], hit))
    summary = []
    for mode, v in stats.items():
        done = [x for x, _ in v if x != ""]
        summary.append([mode, len(v), len(done),
                        round(100 * sum(x > 0 for x in done) / len(done)) if done else "",
                        round(sum(done) / len(done), 1) if done else "",
                        round(100 * sum(h == "Yes" for _, h in v) / len(v))])
    push({"Performance": [["Date", "Symbol", "Setup", "Close", "Stop", "Days", "Ret_5d", "Ret_20d",
                           "Ret_60d", "Now_pct", "Stop_hit"]] + out,
          "Performance Summary": [["Setup", "Signals", "Completed_20d", "Win_pct_20d",
                                   "Avg_ret_20d", "Stop_hit_pct"]] + summary})
