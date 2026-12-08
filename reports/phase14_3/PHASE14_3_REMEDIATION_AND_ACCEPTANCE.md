# JARVIS PHASE 14.3 — CRITICAL FINANCIAL SAFETY AND AUTONOMOUS EXECUTION REMEDIATION & ACCEPTANCE REPORT

**Directive ID:** `JARVIS-PHASE14-3`  
**Primary Repository:** `D:\ant` (`safe-release-baseline` @ `283f1f43d5c71fa989405c48420c46fafe6ab359`)  
**Secondary Advisory System (Read-Only):** `D:\DualMind`  
**Verification Date:** `2026-11-28` *(Full 168-Suite & Post-Legacy Audit Verified `2026-11-29`)*  
**Execution Environment:** Windows / PowerShell / Python `3.14.7` (`pytest 9.1.1` on `D:\ant`, `pytest 9.2.0` on `D:\DualMind`)  
**Active Safety Flags:** `ENABLE_AUTONOMOUS_PAPER_TRADING=False` | `ENABLE_LIVE_TRADING=False` | `ENFORCE_RISK_TOKENS=True`  

---

## Executive Summary & Findings Scorecard

All critical and high-priority remediation tasks mandated by `JARVIS-PHASE14-3` (**Tasks A–E**) plus the follow-on full-repository legacy test reconciliation (`53` pre-existing/legacy failures across `12` suites and `execution/hedging.py`) have been implemented in `D:\ant` without relaxing risk, authentication, or ML governance controls. Post-final-edit isolated verification passed **all `168/168` test suites (`1,257` passed, `0` failed, `0` skipped, `0` errors)** in `D:\ant\tests\` alongside **`5` DualMind advisory/security suites (`23/23` passed)** with zero production data, model, or database mutations (`hash_diffs=0`, `stat_diffs=[]`).

| Directive Task | Scope Summary | Observed Evidence Summary | Classification |
| :--- | :--- | :--- | :---: |
| **Task A — Quotex Risk-Engine Quarantine & Provenance** | Reject all Quotex/OTC/binary forms inside `RiskEngine` before signing; preserve cached provenance in `QuotexNormalizer.to_core_candle()`. | `is_quarantined_symbol()` combines prefix/regex rules with canonical `SymbolResolver` (`MarketType.QUOTEX`, `AssetClass.BINARY_OPTION`, metadata flags) inside `RiskEngine.evaluate_trade()` before R:R; `QUOTEX:EURUSD_OTC` rejected at both R:R=`1.0` and `2.0`; `to_core_candle()` emits `DataSourceState.CACHED` + `source_provider='quotex_file_import'`. | **`VERIFIED`** |
| **Task B — Unify Forex Autonomous Execution & Feed Gate** | Align 7-pair whitelist (`EURUSD`, `GBPUSD`, `USDCHF`, `AUDUSD`, `USDCAD`, `EURGBP`, `EURCHF`), route worker to `ForexPaperTradingEngine`, enforce single `BASE_CURRENCY_UNITS` contract, add fail-closed live FX gate. | Whitelist & blocklist contradictions removed in `paper_trading/worker.py` (fixed missing `settings` import too); canonical `lots_to_units()` / `units_to_lots()` enforced across `RiskEngine`, `ForexPositionSizer`, `ForexPaperTradingEngine`, `DesktopServiceController`, and `worker.py`; Saturday live probe confirmed `validate_forex_quote_for_execution()` rejects stale TV (`156472.6s`), zero-volume 5m bar (`EURCHF`), and >=`5.0`-pip divergences. | **`VERIFIED`** *(Kraken `LOCAL_POLL_CLOCK` caveat disclosed)* |
| **Task C — Mandatory Risk Token Enforcement & Replay Security** | Non-overridable `ENFORCE_RISK_TOKENS=True`, remove `require_risk_token=False` bypasses, canonical symbol identity (`NSE:INFY != BSE:INFY`), persistent managed HMAC keyring, Option A multi-process SQLite `TokenReplayCache`, lock `execute_order()`. | `Settings` validator rejects `False`; `assert_risk_token_policy_enforced()` raises `RISK_POLICY_DISABLED`; `require_risk_token=False` raises `TOKEN_BYPASS_PROHIBITED`; math/stress tests moved to `IsolatedPaperResearchSimulator` blocking `D:\ant\data\`; ephemeral `os.urandom(32)` removed (`RiskSecretError`); Option A SQLite `BEGIN IMMEDIATE` / `WAL` / `quick_check(1)` replay store & `execute_order` `self._lock` verified. | **`VERIFIED`** |
| **Task D — `AlgoEngine` Execution Truthfulness** | Inspect every child fill, never fabricate quantities or return false `COMPLETED` on rejected/failed/timed-out slices, suppress duplicate `algo_id`, reconcile slice status. | `AlgoEngine.execute_algo_plan()` tracks exact slice results, quarantines Quotex, enforces `algo_id` idempotency, queries `get_order_status()` on timeouts/exceptions, and emits accurate terminal states (`COMPLETED`, `PARTIALLY_COMPLETED`, `REJECTED`, `FAILED`, `UNKNOWN_REQUIRES_RECONCILIATION`). | **`VERIFIED`** |
| **Task E — Legacy Test & Execution Reconciliation + DualMind + Ledger Safety** | Resolve `35` Phase 14.2 failures plus remaining legacy suite failures without weakening controls; prove DualMind advisory-only & ledger immutability. | Initial Phase 14.3 run passed `40` suites (`426` passed, `1` pre-existing Stage 4 failure; `128` unrun). Follow-on audit ran all `128` remaining suites (`52` failures across `11` suites), resolved all `53` failures across `12` suites + `execution/hedging.py`, and passed post-edit full verification: **`168/168` suites (`1,257/1,257` passed, `0` failed, `0` skipped)** in `D:\ant`, **`5` suites (`23/23`)** in `D:\DualMind`, and **`0` hash/stat diffs** across `data/` (`132` files) and `models_store/` (`101` files). | **`VERIFIED`** |

### Final Verdict
**Verdict:** **`CONDITIONAL GO FOR SUPERVISED AUTONOMOUS PAPER-TRADING PILOT ONLY`** *(keeping `ENABLE_AUTONOMOUS_PAPER_TRADING=False` and `ENABLE_LIVE_TRADING=False` disabled during Phase 14.3 until operator prerequisites in Section 10 are satisfied)*.

---

## 1. Baseline Git & Complete Hash Inventory

### 1.1 Repository & Working-Tree State
- **Primary Repository (`D:\ant`):**
  - Root (`git rev-parse --show-toplevel`): `D:/ant`
  - Branch (`git rev-parse --abbrev-ref HEAD`): `safe-release-baseline`
  - Commit HEAD (`git rev-parse HEAD`): `283f1f43d5c71fa989405c48420c46fafe6ab359`
  - Pre-Phase-14.3 `git status --porcelain=v2 --ignored` (`backups/phase14_3_pre_remediation/manifest.json`, `2026-11-27T07:19:02.879090+00:00`): `tracked_modified=83`, `untracked=203`, `ignored=52`.
  - Post-Phase-14.3 `git status --porcelain=v2 --ignored`: `tracked_modified=94`, `untracked=205`, `ignored=52`.
  - Post-Legacy-Audit `git status --porcelain=v2 --ignored` (`2026-11-29` post-final-edit): `tracked_modified=99`, `added=0`, `deleted=0`, `untracked=206`, `ignored=52`.
  - Zero destructive Git commands (`reset`, `checkout`, `stash`, `clean`, `commit`) executed; user changes and backups remain intact.
- **Secondary Repository (`D:\DualMind`):**
  - Confirmed **not a Git repository** (`fatal: not a git repository`).
  - Contains `6,153` `.py` files; files modified since `2026-11-27T00:00:00Z` (excluding `.venv`/`__pycache__`): only `.pytest_cache\v\cache\nodeids` (`12,205` bytes, `2026-11-27T06:47:35.428676+00:00`).

### 1.2 Complete Modified & New Source / Test File Hash Inventory (`D:\ant`)
`backups/phase14_3_pre_remediation/manifest.json` captured `37` pre-edit file backups. Three additional source modules (`forex/providers/base.py`, `forex/providers/tradingview_provider.py`, `paper_trading/research_adapter.py`) and `6` test files were added or updated later (`in_manifest=False` noted transparently).

| File Path | In Manifest? | Line Diff vs Backup / Git | Pre-Phase-14.3 SHA-256 (Size B) | Current Post-Phase-14.3 SHA-256 (Size B) |
| :--- | :---: | :---: | :--- | :--- |
| `core/config.py` | Yes | `+19 / -0` | `058e7752c9e6e2e3dc18cde60d6c9ea0098c9360e071929991b260a480c2eb1c` (`9,328`) | `da1fd33faaede7290c7165fa766623063cd673e6738abbc32198e02f0f3a90de` (`10,244`) |
| `core/symbol_resolver.py` | Yes | `+1 / -0` | `4115c4a06856a62a09d822b8fbae40aecaf10e27ec8a66d60f77b395220da726` (`18,700`) | `d61f28933e78f4593214a10f85d485b98060f6990d5df9a760567fea5452fe3f` (`18,748`) |
| `core/tokens.py` | Yes | `+863 / -154` | `003c4c96ba47bab7ce3bdcbdf82605dd77ba4bf90cfa56979510d29afa221e21` (`10,907`) | `00e73ed09d8036a91c14beb23375c70e22e1f5f4623fe6cf6adf2ce60163457b` (`39,143`) |
| `market_data/providers/quotex/normalizer.py` | Yes | `+29 / -3` | `ebac47f92ae57d541470f3584928c8e39eafcbedc4138c078055d5305b7d5e5b` (`9,193`) | `d02311f360f31bb5c46c31bcff7efb952c5bdf66510257cbfdb81ddc47b01063` (`10,475`) |
| `risk/engine.py` | Yes | `+102 / -2` | `76502f5c04c4d20cea036dbefc746797e78c033cd97eb0f3cdde6665a3b588e1` (`28,628`) | `25fe3cd387d341a517eecb4086208ac92331c70332be2e7e9451c1b0f2dd748f` (`33,353`) |
| `paper_trading/engine.py` | Yes | `+104 / -45` | `fabb792a08d7590b046684b29b3f786f892a6174b4dcba4e96746b75082c9625` (`103,058`) | `0e624dc2670e5bfdad87413e5b97ecc625a11094d9161ce22848eb6bf3353530` (`105,583`) |
| `paper_trading/research_adapter.py` | No (New) | `344` lines | *New module* | `145b0a52a46bc5f11f189b06043169d371a6312e0c8c9bdbe69d43518b4c5654` (`14,740`) |
| `paper_trading/worker.py` | Yes | `+171 / -24` | `a511cd129491132fa13fd1bcc2d97fbaefec0dda5189856de8926d2b2cb09f63` (`54,420`) | `51dcd2ae5d608c60b9c11cdb4d6e4e046e89a6ccc041fe5eaed3afdba19296be` (`63,231`) |
| `data/contracts/forex_contract.py` | Yes | `+3 / -1` | `a17cf6bbac25bd4890ecced021100e2d0805d835fd2e7b87b5963aec3210d4b4` (`10,208`) | `e38e4370e40bc2390e0fcce52bf3a703a4077c9966e5f75162d8c96ca78d6924` (`10,264`) |
| `forex/registry.py` | Yes | `+12 / -0` | `e574c4b929ecebabab193eed44122a12c74b3729bce24500ee6716f29b7300d2` (`19,804`) | `351f1906594ca570bf0c6de445b32e0eff092752af2e4f5d9d527a5455447017` (`20,317`) |
| `forex/risk/position_sizing.py` | Yes | `UNCHANGED` (`0/-0`) | `4499425e557c875e9edc5ba56f3f1bf147fcbb70176e3075641528f520f1d4af` (`6,068`) | `4499425e557c875e9edc5ba56f3f1bf147fcbb70176e3075641528f520f1d4af` (`6,068`) |
| `forex/providers/base.py` | No | `140` lines (untracked) | *Unlisted in manifest* | `9916f61a71e2f5e7ba23890c4f9fc744c39cbbd11231747c764c0eb5db71ad64` (`4,932`) |
| `forex/providers/kraken_provider.py` | Yes | `+3 / -0` | `1ea3633321d8fb82e782a457336f3ffe2d3ad577133260d6dde775460449baae` (`8,637`) | `cb4a1b61a1b6e13a3da3fd80c3b35f9946667ee14e00739b70469f4f7f85e90d` (`8,793`) |
| `forex/providers/tradingview_provider.py` | No | `150` lines (untracked) | *Unlisted in manifest* | `d601004b9619604aef29a92e69c23e7805f018a4e3024d7df0e8dda2c8e55653` (`6,238`) |
| `forex/providers/manager.py` | Yes | `+165 / -1` | `6594bd8ad51933ed2bc739ec472091613a986c412e5ac370b30303ed3102fa38` (`8,459`) | `dca283886620daff932f40b4415539ae105413cdd5b9e4e02689991ba8986b8c` (`15,403`) |
| `forex/paper/account.py` | Yes | `+18 / -7` | `ced47256200eef72a9fe3c8ab8ec181df72b713ce08eaecbb1a2f8b59f641206` (`3,524`) | `c871817480ef963f43b4f8be9014ed4bfa6014941f33eb1469e68132b9b8284f` (`3,961`) |
| `forex/paper/execution.py` | Yes | `+170 / -64` | `467672cc361d8ae1366c43335778b07f07bd5ca64957f3f03f89988a4c83c93a` (`15,307`) | `aa3e1898c952647a0480544e466b2206fede585d9ff7924cb26ab9e7e1710311` (`20,017`) |
| `desktop/service_controller.py` | Yes | `+35 / -12` | `26f9d25601f7f1522cf4aac85e1f79ca64d1dd56ac107cb6517b45b71ab83780` (`147,761`) | `551d47af433da7155bc2f8da1388f3c6e7e002e6fcaae2a5523f73b683a51fd0` (`148,839`) |
| `execution/algo.py` | Yes | `+294 / -57` | `ce398616d73ba416169763495432e97569e2da5a275e5dec3697fd60c4298e45` (`12,111`) | `6e80c6cbaa8cb288fddac072a02ddd1b11da03903571447bdfdf9c64b2c54a2b` (`23,227`) |
| `execution/base.py` | Yes | `+1 / -0` | `4c2511d2112b6f49acdfae42e659ef414837e97af5f7cf474a248d70d1c8188e` (`1,707`) | `7cfb53918aed3da495989265f2a5c959b7963ee59c8b51d273254d3eb65d9e1c` (`1,746`) |
| `execution/simulated.py` | Yes | `+8 / -1` | `6ff48a66e43c47cd5412a955ae85be55f621192cc62c05fb6b88dc184fdfa43d` (`7,270`) | `2672b457ee78786104d4881d815d3d1a189f163475d781c041562808ee70d551` (`7,490`) |
| `execution/multi_market.py` | Yes | `+8 / -1` | `1ba1cf8dee418c4bdf5d23e9eac33e614e511eac1886041a5bb16db778f2108b` (`13,499`) | `ad1bb76817e23fb6f1ee2033fd3fcc947de2e8f1d565a294e9ad048342b267b6` (`13,719`) |
| `backtesting/replay.py` | Yes | `+9 / -2` | `20e2574bebaff68c0ac0fcdd4c29d3183d1c795027a8a2d969bf67f3d4cf422d` (`7,449`) | `a79ac04f9943478158ab1c763ad1e2672464a00596e87dee14632451f6229b66` (`7,718`) |
| `tests/conftest.py` | Yes | `+38 / -6` | `9627b032b1afed1d05024986c8d486fba94201164bd1e267d8df2324d37a09a1` (`23,058`) | `d2f5b6291c22e3210161e918147d7a05502c4cf4f7f77f294a78c1bb3dc601bd` (`24,607`) |
| `tests/test_phase14_3_remediation_and_acceptance.py` | No (New) | `970` lines | *New Phase 14.3 test suite* | `4bcc66e657938a86185fed52309f2010361148a599774d237e5a16b3731cbc59` (`43,216`) |
| `tests/test_phase14_2_security_and_acceptance.py` | Yes | `+69 / -62` | `259e0daa3d21637e8c368a457450c2c49c908e5c3d6e753c7b8ee9a4457e1f43` (`36,989`) | `02a59cdc2fb4ef28bd8fd205ccda830cf24ba4ec6fcf6e956d2641b8e2685769` (`36,984`) |
| `tests/test_phase14_1_regression.py` | Yes | `+8 / -5` | `4aa20abfe73c702dcedac99a4bd5a3fda3684537175dbb60ceb7e3725363a7c2` (`17,562`) | `d1516c488dbcecb567ec811cede0861acd2493fac37f3d122eb0387e76ed34ab` (`17,693`) |
| `tests/test_algo_execution.py` | Yes | `+43 / -3` | `04695c0bb4a81be68cea6ba9ae41f76592a67a4c254908b644e1e209ec2b6ccd` (`3,448`) | `80a7d5b12298dae445bc2e0c10f3178e0b87be79a131ea6a6ac9a04bf4b3e91f` (`5,064`) |
| `tests/test_bridge_phase1.py` | Yes | `+32 / -4` | `d74997959a0e698c0924f9a2efaf953b8e4fc9dd1ffd74b1f34ec39822d282e6` (`42,113`) | `e315ff3b497de0fe91bcf1c456682117f7b733189946be9f4652910070527490` (`43,089`) |
| `tests/test_execution.py` | Yes | `+9 / -1` | `8b0daa350470a019a730d9e2d59ba27adc74f285ee6a03150901f36ff6b83d32` (`3,024`) | `7e0ebd732445eb00df2baff057bb08b44d67b6cfc2007dedc1bdc2a124b4361b` (`3,383`) |
| `tests/test_execution_safety_p0.py` | Yes | `+8 / -0` | `896642a24980d359f9c48b96b3085a4c11096bc6a3ea5a8a608e468d5291549e` (`12,686`) | `f13c5e1cd08115daff702d1c82c3b3d86a5a92be9dab55d90195caaa783dc761` (`13,033`) |
| `tests/test_forex_candle_pipeline_and_governance.py` | Yes | `UNCHANGED` (`0/-0`) | `b9770668c169a9b85e98f72d28770df30ea94f34b58f7edca6b242369fc9817e` (`16,527`) | `b9770668c169a9b85e98f72d28770df30ea94f34b58f7edca6b242369fc9817e` (`16,527`) |
| `tests/test_forex_ecosystem.py` | Yes | `+33 / -5` | `b69ae5105494a62b3285141449a01fc5a731c30899580148e84b4b32d97d075a` (`11,932`) | `851ed2b5f23b4ddd0b9efb21ffe3196f5c11937848f97b1342b4448c119dad80` (`12,754`) |
| `tests/test_multi_currency_risk.py` | Yes | `+23 / -4` | `5ac447a31d5494d3648baa47cfa3d92e4a3cee8502195669f971c64374e4229a` (`11,777`) | `6220a573abf1f03a013940324a92c3e28b9834236a4325f02448fc192001b70a` (`12,452`) |
| `tests/test_multi_market.py` | Yes | `+22 / -4` | `a2f089d78b0996308618ddbdd8021eb9cefc9644ea4aff900582cc985b08f012` (`7,688`) | `aeacdbb2eef86a98ec1642e980cad07245d2817aaef258c9e57137a8ddda5774` (`8,646`) |
| `tests/test_p0_paper_accounting.py` | Yes | `+19 / -18` | `123edb9d57cd0273539f16fe8365091ff27b330f9bcd2bfad015626f289722e7` (`10,583`) | `4dd4c746d3b89cd282c2d2c8316f41b9bea95411ae6187120c97b58ea80acf39` (`10,817`) |
| `tests/test_paper_trading.py` | Yes | `+25 / -5` | `4d23852945ba59b0e6e5ba5d2c0d2f21a69a714f0eac2c231a9259b02fec659c` (`4,155`) | `60242c0f7b8a6c61c07017b93630f73a3eb4ee981bf990bc2cec4b62c90d1bdb` (`5,304`) |
| `tests/test_paper_trading_learning_feedback.py` | Yes | `+84 / -22` | `b92447e6ea2049169b0c303fd2fb3630b23c75327e11528da7b764ea2f862ab2` (`24,542`) | `3882db71ccebc65e029bb3c0dd233287dd21344083607c2047e5ff7d6bddf236` (`27,398`) |
| `tests/test_paper_trading_system.py` | Yes | `+144 / -76` | `5e5878fb3c993062aff43f1fc6dfd0cae24d2e25f89784e91c292d47a5589552` (`22,309`) | `0cd6c4baa98b037cd22b87cd3d43d34ef57af7be74105728456d83fb22bd47fa` (`25,661`) |
| `tests/test_phase13b1_financial_recovery.py` | Yes | `+21 / -9` | `4142f2d2050aaec8eb2d065074c15a4812c6695e90e22045e90a89377cf953a8` (`12,808`) | `8a188d50ced96c059dbde47542d95b1b6ef4ee6b305fdeb57da84f6585268d88` (`13,447`) |
| `tests/test_quotex_integration_suite.py` | Yes | `UNCHANGED` (`0/-0`) | `af9abe8f350b7cc892c0d999e866479ce479296f6e80385aed32b29346f86a14` (`20,282`) | `af9abe8f350b7cc892c0d999e866479ce479296f6e80385aed32b29346f86a14` (`20,282`) |
| `tests/test_phase13b5_desktop_controls.py` | No | `209` lines (untracked) | *Unlisted in manifest* | `8a302daf1ffbece100fbfcf258ee8f06d591cce1364c76713a164631e9a20cb7` (`7,396`) |
| `tests/test_phase13c_acceptance.py` | No | `384` lines (untracked) | *Unlisted in manifest* | `a900bf809601c576d2cd93393927fc125b1e6b495d70aee55f5c5fd82cda5986` (`13,557`) |
| `tests/test_phase8_risk_paper_trading.py` | No | `435` lines (untracked) | *Unlisted in manifest* | `400633f74cf10d5b1e955bbebc5783fd3344791a5e0f88e825459e48bf76f7e7` (`18,574`) |
| `tests/test_multi_market_paper_worker.py` | No | `+2 / -2` (tracked) | *Unlisted in manifest* | `675a3565ff9eb825f11914e5c6db1eb1010d7a75645bd4e17c54e38deb7d4059` (`4,329`) |
| `tests/test_full_platform_e2e.py` | No | `+7 / -2` (tracked) | *Unlisted in manifest* | `da8a1babe23b5dc94067af24160e112070393e0f133ad2ecde401cd18f818d07` (`9,855`) |

### 1.3 Post-Legacy Full-Repo Audit Modified File Hash Inventory (`D:\ant`)
`backups/phase14_3_post_legacy_audit/manifest.json` (`2026-11-29T06:16:00.105785+00:00`) backed up all `13` files modified during the post-Phase-14.3 Stage 4 + `128`-suite legacy test reconciliation (`execution/hedging.py` + `12` test files):

| File Path | Line Diff vs Post-Legacy Backup | Pre-Audit Backup SHA-256 (Size B) | Post-Final-Edit SHA-256 (Size B) |
| :--- | :---: | :--- | :--- |
| `execution/hedging.py` | `+9 / -1` | `3b6e9074e36f5604f5ba15f2fde2fb26de7c09ecb45463906e07b29b15207af4` (`8,141`) | `2b619f47768bc646420c127c9d2e647b1af6b10a8f73e64431aba22db10d67c9` (`8,488`) |
| `tests/test_stage4_decision_risk.py` | `+8 / -2` | `37eaf2d3ad22145d2f9d5c5123f0bb7908c69cc68d3655a81df7f5abe4f71117` (`13,560`) | `cd223f9e92c84bc35ae58f4669b17bd28c5932bcaf5b8034c10ce320dafb2749` (`13,783`) |
| `tests/test_api.py` | `+53 / -46` | `9e626a1b1ebdbc3d5d30620ee28cbe7b2be1bf84d54baa3635a981eb196abdb8` (`66,976`) | `15896df8ebb65eae8c6556c208b735a47ff23c30bbd878ed6795147aa5b0c7ae` (`68,327`) |
| `tests/test_adaptive_pipeline.py` | `+20 / -5` | `1d913601167e7708f95e6a7e17a28edd558d75845258d56109ca928f0abf8cb2` (`8,911`) | `13e2afc96e1d2acf32538988bcf62d2c042bcd70701148211c635bfeba61ab13` (`9,622`) |
| `tests/test_dynamic_universe_and_scanner.py` | `+6 / -2` | `016951c61efa685219a82bd592dee20a8f79d6a790a5e8d0b81365899fa02e49` (`8,878`) | `21eb105ae811c3c83ad0d8ff337b7574429eb026bf8b81bd5d9ef3056df3bede` (`9,095`) |
| `tests/test_corrective_acceptance.py` | `+21 / -2` | `4d9f67d13deb55789a0a542e2704baa42ec83ddf38d5461bc2d1d7eee4db901c` (`11,029`) | `eeb7fde94dd0773579e2cfbccb15c501cb36755444e35d6693ab7b44eebdf0bd` (`11,621`) |
| `tests/test_desktop_learning_control_center.py` | `+18 / -0` | `56bbb7318c8415ba5325cb4fef02bb4f5ff13945b3595ef767a8b119b93a8764` (`16,412`) | `f3ed5c7d47b0fd0e108b8d9094dfcf9350c9c4fb64ddd178dda6952d88d5915e` (`16,949`) |
| `tests/test_phase10_acceptance_audit.py` | `+16 / -3` | `f3873601c8a9737e7aa8c65cbab368b9a26b6aa4511174f283a3f2e13058a342` (`37,547`) | `2f3936037f79864197b76cdb55099bec6694631cb04d174073b97d45f9cc7384` (`38,004`) |
| `tests/test_smart_hedging.py` | `+25 / -3` | `6125e2f10f10a59e4c29f98dd654a026473a737388b4f2faa848749c4c6542f9` (`5,133`) | `2280f200cfa7086cbe9f7dc28259d5114194918d3e57308cdf75e93fab9ce840` (`6,062`) |
| `tests/test_snapshot_manager.py` | `+13 / -2` | `9ab20192f6ecfe752aa7a2638f19c9079f4962533c1cad836f03ce831634c0ea` (`4,370`) | `11acc9b19379056d9312456db2271af4d56f1993f677c8deb9cd49ff99aa0f58` (`4,861`) |
| `tests/test_continuous_learning_loop.py` | `+9 / -0` | `c68682f7ed73a1fe34e17b4f523b043af3135394b785a97272ac00f9ecaeaba0` (`27,195`) | `9d06c533f81eba6694a36254c127e3d2709073d4638fb0264be107fb204219e4` (`27,565`) |
| `tests/test_startup_repair_regression.py` | `+1 / -1` | `2b84c1422c9ba5fc841784a6e5f568e1e60ec1e30c850ca45e84df1d2e1d4043` (`6,997`) | `e2ac4cc1b20bb84617b8bbfc06b913a37fb70ec0bb07846b85f5876344d8800c` (`7,044`) |
| `tests/test_live_prediction_pipeline.py` | `+30 / -7` | `d2f95b6af749fe1d2720923b8378defa329a947da8c3a7ecc561c6f7fab62272` (`14,404`) | `7f8fe6187725eb0c5d708977531b5888d8e526a15e628a1cebffdfd236d8ce2f` (`15,519`) |

---

## 2. Backup Paths & SHA-256 Verification

All historical backup sets remain intact and unmodified on disk:

1. **`backups/phase14_3_pre_remediation/` (`39` files total):** `37` path-preserving source/test backups (whose exact SHA-256 digests populate the Pre-Phase-14.3 column in Section 1.2), plus `manifest.json` (`12,191` B) and `pre_pytest_baseline.json` (`2,838` B).
2. **`backups/phase14_2_pre_verification/` (`4` files):**
   - `desktop_service_controller.py`: `88e3fc9140be6f801d5a9b0925475079288ab66701c2706f71800790bfc32ccc` (`146,529` B)
   - `paper_trading_engine.py`: `6f905c5adb8185ffb52b69e81a73bcb816c901ba4c56963ba6e83ccd127c338b` (`101,286` B)
   - `test_phase14_2_security_and_acceptance.py`: `f76d5edeb40b3d5ed3256f6f9ec445da6207e0dbd1d53288a922fac9884acb90` (`24,069` B)
   - `tests_conftest.py`: `baee4719b7150d6fcde95a331453d1e2f08e820d83b2d834e0e0e5c17d62f09c` (`21,260` B)
3. **`backups/phase14_1_pre_remediation/` (`7` files):**
   - `core_config.py`: `17335dc6cc248d04c3f376d4c361697c1dd208402328968288b0b0a43bdccc56` (`9,329` B)
   - `desktop_service_controller.py`: `30e6460f2fa4abc9023ba18883a576fb59cef631765b30058902a66ae7fa2b57` (`145,660` B)
   - `forex_paper_execution.py`: `b1670c80d64e718b92d03016cadaa031dced9639642322b9bc1606dc916399b5` (`14,503` B)
   - `forex_registry.py`: `d880e16bed807ca2ecef2b31cbb3f59250007860ee0828cfebcbc8d7b35ba98d` (`18,345` B)
   - `learning_paper_bridge.py`: `49b1cb8083f92d969482efa4acb72e495c5cb80f706085e8b6570958e316f692` (`29,173` B)
   - `paper_trading_engine.py`: `bcbd5d351f48f455968c8c6c9cace0ef6281afc856dfa0f4c58373c8684e0551` (`98,541` B)
   - `paper_trading_worker.py`: `d011cd8845c94fb10e22a19a88fd349c1b04d3a54b15b2bc9869d1a9c5f21c86` (`53,776` B)
4. **`backups/emergency_2h_baseline/` (`9` files):**
   - `engine.py`: `76502f5c04c4d20cea036dbefc746797e78c033cd97eb0f3cdde6665a3b588e1` (`28,628` B)
   - `execution.py`: `b1670c80d64e718b92d03016cadaa031dced9639642322b9bc1606dc916399b5` (`14,503` B)
   - `fsm.py`: `cc4d72f56b8e53d1b3ee13587106f7904b8ff152b1ede68be473eeba019b56bd` (`19,929` B)
   - `limits.py`: `9d09eb4478adb65659132a52e9899b9025c6a89f47ee3cac09ec5185292e44be` (`2,534` B)
   - `main_window.py`: `99f63038a73ca9092a04180f6e3089a67542efc5d52102d2ccc0c82871d899ea` (`369,242` B)
   - `quotex.py`: `7a1d564b5e31cdacd218e05dd693e80e8bcc97d3f9fffeb414bce351db71e4be` (`574` B)
   - `service_controller.py`: `30e6460f2fa4abc9023ba18883a576fb59cef631765b30058902a66ae7fa2b57` (`145,660` B)
   - `tokens.py`: `bcc46a1160c47aa0d9da10d39726dd2dbfda0c8653d7f0ac65896425fccbf05d` (`8,709` B)
   - `worker.py`: `d011cd8845c94fb10e22a19a88fd349c1b04d3a54b15b2bc9869d1a9c5f21c86` (`53,776` B)
5. **`backups/phase14_3_post_legacy_audit/` (`14` files total):** `13` path-preserving pre-edit backups (`execution/hedging.py` + `12` test suites listed in Section 1.3, each verified against its pre-audit SHA-256), plus `manifest.json` (`3,372` B).

---

## 3. Critical Task A — Quotex Risk-Engine Quarantine & Provenance *(VERIFIED)*

### 3.1 Defects Fixed & Architecture
1. **Pre-Signing Risk-Engine Quarantine ([`core/tokens.py`](file:///d:/ant/core/tokens.py#L77-L111), [`risk/engine.py`](file:///d:/ant/risk/engine.py#L220-L674)):**
   - [`is_quarantined_symbol()`](file:///d:/ant/core/tokens.py#L77-L111) checks venue prefixes (`QUOTEX:`, `OTC:`, `BINARY:`), marker regex (`QUOTEX|OTC|BINARY|QX`), **and** canonical metadata returned by `SymbolResolver.resolve()`: `inst.market == MarketType.QUOTEX`, `inst.asset_class == AssetClass.BINARY_OPTION`, `canonical_symbol.startswith("QUOTEX:")`, `asset_type` containing `"OTC"`/`"PROXY"`, `trading_availability` containing `"UNAVAILABLE"`, `meta["quarantined"] is True`, and `meta["execution_allowed"] is False`.
   - `RiskEngine.evaluate_trade()` executes `is_quarantined_symbol(symbol)` immediately at entry **before** Risk/Reward computation or HMAC signing, returning `QUOTEX_EXECUTION_QUARANTINED`.
2. **Truthful Historical Import Provenance ([`market_data/providers/quotex/normalizer.py`](file:///d:/ant/market_data/providers/quotex/normalizer.py#L233-L270)):**
   - `QuotexNormalizer.to_core_candle()` explicitly propagates `source_provider`, `source_interval`, `timestamp_utc`, and `is_closed=True`, mapping imported/cached `QuotexCandle` records to `DataSourceState.CACHED` (never defaulting to `DataSourceState.LIVE_VERIFIED`).

### 3.2 Direct Quotex Quarantine Evidence
- `is_quarantined_symbol` probe: `QUOTEX:EURUSD` -> `True`, `QUOTEX:EURUSD_OTC` -> `True`, `EURUSD_OTC` -> `True`, `OTC:GBPUSD` -> `True`, `FX:EURUSD` -> `False`, `NSE:INFY` -> `False`.
- `RiskEngine.issue_manual_approval_token("QUOTEX:EURUSD_OTC", price=1.08, stop_loss=1.07, take_profit=1.10)` (valid `R:R=2.0`): returned `(False, None, "QUOTEX_EXECUTION_QUARANTINED: ...")`.
- `QuotexNormalizer.to_core_candle(qc)`: returned `symbol='QUOTEX:EURUSD_OTC'`, `source_state=DataSourceState.CACHED`, `source_provider='quotex_file_import'`, `is_closed=True`.
- Covered by `TestTaskAQuotexQuarantineAndProvenance` (`test_risk_engine_blocks_all_quotex_variants_before_token_signing`, `test_quotex_rejected_across_all_execution_engines`, `test_quotex_to_core_candle_preserves_cached_provenance_and_metadata`).

---

## 4. Critical Task B — Unify Forex Autonomous Execution & Feed Quality Gate *(VERIFIED)*

### 4.1 7-Pair Governance Alignment & Worker Routing
- Unified [`AUTONOMOUS_FOREX_WHITELIST`](file:///d:/ant/forex/registry.py#L347-L355), `APPROVED_FX_SYMBOLS` ([`data/contracts/forex_contract.py`](file:///d:/ant/data/contracts/forex_contract.py)), and [`MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS`](file:///d:/ant/paper_trading/worker.py#L63-L79) on the exact 7 pairs: `AUDUSD`, `EURCHF`, `EURGBP`, `EURUSD`, `GBPUSD`, `USDCAD`, `USDCHF` (with `FX:*` and `FOREX:*` aliases resolved canonically onto `FX:<PAIR>` via [`SymbolResolver._normalize_key()`](file:///d:/ant/core/symbol_resolver.py#L302-L304)).
- Removed `FX:EURUSD` and `FX:EURCHF` from [`PERMANENT_GOVERNANCE_BLOCKLIST`](file:///d:/ant/paper_trading/worker.py#L81-L85). *(Note: `MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS` retains `QUOTEX:BTCUSD_QX` and `QUOTEX:ETHUSD_QX` only for non-executable research/prediction telemetry; execution paths fail closed with `QUOTEX_EXECUTION_QUARANTINED`.)*
- Fixed a missing `from core.config import settings` import in [`paper_trading/worker.py`](file:///d:/ant/paper_trading/worker.py) that previously risked a `NameError` at runtime, and routed FX predictions inside [`_process_instrument_prediction()`](file:///d:/ant/paper_trading/worker.py#L407-L949) via `validate_forex_quote_for_execution()` -> `RiskEngine.evaluate_trade()` -> `governed_units` -> [`ForexPaperTradingEngine.open_position()`](file:///d:/ant/forex/paper/execution.py#L149-L314).

### 4.2 Canonical Forex Quantity Contract (Single Conversion Boundary)
- **Canonical Representation:** `CANONICAL_QUANTITY_UNIT = "BASE_CURRENCY_UNITS"` across [`ForexPairSpecification`](file:///d:/ant/forex/registry.py#L62-L135), `RiskEngine`, `RiskApprovalToken`, [`ForexPositionSizer`](file:///d:/ant/forex/risk/position_sizing.py#L56-L166), [`ForexPaperTradingEngine`](file:///d:/ant/forex/paper/execution.py#L73-L463), `PaperTradingWorker`, `DesktopServiceController`, and ledgers (`1.0` standard lot = `100,000` units, `0.1` mini lot = `10,000` units, `0.01` micro lot = `1,000` units).
- **Single-Boundary Conversion:** [`spec.lots_to_units(lots)`](file:///d:/ant/forex/registry.py#L127-L129) & [`spec.units_to_lots(units)`](file:///d:/ant/forex/registry.py#L131-L135) convert lots <-> units once at execution/UI lot boundaries:
  - [`RiskEngine.evaluate_trade()`](file:///d:/ant/risk/engine.py#L220-L674) evaluates notional and SL exposure in USD across all 7 pairs using base-currency units and emits 6-decimal FX `price_bound` values.
  - [`ForexPaperTradingEngine.open_position()`](file:///d:/ant/forex/paper/execution.py#L149-L314) converts `final_lots` via `spec.lots_to_units(final_lots)` before calling `verify_risk_token_for_order()`, eliminating the Phase 14.2 `100,000x` unit-vs-lot mismatch; [`close_position()`](file:///d:/ant/forex/paper/execution.py#L316-L414) supports partial exits (`lots`); [`ForexVirtualAccount`](file:///d:/ant/forex/paper/account.py#L23-L101) writes state atomically via temp file + `os.replace`.
  - [`DesktopServiceController.submit_forex_paper_order()`](file:///d:/ant/desktop/service_controller.py#L2491-L2564) drops synthetic `1.0` quote fallback and validates quotes via `validate_forex_quote_for_execution()` with canonical unit tokens.

### 4.3 Live 7-Pair Forex Feed-Quality Gate Probe (`2026-11-28`, Saturday UTC ~17:27)
[`validate_forex_quote_for_execution()`](file:///d:/ant/forex/providers/manager.py#L239-L387) fails closed on missing/inverted/non-finite quotes, `is_live=False`/`is_delayed`/`is_cached`/`is_stale`, missing/future/`>300s` stale `timestamp_utc`, excessive spread, >=`5.0`-pip cross-provider divergence, non-monotonic candle timestamps, and zero-volume intraday candles:

| Pair | Provider Used | Bid / Ask | Spread (pips) | `timestamp_source` | TV-Kraken Delta (pips / Anomaly) | Last 5m Vol | Quality Gate Result |
| :--- | :--- | :---: | :---: | :--- | :---: | :---: | :--- |
| `AUDUSD` | `TRADINGVIEW_FX_SCANNER` *(failover)* | `0.66480` / `0.66490` | `1.00` | `EXCHANGE` | `3.0` (`False`) | `0.0` | `False` (`FX_STALE_QUOTE`, age `156472.6s > 300s`) |
| `EURCHF` | `KRAKEN_FX_DIRECT` | `0.91448` / `0.91472` | `2.40` | `LOCAL_POLL_CLOCK` | `3.2` (`False`) | `0.0` | `False` (`FX_ZERO_VOLUME_INTRADAY_BAR`) |
| `EURGBP` | `KRAKEN_FX_DIRECT` | `0.83493` / `0.83494` | `0.10` | `LOCAL_POLL_CLOCK` | `1.35` (`False`) | `131.73` | `True` (`OK`) |
| `EURUSD` | `KRAKEN_FX_DIRECT` | `1.09294` / `1.09295` | `0.10` | `LOCAL_POLL_CLOCK` | `5.4` (`True`) | `33910.97` | `False` (`FX_PROVIDER_DISCREPANCY`) |
| `GBPUSD` | `KRAKEN_FX_DIRECT` | `1.30886` / `1.30892` | `0.60` | `LOCAL_POLL_CLOCK` | `10.1` (`True`) | `6568.30` | `False` (`FX_PROVIDER_DISCREPANCY`) |
| `USDCAD` | `KRAKEN_FX_DIRECT` | `1.42607` / `1.42685` | `7.80` | `LOCAL_POLL_CLOCK` | `15.95` (`True`) | `3109.82` | `False` (`FX_PROVIDER_DISCREPANCY`) |
| `USDCHF` | `KRAKEN_FX_DIRECT` | `0.83676` / `0.83697` | `2.10` | `LOCAL_POLL_CLOCK` | `7.65` (`True`) | `0.0` | `False` (`FX_PROVIDER_DISCREPANCY`) |

*Disclosed Provenance Limitation:* Because Kraken public ticker responses lack per-tick server timestamps, [`KrakenForexProvider`](file:///d:/ant/forex/providers/kraken_provider.py#L50-L217) explicitly marks `timestamp_source="LOCAL_POLL_CLOCK"` rather than spoofing exchange time. During Saturday hours, TradingView pauses at Friday close while Kraken thinly quotes weekend FX, which the cross-provider divergence & staleness checks cleanly rejected.

---

## 5. High-Priority Task C — Token Security, Secret Design & Replay Concurrency *(VERIFIED)*

### 5.1 Token Enforcement & Research Isolation Design
- **Non-Overridable Config Policy:** [`Settings.validate_enforce_risk_tokens()`](file:///d:/ant/core/config.py#L239-L245) raises `ValueError("SECURITY VIOLATION: ENFORCE_RISK_TOKENS cannot be disabled...")` on `ENFORCE_RISK_TOKENS=False` or env override; [`assert_risk_token_policy_enforced()`](file:///d:/ant/core/tokens.py#L114-L124) raises `PermissionError` if deleted/mutated at runtime (`RISK_POLICY_DISABLED`).
- **Bypass Elimination:** `require_risk_token=False` raises `TOKEN_BYPASS_PROHIBITED` across `PaperTradingEngine.create_manual_order()`, `PaperTradingEngine.execute_order()`, and `ForexPaperTradingEngine.open_position()`.
- **Isolated Research Harness:** Pure accounting/slippage/stress tests now use [`IsolatedPaperResearchSimulator`](file:///d:/ant/paper_trading/research_adapter.py#L41-L344), enforced by [`assert_non_production_path()`](file:///d:/ant/paper_trading/research_adapter.py#L28-L38) which raises `PermissionError` on any `D:\ant\data\` ledger path.
- **Canonical Identity Binding:** [`canonicalize_token_symbol()`](file:///d:/ant/core/tokens.py#L320-L380) binds full market/exchange namespaces (`NSE:INFY` != `BSE:INFY`, `FX:EURUSD` != `QUOTEX:EURUSD`, `FOREX:EURUSD` -> `FX:EURUSD`).
- **Persistent Managed Secret & Keyring:** Removed `os.urandom(32)` ephemeral fallback. Absent/weak secrets raise [`RiskSecretError`](file:///d:/ant/core/tokens.py#L69-L70) (observed directly on unconfigured lookup and `'01'*32` repetitive secret). [`write_managed_risk_secret_file()`](file:///d:/ant/core/tokens.py#L225-L267) and [`get_risk_keyring()`](file:///d:/ant/core/tokens.py#L270-L305) bind `key_version` into HMAC payloads for clean rotation.

### 5.2 Option A Multi-Process SQLite Replay Concurrency Architecture
- Chosen Architecture: **Option A — Multi-process SQLite transactional anti-replay store** ([`TokenReplayCache`](file:///d:/ant/core/tokens.py#L383-L698)).
- **Mechanics:** Uses `WAL` journal mode, `synchronous=FULL`, `BEGIN IMMEDIATE` exclusive write transactions (`try_consume_atomic()`), `PRAGMA quick_check(1)` integrity verification on initialization, `_used_default_path` dynamic singleton path handling, and fail-closed [`ReplayStoreUnavailableError`](file:///d:/ant/core/tokens.py#L73-L74) on corrupt SQLite DBs or corrupt JSONL inputs.
- **Process/Thread Ordering:** [`PaperTradingEngine.execute_order()`](file:///d:/ant/paper_trading/engine.py#L1909-L1996) now acquires `with self._lock:` across token verification and fill execution, and `_fill_market_order()` calls `self._persist_session_state()` for exact post-restart cash/fee recovery.

---

## 6. High-Priority Task D — `AlgoEngine` Parent/Child Reconciliation *(VERIFIED)*

[`AlgoEngine.execute_algo_plan()`](file:///d:/ant/execution/algo.py#L235-L557) inspects actual child execution reports instead of trusting scheduled slice sizes:
- **Zero Fabricated Quantities / False `COMPLETED`:** Accumulates `filled_quantity` and realized VWAP strictly from accepted fills (`status == "FILLED"` or verified `filled_quantity > 0`).
- **Accurate Terminal States:** Emits `COMPLETED`, `PARTIALLY_COMPLETED`, `REJECTED` (all slices rejected, `0.0` filled), `FAILED`, or `UNKNOWN_REQUIRES_RECONCILIATION` (unreconciled timeout/exception).
- **Quotex Quarantine, Idempotency & Reconciliation:** Rejects Quotex/OTC parent plans, blocks duplicate `algo_id` submissions, and queries `client.get_order_status()` after slice submission exceptions/timeouts before classifying terminal state.
- **Observed Evidence:** `tests/test_algo_execution.py` (verifies `unauth_report.status == "REJECTED"` without tokens, then `COMPLETED` across `4` token-authorized slices) and `TestTaskDAlgoEngineHonesty::test_algo_partial_rejected_timeout_reconciliation_and_idempotency` both passed in `BATCH_A`.

---

## 7. Complete Order-Route & Mutation Inventory

| Route / Caller | File & Lines | Enforcement & Behavior | Status |
| :--- | :--- | :--- | :---: |
| Desktop Manual Equity/General | [`desktop/service_controller.py`](file:///d:/ant/desktop/service_controller.py#L1807-L1849) | Signs via `RiskEngine.issue_manual_approval_token` -> `PaperTradingEngine.create_manual_order`. | Enforced |
| Desktop Forex Paper Order | [`desktop/service_controller.py`](file:///d:/ant/desktop/service_controller.py#L2491-L2564) | Runs `validate_forex_quote_for_execution()`, signs canonical unit token -> `ForexPaperTradingEngine.open_position`. | Enforced |
| Desktop Analysis Signal | [`desktop/service_controller.py`](file:///d:/ant/desktop/service_controller.py#L329-L827) | Routes via `PaperTradingEngine.process_approved_signal(auto_source="INDIVIDUAL_ANALYSIS")`. | Enforced |
| Core Paper Manual/Limit/Stop | [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py#L700-L1034) | Hard token check + Quotex check + `TOKEN_BYPASS_PROHIBITED` on `require_risk_token=False`. | Enforced |
| Core Paper Signal Unified | [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py#L1519-L1766) | Single AST definition; strict `RiskApprovalToken` + `isinstance` + `quantity`/`price_bound`/single ledger write. | Enforced |
| Core Paper Direct Execute | [`paper_trading/engine.py`](file:///d:/ant/paper_trading/engine.py#L1909-L1996) | Wrapped in `with self._lock:`; rejects `None`/replayed/bypassed tokens (`NO_RISK_TOKEN`/`TOKEN_BYPASS_PROHIBITED`). | Enforced |
| Forex Paper Engine | [`forex/paper/execution.py`](file:///d:/ant/forex/paper/execution.py#L149-L414) | `open_position` enforces whitelist, Quotex block, `BASE_CURRENCY_UNITS` token match, & rejects `require_risk_token=False`; `close_position` handles partial lots safely. | Enforced |
| Autonomous Worker | [`paper_trading/worker.py`](file:///d:/ant/paper_trading/worker.py#L407-L949) | Evaluates live FX gate & `RiskEngine.evaluate_trade`; routes equities to `PaperTradingEngine` & 7 FX pairs via `governed_units` to `ForexPaperTradingEngine`. | Enforced |
| Learning Paper Bridge | [`learning/paper_bridge.py`](file:///d:/ant/learning/paper_bridge.py#L516-L564) | Signs via `RiskEngine` -> routes through `PaperTradingEngine.process_approved_signal`. | Enforced |
| Execution Clients | [`execution/base.py`](file:///d:/ant/execution/base.py#L35-L48), [`simulated.py`](file:///d:/ant/execution/simulated.py#L63-L184), [`multi_market.py`](file:///d:/ant/execution/multi_market.py#L76-L272) | Accept optional `risk_token`; fail closed (`NO_RISK_TOKEN`) when omitted; `QuotexExecutionClient` permanently quarantined. | Fail-Closed |
| Deterministic Replay | [`backtesting/replay.py`](file:///d:/ant/backtesting/replay.py#L57-L184) | Signs `risk_decision.approval_token` from `RiskEngine.evaluate_trade` and forwards `risk_token` to client. | Enforced |
| Algo Engine & Route | [`execution/algo.py`](file:///d:/ant/execution/algo.py#L235-L557), `POST /execution/algo/execute` (`api/main.py:1757`) | FastAPI requires Bearer/API-key auth (`401`); accepts per-slice `risk_tokens`; child fills fail closed (`REJECTED`) without tokens. | Enforced |
| Smart Hedging Engine | [`execution/hedging.py`](file:///d:/ant/execution/hedging.py#L190-L221) | `SmartHedgingEngine.execute_hedge_plan()` accepts optional `risk_tokens: List[Any] \| Dict[str, Any] \| None = None` and forwards `risk_token=tok` to `client.place_order(...)`; fails closed (`REJECTED`/`NO_RISK_TOKEN`) when omitted (`test_smart_hedging.py` `5/5`). | Enforced (Fail-Closed Default) |
| CLI Paper Runner & Hedge HTTP Route | [`scripts/run_paper_trader.py`](file:///d:/ant/scripts/run_paper_trader.py#L155-L170), `POST /execution/hedge/execute` | `POST /execution/hedge/execute` requires `401` Bearer/API-key auth and fails closed (`REJECTED`, `filled_quantity == 0.0`) without signed tokens; `scripts/run_paper_trader.py` does not pass `risk_token` and fails closed (`NO_RISK_TOKEN`). | Fail-Closed *(CLI Caller Un-Tokenized)* |
| FastAPI Microstructure Sims | [`api/main.py`](file:///d:/ant/api/main.py#L1820-L3047) | Crossing/DMM/AdaptiveMM/SOR/Orderbook/Basis endpoints require `401` API auth & mutate isolated in-memory simulation engines only (never `PaperTradingEngine`). | Isolated / `401` Auth |
| Binance REST & DualMind Bridge | [`execution/binance_rest.py`](file:///d:/ant/execution/binance_rest.py#L123-L226), [`bridge/router.py`](file:///d:/ant/bridge/router.py#L88-L213) | Binance quarantined to paper/testnet flags; DualMind bridge exposes loopback-only `GET` endpoints (`paper_execution_via_bridge=False`). | Quarantined / Read-Only |

---

## 8. High-Priority Task E — Legacy Test & Execution Reconciliation *(VERIFIED)*

### 8.1 Phase 14.3 Initial Reconciliation (`35` Phase 14.2 Failures)
All `35` Phase 14.2 failures were classified strictly under the six Directive Section 7 categories without weakening any risk or auth invariant:

| Directive Category | Affected Files & Root Cause | Resolution Applied | Control Weakened? |
| :--- | :--- | :--- | :---: |
| **1. Genuine Regression** | `paper_trading/worker.py` (`NameError` on missing `settings`, `FX:EURUSD`/`FX:EURCHF` blocklist contradiction, wrong engine routing); `execution/algo.py` (false `COMPLETED`); `paper_trading/engine.py` (`_fill_market_order` missing `_persist_session_state()`, unlocked `execute_order`). | Fixed all production bugs directly in source modules and verified via dedicated regression tests. | **No** |
| **2. Legacy Caller Requiring Valid Token** | `tests/test_algo_execution.py`, `test_bridge_phase1.py`, `test_execution.py`, `test_execution_safety_p0.py`, `test_forex_ecosystem.py`, `test_multi_currency_risk.py`, `test_multi_market.py`, `test_paper_trading.py`, `test_paper_trading_learning_feedback.py`, `test_paper_trading_system.py`, `test_full_platform_e2e.py`; `backtesting/replay.py`. | Added negative un-tokenized assertions where applicable and updated intended simulated-fill paths to obtain legitimate `RiskApprovalToken`s from `RiskEngine.issue_manual_approval_token(...)` / `evaluate_trade()`. (`scripts/run_paper_trader.py` remains a fail-closed CLI caller unless migrated similarly.) | **No** |
| **3. Research-Only Simulation Isolated** | `tests/test_p0_paper_accounting.py`, `tests/test_phase13b1_financial_recovery.py`, `tests/test_phase8_risk_paper_trading.py`. | Migrated pure accounting, slippage, & ledger-recovery tests to `IsolatedPaperResearchSimulator` (which enforces `PermissionError` against `D:\ant\data\`), while `PaperTradingEngine` stays token-locked. | **No** |
| **4. Unsupported Route Quarantined** | `tests/test_multi_market_paper_worker.py` (expected `FX:EURUSD` governance rejection); Quotex routes. | Replaced obsolete `FX:EURUSD` assertion with non-whitelisted `EURCAD`; enforced Quotex quarantine at risk/engine/algo layers. | **No** |
| **5. Test Expecting Unauthenticated Access / Sandbox** | `tests/test_multi_market.py` (`/instruments` `401` failure); `tests/conftest.py`, `tests/test_phase13b5_desktop_controls.py`, `tests/test_phase13c_acceptance.py` (`fsm_state.json` & secret/replay isolation). | Added explicit negative `401` assertion + `Authorization: Bearer jarvis-test-market-token`; redirected `fsm_state.json` cleanup into `isolate_test_environment["paper_dir"]` and provisioned per-test secret/DB in `tmp_path` + `os.environ`. | **No** |
| **6. Real Defect / Tightened Contract Assertions** | `tests/test_phase14_1_regression.py`, `tests/test_phase14_2_security_and_acceptance.py`, `tests/test_phase14_3_remediation_and_acceptance.py`. | Updated FX tests to `10000.0` `BASE_CURRENCY_UNITS` + fresh timestamps; aligned Phase 14.2 assertions with Phase 14.3 fail-closed upgrades (`RISK_POLICY_DISABLED`, `ReplayStoreUnavailableError`, SQLite multi-process `True`, Quotex pre-R:R block); added `26` Phase 14.3 tests. | **No** |

### 8.2 Post-Legacy Full-Repo Audit Reconciliation (`53` Failures Across `12` Suites -> `0` Failures Across `168` Suites)
Running the remaining `128` legacy test suites (`REMAIN_B1`..`REMAIN_B8`, `2026-11-29`) surfaced `52` additional failures across `11` suites alongside the pre-existing `test_stage4_decision_risk.py` failure (`53` total across `12` suites). Every failure was resolved strictly without weakening auth, risk limits, token enforcement, or ML governance:

| Root Cause Category | Suites / Modules Fixed (`Failure Count`) | Exact Remediation Applied | Control Weakened? |
| :--- | :--- | :--- | :---: |
| **API Auth & Fail-Closed Execution Routes** | `tests/test_api.py` (`40`), `tests/test_adaptive_pipeline.py` (`2`), `tests/test_dynamic_universe_and_scanner.py` (`1`) | Added negative `401` assertions for unauthenticated requests (`test_api.py /portfolio/state`, `test_adaptive_pipeline.py`, `test_dynamic_universe_and_scanner.py`) and passed explicit test Bearer tokens (`jarvis-test-admin-token` / `jarvis-test-market-token`). Updated un-tokenized `/execution/algo/execute` & `/execution/hedge/execute` (`test_api.py`) and `PaperTradingEngine` (`test_adaptive_pipeline.py`) to assert fail-closed `REJECTED` (`filled_quantity == 0.0`) before exercising signed `RiskApprovalToken` (`FILLED`). | **No** |
| **Smart Hedging Token Support** | `execution/hedging.py` (`L190-L221`), `tests/test_smart_hedging.py` (`1`) | Added optional `risk_tokens: List[Any] \| Dict[str, Any] \| None = None` to `SmartHedgingEngine.execute_hedge_plan()` forwarding `risk_token=tok` to `client.place_order(...)`; verified fail-closed `REJECTED` without tokens and `FILLED` with signed `BTC-USD` token. | **No** |
| **Legacy Callers / Risk-Limit Fixture Collisions** | `tests/test_stage4_decision_risk.py` (`1`), `tests/test_corrective_acceptance.py` (`1`), `tests/test_phase10_acceptance_audit.py` (`1`) | Updated Stage 4 open positions from colliding `"DIVERSIFIED"` sector to `4` distinct-sector positions summing `$85,000` (`NSE:TCS`, `NSE:HDFCBANK`, `NSE:RELIANCE`, `NSE:TATASTEEL`) so `NSE:NEWSTOCK` hits `EXPOSURE_LIMIT_LEVERAGE` cleanly; passed signed `RiskApprovalToken`s in `test_corrective_acceptance.py` (using `st.last_price`) & `test_phase10_acceptance_audit.py` (`approved_qty = float(int(tok.approved_quantity))` respecting `max_single_position_pct=0.25`). | **No** |
| **Unpromoted Production ML Champion & Stale Price/Brier Assertions** | `tests/test_continuous_learning_loop.py` (`1`), `tests/test_desktop_learning_control_center.py` (`1`), `tests/test_startup_repair_regression.py` (`1`), `tests/test_live_prediction_pipeline.py` (`2`) | Kept production `models_store/lgbm_champion_v1.0/v1.0.0/` empty/fail-closed (`None`, `"Candidate Model:"`, `ML == "UNAVAILABLE"`). Fixed `test_continuous_learning_loop.py` (`cand.metadata.is_production_ready = True` in `tmp_path` test registry after verifying fail-closed `None`); passed `current_market_price=1500.0` + signed token in `test_desktop_learning_control_center.py`; aligned `test_startup_repair_regression.py`; fixed `test_live_prediction_pipeline.py` (`raw_scores`, `ML` availability matching `get_active_champion_model()`, `learning/ledger.py` multi-class `[0.0, 2.0]` / binary `[0.0, 1.0]` Brier bounds, un-tokenized `REJECTED` + token-authorized `FILLED`). | **No** |
| **Isolated Snapshot Ledger Rehydration** | `tests/test_snapshot_manager.py` (`1`) | Provisioned a dedicated `PaperOrderLedger` in `tmp_path / "cold"` for `cold_engine` (`$100k`) so it no longer collided with `conftest.py`'s per-test session ledger used by `engine` (`$50k`). | **No** |

---

## 9. Raw Test Outputs, Independent Forensic Evidence & Ledger Immutability

### 9.1 Verbatim Post-Final-Edit Test Batches & Historical Baseline

#### A. Initial Phase 14.3 Baseline Run (`2026-11-28`, `40` Suites + `4` DualMind Suites) & Pre-Audit `128`-Suite Scan (`2026-11-29`)
| Check / Batch | Exit Code | Duration | Passed | Failed | Skipped | Notes |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **Phase 14.3 `BATCH_A`** (`24` suites) | `0` | `181.31s` (`0:03:01`) | **`263`** | `0` | `0` | Phase 14.3 (`26`), 14.2, 14.1, 13B1–13C, Algo, Worker, Paper, FX, Bridge, E2E. |
| **Phase 14.3 `BATCH_B`** (`15` suites) | `0` | `128.48s` (`0:02:08`) | **`153`** | `0` | `0` | Quotex, Replay, P2 Security, Risk, Clean FX, Binary Backtest, Stage 5, Research. |
| **Phase 14.3 `BATCH_C`** (`1` suite) | `1` | `6.91s` | `10` | **`1`** | `0` | Pre-audit Stage 4 failure (`EXPOSURE_LIMIT_SECTOR` before `EXPOSURE_LIMIT_LEVERAGE`). |
| **DualMind (`4` suites, `2026-11-28`)** | `0` | `8.96s` | **`18`** | `0` | `0` | Loopback bridge subprocess, prompt sanitization, zero-spend, config/security. |
| **Pre-Audit `REMAIN_B1`..`B8`** (`128` suites) | `mixed` (`B6`/`B8` `0`) | `677.78s` sum | **`698`** | **`52`** | `0` | `52` failures across `11` suites (`REMAIN_B6` `171/171`, `REMAIN_B8` `64/64`; `hash_diffs=0`, `stat_diffs=[]`). |

#### B. Authoritative Post-Final-Edit Complete `168`-Suite Isolated Verification (`2026-11-29`)
Executed via `run_full_verification.py` (`D:\ant\.venv\Scripts\python.exe -m pytest <batch> -o addopts="-ra --strict-markers" --tb=short`) after the final edit to `tests/test_live_prediction_pipeline.py` (covering all `168` `D:\ant\tests\test_*.py` suites with zero omissions and zero overlap):

| Batch ID | Scope (Suites) | Exit Code | Pytest / Wall Duration | Passed | Failed | Skipped | Data / Model / DM Diffs |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`ANT_B01_REPAIRED_P14`** (`12` repaired + `14.1`, `14.2`, `14.3`, `p2_security`) | `16` | `0` | `134.37s` / `137.04s` | **`218`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B02`** (`test_accuracy_evaluator.py` .. `test_cost_surface_calibrator.py`) | `16` | `0` | `57.20s` / `59.89s` | **`105`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B03`** (`test_covariance_shrinkage.py` .. `test_dataset_partition_invariants.py`) | `16` | `0` | `39.76s` / `42.06s` | **`81`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B04`** (`test_derivatives_pricing.py` .. `test_forex_ecosystem.py`) | `16` | `0` | `129.69s` / `132.33s` | **`106`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B05`** (`test_forex_model_compatibility_and_contract.py` .. `test_metrics.py`) | `16` | `0` | `35.14s` / `38.01s` | **`92`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B06`** (`test_mev_defense.py` .. `test_orderbook_simulator.py`) | `16` | `0` | `12.21s` / `14.69s` | **`73`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` *(60 warnings)* |
| **`ANT_B07`** (`test_p0_exchange_timestamps.py` .. `test_phase11b2_provenance_correction.py`) | `16` | `0` | `79.06s` / `86.16s` | **`137`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B08`** (`test_phase13b1_financial_recovery.py` .. `test_platform_hardening.py`) | `16` | `0` | `208.00s` / `214.16s` | **`198`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B09`** (`test_portfolio_margin.py` .. `test_smart_order_router.py`) | `16` | `0` | `47.33s` / `49.84s` | **`111`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B10`** (`test_stage1_data_integrity.py` .. `test_triangular_arbitrage.py`) | `16` | `0` | `173.46s` / `178.08s` | **`108`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`ANT_B11`** (`test_validator.py` .. `test_yield_curve.py`) | `8` | `0` | `29.14s` / `32.44s` | **`28`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **TOTAL `D:\ant` (`ANT_B01..B11`)** | **`168`** | **`0`** | **`945.36s` / `984.70s`** | **`1,257`** | **`0`** | **`0`** | **`0` errors, `0` diffs across all batches** |
| **`DM_4_ADVISORY_SECURITY`** (`test_jarvis_bridge_client.py`, `test_p2_prompt_sanitization.py`, `test_phase3b_critique_integration.py`, `test_zero_spend_security.py`) | `4` | `0` | `8.82s` / `14.08s` | **`19`** | `0` | `0` | `(0,0) / (0,0) / (0,0)` |
| **`DualMind 5-Suite Expanded Check`** (`DM_4` + `test_config_and_security.py`) | `5` | `0` | `6.97s` | **`23`** | `0` | `0` | `D:\DualMind\data\dualmind.db` untouched (`159,744` B) |

