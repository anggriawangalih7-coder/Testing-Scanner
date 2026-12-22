#!/usr/bin/env python3
"""
Notifikasi Scanner Kripto -> HP (via aplikasi ntfy)
Default: strategi TREND HARIAN (Breakout 55 hari, CL 2 ATR, jual bila tutup < EMA20),
jalan sekali sehari 07.10 WIB. Variable STRATEGI=swing untuk strategi lama.
Variable MODAL (Rp) & RISK_PCT (%) opsional untuk menghitung ukuran posisi.

====================================================
Dijalankan otomatis oleh GitHub Actions tiap 4 jam (setelah candle 4J tutup).
Logika sama dengan web scanner (index.html):
  * Sinyal BUY di timeframe 4 jam, dengan semua filter (tren harian, kekuatan vs
    BTC, likuiditas, volatilitas, resistance, risiko makro).
  * KANDIDAT TERKUAT = BUY di 4J  DAN  BUY/Pantau di timeframe harian,
    harga masih di sekitar zona entry.
Setiap kandidat dikirim sebagai notifikasi ke topik ntfy Anda.

Pengaturan (GitHub > Settings > Secrets and variables > Actions):
  Secret   NTFY_TOPIC   nama topik ntfy rahasia Anda (wajib)
  Variable FED          naik / tahan / turun     (default: naik)
  Variable POL          tenang / isu / krisis    (default: tenang)
  Variable MAX_COINS    jumlah koin teramai      (default: 150)
  Variable BOJ          naik / tahan             (default: naik)
  Variable TREND_FILTER ema200 / ema50 / off     (default: ema200) filter tren BTC
  Variable SWING_NOTIF  on untuk menyalakan notifikasi swing (default: mati)
  Variable FEE          biaya per transaksi %    (default: 0.33, biaya Ajaib)
  Variable MIN_LIQ      likuiditas min 24j USD   (default: 1000000)
  Variable MAX_POS      maks. kandidat dikirim   (default: 2)
  Variable SCANNER_URL  link web scanner (dibuka saat notifikasi diketuk)

Bukan nasihat keuangan.
"""
from __future__ import annotations

import math
import os
import sys
import time
from datetime import datetime, timezone, timedelta

import requests

REST = ["https://data-api.binance.vision", "https://api.binance.com", "https://api1.binance.com"]
TFMS = {"1h": 36e5, "4h": 144e5, "1d": 864e5, "1w": 6048e5}
HTF = {"1h": "4h", "4h": "1d", "1d": "1w"}
BARS24 = {"1h": 24, "4h": 6, "1d": 1}
VOLMAX = {"1h": 3, "4h": 6, "1d": 12}
STABLE = {"USDT", "USDC", "BUSD", "DAI", "TUSD", "FDUSD", "IDR", "IDRT", "BIDR"}
BADBASE = {"EUR", "GBP", "TRY", "BRL", "AUD", "RUB", "UAH", "JPY", "ARS", "ZAR", "PLN", "RON", "MXN",
           "COP", "CZK", "IDR", "NGN", "USD1", "XUSD", "RLUSD", "PYUSD", "USDE", "USDP", "EURI",
           "AEUR", "PAXG", "WBTC", "WBETH", "BFUSD", "RWUSD", "USDS", "USDD", "FRAX", "LUSD", "GHO",
           "CRVUSD", "SUSD", "USTC", "USDX", "EURC"}
WIB = timezone(timedelta(hours=7))

# Jadwal resmi (UTC): FOMC federalreserve.gov, CPI bls.gov, RDG BI bi.go.id
EVENTS = [
    ("Keputusan suku bunga BI (RDG)", "2026-12-16T07:00:00", 2),
    ("Data inflasi PCE + PDB AS (BEA)", "2026-12-23T13:30:00", 3),
    ("Jatuh tempo opsi kripto akhir tahun", "2026-12-25T08:00:00", 2),
    ("Data inflasi AS (CPI)", "2027-01-13T13:30:00", 3),
    ("Keputusan suku bunga The Fed", "2027-01-27T19:00:00", 3),
    ("Data inflasi AS (CPI)", "2027-02-11T13:30:00", 3),
    ("Data inflasi AS (CPI)", "2027-03-10T13:30:00", 3),
    ("Keputusan suku bunga The Fed", "2027-03-17T18:00:00", 3),
    ("Data inflasi AS (CPI)", "2027-04-13T12:30:00", 3),
    ("Keputusan suku bunga The Fed", "2027-04-28T18:00:00", 3),
    ("Data inflasi AS (CPI)", "2027-05-12T12:30:00", 3),
    ("Keputusan suku bunga The Fed", "2027-06-09T18:00:00", 3),
    ("Data inflasi AS (CPI)", "2027-06-10T12:30:00", 3),
    ("Data inflasi AS (CPI)", "2027-07-14T12:30:00", 3),
    ("Keputusan suku bunga The Fed", "2027-07-28T18:00:00", 3),
    ("Data inflasi AS (CPI)", "2027-08-11T12:30:00", 3),
    ("Data inflasi AS (CPI)", "2027-09-14T12:30:00", 3),
    ("Keputusan suku bunga The Fed", "2027-09-15T18:00:00", 3),
    ("Data inflasi AS (CPI)", "2027-10-14T12:30:00", 3),
    ("Data inflasi AS (CPI)", "2027-11-10T13:30:00", 3),
    ("Keputusan suku bunga The Fed", "2027-11-17T19:00:00", 3),
    ("Data inflasi AS (CPI)", "2027-12-10T13:30:00", 3),
    ("Keputusan suku bunga The Fed", "2028-01-26T19:00:00", 3),
]

S = requests.Session()
S.headers["User-Agent"] = "scanner-notifier/1.0"


def env(name: str, default: str) -> str:
    v = os.getenv(name, "").strip()
    return v if v else default


# --------------------------------------------------------------------------- #
def get_json(path: str):
    last = None
    for base in REST:
        try:
            r = S.get(base + path, timeout=20)
            if r.status_code == 400:
                return None
            if r.ok:
                return r.json()
            last = f"HTTP {r.status_code} dari {base}"
        except Exception as e:  # noqa: BLE001
            last = str(e)
    raise RuntimeError(last)


