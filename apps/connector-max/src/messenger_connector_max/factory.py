from messenger_contracts import ConnectorType

from .bot_api import MaxBotIdentityClient


class ConnectorUnavailable(ValueError):
    pass


def identity_client_for(connector_type: ConnectorType | str) -> MaxBotIdentityClient:
    connector_type = ConnectorType(connector_type)
    if connector_type == ConnectorType.MAX_BOT_API:
        return MaxBotIdentityClient()
    if connector_type == ConnectorType.MAX_OPEN_CLIENT:
        raise ConnectorUnavailable("requires_provider_access_and_saas_eligibility")
    raise ConnectorUnavailable("capability_not_supported")
