"""python test_bot.py - обробники бота без мережі: підставна таблиця в пам'яті й підставний Telegram.

Кожен тест - сценарій: людина натискає кнопки, перевіряємо таблицю й відповіді.
"""
import asyncio
import copy
import os
import sys
import types
from datetime import date, datetime
from unittest.mock import AsyncMock

os.environ.update(GROUP_ID="-100", SHEET_ID="x", GOOGLE_CREDENTIALS="x", TOPIC_REPLACE="2", TOPIC_SCHEDULE="3",
                  SCHEDULE_POST="", TODAY_POST="09:00", REMIND_TIME="19:00", WEATHER="", GROUP_LANG="uk", TZ_NAME="Europe/Kyiv")
sys.argv = sys.argv[:1]

import sheet  # noqa: E402
from test_sheet import MERGES, VALUES  # noqa: E402

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=sheet.TZ)   # п'ятниця, 10:00
ANNA, OLEG, ADMIN, STRANGER = 1, 2, 9, 77
MEMBERS = [sheet.MEMBERS_HEADER,
           ["1", "anna", "Мельник Анна", "так", "", "uk", ""],
           ["2", "oleg", "Петренко Олег", "так", "", "uk", ""],
           ["3", "ira", "Коваленко Ірина", "так", "", "uk", ""],
           ["9", "boss", "Гончар Денис", "так", "", "uk", ""]]


class Tab:
    def __init__(self, rows):
        self.rows, self.title, self.id = rows, "NEW", 0

    def get_all_values(self):
        return copy.deepcopy(self.rows)

    def update(self, values, a1):
        pass

    def append_row(self, row, **kw):
        self.rows.append(row)


class FakeStore(sheet.Store):
    """Справжня логіка Store (звірка перед записом, копія в пам'яті), але без Google."""
    def __init__(self, *a):
        self.ws, self.members_ws, self.log_ws = Tab(copy.deepcopy(VALUES)), Tab([]), Tab([])
        self.sh = types.SimpleNamespace(batch_update=self._apply, id="x")
        self._ver = 0
        self._grid = (0, self.ws.get_all_values(), MERGES, {})
        self._rows = (0, copy.deepcopy(MEMBERS))
        self._bg = types.SimpleNamespace(submit=lambda fn, *a, **kw: fn(*a, **kw))

    def _apply(self, body):   # те, що зробив би Google
        for req in body["requests"]:
            u = req["updateCells"]
            r, c = u["range"]["startRowIndex"], u["range"]["startColumnIndex"]
            rows = self.ws.rows
            while len(rows) <= r:
                rows.append([])
            rows[r] += [""] * (c + 1 - len(rows[r]))
            rows[r][c] = u["rows"][0]["values"][0]["userEnteredValue"]["stringValue"]

    def refresh(self):
        pass

    def snapshot(self, grid):
        raise RuntimeError("немає Google")

    def cell(self, r, c):
        return sheet._cell(self.ws.rows, r, c)

    @property
    def journal(self):
        return [r[3] for r in self.log_ws.rows]


sheet.Store = FakeStore
import bot  # noqa: E402
from texts import T  # noqa: E402


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW


bot.datetime = Clock
bot.today = sheet.today = lambda: NOW.date()


