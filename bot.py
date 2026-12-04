"""Telegram-бот запису на стенд. Запуск: python bot.py [шлях до .env]"""
import logging
import os
import re
import sys
from datetime import datetime, time, timedelta


def load_env(path):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env(sys.argv[1] if len(sys.argv) > 1 else ".env")

from telegram import (BotCommand, InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb,  # noqa: E402
                      ReplyKeyboardMarkup, Update)
from telegram.constants import ParseMode  # noqa: E402
from telegram.error import TelegramError  # noqa: E402
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,  # noqa: E402
                          Defaults, MessageHandler, filters)

import texts as T  # noqa: E402
from render import render  # noqa: E402
from sheet import TZ, Entry, Store, same_person, today  # noqa: E402

GROUP_ID = int(os.environ["GROUP_ID"])
MIN_PEOPLE = int(os.environ.get("MIN_PEOPLE", 2))
NAME_RE = re.compile(r"[^\W\d_]+(?:[ '\-ʼ’][^\W\d_]+){1,3}")
MENU = ReplyKeyboardMarkup([[T.BTN_SCHEDULE, T.BTN_SIGNUP], [T.BTN_MINE, T.BTN_RENAME]],
                           resize_keyboard=True, is_persistent=True)

log = logging.getLogger("bot")
# ponytail: gspread синхронний і блокує цикл ~0.5 с на запит; asyncio.to_thread, якщо людей стане сотні одночасно
store = Store(os.environ["GOOGLE_CREDENTIALS"], os.environ["SHEET_ID"], os.environ.get("GRID_SHEET", "NEW"))


# ---------- допоміжне ----------

async def chat_status(bot, uid):
    try:
        m = await bot.get_chat_member(GROUP_ID, uid)
    except TelegramError:
        return None
    return "member" if m.status == "restricted" and getattr(m, "is_member", False) else m.status


async def is_member(bot, uid):
    return await chat_status(bot, uid) in ("member", "administrator", "creator")


async def is_admin(bot, uid):
    return await chat_status(bot, uid) in ("administrator", "creator")


def describe(e: Entry, me: str) -> str:
    args = dict(day=T.DAYS_FULL[e.weekday], slot=e.slot.label, name=e.name, sub=e.sub,
                date=f"{e.date:%d.%m}" if e.date else "")
    if e.kind == "replaced":
        return (T.ITEM_REPLACED if same_person(e.name, me) else T.ITEM_SUB).format(**args)
    return (T.ITEM_ONCE if e.kind == "once" else T.ITEM_WEEKLY).format(**args)


def next_dates(weekday, slot, n=4):
    now = datetime.now(TZ)
    first = now.date() + timedelta((weekday - now.weekday()) % 7)
    if first == now.date() and now.strftime("%H:%M") >= slot.end:
        first += timedelta(7)
    return [first + timedelta(7 * i) for i in range(n)]


def days_kb(grid):
    btns = [Btn(T.DAYS_FULL[w], callback_data=f"d:{w}") for w in sorted(grid.days.values())]
    return Kb([btns[i:i + 3] for i in range(0, len(btns), 3)])


async def registered(update: Update):
    m = store.member(update.effective_user.id)
    if not m:
        await update.effective_chat.send_message(T.NEED_START)
    return m


# ---------- команди та меню ----------

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if not await is_member(ctx.bot, u.id):
        return await update.message.reply_text(T.NOT_MEMBER)
    m = store.member(u.id)
    if m:
        return await update.message.reply_text(T.WELCOME_BACK.format(name=m["name"]), reply_markup=MENU)
    ctx.user_data["await_name"] = True
    await update.message.reply_text(T.ASK_NAME)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    actions = {T.BTN_SCHEDULE: show_schedule, T.BTN_SIGNUP: ask_day, T.BTN_MINE: show_mine, T.BTN_RENAME: ask_rename}
    if text in actions:
        ctx.user_data.pop("await_name", None)
        if m := await registered(update):
            await actions[text](update, ctx, m)
    elif ctx.user_data.get("await_name"):
        await set_name(update, ctx, " ".join(text.split()))
    else:
        await update.message.reply_text(T.USE_MENU, reply_markup=MENU)


