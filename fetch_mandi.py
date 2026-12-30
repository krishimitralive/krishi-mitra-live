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
MAX_AGE_DAYS = 21
MAX_MARKETS_PER_COMMODITY_PER_STATE = 6

# Priority farming states: Gujarat FIRST so Gujarat farmers always get complete live data!
PRIORITY_STATES = [
    "Gujarat",
    "Maharashtra",
    "Madhya Pradesh",
    "Rajasthan",
    "Uttar Pradesh",
    "Punjab",
    "Haryana",
    "Karnataka",
    "Andhra Pradesh",
    "Telangana",
    "Tamil Nadu",
    "West Bengal",
    "Bihar",
    "NCT of Delhi",
]

DEEP_FETCH_STATES = {"Gujarat", "Maharashtra", "Madhya Pradesh", "Rajasthan", "Uttar Pradesh"}

IST = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime.now(IST)
today_date = now_ist.date()
today_str = now_ist.strftime("%Y-%m-%d")


def load_existing():
    if os.path.exists(OUT_FILE):
        try:
            with open(OUT_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {"history": {}, "records": []}


def parse_price(val):
    try:
        return int(float(str(val or "0").replace(",", "").strip()))
    except Exception:
        return 0


def parse_arrival_date(raw):
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except Exception:
            continue
    return None


def slim_record(r):
    """Keep only needed fields so live_mandi.json stays tiny & loads in <1s on mobile!"""
    modal = parse_price(r.get("modal_price"))
    mn = parse_price(r.get("min_price")) or modal
    mx = parse_price(r.get("max_price")) or modal
    mn = min(mn, modal)
    mx = max(mx, modal)
    return {
        "state": str(r.get("state") or "").strip(),
        "district": str(r.get("district") or "").strip(),
        "market": str(r.get("market") or "").strip(),
        "commodity": str(r.get("commodity") or "").strip(),
        "variety": str(r.get("variety") or "").strip(),
        "arrival_date": str(r.get("arrival_date") or "").strip(),
        "min_price": str(mn),
        "max_price": str(mx),
        "modal_price": str(modal),
    }


def fetch_json(params_dict):
    params = urllib.parse.urlencode(params_dict)
    url = f"https://api.data.gov.in/resource/{RESOURCE_ID}?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) KrishiMitraLive/2.3",
            "Accept": "application/json",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=35) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:
                wait = (attempt + 1) * 12
                print(f"Rate limited (429). Waiting {wait}s before retry...")
                time.sleep(wait)
                continue
            raise
    return {"records": []}


def fetch_state_records(state_name, limit=1000):
    data1 = fetch_json({
        "api-key": API_KEY,
        "format": "json",
        "limit": limit,
        "offset": 0,
        "filters[state]": state_name,
    })
    recs = data1.get("records", [])
    if not isinstance(recs, list):
        recs = []

    if len(recs) >= limit and state_name in DEEP_FETCH_STATES:
        time.sleep(3)
        try:
            data2 = fetch_json({
                "api-key": API_KEY,
                "format": "json",
                "limit": limit,
                "offset": limit,
                "filters[state]": state_name,
            })
            recs2 = data2.get("records", [])
            if isinstance(recs2, list) and recs2:
                recs.extend(recs2)
        except Exception as exc:
            print(f"[{state_name}] page 2 skipped: {exc}")

    return recs


def fetch_all_states():
    if not API_KEY:
        raise RuntimeError("DATA_GOV_API_KEY secret missing!")

    all_records = []
    fetched_states = set()

    for idx, st in enumerate(PRIORITY_STATES):
        if idx > 0:
            time.sleep(3)
        try:
            recs = fetch_state_records(st, limit=1000)
            if recs:
                all_records.extend(recs)
                fetched_states.add(st.lower())
                comms = {str(r.get("commodity") or "").strip() for r in recs if isinstance(r, dict)}
                print(f"[{st}] fetched {len(recs)} live records across {len(comms)} commodities")
            else:
                print(f"[{st}] 0 records returned today")
        except urllib.error.HTTPError as e:
            if e.code == 429:
                print(f"[{st}] skipped after 429 rate-limit; keeping {len(all_records)} records so far")
                time.sleep(8)
                continue
            print(f"[{st}] HTTP error {e.code}; continuing")
        except Exception as exc:
            print(f"[{st}] fetch error: {exc}; continuing")

    if not all_records:
        time.sleep(5)
        data = fetch_json({
            "api-key": API_KEY,
            "format": "json",
            "limit": 1000,
            "offset": 0,
        })
        recs = data.get("records", [])
        if isinstance(recs, list):
            all_records.extend(recs)

    return all_records, fetched_states


def record_key(r):
    st = str(r.get("state") or "").strip().lower()
    mkt = str(r.get("market") or r.get("district") or "").strip().lower()
    comm = str(r.get("commodity") or "").strip().lower()
    if not st or not mkt or not comm:
        return None
    return (st, mkt, comm)