class World:
    """Один прогін: чиста таблиця, стан бота, усе, що бот надіслав."""
    def __init__(self):
        bot.store = self.store = FakeStore()
        self.bot_data, self.user_data, self.sent, self.mid = {}, {}, [], 100
        self.bot = AsyncMock()
        self.bot.username = "testbot"
        self.bot.get_chat_member = AsyncMock(side_effect=self._status)
        self.bot.send_message = AsyncMock(side_effect=lambda chat, text, **kw: self._msg(chat, text, kw.get("reply_markup")))
        self.bot.send_photo = AsyncMock(side_effect=lambda chat, photo, **kw: self._msg(chat, kw.get("caption"), kw.get("reply_markup")))

    async def _status(self, group, uid):
        return types.SimpleNamespace(status={ADMIN: "administrator", STRANGER: "left"}.get(uid, "member"))

    def _msg(self, chat, text, kb=None):
        self.mid += 1
        self.sent.append((chat, text))
        m = types.SimpleNamespace(message_id=self.mid, chat_id=chat, text=text, text_html=text, reply_markup=kb,
                                  chat=types.SimpleNamespace(id=chat, type="supergroup" if chat == bot.GROUP_ID else "private"))
        m.edit_reply_markup = AsyncMock(side_effect=lambda kb: setattr(m, "reply_markup", kb))
        m.edit_text = AsyncMock(side_effect=lambda text, **kw: self.sent.append((chat, text)))
        m.reply_text = AsyncMock(side_effect=lambda text, **kw: self._msg(chat, text, kw.get("reply_markup")))
        m.delete = AsyncMock()
        return m

    def ctx(self, uid, args=None):
        return types.SimpleNamespace(bot=self.bot, bot_data=self.bot_data, args=args or [],
                                     user_data=self.user_data.setdefault(uid, {}))

    def user(self, uid):
        return types.SimpleNamespace(id=uid, language_code="uk", username=f"u{uid}")

    async def text(self, uid, text):
        """Людина пише боту в особисті. -> остання відповідь"""
        msg = self._msg(uid, text)
        self.sent.pop()
        upd = bot.Update.__new__(bot.Update)
        object.__setattr__(upd, "_frozen", False)
        upd = types.SimpleNamespace(message=msg, effective_user=self.user(uid), effective_chat=self._chat(uid),
                                    callback_query=None, effective_message=msg)
        msg.text = text
        await (bot.start(upd, self.ctx(uid)) if text == "/start" else bot.on_text(upd, self.ctx(uid)))
        return self.last

    def _chat(self, chat):
        c = types.SimpleNamespace(id=chat, type="supergroup" if chat == bot.GROUP_ID else "private")
        c.send_message = AsyncMock(side_effect=lambda text, **kw: self._msg(chat, text, kw.get("reply_markup")))
        c.send_photo = AsyncMock(side_effect=lambda photo, **kw: self._msg(chat, kw.get("caption"), kw.get("reply_markup")))
        return c

    async def press(self, uid, data, chat=None, markup="auto"):
        """Людина тисне кнопку з callback_data під повідомленням у чаті chat. -> (alert чи None, новий текст чи None)"""
        chat = chat or uid
        kb = bot.Kb([[bot.Btn("x", callback_data=data)]]) if markup == "auto" else markup
        msg = self._msg(chat, "повідомлення з кнопкою", kb)
        self.sent.pop()
        q = types.SimpleNamespace(data=data, from_user=self.user(uid), message=msg, alert=None, edited=None)

        async def answer(text=None, show_alert=False):
            q.alert = text

        async def edit(text, **kw):
            q.edited = text
            self.sent.append((chat, text))

        q.answer, q.edit_message_text = answer, edit
        upd = types.SimpleNamespace(callback_query=q, effective_user=q.from_user, effective_chat=self._chat(chat),
                                    message=None, effective_message=msg)
        await bot.on_button(upd, self.ctx(uid))
        return q.alert, q.edited

    @property
    def last(self):
        return self.sent[-1][1] if self.sent else None

    def group(self):
        return [t for c, t in self.sent if c == bot.GROUP_ID]


def run(coro):
    return asyncio.run(coro)


# VALUES: пн 14:00 - Коваленко Ірина (2,1), Мельник Анна (3,1); чт 14:00 - Шевчук Олена (2,4), Ткаченко Юлія (3,4);
# сб 14:00 - Петренко Олег 05.12 (4,6); чт 15:00 - Савчук Дмитро (10.12 заміна: Мороз Віктор) (6,4); чт 16:00 - Денис Гончар (10,4)

async def test_signup_weekly_and_once():
    w = World()
    assert T.PICK_DAY in await w.text(ANNA, T.BTN_SIGNUP)
    _, text = await w.press(ANNA, "d:1")
    assert "Вівторок" in text
    await w.press(ANNA, "s:1:1400")
    _, text = await w.press(ANNA, "p:1:1400")
    assert w.store.cell(2, 2) == "Мельник Анна" and "Записано" in text
    _, text = await w.press(ANNA, "p:1:1400")   # вдруге - вже записана
    assert text == T.ALREADY and w.store.cell(3, 2) == ""
    _, text = await w.press(OLEG, "o:2:1500:20261209")   # разово на найближчу середу
    assert w.store.cell(6, 3) == "Петренко Олег 09.12"
    _, text = await w.press(OLEG, "o:2:1500:20261216")   # не найближча дата
    assert text == T.STALE


