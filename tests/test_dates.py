from core.dates import resolve_due


BASE = "2026-06-19T12:00:00+04:00"


def test_today_eod_and_by_time_resolution() -> None:
    assert resolve_due("today", BASE, "Asia/Dubai") == "2026-06-19"
    assert resolve_due("EOD", BASE, "Asia/Dubai") == "2026-06-19"
    assert resolve_due("EOD", "2026-06-19T18:00:00+04:00", "Asia/Dubai") == "2026-06-20"
    assert resolve_due("by 5pm", BASE, "Asia/Dubai") == "2026-06-19"
    assert resolve_due("by 9am", BASE, "Asia/Dubai") == "2026-06-20"


def test_tomorrow_weekday_and_next_week_resolution() -> None:
    assert resolve_due("tomorrow", BASE, "Asia/Dubai") == "2026-06-20"
    assert resolve_due("Friday", BASE, "Asia/Dubai") == "2026-06-26"
    assert resolve_due("next week", BASE, "Asia/Dubai") == "2026-06-26"


def test_end_of_month_named_month_and_quarter_resolution() -> None:
    assert resolve_due("end of month", BASE, "Asia/Dubai") == "2026-06-30"
    assert resolve_due("end of June", BASE, "Asia/Dubai") == "2026-06-30"
    assert resolve_due("end of May", BASE, "Asia/Dubai") == "2027-05-31"
    assert resolve_due("Q1", BASE, "Asia/Dubai") == "2027-03-31"
    assert resolve_due("Q2", BASE, "Asia/Dubai") == "2026-06-30"
    assert resolve_due("Q3", BASE, "Asia/Dubai") == "2026-09-30"
    assert resolve_due("Q4", BASE, "Asia/Dubai") == "2026-12-31"


def test_ordinal_day_and_unparseable_resolution() -> None:
    assert resolve_due("the 20th", BASE, "Asia/Dubai") == "2026-06-20"
    assert resolve_due("the 10th", BASE, "Asia/Dubai") == "2026-07-10"
    assert resolve_due("someday", BASE, "Asia/Dubai") is None


def test_relative_dates_use_author_timezone_not_utc_calendar_day() -> None:
    assert resolve_due("today", "2026-06-19T22:30:00+00:00", "Asia/Dubai") == "2026-06-20"
    assert resolve_due("today", "2026-06-19T22:30:00+00:00", "UTC") == "2026-06-19"
