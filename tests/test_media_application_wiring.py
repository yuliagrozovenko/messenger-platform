"""Local opt-in wiring and complete ASGI denial; no database/login simulation proof."""
import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import replace
import importlib.util
import json
from pathlib import Path

import pytest

from messenger_common.http import BodyLimitMiddleware
from messenger_platform_api.config import Settings
from messenger_platform_api import main,media_storage_runtime
from messenger_platform_api.media_uploads import MediaUploadService,is_raw_media_upload


KEY_TEXT=base64.urlsafe_b64encode(b"s"*32).decode()
KEY_RING=json.dumps({"active_key_id":"synthetic1","keys":{"synthetic1":KEY_TEXT}})
BASE=Settings(database_url="postgresql+asyncpg://synthetic@127.0.0.1:55432/synthetic",
    environment="test",identity_database_url="postgresql+asyncpg://synthetic_identity@127.0.0.1:55432/synthetic",
    media_uploads_enabled=True,media_key_ring_json=KEY_RING)
UPLOAD="63b02c45-57db-45c7-9ac8-3c9335a54a9f"
PATH="/v1/media/uploads/"+UPLOAD+"/content"


class FakeEngine:
    def __init__(self):
        self.connections=self.disposed=0
    @asynccontextmanager
    async def connect(self):
        self.connections+=1
        yield object()
    async def dispose(self):
        self.disposed+=1


def make_app(settings=BASE):
    return main.create_app(settings,engine=FakeEngine(),identity_engine=FakeEngine())


def test_media_settings_are_default_off_and_private():
    settings=Settings(database_url="synthetic",media_key_ring_json=KEY_RING)
    assert settings.media_uploads_enabled is False
    assert KEY_TEXT not in repr(settings) and KEY_RING not in repr(settings)


@pytest.mark.parametrize("enabled",[None,"0","false","true","1"])
def test_from_env_loads_media_secret_only_for_explicit_enabled_flag(monkeypatch,enabled):
    seen=[]
    values={"MEDIA_UPLOADS_ENABLED":enabled,"MEDIA_KEY_RING_JSON":KEY_RING}
    def getenv(name,default=None):
        seen.append(name)
        return values.get(name,default)
    monkeypatch.setattr("os.getenv",getenv)
    settings=Settings.from_env()
    assert settings.media_uploads_enabled is (enabled=="1")
    assert settings.media_key_ring_json==(KEY_RING if enabled=="1" else "")
    assert ("MEDIA_KEY_RING_JSON" in seen) is (enabled=="1")


def test_disabled_application_ignores_invalid_media_configuration_and_keeps_old_collector():
    app=make_app(replace(BASE,media_uploads_enabled=False,media_key_ring_json="invalid private configuration"))
    assert app.state.media_upload_service is None
    assert not any("/media" in path for path in app.openapi()["paths"])
    limits=[item for item in app.user_middleware if item.cls is BodyLimitMiddleware]
    assert len(limits)==1 and limits[0].kwargs=={"max_bytes":65536}


@pytest.mark.parametrize("environment",["production","staging","", "unknown"])
def test_media_enable_refuses_unqualified_environment_before_engine_creation(monkeypatch,environment):
    def forbidden(*args,**kwargs):
        raise AssertionError("engine_created_for_invalid_media_configuration")
    monkeypatch.setattr(main,"make_engine",forbidden)
    with pytest.raises(ValueError,match="^media_uploads_unqualified_environment$"):
        main.create_app(replace(BASE,environment=environment))


def test_media_enable_requires_identity_and_valid_dedicated_key_before_engine_creation(monkeypatch):
    def forbidden(*args,**kwargs):
        raise AssertionError("engine_created_for_invalid_media_configuration")
    monkeypatch.setattr(main,"make_engine",forbidden)
    with pytest.raises(ValueError,match="^media_uploads_identity_required$"):
        main.create_app(replace(BASE,identity_database_url=""))
    with pytest.raises(ValueError,match="^media_upload_configuration_invalid$"):
        main.create_app(replace(BASE,media_key_ring_json="malformed"))


def test_opt_in_routes_raw_callback_and_generated_request_contracts():
    app=make_app()
    assert type(app.state.media_upload_service) is MediaUploadService
    limits=[item for item in app.user_middleware if item.cls is BodyLimitMiddleware]
    assert len(limits)==1 and limits[0].kwargs=={"max_bytes":65536,"unbuffered_request":is_raw_media_upload}
    paths=app.openapi()["paths"]
    reserve=paths["/v1/media/uploads"]["post"]
    content=paths["/v1/media/uploads/{upload_id}/content"]["put"]
    delete=paths["/v1/media/{upload_id}"]["delete"]
    assert "201" in reserve["responses"] and "202" in content["responses"]
    assert reserve["requestBody"]["content"]["application/json"]["schema"]["additionalProperties"] is False
    assert delete["requestBody"]["content"]["application/json"]["schema"]["required"]==["expected_version"]
    assert content["requestBody"]["content"]["application/octet-stream"]["schema"]=={"type":"string","format":"binary"}
    assert not any("download" in path or "scan" in path for path in paths if "/media" in path)
    assert KEY_TEXT not in json.dumps(app.openapi())


