from core.detector import normalize_subject_tag, normalize_subject_tags


def test_normalize_subject_tag_rules() -> None:
    assert normalize_subject_tag(" Launch Date! ") == "launch-date"
    assert normalize_subject_tag("db_choice") == "db-choice"
    assert normalize_subject_tag("feature: Export API!") == "feature:export-api"


def test_normalize_subject_tags_dedupes_and_caps_at_four() -> None:
    assert normalize_subject_tags(
        ["SSO", "sso", "feature:SSO", "launch date", "pricing", "extra"]
    ) == ["sso", "feature:sso", "launch-date", "pricing"]

