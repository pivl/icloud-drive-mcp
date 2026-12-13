# iCloud Drive Bridge

Дополнение (add-on) для Home Assistant: MCP-сервер, который подключает ваш
iCloud Drive к Kimi (или любому MCP-клиенту) поверх HTTP с авторизацией
OAuth 2.1. Mac не требуется — работает на любом хосте Home Assistant,
включая Raspberry Pi (aarch64).

## Как это устроено

```
MCP-клиент (Kimi, облако)
   │  HTTPS, MCP streamable-http + OAuth 2.1 (PKCE)
   ▼
Ваш Home Assistant: аддон icloud_drive_bridge (порт 8080)
   │  неофициальные web-API iCloud (pyicloud)
   ▼
iCloud Drive
```

- Движок работы с Drive взят из проекта
  [robworks-code/icloud-mcp](https://github.com/robworks-code/icloud-mcp) (MIT,
  закодирован в `app/engine/` без изменений).
- Apple не предоставляет официального API iCloud Drive — используются те же
  неофициальные эндпоинты, что и у icloud.com. Это главное ограничение решения.
- Пароль Apple ID на диске не хранится: при первом входе вы вводите его
  интерактивно, сохраняются только сессионные cookie.

## Установка (Home Assistant)

1. **Сделайте репозиторий публичным** (Settings → выбрать репозиторий → Change
   visibility → Public) — Supervisor не умеет клонировать приватные репозитории.
2. На вашем HA: **Настройки → Дополнения → Магазин дополнений → меню (⋮) →
   Репозитории** → добавить `https://github.com/pivl/icloud-drive-mcp`.
3. Установить появившееся дополнение **iCloud Drive Bridge**.
4. В настройках дополнения заполните:
   - `public_url` — публичный https-адрес, по которому MCP-сервер будет
     доступен из интернета (см. раздел «Доступ из интернета» ниже),
     например `https://icloud-bridge.example.com` (без `/mcp`).
   - `setup_password` — длинный случайный пароль; он запрашивается на странице
     подтверждения при авторизации Kimi.
   - `apple_id` — можно оставить пустым и ввести при входе.
5. Запустите дополнение.

## Доступ из интернета

Kimi обращается к серверу из облака, поэтому адрес должен быть публично
доступен по HTTPS. Варианты:

- **Проброс портов на роутере** + ваш домен (A-запись на домашний IP,
  Caddy/nginx на 443 → `host:8080`). Работает, если провайдер даёт белый IP.
- **Cloudflare Tunnel** — без белого IP: аддон `cloudflared` (или отдельный
  хост) публикует `https://ваш-поддомен` → `http://homeassistant:8080`.
- **Уже есть реверс-прокси на HA** — добавьте маршрут на порт 8080 аддона.

Если внешнего доступа нет — аддон всё равно можно использовать локально с
MCP-клиентами внутри вашей сети (например, адрес `http://homeassistant:8080/mcp`).

## Вход в iCloud (один раз)

Через дополнение **SSH & Web Terminal** (с отключённым protected mode):

```bash
docker ps --format '{{.Names}}' | grep icloud_drive_bridge
docker exec -it <bridge-container> python -m app.cli login
```

Введите пароль Apple ID и код двухфакторной аутентификации. Проверка:

```bash
docker exec -it <bridge-container> python -m app.cli status
```

Сессия живёт неделями; если Apple попросит войти заново, инструменты вернут
ошибку с подсказкой — просто повторите `login`.

Замените `<bridge-container>` фактическим именем из `docker ps`: новые версии
HA используют префикс `app_`, старые — `addon_`; далее идут id репозитория и slug.
После первого входа перезапустите дополнение, чтобы сервер прочитал сохранённый Apple ID.

## Установка без Home Assistant (обычный Docker)

```bash
cd icloud-drive-bridge
docker compose up -d --build
docker exec -it icloud-drive-bridge python -m app.cli login
```

Переменные — см. `.env.example`. Для публичного доступа направьте домен на
`127.0.0.1:8080` через TLS-прокси (пример Caddy в корневом README репозитория).

## Подключение к Kimi

1. В `kimi-plugin/kimi.plugin.json` репозитория замените
   `USER_DOMAIN_PLACEHOLDER` на ваш `public_url` и соберите `.kplugin`
   (или попросите того, кто настраивал проект).
2. Опубликуйте плагин в свой список Kimi (**Custom → Created by me**) и
   установите его.
3. На странице плагина пройдите авторизацию OAuth — откроется страница
   `/login` вашего сервера, введите `setup_password`. Готово.

## Безопасность

- Эндпоинт `/mcp` принимает только валидные OAuth-токены; обнаружение
  авторизационного сервера работает по стандартам RFC 9728 / MCP OAuth.
- Токены и зарегистрированные клиенты хранятся в `/data/oauth-state.json`
  (права `0600`) внутри тома данных дополнения.
- Пароль Apple ID нигде не сохраняется — только сессионные cookie.
- Никакие файлы не удаляются безвозвратно: `icloud_trash` только перемещает
  в корзину iCloud, всё восстанавливается через `icloud_restore`.

## Инструменты (14)

`icloud_status`, `icloud_list`, `icloud_info`, `icloud_search`,
`icloud_read_file`, `icloud_download`, `icloud_upload`, `icloud_write_file`,
`icloud_mkdir`, `icloud_rename`, `icloud_move`, `icloud_trash`,
`icloud_list_trash`, `icloud_restore`.

Пути — относительные, через прямой слэш (`Documents/notes.txt`), пустая строка —
корень Drive. `..` запрещены.

## Ограничения

- Неофициальные API Apple могут измениться в любой момент.
- Аккаунты с **Advanced Data Protection** не поддерживаются.
- Движок `app/engine/` — MIT, © 2026 Ryan Robson and Robworks Software LLC;
  pyicloud — MIT.