@pytest.mark.asyncio
async def test_full_application_invalid_ticket_rejects_before_first_receive_or_sql():
    app=make_app()
    sent=[]
    async def receive():
        raise AssertionError("raw_body_received_before_ticket_gate")
    async def send(message):
        sent.append(message)
    scope={"type":"http","asgi":{"version":"3.0","spec_version":"2.3"},"http_version":"1.1",
        "scheme":"http","method":"PUT","path":PATH,"raw_path":PATH.encode(),"root_path":"","query_string":b"",
        "headers":[(b"content-type",b"application/octet-stream"),(b"content-length",b"2097152")],
        "server":("127.0.0.1",1),"client":("127.0.0.1",2)}
    await app(scope,receive,send)
    assert sent[0]["status"]==422
    assert (b"cache-control",b"no-store") in sent[0]["headers"]
    assert (b"x-content-type-options",b"nosniff") in sent[0]["headers"]
    assert app.state.engine.connections==app.state.identity_engine.connections==0
    payload=json.loads(b"".join(item.get("body",b"") for item in sent if item["type"]=="http.response.body"))
    assert payload["error"]["code"]=="media_upload_ticket_invalid"


@pytest.mark.asyncio
@pytest.mark.parametrize("changes",[{"method":"POST"},{"query_string":b"x=1"},{"raw_path":PATH.encode()+b"/"}])
async def test_full_application_raw_alias_keeps_default_precollector(changes):
    app=make_app()
    sent=[]
    async def receive():
        return {"type":"http.request","body":b"x"*65537,"more_body":False}
    async def send(message):
        sent.append(message)
    scope={"type":"http","asgi":{"version":"3.0","spec_version":"2.3"},"http_version":"1.1",
        "scheme":"http","method":"PUT","path":PATH,"raw_path":PATH.encode(),"root_path":"","query_string":b"",
        "headers":[],"server":("127.0.0.1",1),"client":("127.0.0.1",2),**changes}
    await app(scope,receive,send)
    assert sent[0]["status"]==413 and app.state.engine.connections==0


@pytest.mark.asyncio
@pytest.mark.parametrize("drained",[True,False])
async def test_startup_checks_media_and_shutdown_observes_cleanup_before_dispose(monkeypatch,drained):
    app=make_app()
    events=[]
    async def runtime(connection):
        events.append("runtime")
    async def media(connection):
        events.append("media")
    async def identity(connection):
        events.append("identity")
    async def drain():
        assert app.state.engine.disposed==0
        events.append("drain")
        return drained
    monkeypatch.setattr(main,"assert_runtime_role",runtime)
    monkeypatch.setattr(main,"assert_identity_role",identity)
    monkeypatch.setattr(media_storage_runtime,"assert_media_storage_runtime_role",media)
    monkeypatch.setattr(app.state.media_upload_service,"drain_cleanup",drain)
    if drained:
        async with app.router.lifespan_context(app):
            events.append("yield")
    else:
        with pytest.raises(RuntimeError,match="^media_upload_shutdown_incomplete$"):
            async with app.router.lifespan_context(app):
                events.append("yield")
    assert events==["runtime","media","identity","yield","drain"]
    assert app.state.media_cleanup_healthy is drained
    assert app.state.engine.disposed==app.state.identity_engine.disposed==1


@pytest.mark.asyncio
async def test_failed_media_startup_never_serves_and_disposes_injected_engines(monkeypatch):
    app=make_app()
    async def runtime(connection):
        pass
    async def media(connection):
        raise RuntimeError("media_storage_runtime_unsafe")
    monkeypatch.setattr(main,"assert_runtime_role",runtime)
    monkeypatch.setattr(media_storage_runtime,"assert_media_storage_runtime_role",media)
    with pytest.raises(RuntimeError,match="^media_storage_runtime_unsafe$"):
        async with app.router.lifespan_context(app):
            raise AssertionError("unsafe_application_started")
    assert app.state.engine.disposed==app.state.identity_engine.disposed==1
    assert app.state.identity_engine.connections==0


@pytest.mark.asyncio
async def test_media_startup_has_finite_budget_and_private_timeout(monkeypatch):
    app=make_app()
    original=asyncio.timeout
    async def runtime(connection):
        pass
    async def media(connection):
        await asyncio.sleep(5)
    def short_timeout(delay):
        assert delay==10
        return original(0.01)
    monkeypatch.setattr(main,"assert_runtime_role",runtime)
    monkeypatch.setattr(media_storage_runtime,"assert_media_storage_runtime_role",media)
    monkeypatch.setattr(main.asyncio,"timeout",short_timeout)
    with pytest.raises(RuntimeError,match="^media_storage_runtime_unsafe$"):
        async with app.router.lifespan_context(app):
            raise AssertionError("timed_out_application_started")
    assert app.state.engine.disposed==app.state.identity_engine.disposed==1


@pytest.mark.parametrize("role",["api","jobs","console","identitymail","invitationmail"])
def test_local_media_key_and_flag_reach_only_api_child(role):
    path=Path(__file__).resolve().parents[1]/"scripts/local.py"
    spec=importlib.util.spec_from_file_location("media_local_wiring",path)
    launcher=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(launcher)
    environment={"PATH":"synthetic-path","MEDIA_KEY_RING_JSON":KEY_RING,"MEDIA_UPLOADS_ENABLED":"1",
        "Media_Key_Ring_Json":KEY_RING,"Media_Uploads_Enabled":"1"}
    child=launcher.local_child_environment(environment,role)
    values={name.upper():value for name,value in child.items()}
    assert ("MEDIA_KEY_RING_JSON" in values) is (role=="api")
    assert ("MEDIA_UPLOADS_ENABLED" in values) is (role=="api")
