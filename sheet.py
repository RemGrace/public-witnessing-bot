"""Google-таблиця як єдине джерело правди: розбір сітки, записи, очищення.

Формат клітинки:
  "Прізвище Ім'я"                         - щотижня
  "Прізвище Ім'я 12.12"                   - разово на дату
  "Інший Ім'я 12.12" + примітка «замість: Прізвище Ім'я»
                                         - заміна: 12.12 стоїть інший, потім клітинка
                                           повертається до «Прізвище Ім'я»
  "Прізвище Ім'я (12.12 → Інший Ім'я)"   - те саме, написане вручну (теж читається)
"""

from __future__ import annotations
import os
import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

DAY_PREFIXES = [("пон",), ("вів", "вто"), ("сер", "сре"), ("чет",),
                ("п'я", "пят", "пя"), ("суб",), ("нед", "вос")]
SLOT_RE = re.compile(r"(\d{1,2})[:.](\d{2})\s*[-–—]\s*(\d{1,2})[:.](\d{2})")
REPL_RE = re.compile(r"^(.+?)\s*\((\d{1,2})\.(\d{1,2})\s*(?:→|->|заміна:)\s*(.+?)\)\s*$", re.I)
ONCE_RE = re.compile(r"^(.+?)\s+(\d{1,2})\.(\d{1,2})\.?$")
NOTE_RE = re.compile(r"^\s*замість:\s*(.+?)\s*$", re.I)


def _apos(s: str) -> str:
    return re.sub(r"[ʼ’`´]", "'", s)


def name_key(name: str) -> frozenset:
    """«Боршош Денис» == «Денис Боршош»: порядок слів і регістр не важливі."""
    return frozenset(_apos(name).lower().split())


def same_person(a: str, b: str) -> bool:
    return bool(a.strip()) and name_key(a) == name_key(b)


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
    date: date | None = None   # для once / replaced
    sub: str = ""              # хто замінює (replaced)

    @property
    def text(self) -> str:
        if self.kind == "once":
            return f"{self.name} {self.date:%d.%m}"
        if self.kind == "replaced":   # у клітинці той, хто фактично стоїть; постійний - у примітці
            return f"{self.sub} {self.date:%d.%m}"
        return self.name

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
        return self.name


def parse_cell(text: str, today: date) -> tuple:
    """-> (kind, name, date, sub)"""
    text = " ".join(text.split())
    for regex, kind in ((REPL_RE, "replaced"), (ONCE_RE, "once")):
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
        return next(c for c, w in self.days.items() if w == weekday)

    def slot_by_key(self, key: str) -> Slot:
        return next(s for s in self.slots if s.key == key)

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

    def cleanup_changes(self) -> list:
        """Минулі разові записи стерти, минулі заміни зняти. -> [(row, col, text)] (примітку стерти)"""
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


class Store:
    def __init__(self, creds_path: str, sheet_id: str, grid_title: str = "NEW"):
        import gspread
        self.sh = gspread.service_account(filename=creds_path).open_by_key(sheet_id)
        self.ws = self.sh.worksheet(grid_title)
        self.members_ws = self._tab("Учасники", MEMBERS_HEADER)
        self.log_ws = self._tab("Журнал", LOG_HEADER)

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

    def grid(self, today: date) -> Grid:
        values = self.ws.get_all_values()
        meta = self.sh.fetch_sheet_metadata(params={
            "fields": "sheets(properties.sheetId,merges,data.rowData.values.note)",
            "ranges": f"'{self.ws.title}'"})
        sheet = next(s for s in meta["sheets"] if s["properties"]["sheetId"] == self.ws.id)
        rows = (sheet.get("data") or [{}])[0].get("rowData", [])
        notes = {(r, c): v["note"] for r, row in enumerate(rows)
                 for c, v in enumerate(row.get("values", [])) if v.get("note")}
        return parse_grid(values, sheet.get("merges", []), today, notes)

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
        if changes:
            self.sh.batch_update({"requests": [{"updateCells": {
                "range": {"sheetId": self.ws.id, "startRowIndex": ch[0], "endRowIndex": ch[0] + 1,
                          "startColumnIndex": ch[1], "endColumnIndex": ch[1] + 1},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": ch[2]},
                                      "note": ch[3] if len(ch) > 3 else ""}]}],
                "fields": "userEnteredValue,note"}} for ch in changes]})

    # --- учасники ---
    def member(self, tg_id: int):
        for i, row in enumerate(self.members_ws.get_all_values()[1:], start=2):
            if row and row[0] == str(tg_id):
                row += [""] * (7 - len(row))
                return {"row": i, "tg_id": tg_id, "username": row[1], "name": row[2], "notify": row[3] != "ні",
                        "lang": row[5], "remind": row[6]}
        return None

    def members(self) -> list:
        rows = self.members_ws.get_all_values()[1:]
        return [{"tg_id": int(r[0]), "name": r[2], "notify": r[3] != "ні", "lang": r[5], "remind": r[6]}
                for r in (r + [""] * (7 - len(r)) for r in rows) if r[0].lstrip("-").isdigit()]

    def find_member(self, name: str):
        return next((m for m in self.members() if same_person(m["name"], name)), None)

    def set_notify(self, tg_id: int, on: bool):
        m = self.member(tg_id)
        if m:
            self.members_ws.update([["так" if on else "ні"]], f"D{m['row']}")

    def set_remind(self, tg_id: int, value: str):
        """value: «напередодні 19:00» або «у день 08:00»."""
        m = self.member(tg_id)
        if m:
            self.members_ws.update([[value]], f"G{m['row']}")

    def set_lang(self, tg_id: int, code: str):
        m = self.member(tg_id)
        if m:
            self.members_ws.update([[code]], f"F{m['row']}")

    def save_member(self, tg_id: int, username: str, name: str, lang: str = "uk"):
        m = self.member(tg_id)
        if m:
            self.members_ws.update([[username or "", name]], f"B{m['row']}")
        else:
            self.members_ws.append_row([str(tg_id), username or "", name, "так", _now(), lang],
                                       value_input_option="RAW")

    def log(self, tg_id, name, action):
        self.log_ws.append_row([_now(), str(tg_id), name, action], value_input_option="RAW")


TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Kyiv"))


def today() -> date:
    return datetime.now(TZ).date()


def _now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
