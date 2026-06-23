from core.prefilter import looks_relevant


def test_prefilter_passes_coordination_cues() -> None:
    assert looks_relevant("I will send the notes tomorrow") is True
    assert looks_relevant("We need the export feature before launch") is True
    assert looks_relevant("We decided to use Postgres") is True
    assert looks_relevant("The payments ticket is merged") is True


def test_prefilter_filters_obviously_irrelevant_message() -> None:
    assert looks_relevant("we should grab lunch") is False


def test_prefilter_fails_open_for_borderline_coordination() -> None:
    assert looks_relevant("Can someone confirm the timeline?") is True

