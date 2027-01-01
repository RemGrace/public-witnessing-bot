"""Telegram-бот запису на стенд. Запуск: python bot.py [шлях до .env]"""
import asyncio
from contextlib import suppress
from dataclasses import replace
import logging
import os
import re
import sys
import time as clock
import zlib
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
from telegram.error import BadRequest, NetworkError, RetryAfter, TelegramError  # noqa: E402
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes, PicklePersistence,  # noqa: E402
                          Defaults, MessageHandler, filters)

from texts import LANG, TEXTS, T, both, lang  # noqa: E402
from render import render  # noqa: E402
from sheet import TZ, Entry, SheetChanged, Store, name_key, same_person, today, with_sub  # noqa: E402
import weather as wx  # noqa: E402

GROUP_ID = int(os.environ["GROUP_ID"])
MIN_PEOPLE = int(os.environ.get("MIN_PEOPLE", 2))
TOPIC_REPLACE = int(os.environ.get("TOPIC_REPLACE") or 0) or None
TOPIC_SCHEDULE = int(os.environ.get("TOPIC_SCHEDULE") or 0) or None
TOPIC_TODAY = int(os.environ.get("TOPIC_TODAY") or 0) or TOPIC_REPLACE
SCHEDULE_POST = os.environ.get("SCHEDULE_POST", "")      # "mon,thu 18:00"; порожньо - вимкнено. Далі змінюють у боті
TODAY_POST = os.environ.get("TODAY_POST", "")            # "09:00"
REMIND_TIME = os.environ.get("REMIND_TIME", "")          # "19:00"
AUTO_REPLY = os.environ.get("AUTO_REPLY", "1") == "1"
WEATHER = os.environ.get("WEATHER", "")                  # "48.62,22.29" - місто стенду; порожньо - без прогнозу
TZ_NAME = os.environ.get("TZ_NAME", "Europe/Kyiv")
GROUP_LANG = os.environ.get("GROUP_LANG", "uk")              # мова повідомлень у групі: uk | ru
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{os.environ['SHEET_ID']}/edit"
NAME_RE = re.compile(r"[^\W\d_]+(?:[ '\-ʼ’][^\W\d_]+){1,3}")
ASK_RE = re.compile(r"замін|замен|напарник|хто може|кто может|хто зможе|кто сможет", re.I)

log = logging.getLogger("bot")
# ponytail: читання - з копії в пам'яті (мить), запис у Google синхронний ~0.4 с; asyncio.to_thread, якщо людей стане сотні одночасно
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


def set_lang(user, m=None, ctx=None):
    """Мова людини: з таблиці, інакше обрана до реєстрації, інакше мова Telegram."""
    code = (m or {}).get("lang") or (ctx.user_data.get("lang") if ctx else None) \
        or ("ru" if (user.language_code or "").startswith("ru") else "uk")
    LANG.set(code if code in TEXTS else "uk")


def mlang(mem) -> str:
    """Мова учасника для повідомлень, які надсилає не він сам (нагадування, заміни)."""
    return (mem or {}).get("lang") or GROUP_LANG


def lang_kb():
    other = "ru" if LANG.get() == "uk" else "uk"
    return Kb([[Btn(T.BTN_LANG, callback_data=f"lang:{other}")]])


def menu(admin=False):
    rows = [[T.BTN_SCHEDULE, T.BTN_SIGNUP], [T.BTN_MINE, T.BTN_SETTINGS]]
    return ReplyKeyboardMarkup(rows + ([[T.BTN_ADMIN]] if admin else []), resize_keyboard=True, is_persistent=True)


def crc(name):
    return zlib.crc32(" ".join(sorted(name_key(name))).encode()) % 100000


def ddmm(d):
    return f"{d:%d.%m}"


def describe(e: Entry, me: str) -> str:
    args = dict(day=T.DAYS_FULL[e.weekday], slot=e.slot.label, name=e.name, sub=e.sub,
                date=ddmm(e.date) if e.date else "")
    if e.kind == "replaced":
        return (T.ITEM_REPLACED if same_person(e.name, me) else T.ITEM_SUB).format(**args)
    return (T.ITEM_ONCE if e.kind == "once" else T.ITEM_WEEKLY).format(**args)


def short(e: Entry) -> str:
    return f"{T.DAYS[e.weekday]} {e.slot.start}" + (f" {ddmm(e.date)}" if e.kind == "once" else "")


# (днів до служіння, час): напередодні ввечері або вранці в день служіння
REMIND_OPTIONS = [(1, "18:00"), (1, "19:00"), (1, "20:00"), (1, "21:00"), (0, "08:00"), (0, "10:00"), (0, "12:00")]


def remind_of(m) -> set:
    """Коли людині нагадувати. В «Учасниках»: «напередодні 19:00, у день 08:00», «ні» - ніколи,
    порожньо - як для всіх (напередодні о REMIND_TIME)."""
    v = (m.get("remind") or "").strip()
    if v == "ні":
        return set()
    found = {(0 if k == "у день" else 1, t) for k, t in re.findall(r"(напередодні|у день) (\d\d:\d\d)", v)}
    return found or {(1, REMIND_TIME)}


def remind_value(opts) -> str:
    return ", ".join(("напередодні " if o[0] else "у день ") + o[1] for o in sorted(opts, reverse=True)) or "ні"


def when(opts) -> str:
    return T.AND.join((T.WHEN_EVE if o[0] else T.WHEN_DAY).format(time=o[1])
                      for o in sorted(opts, reverse=True)) or T.NO_REMIND


def remind_hint(m) -> str:
    """Коли прийде нагадування (або як його ввімкнути)."""
    if not REMIND_TIME:
        return ""
    return T.REMIND_HINT.format(when=when(remind_of(m))) if m["notify"] and remind_of(m) else T.REMIND_OFF_HINT


def remind_picker(m):
    """Два ряди: напередодні ввечері і в день служіння; у кожному - один час або нічого."""
    cur = remind_of(m)
    rows = [[Btn(("✅ " if o in cur else "🌙 " if o[0] else "☀️ ") + o[1],
                 callback_data=f"set:t:{o[0]}:{o[1].replace(':', '')}") for o in REMIND_OPTIONS if o[0] == days]
            for days in (1, 0)]
    return T.PICK_REMIND.format(when=when(cur)), Kb(rows + [[Btn(T.BTN_DONE, callback_data="set:back")]])


def asked_replacement(grid, weekday, slot, d, name) -> bool:
    """Людина сама попросила заміну на цю дату й годину."""
    return any(e.kind == "replaced" and e.date == d and same_person(e.name, name) for e in grid.entries(weekday, slot))


def ended(d, slot) -> bool:
    now = datetime.now(TZ)
    return d < now.date() or (d == now.date() and now.strftime("%H:%M") >= slot.end)


def next_dates(weekday, slot, n=4):
    now = datetime.now(TZ)
    first = now.date() + timedelta((weekday - now.weekday()) % 7)
    if first == now.date() and now.strftime("%H:%M") >= slot.end:
        first += timedelta(7)
    return [first + timedelta(7 * i) for i in range(n)]


def wx_kind(d, slot) -> str:
    """"rain" / "heat" / "" за прогнозом на дату й годину. Лише показуємо: виходити чи ні, кожен вирішує сам."""
    return wx.kind(wx.fetch(WEATHER, TZ_NAME), d, slot.start, slot.end)


def wx_out(ctx) -> dict:
    """(row, col, date) -> {"name", "mid", "html"}: хто не вийде через погоду. Лишається в розкладі, заміну не шукаємо."""
    return ctx.bot_data.setdefault("wx_out", {})


def wx_names(ctx, d) -> list:
    return [v["name"] for k, v in wx_out(ctx).items() if k[2] == d]


def days_kb(grid, prefix="d", back=None):
    btns = [Btn(T.DAYS_FULL[w], callback_data=f"{prefix}:{w}") for w in sorted(grid.days.values())]
    return Kb([btns[i:i + 3] for i in range(0, len(btns), 3)] + ([[Btn(T.BTN_BACK, callback_data=back)]] if back else []))


def bot_link(ctx, start):
    return f"https://t.me/{ctx.bot.username}?start={start}"


async def dm(bot, chat_id, text, kb=None):
    try:
        return await bot.send_message(chat_id, text, reply_markup=kb)
    except TelegramError as e:   # людина заблокувала бота або ще не писала йому
        log.info("DM %s не доставлено: %s", chat_id, e)


async def fresh(ctx, msg):
    """Нове меню з кнопками в особистих: у попереднього кнопки прибираємо, щоб старі не висіли."""
    old = ctx.user_data.get("menu")
    if old and old != (msg.chat_id, msg.message_id):
        with suppress(TelegramError):
            await ctx.bot.edit_message_reply_markup(*old, reply_markup=None)
    ctx.user_data["menu"] = (msg.chat_id, msg.message_id)
    return msg


