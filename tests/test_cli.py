"""Tests for Unified Master CLI Controller."""

import pytest

from scripts.cli import main


def test_cli_help(capsys):
    """Verify CLI prints help and exits with code 0."""
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "Institutional Trading Intelligence Platform" in captured.out


def test_cli_status(capsys):
    """Verify CLI executes status diagnostics cleanly."""
    res = main(["status"])
    assert res == 0
    captured = capsys.readouterr()
    assert "SYSTEM DIAGNOSTICS" in captured.out
    assert "Operating System" in captured.out


def test_cli_backtest_command(tmp_path, capsys):
    """Verify CLI runs backtest sub-command with authenticated CSV fixture."""
    from datetime import datetime, timedelta
    csv_file = tmp_path / "test_btc.csv"
    now = datetime(2026, 11, 1, 10, 0, 0)
    rows = []
    price = 60000.0
    for i in range(60):
        t = (now + timedelta(minutes=5 * i)).isoformat()
        rows.append(f"{t},{price},{price+10},{price-10},{price+5},100")
        price += 5.0
    csv_file.write_text("timestamp,open,high,low,close,volume\n" + "\n".join(rows), encoding="utf-8")

    res = main(["backtest", "--symbol", "BTC-USD", "--candles", "60", "--data-csv", str(csv_file)])
    assert res == 0
    captured = capsys.readouterr()
    assert "EVENT-DRIVEN BACKTEST EXECUTION SUMMARY" in captured.out
