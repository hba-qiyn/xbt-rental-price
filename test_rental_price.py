import contextlib
import io
import os
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import rental_price as app

VALUES = {"xbt": 185.0, "btc": 49374.0, "height": 987672, "hashes": 2.591703081967648e19, "change": -0.0839,
          "change_hours": 30.56, "fees": 0.00108, "lowest": 2869.0, "last": 3115.0, "average": 3283.0}
DEFAULTS = {key: float(s[2]) for key, s in app.SETTINGS.items()}


def feed(clock=lambda: 1000.0, **changes):
    v = {**VALUES, **changes}
    pick = lambda *names: lambda: {n: v[n] for n in names}
    f = app.Feed({"xbt": ("XBT price", [("A", pick("xbt"))]), "btc": ("BTC price", [("B", pick("btc"))]),
                  "network": ("Network", [("C", pick("height", "hashes", "change", "change_hours", "fees"))]),
                  "market": ("Rental market", [("D", pick("lowest", "last", "average"))])}, clock)
    for key in f.sources:
        f.refresh(key)
    return f


class Sums(unittest.TestCase):
    def test_matches_the_spreadsheet(self):
        r = app.work_out(VALUES, DEFAULTS)
        self.assertAlmostEqual(r["most"], 2912.545, 2)
        self.assertAlmostEqual(r["most_with_fee"], 2999.921, 2)
        self.assertAlmostEqual(r["earns"], 1042146.05, 1)
        self.assertAlmostEqual(r["offers"]["last"]["discount"], 0.14439, 5)
        self.assertAlmostEqual(r["offers"]["last"]["break_even"], 158.288, 2)

    def test_difficulty_change_inside_the_rental(self):
        r = app.work_out({**VALUES, "change": -0.5, "change_hours": 12}, DEFAULTS)
        self.assertAlmostEqual(r["most"] / app.work_out(VALUES, DEFAULTS)["most"], 1.5)

    def test_halving(self):
        before = app.work_out({**VALUES, "fees": 0, "height": 1049998}, DEFAULTS)["most"]
        after = app.work_out({**VALUES, "fees": 0, "height": 1049999}, DEFAULTS)["most"]
        self.assertAlmostEqual(before / after, 2)

    def test_bits(self):
        self.assertAlmostEqual(app.hashes_from_bits(419477046) / 2.5917030819676e19, 1, 9)
        self.assertAlmostEqual(app.hashes_from_bits(0x1d00ffff) / 2 ** 32, 1, 4)

    def test_advice(self):
        kind = lambda **c: app.advice(app.work_out({**VALUES, **c}, DEFAULTS))[0]
        self.assertEqual([kind(last=2900), kind(), kind(lowest=3000)], ["yes", "some", "no"])


class Feeds(unittest.TestCase):
    def test_falls_back_then_keeps_the_last_value(self):
        def broken():
            raise OSError("down")
        f = app.Feed({"xbt": ("XBT price", [("A", broken), ("B", lambda: {"xbt": 5})])})
        with contextlib.redirect_stderr(io.StringIO()):
            f.refresh("xbt")
            self.assertEqual(f.latest["xbt"][:2], ({"xbt": 5}, "B"))
            f.sources["xbt"][1][:] = [("A", broken)]
            f.refresh("xbt")
        self.assertEqual(f.values(), {"xbt": 5})

    def test_no_advice_on_old_or_missing_prices(self):
        now = [1000.0]
        f = feed(lambda: now[0], last=100.0)
        self.assertIn("Good time to rent", app.live_part(f, DEFAULTS))
        now[0] += app.OLD + 1
        self.assertIn("Prices are out of date", app.live_part(f, DEFAULTS))
        self.assertNotIn("Good time", app.live_part(f, DEFAULTS))
        del f.latest["btc"]
        self.assertIn("Not received yet: BTC price", app.live_part(f, DEFAULTS))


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

    def save(self, **form):
        try:
            with urlopen(self.url + "settings", urlencode(form).encode()) as r:
                return r.status, r.read().decode()
        except HTTPError as error:
            with error:
                return error.code, error.read().decode()

    def test_saves_settings(self):
        status, body = self.save(token=self.server.token, discount="10")
        self.assertEqual(status, 200)
        self.assertIn("value='10'", body)
        self.assertEqual(app.read_settings(self.path)["discount"], 10)

    def test_refuses_bad_settings(self):
        for value in ("nan", "500", "x"):
            self.assertEqual(self.save(token=self.server.token, discount=value)[0], 400)
        self.assertEqual(self.save(token="wrong", discount="10")[0], 403)
        self.assertEqual(self.server.settings, DEFAULTS)

    def test_damaged_settings_file(self):
        with open(self.path, "w") as file:
            file.write("[1")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(app.read_settings(self.path), DEFAULTS)


if __name__ == "__main__":
    unittest.main()