async def to_group(bot, topic, text, kb=None, photo=None):
    if photo:
        return await bot.send_photo(GROUP_ID, photo, caption=text, reply_markup=kb, message_thread_id=topic)
    return await bot.send_message(GROUP_ID, text, reply_markup=kb, message_thread_id=topic)


# ---------- команди та меню ----------

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    m = store.member(u.id)
    set_lang(u, m, ctx)
    if not await is_member(ctx.bot, u.id):
        return await update.message.reply_text(T.NOT_MEMBER)
    if not m:
        ctx.user_data["await_name"] = True
        return await update.message.reply_text(T.ASK_NAME, reply_markup=lang_kb())
    admin = await is_admin(ctx.bot, u.id)
    await update.message.reply_text(T.WELCOME_BACK.format(name=m["name"]), reply_markup=menu(admin))
    if ctx.args and ctx.args[0] == "signup":
        await ask_day(update, ctx, m)
    elif ctx.args and ctx.args[0] == "mine":
        await show_mine(update, ctx, m)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    m = store.member(update.effective_user.id)
    set_lang(update.effective_user, m, ctx)
    actions = {t: fn for key, fn in (("BTN_SCHEDULE", show_schedule), ("BTN_SIGNUP", ask_day),
                                     ("BTN_MINE", show_mine), ("BTN_SETTINGS", show_settings),
                                     ("BTN_RENAME", ask_rename), ("BTN_ADMIN", show_admin)) for t in both(key)}
    if text in actions:
        ctx.user_data.pop("await_name", None)
        if not m:
            return await update.message.reply_text(T.NEED_START)
        await actions[text](update, ctx, m)
    elif ctx.user_data.get("await_name"):
        await set_name(update, ctx, " ".join(text.split()))
    elif not m:   # меню без реєстрації не працює
        await update.message.reply_text(T.NEED_START)
    else:
        await update.message.reply_text(T.USE_MENU, reply_markup=menu(await is_admin(ctx.bot, update.effective_user.id)))


async def set_name(update: Update, ctx, name):
    if not NAME_RE.fullmatch(name) or len(name) > 40:
        return await update.message.reply_text(T.BAD_NAME)
    ctx.user_data.pop("await_name", None)
    name = " ".join(w[:1].upper() + w[1:] for w in name.split())
    u = update.effective_user
    old = store.member(u.id)
    taken = store.find_member(name)
    if taken and taken["tg_id"] != u.id:   # інакше двоє керували б тими самими записами
        ctx.user_data["await_name"] = True
        return await update.message.reply_text(T.NAME_TAKEN)
    grid = store.grid(today())
    kb = menu(await is_admin(ctx.bot, u.id))
    if old:
        changes = grid.rename_changes(old["name"], name)
        store.write(changes)   # спершу розклад: якщо запис не вдасться, ім'я лишається старим і записи не губляться
        store.save_member(u.id, u.username, name, LANG.get())
        store.log(u.id, name, f"зміна імені з «{old['name']}»")
        return await update.message.reply_text(T.RENAMED.format(name=name, n=len(changes)), reply_markup=kb)
    if not grid.of_person(name) and (alike := alike_names(grid, name)):   # у таблиці «Саша», а людина пише «Олександр»
        ctx.user_data.update(await_name=True, typed=name)   # можна й просто написати ім'я ще раз
        return await update.message.reply_text(T.IS_IT_YOU.format(name=name), reply_markup=Kb(
            [[Btn(e.name, callback_data=f"i:{e.row}:{e.col}")] for e in alike] + [[Btn(T.BTN_NOT_ME, callback_data="i:no")]]))
    await register(update, ctx, u, name)


def alike_names(grid, name) -> list:
    return [e for e in grid.similar(name) if not store.find_member(e.name)][:5]


async def register(update, ctx, u, name):
    """Новий учасник. Якщо він уже є в розкладі - одразу його записи з кнопками."""
    store.save_member(u.id, u.username, name, LANG.get())
    store.log(u.id, name, "реєстрація")
    ctx.user_data.pop("await_name", None)
    ctx.user_data.pop("typed", None)
    found = store.grid(today()).of_person(name)
    await update.effective_chat.send_message(T.REGISTERED.format(name=name) + (T.FOUND if found else ""),
                                             reply_markup=menu(await is_admin(ctx.bot, u.id)))
    if found:
        await show_mine(update, ctx, {"name": name})


async def ask_rename(update, ctx, m):
    ctx.user_data["await_name"] = True
    await update.effective_chat.send_message(T.ASK_NEW_NAME.format(name=m["name"]))


async def show_settings(update, ctx, m):
    text = T.SETTINGS.format(name=m["name"], notify=T.NOTIFY_ON.format(when=when(remind_of(m))) if m["notify"] and REMIND_TIME else
                           T.NOTIFY_ON_ONLY if m["notify"] else T.NOTIFY_OFF, lang=T.LANG_NAME)
    kb = Kb([[Btn(T.BTN_RENAME, callback_data="set:rename")],
             [Btn(T.BTN_NOTIFY_OFF if m["notify"] else T.BTN_NOTIFY_ON,
                  callback_data=f"set:notify:{0 if m['notify'] else 1}")]]
            + ([[Btn(T.BTN_REMIND_TIME, callback_data="set:time")]] if m["notify"] and REMIND_TIME else [])
            + [[Btn(T.BTN_LANG, callback_data="set:lang")]])
    if update.callback_query:
        return await update.callback_query.edit_message_text(text, reply_markup=kb)
    await fresh(ctx, await update.effective_chat.send_message(text, reply_markup=kb))


_shot = {}   # останній знімок таблиці: {"key", "at", "png"}


async def schedule_image(grid, t) -> bytes:
    """Знімок самої таблиці; якщо Google не віддав - намальована картинка.
    Знімок - це мережевий запит на кілька секунд, тому в потоці і з кешем: розклад не змінився - та сама картинка."""
    key = (tuple(sorted(grid.cells.items())), tuple(sorted(grid.notes.items())))
    if _shot.get("key") == key and clock.time() - _shot["at"] < 600:   # 10 хв: оформлення таблиці теж могли змінити
        return _shot["png"]
    try:
        png = await asyncio.to_thread(store.snapshot, grid)
        _shot.update(key=key, at=clock.time(), png=png)
        return png
    except Exception:
        log.exception("Знімок таблиці не вдався, малюємо самі")
        return render(grid, t, MIN_PEOPLE)


def schedule_caption(grid, t, hint=""):
    lines = []
    for i in range(7):
        d = t + timedelta(i)
        low = [f"{s.start} ({n})" for s in grid.slots
               if not ended(d, s) and (n := len(grid.people_on(d, s))) < MIN_PEOPLE]
        if low and d.weekday() in grid.days.values():
            lines.append(f"• {T.DAYS[d.weekday()]} {ddmm(d)}: " + ", ".join(low))
    body = T.NEED_PEOPLE.format(items="\n".join(lines)) if lines else T.ALL_GOOD
    return (T.SCHEDULE_CAPTION + body + hint)[:1024]


async def show_schedule(update, ctx, m):
    t = today()
    grid = store.grid(t)
    await fresh(ctx, await update.effective_chat.send_photo(
        await schedule_image(grid, t), caption=schedule_caption(grid, t),
        reply_markup=Kb([[Btn(T.BTN_SIGNUP, callback_data="signup")]])))


async def ask_day(update, ctx, m):
    await fresh(ctx, await update.effective_chat.send_message(T.PICK_DAY, reply_markup=days_kb(store.grid(today()))))


def searching(ctx, e) -> list:
    """Дати, на які людина просила заміну і її ще не знайшли."""
    return sorted(k[2] for k, v in requests(ctx).items()
                  if k[:2] == (e.row, e.col) and v["state"] == "open" and not ended(k[2], e.slot))


def outs(ctx, e) -> list:
    """Дати, коли людина не вийде через погоду."""
    return sorted(k[2] for k in wx_out(ctx) if k[:2] == (e.row, e.col))


def status(ctx, e, me) -> str:
    """Опис запису і що з ним зараз: шукаємо заміну, не вийде через погоду."""
    found = searching(ctx, e) if same_person(e.name, me) else []
    return (describe(e, me) + (T.SEARCHING.format(dates=", ".join(map(ddmm, found))) if found else "")
            + "".join(T.WX_OUT_MINE.format(date=ddmm(d)) for d in outs(ctx, e)))