async def set_name(update: Update, ctx, name):
    if not NAME_RE.fullmatch(name) or len(name) > 40:
        return await update.message.reply_text(T.BAD_NAME)
    ctx.user_data.pop("await_name", None)
    name = " ".join(w[:1].upper() + w[1:] for w in name.split())
    u = update.effective_user
    old = store.member(u.id)
    grid = store.grid(today())
    store.save_member(u.id, u.username, name)
    if old:
        changes = grid.rename_changes(old["name"], name)
        store.write(changes)
        store.log(u.id, name, f"зміна імені з «{old['name']}»")
        return await update.message.reply_text(T.RENAMED.format(name=name, n=len(changes)), reply_markup=MENU)
    store.log(u.id, name, "реєстрація")
    found = grid.of_person(name)
    extra = T.FOUND.format(items="\n".join("• " + describe(e, name) for e in found)) if found else ""
    await update.message.reply_text(T.REGISTERED.format(name=name) + extra, reply_markup=MENU)


async def ask_rename(update, ctx, m):
    ctx.user_data["await_name"] = True
    await update.message.reply_text(T.ASK_NEW_NAME.format(name=m["name"]))


async def show_schedule(update, ctx, m):
    t = today()
    grid = store.grid(t)
    lines = []
    for i in range(7):
        d = t + timedelta(i)
        low = [f"{s.start} ({n})" for s in grid.slots if (n := len(grid.people_on(d, s))) < MIN_PEOPLE]
        if low:
            lines.append(f"• {T.DAYS[d.weekday()]} {d:%d.%m}: " + ", ".join(low))
    caption = T.SCHEDULE_CAPTION + (T.NEED_PEOPLE.format(items="\n".join(lines)) if lines else T.ALL_GOOD)
    await update.effective_chat.send_photo(render(grid, t, MIN_PEOPLE), caption=caption[:1024],
                                           reply_markup=Kb([[Btn(T.BTN_SIGNUP, callback_data="signup")]]))


async def ask_day(update, ctx, m):
    await update.effective_chat.send_message(T.PICK_DAY, reply_markup=days_kb(store.grid(today())))


async def show_mine(update, ctx, m):
    grid = store.grid(today())
    mine = sorted(grid.of_person(m["name"]), key=lambda e: (e.weekday, e.slot.start))
    if not mine:
        return await update.effective_chat.send_message(
            T.MINE_NONE, reply_markup=Kb([[Btn(T.BTN_SIGNUP, callback_data="signup")]]))
    items = "\n".join("• " + describe(e, m["name"]) for e in mine)
    kb = [[Btn("❌ " + describe(e, m["name"]), callback_data=f"x:{e.row}:{e.col}")]
          for e in mine if same_person(e.name, m["name"])]
    await update.effective_chat.send_message(T.MINE.format(items=items), reply_markup=Kb(kb))


# ---------- кнопки під повідомленнями ----------

