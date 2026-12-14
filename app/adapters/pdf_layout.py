"""Read selectable PDF text in page coordinates for new review evidence."""
from collections import Counter
from dataclasses import dataclass
import io
import math
import unicodedata

from pypdf import PdfReader
from pypdf.errors import PyPdfError


@dataclass(frozen=True)
class TextRun:
    x: float
    y: float
    size: float
    text: str


def _text_characters(text):
    return Counter(char for char in text if not char.isspace())


def _page_coordinates(page):
    rotation = page.rotation % 360
    left, bottom, right, top = map(float, page.cropbox)
    width, height = right - left, top - bottom

    def coordinates(x, y):
        x, y = x - left, y - bottom
        if rotation == 90:
            return y, width - x
        if rotation == 180:
            return width - x, height - y
        if rotation == 270:
            return height - y, x
        return x, y

    out_width, out_height = (height, width) if rotation in (90, 270) else (width, height)
    return coordinates, out_width, out_height


def _visual_lines(runs):
    """Retain the original wording while ordering runs by baseline and position."""
    lines = []
    for run in sorted(runs, key=lambda item: -item.y):
        if lines:
            anchor = lines[-1][0]
            tolerance = max(1.0, min(anchor.size, run.size) * 0.43)
            if anchor.y - run.y <= tolerance:
                lines[-1].append(run)
                continue
        lines.append([run])
    return '\n'.join(_join_line(sorted(line, key=lambda item: item.x)) for line in lines)


def _join_line(line):
    # Many CJK PDFs position each character separately. Keep adjacent glyphs
    # together and keep a space across field boundaries.
    def full_width(char):
        return unicodedata.east_asian_width(char) in ('W', 'F')

    together = [line[0].text]
    for previous, current in zip(line, line[1:]):
        width = sum(1 if full_width(char) else .54 for char in previous.text) * previous.size
        gap = current.x - previous.x - width
        adjoining = (full_width(previous.text[-1]) and full_width(current.text[0])
                     and -.42 * previous.size <= gap <= .38 * previous.size)
        together.append(('' if adjoining else ' ') + current.text)
    return ''.join(together)


def _page_text(page):
    position, width, height = _page_coordinates(page)
    runs = []
    uncertain = False
    previous_origin = None

    def origin(cm, tm):
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        return position(x, y)

    def shown(operator, _operands, cm, tm):
        nonlocal previous_origin, uncertain
        if operator not in (b"Tj", b"TJ", b"'", b'"'):
            return
        here = origin(cm, tm)
        # When several drawing commands arrive in one extractor callback, a
        # backward jump cannot be placed reliably from that callback's origin.
        if previous_origin and abs(previous_origin[1] - here[1]) <= 0.5 and here[0] < previous_origin[0] - 0.5:
            uncertain = True
        previous_origin = here

    def visit(text, cm, tm, _font, font_size):
        nonlocal uncertain, previous_origin
        text = text.strip()
        if not text:
            return
        previous_origin = None
        left, baseline = origin(cm, tm)
        dx = tm[0] * cm[0] + tm[1] * cm[2]
        dy = tm[0] * cm[1] + tm[1] * cm[3]
        base_x, base_y = position(0, 0)
        right, next_y = position(dx, dy)
        advance, rise = right - base_x, next_y - base_y
        size = abs(font_size) * math.hypot(dx, dy)
        if (not all(math.isfinite(value) for value in (left, baseline, advance, next_y, size))
                or not 0 < size <= 512 or advance <= 0 or abs(rise) > advance * 0.15
                or left < -size or left > width + size or baseline < -size or baseline > height + size
                or len(text.splitlines()) != 1):
            uncertain = True
            return
        runs.append(TextRun(left, baseline, size, text))

    raw = page.extract_text(visitor_text=visit, visitor_operand_after=shown) or ''
    if uncertain or not runs or _text_characters(raw) != _text_characters(''.join(run.text for run in runs)):
        return None
    return _visual_lines(runs)


def layout_pages(data):
    """Return None for pages that need the original to be inspected."""
    try:
        pages = PdfReader(io.BytesIO(data)).pages
        count = len(pages)
    except (PyPdfError, ValueError, TypeError, KeyError, OSError):
        return []
    result = []
    for index in range(count):
        try:
            result.append(_page_text(pages[index]))
        except (PyPdfError, ValueError, TypeError, IndexError, KeyError, OverflowError):
            result.append(None)
    return result
