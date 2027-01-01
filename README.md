# public-witnessing-bot

Telegram bot for signing up to public witnessing (literature cart / stand) shifts. The schedule lives in a Google Sheet, which stays the single source of truth: the bot keeps a copy refreshed every 15 seconds and checks the cell before every write, so manual edits made by coordinators are picked up automatically.

Interface languages: Ukrainian and Russian. Each member picks a language in settings (the default follows their Telegram language); group posts use `GROUP_LANG`. All texts live in `texts.py`.

## What it does

- Registration via `/start`, only for members of the group (`getChatMember`).
- Schedule as an image: a snapshot of the sheet itself (PDF export of the grid range, rasterized with PyMuPDF), with a list of hours in the next 7 days that still need people. If the export fails, a drawn image is used.
- Sign-up for a weekly shift or for a single date. Cancel with a confirmation step. Change your name: the bot updates all of your cells.
- Replacements: "can't come" posts a request to the group topic with a "Можу замінити" button (no mass DMs); the first volunteer is written into the sheet. Once the shift is over, the request is struck through and loses its button.
- Group posts: weekly schedule image, a morning "today" post when hours are short of people (with "I can" buttons), a "place freed" post when someone cancels for today or tomorrow and the hour is short, a polite auto-reply in the replacements topic.
- Reminders the evening before and/or the morning of the shift, with "can't come" and "not coming because of the weather" buttons.
- Weather (optional, `WEATHER=lat,lon`, Open-Meteo, no key): rain, snow or extreme heat in the forecast is shown next to the hour; on such hours the bot does not call for people. "Not coming because of the weather" keeps the person in the schedule, tells the group, and no replacement is searched. Whether to come is up to each person.
- Coordinator menu for group admins: ask for a replacement on behalf of a member, post the schedule or the "today" post now, choose the days and hour of both posts (off by default).
- Nightly cleanup: one-time entries with past dates are erased, past replacements are reverted.
- Every change is logged to the `Журнал` tab.

## Sheet format

The grid sheet (default `NEW`) has a header row with weekday names (UA/RU). Column A holds hour labels like `14:00 - 15:00`, and each hour block spans merged rows (one row = one place). Cell contents:

| Cell | Meaning |
|---|---|
| `Шевченко Тарас` | every week |
| `Шевченко Тарас 12.12` | once, on that date |
| `Іваненко Іван 12.12` + cell note `замість: Шевченко Тарас` | weekly entry of Шевченко Тарас, replaced on 12.12 by Іваненко Іван; after that date the bot restores the cell |
| `Шевченко Тарас (12.12 → Іваненко Іван)` | the same, typed by hand (also understood) |
| `Шевченко Тарас (12.12)`, `Шевченко Тарас 12.12.2026` | once, as typed by hand |
| `Шевченко Тарас (з 09.01)` or `(с 09.01)` | every week starting from that date |

The bot creates the service tabs `Учасники` and `Журнал` itself.

## Run

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env   # fill in the token, sheet id, group id, service account path
.venv/bin/python bot.py
python test_sheet.py   # parser checks, no network
python test_bot.py     # handler scenarios with a fake sheet and fake Telegram
```

The Google service account needs the Sheets API and editor access to the sheet. The bot must be an admin of the group.

One codebase serves several groups: one process per group, each with its own env file (`python bot.py /path/to/group.env`).

On a server (Debian/Ubuntu, as root): `sh deploy/setup.sh <name>` puts the code in `/opt/pwb-<name>` and installs the systemd template; put the config in `/etc/stand-bot/<name>.env` and run `systemctl enable --now stand-bot@<name>`. Run `setup.sh <name>` again to update only that instance. Details: [docs/OPS.md](docs/OPS.md).

How the code is organised: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## License

MIT
