"""VCP screener for NSE (Core lane, v1). Daily + weekly scans -> Google Sheet + Telegram."""
import os, sys, json, time, io, datetime as dt
import numpy as np, pandas as pd, requests, yfinance as yf
import extras, dash

# ---------------- CONFIG ----------------
CFG = dict(
    UNIVERSE_SIZE=1200, MIN_PRICE=20, MIN_TURNOVER_CR=1.0,
    RS_MIN_RANK=70,            # top 30% by 6-month return
    MAX_LAST_DEPTH=0.10, MAX_BASE_DEPTH=0.35, MIN_CONTRACTIONS=2, MAX_CONTRACTIONS=5,
    NEAR_PIVOT_PCT=0.05, MAX_ABOVE_PIVOT=0.05, BREAKOUT_VOL_X=1.5,
    STOP_CAP=0.08, TARGET=0.20, MAX_RUN=0.25,
)
TF = {
    "daily":  dict(ma=(50, 150, 200), yr=252, slope=21, vs=10, vl=50, rs=126, base_win=120,
                   base_min=15, base_max=150, zz=0.03, ext=0.25, run_n=15),
    "weekly": dict(ma=(10, 30, 40), yr=52, slope=4, vs=4, vl=10, rs=26, base_win=40,
                   base_min=7, base_max=40, zz=0.05, ext=0.40, run_n=3),
}
ORDER = {"Breakout": 0, "Near Pivot": 1, "Weak Breakout": 2, "Breakout (mkt weak)": 3, "Watchlist": 4}
HDR = {"User-Agent": "Mozilla/5.0"}

# ---------------- DATA (NSE -> BSE -> Yahoo backup) ----------------
STORE = "history.csv.gz"
COLS = ["symbol", "date", "Open", "High", "Low", "Close", "Volume"]
SESSION = requests.Session(); SESSION.headers.update(HDR)

def _num(s):
    return pd.to_numeric(s.astype(str).str.strip().replace("-", np.nan), errors="coerce")

def _get(url):
    try:
        r = SESSION.get(url, timeout=30)
        return r.text if r.status_code == 200 and len(r.text) > 1000 else None
    except Exception:
        return None

def nse_bhav(d):
    t = _get(f"https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{d:%d%m%Y}.csv")
    if not t: return None
    df = pd.read_csv(io.StringIO(t)); df.columns = [c.strip() for c in df.columns]
    df = df[df["SERIES"].str.strip() == "EQ"]
    out = pd.DataFrame({"symbol": df["SYMBOL"].str.strip(), "date": pd.Timestamp(d),
        "Open": _num(df["OPEN_PRICE"]), "High": _num(df["HIGH_PRICE"]), "Low": _num(df["LOW_PRICE"]),
        "Close": _num(df["CLOSE_PRICE"]), "Volume": _num(df["TTL_TRD_QNTY"]), "prev": _num(df["PREV_CLOSE"])})
    return out.dropna(subset=["Close", "Volume"])

def bse_bhav(d):  # best-effort secondary source (format can change)
    t = _get(f"https://www.bseindia.com/download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{d:%Y%m%d}_F_0000.CSV")
    if not t: return None
    try:
        df = pd.read_csv(io.StringIO(t)); df.columns = [c.strip() for c in df.columns]
        out = pd.DataFrame({"symbol": df["TckrSymb"].astype(str).str.strip(), "date": pd.Timestamp(d),
            "Open": _num(df["OpnPric"]), "High": _num(df["HghPric"]), "Low": _num(df["LwPric"]),
            "Close": _num(df["ClsPric"]), "Volume": _num(df["TtlTradgVol"]), "prev": _num(df["PrvsClsgPric"])})
        return out.dropna(subset=["Close", "Volume"])
    except Exception:
        return None