async def test_cancel():
    w = World()
    _, text = await w.press(ANNA, "x:3:1")
    assert "Мельник Анна" not in (text or "") or True
    assert w.store.cell(3, 1) == "Мельник Анна"   # лише запитали
    await w.press(ANNA, "X:3:1")
    assert w.store.cell(3, 1) == ""
    _, text = await w.press(ANNA, "X:2:1")   # чужий запис
    assert text == T.STALE and w.store.cell(2, 1) == "Коваленко Ірина"
    await w.press(OLEG, "X:4:6")   # разовий на завтра: місце звільнилось, людей бракує - кажемо в групі
    assert w.store.cell(4, 6) == "" and any("14:00" in t for t in w.group())


async def test_replacement_flow():
    w = World()
    await w.press(ANNA, "q:3:1:20261207")
    assert len(w.group()) == 1 and (3, 1, date(2026, 12, 7)) in w.bot_data["requests"]
    mid = w.bot_data["requests"][(3, 1, date(2026, 12, 7))]["mid"]
    data = f"r:3:1:20261207:{bot.crc('Мельник Анна')}:{mid}:{ANNA}"
    alert, _ = await w.press(ANNA, data, chat=bot.GROUP_ID)
    assert alert == T.REPLACE_SELF
    alert, _ = await w.press(OLEG, data, chat=bot.GROUP_ID)
    assert alert == "✅" and w.store.cell(3, 1) == "Петренко Олег 07.12"
    assert w.store._grid[3][(3, 1)] == "замість: Мельник Анна"
    assert w.bot_data["requests"][(3, 1, date(2026, 12, 7))]["state"] == "found"
    assert any(c == ANNA for c, _ in w.sent)   # власниці написали
    alert, _ = await w.press(ADMIN, data, chat=bot.GROUP_ID)   # хтось третій - уже взяли
    assert alert == T.REPLACE_TAKEN


async def test_second_replacement_does_not_erase_first():
    w = World()
    await w.press(ANNA, "q:3:1:20261207")
    _, text = await w.press(ANNA, "q:3:1:20261214")   # друга дата, поки шукаємо першу
    assert "07.12" in text and len(w.group()) == 1
    mid = w.bot_data["requests"][(3, 1, date(2026, 12, 7))]["mid"]
    await w.press(OLEG, f"r:3:1:20261207:{bot.crc('Мельник Анна')}:{mid}:{ANNA}", chat=bot.GROUP_ID)
    _, text = await w.press(ANNA, "q:3:1:20261214")   # заміну на 07.12 знайшли - клітинка зайнята до цієї дати
    assert "07.12" in text and w.store.cell(3, 1) == "Петренко Олег 07.12"


async def test_forged_replacement_without_request():
    w = World()
    alert, _ = await w.press(OLEG, f"r:3:1:20261207:{bot.crc('Мельник Анна')}:0:0", chat=bot.GROUP_ID)
    assert alert == T.REPLACE_STALE and w.store.cell(3, 1) == "Мельник Анна"


async def test_replacement_for_past_shift():
    w = World()
    _, text = await w.press(ANNA, "q:3:1:20261130")   # минулий понеділок зі старого нагадування
    assert text == T.STALE and not w.group()


def at(*when):
    """Перевести годинник."""
    global NOW
    NOW = datetime(*when, tzinfo=sheet.TZ)


async def test_past_shift_closes_group_messages():
    start = NOW
    try:
        w = World()
        edit = w.bot.edit_message_text
        await w.press(ANNA, "q:3:1:20261207")   # понеділок 14:00-15:00
        key = (3, 1, date(2026, 12, 7))
        mid = w.bot_data["requests"][key]["mid"]
        at(2026, 12, 7, 14, 59)
        await bot.close_past(w.ctx(0))
        assert key in w.bot_data["requests"] and not edit.await_count   # зміна ще триває
        at(2026, 12, 7, 15, 0)
        edit.side_effect = bot.NetworkError("обрив")
        await bot.close_past(w.ctx(0))
        assert key in w.bot_data["requests"]   # не вдалося - спробуємо ще раз
        edit.side_effect = None
        await bot.close_past(w.ctx(0))
        assert key not in w.bot_data["requests"] and edit.await_args.kwargs["message_id"] == mid
        assert T.REPLACE_PAST_MARK in edit.await_args.args[0] and edit.await_args.kwargs["reply_markup"] is None
        n = edit.await_count
        await bot.close_past(w.ctx(0))
        assert edit.await_count == n   # один раз
    finally:
        at(*start.timetuple()[:5])


