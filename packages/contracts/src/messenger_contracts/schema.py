"""Export committed v1 schemas: python -m messenger_contracts.schema."""

import json
from pathlib import Path

from .models import ConnectorCapabilities, MessageEvent, SendTextCommand, MessageEventV2, SendTextCommandV2


def export_schemas() -> None:
    target = Path(__file__).resolve().parents[2] / "schemas" / "v1"
    target.mkdir(parents=True, exist_ok=True)
    for name, model in (
        ("send-text-command", SendTextCommand),
        ("message-event", MessageEvent),
        ("connector-capabilities", ConnectorCapabilities),
    ):
        (target / f"{name}.schema.json").write_text(
            json.dumps(model.model_json_schema(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    target_v2 = target.parent / "v2"
    target_v2.mkdir(parents=True, exist_ok=True)
    for name, model in (("send-text-command", SendTextCommandV2), ("message-event", MessageEventV2)):
        (target_v2 / f"{name}.schema.json").write_text(
            json.dumps(model.model_json_schema(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    export_schemas()