def download(symbols, period="2y", batch=100):
    """Yahoo (backup + history seeding). Split-adjusted, not dividend-adjusted, to match NSE prices."""
    out = {}
    for i in range(0, len(symbols), batch):
        chunk = [s + ".NS" for s in symbols[i:i + batch]]
        try:
            df = yf.download(chunk, period=period, interval="1d", group_by="ticker",
                             auto_adjust=False, threads=True, progress=False)
        except Exception as e:
            print("yahoo batch failed", i, e); continue
        for t in chunk:
            try:
                d = df[t].dropna(subset=["Close"])
                if len(d): out[t[:-3]] = d[["Open", "High", "Low", "Close", "Volume"]]
            except Exception:
                pass
        print(f"yahoo {min(i + batch, len(symbols))}/{len(symbols)}"); time.sleep(1)
    return out

def to_long(data):
    parts = []
    for s, d in data.items():
        x = d.copy(); x["symbol"] = s
        x["date"] = pd.to_datetime(x.index).tz_localize(None).normalize()
        parts.append(x.reset_index(drop=True))
    return pd.concat(parts)[COLS] if parts else pd.DataFrame(columns=COLS)

def bootstrap_symbols(today):
    for k in range(0, 10):
        d = today - dt.timedelta(days=k)
        if d.weekday() < 5:
            df = nse_bhav(d)
            if df is not None: return df.symbol.tolist()
    t = _get("https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv")
    if t:
        df = pd.read_csv(io.StringIO(t)); df.columns = [c.strip() for c in df.columns]
        return df[df["SERIES"].str.strip() == "EQ"]["SYMBOL"].str.strip().tolist()
    raise SystemExit("Could not reach NSE to get the stock list. Re-run later.")

def build_universe(store):
    mx = store.date.max()
    r = store[store.date >= mx - pd.Timedelta(days=185)].copy()
    r["tv"] = r.Close * r.Volume
    g = r.sort_values("date").groupby("symbol").agg(tv=("tv", "mean"), n=("Close", "size"),
                                                    px=("Close", "last"), last=("date", "max"))
    g = g[(g.n >= 100) & (g.px >= CFG["MIN_PRICE"]) & (g.tv / 1e7 >= CFG["MIN_TURNOVER_CR"])
          & (g["last"] >= mx - pd.Timedelta(days=5))].sort_values("tv", ascending=False)
    return extras.stocks_only(g.index.tolist())[:CFG["UNIVERSE_SIZE"]]

def refresh_history():
    today = (dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)).date()
    if os.path.exists(STORE):
        store = fix_dates(pd.read_csv(STORE))
    else:
        print("No saved history: seeding 2 years from Yahoo (one-time, ~15 min)")
        store = to_long(download(bootstrap_symbols(today), "2y"))
    last = store.date.max().date()
    lastclose = store.sort_values("date").groupby("symbol")["Close"].last()
    known, new, failed, refresh = set(lastclose.index), [], [], set()
    d = last + dt.timedelta(days=1)
    while d <= today:
        if d.weekday() < 5:
            day, src = nse_bhav(d), "NSE"
            if day is None:
                day, src = bse_bhav(d), "BSE"
                if day is not None: day = day[day.symbol.isin(known)]
            if day is None or day.empty:
                failed.append(d)
            else:
                print(d, src, len(day), "stocks")
                chg = (day.prev / day.symbol.map(lastclose) - 1).abs()
                refresh |= set(day.symbol[chg > 0.02])      # split / bonus detected
                lastclose = pd.concat([lastclose, day.set_index("symbol")["Close"]])
                lastclose = lastclose[~lastclose.index.duplicated(keep="last")]
                new.append(day[COLS])
        d += dt.timedelta(days=1)
    newdf = pd.concat(new) if new else pd.DataFrame(columns=COLS)
    store = pd.concat([store, newdf])
    if refresh:
        print("Corporate action check, refreshing from Yahoo:", len(refresh), "symbols")
        fresh = to_long(download(sorted(refresh), "2y"))
        keep = newdf[newdf.symbol.isin(refresh)]
        store = pd.concat([store[~store.symbol.isin(refresh)], fresh, keep])
    if failed:  # NSE and BSE both unavailable: Yahoo backup for last few days
        print("NSE/BSE missing for", failed, "- using Yahoo backup")
        syms = build_universe(store)
        fb = to_long(download(syms, "5d"))
        fb = fb[(fb.date > store.date.max()) & (fb.date.dt.weekday < 5)]
        store = pd.concat([store, fb])
    store = fix_dates(store)
    store = store.drop_duplicates(["symbol", "date"], keep="last").sort_values(["symbol", "date"])
    store = store[store.date >= store.date.max() - pd.Timedelta(days=1100)]
    store.to_csv(STORE, index=False, compression="gzip")
    print("History ends", store.date.max().date(), "|", store.symbol.nunique(), "symbols")
    return store

