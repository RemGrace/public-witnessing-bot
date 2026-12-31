"""Google-таблиця як єдине джерело правди: розбір сітки, записи, очищення.

Формат клітинки:
  "Прізвище Ім'я"                         - щотижня
  "Прізвище Ім'я 12.12"                   - разово на дату
  "Інший Ім'я 12.12" + примітка «замість: Прізвище Ім'я»
                                         - заміна: 12.12 стоїть інший, потім клітинка
                                           повертається до «Прізвище Ім'я»
  "Прізвище Ім'я (12.12 → Інший Ім'я)"   - те саме, написане вручну (теж читається)
  "Прізвище Ім'я (12.12)", "... 12.12.2026" - теж разово (так пишуть вручну)
  "Прізвище Ім'я (з 09.01)" / "(с 09.01)"  - щотижня, але починаючи з дати; після неї бот прибирає дужки
"""

from __future__ import annotations
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from difflib import SequenceMatcher
from zoneinfo import ZoneInfo

log = logging.getLogger("sheet")

DAY_PREFIXES = [("пон",), ("вів", "вто"), ("сер", "сре"), ("чет",),
                ("п'я", "пят", "пя"), ("суб",), ("нед", "вос")]
SLOT_RE = re.compile(r"(\d{1,2})[:.](\d{2})\s*[-–—]\s*(\d{1,2})[:.](\d{2})")
REPL_RE = re.compile(r"^(.+?)\s*\((\d{1,2})\.(\d{1,2})\s*(?:→|->|заміна:)\s*(.+?)\)\s*$", re.I)
_DATE = r"(\d{1,2})\.(\d{1,2})(?:\.(?:\d{4}|\d{2}))?\.?"
SINCE_RE = re.compile(rf"^(.+?)\s*\(\s*(?:з|с|від|от)\s+{_DATE}\s*\)$", re.I)
ONCE_RE = re.compile(rf"^(.+?)(?:\s+|\s*\(\s*){_DATE}\s*\)?$")
NOTE_RE = re.compile(r"^\s*замість:\s*(.+?)\s*$", re.I)


def _apos(s: str) -> str:
    return re.sub(r"[ʼ’`´]", "'", s)


def name_key(name: str) -> frozenset:
    """«Боршош Денис» == «Денис Боршош»: порядок слів і регістр не важливі."""
    # латинська «i» замість «і» та «ё» замість «е» - звичні описки при ручному вводі
    return frozenset(_apos(name).lower().replace("i", "і").replace("ё", "е").split())


def same_person(a: str, b: str) -> bool:
    return bool(a.strip()) and name_key(a) == name_key(b)


FOLD = str.maketrans("іїыiєэёґ", "ииииееег")


def _alike(a: str, b: str) -> float:
    """Наскільки схожі два слова; українське й російське написання («Гордына» / «Гордина») - те саме."""
    a, b = (re.sub("['ьъ]", "", _apos(w).lower()).translate(FOLD) for w in (a, b))
    return SequenceMatcher(None, a, b).ratio()


def resolve_date(day: int, month: int, today: date) -> date:
    """Дата без року: найближча до сьогодні (грудень у січні - минулий рік)."""
    options = [date(y, month, day) for y in (today.year - 1, today.year, today.year + 1)]
    return min(options, key=lambda d: abs((d - today).days))


@dataclass
class Slot:
    start: str          # "14:00"
    end: str
    rows: list          # 0-based індекси рядків блоку

    @property
    def key(self) -> str:
        return self.start.replace(":", "")

    @property
    def label(self) -> str:
        return f"{self.start}–{self.end}"


