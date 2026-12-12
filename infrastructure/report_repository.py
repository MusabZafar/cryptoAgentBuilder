"""Atomic file persistence for generated markdown reports."""
from __future__ import annotations

import os
import tempfile
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from domain.models import SavedReport
from domain.forecast import parse_forecast_rows, validate_forecast_geometry


class FileReportRepository:
    def __init__(self, report_file: Path) -> None:
        self._report_file = report_file

    def read_latest(self) -> SavedReport:
        if not self._report_file.exists():
            return SavedReport(exists=False)
        content = self._report_file.read_text(encoding="utf-8", errors="replace")
        mtime = datetime.fromtimestamp(
            self._report_file.stat().st_mtime, tz=timezone.utc
        ).isoformat()
        metadata = {}
        metadata_path = self._report_file.with_suffix(self._report_file.suffix + ".json")
        if metadata_path.exists():
            try:
                candidate = json.loads(metadata_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                candidate = None
            if isinstance(candidate, dict) and candidate.get("report_sha256") == hashlib.sha256(content.encode("utf-8")).hexdigest():
                metadata = candidate
        return SavedReport(exists=True, markdown=content, updated_at=mtime,
                           coin_id=metadata.get("coin_id"), job_id=metadata.get("job_id"))

    def write_latest(self, markdown: str, coin_id: str | None = None, job_id: str | None = None) -> SavedReport:
        self._report_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self._report_file.parent),
                prefix=".crypto-report-",
                suffix=".tmp",
                delete=False,
            ) as handle:
                handle.write(markdown)
                tmp_path = handle.name
            os.replace(tmp_path, self._report_file)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)
        metadata_path = self._report_file.with_suffix(self._report_file.suffix + ".json")
        metadata = {"coin_id": coin_id, "job_id": job_id,
                    "report_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest()}
        meta_tmp = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self._report_file.parent,
                                             prefix=".latest-meta-", suffix=".tmp", delete=False) as handle:
                json.dump(metadata, handle)
                meta_tmp = handle.name
            os.replace(meta_tmp, metadata_path)
        finally:
            if meta_tmp and os.path.exists(meta_tmp):
                os.remove(meta_tmp)
        return self.read_latest()

    def write_run(self, job_id: str, coin: str, markdown: str, outputs: dict[str, str],
                  run_kind: str = "production") -> Path:
        """Keep a report and an audit manifest for each completed run."""
        if run_kind not in {"production", "staging"}:
            raise ValueError("Invalid run kind")
        runs_dir = self._report_file.parent / "data" / "runs"
        runs_dir.mkdir(parents=True, exist_ok=True)
        run_dir = runs_dir / job_id
        if run_dir.exists():
            raise FileExistsError(f"Run artifact already exists: {job_id}")
        staged = Path(tempfile.mkdtemp(prefix=".run-", dir=runs_dir))
        try:
            self._write_staged_run(staged, job_id, coin, markdown, outputs, run_kind)
            os.replace(staged, run_dir)
        finally:
            if staged.exists():
                shutil.rmtree(staged)
        return run_dir / "report.md"

    def read_run(self, job_id: str) -> str | None:
        run_dir = self._report_file.parent / "data" / "runs" / job_id
        report_path = run_dir / "report.md"
        manifest_path = run_dir / "manifest.json"
        if not report_path.exists() or not manifest_path.exists():
            return None
        report_bytes = report_path.read_bytes()
        report = report_bytes.decode("utf-8")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("report_sha256") != hashlib.sha256(report_bytes).hexdigest():
            raise ValueError(f"Archived report checksum mismatch for {job_id}")
        for name, expected in manifest.get("file_sha256", {}).items():
            if name not in {"report.md", "forecasts.json", "market-snapshot.json", "stage-outputs.json", "baseline-forecasts.json"}:
                raise ValueError(f"Unexpected archived file name for {job_id}")
            path = run_dir / name
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError(f"Archived {name} checksum mismatch for {job_id}")
        return report

    def read_run_snapshot(self, job_id: str) -> str | None:
        path = self._report_file.parent / "data" / "runs" / job_id / "market-snapshot.json"
        return path.read_text(encoding="utf-8") if path.exists() else None

    @staticmethod
    def _write_staged_run(run_dir: Path, job_id: str, coin: str, markdown: str,
                          outputs: dict[str, str], run_kind: str) -> None:
        (run_dir / "report.md").write_bytes(markdown.encode("utf-8"))
        (run_dir / "stage-outputs.json").write_text(json.dumps(outputs, indent=2), encoding="utf-8")
        manifest = {
            "job_id": job_id,
            "coin": coin,
            "run_kind": run_kind,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "report_sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
            "stage_sha256": {key: hashlib.sha256(value.encode("utf-8")).hexdigest() for key, value in outputs.items()},
        }
        if "prediction" in outputs and "_market_snapshot" in outputs:
            evidence = json.loads(outputs["_market_snapshot"])
            snapshot = evidence["snapshot"]
            observed_at = datetime.fromisoformat(evidence["observed_at"])
            pinned = bool(evidence.get("experiment"))
            if pinned and "_prediction_issued_at" not in outputs:
                raise ValueError("Pinned experiment requires a prediction issuance timestamp")
            issued_at = datetime.fromisoformat(
                outputs["_prediction_issued_at"] if pinned else evidence["observed_at"]
            )
            if observed_at.tzinfo is None or issued_at.tzinfo is None:
                raise ValueError("Snapshot and forecast timestamps must be timezone aware")
            observed_at = observed_at.astimezone(timezone.utc)
            issued_at = issued_at.astimezone(timezone.utc)
            if pinned and (issued_at < observed_at or issued_at.date() != observed_at.date()):
                raise ValueError("Prediction was issued before its snapshot or after the UTC origin date")
            records = parse_forecast_rows(
                outputs["prediction"], job_id=job_id, coin=snapshot["coin"]["id"],
                issued_at=issued_at, origin_date=issued_at.date().isoformat(),
                origin_price=snapshot["coin"]["price"],
            )
            validate_forecast_geometry(records)
            (run_dir / "forecasts.json").write_text(
                json.dumps([record.model_dump(mode="json") for record in records], indent=2), encoding="utf-8"
            )
            (run_dir / "market-snapshot.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
            manifest["forecast_count"] = len(records)
            manifest["analysis_model"] = evidence.get("analysis_model")
            manifest["prompt_version"] = evidence.get("prompt_version")
            manifest["prediction_issued_at"] = issued_at.isoformat()
            if evidence.get("experiment"):
                manifest["experiment"] = evidence["experiment"]
            if "baseline_forecasts" in evidence:
                (run_dir / "baseline-forecasts.json").write_text(
                    json.dumps(evidence["baseline_forecasts"], indent=2), encoding="utf-8"
                )
                manifest["baseline_method"] = evidence["baseline_forecasts"][0]["method"]
        manifest["file_sha256"] = {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in run_dir.iterdir() if path.is_file()
        }
        (run_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
