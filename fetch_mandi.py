import json
import os
import time
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone, timedelta

API_KEY = os.environ.get("DATA_GOV_API_KEY", "").strip()
RESOURCE_ID = "9ef84268-d588-465a-a308-a864a43d0070"
OUT_FILE = "live_mandi.json"

IST = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime.now(IST)
today_str = now_ist.strftime("%Y-%m-%d")

def load_existing():
    if os.path.exists(OUT_FILE):
        try:
            with open(OUT_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"history": {}, "records": []}

def fetch_page(limit, offset):
    params = urllib.parse.urlencode({
        "api-key": API_KEY,
        "format": "json",
        "limit": limit,
        "offset": offset
    })
    url = f"https://api.data.gov.in/resource/{RESOURCE_ID}?{params}"
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) KrishiMitraLive/1.0",
        "Accept": "application/json"
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                wait = (attempt + 1) * 10
                print(f"Rate limited (429). Waiting {wait}s before retry...")
                time.sleep(wait)
                continue
            raise
    return {"records": []}

def fetch_records(limit=1000, max_pages=3):
    if not API_KEY:
        raise RuntimeError("DATA_GOV_API_KEY secret missing!")
    all_records = []
    for page in range(max_pages):
        if page > 0:
            time.sleep(3)
        try:
            data = fetch_page(limit, page * limit)
        except urllib.error.HTTPError as e:
            if e.code == 429 and all_records:
                print(f"Stopped at page {page} due to 429; keeping {len(all_records)} records.")
                break
            raise
        recs = data.get("records", [])
        if not recs:
            break
        all_records.extend(recs)
        if len(recs) < limit:
            break
    return all_records

def main():
    existing = load_existing()
    history = existing.get("history", {})
    records = fetch_records()

    for r in records:
        market = (r.get("market") or "").strip().lower()
        comm = (r.get("commodity") or "").strip().lower()
        try:
            modal = int(float(r.get("modal_price", 0)))
        except Exception:
            modal = 0
        if not market or not comm or modal <= 0:
            continue
        key = f"{market}__{comm}"
        hist_list = history.get(key, [])
        hist_list = [h for h in hist_list if h.get("date") != today_str]
        hist_list.append({"date": today_str, "price": modal})
        history[key] = hist_list[-7:]

    output = {
        "app": "Krishi Mitra Live",
        "updated_at": now_ist.strftime("%Y-%m-%d %H:%M IST"),
        "count": len(records),
        "records": records,
        "history": history
    }

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False)

    print(f"Saved {len(records)} live records to {OUT_FILE}")

if __name__ == "__main__":
    main()