def mine_view(ctx, m):
    """«Мої записи»: список і по одній кнопці на запис. Що робити із записом - на наступному кроці."""
    grid = store.grid(today())
    # минулі разові записи ще до нічного очищення не показуємо
    def past(e):   # разовий запис чи моя заміна вже минули (постійний запис, де минула заміна, лишається)
        return e.date and ended(e.date, e.slot) and (e.kind == "once" or not same_person(e.name, m["name"]))
    live = [e for e in grid.of_person(m["name"]) if not past(e)]
    mine = sorted(live, key=lambda e: (
        e.date if e.kind == "once" or not same_person(e.name, m["name"]) else next_dates(e.weekday, e.slot, 1)[0],
        e.slot.start))
    if not mine:
        return T.MINE_NONE, Kb([[Btn(T.BTN_SIGNUP, callback_data="signup")]])
    def button(e):
        if not same_person(e.name, m["name"]):   # я когось замінюю - одразу питаємо, чи відмовитись
            return Btn(T.ITEM_BTN_SUB.format(short=f"{short(e)} {ddmm(e.date)}"), callback_data=f"x:{e.row}:{e.col}")
        if e.kind == "once":   # разовий запис можна лише скасувати - одразу питаємо
            return Btn(T.ITEM_BTN_ONCE.format(short=short(e)), callback_data=f"x:{e.row}:{e.col}")
        return Btn(T.ITEM_BTN_WEEKLY.format(short=short(e)), callback_data=f"e:{e.row}:{e.col}")
    items = "\n".join("• " + status(ctx, e, m["name"]) for e in mine)
    return T.MINE.format(items=items), Kb([[button(e)] for e in mine])


async def show_mine(update, ctx, m):
    text, kb = mine_view(ctx, m)
    await fresh(ctx, await update.effective_chat.send_message(text, reply_markup=kb))


def entry_view(ctx, e, me):
    """Постійний запис: не прийду один раз / більше не стоятиму, і що можна повернути назад."""
    kb = [[Btn(T.BTN_NOT_COMING, callback_data=f"w:{e.row}:{e.col}")],
          [Btn(T.BTN_UNSUB, callback_data=f"x:{e.row}:{e.col}")]]
    for d in searching(ctx, e):   # передумав, поки заміну ніхто не взяв - вийду сам
        kb.append([Btn(T.BTN_WITHDRAW.format(date=ddmm(d)), callback_data=f"u:{e.row}:{e.col}:{d:%Y%m%d}")])
    for d in outs(ctx, e):   # передумав - все ж вийду в погоду
        kb.append([Btn(T.BTN_WX_BACK.format(date=f"{ddmm(d)} {e.slot.start}"),
                       callback_data=f"G:{e.row}:{e.col}:{d:%Y%m%d}")])
    kb.append([Btn(T.BTN_BACK, callback_data="mine")])
    return T.ENTRY.format(item=status(ctx, e, me)), Kb(kb)


async def show_admin(update, ctx, m):
    if not await is_admin(ctx.bot, m["tg_id"]):
        return await update.effective_chat.send_message(T.USE_MENU)
    await fresh(ctx, await update.effective_chat.send_message(admin_text(ctx), reply_markup=admin_kb()))


def admin_text(ctx):
    return T.ADMIN.format(today=post_when(ctx, "today_post"), schedule=post_when(ctx, "schedule_post"))


def admin_kb():   # по одній у ряд: на вузькому телефоні Telegram обрізає довгі назви
    return Kb([[Btn(T.BTN_ADMIN_REPLACE, callback_data="ad:repl")],
               [Btn(T.BTN_POST_SCHEDULE, callback_data="ad:post")], [Btn(T.BTN_POST_TODAY, callback_data="ad:today")],
               [Btn(T.BTN_SCHEDULE_CFG, callback_data="ad:sc")], [Btn(T.BTN_TODAY_CFG, callback_data="ad:tc")],
               [Btn(T.BTN_SHEET, url=SHEET_URL)]])


WD = {x: i for i, x in enumerate("mon tue wed thu fri sat sun".split())}
_days, _, _at = SCHEDULE_POST.partition(" ")
# два пости в групу за розкладом. Налаштування з файлу - лише початкові; далі дні й час задають відповідальні в боті
POSTS = {   # ключ у bot_data -> (вид кнопки, початкові дні, початковий час, можливі години)
    "today_post": ("t", list(range(7)) if TODAY_POST else [], TODAY_POST or "09:00", {"08:00", "09:00", "10:00", "11:00", "12:00"}),
    "schedule_post": ("s", [WD[x] for x in _days.split(",") if x], _at or "18:00", {"09:00", "12:00", "18:00", "19:00", "20:00"}),
}


def post_times(key) -> list:
    return sorted(POSTS[key][3] | {POSTS[key][2]})


def post_cfg(ctx, key) -> dict:
    """Коли публікувати: дні тижня (0 = Пн; порожньо - вимкнено) і час."""
    return ctx.bot_data.setdefault(key, {"days": list(POSTS[key][1]), "time": POSTS[key][2]})


def post_when(ctx, key) -> str:
    c = post_cfg(ctx, key)
    return T.POST_ON.format(days=", ".join(T.DAYS[w] for w in sorted(c["days"])), time=c["time"]) if c["days"] else T.POST_OFF


def post_panel(ctx, key):
    c, k = post_cfg(ctx, key), POSTS[key][0]
    def day(w):
        return Btn(("✅" if w in c["days"] else "") + T.DAYS[w], callback_data=f"ad:{k}d:{w}")
    at = [Btn(("✅" if t == c["time"] else "") + t, callback_data=f"ad:{k}t:{t.replace(':', '')}") for t in post_times(key)]
    kb = [[day(w) for w in range(4)], [day(w) for w in range(4, 7)], *(at[i:i + 3] for i in range(0, len(at), 3))]
    if c["days"]:
        kb.append([Btn(T.BTN_POST_OFF, callback_data=f"ad:{k}o")])
    kb.append([Btn(T.BTN_DONE, callback_data="ad:menu")])
    text = T.TODAY_CFG if key == "today_post" else T.SCHEDULE_CFG
    return text.format(min=MIN_PEOPLE) + T.POST_CFG.format(now=post_when(ctx, key)), Kb(kb)


# ---------- заміни ----------

def requests(ctx) -> dict:
    """(row, col, date) -> {"mid", "html", "state": open|found} - повідомлення із запитами в групі."""
    return ctx.bot_data.setdefault("requests", {})


async def close_requests(ctx, match):
    """Запис скасовано: відкриті запити на заміну закреслюємо, кнопку прибираємо."""
    for key in [k for k, v in requests(ctx).items() if match(k) and v["state"] == "open"]:
        r = requests(ctx).pop(key)
        with lang(GROUP_LANG), suppress(TelegramError):
            await ctx.bot.edit_message_text(f"<s>{r['html']}</s>\n\n{T.REPLACE_STALE_MARK}", chat_id=GROUP_ID,
                                            message_id=r["mid"], reply_markup=None)


def freed_posts(ctx) -> dict:
    """message_id -> (date, slot key, html) - відкриті повідомлення «Звільнилось місце» в групі."""
    return ctx.bot_data.setdefault("freed", {})


async def close_past(ctx):
    """Зміна минула: у повідомленнях групи про неї прибираємо кнопку. Telegram не відповів - спробуємо за хвилину."""
    live = [k for k, v in requests(ctx).items() if v["state"] == "open"]
    post = ctx.bot_data.get("today_live")   # останній пост «Сьогодні»: {"d", "mid", "slots": години з кнопками}
    if not (live or freed_posts(ctx) or post):
        return
    grid = store.grid(today())
    slots = {s.key: s for s in grid.slots}

    def past(d, slot):   # години в таблиці вже немає - чекаємо кінця дня
        return ended(d, slot) if slot else d < today()

    async def edit(call) -> bool:
        try:
            await call
        except BadRequest:   # повідомлення видалили або воно вже таке
            pass
        except (NetworkError, RetryAfter) as e:
            log.info("Минуле повідомлення в групі не закрито, повторимо: %s", e)
            return False
        return True

    def strike(mid, html):
        return edit(ctx.bot.edit_message_text(f"<s>{html}</s>\n\n{T.REPLACE_PAST_MARK}", chat_id=GROUP_ID,
                                              message_id=mid, reply_markup=None))

    with lang(GROUP_LANG):
        for k in live:
            r = requests(ctx).get(k)
            if r and r["state"] == "open" and past(k[2], next((s for s in grid.slots if k[0] in s.rows), None)) \
                    and await strike(r["mid"], r["html"]) and requests(ctx).get(k) is r:
                requests(ctx).pop(k)
        for mid, (d, key, html) in list(freed_posts(ctx).items()):
            if past(d, slots.get(key)) and await strike(mid, html):
                freed_posts(ctx).pop(mid, None)
        if post and any(past(post["d"], slots.get(k)) for k in post["slots"]):
            kb = today_message(grid, post["d"], wx_names(ctx, post["d"]))[1] if post["d"] == today() else None
            if await edit(ctx.bot.edit_message_reply_markup(GROUP_ID, post["mid"], reply_markup=kb)):
                track_today(ctx, post["d"], post["mid"], kb)


