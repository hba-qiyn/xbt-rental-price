#!/usr/bin/env python3
"""XBT Compass: what one XBT costs today by renting hashrate, mining at home or buying it, from live figures.

Reads public prices and network figures every minute. It has no keys, and cannot rent, mine or buy.

Settings (environment variables):
  SETTINGS  where to keep the page's settings (default settings.json)
  PORT      port to listen on (default 7154)
  ADDRESS   address to listen on (default all)
"""
import json
import math
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote
from urllib.request import Request, urlopen

NAME = "XBT Compass"
REFRESH = 60  # seconds between reads of the sources
OLD = 600     # after this many seconds without a new value, the page warns about it
PATIENCE = 30  # seconds to wait for every figure after starting, before comparing what there is
CLOSE = 0.05  # routes within this of each other are called about equal
SATS = 100_000_000
HALVING = 210_000
TARGET = 600  # seconds the network aims to take for each block

# ---- Settings ----

# Each number: its name, lowest, highest
NUMBERS = {
    "electricity": ("Electricity", 0, 1000),
    "pool_fee": ("Pool fee", 0, 99),
    "delivered": ("Hashrate delivered", 1, 200),
    "mrr_fee": ("MRR fee", 0, 100),
    "exchange_fee": ("Exchange fee", 0, 99),
}
# Live figures that can be typed by hand instead: name, unit
OWN = {
    "xbt": ("XBT price", "£"),
    "btc": ("BTC price", "£"),
    "rent": ("Rental price", "sats per TH/day"),
    "network": ("Network", "PH/s"),
}
DEFAULTS = {
    "electricity": 31.65, "pool_fee": 1, "delivered": 90, "mrr_fee": 3, "exchange_fee": 0.5,
    "miners": [{"name": "SC Lite", "th": 4.2, "watts": 850}, {"name": "SC Box II", "th": 1.5, "watts": 250}],
    "own": dict.fromkeys(OWN),
}


def number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:  # also refuses NaN
        raise ValueError(f"{name} must be from {low:g} to {high:g}")
    return value