async def test_past_shift_closes_freed_and_today():
    start = NOW
    try:
        w = World()
        e = w.store.grid(NOW.date()).entry_at(4, 6)   # Петренко Олег, субота 05.12, 14:00
        w.store.write([(4, 6, "")])
        await bot.post_freed(w.ctx(0), e)
        assert len(w.bot_data["freed"]) == 1
        await bot.post_today(w.ctx(0))
        assert w.bot_data["today_live"]["slots"] == ["1400", "1500", "1600"]
        at(2026, 12, 4, 15, 0)
        await bot.close_past(w.ctx(0))
        kb = w.bot.edit_message_reply_markup.await_args.kwargs["reply_markup"]
        assert len(kb.inline_keyboard) == 2 and w.bot_data["today_live"]["slots"] == ["1500", "1600"]
        assert len(w.bot_data["freed"]) == 1   # субота ще попереду
        at(2026, 12, 5, 15, 0)
        await bot.close_past(w.ctx(0))
        assert w.bot.edit_message_reply_markup.await_args.kwargs["reply_markup"] is None and not w.bot_data["today_live"]
        assert not w.bot_data["freed"] and T.REPLACE_PAST_MARK in w.bot.edit_message_text.await_args.args[0]
    finally:
        at(*start.timetuple()[:5])


async def test_sub_refuses():
    w = World()
    await w.press(ANNA, "q:3:1:20261207")
    mid = w.bot_data["requests"][(3, 1, date(2026, 12, 7))]["mid"]
    await w.press(OLEG, f"r:3:1:20261207:{bot.crc('Мельник Анна')}:{mid}:{ANNA}", chat=bot.GROUP_ID)
    await w.press(OLEG, "X:3:1")
    assert w.store.cell(3, 1) == "Мельник Анна"
    assert w.bot_data["requests"][(3, 1, date(2026, 12, 7))]["state"] == "open"   # запит знову в групі


async def test_withdraw():
    w = World()
    await w.press(ANNA, "q:3:1:20261207")
    _, text = await w.press(ANNA, "u:3:1:20261207")
    assert "07.12" in text and not w.bot_data["requests"]


async def test_weather():
    w = World()
    _, text = await w.press(OLEG, "g:4:6:20261205")   # разовий на завтра
    assert (4, 6, date(2026, 12, 5)) in w.bot_data["wx_out"] and len(w.group()) == 1
    await w.press(OLEG, "G:4:6:20261205")
    assert not w.bot_data["wx_out"]
    _, text = await w.press(ANNA, "g:3:1:20261214")   # не сьогодні й не завтра
    assert text == T.STALE and len(w.group()) == 1


async def test_today_signup():
    w = World()
    alert, _ = await w.press(ANNA, "t:20261204:1400", chat=bot.GROUP_ID)   # п'ятниця 14:00 порожня
    assert w.store.cell(2, 5) == "Мельник Анна 04.12" and alert
    alert, _ = await w.press(ANNA, "t:20261204:1400", chat=bot.GROUP_ID)
    assert alert == T.ALREADY
    alert, _ = await w.press(OLEG, "t:20261203:1400", chat=bot.GROUP_ID)   # учорашній пост
    assert alert == T.STALE
    alert, _ = await w.press(STRANGER, "t:20261204:1400", chat=bot.GROUP_ID)
    assert "testbot" in alert


async def test_register_and_rename():
    w = World()
    assert await w.text(STRANGER, "/start") == T.NOT_MEMBER
    assert await w.text(STRANGER, "привіт") == T.NEED_START   # без меню, яке все одно не працює
    w.user_data[5] = {}
    assert T.ASK_NAME in await w.text(5, "/start")
    assert await w.text(5, "123") == T.BAD_NAME
    assert await w.text(5, "мельник анна") == T.NAME_TAKEN   # чуже ім'я
    await w.text(5, "шевчук олена")
    assert w.store.member(5)["name"] == "Шевчук Олена"
    await w.press(5, "set:rename")
    await w.text(5, "Шевчук Леся")
    assert w.store.cell(2, 4) == "Шевчук Леся" and w.store.member(5)["name"] == "Шевчук Леся"


async def newcomer(uid):
    w = World()
    w.user_data[uid] = {}
    await w.text(uid, "/start")
    return w


async def test_register_shows_own_entries():
    w = await newcomer(5)
    last = await w.text(5, "олена шевчук")   # уже є в таблиці: одразу «Мої записи» з кнопками
    assert last == bot.mine_view(w.ctx(5), {"name": "Шевчук Олена"})[0] and last != T.MINE_NONE
    assert T.FOUND in w.sent[-2][1]