def track_today(ctx, d, mid, kb):
    """Запам'ятати, які години ще мають кнопки під постом «Сьогодні»."""
    slots = [b.callback_data.split(":", 2)[2] for row in kb.inline_keyboard for b in row] if kb else []
    ctx.bot_data["today_live"] = {"d": d, "mid": mid, "slots": slots} if slots else None


async def post_replacement(ctx, e: Entry, d, requester_id) -> bool:
    key = (e.row, e.col, d)
    if requests(ctx).get(key, {}).get("state") == "open":
        return False
    def request():   # текст і кнопка мовою поточного контексту
        text = T.REPLACE_REQUEST.format(day=T.DAYS_FULL[e.weekday], date=ddmm(d), slot=e.slot.label, name=e.name)
        data = f"r:{e.row}:{e.col}:{d:%Y%m%d}:{crc(e.name)}:{gm.message_id if gm else 0}:{requester_id}"
        return text, Kb([[Btn(T.BTN_CAN_REPLACE, callback_data=data)]])

    gm = None
    with lang(GROUP_LANG):   # лише в групу: розсилка всім в особисті - це спам
        text = request()[0]
        gm = await to_group(ctx.bot, TOPIC_REPLACE, text)
        await gm.edit_reply_markup(request()[1])
    requests(ctx)[key] = {"mid": gm.message_id, "html": text.split("\n\n")[0], "state": "open"}
    return True


async def mark_stale(bot, msg, mark="REPLACE_STALE_MARK"):
    """Дописати до повідомлення із запитом, що він застарів, і прибрати кнопку."""
    if not msg or not getattr(msg, "text", None):   # дуже старе повідомлення Telegram віддає без тексту
        return
    with lang(GROUP_LANG if msg.chat.id == GROUP_ID else LANG.get()), suppress(TelegramError):
        await msg.edit_text(f"<s>{msg.text_html}</s>\n\n{getattr(T, mark)}", reply_markup=None)


async def can_replace(update: Update, ctx, a, m):
    q = update.callback_query
    row, col, ds, c, req = int(a[0]), int(a[1]), a[2], int(a[3]), int(a[5])
    grid = store.grid(today())
    e, d = grid.entry_at(row, col), datetime.strptime(ds, "%Y%m%d").date()
    r = requests(ctx).get((row, col, d))
    gmid = r["mid"] if r else 0   # повідомлення в групі - з нашого обліку, а не з даних кнопки
    if e and ended(d, e.slot):   # зміна вже минула - замінювати нічого
        await q.answer(T.REPLACE_PAST, show_alert=True)
        requests(ctx).pop((row, col, d), None)
        return await mark_stale(ctx.bot, q.message, "REPLACE_PAST_MARK")
    # та сама людина в клітинці: ім'я не змінилось або власник запиту просто перейменувався
    same = e and (crc(e.name) == c or bool((rm := store.member(req)) and same_person(rm["name"], e.name)))
    if same and e.kind == "replaced" and e.date == d:
        return await q.answer(T.REPLACE_TAKEN, show_alert=True)
    if same and e.kind == "replaced" and not ended(e.date, e.slot):   # клітинка вміщує одну заміну: не затираємо її
        return await q.answer(T.REPLACE_BUSY.format(date=ddmm(e.date)), show_alert=True)
    if not same or e.person_on(d) != e.name or not r or r["state"] != "open":
        # запис перейменували, скасували чи змінили або запиту в нас немає - застарів: прибираємо кнопку
        await q.answer(T.REPLACE_STALE, show_alert=True)
        if r and r["state"] == "open":
            requests(ctx).pop((row, col, d))
        return await mark_stale(ctx.bot, q.message)
    if same_person(e.name, m["name"]):
        return await q.answer(T.REPLACE_SELF, show_alert=True)
    if any(same_person(p, m["name"]) for p in grid.people_on(d, e.slot)):
        return await q.answer(T.ALREADY, show_alert=True)
    store.write([with_sub(e, d, m["name"])])
    store.log(m["tg_id"], m["name"], f"заміна за {e.name}: {ddmm(d)} {e.slot.label}")
    def args():
        return dict(day=T.DAYS_FULL[e.weekday], date=ddmm(d), slot=e.slot.label, name=e.name, sub=m["name"])
    # у таблиці вже записано: далі кожен крок окремо, щоб збій Telegram в одному не обірвав решту
    requests(ctx)[(row, col, d)] = {"mid": gmid, "html": "", "state": "found"}
    wx_out(ctx).pop((row, col, d), None)   # «не вийду через погоду» стосувалось власника, а не того, хто замінює
    with suppress(TelegramError):
        await q.answer("✅")
    with lang(GROUP_LANG), suppress(TelegramError):
        await ctx.bot.edit_message_text(T.REPLACE_DONE_GROUP.format(**args()), chat_id=GROUP_ID, message_id=gmid)
    await dm(ctx.bot, m["tg_id"], T.REPLACE_DONE_SUB.format(**args()))
    members = {x["tg_id"]: x for x in store.members()}
    owner = next((x for x in members.values() if same_person(x["name"], e.name)), None)
    for uid in {req, owner["tg_id"] if owner else req} - {m["tg_id"], 0}:
        with lang(mlang(members.get(uid))):
            mine = owner and uid == owner["tg_id"]   # інакше запит подав відповідальний за іншу людину
            await dm(ctx.bot, uid, (T.REPLACE_DONE_REQUESTER if mine else T.REPLACE_DONE_ADMIN).format(**args()))


# ---------- «сьогодні» ----------

def today_message(grid, d, out=()):
    """out - хто не вийде через погоду: показуємо поруч з іменем, людей на цю годину не шукаємо."""
    lines, kb, icons, low = [], [], set(), False
    for s in grid.slots:
        if ended(d, s):
            continue
        people = grid.people_on(d, s)
        need = MIN_PEOPLE - len(people)
        names = ", ".join(p + (T.WX_OUT_TODAY if any(same_person(p, o) for o in out) else "")
                          for p in people) or T.NOBODY
        w = wx_kind(d, s)
        if w:   # за прогнозом дощ чи спека: лише показуємо, нікого не кличемо
            icons.add(w)
            lines.append(T.TODAY_LINE_WX.format(icon=T.WX[w], slot=s.label, people=names))
            low = low or need > 0
        elif need > 0:
            low = True
            lines.append(T.TODAY_LINE_LOW.format(slot=s.label, people=names, n=need))
            if grid.free_cells(d.weekday(), s):
                kb.append([Btn(T.BTN_TODAY.format(slot=s.label), callback_data=f"t:{d:%Y%m%d}:{s.key}")])
        else:
            lines.append(T.TODAY_LINE_OK.format(slot=s.label, people=names))
    if not lines:
        return None, None, False
    text = T.TODAY_POST.format(day=T.DAYS_FULL[d.weekday()], date=ddmm(d), items="\n".join(lines))
    text += T.TODAY_FOOTER if kb else "" if low else T.TODAY_ALL_GOOD
    if icons:
        text += "\n\n" + "\n".join(T.WX_LEGEND[w] for w in sorted(icons))
    return text, Kb(kb) if kb else None, bool(kb)


async def post_today(ctx, force=False):
    d = today()
    grid = store.grid(d)
    if d.weekday() not in grid.days.values():
        return None
    with lang(GROUP_LANG):
        text, kb, needed = today_message(grid, d, wx_names(ctx, d))
        if text and (needed or force):
            msg = await to_group(ctx.bot, TOPIC_TODAY, text, kb)
            track_today(ctx, d, msg.message_id, kb)
            return msg


async def post_freed(ctx, e):
    """Запис скасували на сьогодні чи завтра і на цю годину бракує людей: кажемо в групі.
    За прогнозом дощ чи спека - мовчимо: тоді часто не виходять, і кликати інших не треба."""
    if e.kind == "replaced":   # клітинка лишається за тим, хто замінює
        return
    d = e.date if e.kind == "once" else next_dates(e.weekday, e.slot, 1)[0]
    if (d - today()).days not in (0, 1) or ended(d, e.slot) or wx_kind(d, e.slot):
        return
    grid = store.grid(today())
    need = MIN_PEOPLE - len(grid.people_on(d, e.slot))
    if need <= 0 or not grid.free_cells(d.weekday(), e.slot):
        return
    with lang(GROUP_LANG):
        kb = Kb([[Btn(T.BTN_TODAY.format(slot=e.slot.label), callback_data=f"f:{d:%Y%m%d}:{e.slot.key}")]])
        text = T.FREED.format(day=T.DAYS_FULL[d.weekday()], date=ddmm(d), slot=e.slot.label, n=need)
        msg = await to_group(ctx.bot, TOPIC_REPLACE, text, kb)
        freed_posts(ctx)[msg.message_id] = (d, e.slot.key, text.split("\n\n")[0])


