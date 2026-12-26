#!/usr/bin/env python3
"""XBT Rental Price: the most to pay for rented BLAKE2b hashrate, from live prices.

Reads public prices and network figures every minute, and shows the highest rental price that
still gets XBT at the discount you want over buying it. It has no keys and cannot rent anything.

Settings (environment variables):
  SETTINGS  where to keep the page's settings (default settings.json)
  PORT      port to listen on (default 7154)
"""
import html
import json
import math
import os
import secrets
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs
from urllib.request import Request, urlopen

REFRESH = 60  # seconds between reads of the sources
OLD = 600     # after this many seconds without a new value, no advice is given on it
SATS = 100_000_000
HALVING = 210_000

# Each setting: label, explanation, default, lowest, highest
SETTINGS = {
    "discount": ("Discount wanted (%)", "Your reward for the 180-day lock, price risk and luck", 20, -100, 95),
    "hours": ("Rental length (hours)", "Allows for a difficulty change during the rental", 24, 1, 2160),
    "pool_fee": ("Pool fee (%)", "What your pool keeps", 0.5, 0, 50),
    "delivered": ("Hashrate delivered (%)", "Accepted work compared with what was advertised", 97, 1, 150),
    "mrr_fee": ("MRR fee (%)", "Added on top of the rig's price", 3, 0, 50),
    "sell_cost": ("Cost to sell XBT (%)", "Trading fee, spread and withdrawal", 0.5, 0, 50),
}


# ---- Sources ----

def get(url):
    request = Request(url, headers={"User-Agent": "rental-price/0.1", "Accept": "application/json"})
    with urlopen(request, timeout=15) as reply:
        return json.loads(reply.read(4_000_000))


def positive(value):
    value = float(value)
    if not (math.isfinite(value) and value > 0):
        raise ValueError("not a positive number")
    return value


def nonkyc():
    return {"xbt": positive(get("https://api.nonkyc.io/api/v2/ticker/XBT_USDT")["bid"])}


def xbt_live():
    venues = get("https://xbt.live/api/price")["venues"]
    return {"xbt": max(positive(v["bid"]) for v in venues if v.get("bid"))}


def coinbase():
    return {"btc": positive(get("https://api.coinbase.com/v2/prices/BTC-USD/spot")["data"]["amount"])}


def kraken():
    # XBT is Kraken's name for Bitcoin itself, not for the BLAKE2b chain
    return {"btc": positive(get("https://api.kraken.com/0/public/Ticker?pair=XBTUSD")["result"]["XXBTZUSD"]["b"][0])}


def hashes_from_bits(bits):
    """How many hashes a block takes on average, from a block's compact target. The difficulty that
    explorers show for this chain comes on two scales; this does not."""
    return 2 ** 256 / ((bits & 0xFFFFFF) * 2.0 ** (8 * ((bits >> 24) - 3)))


def mempool(base):
    def read():
        block = get(base + "/api/v1/blocks")[0]
        change = get(base + "/api/v1/difficulty-adjustment")
        rewards = get(base + "/api/v1/mining/reward-stats/144")
        count = int(rewards["endBlock"]) - int(rewards["startBlock"]) + 1
        return {
            "height": int(block["height"]),
            "hashes": positive(hashes_from_bits(int(block["bits"]))),
            "change": min(3.0, max(-0.75, float(change["difficultyChange"]) / 100)),
            "change_hours": max(0.0, float(change["remainingTime"]) / 3_600_000),
            "fees": max(0.0, float(rewards["totalFee"]) / count / SATS),
        }
    return read


def miningrigrentals():
    algo = get("https://www.miningrigrentals.com/api/v2/info/algos/blake2b")["data"]

    def sats(price):
        if price["currency"] != "BTC" or price["unit"] != "th*day":
            raise ValueError("unexpected unit")
        return positive(price["amount"]) * SATS

    prices = algo["stats"]["prices"]
    return {"lowest": sats(prices["lowest"]), "last": sats(prices["last"]), "average": sats(prices["last_10"])}


