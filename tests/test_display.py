from models.item import Status, VerificationVerdict
from slack.display import friendly_date, friendly_datetime, status_display, status_emoji, status_label, verdict_frame


def test_status_display_maps_keep_stored_values_separate() -> None:
    assert Status.CONTRADICTED.value == "Contradicted"
    assert status_emoji(Status.CONTRADICTED) == "⚠️"
    assert status_label(Status.CONTRADICTED) == "Conflict"
    assert status_display(Status.CONTRADICTED) == "⚠️ Conflict"


def test_verdict_and_date_display_helpers() -> None:
    assert verdict_frame(VerificationVerdict.UNSUPPORTED) == "❓ *Couldn't find anything backing this up.*"
    assert friendly_date("2026-06-25") == "Jun 25, 2026"
    assert friendly_date(None) == "No date set"
    assert friendly_datetime("2026-06-25T10:30:00+00:00") == "Jun 25, 2026, 10:30 UTC"
