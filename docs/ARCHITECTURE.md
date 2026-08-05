# Architecture

## Goal

`My-TG-Soft` is a single-owner Telegram bot that discovers visible accounts and continuously
tracks first-party VPN complaints in explicitly registered sources accessible to an authorized
Telegram user. It does not bypass Telegram privacy controls and never sends bulk messages.

## Runtime topology

One Python process contains five deliberately small components:

1. **Bot UI (aiogram)** — private-chat-only commands, inline menus, authentication flow,
   job creation, progress, cancellation, and exports.
2. **User client (Telethon/MTProto)** — an encrypted `StringSession` authorized by the
   owner. A user session is required because bots cannot read arbitrary history.
3. **Parser worker** — at most one active job. It merges permitted participant listings,
   message authors, and authors from the linked discussion; enriches them with available
   profile fields; handles `FLOOD_WAIT` by waiting; and persists every completed user.
4. **VPN monitor** — periodic source discovery/registration, incremental polling, bounded historical
   backfill, deterministic high-recall complaint classification, and TXT report creation.
5. **SQLite repository** — WAL-enabled durable jobs, profiles, per-job evidence, settings,
   and encrypted session material. SQLite is intentional for a single-owner bot: no
   network service, queue, or operational moving parts are required. Interrupted jobs can
   be restarted from the bot.

Docker uses one non-root application container and a persistent named `tg_parser_data` volume.
The root filesystem is read-only, Linux capabilities are dropped, and an offline healthcheck
validates configuration, encryption, and SQLite. The design can be split into PostgreSQL/Redis
workers later without changing parsing or export contracts.

## Collection strategy

For each target, the worker uses one of three modes:

- `participants`: Telegram's participant list only; it may be unavailable or incomplete.
- `messages`: unique authors found in accessible message history.
- `hybrid`: participant list plus message authors (default).

For broadcast channels, the linked discussion is also scanned when Telegram exposes it.
Silent users hidden by Telegram cannot be recovered. Anonymous admin/channel senders are
not converted into people.

## Data provenance

Each `job_user` stores independent source markers (`participant`, `message_author`,
`linked_discussion`), message count, first/last observed message time, and public-contact
evidence. Public emails or phone-like strings are only attributed when visibly published
in that user's own bio or message; the evidence source and snippet are retained.

Each VPN complaint stores the source/message ID pair, original text, UTC timestamp, confirmed
human sender, category, severity, score, classifier signals, and a direct Telegram link when one
can be constructed. The unique source/message key makes polling and restart recovery idempotent.

The monitor first catches messages newer than the durable high-water mark and only then continues
older backfill pages. This prevents historical work from creating a live-data gap. Dedicated VPN
sources allow complaint language to imply VPN context; general chats discovered through message
content require an explicit VPN/protocol marker in the complaint itself. A short agreement reply
inherits context only from a parent message already verified as a complaint.

## Requested profile fields

- Premium is read from Telegram's `User.premium` flag.
- Photo count is the number of photos visible to the authorized account.
- Bio is `UserFull.about` when Telegram exposes it.
- Gender does not exist in Telegram's schema. The optional implementation uses a
  conservative first-name/patronymic heuristic, records `gender_source=name_heuristic`
  and confidence, and returns `unknown` when uncertain. No photo or face inference is used.
- Phone is stored only when Telegram itself returns it to the authorized account.

## Security boundaries

- `OWNER_TELEGRAM_ID` is mandatory; every other user is rejected.
- Authorization is accepted only in a private bot chat and sensitive code/password
  messages are deleted on a best-effort basis.
- The user session is encrypted with Fernet before entering SQLite.
- Bot token, API hash, encryption key, database, exports, and `.session` files are ignored.
- No CAPTCHA bypass, proxy rotation, account farming, access-control bypass, contact
  guessing, or automatic outreach is implemented.
- Rate limits are fail-closed: exact Telegram wait durations are honored and jobs can be
  cancelled by the owner.
- Non-matching chat messages are not persisted by the VPN monitor. Matched complaint text and
  sender provenance stay in the local SQLite/volume and owner-only TXT exports; operators remain
  responsible for access, retention, and lawful use of those records.