def fix_dates(df):
    """Force a clean date column (handles mixed formats / time zones in the saved file)."""
    df["date"] = pd.to_datetime(df["date"].astype(str).str[:10])
    return df

def to_weekly(d):
    return d.resample("W-FRI").agg({"Open": "first", "High": "max", "Low": "min",
                                    "Close": "last", "Volume": "sum"}).dropna()

def market_regime():
    for t in ("^CRSLDX", "^NSEI"):
        try:
            d = yf.download(t, period="1y", progress=False, auto_adjust=True)
            c = d["Close"].squeeze().dropna()
            if len(c) > 60:
                sma = c.rolling(50).mean()
                return bool(c.iloc[-1] > sma.iloc[-1] and sma.iloc[-1] > sma.iloc[-11]), t
        except Exception:
            continue
    return True, "n/a"

# ---------------- PATTERN LOGIC ----------------
def zigzag(hh, ll, thr):
    piv = [("H", 0, hh[0])]
    d, lo_p, lo_i, hi_p, hi_i = "down", ll[0], 0, hh[0], 0
    for i in range(1, len(hh)):
        if d == "down":
            if ll[i] < lo_p: lo_p, lo_i = ll[i], i
            elif (hh[i] - lo_p) / lo_p >= thr:
                piv.append(("L", lo_i, lo_p)); d, hi_p, hi_i = "up", hh[i], i
        else:
            if hh[i] > hi_p: hi_p, hi_i = hh[i], i
            elif (hi_p - ll[i]) / hi_p >= thr:
                piv.append(("H", hi_i, hi_p)); d, lo_p, lo_i = "down", ll[i], i
    piv.append(("L", lo_i, lo_p) if d == "down" else ("H", hi_i, hi_p))
    return piv

def analyze(df, p):
    n = len(df)
    if n < p["ma"][2] + p["slope"] + 2: return None
    c, h, l, v = (df[k].values.astype(float) for k in ("Close", "High", "Low", "Volume"))
    cs = df["Close"]
    m1, m2, m3 = (cs.rolling(w).mean() for w in p["ma"])
    close = c[-1]
    hi52, lo52 = h[-p["yr"]:].max(), l[-p["yr"]:].min()
    trend = (close > m2.iloc[-1] and close > m3.iloc[-1] and m2.iloc[-1] > m3.iloc[-1]
             and m3.iloc[-1] > m3.iloc[-1 - p["slope"]] and m1.iloc[-1] > m2.iloc[-1]
             and close > m1.iloc[-1] and close >= 1.3 * lo52 and close >= 0.75 * hi52)
    r = dict(close=close, trend=bool(trend), ret=close / c[-1 - p["rs"]] - 1 if n > p["rs"] else np.nan,
             above_ma1=close / m1.iloc[-1] - 1, run=close / c[-1 - p["run_n"]] - 1)
    # pattern on bars BEFORE the latest one
    wh, wl = h[:-1][-p["base_win"]:], l[:-1][-p["base_win"]:]
    bi = int(np.argmax(wh)); base_len = len(wh) - bi
    r.update(pat=False, contractions=0, depths="", last_depth=np.nan, pivot=np.nan, last_low=np.nan,
             base_len=base_len)
    if p["base_min"] <= base_len <= p["base_max"] and len(wh) - bi > 3:
        piv = zigzag(wh[bi:], wl[bi:], p["zz"])
        depths, pairs, k = [], [], 0
        for k in range(len(piv) - 1):
            if piv[k][0] == "H" and piv[k + 1][0] == "L":
                depths.append((piv[k][2] - piv[k + 1][2]) / piv[k][2])
                pairs.append((piv[k][2], piv[k + 1][2]))
        if depths:
            k, cnt = len(depths) - 1, 1
            while k > 0 and depths[k - 1] > depths[k]: cnt += 1; k -= 1
            run = depths[len(depths) - cnt:]
            highs = [x for x in piv if x[0] == "H"]; lows = [x for x in piv if x[0] == "L"]
            rp = pairs[len(pairs) - cnt:]
            rising_lows = all(rp[i + 1][1] >= rp[i][1] * 0.99 for i in range(len(rp) - 1))  # higher lows
            near_top = highs[-1][2] >= 0.90 * wh[bi]   # pivot close to the base high, not a lower-high staircase
            r.update(contractions=cnt, depths=">".join(f"{d*100:.0f}" for d in run), last_depth=depths[-1],
                     pivot=highs[-1][2], last_low=lows[-1][2] if lows else np.nan,
                     pat=bool(CFG["MIN_CONTRACTIONS"] <= cnt <= CFG["MAX_CONTRACTIONS"]
                              and depths[-1] <= CFG["MAX_LAST_DEPTH"]
                              and max(depths) <= CFG["MAX_BASE_DEPTH"] and rising_lows and near_top))
    vs = v[-(p["vs"] + 1):-1].mean(); vl = v[-(p["vl"] + 1):-1].mean()
    r.update(dry=bool(vs < vl), vol_ratio=vs / vl if vl else np.nan, vol_x=v[-1] / vl if vl else np.nan,
             day_pos=(close - l[-1]) / (h[-1] - l[-1]) if h[-1] > l[-1] else 0.5)
    return r