async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    m = await registered(update)
    if not m:
        return
    name, uid = m["name"], m["tg_id"]
    kind, *a = q.data.split(":")
    grid = store.grid(today())

    if kind == "signup":
        return await q.message.reply_text(T.PICK_DAY, reply_markup=days_kb(grid))
    if kind == "days":
        return await q.edit_message_text(T.PICK_DAY, reply_markup=days_kb(grid))

    if kind == "d":
        w = int(a[0])
        rows = [[Btn(f"{s.label} · вільно {len(grid.free_cells(w, s))}", callback_data=f"s:{w}:{s.key}")]
                for s in grid.slots]
        rows.append([Btn(T.BTN_BACK, callback_data="days")])
        return await q.edit_message_text(T.PICK_SLOT.format(day=T.DAYS_FULL[w]), reply_markup=Kb(rows))

    if kind == "s":
        w, s = int(a[0]), grid.slot_by_key(a[1])
        weekly = [e.name for e in grid.entries(w, s) if e.kind != "once"]
        opts = [[Btn(T.BTN_WEEKLY, callback_data=f"p:{w}:{s.key}")]]
        opts += [[Btn(f"1️⃣ Разово {d:%d.%m}", callback_data=f"o:{w}:{s.key}:{d:%Y%m%d}")]
                 for d in next_dates(w, s)]
        opts.append([Btn(T.BTN_BACK, callback_data=f"d:{w}")])
        text = T.PICK_TYPE.format(day=T.DAYS_FULL[w], slot=s.label, people=", ".join(weekly) or T.NOBODY)
        return await q.edit_message_text(text, reply_markup=Kb(opts))

    if kind in ("p", "o"):
        w, s = int(a[0]), grid.slot_by_key(a[1])
        if kind == "p":
            busy = any(same_person(e.name, name) for e in grid.entries(w, s) if e.kind != "once")
            text, done = name, T.DONE_WEEKLY.format(day=T.DAYS_FULL[w], slot=s.label)
        else:
            d = datetime.strptime(a[2], "%Y%m%d").date()
            busy = any(same_person(p, name) for p in grid.people_on(d, s))
            text, done = f"{name} {d:%d.%m}", T.DONE_ONCE.format(day=T.DAYS_FULL[w], date=f"{d:%d.%m}", slot=s.label)
        free = grid.free_cells(w, s)
        if busy or not free:
            return await q.edit_message_text(T.ALREADY if busy else T.FULL)
        store.write([(*free[0], text)])
        store.log(uid, name, "запис: " + re.sub(r"<[^>]+>|✅ Записано: ", "", done))
        return await q.edit_message_text(done)

    if kind in ("x", "X"):
        e = grid.entry_at(int(a[0]), int(a[1]))
        if not e or not same_person(e.name, name):
            return await q.edit_message_text(T.STALE)
        item = describe(e, name)
        if kind == "x":
            return await q.edit_message_text(T.CONFIRM_CANCEL.format(item=item), reply_markup=Kb([[
                Btn(T.BTN_YES_CANCEL, callback_data=f"X:{e.row}:{e.col}"), Btn(T.BTN_NO, callback_data="no")]]))
        # якщо когось вже домовились замінити - заміна лишається разовим записом
        store.write([(e.row, e.col, f"{e.sub} {e.date:%d.%m}" if e.kind == "replaced" else "")])
        store.log(uid, name, "скасування: " + item)
        return await q.edit_message_text(T.CANCELLED.format(item=item))

    if kind == "no":
        return await q.edit_message_text(T.KEPT)


# ---------- очищення ----------

def cleanup() -> int:
    changes = store.grid(today()).cleanup_changes()
    store.write(changes)
    if changes:
        store.log("", "бот", f"очищення минулих записів: {len(changes)}")
    return len(changes)


async def cleanup_cmd(update: Update, ctx):
    if await is_admin(ctx.bot, update.effective_user.id):
        await update.message.reply_text(T.CLEANUP_DONE.format(n=cleanup()))


async def cleanup_job(ctx):
    cleanup()


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    log.exception("Помилка", exc_info=ctx.error)
    if isinstance(update, Update) and update.effective_chat and update.effective_chat.type == "private":
        await update.effective_chat.send_message(T.ERROR)


async def post_init(app):
    await app.bot.set_my_commands([BotCommand("start", "Головне меню")])


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app = (Application.builder().token(os.environ["BOT_TOKEN"]).post_init(post_init)
           .defaults(Defaults(parse_mode=ParseMode.HTML, tzinfo=TZ)).build())
    private = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler(["start", "menu"], start, filters=private))
    app.add_handler(CommandHandler("cleanup", cleanup_cmd, filters=private))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)
    app.job_queue.run_daily(cleanup_job, time(0, 5, tzinfo=TZ))
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
