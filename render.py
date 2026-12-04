"""Картинка розкладу на найближчі 7 днів (PNG)."""
import io
from datetime import date, timedelta

from PIL import Image, ImageDraw, ImageFont

from sheet import Grid

DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Нд"]
FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans{}.ttf", "C:/Windows/Fonts/arial{}.ttf"]
BG, INK, GREY, LINE = "#ffffff", "#1f2937", "#6b7280", "#d1d5db"
OK, LOW, EMPTY = "#dcfce7", "#fef3c7", "#fee2e2"


def _font(size, bold=False):
    for f in FONTS:
        try:
            return ImageFont.truetype(f.format(("-Bold" if "dejavu" in f else "bd") if bold else ""), size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _fit(draw, text, font, width):
    while draw.textlength(text, font=font) > width and len(text) > 1:
        text = text[:-2] + "…"
    return text


def render(grid: Grid, start: date, min_people: int = 2, days: int = 7) -> bytes:
    """Вертикально, щоб на телефоні було читабельно: дні - рядки, години - стовпці."""
    f, fb, fs = _font(19), _font(20, True), _font(16)
    line = 26
    max_rows = max(len(s.rows) for s in grid.slots)
    day_w, col_w, head_h, title_h = 120, 230, 44, 56
    row_h = max_rows * line + 14
    w = day_w + col_w * len(grid.slots)
    h = title_h + head_h + row_h * days + 44
    img = Image.new("RGB", (w, h), BG)
    d = ImageDraw.Draw(img)
    dates = [start + timedelta(i) for i in range(days)]

    d.text((14, 16), f"Розклад стенду · {dates[0]:%d.%m}–{dates[-1]:%d.%m}", font=_font(24, True), fill=INK)
    for j, slot in enumerate(grid.slots):
        d.text((day_w + j * col_w + 12, title_h + 10), slot.label, font=fb, fill=INK)
    for i, day in enumerate(dates):
        y = title_h + head_h + i * row_h
        d.text((12, y + 10), DAYS[day.weekday()], font=fb, fill=INK)
        d.text((12, y + 36), f"{day:%d.%m}", font=fs, fill=GREY)
        for j, slot in enumerate(grid.slots):
            x = day_w + j * col_w
            people = grid.people_on(day, slot)
            fill = OK if len(people) >= min_people else LOW if people else EMPTY
            d.rectangle([x, y, x + col_w, y + row_h], fill=fill, outline=LINE)
            for k, p in enumerate(people[:max_rows]):
                d.text((x + 10, y + 8 + k * line), _fit(d, p, f, col_w - 20), font=f, fill=INK)
            free = len(slot.rows) - len(people)
            if free > 0:
                d.text((x + 10, y + 8 + len(people) * line), f"+ вільно: {free}", font=fs, fill=GREY)
    y = h - 32
    for k, (color, label) in enumerate([(OK, "достатньо людей"), (LOW, f"менше {min_people}"), (EMPTY, "нікого")]):
        x = 14 + k * 260
        d.rectangle([x, y, x + 18, y + 18], fill=color, outline=LINE)
        d.text((x + 26, y), label, font=fs, fill=GREY)

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


if __name__ == "__main__":  # python render.py -> schedule.png з тестової сітки
    from test_sheet import TODAY, grid
    open("schedule.png", "wb").write(render(grid(), TODAY))
    print("schedule.png")