def klines(sym: str, iv: str, limit: int):
    raw = get_json(f"/api/v3/klines?symbol={sym}&interval={iv}&limit={limit}")
    if not raw:
        return None
    return [dict(t=x[0], o=float(x[1]), h=float(x[2]), l=float(x[3]), c=float(x[4]),
                 v=float(x[5]), q=float(x[7]), ct=int(x[6])) for x in raw]


def closed(a):
    """Buang candle terakhir hanya bila belum tutup (closeTime di masa depan)."""
    return a[:-1] if a and a[-1].get("ct", 0) >= time.time() * 1000 else a


def pct(a, b):
    return (a - b) / b * 100


def ema(a, n):
    if not a:
        return []
    k = 2 / (n + 1)
    o = [a[0]]
    for x in a[1:]:
        o.append(x * k + o[-1] * (1 - k))
    return o


def rma(a, n):
    if not a:
        return []
    k = 1 / n
    o = [a[0]]
    for x in a[1:]:
        o.append(x * k + o[-1] * (1 - k))
    return o


def indicators(k):
    c = [x["c"] for x in k]; h = [x["h"] for x in k]; l = [x["l"] for x in k]; v = [x["v"] for x in k]
    n = len(c)
    e20, e50, e200 = ema(c, 20), ema(c, 50), ema(c, 200)
    g, ls = [0.0], [0.0]
    for i in range(1, n):
        d = c[i] - c[i - 1]
        g.append(max(d, 0)); ls.append(max(-d, 0))
    ag, al = rma(g, 14), rma(ls, 14)
    rsi = [100 if al[i] == 0 else 100 - 100 / (1 + ag[i] / al[i]) for i in range(n)]
    e12, e26 = ema(c, 12), ema(c, 26)
    m = [e12[i] - e26[i] for i in range(n)]
    sg = ema(m, 9)
    hist = [m[i] - sg[i] for i in range(n)]
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, n)]
    atr = rma(tr, 14)
    out = []
    for i, x in enumerate(k):
        vs = sum(v[i - 19:i + 1]) if i >= 19 else 0
        hh = max(h[i - 20:i]) if i >= 20 else math.inf
        swl = min(l[max(0, i - 9):i + 1])
        out.append(dict(x, e20=e20[i], e50=e50[i], e200=e200[i], rsi=rsi[i], hist=hist[i], atr=atr[i],
                        vr=v[i] / (vs / 20) if i >= 19 and vs else 1, hh=hh, swl=swl))
    return out


def enrich(d, hk, btc_map, tf, bdu=()):
    hc = [x["c"] for x in hk]
    he20, he50 = ema(hc, 20), ema(hc, 50)
    hms, ms, nb = TFMS[HTF[tf]], TFMS[tf], BARS24[tf]
    j, q, piv, bj = -1, 0.0, [], -1
    for i, r in enumerate(d):
        close = r["t"] + ms
        while j + 1 < len(hk) and hk[j + 1]["t"] + hms <= close:
            j += 1
        while bj + 1 < len(bdu) and bdu[bj + 1][0] + 864e5 <= close:
            bj += 1
        r["btcUp"] = None if bj < 0 else bdu[bj][1]
        if j < 0:
            r["htf"] = "?"
        elif hc[j] > he50[j] and he20[j] > he50[j]:
            r["htf"] = "up"
        elif hc[j] < he50[j] and he20[j] < he50[j]:
            r["htf"] = "down"
        else:
            r["htf"] = "flat"
        r["rs"] = None
        if i >= 20:
            b0, b1 = btc_map.get(d[i - 20]["t"]), btc_map.get(r["t"])
            if b0 and b1:
                r["rs"] = pct(r["c"], d[i - 20]["c"]) - pct(b1, b0)
        q += r["q"]
        if i >= nb:
            q -= d[i - nb]["q"]
        r["liq"] = q if i >= nb - 1 else None
        r["atrp"] = r["atr"] / r["c"] * 100
        pj = i - 3
        if pj >= 3 and all(d[k]["h"] <= d[pj]["h"] for k in range(pj - 3, pj + 4)):
            piv.append(pj)
        res = None
        for kk in range(len(piv) - 1, -1, -1):
            if piv[kk] < i - 120:
                break
            ph = d[piv[kk]]["h"]
            if ph > r["c"] and (res is None or ph < res):
                res = ph
        r["res"] = res


def levels(r):
    hi = r["c"]
    lo = max(r["e20"], r["c"] - .5 * r["atr"])
    if lo >= hi:
        lo = r["c"] - .5 * r["atr"]
    en = (hi + lo) / 2
    sl = min(en - 1.5 * r["atr"], r["swl"] - .2 * r["atr"])
    rk = en - sl
    return dict(lo=lo, hi=hi, en=en, sl=sl, tp1=en + 1.5 * rk, tp2=en + 3 * rk)


def eval_bar(d, i, min_liq, tf):
    r, p = d[i], d[i - 1]
    s, w, blk = 0, [], []
    if r["c"] > r["e200"]:
        s += 20; w.append("di atas EMA200")
    if r["e20"] > r["e50"] > r["e200"]:
        s += 20; w.append("EMA bullish")
    if 45 <= r["rsi"] <= 65:
        s += 15; w.append(f"RSI {r['rsi']:.0f}")
    elif r["rsi"] > 75:
        s -= 15; w.append(f"RSI overbought {r['rsi']:.0f}")
    if r["hist"] > 0 and r["hist"] > p["hist"]:
        s += 15; w.append("MACD naik")
    if r["vr"] >= 1.3:
        s += 15; w.append(f"volume {r['vr']:.1f}x")
    if r["c"] > r["hh"]:
        s += 15; w.append("breakout")
    elif abs(r["c"] - r["e20"]) <= .5 * r["atr"] and r["c"] > r["e50"]:
        s += 10; w.append("pullback EMA20")
    if r["htf"] == "up":
        s += 10; w.append("tren besar naik")
    elif r["htf"] == "down":
        s -= 10; blk.append("tren timeframe besar turun")
    if r["rs"] is not None:
        if r["rs"] > 2:
            s += 10; w.append(f"lebih kuat dari BTC +{r['rs']:.1f}%")
        elif r["rs"] < -5:
            s -= 10; w.append("lebih lemah dari BTC")
    lv = levels(r)
    if r["res"] is not None and lv["en"] < r["res"] < lv["tp1"]:
        s -= 15; w.append("resistance sebelum TP1")
    if r["liq"] is not None and r["liq"] < min_liq:
        blk.append("likuiditas rendah")
    if r["atrp"] > VOLMAX[tf]:
        blk.append("terlalu volatil")
    if pct(lv["en"], lv["sl"]) > 12:
        blk.append("cut loss terlalu jauh")
    if r.get("btcUp") is False:
        blk.append("BTC harian sedang turun")
    if pct(lv["en"], lv["sl"]) < 1:
        blk.append("gerak harga terlalu kecil")
    return dict(s=max(0, min(100, s)), w=w, blk=blk, lv=lv)