async def today_signup(update: Update, ctx, a, m, freed=False):
    """«Можу» під постом «Сьогодні» (лише сьогодні) або під «Звільнилось місце» (сьогодні чи завтра)."""
    q = update.callback_query
    d = datetime.strptime(a[0], "%Y%m%d").date()
    grid = store.grid(today())
    s = grid.slot_by_key(a[1])
    if (d - today()).days not in ((0, 1) if freed else (0,)) or ended(d, s):
        return await q.answer(T.STALE, show_alert=True)
    args = dict(day=T.DAYS_FULL[d.weekday()], date=ddmm(d), slot=s.label)
    async def refresh(g):   # оновити повідомлення в групі
        with lang(GROUP_LANG):
            if not freed:
                text, kb, _ = today_message(g, d, wx_names(ctx, d))
                return await q.edit_message_text(text, reply_markup=kb)
            people = g.people_on(d, s)
            need = MIN_PEOPLE - len(people)
            text, kb = ((T.FREED.format(n=need, **args), q.message.reply_markup) if need > 0 else
                        (T.FREED_DONE.format(names=", ".join(people), **args), None))
            if kb:
                freed_posts(ctx)[q.message.message_id] = (d, s.key, text.split("\n\n")[0])
            else:   # людей вистачає - закривати вже нічого
                freed_posts(ctx).pop(q.message.message_id, None)
            await q.edit_message_text(text, reply_markup=kb)
    if any(same_person(p, m["name"]) for p in grid.people_on(d, s)):
        return await q.answer(T.ALREADY, show_alert=True)
    if freed and len(grid.people_on(d, s)) >= MIN_PEOPLE:
        await q.answer(T.FREED_ENOUGH, show_alert=True)
        return await refresh(grid)
    if asked_replacement(grid, d.weekday(), s, d, m["name"]):
        return await q.answer(T.ASKED_REPLACE, show_alert=True)
    free = grid.free_cells(d.weekday(), s)
    if not free:
        return await q.answer(T.FULL, show_alert=True)
    store.write([(*free[0], f"{m['name']} {ddmm(d)}")])
    store.log(m["tg_id"], m["name"], f"запис на {ddmm(d)}: {s.label}")
    with suppress(TelegramError):   # у таблиці вже записано - пост оновлюємо в будь-якому разі
        await q.answer(T.SIGNED_ON.format(**args) if freed else T.TODAY_DONE.format(slot=s.label), show_alert=True)
    await refresh(store.grid(today()))


# ---------- кнопки під повідомленнями ----------
# callback_data = "вид:аргументи". Кожен вид кнопки - окрема функція, зареєстрована через @button.

BUTTONS = {}   # вид -> (функція, де дозволена, чи потрібна реєстрація)


def button(*kinds, anywhere=False, registered=True):
    """anywhere - кнопка живе і в групі (сама відповідає на натискання); решта - лише в особистих."""
    def deco(fn):
        for k in kinds:
            BUTTONS[k] = (fn, anywhere, registered)
        return fn
    return deco


def under(q) -> bool:
    """Кнопка справді є під цим повідомленням (а не надіслана зміненим клієнтом)."""
    kb = getattr(q.message, "reply_markup", None)
    return not kb or any(b.callback_data == q.data for row in kb.inline_keyboard for b in row)


def as_date(s):
    return datetime.strptime(s, "%Y%m%d").date()


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    kind, *a = q.data.split(":")
    set_lang(q.from_user, None, ctx)
    fn, anywhere, registered = BUTTONS.get(kind, (None, False, False))
    private = q.message and q.message.chat.type == "private"
    if not fn or not under(q) or not (anywhere or private):
        return await q.answer()
    m = store.member(q.from_user.id)
    set_lang(q.from_user, m, ctx)
    if registered and not m:
        if anywhere:
            return await q.answer(T.NOT_REGISTERED_ALERT.format(bot=ctx.bot.username), show_alert=True)
        await q.answer()
        return await update.effective_chat.send_message(T.NEED_START)
    if not anywhere:
        await q.answer()
    try:
        await fn(update, ctx, a, m)
    except (ValueError, IndexError):   # зіпсовані дані кнопки або години в таблиці змінили
        log.warning("Кнопка %r від %s не розібрана", q.data, q.from_user.id)
        if anywhere:
            with suppress(TelegramError):
                return await q.answer(T.STALE, show_alert=True)
        await update.effective_chat.send_message(T.STALE)


@button("lang", registered=False)
async def b_lang(update, ctx, a, m):   # вибір мови ще до реєстрації
    ctx.user_data["lang"] = a[0] if a[0] in TEXTS else "uk"
    set_lang(update.callback_query.from_user, m, ctx)
    await update.callback_query.edit_message_text(T.ASK_NAME, reply_markup=lang_kb())


@button("i", registered=False)
async def b_is_it_you(update, ctx, a, m):   # «Це ви?» при реєстрації: i:рядок:стовпець або i:no
    q, typed = update.callback_query, ctx.user_data.get("typed")
    if m or not typed:
        return await q.edit_message_text(T.STALE)
    name = typed
    if a[0] != "no":   # лише з тих імен, які ми самі й запропонували
        cell = int(a[0]), int(a[1])
        name = next((e.name for e in alike_names(store.grid(today()), typed) if (e.row, e.col) == cell), None)
    if not name:
        return await q.edit_message_text(T.STALE)
    if store.find_member(name):
        return await q.edit_message_text(T.NAME_TAKEN)
    await q.edit_message_text(f"✅ {name}")
    await register(update, ctx, q.from_user, name)


@button("r", anywhere=True)
async def b_replace(update, ctx, a, m):
    await can_replace(update, ctx, a, m)


@button("t", "f", anywhere=True)
async def b_today(update, ctx, a, m):
    await today_signup(update, ctx, a, m, freed=update.callback_query.data.startswith("f"))


# --- запис ---

@button("signup")
async def b_signup(update, ctx, a, m):
    q = update.callback_query
    await fresh(ctx, await q.message.reply_text(T.PICK_DAY, reply_markup=days_kb(store.grid(today()))))


@button("days")
async def b_days(update, ctx, a, m):
    await update.callback_query.edit_message_text(T.PICK_DAY, reply_markup=days_kb(store.grid(today())))


@button("d")
async def b_day(update, ctx, a, m):
    grid, w = store.grid(today()), int(a[0])
    grid.col_of(w)
    rows = [[Btn(T.SLOT_FREE.format(slot=s.label, n=len(grid.free_cells(w, s))), callback_data=f"s:{w}:{s.key}")]
            for s in grid.slots]
    rows.append([Btn(T.BTN_BACK, callback_data="days")])
    await update.callback_query.edit_message_text(T.PICK_SLOT.format(day=T.DAYS_FULL[w]), reply_markup=Kb(rows))


@button("s")
async def b_slot(update, ctx, a, m):
    grid = store.grid(today())
    w, s = int(a[0]), grid.slot_by_key(a[1])
    weekly = [e.name for e in grid.entries(w, s) if e.kind != "once"]
    opts = [[Btn(T.BTN_WEEKLY, callback_data=f"p:{w}:{s.key}")]]
    # разово - лише на найближчу дату: клітинка одна, кілька тижнів наперед у неї не вмістити
    d = next_dates(w, s, 1)[0]
    opts.append([Btn(T.BTN_ONCE.format(date=ddmm(d)), callback_data=f"o:{w}:{s.key}:{d:%Y%m%d}")])
    opts.append([Btn(T.BTN_BACK, callback_data=f"d:{w}")])
    text = T.PICK_TYPE.format(day=T.DAYS_FULL[w], slot=s.label, people=", ".join(weekly) or T.NOBODY)
    await update.callback_query.edit_message_text(text, reply_markup=Kb(opts))


@button("p", "o")
async def b_write(update, ctx, a, m):   # p - щотижня, o - разово
    q, grid, name = update.callback_query, store.grid(today()), m["name"]
    w, s = int(a[0]), grid.slot_by_key(a[1])
    if q.data.startswith("p"):
        busy = any(same_person(e.name, name) for e in grid.entries(w, s) if e.kind != "once")
        text, done = name, T.DONE_WEEKLY.format(day=T.DAYS_FULL[w], slot=s.label)
    else:
        d = as_date(a[2])
        if d != next_dates(w, s, 1)[0]:
            return await q.edit_message_text(T.STALE)
        if asked_replacement(grid, w, s, d, name):
            return await q.edit_message_text(T.ASKED_REPLACE)
        busy = any(same_person(p, name) for p in grid.people_on(d, s))
        text, done = f"{name} {ddmm(d)}", T.DONE_ONCE.format(day=T.DAYS_FULL[w], date=ddmm(d), slot=s.label)
    free = grid.free_cells(w, s)
    if busy or not free:
        return await q.edit_message_text(T.ALREADY if busy else T.FULL)
    store.write([(*free[0], text)])
    store.log(m["tg_id"], name, "запис: " + re.sub(r"<[^>]+>|✅ Записано: ", "", done))
    await q.edit_message_text(done + remind_hint(m))


# --- мої записи ---