def classify(r, regime_ok):
    if not r["trend"] or r["rs_rank"] < CFG["RS_MIN_RANK"] or not r["pat"]: return None
    if r["above_ma1"] > TFX["ext"] or r["run"] > CFG["MAX_RUN"]: return None
    dist = r["close"] / r["pivot"] - 1
    if dist > CFG["MAX_ABOVE_PIVOT"]: return None
    if dist > 0:
        if r["vol_x"] >= CFG["BREAKOUT_VOL_X"] and r["day_pos"] >= 0.5:
            return "Breakout" if regime_ok else "Breakout (mkt weak)"
        return "Weak Breakout"
    if dist >= -CFG["NEAR_PIVOT_PCT"] and r["dry"]: return "Near Pivot"
    return "Watchlist"

TFX = None
def scan(daily, mode, regime_ok):
    global TFX
    p = TFX = TF[mode]
    res = {}
    for s, d in daily.items():
        d = d if mode == "daily" else to_weekly(d)
        tv = (daily[s].Close * daily[s].Volume).tail(50).mean() / 1e7
        if daily[s].Close.iloc[-1] < CFG["MIN_PRICE"] or tv < CFG["MIN_TURNOVER_CR"]: continue
        try:
            r = analyze(d, p)
        except Exception as e:
            continue
        if r and not np.isnan(r["ret"]): res[s] = r
    if not res: return []
    rets = pd.Series({s: r["ret"] for s, r in res.items()})
    ranks = rets.rank(pct=True) * 100
    rows = []
    for s, r in res.items():
        r["rs_rank"] = ranks[s]
        sig = classify(r, regime_ok)
        if not sig: continue
        entry = max(r["pivot"], r["close"]) if sig != "Watchlist" else r["pivot"]
        stop = r["last_low"] * 0.99 if not np.isnan(r["last_low"]) else entry * (1 - CFG["STOP_CAP"])
        stop = max(stop, entry * (1 - CFG["STOP_CAP"]))
        risk = (entry - stop) / entry
        rows.append(dict(Symbol=s, Signal=sig, Close=round(r["close"], 2), Pivot=round(r["pivot"], 2),
                         Dist_to_Pivot_pct=round((r["close"] / r["pivot"] - 1) * 100, 1),
                         Contractions=r["contractions"], Depths_pct=r["depths"],
                         Last_Depth_pct=round(r["last_depth"] * 100, 1),
                         Vol_10v50=round(r["vol_ratio"], 2), Breakout_VolX=round(r["vol_x"], 2),
                         RS_Rank=round(r["rs_rank"]), Above_MA_pct=round(r["above_ma1"] * 100, 1),
                         Base_Bars=r["base_len"], Stop=round(stop, 2), Risk_pct=round(risk * 100, 1),
                         RR=round(CFG["TARGET"] / risk, 1) if risk > 0 else "",
                         TradingView=f'=HYPERLINK("https://in.tradingview.com/chart/?symbol=NSE:{s}","Open")'))
    rows.sort(key=lambda x: (ORDER[x["Signal"]], -x["RS_Rank"]))
    return rows

