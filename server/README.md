# iCloud Drive Bridge

Серверный коннектор, который подключает ваш iCloud Drive к Kimi через MCP
(Model Context Protocol) поверх HTTP с авторизацией OAuth 2.1.

## Как это устроено

```
Kimi (облако Kimi)
   │  HTTPS, MCP streamable-http + OAuth 2.1 (PKCE)
   ▼
Ваш сервер: icloud-drive-bridge (Docker)
   │  неофициальные web-API iCloud (pyicloud)
   ▼
iCloud Drive
```

- Движок работы с Drive взят из проекта
  [robworks-code/icloud-mcp](https://github.com/robworks-code/icloud-mcp) (MIT,
  закодирован в `app/engine/` без изменений).
- Apple не предоставляет официального API iCloud Drive, поэтому используются
  те же неофициальные эндпоинты, что и у веб-версии icloud.com. Apple может
  изменить их в любой момент — это главное ограничение решения.
- Пароль Apple ID на сервере не хранится: при первом входе вы вводите его
  интерактивно, сохраняются только сессионные cookie (как в браузере с
  галочкой «Доверять этому браузеру»).

## Требования

- Всегда включённый Linux-сервер (VPS, мини-ПК, Raspberry Pi) с Docker.
- Публичный домен с HTTPS, направленный на сервер (Caddy, nginx + certbot
  или Cloudflare Tunnel — любой вариант).
- Apple ID с двухфакторной аутентификацией.
- **Важно:** аккаунты с Advanced Data Protection (сквозное шифрование) не
  поддерживаются — это ограничение неофициальных API.

## Установка

1. Скопируйте каталог на сервер и настройте переменные в `docker-compose.yml`:
   - `PUBLIC_URL` — публичный https-адрес, например `https://icloud-bridge.example.com`
   - `SETUP_PASSWORD` — длинный случайный пароль; он запрашивается на странице
     подтверждения при авторизации Kimi.

2. Поднимите контейнер:

   ```bash
   docker compose up -d --build
   ```

3. Настройте TLS-прокси, который перенаправляет `PUBLIC_URL` на `127.0.0.1:8080`.
   Пример для Caddy (`Caddyfile`):

   ```
   icloud-bridge.example.com {
       reverse_proxy 127.0.0.1:8080
   }
   ```

4. Войдите в iCloud (один раз, интерактивно):

   ```bash
   docker exec -it icloud-drive-bridge python -m app.cli login
   ```

   Введите пароль Apple ID и код двухфакторной аутентификации. Проверка:

   ```bash
   docker exec -it icloud-drive-bridge python -m app.cli status
   ```

   Сессия живёт неделями; если Apple попросит войти заново, инструменты
   вернут ошибку с подсказкой — просто повторите `login`.

5. Подключите к Kimi: установите плагин из раздела
   **Custom → Created by me** и на странице плагина пройдите авторизацию OAuth —
   откроется страница `/login`, где нужно ввести `SETUP_PASSWORD`.

## Безопасность

- Эндпоинт `/mcp` принимает только валидные OAuth-токены; обнаружение
  авторизационного сервера работает по стандартам RFC 9728 / MCP OAuth.
- Токены и зарегистрированные клиенты хранятся в `/data/oauth-state.json`
  (права `0600`) и переживают перезапуск контейнера.
- Пароль Apple ID нигде не сохраняется — только сессионные cookie в томе
  `icloud-data`.
- Никакие файлы не удаляются безвозвратно: операция `icloud_trash` перемещает
  в корзину iCloud, откуда всё восстанавливается (`icloud_restore`).
- Перед `overwrite=true` инструменты просят подтверждения — просматривайте
  такие действия в чате перед согласием.

## Инструменты (14)

`icloud_status`, `icloud_list`, `icloud_info`, `icloud_search`,
`icloud_read_file`, `icloud_download`, `icloud_upload`, `icloud_write_file`,
`icloud_mkdir`, `icloud_rename`, `icloud_move`, `icloud_trash`,
`icloud_list_trash`, `icloud_restore`.

Пути — относительные, через прямой слэш, например `Documents/notes.txt`.
Пустая строка — корень Drive. `..` запрещены.

## Устранение неполадок

- **tools возвращают «session is not usable»** — сессия истекла:
  `docker exec -it icloud-drive-bridge python -m app.cli login`.
- **Ошибки вида PyiCloudAPIResponseException** — Apple могла изменить API;
  обновите pyicloud (`pip install -U pyicloud` в образе) или движок
  icloud-mcp.
- **Авторизация Kimi не открывается** — проверьте, что `PUBLIC_URL` совпадает
  с адресом плагина и доступен из интернета по HTTPS.
- Apple может временно ограничить аккаунт при необычной активности — вход с
  доверенного устройства снимает ограничение.

## Лицензии

- Движок `app/engine/` — MIT, © 2026 Ryan Robson and Robworks Software LLC.
- pyicloud — MIT. Остальной код — на ваше усмотрение.
