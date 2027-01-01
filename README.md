# XBT Compass

Compares what one XBT costs by renting BLAKE2b hashrate, mining at home or buying it, from live figures. Packaged for StartOS 0.4.2 (SDK 4.1.0).

- `xbt_compass.py`: the whole app, Python standard library only.
- `startos/`: the StartOS package. One volume, `main`, holds `settings.json` and is backed up. The page is on port 7154.

## Where figures come from

| Figure | Source | If that fails |
| --- | --- | --- |
| XBT price (lowest ask) | NonKYC | xbt.live |
| Dollars to pounds | Kraken | Coinbase |
| BTC price | Coinbase | Kraken |
| Difficulty, height, fees | mempool.kilombino.com | BlakeStack |
| Rental prices | MiningRigRentals | none |

Any of the prices and the network can also be typed by hand on the page.

## Run and test

    python3 xbt_compass.py        # http://localhost:7154
    python3 test_xbt_compass.py

## Build the package

    PATH=$PWD/../../bin:$PATH BUILDX_BUILDER=start9 make x86
