"""Explicit optional profile: each PNG decode occurs in a real owned process."""
import hashlib
import sys

import pytest

from messenger_platform_jobs.media_inspection import MediaInspector
from inspection_cases import fixtures


@pytest.mark.parametrize("name,data,media_type,expected", fixtures(), ids=[row[0] for row in fixtures()])
async def test_structural_native_cases(name, data, media_type, expected):
    if not data or len(data) > 2 * 1024 * 1024 or media_type not in {"image/png", "text/plain"}:
        with pytest.raises(ValueError):
            await MediaInspector().inspect(data, media_type)
        return
    result = await MediaInspector().inspect(data, media_type)
    assert sys.platform == "win32", "Native media profile requires a validated OS adapter; Linux is unverified"
    assert result.code == (expected or "structural_ok"), name
    assert result.outcome == ("rejected" if expected else "structural_ok"), name
    assert result.sha256 == hashlib.sha256(data).hexdigest()
    assert result.byte_length == len(data)
    assert result.antivirus == "not_run" and result.production_ready is False
    if expected is None and media_type == "image/png":
        detail = dict(result.detail)
        assert detail["pillow_verify"] is True and detail["pillow_reopen_load"] is True
        assert detail["pillow_version"] == "12.3.0"
