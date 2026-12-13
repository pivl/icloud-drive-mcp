"""HA ingress-only, administrator-only token dashboard; never mounted publicly."""
import hashlib
import hmac
import html
import secrets
from datetime import datetime,timezone
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse,PlainTextResponse,RedirectResponse
from starlette.routing import Route
from .http_security import HTTPGuard


def admin_app(provider):
    csrf_key=secrets.token_bytes(32)
    esc=lambda value:html.escape(str(value),quote=True)
    def csrf(user):return hmac.new(csrf_key,user.encode(),hashlib.sha256).hexdigest()
    def date(value):return datetime.fromtimestamp(value,timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC') if value else '—'
    def form(user,action,ident,label):
        return f'<form method="post" action="action"><input type="hidden" name="csrf" value="{csrf(user)}"><input type="hidden" name="action" value="{action}"><input type="hidden" name="id" value="{esc(ident)}"><button>{label}</button></form>'
    async def index(request:Request):
        user=request.headers['x-remote-user-id']
        data=provider.list_admin()
        clients=''
        for c in data['clients']:
            callbacks='<br>'.join(esc(uri) for uri in c['redirect_uris'])
            actions=form(user,'delete',c['id'],'Удалить приложение')
            if not c['approved']:actions=form(user,'approve',c['id'],'Одобрить приложение')+actions
            clients+=f'<tr><td>{esc(c["name"])}<br><small>{esc(c["id"])}</small></td><td>{callbacks}</td><td>{"Одобрено" if c["approved"] else "Ожидает одобрения"}</td><td>{date(c["created"])}</td><td>{actions}</td></tr>'
        names={c['id']:c['name'] for c in data['clients']}
        grants=''
        for g in data['grants']:
            tokens=''.join(f'<tr><td><code>{esc(t["id"])}</code></td><td>{esc(t["kind"])}</td><td>{date(t["created"])}</td><td>{date(t["expires"])}</td><td>{date(t["last_used"])}</td></tr>' for t in g['tokens'])
            expiry=max((t['expires'] for t in g['tokens']),default=None)
            status='Отозвано' if g['revoked'] else 'Активно' if tokens else 'Истекло'
            revoke='' if g['revoked'] or not tokens else form(user,'revoke',g['id'],'Отозвать доступ')
            details=f'<details><summary>Токены: {len(g["tokens"])}</summary><table><tr><th>ID</th><th>Тип</th><th>Выдан</th><th>Истекает</th><th>Последний доступ</th></tr>{tokens}</table></details>'
            grants+=f'<tr><td>{esc(names.get(g["client"],g["client"]))}</td><td>{date(g["created"])}</td><td>{date(expiry)}</td><td>{date(g["last_used"])}</td><td>{status}</td><td>{details}{revoke}</td></tr>'
        page=f'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>iCloud Drive — доступ</title><style>body{{font:15px system-ui;margin:24px;color:#182230;background:#f6f8fa}}main{{max-width:1300px;margin:auto}}table{{border-collapse:collapse;width:100%;background:white}}td,th{{text-align:left;border-bottom:1px solid #ddd;padding:12px;vertical-align:top;overflow-wrap:anywhere}}button{{padding:8px 12px;cursor:pointer;margin:3px}}small{{color:#64748b}}code{{font-size:12px}}section{{margin:28px 0}}a{{color:#2563eb}}</style></head><body><main><h1>iCloud Drive · управление доступом</h1><p>Доступно администратору Home Assistant. Значения токенов не отображаются. Права одобренных приложений: чтение и запись по всему Drive.</p><p><a href="./">Обновить список</a></p><section><h2>Приложения</h2><p>При новом подключении Kimi одобрите здесь приложение, проверив адрес возврата. Затем обновите страницу согласия Bridge и введите пароль настройки. Неодобренные заявки удаляются через 15 минут.</p><table><tr><th>Приложение</th><th>Адреса возврата</th><th>Состояние</th><th>Создано</th><th>Действие</th></tr>{clients or '<tr><td colspan="5">Заявок пока нет</td></tr>'}</table></section><section><h2>Выданный доступ</h2><p>Отзыв отключает все токены выбранного подключения, включая продление. Последний доступ — время успешного HTTP-запроса MCP. Все даты в UTC.</p><table><tr><th>Приложение</th><th>Выдано</th><th>Истекает</th><th>Последний доступ</th><th>Состояние</th><th>Токены и действие</th></tr>{grants or '<tr><td colspan="6">Действующих подключений нет</td></tr>'}</table></section><section><h2>Отозвать всё</h2><p>Все приложения потеряют доступ и потребуют повторного OAuth-подключения. Сессия Apple сохранится.</p>{form(user,'revoke-all','','Отозвать все подключения')}</section></main></body></html>'''
        return HTMLResponse(page)
    async def action(request:Request):
        formdata=await request.form()
        expected=csrf(request.headers['x-remote-user-id'])
        if not hmac.compare_digest(str(formdata.get('csrf','')).encode(),expected.encode()):return PlainTextResponse('Invalid CSRF token',403)
        operations={'approve':provider.approve_client,'delete':provider.delete_client,'revoke':provider.revoke_grant}
        operation=str(formdata.get('action',''))
        try:
            if operation=='revoke-all':provider.revoke_all()
            elif operation in operations:operations[operation](str(formdata.get('id','')))
            else:return PlainTextResponse('Unknown action',400)
        except ValueError:return PlainTextResponse('Client has expired; refresh the page',400)
        return RedirectResponse('./',303)
    app=HTTPGuard(Starlette(routes=[Route('/',index),Route('/action',action,methods=['POST'])]),admin=True)
    async def ingress(scope,receive,send):
        if scope['type']!='http':return await app(scope,receive,send)
        request=Request(scope)
        groups=request.headers.get('x-remote-user-groups','').split(',')
        if not scope.get('client') or scope['client'][0]!='172.30.32.2' or not request.headers.get('x-remote-user-id') or 'system-admin' not in groups:
            return await PlainTextResponse('Home Assistant administrator ingress required',403)(scope,receive,send)
        await app(scope,receive,send)
    return ingress
