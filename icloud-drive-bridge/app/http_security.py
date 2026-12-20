"""Bounded HTTP input, global rate buckets and response hardening (no proxy trust)."""
import time
from urllib.parse import urlparse, parse_qs
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.requests import Request
from mcp.server.auth.middleware.client_auth import ClientAuthenticator, AuthenticationError
from .oauth_provider import digest


class HTTPGuard:
    def __init__(self,app,public_url=None,provider=None,admin=False):
        self.app,self.provider,self.admin=app,provider,admin
        self.host=urlparse(public_url).netloc if public_url else None
        self.origin=public_url.rstrip('/') if public_url else None
        self.buckets={}

    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        headers=Headers(scope=scope)
        path=scope.get('path','')
        if self.host and headers.get('host') not in (self.host,'127.0.0.1:8080','localhost:8080'):
            return await PlainTextResponse('Invalid Host',400)(scope,receive,send)
        if self.origin and path=='/login' and headers.get('origin') and headers['origin']!=self.origin:
            return await PlainTextResponse('Invalid Origin',403)(scope,receive,send)
        form_action="'self'"
        if self.provider and path=='/login':
            lid=parse_qs(scope.get('query_string',b'').decode('ascii',errors='ignore')).get('lid',[''])[0]
            entry=self.provider._login(lid)
            if entry and entry[1]['approved']:
                callback=urlparse(entry[0]['redirect_uri'])
                form_action+=' '+callback.scheme+'://'+callback.netloc
        max_body=8192 if path in ('/register','/login','/authorize','/token','/revoke','/action') or self.admin else 1024*1024
        raw=b''
        if scope['method'] in ('POST','PUT','PATCH'):
            while True:
                message=await receive()
                if message['type']=='http.disconnect':return
                raw+=message.get('body',b'')
                if len(raw)>max_body:
                    return await PlainTextResponse('Body too large',413)(scope,receive,send)
                if not message.get('more_body',False):break
        consumed=False
        async def replay():
            nonlocal consumed
            if not consumed:
                consumed=True
                return {'type':'http.request','body':raw,'more_body':False}
            return await receive()
        # Anonymous traffic must not consume authenticated-client quotas.
        bucket,limit='anonymous',600
        if self.admin:
            bucket='admin'
        elif path=='/register':
            bucket,limit='register',5
        elif path=='/mcp':
            auth=headers.get('authorization','')
            token=await self.provider.load_access_token(auth[7:]) if self.provider and auth.startswith('Bearer ') else None
            if token:bucket='mcp:'+token.client_id
        elif path in ('/token','/revoke') and self.provider:
            try:
                client=await ClientAuthenticator(self.provider).authenticate_request(Request(scope,replay))
                with self.provider.store.lock:
                    approved=self.provider._approved(self.provider.store.db,client.client_id)
                if approved:bucket='oauth:'+client.client_id
            except (AuthenticationError,ValueError):pass
            consumed=False
        elif path in ('/authorize','/login'):
            bucket,limit='consent',60
        now=time.monotonic()
        self.buckets={key:value for key,value in self.buckets.items() if now-value[0]<60}
        start,count=self.buckets.get(bucket,(now,0))
        self.buckets[bucket]=(start,count+1)
        if count>=limit:
            return await PlainTextResponse('Rate limit exceeded',429,headers={'Retry-After':'60'})(scope,receive,send)
        async def secured(message):
            if message['type']=='http.response.start':
                response_headers=list(message.get('headers',[]))
                policy="default-src 'none'; style-src 'unsafe-inline'; form-action "+form_action+"; base-uri 'none'; frame-ancestors "+("'self'" if self.admin else "'none'")
                response_headers.extend([(b'content-security-policy',policy.encode()),(b'x-content-type-options',b'nosniff'),(b'referrer-policy',b'strict-origin' if path=='/login' else b'no-referrer'),(b'cache-control',b'no-store')])
                if not self.admin:response_headers.append((b'x-frame-options',b'DENY'))
                message={**message,'headers':response_headers}
                auth=headers.get('authorization','')
                if self.provider and path=='/mcp' and 200<=message['status']<300 and auth.startswith('Bearer '):
                    self.provider.record_used(auth[7:])
            await send(message)
        await self.app(scope,replay,secured)
