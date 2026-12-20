"""Owner-approved OAuth authorization with opaque token hashes and durable revocation."""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import secrets
import time
from pathlib import Path
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken, AuthorizationCode, OAuthAuthorizationServerProvider, RefreshToken,
    RegistrationError, TokenError, construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from .auth_store import AuthStore

SCOPES = ['icloud-drive']
SUBJECT = 'owner'
MAX_CLIENTS = 50
MAX_PENDING_CLIENTS = 10
MAX_TOKENS = 2000
MAX_PENDING = 100


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def canonical_resource(public_url: str) -> str:
    return public_url.rstrip('/') + '/mcp'


class BridgeAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, state_path: Path, setup_password: str, public_url: str,
                 access_token_ttl: int = 30*24*3600, refresh_token_ttl: int = 90*24*3600,
                 login_page_ttl: int = 600):
        self.store = AuthStore(state_path)
        self._setup_password = setup_password
        self._public_url = public_url.rstrip('/')
        self.resource = canonical_resource(public_url)
        self._access_ttl, self._refresh_ttl, self._login_ttl = access_token_ttl, refresh_token_ttl, login_page_ttl

    def close(self):
        self.store.close()

    def _cleanup(self, db):
        now = time.time()
        db.execute('DELETE FROM pending WHERE expires < ?', (now,))
        db.execute('DELETE FROM clients WHERE approved=0 AND expires < ?', (now,))
        db.execute('DELETE FROM tokens WHERE expires < ?', (now,))
        db.execute('DELETE FROM grants WHERE created < ? AND id NOT IN (SELECT grant_id FROM tokens)', (now-90*86400,))

    async def get_client(self, client_id):
        with self.store.lock:
            row = self.store.db.execute('SELECT data FROM clients WHERE id=? AND (approved=1 OR expires>?)', (client_id,time.time())).fetchone()
        return OAuthClientInformationFull.model_validate_json(row['data']) if row else None

    async def register_client(self, client_info):
        raw = client_info.model_dump_json()
        if len(raw.encode()) > 8192 or len(client_info.redirect_uris or []) > 5:
            raise RegistrationError('invalid_client_metadata', 'Client metadata is too large')
        for uri in client_info.redirect_uris or []:
            url = urlparse(str(uri))
            if (len(str(uri)) > 1024 or url.username or url.password or url.fragment or not url.hostname
                or not (url.scheme=='https' or (url.scheme=='http' and url.hostname in ('localhost','127.0.0.1','::1')))):
                raise RegistrationError('invalid_redirect_uri', 'Use HTTPS or a loopback callback')
        with self.store.transaction() as db:
            self._cleanup(db)
            if db.execute('SELECT count(*) FROM clients').fetchone()[0] >= MAX_CLIENTS or db.execute('SELECT count(*) FROM clients WHERE approved=0').fetchone()[0] >= MAX_PENDING_CLIENTS:
                raise RegistrationError('invalid_client_metadata', 'Client quota reached; ask the HA administrator')
            db.execute('INSERT INTO clients(id,data,created,expires) VALUES (?,?,?,?)', (client_info.client_id,raw,time.time(),time.time()+900))

    def approve_client(self, client_id):
        with self.store.transaction() as db:
            self._cleanup(db)
            if db.execute('UPDATE clients SET approved=1,expires=0 WHERE id=?',(client_id,)).rowcount != 1:
                raise ValueError('Unknown or expired client')

    def delete_client(self, client_id):
        with self.store.transaction() as db:
            db.execute('DELETE FROM clients WHERE id=?',(client_id,))
            # In-flight authorizations also re-check the client before issuing a code.

    def _approved(self, db, client_id):
        return bool(db.execute('SELECT 1 FROM clients WHERE id=? AND approved=1',(client_id,)).fetchone())

    async def authorize(self, client, params):
        if params.resource and params.resource != self.resource:
            from mcp.server.auth.provider import AuthorizeError
            raise AuthorizeError('invalid_target', 'Unexpected resource')
        lid = secrets.token_urlsafe(24)
        data = dict(client_id=client.client_id,redirect_uri=str(params.redirect_uri),state=params.state,
                    scopes=list(params.scopes or SCOPES),code_challenge=params.code_challenge,
                    redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,resource=self.resource,
                    csrf=secrets.token_urlsafe(24))
        with self.store.transaction() as db:
            self._cleanup(db)
            if db.execute('SELECT count(*) FROM pending').fetchone()[0] >= MAX_PENDING:
                raise ValueError('Too many pending authorizations')
            db.execute('INSERT INTO pending VALUES (?,?,?,?)',(digest(lid),'login',json.dumps(data),time.time()+self._login_ttl))
        return f'{self._public_url}/login?lid={lid}'

    def _login(self, lid):
        with self.store.lock:
            row=self.store.db.execute('SELECT data FROM pending WHERE digest=? AND kind=? AND expires>?',(digest(lid),'login',time.time())).fetchone()
            if not row:
                return None
            data=json.loads(row['data'])
            client=self.store.db.execute('SELECT data,approved FROM clients WHERE id=? AND (approved=1 OR expires>?)',(data['client_id'],time.time())).fetchone()
            return (data,client) if client else None

    def render_login_page(self, lid, error=None):
        entry=self._login(lid)
        if not entry:
            return None
        data,row=entry
        client=json.loads(row['data'])
        esc=lambda s:html.escape(str(s),quote=True)
        name=esc(client.get('client_name') or 'Unnamed application')
        callback=esc(data['redirect_uri'])
        message='<p>Ожидает одобрения администратора в панели Home Assistant. После одобрения обновите страницу.</p>'
        form=''
        if row['approved']:
            message='<p>Клиент одобрен администратором HA. Проверьте адрес возврата перед выдачей доступа.</p>'
            form=f'<form method="post"><input type="hidden" name="csrf" value="{esc(data["csrf"])}"><label>Пароль настройки <input type="password" name="password" required autocomplete="current-password"></label><button>Разрешить доступ</button></form>'
        err=f'<p role="alert">{esc(error)}</p>' if error else ''
        return f'''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>iCloud Drive — доступ</title><body><main><h1>Доступ к iCloud Drive</h1><p>Приложение: <strong>{name}</strong></p><p>Адрес возврата: <code>{callback}</code></p><p>Права: чтение, создание, изменение и перемещение в корзину файлов по всему Drive.</p>{message}{err}{form}</main></body></html>'''

    def approve_login(self, lid, password, csrf=None):
        entry=self._login(lid)
        if not entry:
            return None
        data,row=entry
        if not row['approved']:
            raise ValueError('Approve this client in Home Assistant first')
        if not csrf or not hmac.compare_digest(str(csrf).encode(),data['csrf'].encode()):
            raise ValueError('Invalid form; reload the page')
        if not self._setup_password or not hmac.compare_digest(password.encode(),self._setup_password.encode()):
            raise ValueError('Wrong password')
        code=AuthorizationCode(code=secrets.token_urlsafe(32),scopes=data['scopes'],expires_at=time.time()+600,
            client_id=data['client_id'],code_challenge=data['code_challenge'],redirect_uri=data['redirect_uri'],
            redirect_uri_provided_explicitly=data['redirect_uri_provided_explicitly'],resource=self.resource,subject=SUBJECT)
        with self.store.transaction() as db:
            if not self._approved(db,code.client_id):
                raise ValueError('Client approval was removed')
            if db.execute('DELETE FROM pending WHERE digest=? AND expires>?',(digest(lid),time.time())).rowcount!=1:
                return None
            db.execute('INSERT INTO pending VALUES (?,?,?,?)',(digest(code.code),'code',code.model_dump_json(exclude={'code'}),code.expires_at))
        return construct_redirect_uri(data['redirect_uri'],code=code.code,state=data['state'])

    async def load_authorization_code(self, client, authorization_code):
        with self.store.lock:
            row=self.store.db.execute('SELECT data FROM pending WHERE digest=? AND kind=? AND expires>?',(digest(authorization_code),'code',time.time())).fetchone()
        return AuthorizationCode(code=authorization_code,**json.loads(row['data'])) if row else None

    async def exchange_authorization_code(self, client, authorization_code):
        with self.store.transaction() as db:
            if db.execute('DELETE FROM pending WHERE digest=? AND kind=? AND expires>?',(digest(authorization_code.code),'code',time.time())).rowcount!=1:
                raise TokenError('invalid_grant','Code expired or consumed')
            access,refresh=self._mint(db,client.client_id,authorization_code.scopes)
        return self._response(access,refresh)

    def _mint(self, db, client_id, scopes, grant_id=None):
        if not self._approved(db,client_id):
            raise ValueError('Client has not been approved in HA')
        self._cleanup(db)
        if db.execute('SELECT count(*) FROM tokens').fetchone()[0]+2>MAX_TOKENS:
            raise TokenError('invalid_grant','Token quota reached; revoke unused grants')
        now=time.time()
        if grant_id is None:
            grant_id=secrets.token_urlsafe(18)
            db.execute('INSERT INTO grants(id,client,created) VALUES (?,?,?)',(grant_id,client_id,now))
        access=AccessToken(token=secrets.token_urlsafe(48),client_id=client_id,scopes=list(scopes),expires_at=int(now+self._access_ttl),resource=self.resource,subject=SUBJECT,claims={})
        refresh=RefreshToken(token=secrets.token_urlsafe(48),client_id=client_id,scopes=list(scopes),expires_at=int(now+self._refresh_ttl),resource=self.resource,subject=SUBJECT)
        for kind,token in [('access',access),('refresh',refresh)]:
            db.execute('INSERT INTO tokens(digest,kind,client,grant_id,data,created,expires) VALUES (?,?,?,?,?,?,?)',
                (digest(token.token),kind,client_id,grant_id,token.model_dump_json(exclude={'token'}),now,token.expires_at))
        return access,refresh

    def _mint_token_pair(self, client_id, scopes, resource):
        with self.store.transaction() as db:
            return self._mint(db,client_id,scopes)

    def _response(self, access, refresh):
        return OAuthToken(access_token=access.token,refresh_token=refresh.token,token_type='Bearer',expires_in=self._access_ttl,scope=' '.join(access.scopes))

    def _token_row(self, token, kind):
        with self.store.lock:
            row=self.store.db.execute('SELECT t.data,t.grant_id FROM tokens t JOIN grants g ON g.id=t.grant_id JOIN clients c ON c.id=t.client WHERE t.digest=? AND t.kind=? AND t.expires>? AND g.revoked IS NULL AND c.approved=1', (digest(token),kind,time.time())).fetchone()
        return row

    def access_grant(self, token):
        row = self._token_row(token, 'access')
        return row['grant_id'] if row else None

    def _token(self, token, kind):
        row = self._token_row(token, kind)
        return json.loads(row['data']) if row else None

    async def load_access_token(self, token):
        data=self._token(token,'access')
        return AccessToken(token=token,**data) if data else None

    async def load_refresh_token(self, client, refresh_token):
        data=self._token(refresh_token,'refresh')
        return RefreshToken(token=refresh_token,**data) if data and data['client_id']==client.client_id else None

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        with self.store.transaction() as db:
            row=db.execute('SELECT t.grant_id FROM tokens t JOIN grants g ON t.grant_id=g.id WHERE t.digest=? AND t.kind=? AND t.client=? AND t.expires>? AND g.revoked IS NULL',(digest(refresh_token.token),'refresh',client.client_id,time.time())).fetchone()
            if not row or not set(scopes).issubset(refresh_token.scopes):
                raise TokenError('invalid_grant','Refresh token unavailable')
            db.execute('DELETE FROM tokens WHERE digest=?',(digest(refresh_token.token),))
            access,refresh=self._mint(db,client.client_id,scopes,row['grant_id'])
        return self._response(access,refresh)

    async def revoke_token(self, token):
        value=token if isinstance(token,str) else token.token
        with self.store.transaction() as db:
            row=db.execute('SELECT grant_id FROM tokens WHERE digest=?',(digest(value),)).fetchone()
            if row:
                self._revoke(db,row['grant_id'])

    def _revoke(self, db, grant_id):
        db.execute('UPDATE grants SET revoked=? WHERE id=?',(time.time(),grant_id))
        db.execute('DELETE FROM tokens WHERE grant_id=?',(grant_id,))

    def revoke_grant(self, grant_id):
        with self.store.transaction() as db:
            self._revoke(db,grant_id)

    def revoke_all(self):
        with self.store.transaction() as db:
            db.execute('UPDATE grants SET revoked=? WHERE revoked IS NULL',(time.time(),))
            db.execute('DELETE FROM tokens')
            db.execute('DELETE FROM pending')

    def record_used(self, token):
        now=time.time()
        with self.store.transaction() as db:
            row=db.execute('SELECT grant_id FROM tokens WHERE digest=? AND kind=? AND expires>?',(digest(token),'access',now)).fetchone()
            if row:
                db.execute('UPDATE tokens SET last_used=? WHERE digest=?',(now,digest(token)))
                db.execute('UPDATE grants SET last_used=? WHERE id=?',(now,row['grant_id']))

    def list_admin(self):
        with self.store.transaction() as db:
            self._cleanup(db)
            clients=[]
            for row in db.execute('SELECT id,data,approved,created,expires FROM clients ORDER BY created DESC'):
                data=json.loads(row['data'])
                clients.append(dict(id=row['id'],name=data.get('client_name') or 'Unnamed application',redirect_uris=data.get('redirect_uris') or [],approved=bool(row['approved']),created=row['created'],expires=row['expires']))
            grants=[dict(row) for row in db.execute('SELECT * FROM grants ORDER BY created DESC')]
            for grant in grants:
                grant['tokens']=[dict(row) for row in db.execute('SELECT substr(digest,1,16) AS id,kind,created,expires,last_used FROM tokens WHERE grant_id=? ORDER BY created',(grant['id'],))]
        return dict(clients=clients,grants=grants)