# ---------------- BASE BREAKOUT LANE (weekly only, own sheet tab) ----------------
BB = dict(MIN_WEEKS=20, MAX_WEEKS=80, TOUCH_TOL=0.03, MIN_GAP=6, MIN_TOUCHES=2, MIN_DEPTH=0.08,
          MAX_DEPTH=0.40, SETUP_PCT=0.05, FORMING_PCT=0.10, MAX_ABOVE=0.12, RECENT=3,
          VOL_X=1.5, STOP_CAP=0.12, TARGET=0.30,
          CEILING_MODE="high",      # "high" = ceiling from weekly highs (wicks count); "close" = from weekly closes
          SPIKE_CLOSE_TOL=0.05)     # "high" mode: a week only sets the ceiling if it closed within 5% of the top close
ORDER_BB = {"Breakout": 0, "Breakout (mkt weak)": 1, "Setup": 2, "Retest": 3, "Weak Breakout": 4, "Forming": 5}

def analyze_base(w):
    """Long flat/cup base on weekly bars: ceiling touched 2+ times, then Setup / Breakout / Retest."""
    n = len(w)
    if n < 60: return None
    c, h, l, v = (w[k].values.astype(float) for k in ("Close", "High", "Low", "Volume"))
    cs = w["Close"]; m30 = cs.rolling(30).mean(); m40 = cs.rolling(40).mean()
    close = c[-1]
    # Stage filter (relaxed): above 30w and 40w averages, 40w flat or rising
    if not (close > m30.iloc[-1] and close > m40.iloc[-1] and m40.iloc[-1] >= m40.iloc[-5] * 0.99): return None
    R = BB["RECENT"]; end = n - R; start = max(0, end - BB["MAX_WEEKS"])
    cw, hw = c[start:end], h[start:end]
    if BB["CEILING_MODE"] == "high":                 # ceiling = highest weekly HIGH, ignoring one-off spikes
        ceil = hw[cw >= cw.max() * (1 - BB["SPIKE_CLOSE_TOL"])].max()
    else:                                            # ceiling = highest weekly CLOSE
        ceil = cw.max()
    if ceil < 0.65 * h[-52:].max(): return None      # base must sit near the yearly high zone
    touches = []
    for i in np.where(h[start:end] >= ceil * (1 - BB["TOUCH_TOL"]))[0]:
        if not touches or i - touches[-1] >= BB["MIN_GAP"]: touches.append(int(i))
    if len(touches) < BB["MIN_TOUCHES"]: return None
    t0 = start + touches[0]
    base_len = n - t0
    if not (BB["MIN_WEEKS"] <= base_len <= BB["MAX_WEEKS"] + R): return None
    depth = (ceil - l[t0:].min()) / ceil
    if not (BB["MIN_DEPTH"] <= depth <= BB["MAX_DEPTH"]): return None
    above = [i for i in range(n - R, n) if c[i] > ceil]
    wks, volx = "", ""
    if close > ceil:
        if close / ceil - 1 > BB["MAX_ABOVE"]: return None          # too extended
        i0 = above[0]
        vavg = v[max(0, i0 - 10):i0].mean()
        volx = round(v[i0] / vavg, 2) if vavg else ""
        pos = (c[i0] - l[i0]) / (h[i0] - l[i0]) if h[i0] > l[i0] else 0.5
        status = "Breakout" if (volx != "" and volx >= BB["VOL_X"] and pos >= 0.5) else "Weak Breakout"
        wks = n - 1 - i0
    else:
        d = 1 - close / ceil
        if above: status = "Retest" if d <= BB["SETUP_PCT"] else None
        elif d <= BB["SETUP_PCT"]: status = "Setup"
        elif d <= BB["FORMING_PCT"]: status = "Forming"
        else: status = None
        if status is None: return None
    return dict(status=status, close=close, ceil=ceil, touches=len(touches), base_len=base_len, depth=depth,
                tight=(h[-8:].max() - l[-8:].min()) / ceil, wks=wks, volx=volx,
                dry="Yes" if v[-4:].mean() < v[-14:-4].mean() else "No",
                stage="Stage 2" if (m30.iloc[-1] > m40.iloc[-1] and m40.iloc[-1] > m40.iloc[-5]) else "Stage 1>2",
                low8=l[-8:].min(), ret=close / c[-27] - 1)

