from fastapi import FastAPI, HTTPException

from messenger_contracts import ConnectorCapabilities, ConnectorType
from messenger_contracts.capabilities import capabilities_for

app = FastAPI(title="MAX connector prototype", version="0.1.0")


@app.get("/health/live")
def health_live() -> dict[str, str]:
    return {"status": "ok", "component": "connector-max", "mode": "prototype"}


@app.get("/health/ready")
def health_ready() -> dict[str, str]:
    return {"status": "ok", "messaging": "disabled", "qr": "disabled"}


@app.get("/v1/capabilities/{connector_type}", response_model=ConnectorCapabilities)
def capabilities(connector_type: ConnectorType) -> ConnectorCapabilities:
    if connector_type not in {ConnectorType.MAX_BOT_API, ConnectorType.MAX_WEB, ConnectorType.MAX_OPEN_CLIENT}:
        raise HTTPException(status_code=404, detail="connector_not_found")
    return capabilities_for(connector_type)