def simulate(d, i0, lv, fee):
    f = -1
    for j in range(i0, min(i0 + 6, len(d))):
        if d[j]["l"] <= lv["en"]:
            f = j; break
    if f < 0:
        return dict(state="expired" if i0 + 6 <= len(d) else "waiting", end=min(i0 + 6, len(d)) - 1)
    half, stop, cost = False, lv["sl"], 2 * fee * 100  # fee pecahan (0.002), hasil dalam persen
    R = lambda x: (x - lv["en"]) / lv["en"] * 100  # noqa: E731
    j = f
    while j < min(f + 40, len(d)):
        b = d[j]
        if not half:
            if b["l"] <= stop:
                return dict(state="loss", win=False, pnl=R(min(lv["sl"], b["o"])) - cost, end=j)
            if j == f and b["o"] > lv["en"]:  # candle saat order terisi: high bisa terjadi sebelum turun ke entry
                j += 1; continue
            if b["h"] >= lv["tp1"]:
                half, stop = True, lv["en"]
                if b["h"] >= lv["tp2"]:
                    return dict(state="tp2", win=True, pnl=(R(lv["tp1"]) + R(lv["tp2"])) / 2 - cost, end=j)
                j += 1; continue
        else:
            if b["l"] <= stop:
                return dict(state="tp1", win=True, pnl=(R(lv["tp1"]) + R(min(lv["en"], b["o"]))) / 2 - cost, end=j)
            if b["h"] >= lv["tp2"]:
                return dict(state="tp2", win=True, pnl=(R(lv["tp1"]) + R(lv["tp2"])) / 2 - cost, end=j)
        j += 1
    if j >= len(d):
        return dict(state="open", end=j - 1)
    x = d[j - 1]["c"]
    return dict(state="timeout", win=half, pnl=((R(lv["tp1"]) + R(x)) / 2 if half else R(x)) - cost, end=j - 1)


TH = [60, 65, 70, 75, 80]


def eval_all(d, min_liq, tf):
    return {i: eval_bar(d, i, min_liq, tf) for i in range(210, len(d))}


def backtest(d, E, mn, fee):
    tr, i = [], 210
    while i < len(d) - 1:
        e = E[i]
        if e["s"] < mn or e["blk"]:
            i += 1; continue
        o = simulate(d, i + 1, e["lv"], fee)
        if "pnl" in o:
            o["i"] = i; tr.append(o); i = o["end"] + 1
        else:
            i += 1
    return tr


def stats(tr):
    n = len(tr)
    if not n:
        return dict(n=0, wr=None, avg=None)
    return dict(n=n, wr=sum(1 for x in tr if x["win"]) / n * 100, avg=sum(x["pnl"] for x in tr) / n)


# --------------------------------------------------------------------------- #
def macro(btc1d):
    pts, notes = 0, []
    fed, pol, bi, boj = env("FED", "naik"), env("POL", "isu"), env("BI", "naik"), env("BOJ", "naik")
    pts += {"naik": 25, "tahan": 10, "turun": 0}.get(fed, 25)
    pts += {"naik": 10, "tahan": 5, "turun": 0}.get(bi, 10)
    pts += 10 if boj == "naik" else 0
    pts += {"tenang": 0, "isu": 15, "krisis": 35}.get(pol, 0)
    notes.append(f"The Fed {fed}, BI {bi}, BoJ {boj}, politik {pol}")
    now = datetime.now(timezone.utc)
    ep = 0
    for n, t, imp in EVENTS:
        h = (datetime.fromisoformat(t).replace(tzinfo=timezone.utc) - now).total_seconds() / 3600
        if -2 < h <= 168:
            p = (25 if imp == 3 else 10) if h <= 48 else (10 if imp == 3 else 0)
            if p > ep:
                ep = p
                notes.append(f"{n} dalam {max(0, h):.0f} jam")
    pts += ep
    try:
        f = S.get("https://api.alternative.me/fng/?limit=1", timeout=15).json()["data"][0]
        v = int(f["value"])
        pts += 15 if v >= 80 else 10 if v <= 20 else 0
        notes.append(f"Fear&Greed {v}")
    except Exception:  # noqa: BLE001
        pass
    c = [x["c"] for x in btc1d]
    e = ema(c, 200)
    if c[-1] < e[-1]:
        pts += 20; notes.append("BTC harian di bawah EMA200")
    risk = min(100, pts)
    mode = "bahaya" if risk >= 60 else "waspada" if risk >= 30 else "aman"
    return risk, mode, notes


def idr_rate():
    for url, path in [("https://indodax.com/api/ticker/usdtidr", ("ticker", "last")),
                      ("https://open.er-api.com/v6/latest/USD", ("rates", "IDR"))]:
        try:
            d = S.get(url, timeout=15).json()
            v = float(d[path[0]][path[1]])
            if v > 1000:
                return v
        except Exception:  # noqa: BLE001
            continue
    return None