@dataclass
class Entry:
    row: int
    col: int
    weekday: int
    slot: Slot
    name: str
    kind: str                  # weekly | once | replaced
    date: date | None = None   # для once / replaced; у weekly - «починаючи з» (або None)
    sub: str = ""              # хто замінює (replaced)

    @property
    def text(self) -> str:
        if self.kind == "once":
            return f"{self.name} {self.date:%d.%m}"
        if self.kind == "replaced":   # у клітинці той, хто фактично стоїть; постійний - у примітці
            return f"{self.sub} {self.date:%d.%m}"
        return f"{self.name} (з {self.date:%d.%m})" if self.date else self.name

    @property
    def note(self) -> str:
        return f"замість: {self.name}" if self.kind == "replaced" else ""

    @property
    def change(self) -> tuple:
        return self.row, self.col, self.text, self.note

    def person_on(self, d: date) -> str | None:
        """Хто фактично стоїть у цій клітинці в дату d."""
        if self.kind == "once":
            return self.name if self.date == d else None
        if self.kind == "replaced" and self.date == d:
            return self.sub
        if self.kind == "weekly" and self.date and d < self.date:   # «з 09.01»: раніше ще не стоїть
            return None
        return self.name


def parse_cell(text: str, today: date) -> tuple:
    """-> (kind, name, date, sub)"""
    text = " ".join(text.replace("<", "").replace(">", "").split())   # без «<»: імена йдуть у HTML-повідомлення
    for regex, kind in ((REPL_RE, "replaced"), (SINCE_RE, "weekly"), (ONCE_RE, "once")):
        m = regex.match(text)
        if m:
            try:
                d = resolve_date(int(m[2]), int(m[3]), today)
            except ValueError:   # 31.02 і т.п. - вважаємо просто текстом
                break
            return kind, m[1].strip(), d, (m[4].strip() if kind == "replaced" else "")
    return "weekly", text, None, ""


@dataclass
class Grid:
    days: dict                  # col -> weekday (0=Пн)
    slots: list
    cells: dict = field(default_factory=dict)   # (row, col) -> text
    today: date = None
    notes: dict = field(default_factory=dict)   # (row, col) -> примітка

    def col_of(self, weekday: int) -> int:
        col = next((c for c, w in self.days.items() if w == weekday), None)
        if col is None:
            raise ValueError(f"немає дня {weekday}")
        return col

    def slot_by_key(self, key: str) -> Slot:
        s = next((s for s in self.slots if s.key == key), None)
        if not s:   # години в таблиці змінили, а кнопка стара
            raise ValueError(f"немає години {key}")
        return s

    def entries(self, weekday=None, slot=None) -> list:
        out = []
        for s in self.slots:
            if slot and s.key != slot.key:
                continue
            for col, w in self.days.items():
                if weekday is not None and w != weekday:
                    continue
                for r in s.rows:
                    text = self.cells.get((r, col), "").strip()
                    if text:
                        kind, name, d, sub = parse_cell(text, self.today)
                        note = NOTE_RE.match(self.notes.get((r, col), ""))
                        if kind == "once" and note:
                            kind, name, sub = "replaced", note[1], name
                        out.append(Entry(r, col, w, s, name, kind, d, sub))
        return out

    def entry_at(self, row: int, col: int):
        return next((e for e in self.entries() if (e.row, e.col) == (row, col)), None)

    def free_cells(self, weekday: int, slot: Slot) -> list:
        col = self.col_of(weekday)
        return [(r, col) for r in slot.rows if not self.cells.get((r, col), "").strip()]

    def people_on(self, d: date, slot: Slot) -> list:
        return [p for e in self.entries(d.weekday(), slot) if (p := e.person_on(d))]

    def of_person(self, name: str) -> list:
        """Записи людини: свої клітинки + де вона когось замінює."""
        return [e for e in self.entries()
                if same_person(e.name, name) or (e.kind == "replaced" and same_person(e.sub, name))]

    def similar(self, name: str) -> list:
        """Записи (по одному на ім'я), де прізвище таке саме чи майже таке: «Сірмай Саша» для «Сірмай Олександр»."""
        words, best = name.split(), {}
        for e in self.entries():
            w = e.name.split()
            if w and (max(_alike(words[0], x) for x in w) >= 0.8 or _alike(words[-1], w[0]) >= 0.8):
                best.setdefault(name_key(e.name), e)
        def total(e):
            return sum(max(_alike(x, y) for y in e.name.split()) for x in words)
        return sorted(best.values(), key=total, reverse=True)

    def cleanup_changes(self) -> list:
        """Минулі разові записи стерти, минулі заміни зняти, «з дати», що настала, - просто ім'я.
        -> [(row, col, text)] (примітку стерти)"""
        out = []
        for e in self.entries():
            if e.date and e.date < self.today:
                out.append((e.row, e.col, "" if e.kind == "once" else e.name))
        return out

    def rename_changes(self, old: str, new: str) -> list:
        out = []
        for e in self.of_person(old):
            e2 = replace(e, name=new if same_person(e.name, old) else e.name,
                         sub=new if same_person(e.sub, old) else e.sub)
            out.append(e2.change)
        return out


