# My-TG-Soft

Telegram-бот для сбора доступных профилей из групп, супергрупп, каналов и
их обсуждений. Бот объединяет доступный список участников с авторами
сообщений, обогащает профили и выдаёт CSV/XLSX.

## Что умеет

- авторизует один Telegram-аккаунт по номеру, коду и 2FA;
- парсит по `@username` или `https://t.me/...`;
- режимы `hybrid`, `messages`, `participants`;
- поиск авторов в связанном обсуждении канала;
- Telegram ID, username, имя, доступный телефон, Premium, bio, число видимых
  фото, активность и источник обнаружения;
- фильтры Premium, наличие bio, минимальное число фото и оценка пола;
- извлекает только видимо опубликованные email/телефоны и хранит фрагмент-
  доказательство;
- фоновые задания, прогресс, отмена, повтор и частичный результат;
- защита от CSV-formula injection;
- шифрование Telegram-сессии Fernet перед сохранением в SQLite;
- доступ к боту только для `OWNER_TELEGRAM_ID`.

## Быстрый запуск

### 1. Получить три настройки

1. Создать бота через [@BotFather](https://t.me/BotFather) и скопировать `BOT_TOKEN`.
2. Создать API application на [my.telegram.org/apps](https://my.telegram.org/apps) и взять
   `TELEGRAM_API_ID` / `TELEGRAM_API_HASH`.
3. Узнать свой числовой Telegram ID и записать его в `OWNER_TELEGRAM_ID`.

### 2. Запустить локально

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e .
cp .env.example .env
.venv/bin/python -m tg_parser_bot.keygen
```

Вставить секреты и сгенерированный ключ в `.env`, затем:

```bash
.venv/bin/python -m tg_parser_bot
```

Открыть созданного бота, нажать `/start` и «🔐 Подключить Telegram».

### 3. Или запустить Docker

```bash
cp .env.example .env
# заполнить .env
docker compose up -d --build
docker compose logs -f bot
```

База, экспорты и зашифрованная сессия живут в `./data`, подключённой как volume.

## Работа в боте

- `/connect` — авторизация Telegram-аккаунта;
- `/parse` — пошаговый запуск;
- `/filters` — фильтры выгрузки;
- `/jobs` — последние 10 заданий;
- `/export [job_id] [csv|xlsx]` — экспорт;
- `/cancel [job_id]` — отмена;
- `/resume <job_id>` — повтор или дополнение частичного результата;
- `/logout` — отозвать сессию и удалить её из базы.

## Границы Telegram

- Скрытых молчащих участников получить нельзя. Режим `messages` находит только тех,
  чьи сообщения доступны аккаунту.
- Закрытая группа должна уже быть доступна подключённому аккаунту; бот не вступает
  в группы автоматически.
- Телефон, bio и фото могут быть скрыты настройками приватности.
- Пола в Telegram API нет. Оценка делается только по словарю распространённых имён, не
  по фото, и всегда имеет `gender_source` / `gender_confidence`.
- `FLOOD_WAIT` не обходится: приложение ждёт указанное Telegram время.

Подробнее: [архитектура](docs/ARCHITECTURE.md),
[возможности источника](docs/SOURCE_CAPABILITIES.md), [эксплуатация](docs/OPERATIONS.md).

## Разработка

```bash
.venv/bin/python -m pip install -e ".[dev]"
make check
.venv/bin/python -m build
```

CI проверяет Ruff, форматирование, mypy, pytest и сборку пакета на Python 3.12.

## Безопасность

Никогда не коммитьте `.env`, `data/`, `*.session`, токен бота, API hash и ключ шифрования.
Код не реализует обход CAPTCHA/лимитов/прав доступа, покупку аккаунтов, ротацию
прокси или автоматическую рассылку.