def rp(x, rate):
    if not rate:
        return f"{x:.6g} USDT"
    v = x * rate
    if v >= 1000:
        return "Rp" + f"{v:,.0f}".replace(",", ".")
    if v >= 1:
        return "Rp" + f"{v:.2f}".replace(".", ",")
    return "Rp" + f"{v:.4g}".replace(".", ",")


def top_coins(n, allow=None):
    t = get_json("/api/v3/ticker/24hr?type=MINI")
    rows = [(x["symbol"][:-4], float(x["quoteVolume"])) for x in t if x["symbol"].endswith("USDT")]
    bases = {r[0] for r in rows}

    def lev(b):  # token leverage (mis. BTCUP) hanya dibuang bila koin dasarnya ada; JUP tetap ikut
        for s in ("UP", "DOWN", "BULL", "BEAR"):
            if b.endswith(s) and len(b) > len(s) and b[:-len(s)] in bases:
                return True
        return False
    rows = [r for r in rows if r[0] and r[0] not in STABLE and r[0] not in BADBASE and not lev(r[0]) and r[1] > 0
            and (allow is None or r[0] in allow)]
    rows.sort(key=lambda r: -r[1])
    return [r[0] for r in rows[:n]]


# ===================== DATA ROBOT (disimpan di folder data/ repo) =====================
import json as _json
from pathlib import Path as _Path
DATA = _Path("data")


def load_data(name, default):
    try:
        return _json.loads((DATA / name).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return default


def save_data(name, obj):
    DATA.mkdir(exist_ok=True)
    (DATA / name).write_text(_json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def wib_now():
    return time.strftime("%d %b %Y %H:%M WIB", time.gmtime(time.time() + 7 * 3600))


def ajaib_coins():
    """daftar koin Ajaib. Disimpan ke data/ajaib_coins.json supaya web scanner bisa memakainya."""
    url = "https://api.ajaib.co.id/coin/internal/v1/public/exchange-info"
    try:
        r = S.get(url, timeout=25, headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)",
                                            "Accept": "application/json", "Origin": "https://ajaib.co.id",
                                            "Referer": "https://ajaib.co.id/"})
        d = r.json()
        if not isinstance(d, list):
            d = d.get("data") or d.get("symbols") or []
        coins = sorted({str(x.get("base_asset", "")).upper() for x in d if isinstance(x, dict) and x.get("base_asset")} - STABLE)
        if len(coins) >= 20:
            save_data("ajaib_coins.json", {"updated": wib_now(), "source": "api.ajaib.co.id", "coins": coins})
            print(f"Daftar Ajaib diperbarui: {len(coins)} koin")
            return set(coins)
        print(f"Daftar Ajaib kosong/aneh (HTTP {r.status_code})")
    except Exception as e:  # noqa: BLE001
        print(f"Daftar Ajaib gagal diambil: {e}")
    old = load_data("ajaib_coins.json", {})
    if old.get("coins"):
        print(f"Pakai daftar Ajaib tersimpan ({len(old['coins'])} koin, {old.get('updated')})")
        return set(old["coins"])
    return None


def price_now(coins):
    out = {}
    try:
        for x in get_json("/api/v3/ticker/price"):
            if x["symbol"].endswith("USDT"):
                out[x["symbol"][:-4]] = float(x["price"])
    except Exception as e:  # noqa: BLE001
        print(f"Harga sekarang gagal: {e}")
    return {c: out[c] for c in coins if c in out}


def check_positions(topic, url, rate, daily=False):
    """cek posisi yang Anda pegang (data/posisi.json dari web scanner): cut loss tersentuh / sinyal JUAL"""
    if not (DATA / "posisi.json").exists():  # buat file kosong supaya bisa diisi dari web / GitHub
        save_data("posisi.json", {"updated": wib_now(), "positions": []})
    pos = load_data("posisi.json", {}).get("positions", [])
    if not pos:
        print("Tidak ada posisi untuk dipantau.")
        return
    stt = load_data("state.json", {})
    today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 3600))
    px = price_now({p["coin"] for p in pos})
    alerts = []
    for p in pos:
        c, sl, en = p["coin"], float(p.get("sl") or 0), float(p.get("en") or 0)
        now = px.get(c)
        if now is None:
            continue
        key = f"{c}|{p.get('t')}|CL"
        if sl and now <= sl and key not in stt:
            stt[key] = today
            alerts.append(("CL", f"{c}: harga {rp(now, rate)} menyentuh CUT LOSS {rp(sl, rate)}"
                                 + (f" ({(now / en - 1) * 100:+.1f}% dari harga beli)" if en else "") + ". Jual sekarang bila belum terjual otomatis."))
        if daily:
            try:
                d = closed(indicators(klines(c + "USDT", "1d", 120)))
                if len(d) > 25 and d[-1]["c"] < d[-1]["e20"]:
                    k2 = f"{c}|{p.get('t')}|EMA|{today}"
                    if k2 not in stt:
                        stt[k2] = today
                        alerts.append(("JUAL", f"{c}: harian tutup {rp(d[-1]['c'], rate)} di bawah EMA20 {rp(d[-1]['e20'], rate)}. Sinyal JUAL untuk posisi Anda"
                                               + (f" (hasil sekitar {(d[-1]['c'] / en - 1) * 100:+.1f}%)" if en else "") + "."))
            except Exception as e:  # noqa: BLE001
                print(f"  cek EMA20 {c} gagal: {e}")
    save_data("state.json", {k: v for k, v in stt.items() if v >= time.strftime("%Y-%m-%d", time.gmtime(time.time() - 120 * 864e2))})
    if alerts:
        cl = [a for a in alerts if a[0] == "CL"]
        notify(topic, ("CUT LOSS tersentuh: " if cl else "JUAL posisi Anda: ") + ", ".join(a[1].split(":")[0] for a in alerts),
               "\n".join(a[1] for a in alerts) + f"\n\nDicek {wib_now()} untuk posisi di scanner Anda.", url, priority="urgent" if cl else "high")
    print(f"Posisi dicek: {len(pos)} koin, {len(alerts)} peringatan")


