# XBT Rental Price

Works out the most to pay for rented BLAKE2b hashrate, from live figures. Packaged for StartOS 0.4.2 (SDK 4.1.0).

- `rental_price.py`: the whole app, Python standard library only.
- `startos/`: the StartOS package. One volume, `main`, holds `settings.json` and is backed up. The page is on port 7154.

## Where figures come from

| Figure | Source | If that fails |
| --- | --- | --- |
| XBT price (highest bid) | NonKYC | xbt.live |
| BTC price | Coinbase | Kraken |
| Difficulty, next change, fees | mempool.guide | mempool.kilombino.com |
| Rental prices | MiningRigRentals | none |

## Run and test

    python3 rental_price.py        # http://localhost:7154
    python3 test_rental_price.py

## Build the package

    PATH=$PWD/../../bin:$PATH BUILDX_BUILDER=start9 make x86
