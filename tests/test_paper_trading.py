"""Paper intentions fail closed on timing, exposure, and unverifiable fills."""
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from domain.forecast import ForecastRecord
from domain.paper_trading import PaperOrderIntent, PaperPortfolio, PaperQuote, plan_paper_order
from infrastructure.paper_ledger import ImportedPaperFill, PaperLedger


def forecast() -> ForecastRecord:
    return ForecastRecord(
        job_id="job-1", coin="bitcoin", issued_at=datetime(2026, 1, 1, 12, tzinfo=timezone.utc),
        origin_date="2026-01-01", origin_price=100, horizon=5, direction="increase",
        lower=101, upper=110, confidence="low", invalidation=90,
    )


def test_paper_intent_risk_and_timing():
    now = datetime(2026, 1, 2, 0, 1, tzinfo=timezone.utc)
    quote = PaperQuote(coin="bitcoin", bid=99.9, ask=100, observed_at=now, venue="paper-venue")
    portfolio = PaperPortfolio(equity_usd=10_000, peak_equity_usd=10_000,
                               cash_usd=10_000, daily_pnl_usd=0,
                               gross_exposure_usd=0, coin_units=0)
    intent = plan_paper_order(forecast(), quote, portfolio, now)
    assert intent.side == "buy"
    assert intent.quantity * quote.ask < 101
    assert intent.intent_id == plan_paper_order(forecast(), quote, portfolio, now).intent_id
    with pytest.raises(ValueError, match="stale"):
        plan_paper_order(forecast(), quote.model_copy(update={
            "observed_at": now - timedelta(minutes=1)}), portfolio, now)
    with pytest.raises(ValueError, match="kill switch"):
        plan_paper_order(forecast(), quote, portfolio.model_copy(update={"daily_pnl_usd": -100}), now)
    with pytest.raises(ValueError, match="execution window"):
        late = now + timedelta(minutes=5)
        plan_paper_order(forecast(), quote.model_copy(update={"observed_at": late}),
                         portfolio, late)

    exit_now = datetime(2026, 1, 7, 0, 1, tzinfo=timezone.utc)
    exit_quote = quote.model_copy(update={"observed_at": exit_now})
    exit_portfolio = portfolio.model_copy(update={"coin_units": intent.quantity,
                                             "daily_pnl_usd": -1000})
    assert plan_paper_order(forecast(), exit_quote, exit_portfolio, exit_now).side == "sell"


def test_paper_fill_ledger_rejects_overfill_and_changed_receipt():
    now = datetime(2026, 1, 2, 0, 1, tzinfo=timezone.utc)
    quote = PaperQuote(coin="bitcoin", bid=99.9, ask=100, observed_at=now, venue="paper-venue")
    portfolio = PaperPortfolio(equity_usd=10_000, peak_equity_usd=10_000,
                               cash_usd=10_000, daily_pnl_usd=0,
                               gross_exposure_usd=0, coin_units=0)
    intent = plan_paper_order(forecast(), quote, portfolio, now)
    with tempfile.TemporaryDirectory() as temp:
        ledger = PaperLedger(Path(temp) / "paper.sqlite3")
        try:
            ledger.record_intent(intent)
            ledger.record_intent(intent)
            fill = ImportedPaperFill(intent_id=intent.intent_id, external_fill_id="fill-1",
                                     venue="paper-venue", quantity=intent.quantity / 2,
                                     price=100.1, fee_usd=0.01, filled_at=now)
            receipt = fill.model_dump(mode="json")
            ledger.import_fill(fill, receipt)
            ledger.import_fill(fill, receipt)
            assert ledger.report()["fills"] == 1
            assert ledger.report()["unverified_external_receipts"] == 1
            exit_now = datetime(2026, 1, 7, 0, 1, tzinfo=timezone.utc)
            exit_quote = quote.model_copy(update={"observed_at": exit_now})
            exit_portfolio = portfolio.model_copy(update={"coin_units": intent.quantity})
            exit_intent = plan_paper_order(forecast(), exit_quote, exit_portfolio, exit_now)
            with pytest.raises(ValueError, match="exceeds recorded entry"):
                ledger.record_intent(exit_intent)
            with pytest.raises(ValueError, match="Receipt fields differ"):
                ledger.import_fill(fill, {**receipt, "price": 99})
            overfill = fill.model_copy(update={"external_fill_id": "fill-2",
                                               "quantity": intent.quantity})
            with pytest.raises(ValueError, match="exceed planned"):
                ledger.import_fill(overfill, overfill.model_dump(mode="json"))
            second = fill.model_copy(update={"external_fill_id": "fill-2"})
            ledger.import_fill(second, second.model_dump(mode="json"))
            ledger.record_intent(exit_intent)
            exit_fill = ImportedPaperFill(intent_id=exit_intent.intent_id,
                                          external_fill_id="fill-3", venue="paper-venue",
                                          quantity=intent.quantity, price=110, fee_usd=0.01,
                                          filled_at=exit_now)
            stored = ledger.db.execute("SELECT payload FROM intents WHERE id=?",
                                       (exit_intent.intent_id,)).fetchone()[0]
            assert PaperOrderIntent.model_validate_json(stored).intent_id == exit_intent.intent_id
            assert PaperOrderIntent.model_validate_json(stored).created_at <= exit_now < (
                PaperOrderIntent.model_validate_json(stored).scheduled_at + timedelta(minutes=5)
            )
            ledger.import_fill(exit_fill, exit_fill.model_dump(mode="json"))
            assert ledger.report()["closed_jobs"] == 1
            assert ledger.report()["realized_net_pnl_usd"] > 0
        finally:
            ledger.close()
