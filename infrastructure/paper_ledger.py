"""Append-only offline paper order and fill journal. No exchange connectivity."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from domain.paper_trading import PaperOrderIntent


class ImportedPaperFill(BaseModel):
    intent_id: str
    external_fill_id: str
    venue: str
    quantity: float = Field(gt=0)
    price: float = Field(gt=0)
    fee_usd: float = Field(ge=0)
    filled_at: datetime


class PaperLedger:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("CREATE TABLE IF NOT EXISTS intents (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS fills (external_fill_id TEXT PRIMARY KEY, "
                        "intent_id TEXT NOT NULL REFERENCES intents(id), payload TEXT NOT NULL, "
                        "receipt_sha256 TEXT NOT NULL, receipt_json TEXT NOT NULL)")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def record_intent(self, intent: PaperOrderIntent) -> None:
        payload = intent.model_dump_json()
        existing = self.db.execute("SELECT payload FROM intents WHERE id=?", (intent.intent_id,)).fetchone()
        if existing:
            if existing[0] != payload:
                raise ValueError("Paper intent id was reused with different content")
            return
        if intent.side == "sell":
            available = 0.0
            for previous_payload, in self.db.execute("SELECT payload FROM intents"):
                previous = PaperOrderIntent.model_validate_json(previous_payload)
                if previous.job_id != intent.job_id:
                    continue
                filled = sum(ImportedPaperFill.model_validate_json(row[0]).quantity for row in
                             self.db.execute("SELECT payload FROM fills WHERE intent_id=?",
                                             (previous.intent_id,)))
                available += filled if previous.side == "buy" else -filled
            if intent.quantity > available * (1 + 1e-9):
                raise ValueError("Paper exit exceeds recorded entry fills")
        self.db.execute("INSERT INTO intents(id,payload) VALUES(?,?)", (intent.intent_id, payload))
        self.db.commit()

    def import_fill(self, fill: ImportedPaperFill, receipt: dict) -> str:
        """Store a supplied receipt verbatim; source authenticity remains unverified."""
        if fill.filled_at.tzinfo is None:
            raise ValueError("Fill time must be timezone aware")
        raw_receipt = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
        if not receipt or ImportedPaperFill.model_validate(receipt) != fill:
            raise ValueError("Receipt fields differ from supplied fill")
        row = self.db.execute("SELECT payload FROM intents WHERE id=?", (fill.intent_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown paper intent")
        intent = PaperOrderIntent.model_validate_json(row[0])
        if fill.venue != intent.venue:
            raise ValueError("Paper fill venue differs from intent")
        filled_at = fill.filled_at.astimezone(timezone.utc)
        if not intent.created_at <= filled_at < intent.scheduled_at + timedelta(minutes=5):
            raise ValueError("Paper fill is outside the frozen execution window")
        existing = self.db.execute("SELECT payload,receipt_json FROM fills WHERE external_fill_id=?",
                                   (fill.external_fill_id,)).fetchone()
        if existing:
            if existing != (fill.model_dump_json(), raw_receipt):
                raise ValueError("Paper fill id was reused with different content")
            return hashlib.sha256(raw_receipt.encode()).hexdigest()
        filled = sum(ImportedPaperFill.model_validate_json(row[0]).quantity for row in
                     self.db.execute("SELECT payload FROM fills WHERE intent_id=?", (fill.intent_id,)))
        if filled + fill.quantity > intent.quantity * (1 + 1e-9):
            raise ValueError("Paper fills exceed planned quantity")
        receipt_hash = hashlib.sha256(raw_receipt.encode()).hexdigest()
        self.db.execute("INSERT INTO fills(external_fill_id,intent_id,payload,receipt_sha256,receipt_json) "
                        "VALUES(?,?,?,?,?)", (fill.external_fill_id, fill.intent_id,
                                               fill.model_dump_json(), receipt_hash, raw_receipt))
        self.db.commit()
        return receipt_hash

    def report(self) -> dict:
        intents = [PaperOrderIntent.model_validate_json(row[0]) for row in
                   self.db.execute("SELECT payload FROM intents ORDER BY rowid")]
        fills = [ImportedPaperFill.model_validate_json(row[0]) for row in
                 self.db.execute("SELECT payload FROM fills ORDER BY rowid")]
        intent_by_id = {intent.intent_id: intent for intent in intents}
        adverse_slippage_usd = 0.0
        filled_notional = 0.0
        by_job: dict[str, dict[str, float]] = {}
        for fill in fills:
            intent = intent_by_id[fill.intent_id]
            adverse_slippage_usd += ((fill.price - intent.reference_price) if intent.side == "buy"
                                     else (intent.reference_price - fill.price)) * fill.quantity
            filled_notional += intent.reference_price * fill.quantity
            totals = by_job.setdefault(intent.job_id, {"buy_qty": 0.0, "buy_cost": 0.0,
                                                        "sell_qty": 0.0, "sell_proceeds": 0.0})
            if intent.side == "buy":
                totals["buy_qty"] += fill.quantity
                totals["buy_cost"] += fill.price * fill.quantity + fill.fee_usd
            else:
                totals["sell_qty"] += fill.quantity
                totals["sell_proceeds"] += fill.price * fill.quantity - fill.fee_usd
        realized_pnl = sum(
            totals["sell_proceeds"] - totals["buy_cost"] / totals["buy_qty"] * totals["sell_qty"]
            for totals in by_job.values() if totals["buy_qty"] > 0 and totals["sell_qty"] > 0
        )
        return {"intents": len(intents), "fills": len(fills),
                "unverified_external_receipts": len(fills),
                "source_authenticity": "manual_receipts_not_exchange_verified",
                "realized_net_pnl_usd": realized_pnl if fills else None,
                "adverse_execution_shortfall_bps": adverse_slippage_usd / filled_notional * 10_000
                                                if filled_notional else None,
                "closed_jobs": sum(t["buy_qty"] > 0 and t["sell_qty"] >= t["buy_qty"] * (1 - 1e-9)
                                   for t in by_job.values()),
                "open_intents": sum(sum(f.quantity for f in fills if f.intent_id == intent.intent_id)
                                    < intent.quantity * (1 - 1e-9) for intent in intents)}
