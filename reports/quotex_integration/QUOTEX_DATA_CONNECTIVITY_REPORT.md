# QUOTEX DATA CONNECTIVITY REPORT

**Directive ID:** `JARVIS-QUOTEX-IMMEDIATE-03`  
**Modules:** `quotex_instruments.py`, `quotex_data_validator.py`, `quotex_importer.py`, `quotex_provider.py`, `market_data/providers/quotex/*`

## 1. Official Quotex Live Connectivity Status

`QuotexIntelligenceProvider.get_official_connectivity_status()` confirms honestly and fails closed:

- **Source Class:** `QUOTEX_OFFICIAL`
- **Freshness State / Live Mode Status:** `UNAVAILABLE`
- **Official Public API Documented:** `False` (`authorized: False`, `api_endpoint: None`)
- **Historical Import Mode:** `ACTIVE` (`USER_IMPORTED_CSV`, `USER_IMPORTED_JSON`)
- **Prohibited Methods Blocked:** `reverse_engineered_websocket`, `browser_automation`, `cookie_extraction`, `captcha_bypass`, `unofficial_scraping`, `external_fx_proxy_substitution`

No external Forex/Crypto feed is disguised as a Quotex official feed or OTC price.

## 2. Historical CSV & JSON Import Pipeline

`QuotexDataImporter` and `quotex_importer.import_quotex_dataset()` validate and store user-exported OHLCV series across `1m`, `5m`, `15m`, `30m`, `1h`, `4h`, `1d`:

- Normalizes all timestamps explicitly to UTC while retaining raw timestamp strings (`source_timestamp_raw`) and import audit timestamps.
- Rejects negative/zero/non-finite prices and OHLC invariant violations (`low <= open/close <= high`).
- Flags duplicates, out-of-order rows, and interval gaps (`delta > 1.5 * expected_interval_seconds`).
- Retains truthful zero-volume status (`has_genuine_volume = False` when absent; zero fake volume generation).
- Tags every historical import with `source_class="USER_IMPORTED"`, `freshness_state="HISTORICAL"`, and `is_live_verified=False`.

## 3. Sandbox Verification Measurements

- Valid CSV import (`QUOTEX:EURUSD_OTC`, `5m`, `TEST_SYNTHETIC_IMPORT_FIXTURE`): `720` bars imported, `otc_classification="OTC"`, `has_genuine_volume=False`, `is_live_verified=False`.
- Valid JSON import (`QUOTEX:EURUSD`, `5m`, `TEST_SYNTHETIC_IMPORT_FIXTURE`): `720` bars imported, `otc_classification="NON_OTC"`, `has_genuine_volume=True`, `is_live_verified=False`.
- Corrupted `30m` CSV test (`QUOTEX:GBPUSD_OTC`): correctly audited `status="PARTIAL"`, `error_count=2`, `duplicate_count=1`, `gap_count=1`.
- Strict causal MTF resampling from imported `5m` Quotex bars only: produced `240` `15m` bars, `120` `30m` bars, and `60` `1h` bars (`bar_close_time <= max_base_close_time`); downsampling to unimported `1m` returned `0` bars (`UNAVAILABLE`) without fabrication.
- Instrument quarantine: all `39` registered instruments (`17` OTC, `22` Non-OTC) verified `is_executable=False`; unregistered `"UNKNOWN_CUSTOM_OTC"` blocked from silent coercion into ordinary Forex pairs and quarantined on `RiskEngine` & `SmartOrderRouter` (`QUOTEX_EXECUTION_QUARANTINED`).
