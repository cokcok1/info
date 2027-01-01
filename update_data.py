import csv
import datetime
import html
import io
import json
import os
from zoneinfo import ZoneInfo
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

OUT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json")

RSS = "http://rthk9.rthk.hk/rthk/news/rss/"

# 分類: [(來源名稱, 網址, 最多幾多條)]
FEEDS = {
    "hk": [("RTHK 港聞", RSS + "c_expressnews_clocal.xml", 20)],
    "intl": [
        ("RTHK 國際", RSS + "c_expressnews_cinternational.xml", 10),
        ("RTHK 財經", RSS + "c_expressnews_cfinance.xml", 10),
    ],
    "ca": [("CBC Calgary", "https://www.cbc.ca/webfeed/rss/rss-canada-calgary", 20)],
}

WEATHER_CODES = {
    0: "晴朗", 1: "大致晴朗", 2: "局部多雲", 3: "多雲",
    45: "有霧", 48: "霧凇", 51: "微雨", 61: "小雨",
    71: "小雪", 73: "中雪", 75: "大雪", 80: "陣雨", 85: "陣雪",
}


def is_recipe_item(title, desc=""):
    txt = f"{title} {desc}"
    bad = ("食譜", "家常", "炆", "蒸水蛋", "五花腩", "牛肋條", "做法簡單", "下飯菜式")
    return any(k in txt for k in bad)

def clean_text(raw, limit=400, fallback=""):
    if not raw:
        return fallback
    text = html.unescape(raw)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return fallback
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text

def fetch_text(url, timeout=12, accept=None):
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
    }
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")

def get_weather():
    url = (
        "https://api.open-meteo.com/v1/forecast"
        "?latitude=51.0447&longitude=-114.0719"
        "&current=temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code"
        "&daily=weather_code,temperature_2m_max,temperature_2m_min"
        "&timezone=America/Edmonton"
    )
    raw = json.loads(fetch_text(url))
    cur = raw.get("current", {})
    daily = raw.get("daily", {})
    code = cur.get("weather_code", 3)
    hi = daily.get("temperature_2m_max", [None])[0]
    lo = daily.get("temperature_2m_min", [None])[0]
    return {
        "temp": f"{round(cur.get('temperature_2m', 0))}°C",
        "desc": WEATHER_CODES.get(code, f"天氣碼 {code}"),
        "feels": f"{round(cur.get('apparent_temperature', 0))}°C",
        "hl": f"{round(hi)}°C / {round(lo)}°C" if hi is not None and lo is not None else "--",
        "hum": f"{cur.get('relative_humidity_2m', '--')}%",
        "forecast3": [
            {
                "date": (daily.get("time", []) + [None]*4)[i][5:],
                "desc": WEATHER_CODES.get((daily.get("weather_code", []) + [None]*4)[i], ""),
                "hi": round((daily.get("temperature_2m_max", []) + [None]*4)[i]) if (daily.get("temperature_2m_max", []) + [None]*4)[i] is not None else None,
                "lo": round((daily.get("temperature_2m_min", []) + [None]*4)[i]) if (daily.get("temperature_2m_min", []) + [None]*4)[i] is not None else None,
            }
            for i in (1, 2, 3)
        ],
        "wind": f"{round(cur.get('wind_speed_10m', 0))} km/h",
    }

def downsample(vals, max_pts=28):
    if len(vals) <= max_pts:
        return [round(v, 4) for v in vals]
    step = (len(vals) - 1) / float(max_pts - 1)
    return [round(vals[int(round(i * step))], 4) for i in range(max_pts)]

def fetch_yahoo_intraday(symbol):
    hosts = ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]
    enc = urllib.parse.quote(symbol)
    for host in hosts:
        try:
            url = f"https://{host}/v8/finance/chart/{enc}?range=1d&interval=15m"
            raw = json.loads(fetch_text(url, timeout=10, accept="application/json"))
            results = raw.get("chart", {}).get("result") or []
            if not results:
                continue
            res = results[0]
            meta = res.get("meta", {})
            price = meta.get("regularMarketPrice")
            prev = meta.get("chartPreviousClose") or meta.get("previousClose")
            quotes = res.get("indicators", {}).get("quote") or [{}]
            closes = quotes[0].get("close") or []
            clean_pts = [float(v) for v in closes if v is not None]
            spark = downsample(clean_pts, max_pts=28) if clean_pts else []
            if price is None and clean_pts:
                price = clean_pts[-1]
            if price is None:
                continue
            chg_str = ""
            if prev:
                pct = ((float(price) - float(prev)) / float(prev)) * 100
                sign = "+" if pct >= 0 else ""
                chg_str = f"{sign}{pct:.2f}%"
            return float(price), chg_str, spark
        except Exception:
            continue
    return None, "", []