# Each figure: its name, and where to read it, best first
SOURCES = {
    "xbt": ("XBT price", [("NonKYC", nonkyc), ("xbt.live", xbt_live)]),
    "btc": ("BTC price", [("Coinbase", coinbase), ("Kraken", kraken)]),
    "network": ("Network", [("mempool.guide", mempool("https://mempool.guide")),
                            ("mempool.kilombino.com", mempool("https://mempool.kilombino.com"))]),
    "market": ("Rental market", [("MiningRigRentals", miningrigrentals)]),
}


class Feed:
    """The latest good answer for each figure, with where and when it came from."""

    def __init__(self, sources=SOURCES, clock=time.time):
        self.sources, self.clock = sources, clock
        self.latest = {}  # figure -> (values, source, time)

    def refresh(self, key):
        for source, read in self.sources[key][1]:
            try:
                self.latest[key] = (read(), source, self.clock())
                return
            except Exception as error:  # a source can fail in any way; try the next one
                print(f"{source}: {type(error).__name__}: {error}", file=sys.stderr)

    def run(self, key):
        while True:
            self.refresh(key)
            time.sleep(REFRESH)

    def start(self):
        for key in self.sources:
            threading.Thread(target=self.run, args=(key,), daemon=True).start()

    def problems(self):
        """(figures never read, figures that are old)"""
        latest, now = dict(self.latest), self.clock()
        return ([name for key, (name, _) in self.sources.items() if key not in latest],
                [name for key, (name, _) in self.sources.items() if key in latest and now - latest[key][2] > OLD])

    def values(self):
        return {name: value for values, _, _ in dict(self.latest).values() for name, value in values.items()}


# ---- The sum ----

def work_out(v, s):
    """Prices in BTC sats per TH/s per day, from the live values and the settings."""
    reward = 50 / 2 ** ((v["height"] + 1) // HALVING) + v["fees"]
    now = 1e12 * 86400 / v["hashes"] * reward * SATS  # XBT sats per TH/s per day
    after = max(0.0, 1 - v["change_hours"] / s["hours"])  # share of the rental after the change
    average = now * ((1 - after) + after / (1 + v["change"]))
    received = average * (1 - s["pool_fee"] / 100) * s["delivered"] / 100
    worth = received * (1 - s["sell_cost"] / 100) * v["xbt"] / v["btc"]
    fee = 1 + s["mrr_fee"] / 100
    most = worth * (1 - s["discount"] / 100)
    return {
        "earns": now, "most_with_fee": most, "most": most / fee,
        "offers": {name: {"price": v[name],
                          "discount": 1 - v[name] * fee / worth,
                          "break_even": v["xbt"] * v[name] * fee / worth}
                   for name in ("lowest", "last", "average")},
    }


def advice(result):
    most, offers = result["most"], result["offers"]
    if offers["last"]["price"] <= most:
        return "yes", "Good time to rent", "The last rental price is at or below your maximum."
    if offers["lowest"]["price"] <= most:
        return "some", "Some rigs are cheap enough", \
            "The cheapest rig is within your maximum, but the last rental price is above it."
    return "no", "Too expensive right now", \
        f"The cheapest rig is {offers['lowest']['price'] / most - 1:.0%} above your maximum."


# ---- Settings ----

def read_settings(path):
    settings = {key: float(default) for key, (_, _, default, _, _) in SETTINGS.items()}
    try:
        with open(path) as file:
            settings.update(check_settings(json.load(file)))
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, AttributeError) as error:
        print(f"Settings not read, using the defaults: {error}", file=sys.stderr)
    return settings


def check_settings(given):
    checked = {}
    for key, (label, _, _, low, high) in SETTINGS.items():
        if key not in given:
            continue
        try:
            value = float(given[key])
        except (TypeError, ValueError):
            raise ValueError(f"{label} must be a number") from None
        if not low <= value <= high:  # also refuses NaN
            raise ValueError(f"{label} must be from {low} to {high}")
        checked[key] = value
    return checked


def write_settings(path, settings):
    with open(path + ".new", "w") as file:
        json.dump(settings, file)
    os.replace(path + ".new", path)


# ---- Page ----

