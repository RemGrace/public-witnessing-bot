# public-witnessing-bot

Telegram bot for signing up to public witnessing (literature cart / stand) shifts. The schedule lives in a Google Sheet, which stays the single source of truth: the bot reads it before every action, so manual edits made by coordinators are picked up automatically.

Interface language: Ukrainian.

## What it does

- Registration via `/start`, only for members of the group (`getChatMember`).
- Schedule as an image for the next 7 days, with a list of hours that still need people.
- Sign-up for a weekly shift or for a single date. Cancel with a confirmation step. Change your name: the bot updates all of your cells.
- Nightly cleanup: one-time entries with past dates are erased, past replacements are reverted.
- Every change is logged to the `Журнал` tab.

## Sheet format

The grid sheet (default `NEW`) has a header row with weekday names (UA/RU). Column A holds hour labels like `14:00 - 15:00`, and each hour block spans merged rows (one row = one place). Cell contents:

| Cell | Meaning |
|---|---|
| `Шевченко Тарас` | every week |
| `Шевченко Тарас 12.12` | once, on that date |
| `Шевченко Тарас (12.12 заміна: Іваненко Іван)` | every week, but on 12.12 replaced |

The bot creates the service tabs `Учасники` and `Журнал` itself.

## Run

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # fill in the token, sheet id, group id, service account path
.venv/bin/python bot.py
python test_sheet.py   # parser checks, no network
```

The Google service account needs the Sheets API and editor access to the sheet. The bot must be an admin of the group.

One codebase serves several groups: run one process per group, each with its own `.env` (`python bot.py /path/to/group.env`).

## License

MIT
