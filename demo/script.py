from __future__ import annotations

from models.item import EscalationTier

from demo.types import Act, Beat, BeatType, ChannelSpec, DemoScript, Persona, TeamSpec


SCRIPT = DemoScript(
    personas={
        "ae_maya": Persona(username="Maya Chen", icon_emoji=":woman-office-worker:"),
        "pm_eli": Persona(username="Eli Park", icon_emoji=":spiral_calendar_pad:"),
        "eng_sam": Persona(username="Sam Rivera", icon_emoji=":technologist:"),
    },
    channels={
        "deal": ChannelSpec(key="deal", label="ACME deal room"),
        "backend": ChannelSpec(key="backend", label="Backend"),
        "marketing": ChannelSpec(key="marketing", label="Marketing"),
    },
    teams=(
        TeamSpec(
            id="demo-sales",
            name="Sales",
            channel="deal",
            aliases=("sales", "deal team", "account team"),
        ),
        TeamSpec(
            id="demo-backend",
            name="Backend",
            channel="backend",
            aliases=("backend", "platform backend", "api"),
            github_repo="acme/backend",
            jira_project_key="BE",
        ),
        TeamSpec(
            id="demo-marketing",
            name="Marketing",
            channel="marketing",
            aliases=("marketing", "campaigns"),
        ),
    ),
    acts=(
        Act(
            key="placeholder",
            title="Placeholder demo flow",
            beats=(
                Beat(
                    key="hello",
                    type=BeatType.CHATTER,
                    channel="deal",
                    persona="ae_maya",
                    text="Morning team, quick ACME check-in before the renewal call.",
                ),
                Beat(
                    key="sso-promise",
                    type=BeatType.TRACK,
                    channel="deal",
                    persona="ae_maya",
                    text="Yes, we can support SSO for ACME by June 30.",
                ),
                Beat(
                    key="sso-urgent",
                    type=BeatType.ESCALATE,
                    ref="sso-promise",
                    tier=EscalationTier.URGENT,
                ),
                Beat(
                    key="sso-done",
                    type=BeatType.REACT,
                    ref="sso-promise",
                ),
            ),
        ),
        Act(
            key="dependency",
            title="Placeholder dependency beat",
            beats=(
                Beat(
                    key="export-need",
                    type=BeatType.TRACK,
                    channel="marketing",
                    persona="pm_eli",
                    text="We need the export feature from Backend before the campaign on June 20.",
                ),
                Beat(
                    key="backend-chatter",
                    type=BeatType.CHATTER,
                    channel="backend",
                    persona="eng_sam",
                    text="I’m checking the export endpoint status now.",
                ),
            ),
        ),
    ),
)