def fetch_stooq_quote(stooq_sym):
    url = f"https://stooq.com/q/l/?s={urllib.parse.quote(stooq_sym)}&f=sd2t2ohlcv&h&e=csv"
    text = fetch_text(url, timeout=10)
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        return None, ""
    r = rows[0]
    try:
        close_v = float(r.get("Close") or "")
        open_v = float(r.get("Open") or "")
    except ValueError:
        return None, ""
    chg_str = ""
    if open_v:
        pct = ((close_v - open_v) / open_v) * 100
        sign = "+" if pct >= 0 else ""
        chg_str = f"{sign}{pct:.2f}%"
    return close_v, chg_str

def get_markets():
    rows = []
    specs = [
        ("道瓊斯指數", "^DJI", "^dji", "^DJI", "{:,.2f}"),
        ("標普 500", "^GSPC", "^spx", "^GSPC", "{:,.2f}"),
        ("納斯達克", "^IXIC", "^ndq", "^IXIC", "{:,.2f}"),
    ]
    for label, y_sym, s_sym, disp, fmt in specs:
        price, chg, spark = fetch_yahoo_intraday(y_sym)
        if price is None:
            price, chg = fetch_stooq_quote(s_sym)
            spark = []
        if price is not None:
            rows.append({"name": label, "symbol": disp, "price": fmt.format(price), "change": chg, "spark": spark})
        else:
            rows.append({"name": label, "symbol": disp, "price": "--", "change": "", "spark": []})

    cad_price = "--"
    cad_chg = ""
    cad_spark = []
    price, chg, spark = fetch_yahoo_intraday("CADUSD=X")
    if price is not None:
        cad_price = f"{price:.4f}"
        cad_chg = chg
        cad_spark = spark
    else:
        try:
            fx = json.loads(fetch_text("https://api.frankfurter.app/latest?from=CAD&to=USD", timeout=10))
            rate = fx.get("rates", {}).get("USD")
            if rate:
                cad_price = f"{float(rate):.4f}"
        except Exception:
            pass

    rows.append({"name": "加幣兌美元", "symbol": "CAD / USD", "price": cad_price, "change": cad_chg, "spark": cad_spark})
    return rows

def parse_rss(xml_text, source_name, limit=400):
    root = ET.fromstring(xml_text)
    items = []
    for item in root.findall(".//item"):
        title_el = item.find("title")
        desc_el = item.find("description")
        if title_el is not None and title_el.text:
            title = clean_text(title_el.text, limit=400)
            raw_desc = desc_el.text if desc_el is not None else ""
            desc = clean_text(raw_desc, limit=1200, fallback=title)
            items.append({"title": title, "desc": desc, "source": source_name})
        if len(items) >= limit:
            break
    return items

def get_news():
    try:
        with open(OUT_PATH, encoding="utf-8") as f:
            old = json.load(f).get("news", {})
    except Exception:
        old = {}
    result = {}
    for cat, sources in FEEDS.items():
        articles = []
        for source_name, u, limit in sources:
            try:
                found = parse_rss(fetch_text(u), source_name, limit=limit)
                print(source_name, len(found))
                articles += found
            except Exception as e:
                print(source_name, "FAILED:", e)
        # 今次攞唔到就保留上次嘅新聞
        result[cat] = articles or old.get(cat, [])
    return result

def main():
    payload = {
        "updated": datetime.datetime.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d %H:%M"),
        "weather": get_weather(),
        "markets": get_markets(),
        "news": get_news(),
    }
    with open(OUT_PATH + ".tmp", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(OUT_PATH + ".tmp", OUT_PATH)
    print("WROTE:", OUT_PATH)

if __name__ == "__main__":
    main()