STYLE = """
* { box-sizing: border-box; }
body { background: #000; color: #fff; margin: 0; font-family: Arial, sans-serif; }
main { max-width: 760px; margin: 0 auto; padding: 0 10px 16px; }
header { background: #222; padding: 9px; border-radius: 0 0 10px 10px; text-align: center; }
h1 { margin: 0; font-size: 1.3em; }
h2 { margin: 0 0 10px; font-size: 1.1em; text-align: center; }
section { background: #333; border-radius: 10px; padding: 12px; margin-top: 10px; }
.advice { text-align: center; border: 2px solid #777; }
.advice h2 { font-size: 1.4em; margin-bottom: 4px; }
.advice p { margin: 0; color: #ccc; }
.yes { border-color: #66bb6a; } .yes h2 { color: #81c784; }
.some { border-color: #ffd95e; } .some h2 { color: #ffd95e; }
.no { border-color: #ff8a80; } .no h2 { color: #ff8a80; }
.most { display: flex; flex-wrap: wrap; justify-content: center; gap: 12px 44px; margin: 14px 0 4px; }
.most b { display: block; font-size: 2.3em; }
.most small, td small, label small { display: block; color: #aaa; }
.wide { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; background: #000; font-size: .92em; }
th, td { padding: 8px; text-align: right; border-bottom: 1px solid #444; }
th { color: #aaa; font-weight: normal; }
th:first-child, td:first-child { text-align: left; }
tr:last-child td { border-bottom: 0; }
.good { color: #81c784; } .old { color: #ff8a80; }
.note { font-size: small; color: #ccc; margin: 8px 0 0; }
form { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; }
label { font-size: .92em; }
input { font-size: 16px; padding: 8px; width: 100%; margin-top: 5px; background: #000; color: #fff; border: 1px solid #777; border-radius: 6px; }
button { grid-column: 1 / -1; justify-self: center; font-size: 1em; padding: 9px 26px; background: #3498db; color: #000; border: 0; border-radius: 6px; cursor: pointer; }
"""

# Only the live part is replaced, so a setting being typed is left alone
SCRIPT = """
setInterval(async () => {
	const live = document.getElementById('live');
	try {
		const reply = await fetch('live', { cache: 'no-store' });
		if (!reply.ok) throw 0;
		live.innerHTML = await reply.text();
		live.style.opacity = 1;
		document.getElementById('lost').hidden = true;
	} catch {
		live.style.opacity = .4;
		document.getElementById('lost').hidden = false;
	}
}, 15000);
"""


def ago(seconds):
    return f"{int(seconds)} s ago" if seconds < 120 else f"{int(seconds / 60)} min ago" if seconds < 7200 \
        else f"{int(seconds / 3600)} h ago"


def duration(hours):
    return f"{hours:.0f} hours" if hours < 48 else f"{hours / 24:.1f} days"


def live_part(feed, settings):
    missing, old = feed.problems()
    if missing:
        return (f"<section class='advice'><h2>Waiting for prices</h2><p>Not received yet: {', '.join(missing)}. "
                "If this lasts, check this server's internet connection.</p></section>")
    v = feed.values()
    result = work_out(v, settings)
    if old:
        kind, title, text = "no", "Prices are out of date", f"No recent update for: {', '.join(old)}. Don't rely on these."
    else:
        kind, title, text = advice(result)
    names = {"lowest": "Cheapest rig listed", "last": "Last rental", "average": "Average of last 10"}
    offers = "".join(
        f"<tr><td>{names[name]}</td><td{' class=good' if o['price'] <= result['most'] and not old else ''}>{o['price']:,.0f}</td>"
        f"<td>{o['discount']:.1%}</td><td>${o['break_even']:,.2f}</td></tr>" for name, o in result["offers"].items())
    figures = {
        "xbt": [("XBT price", f"${v['xbt']:,.2f}", "highest bid")],
        "btc": [("BTC price", f"${v['btc']:,.0f}", "")],
        "network": [
            ("Hashrate the difficulty is set for", f"{v['hashes'] / 600 / 1e15:,.1f} PH/s", f"block {v['height']:,}"),
            ("Next difficulty change", f"{v['change']:+.1%}", f"estimate, in {duration(v['change_hours'])}"),
            ("1 TH/s earns per day", f"{result['earns']:,.0f} XBT sats", "before fees and lost hashrate")],
    }
    now, latest = feed.clock(), feed.latest
    rows = "".join(
        f"<tr><td>{label}{f'<small>{note}</small>' if note else ''}</td><td>{value}</td>"
        f"<td{' class=old' if now - latest[key][2] > OLD else ''}>{latest[key][1]}<small>{ago(now - latest[key][2])}</small></td></tr>"
        for key, lines in figures.items() for label, value, note in lines)
    return f"""
<section class="advice {kind}"><h2>{title}</h2><p>{text}</p>
<div class="most"><div>Maximum price<b>{result['most']:,.0f}</b><small>for auto-rent, before MRR's fee</small></div>
<div>With MRR's fee<b>{result['most_with_fee']:,.0f}</b><small>for price alerts that include it</small></div></div>
<p class="note">BTC sats per TH/s per day</p></section>
<section><h2>Rental market</h2><div class="wide"><table>
<tr><th>MiningRigRentals, {ago(now - latest['market'][2])}</th><th>Price</th><th>Discount</th><th>Break-even XBT price</th></tr>{offers}</table></div>
<p class="note">Discount: how much cheaper than buying XBT now, after all costs. Break-even: you lose if XBT is below this
when you can sell, if BTC's price stays the same. Newly mined XBT is locked for about 180 days.</p></section>
<section><h2>Live figures</h2><div class="wide"><table>{rows}</table></div></section>"""


