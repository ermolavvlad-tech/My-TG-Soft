# Operations

## Каталоги

- `.env` — секреты; не входит в Git.
- `data/tg_parser.sqlite3` — база при локальном запуске; в Docker находится в volume.
- `data/exports/` — локальные CSV/XLSX; в Docker файлы отправляются прямо через бота.

## Запуск и остановка

```bash
.venv/bin/python -m tg_parser_bot.doctor --online
docker compose up -d --build
docker compose ps
docker compose logs -f --tail=200 bot
docker compose stop
```

`doctor --online` проверяет формат конфигурации, запись/целостность SQLite, шифрование,
`BOT_TOKEN` через Bot API и состояние сохранённой пользовательской сессии. Без `--online`
команда не обращается в сеть и используется Docker healthcheck.

При корректной остановке активное задание помечается `interrupted`. После запуска его
можно повторить кнопкой или `/resume <job_id>`. Уже сохранённые строки перезаписываются
идемпотентно.

## Backup

Для полного backup нужны одновременно:

1. `.env` или значение `SESSION_ENCRYPTION_KEY` из хранилища секретов;
2. Docker volume `tg_parser_data` или весь каталог `data/` при локальном запуске.

Скопировать данные из работающего контейнера:

```bash
docker compose cp bot:/app/data ./my-tg-soft-backup
```

При восстановлении возвращайте каталог целиком вместе с исходным ключом шифрования.

Без исходного `SESSION_ENCRYPTION_KEY` восстановить Telegram-сессию из базы нельзя. В этом случае
нужно удалить старую запись `telegram_sessions` и пройти `/connect` заново.

## Ротация секретов

- Bot token: отозвать в BotFather, обновить `.env`, перезапустить.
- API hash: обновить `.env`; при необходимости повторить `/connect`.
- Session key: сначала `/logout`, затем сменить ключ и пройти `/connect`. Не менять ключ при
  сохранённой сессии: она станет нечитаемой.

## Лимиты и производительность

- По умолчанию читается 5 000 сообщений и до 10 000 уникальных профилей.
- Обогащение bio/фото вызывает API для каждого профиля и поэтому на больших группах
  может занять значительное время.
- `REQUEST_DELAY_SECONDS` снижает риск rate limit. Не уменьшайте его для обхода лимитов.
- Telegram сам определяет лимиты. `FLOOD_WAIT` обрабатывается ожиданием, а не обходом.

## Диагностика

- `Startup error`: запустить `python -m tg_parser_bot.doctor --online`; команда различает
  ошибку `.env`, Bot API, сети, SQLite и пользовательской сессии.
- `CHAT_ADMIN_REQUIRED`: список скрыт; использовать `messages` или `hybrid`.
- `CHANNEL_PRIVATE`: аккаунт не вступил в цель или не видит её.
- `Cannot decrypt`: не совпадает `SESSION_ENCRYPTION_KEY`.
- Старая inline-кнопка показывает предупреждение: начать новый сценарий через `/parse`.
