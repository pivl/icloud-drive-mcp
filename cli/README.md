# iCloud Bridge для macOS

Клиент для Bridge 1.2.0 и новее. Для установки из корня репозитория нужен uv и Python 3.12.

```sh
uv tool install --python 3.12 ./cli
icloud-bridge login --server https://USER_DOMAIN_PLACEHOLDER/mcp
```

Замените USER_DOMAIN_PLACEHOLDER на адрес вашего Bridge. В Home Assistant откройте веб-интерфейс дополнения и одобрите iCloud Bridge CLI с адресом возврата на 127.0.0.1. Обновите страницу входа в браузере и введите setup_password. Браузер вернётся на временный локальный порт. Проверьте успешное завершение команды в терминале.

CLI имеет полное право icloud-drive и использует сохранённую на сервере сессию Apple. Токены отдельного клиента хранятся в Связке ключей macOS. Повторный вход на том же сервере отзывает предыдущий грант CLI. Команда logout отзывает активный грант и очищает локальные токены. При ошибке отзыва проверьте доступ в HA. При смене сервера данные об отдельных подключениях остаются в Keychain.

```sh
icloud-bridge status --json
icloud-bridge ls "Documents"
icloud-bridge info "Documents/Договор.pdf"
icloud-bridge download "Documents/Договор.pdf" --to ~/Downloads/ --json
icloud-bridge upload ~/Downloads/Отчёт.pdf --to "Documents/Отчёт.pdf" --json
icloud-bridge logout
```

Пути Drive относительные и должны точно совпадать с именами в iCloud. Папки должны существовать. При скачивании можно явно разрешить замену на Mac через --overwrite. При отправке укажите новое имя файла в Drive. Если результат загрузки неизвестен, проверьте назначение перед повтором. При обрыве CLI повторяет отдельные порции. После выхода из CLI передачу начинают заново.

## Для агента

Если пользователь хочет сохранить или отправить файл, запускайте download или upload с --json. Передавайте пути отдельными аргументами без интерполяции в оболочку. Не выводите содержимое файла, токены или Base64. При успехе результат содержит success, path и size в байтах. При ошибке код выхода ненулевой. Для прямого получения содержимого моделью существует отдельный инструмент icloud_download_file_content.

CLI сверяет SHA-256 скачанного файла с копией Bridge. Во время загрузки Bridge проверяет SHA-256 до отправки Apple и затем сверяет имя и размер в Drive. Это не независимая проверка содержимого после загрузки в iCloud.

## Проверка из корня репозитория

В тестовом окружении с зависимостями дополнения и CLI выполните

```sh
PYTHONPATH=cli:icloud-drive-bridge python -m unittest discover -s cli/tests
PYTHONPATH=icloud-drive-bridge python -m unittest discover -s icloud-drive-bridge/tests
```
