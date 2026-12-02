from .models import Capability, CapabilitySupport, ConnectorCapabilities, ConnectorType

FEATURES = (
    "onboarding", "send_text", "receive_text", "media", "replies", "delivery_status",
    "read_status", "edit", "delete", "contacts", "groups", "history_import",
    "external_outgoing", "provider_limits",
)


def capabilities_for(connector: ConnectorType | str, *, telegram_test=False, email_test=False) -> ConnectorCapabilities:
    connector = ConnectorType(connector)
    features = {
        feature: Capability(
            support=CapabilitySupport.UNVERIFIED,
            evidence="Not implemented or live-verified in this adapter; disabled at runtime.",
        ) for feature in FEATURES
    }
    availability = "disabled"
    if connector == ConnectorType.SIMULATOR:
        availability = "simulator_only"
        features = {
            feature: Capability(
                support=CapabilitySupport.UNSUPPORTED,
                evidence="The deterministic simulator models outbound text only; no provider exists.",
            ) for feature in FEATURES
        }
        features["send_text"] = Capability(
            support=CapabilitySupport.SUPPORTED,
            evidence="Local synthetic provider_accepted/outcome_unknown/failed/expired results; never live delivery.",
        )
    elif connector == ConnectorType.WEB_CHAT:
        availability = "hosted"
        features = {feature: Capability(support=CapabilitySupport.UNSUPPORTED,
            evidence="The hosted chat exchanges text.", checked_on="2026-12-01") for feature in FEATURES}
        for feature in ("onboarding", "send_text", "receive_text"):
            features[feature] = Capability(support=CapabilitySupport.SUPPORTED,
                evidence="A published hosted chat links a visitor session to an Inbox conversation.",
                checked_on="2026-12-01")
    elif connector == ConnectorType.MAX_BOT_API:
        availability = "prototype"
        features["onboarding"] = Capability(
            support=CapabilitySupport.PARTIAL,
            evidence="Identity GET /me prototype with TLS and mock transport tests; no live credentials tested. https://dev.max.ru/docs-api/methods/GET/me",
        )
    elif connector == ConnectorType.TELEGRAM_BOT_API and telegram_test:
        availability = "simulator_only"
        features = {feature: Capability(support=CapabilitySupport.UNSUPPORTED,
            evidence="The sandbox exchanges synthetic text in private chats.", checked_on="2026-12-02") for feature in FEATURES}
        for feature in ("onboarding", "send_text", "receive_text"):
            features[feature] = Capability(support=CapabilitySupport.SUPPORTED,
                evidence="A synthetic Telegram account uses Bot API text envelopes and the durable Inbox queue.",
                checked_on="2026-12-02")
    elif connector == ConnectorType.EMAIL and email_test:
        availability = "simulator_only"
        features = {feature: Capability(support=CapabilitySupport.UNSUPPORTED,
            evidence="The Email sandbox exchanges single-part plain text.", checked_on="2026-12-03") for feature in FEATURES}
        for feature in ("onboarding", "send_text", "receive_text"):
            features[feature] = Capability(support=CapabilitySupport.SUPPORTED,
                evidence="A synthetic mailbox threads RFC 5322 messages and sends replies through the durable Inbox queue.",
                checked_on="2026-12-03")
    elif connector == ConnectorType.MAX_OPEN_CLIENT:
        features["onboarding"] = Capability(
            support=CapabilitySupport.UNSUPPORTED,
            evidence="Published Open Client terms prohibit server-side/SaaS proxy use. Separate written eligibility required. https://legal.max.ru/openclient-docs",
        )
    elif connector == ConnectorType.WHATSAPP_CLOUD:
        availability = "requires_access"
    return ConnectorCapabilities(
        connector_type=connector,
        availability=availability,
        synthetic=connector in (ConnectorType.SIMULATOR, ConnectorType.TELEGRAM_BOT_API, ConnectorType.EMAIL),
        features=features,
    )