def scan_base(daily, regime_ok):
    found, rets = {}, {}
    for s, d in daily.items():
        if d.Close.iloc[-1] < CFG["MIN_PRICE"] or (d.Close * d.Volume).tail(50).mean() / 1e7 < CFG["MIN_TURNOVER_CR"]:
            continue
        try:
            w = to_weekly(d)
            if len(w) > 27: rets[s] = w.Close.iloc[-1] / w.Close.iloc[-27] - 1
            r = analyze_base(w)
        except Exception:
            continue
        if r: found[s] = r
    ranks = pd.Series(rets).rank(pct=True) * 100 if rets else pd.Series(dtype=float)
    rows = []
    for s, r in found.items():
        sig = r["status"]
        if sig == "Breakout" and not regime_ok: sig = "Breakout (mkt weak)"
        entry = max(r["close"], r["ceil"]) if sig != "Setup" and sig != "Forming" else r["ceil"]
        stop = max(r["low8"] * 0.99, entry * (1 - BB["STOP_CAP"]))
        if stop >= entry: stop = entry * (1 - BB["STOP_CAP"])
        risk = (entry - stop) / entry
        rows.append(dict(Symbol=s, Signal=sig, Close=round(r["close"], 2), Ceiling=round(r["ceil"], 2),
                         Dist_to_Ceiling_pct=round((r["close"] / r["ceil"] - 1) * 100, 1),
                         Touches=r["touches"], Base_Weeks=r["base_len"], Depth_pct=round(r["depth"] * 100, 1),
                         Tight_8w_pct=round(r["tight"] * 100, 1), Wks_Since_BO=r["wks"], BO_VolX=r["volx"],
                         Vol_Dry=r["dry"], Stage=r["stage"], RS_Rank=round(ranks.get(s, 0)),
                         Stop=round(stop, 2), Risk_pct=round(risk * 100, 1),
                         RR=round(BB["TARGET"] / risk, 1) if risk > 0 else "",
                         TradingView=f'=HYPERLINK("https://in.tradingview.com/chart/?symbol=NSE:{s}","Open")'))
    rows.sort(key=lambda x: (ORDER_BB[x["Signal"]], -x["RS_Rank"]))
    return rows

# ---------------- OUTPUT (Apps Script web link + Telegram) ----------------
def clean(v):
    if isinstance(v, (np.floating, float)): return None if np.isnan(v) else float(v)
    if isinstance(v, np.integer): return int(v)
    return v

def table(rows):
    if not rows: return [["No signals today"]]
    cols = [c for c in rows[0] if c not in ("Symbol", "RR")]
    return [["Symbol", "Track"] + cols] + [[r["Symbol"], False] + [clean(r[c]) for c in cols] for r in rows]

