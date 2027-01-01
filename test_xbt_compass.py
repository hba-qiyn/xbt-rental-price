import contextlib
import io
import json
import os
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import xbt_compass as app

# Case C of the handover: 31 December 2026, from difficulty
VALUES = {"xbt_usd": 156.25, "gbp": 0.8, "btc": 37000.0, "height": 988584, "hashes": 2.400138616241397e19, "fees": 0.0,
          "change": 0.1, "change_hours": 190.0, "lowest": 1990.0, "last": 2100.0, "average": 2007.0}
SETTINGS = app.check_settings({"electricity": 25, "exchange_fee": 1, "miners": [
    {"name": "Both", "th": 5.7, "watts": 1100}, {"name": "Lite", "th": 4.2, "watts": 850}, {"name": "Box", "th": 1.5, "watts": 250}]})


def feed(clock=lambda: 1000.0, skip=(), **changes):
    v = {**VALUES, **changes}
    parts = {"xbt": ["xbt_usd"], "gbp": ["gbp"], "btc": ["btc"], "rent": ["lowest", "last", "average"],
             "network": ["height", "hashes", "fees", "change", "change_hours"]}
    f = app.Feed({key: (app.SOURCES[key][0], [("Test", lambda names=names: {n: v[n] for n in names})]) for key, names in parts.items()}, clock)
    for key in parts:
        if key not in skip:
            f.refresh(key)
    return f


def costs(settings=SETTINGS, **changes):
    v = app.figures(feed(**changes).latest, settings["own"])
    return [r["cost"] for r in app.work_out(v, settings)["routes"]]


class Shell:
    def __init__(self, f, s=SETTINGS, running=app.PATIENCE):
        f.started = f.clock() - running
        self.feed, self.settings = f, s


class Sums(unittest.TestCase):
    def test_matches_the_handover(self):
        for got, expected in zip(costs(), (76.310, 103.970, 109.03, 89.79, 126.25), strict=True):
            self.assertAlmostEqual(got, expected, 1)

    def test_halving(self):
        for got, expected in zip(costs(height=1050000)[:2], (152.62, 207.94), strict=True):
            self.assertAlmostEqual(got, expected, 1)
        self.assertEqual(costs(height=1049998)[0], costs()[0])
        self.assertAlmostEqual(costs(height=1049999)[0], costs()[0] * 2)  # the next block is the first with half

    def test_bits(self):
        self.assertAlmostEqual(app.hashes_from_bits(0x1d00ffff) / 2 ** 32, 1, 4)

    def test_limits_are_where_costs_meet(self):
        v = app.figures(feed().latest, SETTINGS["own"])
        r = app.work_out(v, SETTINGS)
        self.assertAlmostEqual(app.work_out({**v, "rent": r["most"]}, SETTINGS)["routes"][0]["cost"], r["buy"])
        at = {**SETTINGS, "electricity": r["miners"][1]["limit"]}
        self.assertAlmostEqual(app.work_out(v, at)["miners"][1]["cost"], r["buy"])

    def test_free_electricity_wins(self):
        d = app.status(Shell(feed(), {**SETTINGS, "electricity": 0}))
        self.assertEqual((d["title"], d["cost"]), ("Mine", 0))

    def test_own_figures(self):
        own = {**SETTINGS, "own": {"xbt": 50, "btc": 74000, "rent": 1003.5, "network": 2.400138616241397e19 / 6e17}}
        got = costs(own)
        self.assertAlmostEqual(got[0], costs()[0])
        self.assertAlmostEqual(got[1], costs()[1])
        self.assertAlmostEqual(got[4], 50.5)
        d = app.status(Shell(feed(skip=("xbt", "gbp")), {**SETTINGS, "own": {**SETTINGS["own"], "xbt": 50}}))
        self.assertEqual(d["title"], "Buy")
        self.assertEqual(d["notes"], ["Using your own figure, not the live one, for: XBT price."])