def my_entry(a, name, sub=False):
    """Запис у клітинці з кнопки, якщо він досі цієї людини (sub - або вона там когось замінює)."""
    e = store.grid(today()).entry_at(int(a[0]), int(a[1]))
    if e and (same_person(e.name, name) or (sub and e.kind == "replaced" and same_person(e.sub, name))):
        return e


@button("mine")
async def b_mine(update, ctx, a, m):
    text, kb = mine_view(ctx, m)
    await update.callback_query.edit_message_text(text, reply_markup=kb)


@button("no")
async def b_no(update, ctx, a, m):
    await update.callback_query.edit_message_text(T.KEPT)


@button("e")
async def b_entry(update, ctx, a, m):   # постійний запис: що робимо
    e = my_entry(a, m["name"])
    if not e or e.kind == "once":
        return await update.callback_query.edit_message_text(T.STALE)
    text, kb = entry_view(ctx, e, m["name"])
    await update.callback_query.edit_message_text(text, reply_markup=kb)


@button("x")
async def b_cancel_ask(update, ctx, a, m):
    e = my_entry(a, m["name"], sub=True)
    if not e:
        return await update.callback_query.edit_message_text(T.STALE)
    await update.callback_query.edit_message_text(T.CONFIRM_CANCEL.format(item=describe(e, m["name"])), reply_markup=Kb([[
        Btn(T.BTN_YES_CANCEL, callback_data=f"X:{e.row}:{e.col}"), Btn(T.BTN_NO, callback_data="no")]]))


@button("X")
async def b_cancel(update, ctx, a, m):
    q, name, uid = update.callback_query, m["name"], m["tg_id"]
    e = my_entry(a, name, sub=True)
    if not e:
        return await q.edit_message_text(T.STALE)
    item = describe(e, name)
    if not same_person(e.name, name):   # відмова від заміни: клітинка знову постійного учасника, запит - знову в групу
        if ended(e.date, e.slot):
            return await q.edit_message_text(T.STALE)
        store.write([(e.row, e.col, e.name)])
        store.log(uid, name, "відмова від заміни: " + item)
        wx_out(ctx).pop((e.row, e.col, e.date), None)
        await q.edit_message_text(T.SUB_CANCELLED.format(item=item))
        owner = next((x for x in store.members() if same_person(x["name"], e.name)), None)
        if owner:   # спершу власник: він має дізнатися, навіть якщо група зараз недоступна
            with lang(mlang(owner)):
                await dm(ctx.bot, owner["tg_id"], T.SUB_CANCELLED_OWNER.format(
                    day=T.DAYS_FULL[e.weekday], date=ddmm(e.date), slot=e.slot.label))
        old = requests(ctx).pop((e.row, e.col, e.date), None)
        if old:
            with suppress(TelegramError):
                await ctx.bot.delete_message(GROUP_ID, old["mid"])
        return await post_replacement(ctx, replace(e, kind="weekly", date=None, sub=""), e.date,
                                      owner["tg_id"] if owner else uid)
    # якщо когось вже домовились замінити - заміна лишається разовим записом
    store.write([(e.row, e.col, f"{e.sub} {ddmm(e.date)}" if e.kind == "replaced" else "")])
    store.log(uid, name, "скасування: " + item)
    await close_requests(ctx, lambda k: k[:2] == (e.row, e.col))
    for k in [k for k in wx_out(ctx) if k[:2] == (e.row, e.col)]:   # людини в клітинці вже немає
        wx_out(ctx).pop(k)
    await q.edit_message_text(T.CANCELLED.format(item=item))
    await post_freed(ctx, e)


@button("g", "G")
async def b_weather(update, ctx, a, m):
    """Не вийду через погоду (g) / все ж вийду (G): людина лишається в розкладі, заміну не шукаємо."""
    q, name, uid = update.callback_query, m["name"], m["tg_id"]
    e, d = store.grid(today()).entry_at(int(a[0]), int(a[1])), as_date(a[2])
    if (not e or not same_person(e.person_on(d) or "", name) or ended(d, e.slot)
            or d.weekday() != e.weekday or (d - today()).days not in (0, 1)):
        return await q.edit_message_text(T.STALE)
    key = (e.row, e.col, d)
    args = dict(day=T.DAYS_FULL[d.weekday()], date=ddmm(d), slot=e.slot.label, name=name)
    if q.data.startswith("g"):
        if key not in wx_out(ctx):
            with lang(GROUP_LANG):   # день - мовою групи, не того, хто натиснув
                gm = await to_group(ctx.bot, TOPIC_REPLACE,
                                    T.WX_OUT_GROUP.format(**{**args, "day": T.DAYS_FULL[d.weekday()]}))
            wx_out(ctx)[key] = {"name": name, "mid": gm.message_id, "html": gm.text_html}
            store.log(uid, name, f"не вийде через погоду: {ddmm(d)} {e.slot.label}")
        back = Btn(T.BTN_WX_BACK.format(date=f"{ddmm(d)} {e.slot.start}"), callback_data=f"G:{e.row}:{e.col}:{d:%Y%m%d}")
        return await q.edit_message_text(T.WX_OUT_DONE.format(**args), reply_markup=Kb([[back]]))
    r = wx_out(ctx).pop(key, None)
    if r:
        with lang(GROUP_LANG), suppress(TelegramError):
            await ctx.bot.edit_message_text(f"<s>{r['html']}</s>\n\n{T.WX_BACK_MARK}", chat_id=GROUP_ID,
                                            message_id=r["mid"])
        store.log(uid, name, f"все ж вийде: {ddmm(d)} {e.slot.label}")
    await q.edit_message_text(T.WX_BACK_DONE.format(**args))


# --- заміна ---

@button("w")
async def b_replace_dates(update, ctx, a, m):
    """«Не прийду»: вибір дати. Власник далі вирішує, чи шукати заміну; відповідальний - підтверджує запит."""
    q, name = update.callback_query, m["name"]
    e = store.grid(today()).entry_at(int(a[0]), int(a[1]))
    own = e and same_person(e.name, name)
    if not e or not (own or await is_admin(ctx.bot, m["tg_id"])) or e.kind == "once":   # разовий запис лише скасовують
        return await q.edit_message_text(T.STALE)
    back = [Btn(T.BTN_BACK, callback_data=f"e:{e.row}:{e.col}" if own else f"ad:s:{e.weekday}:{e.slot.key}")]
    if e.kind == "replaced":
        return await q.edit_message_text(T.REPLACE_BUSY.format(date=ddmm(e.date)), reply_markup=Kb([back]))
    if not own and (open_ := searching(ctx, e)):   # одну заміну вже шукаємо: можна скасувати, якщо помилились
        return await q.edit_message_text(T.ADMIN_SEARCHING.format(name=e.name, date=ddmm(open_[0])), reply_markup=Kb(
            [[Btn(T.BTN_CANCEL_REQUEST, callback_data=f"u:{e.row}:{e.col}:{open_[0]:%Y%m%d}")], back]))
    kb = [[Btn(f"{T.DAYS[d.weekday()]} {ddmm(d)}", callback_data=f"{'k' if own else 'Q'}:{e.row}:{e.col}:{d:%Y%m%d}")]
          for d in next_dates(e.weekday, e.slot) if e.person_on(d)]
    args = dict(day=T.DAYS_FULL[e.weekday], slot=e.slot.label, name=e.name)
    await q.edit_message_text((T.PICK_NOT_COMING_DATE if own else T.PICK_REPLACE_DATE).format(**args), reply_markup=Kb([*kb, back]))


@button("Q")
async def b_request_ask(update, ctx, a, m):   # відповідальний: запит побачить уся група - спершу питаємо
    q = update.callback_query
    e, d = store.grid(today()).entry_at(int(a[0]), int(a[1])), as_date(a[2])
    if not e or not await is_admin(ctx.bot, m["tg_id"]) or e.person_on(d) != e.name or d not in next_dates(e.weekday, e.slot):
        return await q.edit_message_text(T.STALE)
    ds = f"{e.row}:{e.col}"
    await q.edit_message_text(T.ASK_REQUEST.format(**who(e, d)), reply_markup=Kb(
        [[Btn(T.BTN_YES_POST, callback_data=f"q:{ds}:{d:%Y%m%d}")], [Btn(T.BTN_BACK, callback_data=f"w:{ds}")]]))


def who(e, d) -> dict:
    return dict(day=T.DAYS_FULL[e.weekday], date=ddmm(d), slot=e.slot.label, name=e.name)