def page(feed, settings, token, message=""):
    fields = "".join(
        f"<label>{label}<small>{note}</small><input name='{key}' type='number' step='any' min='{low}' max='{high}' "
        f"value='{settings[key]:.10g}' required></label>" for key, (label, note, _, low, high) in SETTINGS.items())
    message = f"<section class='advice no'><p>{html.escape(message)}</p></section>" if message else ""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>XBT Rental Price</title>
<meta name="viewport" content="width=device-width, initial-scale=1"><style>{STYLE}</style></head>
<body><main><header><h1>XBT Rental Price</h1></header>{message}
<section class="advice no" id="lost" hidden><p>Connection lost. These figures are not updating.</p></section>
<div id="live">{live_part(feed, settings)}</div>
<section><h2>Your settings</h2><form method="post" action="settings"><input type="hidden" name="token" value="{token}">
{fields}<button>Save</button></form></section></main><script>{SCRIPT}</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def reply(self, status, body="", headers=()):
        body = body.encode()
        self.send_response(status)
        for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                            ("Cache-Control", "no-store"), ("X-Frame-Options", "DENY"),
                            ("X-Content-Type-Options", "nosniff"), *headers):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        app = self.server
        if self.path == "/":
            self.reply(200, page(app.feed, app.settings, app.token))
        elif self.path == "/live":
            self.reply(200, live_part(app.feed, app.settings))
        else:
            self.reply(404, "Not found")

    def do_POST(self):
        app = self.server
        length = self.headers.get("Content-Length", "")
        if self.path != "/settings" or not length.isdigit() or int(length) > 10_000:
            self.close_connection = True
            return self.reply(400, "Bad request")
        form = {key: values[0] for key, values in parse_qs(self.rfile.read(int(length)).decode("utf-8", "replace")).items()}
        # The token shows that the form came from this page and not from another site
        if not secrets.compare_digest(form.get("token", "").encode(), app.token.encode()):
            return self.reply(403, page(app.feed, app.settings, app.token, "The page was out of date. Please save again."))
        try:
            settings = {**app.settings, **check_settings(form)}
            write_settings(app.settings_path, settings)
        except (ValueError, OSError) as error:
            return self.reply(400, page(app.feed, app.settings, app.token, f"Not saved: {error}"))
        app.settings = settings
        self.reply(303, headers=[("Location", "./")])

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, feed, settings_path):
        super().__init__(address, Handler)
        self.feed, self.settings_path = feed, settings_path
        self.settings, self.token = read_settings(settings_path), secrets.token_urlsafe(24)


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    feed = Feed()
    server = Server(("", int(os.environ.get("PORT", 7154))), feed, os.environ.get("SETTINGS", "settings.json"))
    feed.start()
    server.serve_forever()


if __name__ == "__main__":
    main()