class Status(unittest.TestCase):
    def test_verdict(self):
        d = app.status(Shell(feed()))
        self.assertEqual((d["title"], d["text"]), ("Rent", "15% cheaper than mining with Box, the next best way."))
        self.assertIn("About the same as mining with Box: only", app.status(Shell(feed(average=2300.0)))["text"])
        d = app.status(Shell(feed(average=4000.0)))
        self.assertEqual((d["title"], d["text"]), ("Mine", "With Box. 29% cheaper than buying, the next best way."))

    def test_missing_figures_drop_only_their_route(self):
        d = app.status(Shell(feed(skip=("rent",))))
        self.assertIsNone(d["routes"][0]["cost"])
        self.assertEqual(d["title"], "Mine")
        self.assertIn("Not received yet: Rental price", d["notes"][0])
        for skip in app.SOURCES:
            json.dumps(app.status(Shell(feed(skip=(skip,)))), allow_nan=False)
        d = app.status(Shell(feed(skip=app.SOURCES)))
        self.assertEqual((d["title"], d["cost"]), ("Waiting", None))

    def test_waits_for_every_figure_after_starting(self):
        early = app.status(Shell(feed(skip=("rent",)), running=app.PATIENCE - 1))
        self.assertEqual((early["title"], early["cost"], early["text"]), ("Waiting", None, "Not received yet: Rental price."))
        self.assertEqual(app.status(Shell(feed(), running=0))["title"], "Rent")

    def test_old_figures_are_marked(self):
        now = [1000.0]
        f = feed(lambda: now[0])
        self.assertEqual(app.status(Shell(f))["notes"], [])
        now[0] += app.OLD + 1
        self.assertIn("No recent update for", app.status(Shell(f))["notes"][0])

    def test_falls_back_then_keeps_the_last_value(self):
        def broken():
            raise OSError("down")
        f = app.Feed({"btc": ("BTC price", [("A", broken), ("B", lambda: {"btc": 5})])})
        with contextlib.redirect_stderr(io.StringIO()):
            f.refresh("btc")
            f.sources["btc"][1][:] = [("A", broken)]
            f.refresh("btc")
        self.assertEqual(f.latest["btc"][:2], ({"btc": 5}, "B"))


class Web(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, "settings.json")
        self.server = app.Server(("127.0.0.1", 0), feed(), self.path)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}/"

    def save(self, value, kind="application/json"):
        body = value if isinstance(value, bytes) else json.dumps(value).encode()
        try:
            with urlopen(Request(self.url + "settings", body, {"Content-Type": kind}, method="PUT")) as r:
                return r.status, json.load(r)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_saves_settings(self):
        code, reply = self.save({**SETTINGS, "electricity": 12.5})
        self.assertEqual((code, reply["settings"]["electricity"]), (200, 12.5))
        self.assertEqual(app.read_settings(self.path), {**SETTINGS, "electricity": 12.5})

    def test_refuses_bad_settings(self):
        bad = [[], {"electricity": "x"}, {"electricity": None}, {"electricity": -1}, {"delivered": 0}, {"pool_fee": True},
               {"miners": [{"name": "A", "th": 0, "watts": 1}]}, {"miners": [{"th": 1, "watts": 1}]}, {"miners": [1]},
               {"own": {"xbt": 0}}, {"own": []}, b'{"electricity": NaN}', b"{"]
        for value in bad:
            self.assertEqual(self.save(value)[0], 400, value)
        self.assertEqual(self.save(SETTINGS, "text/plain")[0], 400)
        self.assertEqual(self.server.settings, app.check_settings({}))
        self.assertFalse(os.path.exists(self.path))

    def test_damaged_settings_file(self):
        with open(self.path, "w") as file:
            file.write("[1")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(app.read_settings(self.path), app.check_settings({}))


if __name__ == "__main__":
    unittest.main()