def update_journal(buys_ok, dmap, fee):
    """jurnal robot: catat sinyal BUY resmi, tutup sesuai aturan strategi"""
    J = load_data("journal.json", {"trades": []})
    T = J.get("trades", [])
    for r in buys_ok:
        d = dmap.get(r["coin"])
        if not d:
            continue
        t = d[-1]["t"]
        if any(x["coin"] == r["coin"] and x["t"] == t for x in T):
            continue
        T.append(dict(coin=r["coin"], t=t, en=r["st"]["en"], sl=r["st"]["sl"], status="open",
                      danger=(r.get("dz") or [None])[0]))
    for x in T:
        if x["status"] != "open":
            continue
        d = dmap.get(x["coin"])
        if d is None:
            try:
                d = closed(indicators(klines(x["coin"] + "USDT", "1d", 300)))
            except Exception:  # noqa: BLE001
                continue
        bars = [b for b in d if b["t"] > x["t"]]
        for k, b in enumerate(bars):
            ex = why = None
            if b["l"] <= x["sl"]:
                ex, why = min(x["sl"], b["o"]), "cut loss"
            elif b["c"] < b["e20"]:
                ex, why = b["c"], "tutup < EMA20"
            elif k >= 99:
                ex, why = b["c"], "100 hari"
            if ex is not None:
                x.update(status="closed", exit=ex, why=why, te=b["t"], pnl=round((ex / x["en"] - 1) * 100 - 2 * fee * 100, 2))
                break
    J = {"updated": wib_now(), "fee_pct": fee * 100, "trades": T}
    save_data("journal.json", J)
    dn = [x for x in T if x["status"] == "closed"]
    return len(dn), (sum(x["pnl"] for x in dn) / len(dn) if dn else None), sum(x["status"] == "open" for x in T)


def main_posisi():
    topic = env("NTFY_TOPIC", "")
    if not topic:
        sys.exit("NTFY_TOPIC belum diisi di GitHub Secrets.")
    check_positions(topic, env("SCANNER_URL", ""), idr_rate(), daily=False)


def notify(topic, title, body, url, priority="high"):
    h = {"Title": title.encode("ascii", "ignore").decode(), "Priority": priority, "Tags": "chart_with_upwards_trend"}
    if url:
        h["Click"] = url
    r = S.post(f"https://ntfy.sh/{topic}", data=body.encode("utf-8"), headers=h, timeout=20)
    r.raise_for_status()


def main():
    topic = env("NTFY_TOPIC", "")
    if not topic:
        sys.exit("NTFY_TOPIC belum diisi di GitHub Secrets.")
    test = env("TEST", "false").lower() == "true"
    fee = float(env("FEE", "0.33")) / 100
    min_liq = float(env("MIN_LIQ", "1000000"))
    max_n = max(10, min(300, int(float(env("MAX_COINS", "150")))))
    url = env("SCANNER_URL", "")

    coins = top_coins(max_n)
    max_pos = max(1, int(float(env("MAX_POS", "2"))))
    btc4, btc1 = klines("BTCUSDT", "4h", 1000), klines("BTCUSDT", "1d", 500)
    risk, mode, mnotes = macro(btc1)
    adj = 10 if mode == "waspada" else 0
    rate = idr_rate()
    bmap4 = {x["t"]: x["c"] for x in btc4}
    bmap1 = {x["t"]: x["c"] for x in btc1}
    bk = closed(btc1)
    be50 = ema([x["c"] for x in bk], 50)
    bdu = [(x["t"], x["c"] > be50[i]) for i, x in enumerate(bk)]
    print(f"Makro: {mode} ({risk}) - {'; '.join(mnotes)} | BTC harian naik: {bdu[-1][1]} | {len(coins)} koin")

    recs = []
    for coin in coins:
        try:
            sym = coin + "USDT"
            k4, k1, kw = klines(sym, "4h", 1000), klines(sym, "1d", 500), klines(sym, "1w", 200)
            if not k4 or len(k4) < 260 or not k1 or len(k1) < 210 or not kw:
                continue
            if all(.95 < x["c"] < 1.05 for x in k4[-300:]):
                continue  # stablecoin / koin terpatok
            d4 = closed(indicators(k4))
            enrich(d4, closed(k1), bmap4, "4h", bdu)
            d1 = closed(indicators(k1))
            enrich(d1, closed(kw), bmap1, "1d", bdu)
            E = eval_all(d4, min_liq, "4h")
            recs.append(dict(coin=coin, px=k4[-1]["c"], e4=E[len(d4) - 1],
                             e1=eval_bar(d1, len(d1) - 1, min_liq, "1d"),
                             trBy={th: backtest(d4, E, th, fee) for th in TH},
                             t0=d4[min(210, len(d4) - 1)]["t"], t1=d4[-1]["t"], d4t=[x["t"] for x in d4]))
        except Exception as e:  # noqa: BLE001
            print(f"  {coin}: {e}")
        time.sleep(0.1)

    # walk-forward: skor minimal terbaik di 70% data lama, diuji di 30% data terbaru
    rows = []
    cut_t = min(r["t0"] for r in recs) + (max(r["t1"] for r in recs) - min(r["t0"] for r in recs)) * .7 if recs else 0
    for th in TH:
        allt = [dict(o, isd=r["d4t"][o["i"]] < cut_t) for r in recs for o in r["trBy"][th]]
        rows.append(dict(th=th, is_=stats([o for o in allt if o["isd"]]), oos=stats([o for o in allt if not o["isd"]])))
    ok = [x for x in rows if x["is_"]["n"] >= 30 and x["is_"]["avg"] > 0] or [x for x in rows if x["is_"]["n"] >= 10]
    best = max(ok, key=lambda x: x["is_"]["avg"]) if ok else next(x for x in rows if x["th"] == 70)
    mn = best["th"]
    weak = bool(best["is_"]["n"] and best["is_"]["avg"] <= 0) or best["oos"]["n"] < 10 or best["oos"]["avg"] <= 0
    print(f"Walk-forward: skor min {mn}, data baru {best['oos']}, lemah={weak}")
    eff = mn + adj

    found, best_rec = [], None
    for r in recs:
        r["st"] = stats(r["trBy"][mn])
        e4, e1, lv, now_px = r["e4"], r["e1"], r["e4"]["lv"], r["px"]
        if best_rec is None or e4["s"] + e1["s"] > best_rec["e4"]["s"] + best_rec["e1"]["s"]:
            best_rec = r
        buy4 = e4["s"] >= eff and not e4["blk"] and mode != "bahaya" and not weak
        if buy4 and e1["s"] >= eff - 15 and lv["sl"] < now_px <= lv["hi"] * 1.01:
            found.append(r)
    best = best_rec
    found.sort(key=lambda r: (-(r["e4"]["s"] + r["e1"]["s"]), -(r["st"]["avg"] or -99)))
    found = found[:max_pos]   # altcoin bergerak searah: ambil yang terbaik saja
    for r in found:
        print(f"  KANDIDAT {r['coin']}: 4J {r['e4']['s']} harian {r['e1']['s']}")
    nw = datetime.now(WIB)
    bulan = "Jan Feb Mar Apr Mei Jun Jul Agu Sep Okt Nov Des".split()[nw.month - 1]
    stamp = f"{nw.day} {bulan} {nw:%H:%M} WIB"
    mlab = {"aman": "Aman", "waspada": "Waspada", "bahaya": "Bahaya"}[mode]

    def body(r):
        lv, st = r["e4"]["lv"], r["st"]
        wr = (f"Win rate historis {st['wr']:.0f}% dari {st['n']} trade{' (sampel kecil)' if st['n'] < 15 else ''}, rata-rata {st['avg']:+.2f}%/trade"
              if st["n"] else "Belum ada data historis")
        return (f"PERINGATAN: strategi Swing belum lolos uji (impas sampai rugi setelah biaya). Hanya untuk dipantau.\n"
                f"Harga: {rp(r['px'], rate)} ({r['px']:.6g} USDT)\n"
                f"Entry: {rp(lv['lo'], rate)} - {rp(lv['hi'], rate)}\n"
                f"Cut loss: {rp(lv['sl'], rate)} ({pct(lv['sl'], lv['en']):.1f}%)\n"
                f"TP1: {rp(lv['tp1'], rate)} (+{pct(lv['tp1'], lv['en']):.1f}%)\n"
                f"TP2: {rp(lv['tp2'], rate)} (+{pct(lv['tp2'], lv['en']):.1f}%)\n"
                f"Skor 4J {r['e4']['s']} | harian {r['e1']['s']}\n"
                f"{wr}\n"
                f"Makro: {mlab} ({risk}/100) | {stamp}\n"
                f"Cek dulu harga di Ajaib. Bukan nasihat keuangan.")

    for r in found:
        notify(topic, f"SWING (belum lolos uji): {r['coin']}", body(r), url, priority="low")
    if test:
        msg = (f"Robot SWING 4J berjalan. {len(coins)} koin dipindai, {len(found)} kandidat kuat saat ini.\n"
               f"Makro: {mlab} ({risk}/100). Skor min. optimal: {mn}."
               f"{' Strategi sedang lemah di data terbaru, BUY ditahan.' if weak else ''}\n")
        if best:
            msg += f"\nSkor tertinggi saat ini ({best['coin']}, belum tentu BUY):\n" + body(best)
        notify(topic, "Tes notifikasi scanner", msg, url, priority="default")
    print(f"Selesai: {len(found)} kandidat dikirim.")


