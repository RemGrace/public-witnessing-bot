# public-witnessing-bot: rules for agents

Telegram bot for signing up to stand shifts. The Google Sheet is the only database; coordinators also edit it by hand.

## Read first
1. This file.
2. `_/NOW.md` (local, not in git): what is live, what is in progress, what waits for the owner.
3. Before proposing or changing any behaviour: `_/spec/README.md` (local). It holds how the bot must work, by area, with who decided it and what was rejected. Search it first: `python ./_/spec/check.py find <word>`.
4. For a task: the matching `_/tracks/<topic>.md`; `docs/ARCHITECTURE.md` before changing code; `docs/OPS.md` before touching the server.

## Files
| File | What |
|---|---|
| `bot.py` | Handlers, jobs, group posts. One function per button kind, registered with `@button`. |
| `sheet.py` | Sheet format, `Grid`/`Entry`, `Store` (in-memory copy, checked writes). No Telegram here. |
| `texts.py` | All user-facing text, UK and RU. Every key must exist in both. |
| `weather.py`, `render.py` | Forecast (Open-Meteo); fallback schedule image. |
| `test_sheet.py`, `test_bot.py` | Parser checks; handler scenarios with a fake sheet and fake Telegram. No network. |
| `deploy/` | `setup.sh <name>` and the systemd template. |

## Rules
- Never post to the real group and never edit the real sheet by hand without the owner's explicit yes. The bot's own writes through its normal flows are fine.
- Every change: `ruff check --select E,F,B,W,ASYNC --ignore E501,E402,B905 .`, `python test_sheet.py`, `python test_bot.py`. A bug fix gets a scenario in `test_bot.py` that fails without it.
- Release order: push to `main` → `setup.sh test` → check on the test bot → move the `prod` tag → `setup.sh prod`. Never deploy prod within 2 minutes before :00 of 08–12, 18–21 or 00:05 Kyiv (scheduled jobs).
- Anything that reaches the sheet goes through `Store.write` (it refuses to overwrite a cell changed by hand). Names from the sheet go into HTML messages: `parse_cell` strips `<` `>`; do not bypass it.
- A new button: a new `@button` function; check ownership of the cell and the date inside it. Data of a button is attacker-controlled.
- Commits and PRs in English, no AI attribution lines.
- Never contradict a recorded decision silently. Tell the owner: how it is decided now (date, who), what you propose, whether it changes the decision, what else it touches.
- The moment the owner decides something: his words go to `_/words.md` verbatim, the rule to `_/spec/<area>.md`, the work to `_/tracks/`. After a prod release: a line in `_/CHANGES.md`. Then `python ./_/spec/check.py` must say ok. Update `_/NOW.md` at the end of a session.
- Everything of this project lives inside this folder (videos: `_/video`).