@button("k")
async def b_not_coming(update, ctx, a, m):
    """Не прийду в дату: шукати заміну чи ні (через погоду - лише сьогодні й завтра)."""
    q = update.callback_query
    e, d = my_entry(a, m["name"]), as_date(a[2])
    if not e or e.person_on(d) != e.name or d not in next_dates(e.weekday, e.slot):
        return await q.edit_message_text(T.STALE)
    ds = f"{e.row}:{e.col}:{d:%Y%m%d}"
    kb = [[Btn(T.BTN_SEARCH, callback_data=f"q:{ds}")]]
    if (d - today()).days in (0, 1):
        kb.append([Btn(T.BTN_NO_SEARCH, callback_data=f"g:{ds}")])
    kb.append([Btn(T.BTN_BACK, callback_data=f"w:{e.row}:{e.col}")])
    await q.edit_message_text(T.ASK_SEARCH.format(day=T.DAYS_FULL[d.weekday()], date=ddmm(d), slot=e.slot.label),
                              reply_markup=Kb(kb))


@button("q")
async def b_request(update, ctx, a, m):
    """Запит на заміну в групу: від власника запису або від відповідального."""
    q, name, uid = update.callback_query, m["name"], m["tg_id"]
    e, d = store.grid(today()).entry_at(int(a[0]), int(a[1])), as_date(a[2])
    own = e and same_person(e.name, name)
    if not e or not (own or await is_admin(ctx.bot, uid)):
        return await q.edit_message_text(T.STALE)
    if e.kind == "replaced" and e.date != d and not ended(e.date, e.slot):   # клітинка вміщує одну заміну
        return await q.edit_message_text(T.REPLACE_BUSY.format(date=ddmm(e.date)))
    other = [x for x in searching(ctx, e) if x != d]
    if other:
        return await q.edit_message_text(T.REPLACE_BUSY.format(date=ddmm(other[0])))
    if e.person_on(d) != e.name or d not in next_dates(e.weekday, e.slot):   # вже замінюють, дата минула чи не той день
        return await q.edit_message_text(T.STALE)
    ok = await post_replacement(ctx, e, d, uid)
    if ok:
        store.log(uid, name, f"запит на заміну: {e.name}, {ddmm(d)} {e.slot.label}")
    if own:
        return await q.edit_message_text(T.REPLACE_POSTED if ok else T.REPLACE_DUP)
    await q.edit_message_text(T.REPLACE_POSTED_ADMIN.format(**who(e, d)) if ok else T.REPLACE_DUP, reply_markup=Kb(
        [[Btn(T.BTN_CANCEL_REQUEST, callback_data=f"u:{e.row}:{e.col}:{d:%Y%m%d}")]]))


@button("u")
async def b_withdraw(update, ctx, a, m):
    """Запит на заміну більше не потрібен: власник вийде сам або відповідальний помилився чи передумав."""
    q = update.callback_query
    e, d = store.grid(today()).entry_at(int(a[0]), int(a[1])), as_date(a[2])
    own = e and same_person(e.name, m["name"])
    if not e or ended(d, e.slot) or not (own or await is_admin(ctx.bot, m["tg_id"])):
        return await q.edit_message_text(T.STALE)
    key, args = (e.row, e.col, d), who(e, d)
    if e.kind == "replaced" and e.date == d:   # заміну вже взяли: не забираємо, людина вже підлаштувала плани
        return await q.edit_message_text((T.WITHDRAW_TAKEN if own else T.CANCEL_TAKEN).format(sub=e.sub, **args))
    r = requests(ctx).get(key)
    if not (r and r["state"] == "open"):
        return await q.edit_message_text(T.STALE)
    requests(ctx).pop(key)
    with lang(GROUP_LANG), suppress(TelegramError):
        await ctx.bot.edit_message_text(f"<s>{r['html']}</s>\n\n{T.REPLACE_WITHDRAWN_MARK if own else T.REPLACE_CANCELLED_MARK}",
                                        chat_id=GROUP_ID, message_id=r["mid"], reply_markup=None)
    if own:
        store.log(m["tg_id"], m["name"], f"скасував запит на заміну, вийде сам: {ddmm(d)} {e.slot.label}")
        return await q.edit_message_text(T.WITHDRAWN.format(**args))
    store.log(m["tg_id"], m["name"], f"скасував запит на заміну: {e.name}, {ddmm(d)} {e.slot.label}")
    await q.edit_message_text(T.REQUEST_CANCELLED.format(**args))
    owner = next((x for x in store.members() if same_person(x["name"], e.name)), None)
    if owner:   # інакше людина думала б, що заміну ще шукають
        with lang(mlang(owner)):
            await dm(ctx.bot, owner["tg_id"], T.REQUEST_CANCELLED_OWNER.format(**who(e, d)))


# --- налаштування ---

@button("set")
async def b_settings(update, ctx, a, m):
    q, uid = update.callback_query, m["tg_id"]
    if a[0] == "rename":
        return await ask_rename(update, ctx, m)
    if a[0] == "lang":
        code = "ru" if LANG.get() == "uk" else "uk"
        store.set_lang(uid, code)
        LANG.set(code)
        await show_settings(update, ctx, store.member(uid))
        return await q.message.reply_text(T.LANG_CHANGED, reply_markup=menu(await is_admin(ctx.bot, uid)))
    if a[0] == "time":   # вибір часу нагадування
        text, kb = remind_picker(m)
        return await q.edit_message_text(text, reply_markup=kb)
    if a[0] == "t":   # натиснули час: увімкнути його (замість іншого в цьому ряду) або вимкнути
        o, cur = (int(a[1]), f"{a[2][:2]}:{a[2][2:]}"), remind_of(m)
        if o not in REMIND_OPTIONS:
            raise ValueError(o)
        cur = cur - {o} if o in cur else {x for x in cur if x[0] != o[0]} | {o}
        if not cur:   # зняли обидва - це те саме, що вимкнути сповіщення (а час - знову як для всіх)
            store.set_remind(uid, "")
            store.set_notify(uid, False)
            return await show_settings(update, ctx, store.member(uid))
        store.set_remind(uid, remind_value(cur))
        text, kb = remind_picker(store.member(uid))
        return await q.edit_message_text(text, reply_markup=kb)
    if a[0] == "notify":
        store.set_notify(uid, a[1] == "1")
    await show_settings(update, ctx, store.member(uid))   # і для «back»


# --- для відповідальних ---

@button("ad")
async def b_admin(update, ctx, a, m):
    q, uid = update.callback_query, m["tg_id"]
    if not await is_admin(ctx.bot, uid):   # права перевіряємо на кожне натискання
        return
    grid = store.grid(today())
    if a[0] in ("post", "today") and a[1:] != ["yes"]:   # пост побачить уся група - спершу питаємо
        return await q.edit_message_text(T.ASK_POST if a[0] == "post" else T.ASK_POST_TODAY, reply_markup=Kb(
            [[Btn(T.BTN_YES_POST, callback_data=f"ad:{a[0]}:yes"), Btn(T.BTN_NO, callback_data="ad:menu")]]))
    if a[0] in ("post", "today"):
        await q.edit_message_text(admin_text(ctx), reply_markup=admin_kb())
        last = ctx.bot_data.setdefault("posted", {})
        if clock.time() - last.get(a[0], 0) < 60:   # «Так» натиснули двічі - пост один
            return
        last[a[0]] = clock.time()
        if a[0] == "post":
            await post_schedule(ctx)
        elif not await post_today(ctx, force=True):
            return await q.message.reply_text(T.NOTHING_TODAY)
        store.log(uid, m["name"], "пост у групу: " + ("розклад" if a[0] == "post" else "«Сьогодні»"))
        return await q.message.reply_text(T.POSTED)
    if a[0] in ("tc", "td", "tt", "to", "sc", "sd", "st", "so"):   # коли публікувати: день увімкнути/вимкнути, час, вимкнути зовсім
        key = "today_post" if a[0][0] == "t" else "schedule_post"
        c = post_cfg(ctx, key)
        if a[0][1] == "d":
            c["days"] = sorted(set(c["days"]) ^ {int(a[1]) % 7})
        elif a[0][1] == "o":
            c["days"] = []
        elif a[0][1] == "t":
            at = f"{a[1][:2]}:{a[1][2:]}"
            if at not in post_times(key) or at == c["time"]:
                return
            c["time"] = at
        if a[0][1] != "c":
            store.log(uid, m["name"], f"пост {'«Сьогодні»' if key == 'today_post' else '«Розклад»'}: "
                                      f"{','.join(T.DAYS[w] for w in c['days']) or 'вимкнено'} о {c['time']}")
        text, kb = post_panel(ctx, key)
        return await q.edit_message_text(text, reply_markup=kb)
    if a[0] == "menu":
        return await q.edit_message_text(admin_text(ctx), reply_markup=admin_kb())
    if a[0] == "repl":
        return await q.edit_message_text(T.ADMIN_PICK_DAY, reply_markup=days_kb(grid, "ad:d", back="ad:menu"))
    if a[0] == "d":
        w = int(a[1])
        grid.col_of(w)
        rows = [[Btn(s.label, callback_data=f"ad:s:{w}:{s.key}")] for s in grid.slots] + [[Btn(T.BTN_BACK, callback_data="ad:repl")]]
        return await q.edit_message_text(T.PICK_SLOT.format(day=T.DAYS_FULL[w]), reply_markup=Kb(rows))
    if a[0] == "s":
        w, s = int(a[1]), grid.slot_by_key(a[2])
        rows = [[Btn(e.name, callback_data=f"w:{e.row}:{e.col}")] for e in grid.entries(w, s) if e.kind != "once"]
        return await q.edit_message_text((T.ADMIN_PICK_PERSON if rows else T.ADMIN_NOBODY).format(day=T.DAYS_FULL[w], slot=s.label),
                                         reply_markup=Kb([*rows, [Btn(T.BTN_BACK, callback_data=f"ad:d:{w}")]]))