# =================== STRATEGI TREND HARIAN (lolos Lab) ===================
def add_hh55(d):
    for i, r in enumerate(d):
        r["hh55"] = max(x["h"] for x in d[i - 55:i]) if i >= 55 else math.inf


def t_exit(d, i0, sl):
    for j in range(i0, len(d)):
        b = d[j]
        if b["l"] <= sl:
            return dict(end=j, px=min(sl, b["o"]), why="kena cut loss")
        if b["c"] < b["e20"]:
            return dict(end=j, px=b["c"], why="tutup di bawah EMA20")
        if j - i0 >= 99:
            return dict(end=j, px=b["c"], why="batas 100 hari")
    return None


def btc_regime():
    """kondisi BTC harian per tanggal: di atas EMA200 / EMA50 (None bila belum cukup data)"""
    b = closed(klines("BTCUSDT", "1d", 1000))
    c = [x["c"] for x in b]; e2, e5 = ema(c, 200), ema(c, 50)
    return {x["t"]: (c[i] > e2[i] if i >= 200 else None, c[i] > e5[i] if i >= 50 else None) for i, x in enumerate(b)}


def f_ok(r, flt):
    if flt == "ema200":
        return r.get("b200") is not False
    if flt == "ema50":
        return r.get("b50") is not False
    return True


GOLD = {"XAUT", "PAXG", "USD1", "FDUSD", "TUSD", "USDP", "USDC", "USDT", "DAI", "EURI", "AEUR", "BFUSD", "XUSD", "RLUSD", "USDE"}


def danger(coin, d, min_liq):
    """label bahaya, sama dengan web scanner: (level, [alasan])"""
    if not d:
        return None
    b, n = d[-1], len(d) - 1
    hi, md = [], []
    c24 = (b["c"] / d[n - 1]["c"] - 1) * 100 if n >= 1 else None
    c3 = (b["c"] / d[n - 3]["c"] - 1) * 100 if n >= 3 else None
    ml = max(min_liq, 1e6)
    if coin in GOLD: hi.append("token emas/stablecoin")
    if c24 is not None and c24 >= 30: hi.append(f"melonjak {c24:.0f}% sehari (rawan pump & dump)")
    elif c3 is not None and c3 >= 50: hi.append(f"melonjak {c3:.0f}% dalam 3 hari")
    if c24 is not None and c24 <= -25: hi.append(f"jatuh {abs(c24):.0f}% sehari")
    if b.get("liq") is not None and b["liq"] < ml: hi.append(f"sepi (volume ${b['liq'] / 1e6:.2f} jt)")
    atr = b.get("atr") or 0
    abv = (b["c"] / b["e20"] - 1) * 100 if b.get("e20") else 0
    if (atr and (b["c"] - b["e20"]) / atr > 4) or abv > 60: md.append(f"{abv:.0f}% di atas EMA20 (rawan koreksi)")
    if atr and atr / b["c"] * 100 > 15: md.append(f"sangat liar (gerak harian {atr / b['c'] * 100:.0f}%)")
    if len(d) < 120: md.append(f"koin baru ({len(d)} hari)")
    if not coin.isascii() or not coin.isalnum(): md.append("nama tidak umum (sering koin meme)")
    if not hi and not md:
        return None
    return ("BERBAHAYA" if hi else "HATI-HATI", hi + md)


