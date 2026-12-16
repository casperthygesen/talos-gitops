# electricity-price

Zone `egress`. One Redpanda Connect pod that turns open Danish energy data into the price of a kWh for the Rack power panel of the cockpit. It holds no secret and no ServiceAccount token; the only egress is `api.energidataservice.dk:443` (CiliumNetworkPolicy `electricity-price`). The metrics port is opened by the clusterwide `prometheus-scrape` policy (label `prometheus-scrape`).

## Price

```
price = (spot + grid + transmission + system + elafgift) * (1 + VAT) + markup      [DKK/kWh]
```

| Part | Source |
|---|---|
| spot | `DayAheadPrices`, `PriceArea` DK1, `DayAheadPriceDKK` per MWh, 15-minute slots |
| grid | `DatahubPricelist`, Dinel A/S (`GRID_GLN`), charge `TCL<100_02` "Nettarif C time", the hour's `Price1`..`Price24` |
| transmission, system | `DatahubPricelist`, Energinet (`ENERGINET_GLN`), charges `40000` and `41000` |
| elafgift | the same owner, charge `EA-001` |
| markup | the supplier's own (AURA FlexEl "Tillæg", 0.10 DKK/kWh with VAT); it is not in the open data; `SUPPLIER_MARKUP_DKK_PER_KWH_INCL_VAT` in `config.env` |

Subscriptions are not part of the per-kWh price. Every number and name above, the schedule, the API limits and the plausibility bounds are in `config.env` (ConfigMap `electricity-price-config`, read as environment variables): a different grid company, tariff or supplier is a change there, and `redpanda-connect.yaml` holds only logic.

## Metrics

| Metric | Meaning |
|---|---|
| `electricity_price_dkk_per_kwh{component}` | `spot`, `grid`, `energinet`, `tax`, `vat`, `markup` and `total` for the current slot and hour |
| `electricity_price_updated_timestamp_seconds` | when the gauges were last computed |
| `electricity_price_valid_until_timestamp_seconds` | the gauges keep their last value when no price can be computed, so readers use them only until this time (the last computation plus `MAX_SLOT_AGE`) |
| `electricity_price_fetched_timestamp_seconds{dataset}` | last good fetch |
| `electricity_price_fetch_errors_total{dataset}` | failed fetches |

`ElectricityPriceStale` fires when nothing was computed for an hour.

## API limits

The API allows a few requests a minute (HTTP 429 "Try again in N seconds") and blocks abusive IPs. The pipeline fetches the spot prices hourly and the tariffs every 6 hours, each with a narrow filter and a `limit`; runs one thread; shares a local rate limit of 3 requests a minute; and tries at most 3 times, 65 s apart. The gauges come from the cache every minute, so scrapes never reach the API. A failed fetch keeps the previous data. The last fetched data is kept in a file cache on a ReadWriteMany JuiceFS volume (`electricity-price-cache`, StorageClass `juicefs`), so a restart or a new pod computes prices at once, and a scheduled fetch is skipped while the cached data is younger than `SPOT_MIN_AGE` or `TARIFF_MIN_AGE` (a restart loop cannot become API requests); data older than `CACHE_MAX_AGE` is not used. Only the first start, or an unreadable cache file, waits for the first successful fetch.
