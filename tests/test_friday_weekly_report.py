from datetime import date, datetime
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml

from src.core import weekly_report


@pytest.mark.parametrize(
    ("run_at", "target"),
    [
        ("2026-12-18T18:17:00+08:00", date(2026, 12, 18)),
        ("2026-12-19T00:15:00+08:00", date(2026, 12, 18)),
        ("2026-12-25T18:17:00+08:00", date(2026, 12, 24)),
        ("2026-12-26T00:15:00+08:00", date(2026, 12, 24)),
        ("2027-01-01T18:17:00+08:00", date(2026, 12, 31)),
    ],
)
def test_twse_cutoff_uses_the_original_week_and_completed_session(run_at, target):
    now = datetime.fromisoformat(run_at)
    cutoff = weekly_report.weekly_report_cutoff(now)
    sessions = weekly_report.weekly_market_dates(cutoff)
    assert (cutoff.weekday(), cutoff.hour, cutoff.minute) == (4, 18, 17)
    assert sessions["tw"] == target
    assert weekly_report.weekly_review_dates(sessions, now)["tw"] == target


@pytest.mark.parametrize("run_at", ["2026-12-18T18:16:59+08:00", "2026-12-21T00:00:00+08:00"])
def test_weekly_cutoff_does_not_backfill_or_run_early(run_at):
    assert weekly_report.weekly_report_cutoff(datetime.fromisoformat(run_at)) is None


def test_missing_calendars_are_not_treated_as_open(monkeypatch):
    monkeypatch.setattr(weekly_report, "get_trading_dates", lambda *_: None)
    cutoff = datetime.fromisoformat("2026-12-25T18:17:00+08:00")
    assert weekly_report.weekly_market_dates(cutoff) == {}


def test_live_overview_cannot_be_relabeled_after_the_next_session_opens():
    cutoff = datetime.fromisoformat("2026-12-18T18:17:00+08:00")
    later = datetime.fromisoformat("2026-12-21T09:30:00+08:00")
    assert "tw" not in weekly_report.weekly_review_dates(
        weekly_report.weekly_market_dates(cutoff), later
    )


@pytest.mark.parametrize(
    ("event", "attempt", "expected"),
    [("schedule", "1", "main.py --weekly-report"), ("schedule", "2", ""),
     ("workflow_dispatch", "1", "main.py --no-market-review --force-run")],
)
def test_workflow_keeps_cron_document_settings_and_manual_dispatch(event, attempt, expected):
    path = Path(__file__).resolve().parents[1] / ".github/workflows/00-daily-analysis.yml"
    cfg = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    assert cfg["on"]["schedule"] == [{"cron": "17 10 * * 5"}]
    step = next(s for s in cfg["jobs"]["analyze"]["steps"] if s["name"] == "执行股票分析")
    assert step["env"]["MERGE_EMAIL_NOTIFICATION"] == "true"
    assert step["env"]["TELEGRAM_REPORT_AS_DOCUMENT"] == "true"
    script = step["run"].split("# 构建命令行参数", 1)[1].replace(
        "${{ github.event.inputs.force_run }}", "true"
    )
    commands = subprocess.check_output(
        ["bash", "-c", 'python() { printf "entry: %s\\n" "$*"; }\n' + script],
        env={"GITHUB_EVENT_NAME": event, "GITHUB_RUN_ATTEMPT": attempt, "MODE": "stocks-only"},
        text=True,
    )
    assert [line.removeprefix("entry: ") for line in commands.splitlines()
            if line.startswith("entry: ")] == ([expected] if expected else [])


@pytest.mark.parametrize(
    ("run_at", "target"), [
        ("2026-12-19T00:15:00+08:00", date(2026, 12, 18)),
        ("2026-12-25T18:17:00+08:00", date(2026, 12, 24)),
    ],
)
def test_analysis_entry_keeps_one_merged_report(run_at, target):
    import main
    from src.notification_sender.telegram_sender import TelegramSender

    now = datetime.fromisoformat(run_at)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    pipeline = MagicMock()
    pipeline._last_local_report_path = "test-only.md"
    pipeline.run.return_value = [
        SimpleNamespace(sentiment_score=70, get_emoji=lambda: "", name="Test", code="006208.TW",
                        operation_advice="", trend_prediction="")
    ]
    pipeline.notifier.generate_aggregate_report.return_value = "holdings"
    pipeline.notifier.is_available.return_value = True
    telegram = TelegramSender(SimpleNamespace(
        telegram_bot_token="TEST", telegram_chat_id="TEST", telegram_report_as_document=True,
        report_language="zh",
    ))
    pipeline.notifier.send.side_effect = lambda content, **_kw: telegram.send_to_telegram(content)

    config = SimpleNamespace(
        stock_list=["006208.TW"], single_stock_notify=False, merge_email_notification=True,
        market_review_enabled=True, market_review_region="tw", trading_day_check_enabled=True,
        analysis_delay=0, schedule_enabled=False, report_type="simple", backtest_enabled=False,
    )
    args = main.parse_arguments(["--weekly-report", "--stocks", "006208.TW"])
    with patch.object(main, "datetime", FrozenDateTime), \
         patch.object(main, "_refresh_stock_index_cache_for_analysis"), \
         patch.object(main, "_run_auto_backtest"), \
         patch("src.core.pipeline.StockAnalysisPipeline", return_value=pipeline), \
         patch.object(main, "_run_market_review_with_shared_lock", return_value="market") as review, \
         patch("src.notification_sender.telegram_sender.requests.post") as telegram_post, \
         patch("src.feishu_doc.FeishuDocManager") as doc:
        telegram_post.return_value.status_code = 200
        telegram_post.return_value.json.return_value = {"ok": True}
        doc.return_value.is_configured.return_value = False
        assert main.run_full_analysis(config, args, ["006208.TW"]) is True

    stock_call = pipeline.run.call_args.kwargs
    assert stock_call["stock_codes"] == ["006208.TW"]
    assert stock_call["merge_notification"] is True
    assert weekly_report.weekly_market_dates(stock_call["current_time"])["tw"] == target
    assert review.call_args.kwargs["review_session_dates"]["tw"] == target
    assert review.call_args.kwargs["merge_notification"] is True
    pipeline.notifier.send.assert_called_once()
    telegram_post.assert_called_once()
    assert telegram_post.call_args.args[0].endswith("/sendDocument")
    payload = telegram_post.call_args.kwargs["files"]["document"][1].decode()
    assert "market" in payload and "holdings" in payload
    assert "18:17" in payload
