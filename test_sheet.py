"""python test_sheet.py - перевірка розбору сітки без мережі."""
from datetime import date

from sheet import Grid, parse_cell, parse_grid, same_person, with_sub

TODAY = date(2026, 12, 4)  # пʼятниця
HEAD = ["", "ПОНЕДЕЛЬНИК", "ВТОРНИК", "СРЕДА", "ЧЕТВЕРГ", "ПЯТНИЦА", "СУББОТА", "ВОСКРЕСЕНЬЕ"]
VALUES = [
    HEAD,
    ["", "Красным выделены окошки..."],
    [" 14:00 - 15:00", "Коваленко Ірина", "", "", "Шевчук Олена", "", "", "Бондар Марія"],
    ["", "Мельник Анна", "", "", "Ткаченко Юлія"],
    ["", "", "", "", "", "", "Петренко Олег 05.12"],
    [],
    [" 15:00 - 16:00", "", "", "", "Савчук Дмитро (10.12 заміна: Мороз Віктор)"],
    [], [], [],
    [" 16:00 - 17:00", "", "Тестенко Олег 01.12", "", "Денис Гончар"],
    [], [], [],
    [], [], [], [],
]
MERGES = [{"startRowIndex": r, "endRowIndex": r + 4, "startColumnIndex": 0, "endColumnIndex": 1} for r in (2, 6, 10)]
MERGES += [{"startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 1, "endColumnIndex": 8},
           {"startRowIndex": 14, "endRowIndex": 18, "startColumnIndex": 0, "endColumnIndex": 8}]


def grid() -> Grid:
    return parse_grid(VALUES, MERGES, TODAY)


def grid_with_note() -> Grid:
    """Заміна у новому форматі: у клітинці той, хто стоїть, постійний - у примітці."""
    v = [list(r) for r in VALUES]
    v[2][1] = "Мороз Віктор 07.12"
    return parse_grid(v, MERGES, TODAY, {(2, 1): "замість: Коваленко Ірина"})


def test_layout():
    g = grid()
    assert g.days == {1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 6: 5, 7: 6}
    assert [(s.label, s.rows) for s in g.slots] == [
        ("14:00–15:00", [2, 3, 4, 5]), ("15:00–16:00", [6, 7, 8, 9]), ("16:00–17:00", [10, 11, 12, 13])]
    # без об'єднань - до наступної мітки
    assert parse_grid(VALUES, [], TODAY).slots[0].rows == [2, 3, 4, 5]


def test_cells():
    assert parse_cell("Петренко Олег 05.12", TODAY)[:3] == ("once", "Петренко Олег", date(2026, 12, 5))
    assert parse_cell("Іван 28.12", date(2027, 1, 3))[2] == date(2026, 12, 28)
    assert parse_cell("Іван 31.02", TODAY)[0] == "weekly"
    k, n, d, sub = parse_cell("Савчук Дмитро (10.12 заміна: Мороз Віктор)", TODAY)
    assert (k, n, d, sub) == ("replaced", "Савчук Дмитро", date(2026, 12, 10), "Мороз Віктор")
    assert parse_cell("Савчук Дмитро (10.12 → Мороз Віктор)", TODAY)[3] == "Мороз Віктор"
    assert same_person("Денис Гончар", "гончар  денис") and not same_person("", "")
    assert same_person("Пʼятак Ольга", "П'ятак Ольга")


def test_people_and_free():
    g = grid()
    s14, s15 = g.slots[0], g.slots[1]
    assert g.people_on(date(2026, 12, 5), s14) == ["Петренко Олег"]     # сб, разово
    assert g.people_on(date(2026, 12, 12), s14) == []                   # наступна сб - нікого
    assert g.people_on(date(2026, 12, 10), s15) == ["Мороз Віктор"]     # чт, заміна
    assert g.people_on(date(2026, 12, 17), s15) == ["Савчук Дмитро"]
    assert len(g.free_cells(0, s14)) == 2 and len(g.free_cells(5, s14)) == 3


def test_person_cleanup_rename():
    g = grid()
    assert [e.kind for e in g.of_person("Мороз Віктор")] == ["replaced"]
    assert sorted(g.cleanup_changes()) == [(10, 2, "")]                # 01.12 минуло
    g.today = date(2026, 12, 11)
    assert sorted(g.cleanup_changes()) == [(4, 6, ""), (6, 4, "Савчук Дмитро"), (10, 2, "")]
    # старий текстовий формат при перейменуванні переходить у новий (з приміткою)
    assert grid().rename_changes("Віктор Мороз", "Мороз Віталій") == [
        (6, 4, "Мороз Віталій 10.12", "замість: Савчук Дмитро")]


def test_note_replacement():
    g = grid_with_note()
    e = g.entry_at(2, 1)
    assert (e.kind, e.name, e.sub, e.date) == ("replaced", "Коваленко Ірина", "Мороз Віктор", date(2026, 12, 7))
    assert g.people_on(date(2026, 12, 7), g.slots[0]) == ["Мороз Віктор", "Мельник Анна"]
    assert g.people_on(date(2026, 12, 14), g.slots[0]) == ["Коваленко Ірина", "Мельник Анна"]
    assert [x.name for x in g.of_person("Мороз Віктор")] == ["Коваленко Ірина", "Савчук Дмитро"]
    g.today = date(2026, 12, 8)
    assert (2, 1, "Коваленко Ірина") in g.cleanup_changes()          # повернути постійного, примітку стерти
    # примітка без дати в клітинці - звичайний щотижневий запис
    assert parse_grid(VALUES, MERGES, TODAY, {(3, 1): "замість: Хтось"}).entry_at(3, 1).kind == "weekly"



def test_with_sub():
    g = grid()
    weekly = g.entry_at(2, 1)        # Коваленко Ірина, пн 14:00
    once = g.entry_at(4, 6)          # Петренко Олег 05.12
    assert with_sub(weekly, date(2026, 12, 7), "Мороз Віктор") == (2, 1, "Мороз Віктор 07.12", "замість: Коваленко Ірина")
    assert with_sub(once, date(2026, 12, 5), "Мороз Віктор") == (4, 6, "Мороз Віктор 05.12")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