def dashboard(results, regime_ok, idx, data_date):
    now = dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)
    vals = [["VCP Dashboard", ""], ["Last run (IST)", now.strftime("%Y-%m-%d %H:%M")],
            ["Data up to", str(data_date)],
            ["Market regime", ("BULLISH" if regime_ok else "WEAK") + f" ({idx})"], [""],
            ["Signal", "Daily", "Weekly"]]
    for sig in ORDER:
        vals.append([sig] + [sum(1 for r in results.get(m, []) if r["Signal"] == sig) if m in results else "-"
                             for m in ("daily", "weekly")])
    if "base" in results:
        vals += [[""], ["Base Breakout (weekly)", "Count"]]
        for sig in ORDER_BB: vals.append([sig, sum(1 for r in results["base"] if r["Signal"] == sig)])
    return vals

def push_to_sheet(tabs):
    url, secret = os.getenv("SHEET_URL"), os.getenv("SHEET_SECRET")
    if not url: print("SHEET_URL not set, skipping Sheet"); return
    r = requests.post(url, data=json.dumps({"secret": secret, "tabs": tabs}),
                      headers={"Content-Type": "text/plain"}, timeout=120)
    print("Sheet response:", r.text[:200])

def tg_send(text):
    tok, chat = os.getenv("TG_TOKEN"), os.getenv("TG_CHAT_ID")
    if not tok or not chat: print(text); return
    chunk = ""
    for line in text.split("\n") + [None]:
        if line is None or len(chunk) + len(line) > 3800:
            requests.post(f"https://api.telegram.org/bot{tok}/sendMessage",
                          json=dict(chat_id=chat, text=chunk, parse_mode="HTML", disable_web_page_preview=True))
            chunk = ""
        if line is not None: chunk += line + "\n"

def telegram_report(results, regime_ok, idx):
    lines = [f"<b>VCP Scan</b> | Market: {'🟢 Bullish' if regime_ok else '🔴 Weak'} ({idx})"]
    for mode in ("daily", "weekly"):
        rows = results.get(mode)
        if rows is None: continue
        for sig, icon in (("Breakout", "🚀"), ("Near Pivot", "🎯")):
            sel = [r for r in rows if r["Signal"] == sig]
            if not sel: continue
            lines.append(f"\n{icon} <b>{mode.upper()} {sig}</b> ({len(sel)})")
            for r in sel[:25]:
                url = f"https://in.tradingview.com/chart/?symbol=NSE:{r['Symbol']}"
                lines.append(f"<a href=\"{url}\">{r['Symbol']}</a> ₹{r['Close']} | pivot {r['Pivot']} | "
                             f"SL {r['Stop']} ({r['Risk_pct']}%) | RS {r['RS_Rank']}")
        wl = sum(1 for r in rows if r["Signal"] == "Watchlist")
        lines.append(f"{mode.upper()} watchlist: {wl} (see Sheet)")
    base = results.get("base")
    if base is not None:
        for sig, icon in (("Breakout", "🚀"), ("Setup", "🎯"), ("Retest", "🔁")):
            sel = [r for r in base if r["Signal"] == sig]
            if not sel: continue
            lines.append(f"\n{icon} <b>BASE BREAKOUT: {sig}</b> ({len(sel)})")
            for r in sel[:25]:
                url = f"https://in.tradingview.com/chart/?symbol=NSE:{r['Symbol']}"
                lines.append(f"<a href=\"{url}\">{r['Symbol']}</a> ₹{r['Close']} | ceiling {r['Ceiling']} "
                             f"({r['Dist_to_Ceiling_pct']}%) | {r['Base_Weeks']}w base | SL {r['Stop']} ({r['Risk_pct']}%)")
        lines.append(f"BASE lane forming: {sum(1 for r in base if r['Signal'] == 'Forming')} (see Sheet)")
    tg_send("\n".join(lines))

# ---------------- MAIN ----------------
def load_config(path="config.json"):
    """Optional config.json (edit on GitHub) overrides CFG / BB numbers. No coding needed."""
    if not os.path.exists(path): return
    try:
        j = json.load(open(path))
    except Exception as e:
        print("config.json unreadable, using defaults:", e); return
    for name, target in (("CFG", CFG), ("BB", BB)):
        for key, val in j.get(name, {}).items():
            if key in target: target[key] = val
            else: print(f"config.json: unknown setting {name}.{key} ignored")
    print("Loaded config.json")