def above_zero(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < 1e12:
        raise ValueError(f"{name} must be above 0")
    return value


def check_settings(given):
    """The settings with only known, sensible values; anything left out gets its default."""
    if not isinstance(given, dict):
        raise ValueError("Settings are not in the right form")
    given = {**DEFAULTS, **given}
    checked = {key: number(given[key], *limits) for key, limits in NUMBERS.items()}
    miners, own = given["miners"], given["own"]
    if not isinstance(miners, list) or len(miners) > 20 or not all(isinstance(m, dict) for m in miners) or not isinstance(own, dict):
        raise ValueError("Settings are not in the right form")
    checked["miners"] = []
    for miner in miners:
        name = str(miner.get("name") or "").strip()[:30]
        if not name:
            raise ValueError("Each miner needs a name")
        checked["miners"].append({"name": name, "th": above_zero(miner.get("th"), f"{name}'s hashrate"),
                                  "watts": number(miner.get("watts"), f"{name}'s power", 0, 1_000_000)})
    checked["own"] = {key: None if own.get(key) is None else above_zero(own[key], name) for key, (name, _) in OWN.items()}
    return checked


def read_settings(path):
    try:
        with open(path) as file:
            return check_settings(json.load(file))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        print(f"Settings not read, using the defaults: {error}", file=sys.stderr)
    return check_settings({})


def write_settings(path, settings):
    with open(path + ".new", "w") as file:
        json.dump(settings, file)
    os.replace(path + ".new", path)


# ---- Sources ----

def get(url):
    request = Request(url, headers={"User-Agent": "xbt-compass/0.1", "Accept": "application/json"})
    with urlopen(request, timeout=15) as reply:
        return json.loads(reply.read(4_000_000))


def positive(value):
    value = float(value)
    if not (math.isfinite(value) and value > 0):
        raise ValueError("not a positive number")
    return value


# Buying pays the lowest price someone is asking, in dollars
def nonkyc():
    return {"xbt_usd": positive(get("https://api.nonkyc.io/api/v2/ticker/XBT_USDT")["ask"])}


def xbt_live():
    return {"xbt_usd": min(positive(v["ask"]) for v in get("https://xbt.live/api/price")["venues"] if v.get("ask"))}


def kraken_pound():
    return {"gbp": positive(get("https://api.kraken.com/0/public/Ticker?pair=USDTGBP")["result"]["USDTGBP"]["a"][0])}


def coinbase_pound():
    return {"gbp": positive(get("https://api.coinbase.com/v2/exchange-rates?currency=USD")["data"]["rates"]["GBP"])}


def coinbase():
    return {"btc": positive(get("https://api.coinbase.com/v2/prices/BTC-GBP/spot")["data"]["amount"])}


def kraken():
    # XBT is Kraken's name for Bitcoin itself, not for the BLAKE2b chain
    return {"btc": positive(get("https://api.kraken.com/0/public/Ticker?pair=XBTGBP")["result"]["XXBTZGBP"]["a"][0])}


def hashes_from_bits(bits):
    """How many hashes a block takes on average, from a block's compact target."""
    return 2 ** 256 / ((bits & 0xFFFFFF) * 2.0 ** (8 * ((bits >> 24) - 3)))


def kilombino():
    base = "https://mempool.kilombino.com/api/v1"
    block = get(base + "/blocks")[0]
    change = get(base + "/difficulty-adjustment")
    rewards = get(base + "/mining/reward-stats/144")
    count = int(rewards["endBlock"]) - int(rewards["startBlock"]) + 1
    return {
        "height": int(block["height"]),
        "hashes": positive(hashes_from_bits(int(block["bits"]))),
        "change": min(3.0, max(-0.75, float(change["difficultyChange"]) / 100)),
        "change_hours": max(0.0, float(change["remainingTime"]) / 3_600_000),
        "fees": max(0.0, float(rewards["totalFee"]) / count / SATS),
    }


def blakestack():
    reply = get("https://blakestack.com/api/v1/network")
    if reply["meta"]["status"] != "live":
        raise ValueError(f"status is {reply['meta']['status']}")
    return {"height": int(reply["data"]["tip_height"]), "hashes": positive(reply["data"]["difficulty_blake2b"]),
            "change": None, "change_hours": None, "fees": 0.0}


def miningrigrentals():
    def sats(price):
        if price["currency"] != "BTC" or price["unit"] != "th*day":
            raise ValueError("unexpected unit")
        return positive(price["amount"]) * SATS

    prices = get("https://www.miningrigrentals.com/api/v2/info/algos/blake2b")["data"]["stats"]["prices"]
    return {"lowest": sats(prices["lowest"]), "last": sats(prices["last"]), "average": sats(prices["last_10"])}


# Each figure: its name, and where to read it, best first
SOURCES = {
    "xbt": ("XBT price", [("NonKYC", nonkyc), ("xbt.live", xbt_live)]),
    "gbp": ("Pound rate", [("Kraken", kraken_pound), ("Coinbase", coinbase_pound)]),
    "btc": ("BTC price", [("Coinbase", coinbase), ("Kraken", kraken)]),
    "rent": ("Rental price", [("MiningRigRentals", miningrigrentals)]),
    "network": ("Network", [("mempool.kilombino.com", kilombino), ("BlakeStack", blakestack)]),
}


class Feed:
    """The latest good answer for each figure, with where and when it came from."""

    def __init__(self, sources=SOURCES, clock=time.time):
        self.sources, self.clock = sources, clock
        self.started = clock()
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


# ---- The sums ----

def figures(latest, own):
    """The value of each figure in use, with the user's own ones in place of the live ones."""
    v = {}
    for values, _, _ in latest.values():
        v.update(values)
    v["xbt"] = own["xbt"] or (v["xbt_usd"] * v["gbp"] if "xbt_usd" in v and "gbp" in v else None)
    v["btc"] = own["btc"] or v.get("btc")
    v["rent"] = own["rent"] or v.get("average")  # steadier than the last rental
    if own["network"]:
        v["hashes"] = own["network"] * 1e15 * TARGET
    return v


def work_out(v, s):
    """What one XBT costs by each route, in pounds, or None when a figure for it is missing."""
    per_th = rent_cost = buy = most = None
    if v.get("hashes") and v.get("height"):
        reward = 50 / 2 ** ((v["height"] + 1) // HALVING) + v["fees"]
        per_th = 1e12 * 86400 / v["hashes"] * reward * (1 - s["pool_fee"] / 100)  # XBT per TH/s per day
    if v["xbt"]:
        buy = v["xbt"] * (1 + s["exchange_fee"] / 100)
    # Pounds per XBT for each sat of rental price
    rate = per_th and v["btc"] and v["btc"] / SATS * (1 + s["mrr_fee"] / 100) / (s["delivered"] / 100) / per_th
    if rate and v["rent"]:
        rent_cost = v["rent"] * rate
    if rate and buy:
        most = buy / rate
    routes = [{"kind": "rent", "name": "Rent", "cost": rent_cost}]
    miners = []
    for m in s["miners"]:
        kwh = m["watts"] / 1000 * 24
        xbt = per_th and per_th * m["th"]
        cost = xbt and kwh * s["electricity"] / 100 / xbt
        routes.append({"kind": "mine", "name": m["name"], "cost": cost})
        miners.append({"name": m["name"], "xbt": xbt, "electricity": kwh * s["electricity"] / 100, "cost": cost,
                       # the electricity price, in pence, at which mining costs the same as buying
                       "limit": buy * xbt / kwh * 100 if buy and xbt and kwh else None})
    routes.append({"kind": "buy", "name": "Buy", "cost": buy})
    offers = [{"name": name, "price": v[key], "cost": rate and v[key] * rate} for key, name in
              (("lowest", "Cheapest rig listed"), ("last", "Last rental"), ("average", "Average of last 10")) if key in v]
    return {"routes": routes, "miners": miners, "offers": offers, "most": most, "buy": buy, "per_th": per_th}


def verdict(routes, missing, wait):
    """(title, cost, text) for the top of the page"""
    def called(r):
        return {"rent": "renting", "buy": "buying"}.get(r["kind"], f"mining with {r['name']}")

    known = sorted((r for r in routes if r["cost"] is not None), key=lambda r: r["cost"])
    if len(known) < 2 or missing and wait:
        return "Waiting", None, f"Not received yet: {', '.join(missing)}." if missing else "Nothing to compare yet."
    best = known[0]
    # Miners are one way of getting XBT, so the comparison is with the next different way
    other = next((r for r in known if r["kind"] != best["kind"]), None)
    title = {"rent": "Rent", "buy": "Buy"}.get(best["kind"], "Mine")
    text = f"With {best['name']}. " if best["kind"] == "mine" else ""
    if other:
        gap = 1 - best["cost"] / other["cost"] if other["cost"] else 0
        text += (f"About the same as {called(other)}: only {gap:.0%} cheaper." if 0.005 <= gap < CLOSE
                 else f"About the same as {called(other)}." if gap < CLOSE
                 else f"{gap:.0%} cheaper than {called(other)}, the next best way.")
    return title, best["cost"], text


def status(app):
    feed, s = app.feed, app.settings
    latest, now, own = dict(feed.latest), feed.clock(), s["own"]
    v = figures(latest, own)
    result = work_out(v, s)
    used = [key for key in feed.sources if not own.get(key) and not (key == "gbp" and own["xbt"])]
    missing = [feed.sources[key][0] for key in used if key not in latest]
    if own["network"] and "network" not in latest:
        missing.append("Block height")
    old = [feed.sources[key][0] for key in used if key in latest and now - latest[key][2] > OLD]
    title, cost, text = verdict(result["routes"], missing, now - feed.started < PATIENCE)
    notes = []
    if missing and cost is not None:
        notes.append(f"Not received yet: {', '.join(missing)}. Only the routes with a price are compared.")
    if old:
        notes.append(f"No recent update for: {', '.join(old)}. The last figures are shown.")
    typed = [OWN[key][0] for key in OWN if own[key]]
    if typed:
        notes.append(f"Using your own figure, not the live one, for: {', '.join(typed)}.")

    # The live value of each figure that can be typed, whatever was typed
    live = figures(latest, dict.fromkeys(OWN))
    live["network"] = live["hashes"] / TARGET / 1e15 if "hashes" in live else None
    return {"title": title, "cost": cost, "text": text, "notes": notes, **result,
            "live": {key: live[key] for key in OWN},
            "rent": v["rent"], "gbp": v.get("gbp"),
            "sources": {key: {"source": source, "age": now - then} for key, (_, source, then) in latest.items()},
            "height": v.get("height"), "change": v.get("change"), "change_hours": v.get("change_hours"),
            "settings": s}


# ---- Page ----

PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>@NAME@</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="icon" href="data:image/svg+xml,@TAB@">
<style>
:root { --accent: #2bc4a8; }
* { box-sizing: border-box; }
body { margin: 0; background: #0c0c0c; color: #e8e8e8; font: 15px/1.5 ui-monospace, "SF Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace; }
main { max-width: 620px; margin: 0 auto; padding: 22px 16px 32px; }
.row { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; }
h1, h2 { margin: 0; font-size: 1em; font-weight: normal; letter-spacing: .12em; color: #9a9a9a; }
section { margin-top: 34px; }
h2 { border-bottom: 1px solid #333; padding-bottom: 6px; margin-bottom: 8px; }
.hero { display: flex; justify-content: space-between; align-items: center; gap: 8px; margin: 8px 0 0; }
#logo { flex: 0 1 104px; min-width: 64px; margin-right: 10px; overflow: visible; filter: drop-shadow(0 0 3px #2bc4a8b3) drop-shadow(0 0 9px #2bc4a866); }
#title { font-size: clamp(3.2em, 17vw, 5.4em); line-height: 1.15; color: var(--accent); }
#cost { font-size: 1.7em; }
#cost small { font-size: .55em; color: #9a9a9a; }
#text { margin: 4px 0 20px; font-size: 1.15em; }
.route { margin-top: 12px; color: #9a9a9a; }
.route .bar { height: 26px; margin-top: 4px; background: #1d1d1d; border: 1px solid #444; border-radius: 8px; overflow: hidden; }
.route .bar div { height: 100%; width: 0; background: var(--accent); opacity: .4; transition: width .8s; }
.route.best { color: #e8e8e8; }
.route.best b { color: var(--accent); }
.route.best .bar { height: 44px; }
.route.best .bar div { opacity: 1; }
table { width: 100%; border-collapse: collapse; }
th { color: #9a9a9a; font-weight: normal; }
th, td { text-align: right; padding: 4px 0 4px 10px; vertical-align: top; }
th:first-child, td:first-child { text-align: left; padding-left: 0; }
.dim, .note { color: #9a9a9a; }
.note { font-size: .85em; margin: 8px 0 0; }
.note a { color: inherit; }
.yes { color: var(--accent); }
.row b, .row span:last-child { white-space: nowrap; }
[hidden] { display: none !important; }
#notes p { margin: 0 0 10px; padding: 8px 11px; border: 1px solid #e0a93b; border-radius: 8px; overflow-wrap: anywhere; }
.inputs { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin: 12px 0; }
.miner { margin-top: 12px; padding: 10px 12px 12px; border: 1px solid #333; border-radius: 8px; }
.edit { display: grid; grid-template-columns: 2fr 1fr 1fr auto; gap: 8px; align-items: end; }
.result { display: flex; justify-content: space-between; gap: 10px; margin-top: 10px; color: #9a9a9a; font-size: .85em; }
.result b { display: block; font-size: 1.15em; font-weight: normal; color: #e8e8e8; white-space: nowrap; }
.result b.yes { color: var(--accent); }
.result span:last-child { text-align: right; }
label { min-width: 0; color: #9a9a9a; font-size: .85em; }
input { display: block; width: 100%; margin-top: 3px; padding: 9px; font: 16px ui-monospace, monospace; color: #e8e8e8; background: #1d1d1d; border: 1px solid #444; border-radius: 8px; }
input::placeholder { color: #8a8a8a; }
input:focus-visible { outline: 2px solid var(--accent); }
input:invalid { border-color: #e0a93b; }
.typed { border-color: #e0a93b; }
button { padding: 8px 12px; font: inherit; font-size: .85em; color: #9a9a9a; background: none; border: 1px solid #444; border-radius: 8px; cursor: pointer; }
button:hover { color: #e8e8e8; border-color: var(--accent); }
button:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.miner button { height: 42px; }
#add { margin-top: 12px; }
.gap { margin-top: 14px; }
#savings { margin-top: 12px; }
#scale { position: relative; height: 46px; margin: 52px 0 32px; font-size: 12px; color: #9a9a9a; cursor: crosshair; touch-action: pan-y; }
#scale:focus-visible { outline: 2px solid var(--accent); outline-offset: 6px; }
#scale > * { position: absolute; }
.zone { top: 0; bottom: 0; border-right: 2px solid #0c0c0c; background: var(--accent); }
.zone.dear { background: repeating-linear-gradient(135deg, #2a2a2a 0 5px, #1d1d1d 5px 10px); }
.above, .below { transform: translateX(-50%); white-space: nowrap; }
.above { bottom: 100%; margin-bottom: 4px; }
.below { top: 100%; margin-top: 4px; }
.pin { top: -4px; bottom: -4px; width: 3px; margin-left: -1.5px; background: #fff; box-shadow: 0 0 0 2px #0c0c0c; }
.pin.ghost { opacity: .55; }
.flag { bottom: 100%; margin-bottom: 25px; padding: 0 5px; color: #0c0c0c; background: #fff; border-radius: 4px; white-space: nowrap; }
summary { cursor: pointer; list-style: none; }
summary::-webkit-details-marker { display: none; }
summary h2::after { content: "+"; float: right; }
details[open] summary h2::after { content: "−"; }
summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 4px; }
.live { display: grid; grid-template-columns: 1fr 130px; gap: 12px; align-items: center; margin-top: 10px; color: #e8e8e8; font-size: 1em; }
.live small { display: block; color: #9a9a9a; font-size: .85em; }
@media (max-width: 420px) { body { font-size: 14px; } table { font-size: 12.5px; } th, td { padding-left: 7px; } }
</style></head><body><main>
<div id="notes" role="status"></div>
<h1>CHEAPEST WAY TO GET XBT</h1>
<div class="hero"><div id="title">&nbsp;</div>
<svg id="logo" viewBox="18 18 92 92" aria-hidden="true">@LOGO@</svg></div>
<div id="cost"></div>
<p id="text"></p>
<p class="note">Cost of one XBT: a shorter bar is cheaper.</p>
<div id="routes"></div>

<section><h2>RENTING</h2>
<div id="savings" hidden><div class="row"><span id="paying"></span><b id="saves"></b></div>
<div class="row dim"><span>MRR price, before its fee</span><span id="before"></span></div>
<div class="row dim"><span>One XBT costs</span><span id="xbtcost"></span></div>
<div id="scale" role="slider" tabindex="0" aria-label="Rental price with MRR's fee, in sats per TH/day"></div>
<p class="note" id="hint">Slide along the bar to try another price. Top: saving compared with buying. Bottom: rental price in sats, with MRR's fee.</p></div>
<table class="gap"><thead><tr><th>Market now</th><th>With fee</th><th>XBT costs</th><th>Saving</th></tr></thead><tbody id="offers"></tbody></table>
<p class="note">Prices are in sats per TH/day. Luck can move a short rental well above or below the average.</p></section>

<form id="form" autocomplete="off"><section><h2>YOUR MINERS</h2>
<div class="inputs"><label>Electricity (p/kWh)<input name="electricity" type="number" inputmode="decimal" step="any" min="0" max="1000" required></label></div>
<div id="miners"></div><button type="button" id="add">Add a miner</button>
<p class="note">The pence figure is the electricity price at which mining costs the same as buying. Only electricity is counted, not what the miner cost.</p>
<p class="note saved"></p></section>

<section><details><summary><h2>YOUR FIGURES</h2></summary>
<div class="inputs">
<label>Pool fee (%)<input name="pool_fee" type="number" inputmode="decimal" step="any" min="0" max="99" required></label>
<label>Rented hashrate delivered (%)<input name="delivered" type="number" inputmode="decimal" step="any" min="1" max="200" required></label>
<label>MRR fee (%)<input name="mrr_fee" type="number" inputmode="decimal" step="any" min="0" max="100" required></label>
<label>Exchange fee (%)<input name="exchange_fee" type="number" inputmode="decimal" step="any" min="0" max="99" required></label>
</div>
<p class="note saved" id="saved" role="status">Changes are saved on your server as you type.</p></details></section>

<section><details><summary><h2>LIVE FIGURES</h2></summary>
<p class="note">The live figure is shown in grey. Type over it to use your own; empty the box to go back.</p>
<label class="live"><span>XBT price (£)<small></small></span><input name="xbt" data-own type="number" inputmode="decimal" step="any" min="0"></label>
<label class="live"><span>BTC price (£)<small></small></span><input name="btc" data-own type="number" inputmode="decimal" step="any" min="0"></label>
<label class="live"><span>Rental price before fee (sats per TH/day)<small></small></span><input name="rent" data-own type="number" inputmode="decimal" step="any" min="0"></label>
<label class="live"><span>Network (PH/s)<small></small></span><input name="network" data-own type="number" inputmode="decimal" step="any" min="0"></label>
<p class="note" id="extra"></p><p class="note saved"></p></details></section></form>

<p class="note" id="credit" hidden><a href="https://xbt.live">Data: xbt.live</a></p>
<p class="note" id="updated"></p>
</main><template id="miner"><div class="miner"><div class="edit"><label>Name<input data-key="name" maxlength="30" required></label><label>TH/s<input data-key="th" type="number" inputmode="decimal" step="any" min="0" required></label><label>Watts<input data-key="watts" type="number" inputmode="decimal" step="any" min="0" max="1000000" required></label><button type="button" aria-label="Remove this miner">✕</button></div><div class="result"><span>XBT a day<b></b></span><span>Power a day<b></b></span><span>Beats buying?<b></b></span></div></div></template><script>
(function () {
	var data = null, edits = 0, saving = null, shownMiners = '', tried = null, range = null;
	var form = $('form');
	function $(id) { return document.getElementById(id); }
	function pounds(x) {
		return x === null ? '–' : '£' + x.toLocaleString('en-GB', x >= 1000 ? { maximumFractionDigits: 0 } : { minimumFractionDigits: 2, maximumFractionDigits: 2 });
	}
	function count(x) { return x === null ? '–' : x.toLocaleString('en-GB', { maximumFractionDigits: 0 }); }
	function cheaper(cost) {
		if (cost === null || data.buy === null) { return '–'; }
		var part = Math.round((1 - cost / data.buy) * 100);
		return part < 0 ? -part + '% dearer' : part + '%';
	}
	function ago(s) {
		return s < 90 ? Math.max(0, Math.round(s)) + ' s ago' : s < 5400 ? Math.round(s / 60) + ' min ago' : Math.round(s / 3600) + ' h ago';
	}
	// Only ever sets text, never HTML
	function make(tag, text, name) {
		var item = document.createElement(tag);
		item.textContent = text || '';
		item.className = name || '';
		return item;
	}
	function table(body, rows) {
		body.replaceChildren.apply(body, rows.map(function (cells) {
			var row = document.createElement('tr');
			cells.forEach(function (text) { row.insertCell().textContent = text; });
			return row;
		}));
	}
	function routes() {
		var list = data.routes, box = $('routes');
		var costs = list.map(function (r) { return r.cost; }).filter(function (c) { return c !== null; });
		var top = Math.max.apply(null, costs.concat(0)), best = data.cost;
		if (box.children.length !== list.length) {  // otherwise kept, so the bars can glide
			box.replaceChildren.apply(box, list.map(function () {
				var item = make('div'), line = make('div', '', 'row'), bar = make('div', '', 'bar');
				line.append(make('span'), make('b'));
				bar.append(make('div'));
				item.append(line, bar);
				return item;
			}));
		}
		list.forEach(function (r, i) {
			var item = box.children[i];
			item.className = 'route' + (best !== null && r.cost === best ? ' best' : '');
			item.querySelector('span').textContent = r.kind === 'mine' ? 'Mine with ' + r.name : r.name;
			item.querySelector('b').textContent = pounds(r.cost);
			item.querySelector('.bar div').style.width = top && r.cost !== null ? r.cost / top * 100 + '%' : 0;
		});
	}
	function show() {
		var d = data;
		$('notes').replaceChildren.apply($('notes'), d.notes.map(function (text) { return make('p', text); }));
		$('title').textContent = d.title;
		$('cost').replaceChildren(d.cost === null ? '' : pounds(d.cost), make('small', d.cost === null ? '' : ' per XBT'));
		$('text').textContent = d.text;
		routes();
		results();
		table($('offers'), d.offers.map(function (o) { return [o.name, count(withFee(o.price)), pounds(o.cost), cheaper(o.cost)]; }));
		scale();
		d.offers.forEach(function (o, i) {
			if (o.cost !== null && d.buy !== null && o.cost < d.buy) { $('offers').rows[i].cells[3].className = 'yes'; }
		});
		sources();
	}
	function withFee(price) { return price === null ? null : price * (1 + data.settings.mrr_fee / 100); }
	// The rental price with MRR's fee on a scale, from the biggest savings to dearer than buying
	function scale() {
		var most = withFee(data.most), now = withFee(data.rent), box = $('scale');
		$('savings').hidden = most === null;
		if (most === null) { return; }
		var price = tried === null ? now === null ? most : now : tried;
		// In tenths of the price at which renting costs the same as buying
		var first = Math.min(5, Math.floor(price / most * 10)), last = Math.min(20, Math.max(11, Math.ceil(price / most * 10)));
		if (tried !== null && range) { first = range[0]; last = range[1]; }  // stays still while sliding
		range = [first, last];
		function left(p) { return Math.max(0, Math.min(100, (p / most * 10 - first) / (last - first) * 100)); }
		function put(name, at, text, width) {
			var item = make('div', text, name);
			item.style.left = at + '%';
			if (width) { item.style.width = width + '%'; }
			box.append(item);
			return item;
		}
		box.replaceChildren();
		for (var i = first; i < last; i++) {
			var zone = put('zone' + (i >= 10 ? ' dear' : ''), left(most * i / 10), '', 100 / (last - first));
			if (i < 10) { zone.style.opacity = Math.min(1, 0.22 + (9 - i) * 0.17); }
		}
		for (i = first + 1; i < last; i++) {
			if (last - first > 7 && i % 2) { continue; }
			put('above', left(most * i / 10), i > 10 ? '+' + (i - 10) * 10 + '%' : (10 - i) * 10 + '%');
			put('below', left(most * i / 10), count(most * i / 10));
		}
		if (tried !== null && now !== null) { put('pin ghost', left(now)); }
		put('pin', left(price));
		var flag = put('flag', 0, tried !== null || now === null ? count(price) + ' sats' : data.settings.own.rent ? 'Your price' : 'Last 10 average');
		flag.style.left = Math.max(0, Math.min(box.clientWidth - flag.offsetWidth, left(price) / 100 * box.clientWidth - flag.offsetWidth / 2)) + 'px';
		var part = Math.round((1 - price / most) * 100);
		$('paying').textContent = 'Paying ' + count(price) + ' sats';
		$('saves').textContent = part > 0 ? 'saves ' + part + '%' : part < 0 ? 'costs ' + -part + '% more' : 'same as buying';
		$('saves').className = part > 0 ? 'yes' : '';
		$('before').textContent = count(price / withFee(1)) + ' sats';
		$('xbtcost').textContent = pounds(data.buy * price / most);
		box.setAttribute('aria-valuemin', Math.round(most * first / 10));
		box.setAttribute('aria-valuemax', Math.round(most * last / 10));
		box.setAttribute('aria-valuenow', Math.round(price));
		box.setAttribute('aria-valuetext', count(price) + ' sats, ' + $('saves').textContent);
	}
	function slide(price) {
		if (!data || data.most === null) { return; }
		var most = withFee(data.most);
		tried = price === null ? null : Math.round(Math.max(most * range[0] / 10, Math.min(most * range[1] / 10, price)));
		scale();
	}
	function point(event) {
		var box = $('scale').getBoundingClientRect();
		if (data && range) { slide(withFee(data.most) / 10 * (range[0] + (event.clientX - box.left) / box.width * (range[1] - range[0]))); }
	}
	// What each miner does, under its boxes; blank until what is typed there has been saved
	function results() {
		document.querySelectorAll('.miner').forEach(function (row, i) {
			var m = data.miners[i], saved = data.settings.miners[i], cells = row.querySelectorAll('b');
			var same = m && Array.from(row.querySelectorAll('input')).every(function (input) { return input.value.trim() === String(saved[input.dataset.key]); });
			var known = same && m.cost !== null && data.buy !== null, yes = known && m.cost < data.buy;
			cells[0].textContent = same && m.xbt !== null ? m.xbt.toFixed(4) : '–';
			cells[1].textContent = same ? pounds(m.electricity) : '–';
			cells[2].textContent = !known ? '–' : m.limit === null ? 'Yes' : (yes ? 'Yes, up to ' : 'No, above ') + m.limit.toFixed(1) + 'p';
			cells[2].className = yes ? 'yes' : '';
		});
	}
	function say(text) { document.querySelectorAll('.saved').forEach(function (p) { p.textContent = text; }); }
	function sources() {
		var d = data, own = d.settings.own;
		form.querySelectorAll('.live').forEach(function (row) {
			var input = row.querySelector('input'), key = input.name, live = d.live[key], from = d.sources[key];
			var text = live === null ? '' : key === 'rent' || key === 'btc' ? live.toFixed(0) : live.toFixed(2);
			input.placeholder = text;
			row.querySelector('small').textContent = own[key] ? 'yours' + (text && ', live is ' + text) : from ? from.source + ', ' + ago(from.age) : 'waiting';
		});
		var extra = d.gbp === null || !d.sources.gbp ? [] : ['$1 is £' + d.gbp.toFixed(3) + ' (' + d.sources.gbp.source + ', ' + ago(d.sources.gbp.age) + ').'];
		extra.push('The rental price is the average of the last 10.');
		if (d.change !== null) {
			extra.push('Next difficulty change: ' + (d.change < 0 ? '−' : '+') + Math.abs(d.change * 100).toFixed(1) + '%, estimated, in '
				+ (d.change_hours < 48 ? Math.round(d.change_hours) + ' hours.' : (d.change_hours / 24).toFixed(1) + ' days.'));
		}
		$('extra').textContent = extra.join(' ');
		$('credit').hidden = !(d.sources.xbt && d.sources.xbt.source === 'xbt.live');  // they ask for this link
	}
	function miner(m) {
		var row = $('miner').content.cloneNode(true).firstChild;
		row.querySelectorAll('input').forEach(function (i) { i.value = m[i.dataset.key]; });
		$('miners').append(row);
		return row;
	}
	// Puts the saved settings in the form, unless it is being used
	function fill() {
		var s = data.settings;
		form.querySelectorAll('[data-own]').forEach(function (i) { i.classList.toggle('typed', i.value !== ''); });
		if (saving !== null || form.contains(document.activeElement) && document.activeElement.tagName === 'INPUT' || !form.checkValidity() && shownMiners) { return; }
		form.querySelectorAll('input[name]').forEach(function (i) {
			var value = i.dataset.own === undefined ? s[i.name] : s.own[i.name];
			i.value = value === null ? '' : value;
			if (i.dataset.own !== undefined) { i.classList.toggle('typed', value !== null); }
		});
		var fresh = JSON.stringify(s.miners);
		if (fresh !== shownMiners) { $('miners').replaceChildren(); s.miners.forEach(miner); shownMiners = fresh; }
		results();
	}
	function read() {
		var s = { own: {}, miners: [] };
		form.querySelectorAll('input[name]').forEach(function (i) {
			if (i.dataset.own === undefined) { s[i.name] = Number(i.value); } else { s.own[i.name] = i.value === '' ? null : Number(i.value); }
		});
		document.querySelectorAll('.miner').forEach(function (row) {
			var m = {};
			row.querySelectorAll('input').forEach(function (i) { m[i.dataset.key] = i.type === 'number' ? Number(i.value) : i.value; });
			s.miners.push(m);
		});
		return s;
	}
	function changed() {
		edits++;
		clearTimeout(saving);
		saving = null;
		if (!form.checkValidity()) { say('Not saved yet: a figure is missing or out of range.'); return; }
		say('Saving…');
		saving = setTimeout(save, 400);
	}
	function save() {
		var mine = edits, sent = read();
		fetch('settings', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(sent), signal: AbortSignal.timeout(8000) }).then(function (r) {
			return r.json().then(function (reply) {
				if (mine !== edits) { return; }
				if (!r.ok) { say('Not saved: ' + reply.error + '.'); return; }
				data = reply;
				shownMiners = JSON.stringify(reply.settings.miners);
				say('Saved on your server.');
				show();
			});
		}).catch(function () {
			if (mine === edits) { say('Not saved: cannot reach your server.'); }
		}).then(function () { if (mine === edits) { saving = null; if (data) { fill(); } } });
	}
	function tick() {
		if (document.hidden) { return; }
		var before = edits;
		fetch('status', { cache: 'no-store', signal: AbortSignal.timeout(8000) }).then(function (r) {
			if (!r.ok) { throw new Error(r.status); }
			return r.json();
		}).then(function (fresh) {
			$('updated').textContent = '';
			if (before !== edits || saving !== null) { return; }  // older than what was just typed
			data = fresh;
			show();
			fill();
			if (data.title === 'Waiting') { setTimeout(tick, 2000); }
		}).catch(function (error) {
			console.error(error);
			$('updated').textContent = 'Cannot reach @NAME@; trying again every 10 seconds.';
		});
	}
	$('scale').addEventListener('pointermove', point);
	$('scale').addEventListener('pointerdown', point);
	$('scale').addEventListener('pointerleave', function (event) { if (event.pointerType === 'mouse') { slide(null); } });
	$('scale').addEventListener('blur', function () { slide(null); });
	$('scale').addEventListener('keydown', function (event) {
		var by = { ArrowLeft: -10, ArrowDown: -10, ArrowRight: 10, ArrowUp: 10 }[event.key];
		if (!by || !data || data.most === null) { return; }
		event.preventDefault();
		slide((tried === null ? withFee(data.rent === null ? data.most : data.rent) : tried) + by);
	});
	// Without a mouse, a tap elsewhere brings the market price back
	document.addEventListener('pointerdown', function (event) {
		if (tried !== null && !$('scale').contains(event.target)) { slide(null); }
	});
	window.addEventListener('resize', function () { if (data) { scale(); } });
	form.addEventListener('input', changed);
	form.addEventListener('submit', function (event) { event.preventDefault(); });
	$('add').addEventListener('click', function () {
		miner({ name: '', th: '', watts: '' }).querySelector('input').focus();
		changed();
	});
	$('miners').addEventListener('click', function (event) {
		if (event.target.tagName === 'BUTTON') { event.target.closest('.miner').remove(); changed(); }
	});
	document.addEventListener('visibilitychange', tick);
	setInterval(tick, 10000);
	tick();
})();
</script></body></html>
"""

# Drawn by logo-drafts/make.py
LOGO = '''<circle cx="64" cy="64" r="41" fill="#0a2b27" stroke="#2bc4a8" stroke-width="7"/><path stroke="#9ff0e0" stroke-width="2.6" stroke-linecap="round" d="M64.0 35.0L64.0 31.0M89.1 49.5L92.6 47.5M93.0 64.0L97.0 64.0M89.1 78.5L92.6 80.5M78.5 89.1L80.5 92.6M64.0 93.0L64.0 97.0M38.9 78.5L35.4 80.5M35.0 64.0L31.0 64.0M38.9 49.5L35.4 47.5M49.5 38.9L47.5 35.4"/><path fill="#9ff0e0" d="M81.5 33.7L64.0 64.0L55.8 59.2Z"/><path fill="#2bc4a8" d="M81.5 33.7L64.0 64.0L72.2 68.8Z"/><path fill="#fff" d="M46.5 94.3L64.0 64.0L72.2 68.8Z"/><path fill="#c9d6d3" d="M46.5 94.3L64.0 64.0L55.8 59.2Z"/><circle cx="64" cy="64" r="4.2" fill="#0a2b27"/>'''
TAB = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="18 18 92 92">{LOGO}</svg>'
PAGE = PAGE.replace("@NAME@", NAME).replace("@LOGO@", LOGO).replace("@TAB@", quote(TAB))


class Handler(BaseHTTPRequestHandler):
    timeout = 30

    def reply(self, code, kind, body):
        body = body.encode()
        self.send_response(code)
        for name, value in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                            ("X-Frame-Options", "DENY"), ("X-Content-Type-Options", "nosniff")):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def reply_json(self, code, value):
        self.reply(code, "application/json", json.dumps(value))

    def do_GET(self):
        if self.path == "/":
            self.reply(200, "text/html; charset=utf-8", PAGE)
        elif self.path == "/status":
            self.reply_json(200, status(self.server))
        else:
            self.reply(404, "text/plain", "Not found")

    def do_PUT(self):
        app, length = self.server, self.headers.get("Content-Length", "")
        # A browser only lets another site send JSON after asking this server, which never agrees
        if self.path != "/settings" or not length.isdigit() or int(length) > 20_000 \
                or self.headers.get_content_type() != "application/json":
            self.close_connection = True
            return self.reply_json(400, {"error": "bad request"})
        try:
            settings = check_settings(json.loads(self.rfile.read(int(length))))
            with app.lock:
                write_settings(app.settings_path, settings)
                app.settings = settings
        except (ValueError, OSError) as error:
            return self.reply_json(400, {"error": str(error)})
        self.reply_json(200, status(app))

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, feed, settings_path):
        super().__init__(address, Handler)
        self.feed, self.settings_path, self.lock = feed, settings_path, threading.Lock()
        self.settings = read_settings(settings_path)


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    env = os.environ
    feed = Feed()
    server = Server((env.get("ADDRESS", ""), int(env.get("PORT", 7154))), feed, env.get("SETTINGS", "settings.json"))
    feed.start()
    server.serve_forever()


if __name__ == "__main__":
    main()