def with_sub(e: Entry, d: date, sub: str) -> tuple:
    """Зміна клітинки (row, col, text, note) після того, як sub погодився замінити e в дату d."""
    if e.kind == "once":
        return e.row, e.col, f"{sub} {d:%d.%m}"
    return replace(e, kind="replaced", date=d, sub=sub).change


def _weekday(header: str):
    h = _apos(header).strip().lower()
    return next((i for i, ps in enumerate(DAY_PREFIXES) if h.startswith(ps)), None)


def parse_grid(values: list, merges: list, today: date, notes: dict = None) -> Grid:
    """values - рядки листа; merges - об'єднання з Sheets API (0-based, end exclusive)."""
    days = {}
    for row in values:
        found = {c: w for c, v in enumerate(row) if c and (w := _weekday(v)) is not None}
        if len(found) >= 5:
            days = found
            break
    if not days:
        raise ValueError("Не знайдено рядок з днями тижня")

    labels = [(r, m) for r, row in enumerate(values) if row and (m := SLOT_RE.search(row[0]))]
    slots = []
    for i, (r, m) in enumerate(labels):
        merged = next((g for g in merges if g.get("startColumnIndex", 0) == 0
                       and g["startRowIndex"] == r and g["endRowIndex"] - r > 1), None)
        if merged:
            end = merged["endRowIndex"]
        else:  # ponytail: без об'єднання блок триває до наступної мітки або 4 рядки
            end = labels[i + 1][0] if i + 1 < len(labels) else min(r + 4, len(values))
        slots.append(Slot(f"{int(m[1]):02}:{m[2]}", f"{int(m[3]):02}:{m[4]}", list(range(r, end))))

    cells = {(r, c): v for r, row in enumerate(values) for c, v in enumerate(row) if c in days}
    return Grid(days, slots, cells, today, notes or {})


# ---------- робота з Google API ----------

MEMBERS_HEADER = ["tg_id", "username", "Ім'я", "Сповіщення", "Зареєстровано", "Мова", "Нагадування"]
LOG_HEADER = ["Час", "tg_id", "Ім'я", "Дія"]


class SheetChanged(Exception):
    """Клітинку щойно змінили (вручну в таблиці) - дію треба повторити з актуальним розкладом."""


