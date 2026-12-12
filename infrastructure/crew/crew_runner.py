"""Hardened CrewAI execution adapter building fresh agents and tasks per run."""
from __future__ import annotations

from typing import Any, Callable
from datetime import date, datetime, timedelta, timezone
import json

from application.market_service import MarketService
from application.ports import ReportRepositoryPort
from domain.baseline import build_baseline
from infrastructure.crew.guardrails import (
    validate_buy_sell_output,
    validate_prediction_output,
    validate_report_output,
    validate_report_consistency,
)
from infrastructure.crew.llm_factory import create_llm
from infrastructure.experiment import experiment_fingerprint
from infrastructure.settings import Settings


class CrewAIAnalysisRunner:
    def __init__(
        self,
        settings: Settings,
        market_service: MarketService,
        report_repo: ReportRepositoryPort,
    ) -> None:
        self._settings = settings
        self._market = market_service
        self._reports = report_repo

    def run(
        self,
        coin: str,
        on_stage_complete: Callable[[int, str], None] | None = None,
    ) -> str:
        from crewai import Agent, Crew, Process, Task
        from infrastructure.crew.tools import build_toolsets

        llm = create_llm(self._settings)
        toolsets = build_toolsets(self._market)
        snapshot = self._market.get_snapshot(coin)
        if not snapshot.chart or not snapshot.coin.price:
            raise ValueError("Current market snapshot is incomplete")
        observed_at = datetime.now(timezone.utc)
        prompt_version = "forecast_probabilities_v3"
        experiment = experiment_fingerprint(self._settings.agentrouter_model, prompt_version)
        baseline = build_baseline(snapshot, observed_at)
        if on_stage_complete:
            on_stage_complete(-1, json.dumps({
                "observed_at": observed_at.isoformat(),
                "snapshot": snapshot.model_dump(),
                "baseline_forecasts": [row.model_dump(mode="json") for row in baseline],
                "analysis_model": self._settings.agentrouter_model,
                "prompt_version": prompt_version,
                "experiment": experiment,
            }))
        origin_date = observed_at.date()
        target_dates = {horizon: (origin_date + timedelta(days=horizon)).isoformat()
                        for horizon in (5, 10, 30)}

        researcher = Agent(
            role="Crypto Market Data Researcher",
            goal="Find accurate, up-to-date market data for the cryptocurrency {coin}",
            backstory=(
                "A quantitative crypto analyst who relies strictly on verified live market data. "
                "You resolve the exact CoinGecko id first, then pull market metrics, history, "
                "and top-coin comparisons without ever fabricating numbers."
            ),
            tools=toolsets["market"],
            llm=llm,
            max_iter=6,
            max_execution_time=300,
            max_retry_limit=2,
            verbose=False,
            allow_delegation=False,
        )

        news_analyst = Agent(
            role="Crypto News & Sentiment Analyst",
            goal="Discover the latest news, events, and market sentiment around {coin}",
            backstory=(
                "A crypto researcher tracking exchange flows, regulation, protocol upgrades, "
                "and macro catalysts. You separate verified facts from hype and cite every source."
            ),
            tools=toolsets["news"],
            llm=llm,
            max_iter=5,
            max_execution_time=300,
            max_retry_limit=2,
            verbose=False,
            allow_delegation=False,
        )

        price_predictor = Agent(
            role="Crypto Statistical Scenario Analyst",
            goal=(
                "Summarize conditional 5-day, 10-day, and 30-day price scenarios for {coin} "
                "from observed market data and volatility estimates"
            ),
            backstory=(
                "A quantitative forecaster who combines market regime, moving averages, RSI, MACD, "
                "Bollinger Z-score, log-return volatility cones, and catalysts into explicit directional "
                "scenario labels (Increase or Decrease) with uncertainty bands and invalidation levels. "
                "These labels describe the central scenario, not an investment recommendation."
            ),
            tools=toolsets["prediction"],
            llm=llm,
            max_iter=6,
            max_execution_time=300,
            max_retry_limit=2,
            verbose=False,
            allow_delegation=False,
        )

        trade_strategist = Agent(
            role="Crypto Buy & Sell Timing Strategist",
            goal=(
                "Recommend when to buy and when to sell {coin} — including current action "
                "(Buy, Sell, or Wait/Hold), entry zones, exit targets, timing triggers, and "
                "stop-loss levels — based on all research, news, and price predictions"
            ),
            backstory=(
                "A disciplined trading strategist who translates market regime, pivot/Bollinger zones, "
                "1.5x ADR14 stop buffers, and 5d/10d/1m forecasts into concrete entry/exit rules with "
                "explicit confirmation triggers and risk management."
            ),
            tools=toolsets["trade"],
            llm=llm,
            max_iter=6,
            max_execution_time=300,
            max_retry_limit=2,
            verbose=False,
            allow_delegation=False,
        )

        report_writer = Agent(
            role="Crypto Research Report Writer",
            goal="Compile verified market data, news, predictions, and trade timing on {coin} into a report",
            backstory=(
                "An institutional research editor who writes concise, balanced markdown reports "
                "preserving exact numbers, clear bull/bear arguments, and explicit disclaimers."
            ),
            llm=llm,
            max_iter=4,
            max_execution_time=300,
            max_retry_limit=2,
            verbose=False,
            allow_delegation=False,
        )

        market_task = Task(
            description=(
                "Research the cryptocurrency '{coin}'.\n"
                "1. Use Crypto Coin Search to confirm its exact CoinGecko id.\n"
                "2. Use Crypto Market Data for price, market cap, volume, % changes, ATH, and supply.\n"
                "3. Use Crypto Price History for the last 30 days.\n"
                "4. Use Top Crypto Coins by Market Cap to benchmark against market leaders."
            ),
            expected_output=(
                "A factual market snapshot of {coin}: CoinGecko id, symbol, rank, current price, "
                "market cap, volume, 24h/7d/30d/1y changes, ATH distance, supply, and 30d trend."
            ),
            tools=toolsets["market"],
            agent=researcher,
        )

        news_task = Task(
            description=(
                "Run 2-3 focused Serper searches for recent news on '{coin}' cryptocurrency "
                "(catalysts, regulation, ETF/fund flows, protocol upgrades, macro risks) and "
                "synthesize overall market sentiment without running excessive extra queries."
            ),
            expected_output=(
                "A bullet list of 5-8 recent news items (headline, date, source, link, one-line impact) "
                "plus an overall sentiment rating: Bullish / Neutral / Bearish."
            ),
            tools=toolsets["news"],
            agent=news_analyst,
        )

        prediction_task = Task(
            description=(
                "Prepare a statistical scenario table for '{coin}' at 5, 10, and 30 calendar days. "
                "This is research for later accuracy testing, not personalized investment advice.\n"
                "1. Run Crypto Technical Indicators using the CoinGecko id from the market snapshot.\n"
                "2. Ground target ranges in the 1-sigma 5d/10d/30d volatility cones, regime, RSI, MACD, "
                "Bollinger Z-score, and support/resistance. Do not invent causal certainty.\n"
                "3. For EACH horizon (5-Day, 10-Day, 1-Month), label the central scenario "
                "**Increase** or **Decrease**, and state a USD price range, estimated % change, "
                "confidence (Low/Medium/High), uncalibrated P(Increase) as a numeric percentage, "
                "assumptions, and an invalidation level. Put exactly one complete "
                "forecast row per horizon, with the two USD range endpoints followed by a priced "
                "invalidation level and exactly one 'P(Increase): 55%' field on that row. "
                "State that these probabilities are subjective and uncalibrated and that the scenarios "
                "are not financial advice."
            ),
            expected_output=(
                "Structured 5-day, 10-day, and 1-month Increase/Decrease predictions for {coin} with "
                "price ranges, % changes, confidence, drivers, invalidation triggers, and indicator summary."
            ),
            tools=toolsets["prediction"],
            agent=price_predictor,
            context=[market_task],
            guardrail=lambda result: validate_prediction_output(result, snapshot.coin.price,
                                                               require_probability=True),
            guardrail_max_retries=2,
        )

        buy_sell_task = Task(
            description=(
                "Recommend when to buy and when to sell '{coin}' using prior research and predictions.\n"
                "1. Run Crypto Buy/Sell Zones using the CoinGecko id from the market snapshot.\n"
                "2. Provide: Current Signal (**BUY**, **SELL**, or **WAIT / HOLD**), When to Buy "
                "(USD entry zone, timing window, confirmation triggers), When to Sell / Take Profit "
                "(USD targets, timing window, exit triggers), Stop-Loss / Invalidation level, "
                "estimated Risk/Reward ratio, and a 'not financial advice' disclaimer."
            ),
            expected_output=(
                "Structured buy/sell timing plan for {coin} with Current Signal, Buy Zone & Timing, "
                "Sell Zone & Timing, Stop-Loss / Invalidation level, Risk/Reward, and pivot/Bollinger readings."
            ),
            tools=toolsets["trade"],
            agent=trade_strategist,
            context=[market_task, news_task, prediction_task],
            guardrail=validate_buy_sell_output,
            guardrail_max_retries=2,
        )

        report_task = Task(
            description=(
                "Compile a markdown research report on '{coin}' from the market snapshot, news, "
                "predictions, and buy/sell timing plan. Include: overview, key market metrics table, "
                "30-day price trend, recent news & catalysts, 'Price Predictions (5-Day, 10-Day & 1-Month Outlook)' "
                "table (Horizon | Direction | Expected Price Range | Est. % Change | Confidence | "
                "P(Increase) | Key Drivers), "
                "with UTC target dates in ISO format: 5-Day {target_5}, 10-Day {target_10}, "
                "1-Month {target_30}. Copy each direction, both USD range endpoints, and each literal "
                "P(Increase) field exactly from the prediction task; do not calculate different target "
                "dates, ranges, or probabilities. "
                "State that Low/Medium/High confidence is qualitative and not calibrated to probability. "
                "'Buy & Sell Timing Plan' table (Current Signal | When to Buy | When to Sell | Stop-Loss | "
                "Est. Risk/Reward) with triggers, bull case, bear case / risks, conclusion, and 'not financial advice' disclaimer."
            ),
            expected_output=(
                "Complete markdown research report on {coin} with 5d/10d/1m Increase/Decrease predictions "
                "and a Buy & Sell Timing Plan."
            ),
            agent=report_writer,
            context=[market_task, news_task, prediction_task, buy_sell_task],
            guardrail=lambda result: self._validate_final_report(result, stage_outputs, origin_date),
            guardrail_max_retries=2,
        )

        stage_counter = {"idx": 0}
        stage_outputs: dict[int, str] = {}

        def _task_callback(task_output: Any) -> None:
            raw = getattr(task_output, "raw", None) or str(task_output)
            idx = stage_counter["idx"]
            stage_outputs[idx] = raw
            stage_counter["idx"] = idx + 1
            if on_stage_complete:
                on_stage_complete(idx, raw)

        crew = Crew(
            agents=[
                researcher,
                news_analyst,
                price_predictor,
                trade_strategist,
                report_writer,
            ],
            tasks=[
                market_task,
                news_task,
                prediction_task,
                buy_sell_task,
                report_task,
            ],
            process=Process.sequential,
            cache=True,
            max_rpm=30,
            verbose=False,
            task_callback=_task_callback,
        )

        result = crew.kickoff(inputs={"coin": coin, "target_5": target_dates[5],
                                      "target_10": target_dates[10], "target_30": target_dates[30]})
        final_raw = getattr(result, "raw", None) or str(result)
        if 2 not in stage_outputs:
            raise ValueError("Prediction stage output missing; report cannot be verified")
        validate_report_consistency(stage_outputs[2], final_raw, origin_date)
        if on_stage_complete is None:
            self._reports.write_latest(final_raw, coin_id=snapshot.coin.id)
        return final_raw

    @staticmethod
    def _validate_final_report(result: Any, stage_outputs: dict[int, str], origin_date: date) -> tuple[bool, Any]:
        valid, response = validate_report_output(result)
        if not valid:
            return valid, response
        if 2 not in stage_outputs:
            return False, "Prediction stage output is missing."
        try:
            validate_report_consistency(stage_outputs[2], response, origin_date)
        except ValueError as exc:
            return False, str(exc)
        return True, response
