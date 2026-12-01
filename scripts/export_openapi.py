"""Export the public schema without starting a server or connecting to providers."""
import json
from pathlib import Path

from messenger_platform_api.main import app

destination = Path(__file__).resolve().parents[1] / 'docs' / 'openapi.json'
destination.write_text(json.dumps(app.openapi(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print('Public OpenAPI written to docs/openapi.json')