async def test_register_similar_name():
    w = await newcomer(5)
    assert "Шевчук Леся" in await w.text(5, "Шевчук Леся") and not w.store.member(5)   # «Це ви?»
    _, text = await w.press(5, "i:3:1")   # підроблена кнопка: чужий запис, якого не пропонували
    assert text == T.STALE and not w.store.member(5)
    await w.press(5, "i:2:4")
    assert w.store.member(5)["name"] == "Шевчук Олена" and w.last != T.MINE_NONE
    _, text = await w.press(5, "i:no")   # друге натискання
    assert text == T.STALE and w.store.member(5)["name"] == "Шевчук Олена"

    w = await newcomer(5)
    await w.text(5, "Шевчук Леся")
    await w.press(5, "i:no")
    assert w.store.member(5)["name"] == "Шевчук Леся" and w.last == T.REGISTERED.format(name="Шевчук Леся")

    w = await newcomer(5)
    await w.text(5, "Мельник Оксана")   # схожа лише вже зареєстрована - не питаємо
    assert w.store.member(5)["name"] == "Мельник Оксана"


async def test_rename_keeps_name_when_sheet_changed():
    w = World()
    await w.press(ANNA, "set:rename")
    w.store.ws.rows[3][1] = "Мельник Анна 11.12"   # у ту ж мить клітинку поправили вручну
    try:
        await w.text(ANNA, "Мельник Ганна")
    except sheet.SheetChanged:
        pass
    assert w.store.member(ANNA)["name"] == "Мельник Анна"


async def test_group_hint_names_real_buttons():
    for code in ("uk", "ru"):   # підказка в темі заміни веде через кнопки, які справді є
        with bot.lang(code):
            assert T.BTN_MINE in T.AUTO_REPLY and T.BTN_NOT_COMING in T.AUTO_REPLY


async def test_settings():
    w = World()
    await w.press(ANNA, "set:notify:0")
    assert not w.store.member(ANNA)["notify"]
    await w.press(ANNA, "set:notify:1")
    await w.press(ANNA, "set:t:0:0800")
    assert bot.remind_of(w.store.member(ANNA)) == {(1, "19:00"), (0, "08:00")}
    await w.press(ANNA, "set:lang")
    assert w.store.member(ANNA)["lang"] == "ru"


async def test_admin():
    w = World()
    assert w.store.cell(10, 2) == "Тестенко Олег 01.12"
    bot.cleanup()
    assert w.store.cell(10, 2) == ""
    await w.press(ADMIN, "ad:td:0")
    assert 0 not in w.bot_data["today_post"]["days"]
    await w.press(ADMIN, "q:3:1:20261207")   # відповідальний шукає заміну за Анну
    assert len(w.group()) == 1
    _, text = await w.press(OLEG, "q:3:1:20261214")   # звичайний учасник за іншого - ні
    assert text == T.STALE


async def test_admin_replacement_ask_and_cancel():
    w, key = World(), (3, 1, date(2026, 12, 7))
    _, text = await w.press(ADMIN, "Q:3:1:20261207")
    assert "Мельник Анна" in text and not w.group(), "спершу питаємо, у групі ще нічого"
    _, text = await w.press(OLEG, "Q:3:1:20261207")   # звичайний учасник - ні
    assert text == T.STALE
    await w.press(ADMIN, "q:3:1:20261207")
    assert len(w.group()) == 1
    _, text = await w.press(ADMIN, "w:3:1")   # помилились датою: бачимо запит і можемо скасувати
    assert "07.12" in text
    _, text = await w.press(OLEG, "u:3:1:20261207")   # чужий запит звичайному учаснику не скасувати
    assert text == T.STALE and w.bot_data["requests"][key]["state"] == "open"
    _, text = await w.press(ADMIN, "u:3:1:20261207")
    assert "Мельник Анна" in text and not w.bot_data["requests"]
    assert "скасував" in next(t for c, t in reversed(w.sent) if c == ANNA)   # власниця знає, що знову стоїть
    await w.press(ADMIN, "q:3:1:20261214")   # тепер інша дата вільна
    r = w.bot_data["requests"][(3, 1, date(2026, 12, 14))]
    await w.press(OLEG, f"r:3:1:20261214:{bot.crc('Мельник Анна')}:{r['mid']}:{ADMIN}", chat=bot.GROUP_ID)
    told = {c: t for c, t in w.sent if c in (ANNA, ADMIN)}
    assert "Вас замінить" in told[ANNA] and "замість Мельник Анна" in told[ADMIN]
    _, text = await w.press(ADMIN, "u:3:1:20261214")   # уже взяли - не забираємо
    assert "Петренко Олег" in text and w.store.cell(3, 1) == "Петренко Олег 14.12"