class Store:
    """Читання - з копії в пам'яті (бот оновлює її фоном, refresh), тож кнопки не чекають Google.
    Запис - одразу в таблицю, але спершу звіряємо клітинки зі свіжою таблицею, щоб не затерти ручну правку."""

    def __init__(self, creds_path: str, sheet_id: str, grid_title: str = "NEW"):
        import gspread
        gc = gspread.service_account(filename=creds_path)
        gc.set_timeout(10)   # Google часом «зависає» - не чекаємо вічно
        self.sh = gc.open_by_key(sheet_id)
        self.ws = self.sh.worksheet(grid_title)
        self.members_ws = self._tab("Учасники", MEMBERS_HEADER)
        self.log_ws = self._tab("Журнал", LOG_HEADER)
        self._grid = self._rows = None   # (час, ...) копії сітки й учасників
        self._ver = 0                    # росте з кожним записом: старіша фонова копія його не перезапише
        self._bg = ThreadPoolExecutor(1)   # журнал пишемо фоном, по черзі
        self.refresh()

    def _tab(self, title, header):
        import gspread
        try:
            ws = self.sh.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = self.sh.add_worksheet(title, rows=1000, cols=len(header))
        if ws.col_count < len(header):
            ws.add_cols(len(header) - ws.col_count)
        if ws.row_values(1) != header:   # службова вкладка бота: заголовок завжди актуальний
            ws.update([header], "A1")
        return ws

    def refresh(self):
        """Свіжа копія сітки й учасників. Бот кличе фоном кожні ~15 с; помилка Google - лишається стара."""
        ver, at = self._ver, time.time()
        values = _retry(self.ws.get_all_values)
        meta = _retry(self.sh.fetch_sheet_metadata, params={
            "fields": "sheets(properties.sheetId,merges,data.rowData.values.note)",
            "ranges": f"'{self.ws.title}'"})
        sheet = next(s for s in meta["sheets"] if s["properties"]["sheetId"] == self.ws.id)
        rows = (sheet.get("data") or [{}])[0].get("rowData", [])
        notes = {(r, c): v["note"] for r, row in enumerate(rows)
                 for c, v in enumerate(row.get("values", [])) if v.get("note")}
        members = _retry(self.members_ws.get_all_values)
        if ver == self._ver:   # ponytail: без блокування; запис посеред оновлення - копія оновиться наступного разу
            self._grid = (at, values, sheet.get("merges", []), notes)
            self._rows = (at, members)

    def _fresh(self):
        """Копію оновлює фонова задача бота. Якщо Google не відповідає - працюємо зі старою і не чекаємо
        його на кожне натискання; читаємо напряму лише коли копії ще немає."""
        if not self._grid:
            self.refresh()

    def grid(self, today: date) -> Grid:
        self._fresh()
        _, values, merges, notes = self._grid
        return parse_grid(values, merges, today, notes)

    def snapshot(self, grid: Grid) -> bytes:
        """PNG сітки точнісінько як у Google-таблиці: експорт діапазону в PDF і растеризація."""
        import io

        import pymupdf
        from gspread.utils import rowcol_to_a1
        from PIL import Image, ImageChops, ImageOps
        last = rowcol_to_a1(max(r for s in grid.slots for r in s.rows) + 1, max(grid.days) + 1)
        url = (f"https://docs.google.com/spreadsheets/d/{self.sh.id}/export?format=pdf&gid={self.ws.id}"
               f"&range=A1:{last}&portrait=false&fitw=true&gridlines=false&printtitle=false&sheetnames=false"
               "&pagenum=UNDEFINED&printnotes=false&top_margin=0&bottom_margin=0&left_margin=0&right_margin=0")
        pdf = self.sh.client.request("get", url).content
        pix = pymupdf.open(stream=pdf, filetype="pdf")[0].get_pixmap(dpi=200)
        img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
        img = img.crop(ImageChops.difference(img, Image.new("RGB", img.size, "white")).getbbox())
        buf = io.BytesIO()
        ImageOps.expand(img, 16, "white").save(buf, "PNG")
        return buf.getvalue()

    def write(self, changes: list):
        """changes: [(row, col, text[, note])] 0-based. Текст - як рядок (щоб «05.12» не стало датою),
        примітка клітинки перезаписується (без note - стирається)."""
        if not changes:
            return
        self._fresh()
        cached = self._grid[1]   # до читання: фонове оновлення не підмінить те, з чим звіряємо
        fresh = _retry(self.ws.get_all_values)
        if any(_cell(fresh, r, c) != _cell(cached, r, c) for r, c, *_ in changes):
            self._ver += 1
            self._grid = (time.time(), fresh, *self._grid[2:])
            raise SheetChanged
        _retry(self.sh.batch_update, {"requests": [{"updateCells": {
            "range": {"sheetId": self.ws.id, "startRowIndex": ch[0], "endRowIndex": ch[0] + 1,
                      "startColumnIndex": ch[1], "endColumnIndex": ch[1] + 1},
            "rows": [{"values": [{"userEnteredValue": {"stringValue": ch[2]},
                                  "note": ch[3] if len(ch) > 3 else ""}]}],
            "fields": "userEnteredValue,note"}} for ch in changes]})
        self._ver += 1
        for r, c, text, *note in changes:   # копію в пам'яті оновлюємо одразу
            while len(fresh) <= r:
                fresh.append([])
            fresh[r] += [""] * (c + 1 - len(fresh[r]))
            fresh[r][c] = text
            if note and note[0]:
                self._grid[3][(r, c)] = note[0]
            else:
                self._grid[3].pop((r, c), None)
        self._grid = (time.time(), fresh, *self._grid[2:])

    # --- учасники ---
    def _members(self) -> list:
        self._fresh()
        return self._rows[1]

    def member(self, tg_id: int):
        for i, row in enumerate(self._members()[1:], start=2):
            if row and row[0] == str(tg_id):
                row = row + [""] * (7 - len(row))
                return {"row": i, "tg_id": tg_id, "username": row[1], "name": _plain(row[2]), "notify": row[3] != "ні",
                        "lang": row[5], "remind": row[6]}
        return None

    def members(self) -> list:
        return [{"tg_id": int(r[0]), "name": _plain(r[2]), "notify": r[3] != "ні", "lang": r[5], "remind": r[6]}
                for r in (r + [""] * (7 - len(r)) for r in self._members()[1:]) if r[0].lstrip("-").isdigit()]

    def find_member(self, name: str):
        return next((m for m in self.members() if same_person(m["name"], name)), None)

    def _set(self, tg_id: int, col: int, *values):
        """Клітинки учасника від стовпця col (0 = A) - у таблицю і в копію."""
        m = self.member(tg_id)
        if m:
            _retry(self.members_ws.update, [list(values)], f"{'ABCDEFG'[col]}{m['row']}")
            self._ver += 1
            row = self._members()[m["row"] - 1]
            row += [""] * (col + len(values) - len(row))
            row[col:col + len(values)] = values

    def set_notify(self, tg_id: int, on: bool):
        self._set(tg_id, 3, "так" if on else "ні")

    def set_remind(self, tg_id: int, value: str):
        """value: «напередодні 19:00, у день 08:00»."""
        self._set(tg_id, 6, value)

    def set_lang(self, tg_id: int, code: str):
        self._set(tg_id, 5, code)

    def save_member(self, tg_id: int, username: str, name: str, lang: str = "uk"):
        if self.member(tg_id):
            return self._set(tg_id, 1, username or "", name)
        row = [str(tg_id), username or "", name, "так", _now(), lang]
        _retry(self.members_ws.append_row, row, value_input_option="RAW")
        self._ver += 1
        self._members().append(row)

    def log(self, tg_id, name, action):
        """Журнал - фоном: дія людини не чекає на Google."""
        row = [_now(), str(tg_id), name, action]
        self._bg.submit(_logged, _retry, self.log_ws.append_row, row, value_input_option="RAW")


def _plain(name: str) -> str:
    return name.replace("<", "").replace(">", "")   # ім'я з вкладки йде в HTML-повідомлення


def _cell(values, r, c) -> str:
    return values[r][c] if r < len(values) and c < len(values[r]) else ""


def _retry(fn, *args, **kw):
    """Google зрідка відповідає 500 чи не відповідає - пробуємо ще раз за секунду."""
    import gspread
    import requests
    try:
        return fn(*args, **kw)
    except (gspread.exceptions.APIError, requests.RequestException) as e:
        code = getattr(getattr(e, "response", None), "status_code", 0) or 0
        if isinstance(e, gspread.exceptions.APIError) and code < 500 and code != 429:
            raise
        time.sleep(1)
        return fn(*args, **kw)


def _logged(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except Exception:
        log.exception("Журнал: не вдалося записати")


TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Kyiv"))


def today() -> date:
    return datetime.now(TZ).date()


def _now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
