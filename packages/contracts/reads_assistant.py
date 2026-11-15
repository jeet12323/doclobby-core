"""The clinic's own words for its WhatsApp assistant, for the owner's settings screen.

Endpoint, staff only:
    GET /v1/clinic/assistant   -> ClinicAssistant

Written with `org.update_profile` (`settings`: `consent_notice`, `emergency_message`,
`directions`, and `agent: {"playbook": ...}`), which only the owner may run. The server
refuses an unfinished `<<fill in ...>>` and versions a changed consent notice itself.
"""

from packages.contracts.commands import Model


class AssistantCopy(Model):
    consent_notice: str
    emergency_message: str
    directions: str
    playbook: str


class ClinicAssistant(Model):
    current: AssistantCopy  # what patients get today; empty where nothing is written
    consent_version: str  # set by the server when the consent notice changes
    missing: list[str]  # plain names still to write; empty when the assistant is ready
    ready: bool
    # MedCareCrew's signed-off draft to start from. Its <<fill in ...>> parts are the clinic's.
    template: AssistantCopy