# ---------- група ----------

async def on_group_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """У темі заміни людина пише текстом - підказуємо бота (не частіше разу на 6 год)."""
    msg = update.message
    if not (AUTO_REPLY and msg and msg.message_thread_id == TOPIC_REPLACE and ASK_RE.search(msg.text or "")):
        return
    seen = ctx.bot_data.setdefault("auto_reply", {})
    if clock.time() - seen.get(msg.from_user.id, 0) < 6 * 3600:
        return
    seen[msg.from_user.id] = clock.time()
    with lang(GROUP_LANG):
        await msg.reply_text(T.AUTO_REPLY, reply_markup=Kb([[Btn(T.BTN_OPEN_BOT, url=bot_link(ctx, "mine"))]]))


async def group_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/start написали в групі: команду прибираємо, підказуємо відкрити бота в особистих."""
    msg = update.message
    with suppress(TelegramError):
        await msg.delete()
    with lang(GROUP_LANG), suppress(TelegramError):
        await ctx.bot.send_message(GROUP_ID, T.START_IN_GROUP, message_thread_id=msg.message_thread_id,
                                   reply_markup=Kb([[Btn(T.BTN_OPEN_BOT, url=bot_link(ctx, "menu"))]]))


async def post_schedule(ctx):
    t = today()
    grid = store.grid(t)
    with lang(GROUP_LANG):
        kb = Kb([[Btn(T.BTN_SIGNUP, url=bot_link(ctx, "signup"))]])
        await to_group(ctx.bot, TOPIC_SCHEDULE, schedule_caption(grid, t, T.GROUP_SCHEDULE_HINT), kb,
                       photo=await schedule_image(grid, t))


async def remind_job(ctx):
    opt = ctx.job.data   # (днів до служіння, час) - нагадуємо тим, хто обрав саме цей варіант
    members = [m for m in store.members() if m["notify"] and opt in remind_of(m)]
    if not members:
        return
    d = today() + timedelta(opt[0])
    grid = store.grid(today())
    for s in grid.slots:
        if ended(d, s):   # нагадування «у день» пізніше за саму зміну
            continue
        for e in grid.entries(d.weekday(), s):
            person = e.person_on(d)
            m = next((m for m in members if person and same_person(m["name"], person)), None)
            if m and (e.row, e.col, d) not in wx_out(ctx):   # хто вже сказав «не вийду через погоду» - не нагадуємо
                with lang(mlang(m)):
                    # разовий - просто скасування, постійний - пошук заміни
                    data = f"x:{e.row}:{e.col}" if e.kind == "once" else f"q:{e.row}:{e.col}:{d:%Y%m%d}"
                    rows = [[Btn(T.BTN_CANT_COME, callback_data=data)]] if person == e.name else []
                    rows.append([Btn(T.BTN_WX_OUT.format(date=f"{ddmm(d)} {s.start}"),
                                     callback_data=f"g:{e.row}:{e.col}:{d:%Y%m%d}")])
                    w = wx_kind(d, s)   # прогноз - лише для відома
                    await dm(ctx.bot, m["tg_id"], T.REMINDER.format(rel=T.REL[opt[0]], day=T.DAYS_FULL[d.weekday()], date=ddmm(d),
                                                                    slot=s.label) + (f"\n{T.WX_LEGEND[w]}" if w else ""),
                             Kb(rows))


# ---------- очищення ----------

def cleanup() -> int:
    changes = store.grid(today()).cleanup_changes()
    store.write(changes)
    if changes:
        store.log("", "бот", f"очищення минулих записів: {len(changes)}")
    return len(changes)


async def cleanup_job(ctx):
    try:
        cleanup()
    except Exception:   # таблицю щойно правили або Google не відповів: решту прибирання робимо, таблицю - наступної ночі
        log.exception("Нічне очищення таблиці не вдалося")
    await close_past(ctx)
    for k in [k for k, v in requests(ctx).items() if k[2] < today() and v["state"] != "open"]:   # знайдені заміни за минулі дні
        requests(ctx).pop(k)
    for k in [k for k in wx_out(ctx) if k[2] < today()]:   # «не вийду через погоду» за минулі дні
        wx_out(ctx).pop(k)


async def post_job(ctx):
    key, at = ctx.job.data   # задача стоїть на кожен можливий час; публікуємо лише в обраний день і час
    c = post_cfg(ctx, key)
    if at == c["time"] and today().weekday() in c["days"]:
        await (post_today(ctx) if key == "today_post" else post_schedule(ctx))


async def refresh_job(ctx):
    try:   # у потоці: поки чекаємо Google, бот і далі відповідає на кнопки
        await asyncio.to_thread(store.refresh)
    except Exception as e:   # Google тимчасово не відповідає - лишається попередня копія
        log.warning("Оновлення копії таблиці не вдалося: %s", e)


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    err = ctx.error
    if isinstance(err, BadRequest) and any(s in str(err) for s in ("not modified", "too old")):
        return   # повторне натискання тієї ж кнопки або запізніла відповідь - не помилка
    if isinstance(err, NetworkError) and not isinstance(update, Update):
        return log.warning("Telegram: %s", err)   # обрив зв'язку під час опитування - бібліотека сама повторює
    if isinstance(err, SheetChanged):
        text = T.SHEET_CHANGED   # клітинку щойно поправили вручну - нічого не затерли
    else:
        text = T.ERROR
        log.exception("Помилка", exc_info=err)
    if not isinstance(update, Update):
        return
    private = update.effective_chat and update.effective_chat.type == "private"
    if update.callback_query:   # кнопка не «крутиться»; у групі це єдиний спосіб сказати людині, що сталося
        with suppress(TelegramError):
            await update.callback_query.answer(None if private else text, show_alert=not private)
    if private:   # в особистих на кнопку зазвичай уже відповіли, тому пишемо повідомленням
        with suppress(TelegramError):
            await update.effective_chat.send_message(text)


async def post_init(app):
    for code in TEXTS:
        with lang(code):
            await app.bot.set_my_commands([BotCommand("start", T.CMD_START)], language_code=code)
            await app.bot.set_my_description(T.DESCRIPTION, language_code=code)
            await app.bot.set_my_short_description(T.ABOUT, language_code=code)
    with lang(GROUP_LANG):   # для решти мов
        await app.bot.set_my_commands([BotCommand("start", T.CMD_START)])
        await app.bot.set_my_description(T.DESCRIPTION)
        await app.bot.set_my_short_description(T.ABOUT)


def hhmm(s):
    h, m = map(int, s.split(":"))
    return time(h, m, tzinfo=TZ)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)   # без рядка на кожне оновлення копії
    app = (Application.builder().token(os.environ["BOT_TOKEN"]).post_init(post_init)
           .persistence(PicklePersistence(os.environ.get("STATE_FILE", "bot_state.pickle")))
           .defaults(Defaults(parse_mode=ParseMode.HTML, tzinfo=TZ)).build())
    new = filters.UpdateType.MESSAGE   # не правки старих повідомлень
    private, group = filters.ChatType.PRIVATE & new, filters.Chat(GROUP_ID) & new
    app.add_handler(CommandHandler(["start", "menu"], start, filters=private))
    app.add_handler(CommandHandler(["start", "menu"], group_start, filters=group))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(group & filters.TEXT & ~filters.COMMAND, on_group_text))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)
    jq = app.job_queue
    jq.run_repeating(refresh_job, 15, first=15)   # копія таблиці свіжа: ручні правки видно за ~15 с
    jq.run_repeating(close_past, 60, first=30)
    late = {"misfire_grace_time": 600}   # бот був зайнятий у ту секунду - виконати із запізненням, а не пропустити
    jq.run_daily(cleanup_job, hhmm("00:05"), job_kwargs=late)
    for key in POSTS:
        for t in post_times(key):
            jq.run_daily(post_job, hhmm(t), data=(key, t), name=f"{key} {t}", job_kwargs=late)
    if REMIND_TIME:
        for opt in set(REMIND_OPTIONS) | {(1, REMIND_TIME)}:
            jq.run_daily(remind_job, hhmm(opt[1]), data=opt, name=f"remind {opt}", job_kwargs=late)
    app.run_polling(allowed_updates=["message", "callback_query"])


if __name__ == "__main__":
    main()