- **Scope Disclosure:** All **`168`** `test_*.py` suites in `D:\ant\tests\` executed cleanly post-final-edit in isolated mode with **`1,257` passed, `0` failed, `0` skipped, `0` errors** (including standalone confirmation of [`tests/test_live_prediction_pipeline.py`](file:///d:/ant/tests/test_live_prediction_pipeline.py): `5 passed in 8.39s`), alongside **`5` suites (`23/23` passed)** in `D:\DualMind`.

### 9.2 New Phase 14.3 Independent & Adversarial Test Coverage (`26` Tests Collected, Passed in `BATCH_A`)
- `TestTaskAQuotexQuarantineAndProvenance`: `test_risk_engine_blocks_all_quotex_variants_before_token_signing`, `test_quotex_rejected_across_all_execution_engines`, `test_quotex_to_core_candle_preserves_cached_provenance_and_metadata`.
- `TestTaskBForexUnificationAndFeedQuality`: `test_seven_pair_governance_alignment_and_canonical_aliases`, `test_fx_unit_contract_consistency_across_lot_sizes_and_non_usd_pairs`, `test_feed_quality_gate_rejects_bad_quotes_and_preserves_timestamp_source` *(parametrizing multiple invalid feed scenarios)*, `test_forex_lot_sizes_partial_full_exit_and_restart_recovery`, `test_worker_routes_all_seven_fx_pairs_through_forex_engine`.
- `TestTaskCSecurityHardeningAndDurability`: `test_enforce_risk_tokens_non_overridable_and_bypasses_blocked`, `test_canonical_symbol_binding_rejects_cross_exchange_and_cross_market`, `test_managed_hmac_secret_missing_weak_and_key_rotation`, `test_multiprocess_sqlite_replay_and_crash_and_corruption_fail_closed`, `test_execute_order_thread_lock_atomicity`, `test_isolated_research_simulator_blocks_production_data_paths`.
- `TestTaskDAlgoEngineHonesty`: `test_algo_partial_rejected_timeout_reconciliation_and_idempotency`.
- Module-level flag check: `test_permanent_production_safety_flags_remain_disabled`.

### 9.3 Independent 10-Point Runtime Forensic Probe
| # | Verification Probe | Directly Observed Output | Pass |
| :---: | :--- | :--- | :---: |
| 1 | `Settings` production safety flags | `ENABLE_AUTONOMOUS_PAPER_TRADING=False`, `ENABLE_LIVE_TRADING=False`, `ENFORCE_RISK_TOKENS=True` | Yes |
| 2 | `Settings(_env_file=None, ENFORCE_RISK_TOKENS=False)` | `ValidationError: SECURITY VIOLATION: ENFORCE_RISK_TOKENS cannot be disabled...` | Yes |
| 3 | `is_quarantined_symbol()` (`QUOTEX:*`, `*_OTC`, `OTC:*`, `FX:EURUSD`, `NSE:INFY`) | `(True, True, True, True, False, False)` | Yes |
| 4 | `RiskEngine.issue_manual_approval_token("QUOTEX:EURUSD_OTC", ...)` at `R:R=2.0` | `(False, None, "QUOTEX_EXECUTION_QUARANTINED: ...")` | Yes |
| 5 | `QuotexNormalizer.to_core_candle(qc)` | `QUOTEX:EURUSD_OTC`, `DataSourceState.CACHED`, `quotex_file_import`, `is_closed=True` | Yes |
| 6 | Low-entropy secret (`01*32`) validation | Raises `RiskSecretError("Low-entropy repetitive risk token HMAC secret rejected...")` | Yes |
| 7 | `canonicalize_token_symbol()` cross-venue/cross-market isolation | `('NSE:INFY', 'NSE')`, `('BSE:INFY', 'BSE')`, `('FX:EURUSD', 'FOREX')`, `('QUOTEX:EURUSD', 'QUOTEX')` | Yes |
| 8 | `ForexRegistry.get('EURUSD')` unit conversions | `(0.01, 1000.0, 0.01)`, `(0.1, 10000.0, 0.1)`, `(1.0, 100000.0, 1.0)` | Yes |
| 9 | Worker vs Whitelist Governance Check | All 7 pairs in `MAX_PERMISSIBLE_GOVERNANCE_INSTRUMENTS`; `FX:EURUSD`/`FX:EURCHF` removed from `PERMANENT_GOVERNANCE_BLOCKLIST` | Yes |
| 10 | Live 7-pair FX feed gate + post-fix ledger hash check | Weekend staleness/zero-volume/discrepancy blocked; `FINAL_HASH_DIFFS === {}` | Yes |

### 9.4 Production Data Immutability & Pre-Isolation Forensic Timeline
1. **`2026-11-27T07:19:02Z` (`manifest.json`) -> `2026-11-28T05:22:00Z` (`pre_pytest_baseline.json`):** Four production files (`paper_positions.jsonl`, `paper_risk_state.json`, `paper_trade_outcomes.jsonl`, `pending_predictions.jsonl`) changed during `2026-11-27T07:58:12Z–08:02:12Z` external/user activity prior to Phase 14.3 test runs.
2. **`2026-11-28T05:22:00Z` -> `2026-11-28T05:27:10Z`:** Prior to finishing `tests/conftest.py` and test-file isolation remediations, an earlier test/verification run wrote `NSE:TCS_16..19` and `BTC-USD` algo slice rows (`alg_a134c0f1_0..3`) into `paper_order_ledger.jsonl`, `paper_positions.jsonl`, `paper_risk_state.json`, and `paper_session_state.json`.
3. **Post-Isolation Runs (`task-20934`/`task-21023` on `2026-11-28`, and complete `168`-suite + DualMind `task-21302` on `2026-11-29`):** SHA-256 and `stat` (`size`/`mtime_ns`) verification before and after **every single batch** (`ANT_B01..B11`, `DM_4_ADVISORY_SECURITY`, and standalone hash verification) confirmed **`0` hash diffs and `0` stat diffs** across all `132` files in `D:\ant\data\`, all `101` files in `D:\ant\models_store\`, all `2` files in `D:\DualMind\data\`, and byte-for-byte identity across the `13` tracked production ledger/state files below:

| Production Data / State File | Current Size (B) | Post-Fix Pre/Post Diff & SHA-256 |
| :--- | ---: | :---: |
| `data/paper_trading/paper_order_ledger.jsonl` | `115,925` | `UNCHANGED` (`bc9f4e3cb050ae4a3e054dae4380a75c49ef53e15e83607e527106d7280eb46a`) |
| `data/paper_trading/paper_positions.jsonl` | `73,014` | `UNCHANGED` (`4fec9fe8ea3a2bbe52260ce4db2cedf34c51da3182fa0c4818bd7be09ca506ca`) |
| `data/paper_trading/paper_trade_outcomes.jsonl` | `26,294` | `UNCHANGED` (`674396c8daaf9488d4d76499c704fd6f2e8a2b637d75348fd82b96c9343487dd`) |
| `data/paper_trading/paper_risk_state.json` | `483` | `UNCHANGED` (`e275bde54ba4f6ce152f6228efc535c9a6f30e656a96aa8a44843978521e3952`) |
| `data/paper_trading/paper_session_state.json` | `603` | `UNCHANGED` (`7369d6164775e2d84115371d660ada9a6edf59cfbd95fc049952435e5fcc1b90`) |
| `data/paper_trading/fsm_state.json` | *(absent)* | `UNCHANGED` (`None` before & after) |
| `data/paper_trading/forex_paper_positions.json` | `2` | `UNCHANGED` (`44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a`) |
| `data/paper_trading/forex_paper_ledger.jsonl` | `21,733` | `UNCHANGED` (`c34bcc03b925e680614d99a56ea2893bb1b6bff994c31d0e78080d50adf245d3`) |
| `data/paper_trading/forex_account_state.json` | `436` | `UNCHANGED` (`4118245883a7e640cd3975c2658ae49b6f7f11cd5f939a201d5423c453ad7582`) |
| `data/paper_trading/consumed_tokens.jsonl` | `23,347` | `UNCHANGED` (`e6d0401442496504053f266896409c26d74ca61aa4329cfcb206212edb9cecdb`) |
| `data/paper_trading/token_replay.db` | *(absent)* | `UNCHANGED` (`None` before & after) |
| `data/ledger/prediction_outcomes.jsonl` | `71,164,286` | `UNCHANGED` (`0805529337d47e9062762d020d77ce1b2d491e96d0756620e9aac65d3021877e`) |
| `data/ledger/pending_predictions.jsonl` | `2,120,358,227` | `UNCHANGED` (`cec9324a5b1088cf1afaf1df9001394e72887f6400cb0ec9c6f8df980566dd1d`) |

---

## 10. Remaining Non-Blocking Observations, Capability Matrix & Pilot Prerequisites

### 10.1 Remaining Disclosed Defects / Observations (Non-Bypassing)
1. **Unconfigured Production Signing Key by Default:** Because ephemeral fallback was removed, `RiskEngine` signing outside tests intentionally raises `RiskSecretError` until an operator provisions `RISK_TOKEN_SECRET_FILE` / `RISK_TOKEN_SECRET_KEY`.
2. **Fail-Closed CLI Runner (`scripts/run_paper_trader.py`) & HTTP Route (`POST /execution/hedge/execute`):** [`execution/hedging.py`](file:///d:/ant/execution/hedging.py#L190-L221) (`SmartHedgingEngine.execute_hedge_plan()`) now supports optional `risk_tokens` forwarding, while un-tokenized `POST /execution/hedge/execute` calls and [`scripts/run_paper_trader.py`](file:///d:/ant/scripts/run_paper_trader.py#L155-L170) fail closed (`401` / `REJECTED` / `NO_RISK_TOKEN`).
3. **Kraken Timestamp Source:** `KrakenForexProvider` continues to label `timestamp_source="LOCAL_POLL_CLOCK"` due to Kraken ticker API payload constraints.
4. **Empty Production ML Champion Artifacts (`models_store/lgbm_champion_v1.0/v1.0.0`):** Champion ML inference intentionally fails closed (`UNAVAILABLE`, `"Candidate Model: lgbm_champion_v1.0 — Shadow / Validation Only (Production ML Unavailable)"`) until an offline-trained model is explicitly promoted by an operator (zero model training or promotion occurred during Phase 14.3).
*(Resolved since initial Phase 14.3 report: pre-existing `test_stage4_decision_risk.py` sector collision and all `52` remaining legacy test failures across the `128` previously unrun suites have been fixed without control relaxation; all `168/168` suites pass `1,257/1,257`.)*

### 10.2 Final Enabled / Disabled Capability Matrix
| Capability / Subsystem | Current State | Enforcement / Boundary Mechanism |
| :--- | :---: | :--- |
| Real-Money / Live Broker Orders | **DISABLED** | `ENABLE_LIVE_TRADING=False`; live adapters quarantined. |
| Autonomous Paper Trading | **DISABLED** | `ENABLE_AUTONOMOUS_PAPER_TRADING=False` (awaiting operator pilot prerequisites). |
| Simulated Execution & Paper Engines | **ENABLED (Token-Gated)** | `ENFORCE_RISK_TOKENS=True` validated; `require_risk_token=False` blocked (`TOKEN_BYPASS_PROHIBITED`); SQLite `BEGIN IMMEDIATE` replay store. |
| Quotex Historical File Import | **ENABLED (Read-Only / Cached)** | `QuotexNormalizer.to_core_candle()` emits `DataSourceState.CACHED`. |
| Quotex Order Execution & Account Automation | **QUARANTINED** | Blocked at `RiskEngine.evaluate_trade`, `PaperTradingEngine`, `ForexPaperTradingEngine`, `AlgoEngine`, & `QuotexExecutionClient`. |
| 7-Pair Liquid Forex Execution Path | **ENABLED WHEN AUTHORIZED (Feed-Gated)** | `AUTONOMOUS_FOREX_WHITELIST` + `validate_forex_quote_for_execution()` + `BASE_CURRENCY_UNITS` + `ForexPaperTradingEngine`. |
| Non-Whitelist Forex Pairs (e.g., `EURCAD`, `USDJPY`) | **ANALYTICAL ONLY** | Viewable in scanner/registry; rejected for autonomous/paper execution. |
| DualMind Advisory Bridge | **READ-ONLY ADVISORY** | Loopback `GET` routes only (`paper_execution_via_bridge=False`, `trade_authorized=False`). |
| Model Training / Auto-Promotion | **DISABLED** | `ENABLE_MODEL_AUTO_PROMOTION=False`; Phase 14.3 performed zero model training/promotion. |

### 10.3 Operator Checklist Before Enabling Supervised Pilot
Keep `ENABLE_AUTONOMOUS_PAPER_TRADING=False` and `ENABLE_LIVE_TRADING=False` until an operator explicitly:
1. Provisions a managed non-test HMAC key/keyring at `RISK_TOKEN_SECRET_FILE` (`D:\ant\data\security\risk_token.key`) or `RISK_TOKEN_SECRET_KEY`.
2. Archives/separates historical test records (`NSE:TCS_15..19`, `alg_a134c0f1_0..3`) in `data/paper_trading/paper_order_ledger.jsonl` into a clean pilot ledger if clean baseline metrics are desired.
3. Confirms live weekday overlap behavior of `validate_forex_quote_for_execution()` across all 7 approved pairs.
4. Decides whether to wire signed `RiskApprovalToken` provisioning into the standalone [`scripts/run_paper_trader.py`](file:///d:/ant/scripts/run_paper_trader.py) CLI script or keep it fail-closed in favor of [`paper_trading/worker.py`](file:///d:/ant/paper_trading/worker.py).