def t_sim(d, min_liq, fee, flt="off"):
    tr, i, cost, state = [], 210, 2 * fee * 100, dict(type="NONE")
    sig = lambda k: d[k]["c"] > d[k]["hh55"] and (d[k]["liq"] is None or d[k]["liq"] >= min_liq) and f_ok(d[k], flt)  # noqa: E731
    while i < len(d):
        if not sig(i):
            i += 1; continue
        if i == len(d) - 1:
            state = dict(type="BUY"); break
        en = d[i + 1]["o"]; sl = en - 2 * d[i]["atr"]; x = t_exit(d, i + 1, sl)
        if x is None:
            state = dict(type="HOLD", en=en, sl=sl); break
        pnl = (x["px"] - en) / en * 100 - cost
        tr.append(dict(pnl=pnl, win=pnl > 0, i=i, t=d[i]["t"], te=d[x["end"]]["t"]))
        if x["end"] == len(d) - 1:
            state = dict(type="JUAL", en=en, px=x["px"], why=x["why"], pnl=pnl); break
        i = x["end"] + 1
    return tr, state


def lab_stats(tr):
    n = len(tr)
    if not n:
        return dict(n=0, wr=None, avg=None, pf=None)
    g = sum(x["pnl"] for x in tr if x["pnl"] > 0); l = -sum(x["pnl"] for x in tr if x["pnl"] < 0)
    return dict(n=n, wr=sum(1 for x in tr if x["pnl"] > 0) / n * 100, avg=sum(x["pnl"] for x in tr) / n, pf=g / l if l else None)


