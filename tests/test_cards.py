from models.item import (
    Category,
    Confidence,
    Evidence,
    EvidenceSource,
    EvidenceType,
    Item,
    ItemKind,
    RiskLevel,
    Status,
    Verification,
    VerificationVerdict,
)
from slack.cards import (
    CONFIRM_ACTION_ID,
    CREATE_TICKET_ACTION_ID,
    DISMISS_ACTION_ID,
    DRAFT_SAFER_ACTION_ID,
    EDIT_ACTION_ID,
    ESCALATE_ACTION_ID,
    MAX_EXCERPT_CHARS,
    REASSIGN_ACTION_ID,
    SET_STATUS_ACTION_ID,
    build_detection_card,
    fallback_text,
)


def make_item(
    text_excerpt: str = "I will send notes tomorrow.",
    *,
    risk_level: RiskLevel = RiskLevel.LOW,
) -> Item:
    return Item(
        id="item-1",
        kind=ItemKind.COMMITMENT,
        category=Category.FOLLOW_UP,
        source_channel_id="C1",
        source_message_ts="123.456",
        source_permalink="https://slack.example/message",
        author_user_id="U1",
        owner_user_id="U1",
        text_excerpt=text_excerpt,
        subject_tags=["notes"],
        due_date="2026-06-20",
        risk_level=risk_level,
        risk_types=[],
        confidence=Confidence.EXPLICIT,
    )


def test_detection_card_has_req_19_structure_without_buttons() -> None:
    card = build_detection_card(make_item())
    blocks = card["blocks"]

    assert blocks[0]["type"] == "header"
    assert blocks[1]["type"] == "section"
    assert len(blocks[1]["fields"]) == 6
    assert blocks[1]["fields"][0]["text"] == "*Owner:*\n<@U1>"
    assert "*Why flagged:*" in blocks[2]["text"]["text"]
    assert "Checked:" in blocks[3]["elements"][0]["text"]
    assert all(block["type"] != "actions" for block in blocks)


def test_detection_card_respects_block_kit_limits() -> None:
    long_excerpt = "x" * 500
    card = build_detection_card(make_item(text_excerpt=long_excerpt))
    blocks = card["blocks"]
    section_text = blocks[2]["text"]["text"]

    assert len(blocks) <= 50
    assert len(blocks[1]["fields"]) <= 10
    assert len(section_text) <= 3000
    assert ("x" * MAX_EXCERPT_CHARS) not in section_text
    assert "…" in section_text


def test_minimal_privacy_card_omits_excerpt() -> None:
    item = make_item(text_excerpt="private customer detail")
    card = build_detection_card(item, minimal_content=True)
    text = card["blocks"][2]["text"]["text"]

    assert "private customer detail" not in text
    assert "*Due/needed by:*" in text
    assert "notes" in fallback_text(item, minimal_content=True)


def test_verified_risky_card_shows_verdict_evidence_and_phase_7_actions() -> None:
    item = make_item(text_excerpt="We can support SSO by June.")
    item = item.model_copy(
        update={
            "risk_level": RiskLevel.HIGH,
            "verification": Verification(
                verdict=VerificationVerdict.CONTRADICTED,
                summary="Roadmap lists SSO for Q4 2026.",
                suggested_response="I should confirm the SSO timeline first.",
                checked_source="mock,rts",
            ),
            "evidence": [
                Evidence(
                    type=EvidenceType.ROADMAP_REFERENCE,
                    ref="roadmap#sso",
                    snippet="SSO planned Q4 2026",
                    source=EvidenceSource.MOCK,
                )
            ],
        }
    )
    card = build_detection_card(
        item,
        include_actions=True,
        transient_evidence=[
            Evidence(
                type=EvidenceType.PREVIOUS_SIMILAR_ITEM,
                ref="https://slack.example/thread",
                snippet="Prior thread",
                source=EvidenceSource.RTS,
                transient=True,
            )
        ],
    )

    text = card["blocks"][2]["text"]["text"]
    evidence = card["blocks"][3]["elements"][0]["text"]
    actions = card["blocks"][4]["elements"]

    assert "⚠️ *Doesn’t match what’s on record.*" in text
    assert "Roadmap reference" in evidence
    assert "Previous similar item" in evidence
    assert [action["action_id"] for action in actions] == [
        DRAFT_SAFER_ACTION_ID,
        CONFIRM_ACTION_ID,
        EDIT_ACTION_ID,
        REASSIGN_ACTION_ID,
        SET_STATUS_ACTION_ID,
        ESCALATE_ACTION_ID,
        CREATE_TICKET_ACTION_ID,
        DISMISS_ACTION_ID,
    ]


def test_medium_high_non_minimal_cards_show_phase_10_actions() -> None:
    for risk_level in (RiskLevel.MEDIUM, RiskLevel.HIGH):
        card = build_detection_card(make_item(risk_level=risk_level), include_actions=True)
        actions = card["blocks"][4]["elements"]

        assert [action["action_id"] for action in actions] == [
            CONFIRM_ACTION_ID,
            EDIT_ACTION_ID,
            REASSIGN_ACTION_ID,
            SET_STATUS_ACTION_ID,
            ESCALATE_ACTION_ID,
            CREATE_TICKET_ACTION_ID,
            DISMISS_ACTION_ID,
        ]
        assert len(actions) <= 25


def test_low_risk_and_minimal_cards_stay_button_free() -> None:
    low_card = build_detection_card(make_item(), include_actions=True)
    minimal_card = build_detection_card(
        make_item(risk_level=RiskLevel.HIGH),
        minimal_content=True,
        include_actions=True,
    )

    assert all(block["type"] != "actions" for block in low_card["blocks"])
    assert all(block["type"] != "actions" for block in minimal_card["blocks"])


def test_draft_safer_only_with_verification_suggested_response() -> None:
    without_verification = build_detection_card(
        make_item(risk_level=RiskLevel.HIGH),
        include_actions=True,
    )
    with_verification = make_item(risk_level=RiskLevel.HIGH).model_copy(
        update={
            "verification": Verification(
                verdict=VerificationVerdict.UNKNOWN,
                summary="No evidence yet.",
                suggested_response="I will verify this first.",
                checked_source="mock",
            )
        }
    )
    with_verification_card = build_detection_card(with_verification, include_actions=True)

    assert DRAFT_SAFER_ACTION_ID not in [
        action["action_id"] for action in without_verification["blocks"][4]["elements"]
    ]
    assert with_verification_card["blocks"][4]["elements"][0]["action_id"] == DRAFT_SAFER_ACTION_ID


def test_cancelled_card_collapses_without_buttons() -> None:
    item = make_item(risk_level=RiskLevel.HIGH).model_copy(update={"status": Status.CANCELLED})
    card = build_detection_card(item, include_actions=True)

    assert len(card["blocks"]) == 1
    assert card["blocks"][0]["type"] == "section"
    assert "Dismissed" in card["blocks"][0]["text"]["text"]
    assert all(block["type"] != "actions" for block in card["blocks"])
