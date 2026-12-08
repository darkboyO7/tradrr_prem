"""P0 Verification Tests: Production Ledger Isolation and Immutability (P0-6).

Tests:
- Verifies that PaperOrderLedger, when instantiated in tests, redirects away from production directories.
- Verifies that PredictionLedgerService, when instantiated in tests, writes only to isolated temporary directories.
- Verifies that production ledgers are strictly read-only during all test executions.
"""

import hashlib
from pathlib import Path
import pytest

from learning.ledger import PredictionLedgerService, LEDGER_FILE_PATH, PENDING_LEDGER_FILE_PATH
from paper_trading.ledger import (
    PaperOrderLedger,
    DEFAULT_PAPER_LEDGER_PATH,
    DEFAULT_PAPER_POSITIONS_PATH,
    DEFAULT_PAPER_OUTCOMES_PATH,
)
from paper_trading.models import PaperOrder, OrderSide, OrderType, OrderStatus


def test_prediction_ledger_service_isolated_in_test_env():
    """Verify PredictionLedgerService uses isolated temporary paths in the test harness."""
    import learning.ledger as l_ledger
    prod_ledger_path = Path("data/ledger/prediction_outcomes.jsonl").resolve()
    prod_pending_path = Path("data/ledger/pending_predictions.jsonl").resolve()

    # Active paths injected by test environment fixture
    active_ledger_path = Path(l_ledger.LEDGER_FILE_PATH).resolve()
    active_pending_path = Path(l_ledger.PENDING_LEDGER_FILE_PATH).resolve()

    assert active_ledger_path != prod_ledger_path, "LEDGER_FILE_PATH points to production ledger!"
    assert active_pending_path != prod_pending_path, "PENDING_LEDGER_FILE_PATH points to production ledger!"

    service = l_ledger.PredictionLedgerService.get_instance()
    assert Path(service.ledger_file).resolve() != prod_ledger_path
    assert Path(service.pending_ledger_file).resolve() != prod_pending_path


def test_paper_order_ledger_isolated_from_production_defaults():
    """Verify PaperOrderLedger does not target production data/paper_trading files."""
    prod_orders = Path("data/paper_trading/paper_order_ledger.jsonl").resolve()
    prod_positions = Path("data/paper_trading/paper_positions.jsonl").resolve()
    prod_outcomes = Path("data/paper_trading/paper_trade_outcomes.jsonl").resolve()

    # Create default instance without arguments
    ledger = PaperOrderLedger()
    assert ledger.ledger_path.resolve() != prod_orders
    assert ledger.positions_path.resolve() != prod_positions
    assert ledger.outcomes_path.resolve() != prod_outcomes


def test_paper_trading_writes_do_not_mutate_production_files(tmp_path: Path):
    """Verify that writing orders and positions through PaperOrderLedger writes only to isolated sandbox."""
    prod_orders = Path("data/paper_trading/paper_order_ledger.jsonl")
    if prod_orders.exists():
        initial_hash = hashlib.sha256(prod_orders.read_bytes()).hexdigest()
    else:
        initial_hash = None

    # Instantiate isolated ledger
    iso_ledger = PaperOrderLedger(
        ledger_path=tmp_path / "iso_orders.jsonl",
        positions_path=tmp_path / "iso_positions.jsonl",
        outcomes_path=tmp_path / "iso_outcomes.jsonl",
        risk_state_path=tmp_path / "iso_risk.json",
    )

    test_order = PaperOrder(
        order_id="iso_test_ord_1",
        symbol="RELIANCE",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        quantity=5.0,
        status=OrderStatus.FILLED,
        filled_price=2500.0,
    )
    iso_ledger.record_order(test_order)

    # Verify write occurred in isolated file
    assert (tmp_path / "iso_orders.jsonl").exists()
    content = (tmp_path / "iso_orders.jsonl").read_text(encoding="utf-8")
    assert "iso_test_ord_1" in content

    # Verify production file is completely untouched
    if prod_orders.exists() and initial_hash:
        current_hash = hashlib.sha256(prod_orders.read_bytes()).hexdigest()
        assert current_hash == initial_hash, "Production paper_order_ledger.jsonl was mutated!"
