# Architecture

One process per group (`python bot.py <env file>`), long polling, python-telegram-bot 22 with JobQueue.
Updates are handled one at a time (no `concurrent_updates`): this is what makes "two people, one free place" safe. Do not enable concurrency without giving `Store.write` an expected-value check per handler.

## Data
- **Google Sheet** = database. Grid tab (default `NEW`): header row with weekdays, column A with hour labels, one row = one place. Cell formats are in the `sheet.py` docstring and README. Tabs `Учасники` (members: tg_id, name, notify, language, reminder times) and `Журнал` (action log) are created by the bot.
- **`Store`** keeps a copy of the grid, notes, merges and members in memory. `refresh_job` reloads it every 15 s in a thread; if Google is down the old copy stays. Reads never touch the network.
- **Writes**: `Store.write(changes)` reads the sheet fresh, compares the target cells with the copy, raises `SheetChanged` on a mismatch (someone edited by hand), otherwise `batch_update` and patches the copy. Writes are synchronous (~0.5 s on the event loop) — known ceiling, see `_/REVIEW-*.md` B3.
- **Pickle state** (`STATE_FILE`, PicklePersistence): `bot_data["requests"]` — open/found replacement requests keyed `(row, col, date)` with the group message id; `bot_data["wx_out"]` — "not coming because of the weather"; `bot_data["today_post"]` — days/time of the today post; `user_data` — language before registration, `await_name`, last menu message. Losing it is survivable: the sheet stays correct, open requests become stale.

## Flow of a button
`on_button` → look up the kind in `BUTTONS` → ignore if the data is not among the buttons under that message (`under`), or a private-only kind arrives from the group → member lookup → handler `(update, ctx, a, m)`. `ValueError`/`IndexError` from broken data end as "stale". Other errors go to `on_error` (alert in the group, message in private).

callback_data kinds: `signup days d s p o` sign-up; `mine e x X` my entries and cancel; `w k Q q u` replacement (dates, ask the owner, ask the coordinator, request, withdraw); `g G` weather out/back; `r` take a replacement (group); `t f` "I can" under the today / freed post (group); `set:*` settings; `ad:*` coordinators; `lang` and `i` ("is this you?": a similar name from the sheet) before registration.

## Entry kinds
`weekly` (optionally "from date": `Name (з 09.01)`, `Entry.date` = start), `once` (`Name 12.12`), `replaced` (cell shows `Sub 12.12`, cell note `замість: Owner`). A cell holds one replacement at a time. Nightly cleanup (00:05) erases past one-time entries, restores replaced cells, strips a reached "from date".

## Jobs
`refresh_job` 15 s; `close_past` 60 s: once a shift is over, its replacement request and "a place is free" message in the group are struck through and lose the button, and the "today" post loses that hour's button; `cleanup_job` 00:05; `post_job` for both group posts (schedule, "today") at each possible hour, posts only on the days and hour the coordinators chose in the bot (`bot_data["schedule_post"]`, `["today_post"]`; `SCHEDULE_POST`/`TODAY_POST` are only the initial values, empty = off); `remind_job` per reminder option. All daily jobs have `misfire_grace_time=600`. Jobs live in memory: one that fires during a restart is lost.
