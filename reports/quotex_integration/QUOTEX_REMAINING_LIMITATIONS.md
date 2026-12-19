# QUOTEX REMAINING LIMITATIONS

**Directive ID:** `JARVIS-QUOTEX-IMMEDIATE-03`  
**Status Disclosure Date:** `2026-12-15`

1. **No Official Authorized Live Quotex Feed:**
   Quotex provides no officially documented public REST API, WebSocket market-data endpoint, or developer API keys. Official live-mode connectivity therefore strictly reports `UNAVAILABLE`. Users must import genuine historical CSV/JSON OHLCV files (`USER_IMPORTED / HISTORICAL`).

2. **No Exchange L2 Order-Book Depth & Frequent Absence of Genuine Volume:**
   Quotex historical exports contain no L2 bid/ask order-book depth (`has_orderbook_depth=False`), and OTC exports often omit volume (`has_genuine_volume=False`). The subsystem refuses to fabricate synthetic volume or depth features.

3. **Unresolved 90% Long-Term Accuracy Objective:**
   Under Section 8 governance (`>= 1,000` resolved directional predictions, `>= 20%` directional coverage, separated BUY/SELL reporting, multi-period chronological out-of-sample evaluation, zero leakage):
   - No live/production Quotex historical outcome ledger with `>= 1,000` resolved predictions currently exists in `D:\ant\data\universe\quotex\` (which holds only the original 2 baseline test files: 3 and 2 bars).
   - Sandbox fixture verification measured `68.75%` (`48` resolved directional calls, `PRELIMINARY_INSUFFICIENT_SAMPLE`) in walk-forward evaluation and `63.793%` (`58` calls, below 90%) in the isolated ML/neural cycle.
   - Real-world Quotex prediction accuracy remains dependent on users supplying substantial genuine historical Quotex CSV/JSON datasets across multiple OTC and Non-OTC instruments.

4. **Execution Permanently Prohibited:**
   By architectural invariant and Directive Section 12, all 39 registered symbols and any unregistered symbols remain blocked from `RiskApprovalToken` issuance (`QUOTEX_EXECUTION_QUARANTINED`) and order routing (`is_executable=False`). No live trading, paper execution, binary options execution, or automatic model promotion is enabled.