def main_trend():
    topic = env("NTFY_TOPIC", "")
    if not topic:
        sys.exit("NTFY_TOPIC belum diisi di GitHub Secrets.")
    test = env("TEST", "false").lower() == "true"
    fee = float(env("FEE", "0.33")) / 100
    min_liq = float(env("MIN_LIQ", "1000000"))
    max_n = max(10, min(300, int(float(env("MAX_COINS", "150")))))
    modal = float(env("MODAL", "0") or 0); risk_p = float(env("RISK_PCT", "1")) / 100
    lev = max(1, int(float(env("LEVERAGE", "3"))))
    flt = env("TREND_FILTER", "ema200").lower()
    try:
        br = btc_regime()
    except Exception as e:  # noqa: BLE001
        br = {}; print(f"Data BTC untuk filter gagal: {e}")
    url = env("SCANNER_URL", "")
    aj = ajaib_coins()
    coins = top_coins(max_n, aj); rate = idr_rate()
    print(f"Koin dipindai: {len(coins)} ({'daftar Ajaib' if aj else 'teramai Binance, daftar Ajaib belum ada'})")
    dmap = {}
    try:
        risk, mode, mnotes = macro(klines("BTCUSDT", "1d", 500))
        mline = f"Kondisi makro: {mode.upper()} ({risk}/100) - {'; '.join(mnotes)}"
    except Exception as e:  # noqa: BLE001
        mode, mline = "?", f"Kondisi makro tidak tersedia ({e})"
    print(mline)
    recs, allt, t0s, t1s = [], [], [], []
    for coin in coins:
        try:
            raw = klines(coin + "USDT", "1d", 1000)
            if not raw or len(raw) < 270 or all(.95 < x["c"] < 1.05 for x in raw[-300:]):
                continue
            d = closed(indicators(raw))
            add_hh55(d); enrich(d, [], {}, "1d")
            for r_ in d:
                r_["b200"], r_["b50"] = br.get(r_["t"], (None, None))
            tr, st = t_sim(d, min_liq, fee, flt)
            dmap[coin] = d
            for t in tr:
                t["c"] = coin
            allt += tr
            t0s.append(d[min(210, len(d) - 1)]["t"]); t1s.append(d[-1]["t"])
            L = d[-1]
            if st["type"] == "BUY":
                lk = raw[-1]
                st["en"] = lk["o"] if lk["ct"] >= time.time() * 1000 else lk["c"]; st["sl"] = st["en"] - 2 * L["atr"]
            recs.append(dict(coin=coin, st=st, e20=L["e20"], atr=L["atr"], liq=L["liq"] or 0, cs=lab_stats(tr),
                             dz=danger(coin, d, min_liq)))
        except Exception as e:  # noqa: BLE001
            print(f"  {coin}: {e}")
        time.sleep(0.1)
    if t0s:  # satu tanggal potong untuk semua koin: 30% waktu terakhir = data baru
        cut_t = min(t0s) + (max(t1s) - min(t0s)) * .7
        for t in allt:
            t["is"] = t["t"] < cut_t
    by = {}
    for t in allt:
        by[t["c"]] = by.get(t["c"], 0) + t["pnl"]
    top3 = [c for c, _ in sorted(by.items(), key=lambda x: -x[1])[:3]]
    A, OOS = lab_stats(allt), lab_stats([t for t in allt if not t["is"]])
    EX = lab_stats([t for t in allt if t["c"] not in top3])
    why = []
    if A["n"] < 200: why.append("trade < 200")
    if not (A["avg"] or -1) >= .3: why.append("rata-rata < +0,3%")
    if not (A["pf"] or 0) >= 1.2: why.append("PF < 1,2")
    if OOS["n"] < 30: why.append("data baru < 30 trade")
    elif not (OOS["avg"] or -1) > 0: why.append("rugi di data baru")
    if not (EX["avg"] or -1) > 0: why.append("bergantung 3 koin")
    ok = not why
    try:
        jn, javg, jopen = update_journal([r for r in recs if r["st"]["type"] == "BUY"] if ok else [], dmap, fee)
        jline = f"Jurnal robot: {jn}/30 trade selesai" + (f", rata-rata {javg:+.2f}%" if javg is not None else "") + f", {jopen} berjalan."
    except Exception as e:  # noqa: BLE001
        jline = f"Jurnal robot gagal diperbarui ({e})."
    print(jline)
    try:
        check_positions(topic, env("SCANNER_URL", ""), idr_rate(), daily=True)
    except Exception as e:  # noqa: BLE001
        print(f"Cek posisi gagal: {e}")
    # REM OTOMATIS: 50 trade terakhir yang sudah selesai. Rata-rata <= 0 = fase lemah
    done = sorted(allt, key=lambda t: t["te"])
    R50 = lab_stats(done[-50:])
    weak = R50["n"] >= 30 and not (R50["avg"] or -1) > 0
    base_r = risk_p
    rnote = []
    if weak: rnote.append("fase lemah")
    if mode in ("waspada", "bahaya"): rnote.append(f"makro {mode}")
    if rnote: risk_p = min(risk_p, .005)
    thin = not ((OOS["avg"] or -1) >= 1)
    phase = (f"Fase sekarang (50 trade terakhir): {R50['n']} trade, rata-rata {(R50['avg'] or 0):+.2f}%"
             + (" -> REM AKTIF" if weak else "") + (f" | filter BTC: {flt}" if flt != "off" else ""))
    print(f"Uji kelayakan: {A} | data baru {OOS} | tanpa 3 koin {EX} | lolos={ok} | {phase}")
    nw = datetime.now(WIB)
    stamp = f"{nw.day} {'Jan Feb Mar Apr Mei Jun Jul Agu Sep Okt Nov Des'.split()[nw.month - 1]} {nw:%H:%M} WIB"
    buys = sorted([r for r in recs if r["st"]["type"] == "BUY"], key=lambda r: -r["liq"])
    sells = [r for r in recs if r["st"]["type"] == "JUAL"]
    if buys and ok:
        lines = []
        for r in buys[:8]:
            s = r["st"]; slp = (s["en"] - s["sl"]) / s["en"]
            size = f" | posisi ~{rp(min(modal, modal * risk_p / slp) / rate, rate)}" if modal and rate and slp > 0 else ""
            safe = max(1, min(2 if thin else 10, int(1 / (2 * slp + .005)))) if slp > 0 else 1
            L = min(lev, safe); liq = s["en"] * (1 - 1 / L + .005)
            marg = f", margin ~{rp(modal * risk_p / slp / L / rate, rate)}" if modal and rate and slp > 0 else ""
            fut = ("  FUTURES: DITAHAN (fase lemah). Ambil di spot saja." if weak else
                   f"  FUTURES: LONG {L}x isolated (maks {safe}x{', dibatasi karena keunggulan tipis' if thin else ''}){marg}, likuidasi ~{rp(liq, rate)} | SL & TP sama dengan spot")
            dz = r.get("dz")
            warn = f"  !! {dz[0]}: {'; '.join(dz[1])}" + (" -> sebaiknya dilewati\n" if dz[0] == "BERBAHAYA" else " -> pakai ukuran lebih kecil\n") if dz else ""
            lines.append(f"{r['coin']}\n" + warn + f"  SPOT: beli ~{rp(s['en'], rate)} | CL {rp(s['sl'], rate)} ({-slp * 100:.1f}%) | jual bila harian tutup < EMA20 (kini {rp(r['e20'], rate)}){size}\n" + fut)
        more = f"\n+{len(buys) - 8} koin lain, lihat web scanner." if len(buys) > 8 else ""
        notify(topic, f"{'BUY' if weak else 'BUY / LONG'} hari ini: {', '.join(r['coin'] for r in buys[:5])}",
               "\n".join(lines) + more + f"\n\nStrategi lolos uji ({A['n']} trade, rata-rata {A['avg']:+.2f}%/trade). {stamp}\n{mline}\n{phase}\n"
               + (f"Risiko diturunkan ke {risk_p * 100:.1f}% modal ({', '.join(rnote)}).\n" if rnote and base_r > risk_p else "")
               + ("Makro BAHAYA: kecilkan ukuran posisi (risiko 0,5%) atau tunggu.\n" if mode == "bahaya" else "")
               + "Masuk sebelum harga naik >3% dari harga buka. Pasang order stop di Ajaib. Futures: LONG saja, jangan buka koin yang sama di spot dan futures. "
               "Win rate strategi ini rendah (sering kena CL kecil), profit dari sedikit trade besar. Bukan nasihat keuangan.", url)
    if sells:
        notify(topic, f"JUAL / TUTUP LONG hari ini: {', '.join(r['coin'] for r in sells[:6])}",
               "\n".join(f"{r['coin']}: {r['st']['why']}. Hasil strategi {r['st']['pnl']:+.1f}%." for r in sells)
               + f"\n\nKalau Anda memegang koin ini (spot) atau punya posisi LONG (futures), tutup sekarang. {stamp}", url, priority="high")
    if test or (buys and not ok):
        msg = (f"Robot Trend harian berjalan. {len(recs)} koin dipindai.\n"
               f"BUY: {len(buys)} | JUAL: {len(sells)} | posisi berjalan: {sum(r['st']['type'] == 'HOLD' for r in recs)}\n"
               f"Uji kelayakan: {'LOLOS' if ok else 'TIDAK LOLOS (' + ', '.join(why) + ')'}\n"
               f"Semua data: {A['n']} trade, win {A['wr'] or 0:.0f}%, rata-rata {A['avg'] or 0:+.2f}%/trade.\n{phase}\n{jline}\n{mline}\n"
               + ("BUY ditahan karena strategi sedang tidak lolos uji.\n" if buys and not ok else "") + stamp)
        notify(topic, "Status robot scanner", msg, url, priority="default")
    print(f"Selesai: {len(buys)} BUY, {len(sells)} JUAL, lolos={ok}")


if __name__ == "__main__":
    _s = env("STRATEGI", "trend")
    main_trend() if _s == "trend" else main_posisi() if _s == "posisi" else main()
