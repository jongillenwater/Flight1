"""France fare tracker: open-jaw MEX -> Lyon/Geneva, Marseille -> MEX (2 adults, MXN)."""
import csv, datetime as dt, json, os, sys, urllib.parse, urllib.request

ADULTS = 2
DEPART = ["2027-03-18", "2027-03-19", "2027-03-20", "2027-03-21"]
RETURN = ["2027-03-31", "2027-04-01", "2027-04-02", "2027-04-03"]
MIN_LAYOVER = 60            # minutes
MAX_DURATION = 24 * 60      # minutes, per direction
DROP_ALERT = 0.08           # alert on an 8% drop from the lowest seen
TARGET = float(os.getenv("TARGET_MXN") or 0)
HISTORY = "history.csv"
FIELDS = ["checked", "kind", "depart", "return", "price_mxn", "verified", "outbound", "inbound", "link"]


def get(url, params):
    with urllib.request.urlopen(url + "?" + urllib.parse.urlencode(params), timeout=120) as r:
        return json.load(r)


def search(extra):
    data = get("https://serpapi.com/search.json", {
        "engine": "google_flights", "api_key": os.environ["SERPAPI_KEY"],
        "adults": ADULTS, "currency": "MXN", "hl": "en", "gl": "mx", **extra})
    if "error" in data and "hasn't returned any results" not in data["error"]:
        raise RuntimeError(data["error"])
    link = data.get("search_metadata", {}).get("google_flights_url", "")
    options = data.get("best_flights", []) + data.get("other_flights", [])
    return sorted((o for o in options if o.get("price")), key=lambda o: o["price"]), link


def ok(option):
    legs = option["flights"]
    changes_airport = any(a["arrival_airport"]["id"] != b["departure_airport"]["id"]
                          for a, b in zip(legs, legs[1:]))
    short = any(l["duration"] < MIN_LAYOVER for l in option.get("layovers", []))
    return not (changes_airport or short or option.get("total_duration", 0) > MAX_DURATION)


def describe(option):
    legs = option["flights"]
    route = "-".join([legs[0]["departure_airport"]["id"]] + [l["arrival_airport"]["id"] for l in legs])
    waits = ", ".join(f'{l["id"]} {l["duration"]}m' for l in option.get("layovers", []))
    hours, mins = divmod(option.get("total_duration", 0), 60)
    airlines = "/".join(dict.fromkeys(l["airline"] for l in legs))
    return f'{legs[0]["departure_airport"]["time"]} {route} {airlines} {hours}h{mins:02d} [{waits or "nonstop"}]'


def multi_city(depart, back, out_of):
    first = {"departure_id": "MEX", "arrival_id": "LYS,GVA", "date": depart}
    if depart == "2027-03-18":
        first["times"] = "18,23"    # evening only
    legs = [first, {"departure_id": out_of, "arrival_id": "MEX", "date": back}]
    return {"type": 3, "multi_city_json": json.dumps(legs)}


def row(kind, depart, back, price, out, link, inbound="", verified="no"):
    return dict(zip(FIELDS, [dt.date.today().isoformat(), kind, depart, back, price,
                             verified, describe(out), inbound, link]))


def main_run():
    found = []
    for depart in DEPART:
        for back in RETURN:
            params = multi_city(depart, back, "MRS")
            options, link = search(params)
            good = [o for o in options if ok(o)]
            if good:
                found.append((good[0]["price"], depart, back, good[0], link, params))
    found.sort(key=lambda f: f[0])
    rows, verified = [], 0
    for i, (price, depart, back, out, link, params) in enumerate(found):
        # Check the flight home for the cheapest dates (max 3 extra searches)
        if i < 3 and verified < 2 and out.get("departure_token"):
            returns, _ = search({**params, "departure_token": out["departure_token"]})
            good = [o for o in returns if ok(o)]
            if good:
                verified += 1
                rows.append(row("open-jaw", depart, back, good[0]["price"], out, link,
                                describe(good[0]), "yes"))
            continue
        rows.append(row("open-jaw", depart, back, price, out, link))
    return rows


def benchmark_run():
    rows = []
    for depart, back in [("2027-03-19", "2027-04-01"), ("2027-03-20", "2027-04-02")]:
        for kind, params in [
            ("paris-round-trip", {"type": 1, "departure_id": "MEX", "arrival_id": "CDG,ORY",
                                  "outbound_date": depart, "return_date": back}),
            ("home-from-paris", multi_city(depart, back, "CDG,ORY")),
        ]:
            options, link = search(params)
            good = [o for o in options if ok(o)]
            if good:
                rows.append(row(kind, depart, back, good[0]["price"], good[0], link))
    return rows


def notify(text):
    print(text)
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if token and chat:
        get(f"https://api.telegram.org/bot{token}/sendMessage", {"chat_id": chat, "text": text[:4000]})


def summary(r):
    check = "" if r["verified"] == "yes" else " (flight home not checked)"
    home = f'\nHome: {r["inbound"]}' if r["inbound"] else ""
    return (f'${float(r["price_mxn"]):,.0f} MXN for {ADULTS}, {r["depart"]} to {r["return"]}{check}\n'
            f'Out: {r["outbound"]}{home}\n{r["link"]}')


def alert_reason(best, previous_low):
    if previous_low is None:
        return "First reading"
    if TARGET and best <= TARGET:
        return "At or under your target"
    if best <= previous_low * (1 - DROP_ALERT):
        return "Price drop"
    return None


def main():
    benchmark = os.getenv("MODE") == "benchmark"
    rows = benchmark_run() if benchmark else main_run()
    if not rows:
        notify("Fare tracker: no flights passed the filters this run.")
        return
    old = []
    if os.path.exists(HISTORY):
        with open(HISTORY, newline="") as f:
            old = list(csv.DictReader(f))
    with open(HISTORY, "a", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        if not old:
            w.writeheader()
        w.writerows(rows)
    if benchmark:
        notify("Weekly Paris comparison (trains not included)\n\n" + "\n\n".join(
            f'{r["kind"]}: {summary(r)}' for r in sorted(rows, key=lambda r: r["price_mxn"])[:2]))
        return
    pool = [r for r in rows if r["verified"] == "yes"] or rows
    best = min(pool, key=lambda r: r["price_mxn"])
    earlier = [r for r in old if r["kind"] == "open-jaw"]
    earlier = [r for r in earlier if r["verified"] == "yes"] or earlier
    low = min((float(r["price_mxn"]) for r in earlier), default=None)
    reason = alert_reason(best["price_mxn"], low)
    if reason:
        notify(f"{reason}\n\n{summary(best)}")
    else:
        print("No alert.\n" + summary(best))


if __name__ == "__main__":
    main()
