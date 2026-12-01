import json


class BodyLimitMiddleware:
    """Bound JSON bodies; an application-owned predicate may select raw intake.

    The selected handler owns authentication before receive and its own bounded
    framing/intake. Request headers never configure this exception.
    """
    def __init__(self,app,max_bytes=65536,*,unbuffered_request=None):
        if unbuffered_request is not None and not callable(unbuffered_request):
            raise ValueError("invalid_unbuffered_request_predicate")
        self.app,self.max_bytes=app,max_bytes
        self.unbuffered_request=unbuffered_request

    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":
            return await self.app(scope,receive,send)
        if self.unbuffered_request is not None and self.unbuffered_request(scope) is True:
            return await self.app(scope,receive,send)
        chunks=[]
        size=0
        while True:
            part=await receive()
            if part["type"]=="http.disconnect":
                return
            data=part.get("body",b"")
            size+=len(data)
            if size>self.max_bytes:
                body=json.dumps({"error":{"code":"request_too_large",
                    "request_id":scope.get("state",{}).get("request_id","")}}).encode()
                await send({"type":"http.response.start","status":413,
                    "headers":[(b"content-type",b"application/json"),(b"cache-control",b"no-store")]})
                await send({"type":"http.response.body","body":body})
                return
            chunks.append(data)
            if not part.get("more_body",False):
                break
        delivered=False
        async def bounded_receive():
            nonlocal delivered
            if not delivered:
                delivered=True
                return {"type":"http.request","body":b"".join(chunks),"more_body":False}
            return await receive()
        return await self.app(scope,bounded_receive,send)