def merge_records_keep_previous(existing_records, new_records):
    """
    Merge per (state, market, commodity):
    - Keeps yesterday's/recent record WITH its exact arrival_date until today's fresh price arrives!
    - Replaces immediately when a newer or same-date record arrives today.
    - Caps per (state, commodity) so EVERY low-priced & high-priced crop gets guaranteed slots,
      while keeping live_mandi.json fast & compact for mobile browsers!
    """
    cutoff = today_date - timedelta(days=MAX_AGE_DAYS)
    merged = {}

    def ingest(rec_list, prefer_on_tie=False):
        for r in rec_list:
            if not isinstance(r, dict):
                continue
            if parse_price(r.get("modal_price")) <= 0:
                continue
            key = record_key(r)
            if not key:
                continue
            dt = parse_arrival_date(r.get("arrival_date"))
            if dt is not None and dt < cutoff:
                continue
            dt_ord = dt.toordinal() if dt is not None else 0
            cur = merged.get(key)
            if cur is None:
                merged[key] = (dt_ord, slim_record(r))
            else:
                cur_ord, _ = cur
                if dt_ord > cur_ord or (prefer_on_tie and dt_ord >= cur_ord):
                    merged[key] = (dt_ord, slim_record(r))

    ingest(existing_records or [], prefer_on_tie=False)
    ingest(new_records or [], prefer_on_tie=True)

    by_state_comm = {}
    for (st, _, comm), (dt_ord, rec) in merged.items():
        by_state_comm.setdefault(st, {}).setdefault(comm, []).append((dt_ord, rec))

    final_records = []
    priority_lower = [s.lower() for s in PRIORITY_STATES]
    ordered_states = [s for s in priority_lower if s in by_state_comm] + [
        s for s in sorted(by_state_comm.keys()) if s not in priority_lower
    ]

    for st in ordered_states:
        comm_map = by_state_comm[st]
        cap = 8 if st == "gujarat" else MAX_MARKETS_PER_COMMODITY_PER_STATE
        for comm in sorted(comm_map.keys()):
            items = comm_map[comm]
            items.sort(key=lambda x: (x[0], parse_price(x[1].get("modal_price"))), reverse=True)
            for _, rec in items[:cap]:
                final_records.append(rec)

    return final_records


def update_history(history, key, modal, date_iso):
    hist_list = history.get(key, [])
    if not isinstance(hist_list, list):
        hist_list = []
    by_d = {}
    for h in hist_list:
        if isinstance(h, dict) and h.get("date") and parse_price(h.get("price")) > 0:
            by_d[str(h["date"])] = parse_price(h["price"])
    by_d[date_iso] = modal
    sorted_dates = sorted(by_d.keys())[-7:]
    history[key] = [{"date": d, "price": by_d[d]} for d in sorted_dates]


def main():
    existing = load_existing()
    old_history = existing.get("history", {})
    if not isinstance(old_history, dict):
        old_history = {}

    new_records, fetched_states = fetch_all_states()

    if not new_records and existing.get("records"):
        print("No new records fetched today; preserving existing live_mandi.json")
        return

    records = merge_records_keep_previous(existing.get("records", []), new_records)

    # Keep history compact: only preserve active keys present in merged records!
    active_keys = set()
    state_best = {}
    history = {}

    for r in records:
        market = str(r.get("market") or "").strip().lower()
        st_name = str(r.get("state") or "").strip().lower()
        comm = str(r.get("commodity") or "").strip().lower()
        modal = parse_price(r.get("modal_price"))
        if not comm or modal <= 0:
            continue
        dt = parse_arrival_date(r.get("arrival_date"))
        rec_date_iso = dt.strftime("%Y-%m-%d") if dt is not None else today_str
        if market:
            mk = f"{market}__{comm}"
            active_keys.add(mk)
            if mk in old_history and mk not in history:
                history[mk] = old_history[mk]
            update_history(history, mk, modal, rec_date_iso)
        if st_name:
            sk_name = f"state:{st_name}__{comm}"
            active_keys.add(sk_name)
            sk = (sk_name, rec_date_iso)
            if modal > state_best.get(sk, 0):
                state_best[sk] = modal

    for (hkey, d_iso), modal in state_best.items():
        if hkey in old_history and hkey not in history:
            history[hkey] = old_history[hkey]
        update_history(history, hkey, modal, d_iso)

    output = {
        "app": "Krishi Mitra Live",
        "updated_at": now_ist.strftime("%Y-%m-%d %H:%M IST"),
        "count": len(records),
        "records": records,
        "history": history,
    }

    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, separators=(",", ":"))

    size_kb = os.path.getsize(OUT_FILE) / 1024.0
    gj_comms = {
        str(r.get("commodity") or "").strip()
        for r in records
        if str(r.get("state") or "").strip().lower() == "gujarat"
    }
    print(f"Saved {len(records)} live records ({size_kb:.1f} KB, Gujarat commodities: {len(gj_comms)}) to {OUT_FILE}")


if __name__ == "__main__":
    main()
