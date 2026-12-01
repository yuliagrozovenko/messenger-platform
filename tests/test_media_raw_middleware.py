"""Actual ASGI boundary: exact raw route authenticates before the first receive."""
import asyncio
import hashlib
from uuid import UUID, uuid4

import pytest

from messenger_common.http import BodyLimitMiddleware
from messenger_platform_api import media_upload_body as intake
from messenger_platform_api.media_uploads import is_raw_media_upload


UPLOAD = "63b02c45-57db-45c7-9ac8-3c9335a54a9f"
PATH = "/v1/media/uploads/"+UPLOAD+"/content"


def scope(**changes):
    return {"type":"http","method":"PUT","path":PATH,"raw_path":PATH.encode(),
        "query_string":b"","root_path":"","headers":[],**changes}


@pytest.mark.asyncio
async def test_exact_raw_denial_never_receives_or_allocates_body():
    sent=[]
    async def receive():
        raise AssertionError("unauthorized_raw_request_received_body")
    async def send(message):
        sent.append(message)
    async def app(request,original_receive,send):
        assert original_receive is receive
        await send({"type":"http.response.start","status":401,"headers":[]})
        await send({"type":"http.response.body","body":b"denied"})
    await BodyLimitMiddleware(app,unbuffered_request=is_raw_media_upload)(scope(),receive,send)
    assert sent[0]["status"]==401


@pytest.mark.asyncio
@pytest.mark.parametrize("changes",[
    {"method":"POST"},{"method":"GET"},{"method":"DELETE"},
    {"path":PATH+"/","raw_path":(PATH+"/").encode()},
    {"path":PATH.upper(),"raw_path":PATH.upper().encode()},
    {"raw_path":PATH.encode().replace(b"uploads",b"%75ploads")},
    {"raw_path":PATH.encode()+b"/"},{"raw_path":None},
    {"query_string":b"x=1"},{"root_path":"/proxy"},
    {"path":"/v1/messages","raw_path":b"/v1/messages"},
    {"path":PATH.replace(UPLOAD,"bad-id"),"raw_path":PATH.replace(UPLOAD,"bad-id").encode()},
])
async def test_raw_aliases_keep_default_json_limit(changes):
    sent=[]
    called=False
    async def receive():
        return {"type":"http.request","body":b"x"*65537,"more_body":False}
    async def send(message):
        sent.append(message)
    async def app(*args):
        nonlocal called
        called=True
    await BodyLimitMiddleware(app,unbuffered_request=is_raw_media_upload)(scope(**changes),receive,send)
    assert not called and sent[0]["status"]==413
    assert (b"cache-control",b"no-store") in sent[0]["headers"]


@pytest.mark.asyncio
@pytest.mark.parametrize("predicate",[None,lambda request:"true",lambda request:1,lambda request:[]])
async def test_no_default_or_truthy_predicate_body_limit_escape(predicate):
    sent=[]
    async def receive():
        return {"type":"http.request","body":b"x"*65537,"more_body":False}
    async def send(message):
        sent.append(message)
    async def app(*args):
        raise AssertionError("large_default_request_reached_app")
    await BodyLimitMiddleware(app,unbuffered_request=predicate)(scope(),receive,send)
    assert sent[0]["status"]==413


@pytest.mark.asyncio
async def test_raw_selected_handler_receives_original_stream_and_enforces_intake():
    payload=b"x"*65537
    frames=[{"type":"http.request","body":payload[:32768],"more_body":True},
        {"type":"http.request","body":payload[32768:],"more_body":False}]
    calls=0
    sent=[]
    async def receive():
        nonlocal calls
        calls+=1
        return frames.pop(0)
    async def send(message):
        sent.append(message)
    async def app(request,original_receive,send):
        assert original_receive is receive and calls==0
        principal=intake.UploadPrincipal(uuid4(),uuid4(),uuid4())
        admission=intake.ProcessUploadAdmission()
        with admission.admit(principal,len(payload),deadline=asyncio.get_running_loop().time()+15) as permit:
            result=await intake.read_body(original_receive,request["headers"],permit,
                expected_sha256=hashlib.sha256(payload).hexdigest())
            assert result.data==payload
        await send({"type":"http.response.start","status":201,"headers":[]})
        await send({"type":"http.response.body","body":b"ok"})
    headers=[(b"content-length",str(len(payload)).encode()),(b"content-type",b"application/octet-stream")]
    await BodyLimitMiddleware(app,unbuffered_request=is_raw_media_upload)(scope(headers=headers),receive,send)
    assert calls==2 and sent[0]["status"]==201


@pytest.mark.asyncio
async def test_other_small_json_request_still_coalesces_before_application():
    frames=[{"type":"http.request","body":b"{","more_body":True},
        {"type":"http.request","body":b"}","more_body":False}]
    async def receive():
        return frames.pop(0)
    async def send(message):
        pass
    async def app(request,buffered_receive,send):
        assert frames==[] and buffered_receive is not receive
        assert await buffered_receive()=={"type":"http.request","body":b"{}","more_body":False}
    await BodyLimitMiddleware(app,unbuffered_request=is_raw_media_upload)(scope(method="POST"),receive,send)


@pytest.mark.parametrize("predicate",[False,True,"raw",1,UUID(int=0)])
def test_invalid_raw_predicate_is_rejected_at_construction(predicate):
    with pytest.raises(ValueError,match="^invalid_unbuffered_request_predicate$"):
        BodyLimitMiddleware(object(),unbuffered_request=predicate)