def run_asof(asof):
    """Replay the weekly scans as they would have looked on a past date. Writes dated tabs only."""
    if not os.path.exists(STORE): raise SystemExit("No saved history yet. Run a normal scan first.")
    store = fix_dates(pd.read_csv(STORE)); store = store[store.date <= asof]
    last = store.date.max().date()
    print("As-of replay. Data used up to", last, "|", store.symbol.nunique(), "symbols")
    uni = build_universe(store)
    sub = store[store.symbol.isin(uni)]
    daily = {s: g.set_index(pd.DatetimeIndex(g["date"]))[["Open", "High", "Low", "Close", "Volume"]].sort_index()
             for s, g in sub.groupby("symbol")}
    weekly, base = scan(daily, "weekly", True), scan_base(daily, True)   # market filter off in replay
    print("Weekly VCP:", len(weekly), "| Base Breakout:", len(base))
    push_to_sheet({f"Base {last}": table(base), f"WeeklyVCP {last}": table(weekly)})

def main():
    load_config()
    if "--asof" in sys.argv:
        run_asof(pd.Timestamp(sys.argv[sys.argv.index("--asof") + 1])); return
    force_weekly = "--force-weekly" in sys.argv
    try: inp = extras.sheet("read")
    except Exception as e:
        inp = {}; tg_send(f"⚠️ Could not read My Alerts: {e}")
    extras.apply_settings(inp, CFG)
    ist = dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)
    weekend = ist.weekday() >= 5          # Saturday / Sunday: weekly bar is complete
    modes = ["daily"] + (["weekly"] if force_weekly or weekend else [])
    alert_modes = ["weekly"] if weekend else modes   # no repeat daily alerts on weekends
    if "weekly" in alert_modes: alert_modes = alert_modes + ["base"]
    store = refresh_history()
    uni = build_universe(store)
    print("Universe size:", len(uni))
    sub = store[store.symbol.isin(uni)]
    daily = {s: g.set_index(pd.DatetimeIndex(g["date"]))[["Open", "High", "Low", "Close", "Volume"]].sort_index()
             for s, g in sub.groupby("symbol")}
    regime_ok, idx = market_regime()
    results = {m: scan(daily, m, regime_ok) for m in modes}
    if "weekly" in modes: results["base"] = scan_base(daily, regime_ok)
    for m, r in results.items(): print(m, len(r), "signals")
    tabs = {m.capitalize(): table(results[m]) for m in modes}
    if "base" in results: tabs["Base Breakout"] = table(results["base"])
    tabs["Dashboard"] = dashboard(results, regime_ok, idx, store.date.max().date())
    try: push_to_sheet(tabs)
    except Exception as e: print("Sheet push failed:", e)
    telegram_report({m: results[m] for m in alert_modes}, regime_ok, idx)
    if (ist.date() - store.date.max().date()).days > 4:
        tg_send(f"⚠️ Price data is old: ends {store.date.max().date()}")
    try:
        passing = {r["Symbol"] for rows in results.values() for r in rows}
        extras.my_alerts(inp.get("alerts", []), store, passing, tg_send)
    except Exception as e: tg_send(f"⚠️ My Alerts failed: {e}")
    try: push_to_sheet({"Top 25": extras.top_list(results, daily, CFG)})
    except Exception as e: tg_send(f"⚠️ Top 25 failed: {e}")
    sectors = []
    try: sectors = extras.sector_tab(daily, push_to_sheet, tg_send)
    except Exception as e: tg_send(f"⚠️ Sector Rotation failed: {e}")
    try:
        # no history read means do not overwrite the tab
        if "performance" in inp: extras.performance(inp["performance"], results, store, push_to_sheet)
    except Exception as e: tg_send(f"⚠️ Performance failed: {e}")
    try: dash.run(inp, daily, store, results, sectors, push_to_sheet, tg_send)
    except Exception as e: tg_send(f"⚠️ Dashboard failed: {e}")

if __name__ == "__main__":
    try: main()
    except BaseException as e:
        tg_send(f"⚠️ VCP scan failed: {type(e).__name__}")
        raise