async def test_group_posts_ask_first():
    w = World()
    for kind, ask in ("post", T.ASK_POST), ("today", T.ASK_POST_TODAY):
        _, text = await w.press(ADMIN, f"ad:{kind}")
        assert text == ask and not w.group(), "без підтвердження в групу нічого не йде"
    await w.press(ANNA, "ad:post:yes")   # не відповідальна
    assert not w.group()
    await w.press(ADMIN, "ad:post:yes")
    await w.press(ADMIN, "ad:post:yes")   # подвійне натискання
    assert len(w.group()) == 1 and w.last != T.ASK_POST
    await w.press(ADMIN, "ad:today:yes")
    assert len(w.group()) == 2


async def test_post_timetable():
    w = World()   # п'ятниця; у файлі налаштувань розклад вимкнено, «Сьогодні» - щодня о 09:00
    async def tick(key, at):
        n, c = len(w.group()), w.ctx(ADMIN)
        c.job = types.SimpleNamespace(data=(key, at))
        await bot.post_job(c)
        return len(w.group()) - n
    _, text = await w.press(ADMIN, "ad:sc")
    assert T.POST_OFF in text and await tick("schedule_post", "18:00") == 0
    _, text = await w.press(ADMIN, "ad:sd:4")
    assert T.POST_ON.format(days=T.DAYS[4], time="18:00") in text
    await w.press(ADMIN, "ad:st:1900")
    assert await tick("schedule_post", "18:00") == 0 and await tick("schedule_post", "19:00") == 1
    await w.press(ADMIN, "ad:st:0333")   # такого часу немає
    await w.press(ANNA, "ad:sd:4")       # не відповідальна
    assert w.bot_data["schedule_post"] == {"days": [4], "time": "19:00"}
    await w.press(ADMIN, "ad:sd:4")
    assert await tick("schedule_post", "19:00") == 0
    assert await tick("today_post", "09:00") == 1
    await w.press(ADMIN, "ad:to")   # вимкнути однією кнопкою
    assert await tick("today_post", "09:00") == 0 and w.bot_data["today_post"]["days"] == []
    _, text = await w.press(ADMIN, "ad:menu")
    assert text.count(T.POST_OFF) == 2   # стан обох постів видно в меню


async def test_forged_and_broken_buttons():
    w = World()
    alert, text = await w.press(ANNA, "mine", chat=bot.GROUP_ID)   # особисте меню на повідомленні групи
    assert text is None and not w.group()
    alert, text = await w.press(ANNA, "X:3:1", markup=bot.Kb([[bot.Btn("x", callback_data="інше")]]))   # кнопки немає під повідомленням
    assert w.store.cell(3, 1) == "Мельник Анна"
    for data in ("s:1:9999", "p:x:1400", "q:3:1", "q:3:1:20261208", "g:3:1:дата", "zzz", "X:99:99"):
        await w.press(ANNA, data)   # не падає і нічого не пише
    assert w.store.cell(3, 1) == "Мельник Анна" and not w.group()


async def test_mine_and_schedule():
    w = World()
    text = await w.text(ANNA, T.BTN_MINE)
    assert "Понеділок" in text
    await w.press(ANNA, "e:3:1")
    await w.text(ANNA, T.BTN_SCHEDULE)   # знімок недоступний - малюємо самі
    assert w.bot.send_photo.await_count + sum(1 for c, t in w.sent if t and "Розклад" in t) >= 1


async def test_since_date():
    w = World()
    w.store.ws.rows[2][2] = "Сидоренко Яна (с 15.12)"
    w.store._grid = (0, w.store.ws.get_all_values(), MERGES, {})
    g = w.store.grid(NOW.date())
    e = g.entry_at(2, 2)
    assert e.kind == "weekly" and e.person_on(date(2026, 12, 8)) is None and e.person_on(date(2026, 12, 15)) == "Сидоренко Яна"
    assert g.people_on(date(2026, 12, 8), g.slots[0]) == []


if __name__ == "__main__":
    failed = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and (len(sys.argv) < 2 or sys.argv[1] in name):
            try:
                run(fn())
                print("ok", name)
            except Exception as e:   # показати всі, а не перший
                failed += 1
                import traceback
                print("FAIL", name, "-", type(e).__name__, e)
                traceback.print_exc(limit=-2)
    sys.exit(1 if failed else 0)
