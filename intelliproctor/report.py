"""PDF report for one session.

The score, verdict and explanations come from :func:`services.score_session`, the same call the
dashboard makes, and are printed as-is, so the two can't disagree. Layout mirrors the dashboard:
score, why, timeline, event log, snapshots.
"""

from __future__ import annotations

import io
import logging
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import current_app, has_request_context, url_for
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Flowable,
    Frame,
    KeepTogether,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from . import access, event_text, exam_lock
from .audit import log_dict
from .exams import result_breakdown
from .grading import format_marks
from .identity import identity_detail, roster_photo_for
from .ladder import auto_end_threshold
from .models import Event, ExamSession, utcnow
from .outcome import DEFAULT_MIN_INTEGRITY, NEEDS_REVIEW, NOT_ELIGIBLE, session_outcome
from .outcome import LABELS as OUTCOME_LABELS
from .rules import load_rules
from .scoring import ScoreResult, format_points, format_seconds
from .services import score_session, status_label
from .storage import StorageError

log = logging.getLogger(__name__)

FONT_DIR = Path(__file__).parent / "assets" / "fonts"
SANS, BOLD, MONO = "InstrumentSans-Regular", "InstrumentSans-SemiBold", "JetBrainsMono-Regular"
# The condensed display face, for the big numerals only (its latin subset has no other scripts).
DISPLAY = "BigShouldersDisplay-ExtraBold"

# The dashboard's colours on paper: ink for data, red pen for a problem, highlighter for what
# a person should look at. No grid, so it prints clean.
PAPER = HexColor("#f5f2ea")
INK = HexColor("#1c2a5e")
MUTED = HexColor("#5e6480")
PENCIL = HexColor("#8a8f99")
LINE = HexColor("#dde3ee")
TRACK = HexColor("#fbf9f3")
RED_PEN = HexColor("#c8102e")
HIGHLIGHTER = HexColor("#ffe14d")
# Told apart by glyph first (draw_glyph); colour only backs it up. Medium is ink on highlighter.
SEVERITY = {"high": RED_PEN, "medium": INK, "low": PENCIL}
RANK = {"high": 0, "medium": 1, "low": 2}
LETTERS = "ABCDEF"
ANSWER_STATUS = {"correct": "Right", "wrong": "Wrong", "blank": "Blank"}

MARGIN = 18 * mm
WIDTH = A4[0] - 2 * MARGIN
SNAPSHOT_COLUMNS = 3
MAX_SNAPSHOTS = 60
TICK_STEPS = (5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200)

BODY = ParagraphStyle("body", fontName=SANS, fontSize=9.5, leading=13.5, textColor=INK)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=8, leading=11, textColor=MUTED)
TITLE = ParagraphStyle("title", parent=BODY, fontName=BOLD, fontSize=22, leading=26)
HEADING = ParagraphStyle("heading", parent=BODY, fontName=BOLD, fontSize=12, leading=16,
                         spaceBefore=16, spaceAfter=6)
NOTE = ParagraphStyle("note", parent=BODY, leftIndent=8, borderPadding=(2, 0, 2, 0))
DECISION = ParagraphStyle("decision", parent=BODY, fontName=DISPLAY, fontSize=26, leading=28)
DECISION_ALERT = ParagraphStyle("decision_alert", parent=DECISION, textColor=RED_PEN)
DECISION_REVIEW = ParagraphStyle("decision_review", parent=DECISION, backColor=HIGHLIGHTER,
                                 borderPadding=(0, 5, 3, 5), leftIndent=5)
LABEL = ParagraphStyle("label", parent=BODY, fontName=MONO, fontSize=7, leading=10, textColor=MUTED)
CELL = ParagraphStyle("cell", parent=BODY, fontSize=8.5, leading=11.5)
ROW = ParagraphStyle("row", parent=BODY, fontSize=8.5, leading=11)
HEAD = ParagraphStyle("head", parent=SMALL, fontName=BOLD)


def _register_fonts() -> None:
    if SANS not in pdfmetrics.getRegisteredFontNames():
        for name in (SANS, BOLD, MONO, DISPLAY):
            pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / f"{name}.ttf")))


def printable(text: str, font: str = SANS) -> str:
    """Swap characters the embedded font can't draw for "?", so nothing prints as a blank box."""
    glyphs = pdfmetrics.getFont(font).face.charToGlyph
    return "".join(c if ord(c) in glyphs or c.isspace() else "?"
                   for c in unicodedata.normalize("NFC", text or ""))


def clock(ms: float) -> str:
    total = int(ms // 1000)
    hours, rest = divmod(total, 3600)
    tail = f"{rest // 60:02d}:{rest % 60:02d}"
    return f"{hours}:{tail}" if hours else f"{rest // 60}:{rest % 60:02d}"


def resolve_tz(name: str | None) -> ZoneInfo | None:
    """The reviewer's time zone, or None (meaning UTC) when it's missing or unknown."""
    try:
        return ZoneInfo(name) if name else None
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


# --------------------------------------------------------------------------- drawing

def draw_glyph(canvas: Canvas, level: str, x: float, y: float, size: float = 5.5) -> None:
    """Severity shape: square = high, triangle = medium, ring = low (as on the dashboard)."""
    canvas.saveState()
    if level == "medium":
        canvas.setFillColor(HIGHLIGHTER)
        canvas.rect(x - 2, y - 2, size + 4, size + 4, stroke=0, fill=1)
    canvas.setFillColor(SEVERITY[level])
    canvas.setStrokeColor(SEVERITY[level])
    if level == "high":
        canvas.rect(x, y, size, size, stroke=0, fill=1)
    elif level == "medium":
        path = canvas.beginPath()
        path.moveTo(x, y)
        path.lineTo(x + size, y)
        path.lineTo(x + size / 2, y + size)
        path.close()
        canvas.drawPath(path, stroke=0, fill=1)
    else:
        canvas.setLineWidth(1.2)
        canvas.circle(x + size / 2, y + size / 2, size / 2 - 0.6, stroke=1, fill=0)
    canvas.restoreState()


def draw_page(c: Canvas, _doc) -> None:
    """Paper to the edges, with an answer sheet's red margin line down the left."""
    c.saveState()
    c.setFillColor(PAPER)
    c.rect(0, 0, *A4, stroke=0, fill=1)
    c.setStrokeColor(RED_PEN)
    c.setStrokeAlpha(0.6)
    c.setLineWidth(1.4)
    c.line(MARGIN - 13, 0, MARGIN - 13, A4[1])
    c.restoreState()


class SeverityLabel(Flowable):
    def __init__(self, level: str):
        super().__init__()
        self.level = level
        self.width, self.height = 48, 10

    def draw(self):
        draw_glyph(self.canv, self.level, 0, 1.5)
        self.canv.setFillColor(INK)
        self.canv.setFont(SANS, 8.5)
        self.canv.drawString(9, 1.5, self.level.capitalize())


def draw_wave(c: Canvas, x: float, y: float, width: float) -> None:
    """The marker's wavy underline, in red pen."""
    step, height = 3.2, 1.7
    path = c.beginPath()
    path.moveTo(x, y)
    for i in range(int(width / step)):
        x0, turn = x + i * step, height if i % 2 else -height
        path.curveTo(x0 + step * 0.35, y + turn, x0 + step * 0.65, y + turn, x0 + step, y)
    c.saveState()
    c.setStrokeColor(RED_PEN)
    c.setLineWidth(1.3)
    c.drawPath(path, stroke=1, fill=0)
    c.restoreState()


def draw_stamp(c: Canvas, right: float, y: float, verdict: str) -> None:
    """The verdict as a rubber stamp ending at ``right``: Flagged in red pen and crooked,
    Review in ink on highlighter and crooked the other way, Clean thin and straight."""
    word = verdict.capitalize()
    size, pad = 15, 7
    width = pdfmetrics.stringWidth(word, MONO, size) + 2 * pad
    colour = RED_PEN if verdict == "FLAGGED" else INK
    c.saveState()
    c.translate(right - width / 2 - 2, y + 9)
    c.rotate({"FLAGGED": 2.5, "REVIEW": -2}.get(verdict, 0))
    c.setFillColor(HIGHLIGHTER if verdict == "REVIEW" else TRACK)
    c.setStrokeColor(colour)
    c.setLineWidth(0.8 if verdict == "CLEAN" else 1.8)
    c.roundRect(-width / 2, -12, width, 24, 2.5, stroke=1, fill=1)
    c.setFillColor(colour)
    c.setFont(MONO, size)
    c.drawCentredString(0, -5, word)
    c.restoreState()


# The dashboard's heater shield, in its 100 x 120 box (y down).
SHIELD = ((50, 4), (92, 18), ((92, 62), (78, 96), (50, 116)), ((22, 96), (8, 62), (8, 18)))


class ScoreBlock(Flowable):
    """Integrity as a static shield filled to the score, with the exam's line dashed across
    it; the score as a big condensed numeral, with a wavy line under it when it's below; and
    the verdict as a rubber stamp. The liquid is ink, or red pen below the line."""

    SCALE = 0.62  # the shield drawn 62 x 74 pt

    def __init__(self, result: ScoreResult, line: int):
        super().__init__()
        self.result, self.line = result, line
        self.width, self.height = WIDTH, 120 * self.SCALE + 4

    def _point(self, x: float, y: float) -> tuple[float, float]:
        return x * self.SCALE, (120 - y) * self.SCALE + 2

    def _level(self, value: float) -> float:
        return self._point(0, 116 - max(0, min(100, value)) / 100 * 112)[1]

    def draw(self):
        c, score = self.canv, self.result.score
        below = score < self.line
        thresholds = load_rules()["scoring"]["verdict"]

        (x0, y0), (x1, y1), curve1, curve2 = SHIELD
        path = c.beginPath()
        path.moveTo(*self._point(x0, y0))
        path.lineTo(*self._point(x1, y1))
        path.curveTo(*(v for p in curve1 for v in self._point(*p)))
        path.curveTo(*(v for p in curve2 for v in self._point(*p)))
        path.close()
        c.setFillColor(TRACK)
        c.drawPath(path, stroke=0, fill=1)
        c.saveState()
        c.clipPath(path, stroke=0, fill=0)
        c.setFillColor(RED_PEN if below else INK)
        c.rect(0, 0, 100 * self.SCALE, self._level(score), stroke=0, fill=1)
        c.restoreState()
        line_y = self._level(self.line)
        c.setStrokeColor(TRACK)  # paper under the dashes, so they show on the ink liquid too
        c.setLineWidth(2)
        c.line(9 * self.SCALE, line_y, 91 * self.SCALE, line_y)
        c.setStrokeColor(RED_PEN)
        c.setDash(2.4, 1.6)
        c.setLineWidth(0.9)
        c.line(9 * self.SCALE, line_y, 91 * self.SCALE, line_y)
        c.setDash()
        c.setStrokeColor(INK)
        c.setLineWidth(1.4)
        c.drawPath(path, stroke=1, fill=0)

        left = 100 * self.SCALE + 16
        c.setFillColor(INK)
        c.setFont(DISPLAY, 66)
        c.drawString(left, 20, f"{score} ")  # the space keeps copied text readable
        number = pdfmetrics.stringWidth(str(score), DISPLAY, 66)
        c.setFont(MONO, 8)
        c.setFillColor(MUTED)
        c.drawString(left + number + 6, 20, "out of 100")
        c.setFont(SANS, 8.5)
        if below:
            draw_wave(c, left, 15.5, number)
            c.setFillColor(RED_PEN)
            c.drawString(left, 4, f"Below this exam’s line of {self.line}.")
        else:
            c.drawString(left, 6, f"At or above this exam’s line of {self.line}.")

        c.setFillColor(MUTED)
        c.setFont(SANS, 8)
        c.drawRightString(WIDTH, 58, "Verdict")
        c.setFont(MONO, 7)
        c.drawRightString(WIDTH, 6, f"clean from {thresholds['clean_min']}, "
                                    f"review from {thresholds['review_min']}")
        draw_stamp(c, WIDTH, 24, self.result.verdict)


class MarksBlock(Flowable):
    """Marks and percent, a 0-100% bar with a tick at the pass mark, and pass or fail."""

    def __init__(self, awarded, total, percent, passed: bool, pass_percent: int):
        super().__init__()
        self.awarded, self.total, self.percent = awarded, total, percent
        self.passed, self.pass_percent = passed, pass_percent
        self.width, self.height = WIDTH, 50

    def draw(self):
        c = self.canv
        marks = f"{format_marks(self.awarded)} / {format_marks(self.total)}"
        c.setFillColor(INK)
        c.setFont(DISPLAY, 40)
        c.drawString(0, 14, f"{marks} ")
        c.setFont(MONO, 8)
        c.setFillColor(MUTED)
        c.drawString(pdfmetrics.stringWidth(marks, DISPLAY, 40) + 6, 14,
                     f"marks, {format_marks(self.percent)}%")

        left, width, y = 150, WIDTH - 150 - 110, 20
        c.setFillColor(TRACK)
        c.setStrokeColor(MUTED)
        c.setLineWidth(0.5)
        c.rect(left, y, width, 8, stroke=1, fill=1)
        c.setFillColor(INK)
        c.rect(left, y, width * min(float(self.percent), 100) / 100, 8, stroke=0, fill=1)
        x = left + width * self.pass_percent / 100
        c.setStrokeColor(MUTED)
        c.setLineWidth(0.8)
        c.line(x, y - 4, x, y + 12)
        c.setFont(MONO, 7)
        c.setFillColor(MUTED)
        c.drawCentredString(x, y - 12, f"pass {self.pass_percent}%")

        c.setFont(SANS, 8)
        c.drawRightString(WIDTH, 40, "Result")
        c.setFillColor(INK)
        c.setFont(DISPLAY, 28)
        c.drawRightString(WIDTH, 12, "Passed" if self.passed else "Failed")


class Timeline(Flowable):
    """One lane per event type; bars are placed by start time and as wide as they lasted."""

    LABEL, LANE, AXIS = 128, 17, 16
    STOPS = ("auto_ended", "ended_by_admin", "connection_lost")
    RESUMES = ("resume_requested", "resume_approved", "resumed")

    def __init__(self, events: list[Event], start: datetime, total_ms: float,
                 notes: list[tuple[float, str]] = ()):
        super().__init__()
        self.notes = list(notes)  # (ms from the start, log kind): warnings and decisions
        rules = load_rules()["rules"]
        lanes: dict[str, list[Event]] = {}
        for event in events:
            lanes.setdefault(event.type, []).append(event)
        self.lanes = sorted(lanes.items(), key=lambda i: (RANK[i[1][0].severity],
                                                          i[1][0].started_at))
        self.labels = {t: rules.get(t, {}).get("label", t) for t in lanes}
        self.start, self.total = start, total_ms
        rows = len(self.lanes) + (1 if self.notes else 0)
        self.width, self.height = WIDTH, rows * self.LANE + self.AXIS

    def draw(self):
        c, left, span = self.canv, self.LABEL, WIDTH - self.LABEL
        step = next((s for s in TICK_STEPS if self.total / 1000 / s <= 8), TICK_STEPS[-1])
        c.setLineWidth(0.5)
        c.setFont(MONO, 6.5)
        for second in range(0, int(self.total // 1000) + 1, step):
            x = left + span * second * 1000 / self.total
            c.setStrokeColor(LINE)
            c.line(x, self.AXIS, x, self.height)
            c.setFillColor(MUTED)
            draw = c.drawString if second == 0 else c.drawCentredString
            draw(x, 4, clock(second * 1000))
        c.setStrokeColor(MUTED)
        c.line(left, self.AXIS, WIDTH, self.AXIS)
        offset = 0
        if self.notes:
            offset = 1
            y = self.height - self.LANE
            c.setFillColor(INK)
            c.setFont(SANS, 8)
            c.drawString(10, y + 5.5, "Warnings and decisions")
            for at, kind in self.notes:
                x = left + span * min(max(at / self.total, 0), 1)
                filled = kind in self.STOPS or kind in ("resume_approved", "resumed")
                color = PENCIL if kind in self.RESUMES else INK if kind in self.STOPS else MUTED
                c.saveState()
                c.translate(x, y + 8)
                c.rotate(45)
                c.setStrokeColor(color)
                c.setFillColor(color if filled else PAPER)
                c.setLineWidth(1)
                c.rect(-3, -3, 6, 6, stroke=1, fill=1)
                c.restoreState()
        for i, (etype, events) in enumerate(self.lanes):
            y = self.height - (i + 1 + offset) * self.LANE
            draw_glyph(c, events[0].severity, 0, y + 5.5)
            c.setFillColor(INK)
            c.setFont(SANS, 8)
            c.drawString(10, y + 5.5, self.labels[etype])
            for event in events:
                at = max((event.started_at - self.start).total_seconds() * 1000, 0)
                x = left + span * min(at / self.total, 1)
                w = max(span * min(event.duration_ms, self.total - at) / self.total, 1.8)
                medium = event.severity == "medium"  # highlighter, outlined to be seen
                c.setFillColor(HIGHLIGHTER if medium else SEVERITY[event.severity])
                c.setStrokeColor(INK if medium else PAPER)
                c.setLineWidth(0.6)
                c.rect(min(x, WIDTH - w), y + 4, w, 8, stroke=1, fill=1)


class Snapshot(Flowable):
    def __init__(self, data: bytes | None, caption: str, detail: str, level: str, width: float):
        super().__init__()
        self.data, self.caption, self.detail, self.level = data, caption, detail, level
        self.width, self.image_h = width, width * 3 / 4
        self.height = self.image_h + 27

    def draw(self):
        c, base = self.canv, 27
        c.setFillColor(TRACK)
        c.rect(0, base, self.width, self.image_h, stroke=0, fill=1)
        try:
            if not self.data:
                raise ValueError("no image")
            c.drawImage(ImageReader(io.BytesIO(self.data)), 0, base, self.width, self.image_h,
                        preserveAspectRatio=True, anchor="c")
        except Exception:  # a broken image must not cost the reviewer the whole report
            c.setFillColor(MUTED)
            c.setFont(SANS, 8)
            c.drawCentredString(self.width / 2, base + self.image_h / 2,
                                "Snapshot couldn’t be loaded")
        draw_glyph(c, self.level, 0, 14.5)
        c.setFillColor(INK)
        c.setFont(BOLD, 8)
        c.drawString(9, 14.5, self.caption)
        c.setFillColor(MUTED)
        c.setFont(SANS, 7.5)
        c.drawString(9, 4, self.detail)


class IdPhoto(Flowable):
    """One identity photo (square), or a dashed box saying why there isn't one."""

    def __init__(self, data: bytes | None, caption: str, detail: str, missing: str, width: float):
        super().__init__()
        self.data, self.caption, self.detail, self.missing = data, caption, detail, missing
        self.width = width
        self.height = width + 26

    def draw(self):
        c, base, side = self.canv, 26, self.width
        drawn = False
        if self.data:
            try:
                c.setFillColor(TRACK)
                c.rect(0, base, side, side, stroke=0, fill=1)
                c.drawImage(ImageReader(io.BytesIO(self.data)), 0, base, side, side,
                            preserveAspectRatio=True, anchor="c")
                drawn = True
            except Exception:  # a broken image must not cost the reviewer the whole report
                drawn = False
        if not drawn:
            c.setStrokeColor(LINE)
            c.setDash(3, 3)
            c.rect(0, base, side, side, stroke=1, fill=0)
            c.setDash()
            c.setFillColor(MUTED)
            c.setFont(SANS, 7.5)
            c.drawCentredString(side / 2, base + side / 2, self.missing if not self.data
                                else "Photo couldn’t be loaded")
        c.setFillColor(INK)
        c.setFont(BOLD, 8)
        c.drawString(0, 14.5, self.caption)
        c.setFillColor(MUTED)
        c.setFont(SANS, 7.5)
        c.drawString(0, 4, self.detail)


class SimilarityChart(Flowable):
    """Face similarity at each check: dots joined by a line, the threshold dashed, mismatches
    as crosses, skipped checks as ticks on the time axis, open mismatches shaded."""

    def __init__(self, checks: list[tuple[float, float | None, str]], threshold: float,
                 bands: list[tuple[float, float]], total_ms: float):
        super().__init__()
        self.checks, self.threshold, self.bands, self.total = checks, threshold, bands, total_ms
        self.width, self.height = WIDTH, 120

    def draw(self):
        c = self.canv
        left, right, bottom, top = 26, self.width - 4, 16, self.height - 6
        scored = [s for _, s, _ in self.checks if s is not None]
        lo = min([0.0, *scored])

        def x(ms: float) -> float:
            return left + (ms / self.total) * (right - left)

        def y(sim: float) -> float:
            return bottom + (sim - lo) / (1 - lo) * (top - bottom)

        c.setFillColor(HexColor("#f3d9d8"))
        for start, end in self.bands:
            c.rect(x(start), bottom, max(x(end) - x(start), 2), top - bottom, stroke=0, fill=1)
        c.setLineWidth(0.5)
        c.setFont(SANS, 7)
        for value in sorted({lo, 0.5, 1.0}):
            c.setStrokeColor(LINE)
            c.line(left, y(value), right, y(value))
            c.setFillColor(MUTED)
            c.drawRightString(left - 4, y(value) - 2.5, f"{value:.2f}")
        step = next((m for m in (1, 2, 5, 10, 15, 30, 60) if self.total / 60000 / m <= 8), 60)
        minute = 0
        while minute * 60000 <= self.total:
            c.drawCentredString(x(minute * 60000), bottom - 11, f"{minute} min")
            minute += step
        c.setStrokeColor(MUTED)
        c.setDash(3, 2)
        c.setLineWidth(0.8)
        c.line(left, y(self.threshold), right, y(self.threshold))
        c.setDash()
        c.setFillColor(MUTED)
        c.setFont(BOLD, 7)
        c.drawRightString(right, y(self.threshold) + 3, f"Match needs {self.threshold:g}")

        points = [(x(t), y(s), r) for t, s, r in self.checks if s is not None]
        c.setStrokeColor(INK)
        c.setLineWidth(1.2)
        for (x1, y1, _), (x2, y2, _) in zip(points, points[1:], strict=False):
            c.line(x1, y1, x2, y2)
        for px, py, result in points:
            if result == "mismatch":
                c.setStrokeColor(SEVERITY["high"])
                c.setLineWidth(1.4)
                c.line(px - 3, py - 3, px + 3, py + 3)
                c.line(px - 3, py + 3, px + 3, py - 3)
            else:
                c.setFillColor(INK)
                c.setStrokeColor(PAPER)
                c.setLineWidth(0.8)
                c.circle(px, py, 2.4, stroke=1, fill=1)
        c.setStrokeColor(MUTED)
        c.setLineWidth(1)
        for t, s, _ in self.checks:
            if s is None:
                c.line(x(t), bottom, x(t), bottom + 4)


class NumberedCanvas(Canvas):
    """Buffers pages so the footer can say "Page 2 of 5"."""

    footer = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages: list[dict] = []

    def showPage(self):  # noqa: N802 (reportlab API)
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        for i, page in enumerate(self._pages, 1):
            self.__dict__.update(page)
            self.setFont(SANS, 7.5)
            self.setFillColor(MUTED)
            self.drawString(MARGIN, 10 * mm, self.footer)
            self.drawRightString(A4[0] - MARGIN, 10 * mm, f"Page {i} of {len(self._pages)}")
            super().showPage()
        super().save()


# --------------------------------------------------------------------------- content

def _load_snapshots(events: list[Event]) -> dict[str, bytes | None]:
    storage = current_app.extensions["snapshot_storage"]

    def read(event: Event) -> bytes | None:
        try:
            return storage.read(event.snapshot_url)
        except (StorageError, OSError):
            log.warning("report: snapshot for event %s unavailable", event.id)
            return None

    keys = [(e.id, e) for e in events]
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(zip((i for i, _ in keys), pool.map(read, (e for _, e in keys)), strict=True))


def _table(rows: list[list], widths: list[float], numeric: tuple[int, ...] = ()) -> Table:
    table = Table(rows, colWidths=widths, repeatRows=1)
    style = [
        ("FONT", (0, 1), (-1, -1), SANS, 8.5),
        ("FONT", (0, 0), (-1, 0), BOLD, 8),
        ("TEXTCOLOR", (0, 0), (-1, 0), MUTED),
        ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, LINE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
    ]
    for column in numeric:
        style.append(("FONT", (column, 1), (column, -1), MONO, 8))
    table.setStyle(TableStyle(style))
    return table


def _event_cell(label: str, detail: str):
    if not detail:
        return label
    return [Paragraph(escape(label), ROW), Paragraph(escape(printable(detail)), SMALL)]


def _facts(session: ExamSession, when, length_ms: float | None) -> Table:
    pairs = [
        ("Candidate ID", printable(session.candidate_id)),
        ("Exam", printable(f"{session.exam_name} ({session.exam_code})")),
        ("Started", when(session.started_at)),
        ("Ended", when(session.ended_at) if session.ended_at else "Not yet"),
        ("Length", clock(length_ms) if length_ms is not None else "Not started"),
        ("Status", status_label(session, live="Still in progress")),
    ]
    cells = [[Paragraph(escape(k), SMALL), Paragraph(escape(v), BODY)] for k, v in pairs]
    rows = [cells[i] + cells[i + 1] for i in range(0, len(cells), 2)]
    table = Table(rows, colWidths=[62, WIDTH / 2 - 62, 50, WIDTH / 2 - 50])
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
    ]))
    return table


def build_report(session: ExamSession, tz_name: str | None = None) -> bytes:
    _register_fonts()
    tz = resolve_tz(tz_name)
    tz_label = tz.key.replace("_", " ") if tz else "UTC"
    result = score_session(session)
    rules = load_rules()["rules"]
    events = sorted(session.events, key=lambda e: e.started_at)
    start = session.started_at or session.created_at
    end = session.ended_at or (utcnow() if session.started_at else None)
    length_ms = (end - start).total_seconds() * 1000 if session.started_at and end else None

    def local(value: datetime) -> datetime:
        return value.replace(tzinfo=UTC).astimezone(tz or UTC)

    def when(value: datetime | None) -> str:
        return f"{local(value):%d %b %Y, %H:%M}" if value else "Not started"

    def at(event: Event) -> str:
        return clock(max((event.started_at - start).total_seconds() * 1000, 0))

    def lasted(event: Event) -> str:
        return format_seconds(event.duration_ms) if event.duration_ms else "–"

    name = printable(session.candidate_name, BOLD)
    story: list = [Paragraph("INTELLIPROCTOR SESSION REPORT", LABEL),
                   Paragraph(escape(name), TITLE)]
    if "?" in name and "?" not in session.candidate_name:
        story.append(Paragraph("Some characters in this name can’t be printed here. "
                               "Match it by candidate ID.", SMALL))
    story += [Spacer(1, 8), _facts(session, when, length_ms)]
    story += _outcome_section(session, when)
    story += _attempts_section(session, when, local)
    breakdown = result_breakdown(session)
    story.append(Paragraph("Marks", HEADING))
    if breakdown:
        story.append(MarksBlock(breakdown["awarded"], breakdown["total"], breakdown["percent"],
                                breakdown["passed"], breakdown["pass_percent"]))
        story.append(Paragraph(
            f"{breakdown['correct']} right, {breakdown['wrong']} wrong, "
            f"{breakdown['blank']} left blank. The answers are listed after the event log.",
            BODY))
    else:
        story.append(Paragraph(escape(session_outcome(session).reason), BODY))

    line = int((session.policy or {}).get("eligibility_min_integrity", DEFAULT_MIN_INTEGRITY))
    story += [Paragraph("Integrity score", HEADING), ScoreBlock(result, line)]
    if session.verdict_override:
        story.append(Paragraph(
            f"{_reviewer(session.overridden_by)} set this verdict"
            f"{_on(when, session.overridden_at)}. The calculation says "
            f"{result.computed_verdict.lower()}.", BODY))
        story += [Spacer(1, 4), _quote(session.override_note)]
    elif result.computed_verdict == "FLAGGED" and result.score >= 70:
        story.append(Paragraph("Flagged because of an identity problem, whatever the score. "
                               "See Identity below.", BODY))

    story += _identity_section(session, events, start, length_ms, when)

    story.append(Paragraph("Why this score", HEADING))
    if result.breakdown:
        rows = [["Points and reason", "Severity"]]
        rows += [[b.explanation, SeverityLabel(b.severity)] for b in result.breakdown]
        total = format_points(result.total_penalty)
        lost = f"{total} {'point' if total == '1' else 'points'}"
        floor = ", so the score stops at 0" if result.total_penalty > 100 else ""
        story += [
            Paragraph(f"Every session starts at 100. This one lost {lost}{floor}.", BODY),
            Spacer(1, 4), _table(rows, [WIDTH - 70, 70]),
        ]
    else:
        story.append(Paragraph("Nothing was recorded, so no points were lost.", BODY))

    # Decisions about the candidate ID are with the attempts, above.
    log = [log_dict(entry) for entry in session.log if entry.kind not in access.HISTORY]
    if events:
        last = max((e.started_at - start).total_seconds() * 1000 + e.duration_ms for e in events)
        total = max(length_ms or 0, last, 30000)
        # Only what happened within the exam; requests and decisions while stopped are listed.
        offsets = [(max((entry.at - start).total_seconds() * 1000, 0), entry.kind)
                   for entry in session.log
                   if not entry.kind.endswith("_changed") and entry.kind not in access.HISTORY]
        notes = [(ms, kind) for ms, kind in offsets if ms <= total + 1000]
        story.append(KeepTogether([Paragraph("Timeline", HEADING),
                                   Timeline(events, start, total, notes)]))
        rows = [["At", "Clock", "Event", "Severity", "Lasted"]]
        rows += [[at(e), f"{local(e.started_at):%H:%M:%S}",
                  _event_cell(rules.get(e.type, {}).get("label", e.type), event_text.detail(e)),
                  SeverityLabel(e.severity), lasted(e)] for e in events]
        story += [CondPageBreak(90), Paragraph("Event log", HEADING),
                  _table(rows, [56, 70, WIDTH - 266, 70, 70], numeric=(0, 1, 4))]

    if session.locks:
        story += _locks_section(session, start, local)
    if log:
        story += _log_section(session, log, local)
    if breakdown:
        story += _answers_section(breakdown)
    story += _snapshot_section(events, rules, at, lasted)
    story += [Spacer(1, 18), Paragraph(
        "These events are signals detected in the candidate’s browser. They can be wrong and "
        "can be bypassed, so treat them as prompts for a human review, not as proof.", SMALL)]

    buffer = io.BytesIO()
    canvas_class = type("ReportCanvas", (NumberedCanvas,), {
        "footer": f"Session {session.id}. Generated {when(utcnow())}. Times are {tz_label}."})
    # A frame without padding, so text and tables share one left edge.
    frame = Frame(MARGIN, 20 * mm, WIDTH, A4[1] - 36 * mm,
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    BaseDocTemplate(
        buffer, pagesize=A4, pageTemplates=[PageTemplate(frames=[frame], onPage=draw_page)],
        title=f"Session report: {session.candidate_name}", author="IntelliProctor",
        subject=f"{session.exam_name}, {session.candidate_id}",
    ).build(story, canvasmaker=canvas_class)
    return buffer.getvalue()


ID_STATE = {"ok": "Same person throughout", "warn": "Needs a look", "none": "Not checked"}
ID_ISSUES = {
    "mismatch": ("high", "Identity mismatch: two checks in a row didn’t match the check-in face."),
    "roster": ("high", "The check-in face doesn’t match the roster photo for this candidate ID."),
    "liveness": ("medium", "Liveness not confirmed: the candidate didn’t complete the "
                           "blink-and-turn check, so a photo held up to the camera can’t be ruled "
                           "out."),
    "not_checked": ("medium", "No face was checked in, so the exam couldn’t compare faces."),
    "id_waiting": ("high", "The face on the ID didn’t match, and the candidate is waiting for a "
                           "reviewer."),
    "id_review": ("medium", "ID check needs review: the face on the ID was only a weak match, or "
                            "matched only the roster photo."),
    "id_mismatch": ("high", "ID mismatch: the face on the ID didn’t match, and the candidate "
                            "carried on."),
    "id_rejected": ("high", "A reviewer rejected this ID and ended the session."),
}
ID_CHECK_STATE = {"not_started": "Not done", "capturing": "Taking the ID photos",
                  "retake": "Asked to take the ID photos again",
                  "passed": "The face on the ID matched", "review": "Carried on with a weak match",
                  "held": "Waiting for a reviewer", "allowed": "Carried on, flagged",
                  "approved": "Approved by a reviewer", "rejected": "Rejected by a reviewer"}


def _id_check_text(c: dict) -> str:
    """The ID check in a sentence. The PDF never holds the ID photos: they stay on the session
    page until they're deleted, so a downloaded report can't keep a copy."""
    text = ID_CHECK_STATE.get(c["state"], c["state"])
    if c.get("document_label"):
        text += f". {c['document_label']}"
    if c.get("similarity") is not None:
        text += (f". Face on the ID {c['similarity']:.2f} against the check-in face "
                 f"(a match needs {c['match_from']:g})")
    elif c.get("band") == "unreadable":
        text += ". No face could be read on the ID"
    if c.get("decided_by") and c["state"] in ("approved", "rejected"):
        text += f". Decided by {c['decided_by']}"
        if c.get("decision_note"):
            text += f": “{c['decision_note']}”"
    end = " " if text.endswith("”") else ". "
    return text + end + "The ID photos are on the session page until they’re deleted."
ID_RESULT = {"match": "Matched", "mismatch": "Didn’t match", "skipped": "Skipped"}


def _identity_claim(d: dict, when) -> str:
    if d["purged_at"]:
        return (f"The face data for this session passed its retention period and was deleted on "
                f"{when(datetime.fromisoformat(d['purged_at'].rstrip('Z')))}.")
    if d["state"] == "none":
        return "No face was checked in for this session."
    roster = d["roster"]
    if roster["photo_url"] and roster["matched"]:
        return ("The check-in face matched this candidate’s roster photo, and the exam compared "
                "later frames with the check-in. This supports a review; it doesn’t prove who "
                "took the exam.")
    if roster["photo_url"] and roster["matched"] is False:
        return "The check-in face doesn’t match the roster photo for this candidate ID."
    return ("There’s no roster photo for this candidate ID, so this only shows that the same "
            "person took the whole exam, not who they are.")


def _liveness_text(live: dict | None) -> str:
    if not live:
        return "Not done"
    left, right = round(live.get("left_deg") or 0), round(live.get("right_deg") or 0)
    turns = f"head turned {left}° and {right}°"
    if live.get("passed"):
        seconds = round((live.get("ms") or 0) / 1000)
        return f"Passed: {live.get('blinks')} blinks, {turns}, in {seconds} s"
    tries = live.get("attempts") or 0
    return (f"Not confirmed after {tries} {'try' if tries == 1 else 'tries'} "
            f"(last try: {live.get('blinks')} blinks, {turns})")


def _identity_section(session: ExamSession, events: list[Event], start: datetime,
                      length_ms: float | None, when) -> list:
    d = identity_detail(session)
    section: list = [CondPageBreak(160), Paragraph("Identity", HEADING),
                     Paragraph(f'<font name="{BOLD}">{ID_STATE[d["state"]]}.</font> '
                               f"{escape(_identity_claim(d, when))}", BODY)]
    if d["state"] == "none" and not d["checks"]:
        return section
    if d["issues"]:
        rows = [[SeverityLabel(ID_ISSUES[i][0]), Paragraph(ID_ISSUES[i][1], CELL)]
                for i in d["issues"] if i in ID_ISSUES]
        issues = Table(rows, colWidths=[56, WIDTH - 56])
        issues.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                    ("TOPPADDING", (0, 0), (-1, -1), 2),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        section += [Spacer(1, 6), issues]

    storage = current_app.extensions["snapshot_storage"]

    def read(key: str | None) -> bytes | None:
        if not key:
            return None
        try:
            return storage.read(key)
        except (StorageError, OSError):
            log.warning("report: an identity photo for session %s is unavailable", session.id)
            return None

    roster = roster_photo_for(session)
    similarity = d["roster"]["similarity"]
    gone = "Deleted" if d["purged_at"] else None
    side = 112
    photos = [
        IdPhoto(read(roster.photo if roster else None), "Roster photo",
                "" if similarity is None else f"Similarity {similarity:.2f}",
                "None uploaded", side),
        IdPhoto(read(session.checkin_photo), "Check-in photo",
                f"Taken {when(session.identity_enrolled_at)}"
                if session.checkin_photo and session.identity_enrolled_at else "",
                gone or "Not taken", side),
        IdPhoto(read(session.id_card_photo), "ID card photo", "", gone or "Not added", side),
    ]
    grid = Table([photos], colWidths=[side + 12] * 2 + [side], hAlign="LEFT")
    grid.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))

    checks = d["checks"]
    counts = {r: sum(1 for c in checks if c["result"] == r) for r in ID_RESULT}
    summary = (f"{len(checks)} {'check' if len(checks) == 1 else 'checks'}: "
               f"{counts['match']} matched, {counts['mismatch']} didn’t match"
               + (f", {counts['skipped']} skipped (face at an angle or too small)"
                  if counts["skipped"] else "")) if checks else "None"
    facts = [["Liveness", _liveness_text(d["liveness"])],
             ["Checks during the exam", summary],
             ["Match threshold", f"{d['threshold']:g} similarity or more (a server setting)"]]
    if d.get("id_check") and d["id_check"].get("required"):
        facts.insert(1, ["ID check", _id_check_text(d["id_check"])])
    facts_table = Table([[Paragraph(k, HEAD), Paragraph(escape(v), CELL)] for k, v in facts],
                        colWidths=[110, WIDTH - 110], hAlign="LEFT")
    facts_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                     ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    section += [Spacer(1, 8), grid, Spacer(1, 6), facts_table]

    if checks:
        def offset(value: datetime) -> float:
            return max((value - start).total_seconds() * 1000, 0)

        points = [(offset(datetime.fromisoformat(c["at"].rstrip("Z"))), c["similarity"],
                   c["result"]) for c in checks]
        bands = [(offset(e.started_at), offset(e.started_at) + (e.duration_ms or 0))
                 for e in events if e.type == "identity_mismatch"]
        total = max(length_ms or 0, *(t for t, _, _ in points), 60000)
        section += [Spacer(1, 10), KeepTogether([
            Paragraph("Face similarity to the check-in, during the exam", HEAD), Spacer(1, 4),
            SimilarityChart(points, d["threshold"], bands, total)])]
        missed = [c for c in checks if c["result"] == "mismatch"]
        if missed:
            rows = [["At", "Result", "Similarity"]]
            rows += [[clock(offset(datetime.fromisoformat(c["at"].rstrip("Z")))),
                      ID_RESULT[c["result"]], f"{c['similarity']:.2f}"] for c in missed[:20]]
            table = _table(rows, [60, 120, 70], numeric=(0, 2))
            table.hAlign = "LEFT"
            section += [Spacer(1, 8), KeepTogether([
                Paragraph("Checks that didn’t match", HEAD), Spacer(1, 3), table])]
    section.append(Spacer(1, 4))
    section.append(Paragraph("Face matching helps a reviewer; it isn’t proof of identity.",
                             SMALL))
    return section


def _reviewer(email: str | None) -> str:
    return f"A reviewer ({escape(printable(email))})" if email else "A reviewer"


def _on(when, value: datetime | None) -> str:
    return f" on {when(value)}" if value else ""


def _quote(text: str | None) -> Paragraph:
    note = escape(printable(text or "")).replace("\n", "<br/>")
    return Paragraph(f"“{note}”", NOTE)


def _outcome_section(session: ExamSession, when) -> list:
    outcome = session_outcome(session)
    style = {NOT_ELIGIBLE: DECISION_ALERT, NEEDS_REVIEW: DECISION_REVIEW}.get(outcome.value,
                                                                              DECISION)
    section = [Paragraph("Outcome", HEADING), Paragraph(escape(outcome.label), style),
               Spacer(1, 7)]
    if outcome.override:
        calculated = OUTCOME_LABELS.get(outcome.computed, "not decided").lower()
        section += [
            Paragraph(f"{_reviewer(session.outcome_overridden_by)} set this outcome"
                      f"{_on(when, session.outcome_overridden_at)}. Calculated, it would be "
                      f"{escape(calculated)}: {escape(outcome.reason[0].lower())}"
                      f"{escape(outcome.reason[1:])}", BODY),
            Spacer(1, 4), _quote(session.outcome_note)]
    else:
        section.append(Paragraph(escape(outcome.reason), BODY))
    return section


def _session_url(session: ExamSession) -> str | None:
    """Where the attempt is on the dashboard, for a link; None outside a request."""
    if not has_request_context():
        return None
    return url_for("admin.session_page", session_id=session.id, _external=True)


def _attempts_section(session: ExamSession, when, local) -> list:
    """The candidate ID's attempts at this exam, each linked to its page, and the decisions
    about their check-ins. Left out for a single attempt nobody had to decide anything on."""
    facts = access.session_facts(session)
    chain = access.chain(session)
    history = access.history(chain)
    summary = facts.summary(session)
    if summary["attempts"] < 2 and len(chain) < 2 and not history and not facts.block:
        return []
    lead = f"Attempt {summary['attempt']} of {summary['attempts']}."
    if facts.block:
        lead += (" This candidate ID is blocked for all exams." if facts.block["all_exams"]
                 else " This candidate ID is blocked for this exam.")
    rows = [["Attempt", "Checked in", "How it ended", "Integrity", "Verdict", "Outcome"]]
    for s in chain:
        number = f"{s.attempt_no or 1}" if access.is_attempt(s) else "Never began"
        url = _session_url(s) if s.id != session.id else None
        cell = (f'<link href="{escape(url)}"><u>{number}</u></link>' if url
                else f"{number}, this report" if s.id == session.id else number)
        rows.append([Paragraph(cell, CELL), when(s.created_at), status_label(s),
                     str(s.integrity_score), s.final_verdict.capitalize(),
                     session_outcome(s).label])
    section = [CondPageBreak(110), Paragraph("Attempts", HEADING), Paragraph(lead, BODY),
               Spacer(1, 4), _table(rows, [82, 98, WIDTH - 82 - 98 - 52 - 58 - 82, 52, 58, 82],
                                    numeric=(3,))]
    if history:
        entries = [["When", "What happened", "By"]]
        for entry in history:
            text = f"<font name='{BOLD}'>{escape(printable(entry['title'], BOLD))}</font>"
            text += f"<br/>{escape(printable(entry['text']))}" if entry["text"] else ""
            text += f"<br/>“{escape(printable(entry['note']))}”" if entry["note"] else ""
            at = datetime.fromisoformat(entry["at"].replace("Z", "+00:00")).replace(tzinfo=None)
            entries.append([f"{local(at):%d %b, %H:%M}", Paragraph(text, CELL),
                            Paragraph(escape(printable(ACTORS.get(entry["actor"],
                                                                  entry["actor"]))), CELL)])
        section += [Spacer(1, 6), _table(entries, [72, WIDTH - 72 - 150, 150], numeric=(0,))]
    return section


ACTORS = {"system": "Proctoring system", "candidate": "Candidate"}


def _locks_section(session: ExamSession, start: datetime, local) -> list:
    """Every time the exam locked or would have, and how that was settled."""
    rows = [["At", "Why", "Mode", "Away", "How it was settled"]]
    for lock, shown in zip(session.locks, exam_lock.lock_dicts(session), strict=True):
        settled = shown["settled"]
        if lock.decided_at:
            settled += f", {local(lock.decided_at):%H:%M:%S}"
        if lock.resumed_at:
            settled += f". Back in the exam at {local(lock.resumed_at):%H:%M:%S}"
        text = escape(printable(settled)) + "."
        if lock.note:
            text += f"<br/><i>“{escape(printable(lock.note))}”</i>"
        away = lock.away_seconds
        rows.append([clock(max((lock.locked_at - start).total_seconds() * 1000, 0)),
                     _event_cell(shown["label"], shown["detail"]), shown["mode_label"],
                     "–" if away is None else format_seconds(round(away * 1000)) if away < 60
                     else clock(away * 1000), Paragraph(text, CELL)])
    return [CondPageBreak(90), Paragraph("Locks", HEADING),
            Paragraph("“Mode” is what the drive did about leaving the exam at that moment. “Away” "
                      "is how long until the candidate was back.", BODY), Spacer(1, 4),
            _table(rows, [40, 150, 52, 40, WIDTH - 282], numeric=(0, 3))]


def _log_section(session: ExamSession, log: list[dict], local) -> list:
    """Warnings, the auto-end, emergency requests and decisions, and reviewers' changes."""
    warnings = sum(1 for e in log if e["kind"] in ("warning", "final_warning"))
    resumes = sum(1 for e in log if e["kind"] == "resume_approved")
    summary = (f"{warnings} {'warning' if warnings == 1 else 'warnings'} shown to the candidate. "
               if warnings else "No warnings shown to the candidate. ")
    summary += (f"Resumed {'once' if resumes == 1 else f'{resumes} times'}; the exam ends "
                f"below {auto_end_threshold(session)} integrity from then on."
                if resumes else
                f"The exam ends below {auto_end_threshold(session)} integrity.")
    rows = [["Clock", "What happened", "By"]]
    kept = [raw for raw in session.log if raw.kind not in access.HISTORY]
    for entry, raw in zip(log, kept, strict=True):
        text = f"<font name='{BOLD}'>{escape(entry['title'])}</font>"
        if entry["text"]:
            text += f"<br/>{escape(entry['text'])}"
        if entry["note"]:
            text += f"<br/><i>“{escape(printable(entry['note']))}”</i>"
        who = ACTORS.get(entry["actor"], entry["actor"])
        rows.append([f"{local(raw.at):%H:%M:%S}", Paragraph(text, CELL),
                     Paragraph(escape(printable(who)), CELL)])
    return [CondPageBreak(90), Paragraph("Warnings and decisions", HEADING),
            Paragraph(escape(summary), BODY), Spacer(1, 4),
            _table(rows, [56, WIDTH - 56 - 150, 150], numeric=(0,))]


def _answers_section(breakdown: dict) -> list:
    rows = [["#", "Question", "Answer given", "Right answer", "Result", "Marks"]]
    for q in breakdown["questions"]:
        letter = {option: LETTERS[i] for i, option in enumerate(q["order"])}

        def answer(index: int | None, q=q, letter=letter) -> Paragraph:
            if index is None:
                return Paragraph("No answer", CELL)
            text = escape(printable(q["options"][index]))
            return Paragraph(f"<font name='{BOLD}'>{letter.get(index, '?')}</font>  {text}",
                             CELL)

        awarded = q["awarded"]
        rows.append([str(q["number"]), Paragraph(escape(printable(q["text"])), CELL),
                     answer(q["chosen"]), answer(q["correct"]), ANSWER_STATUS[q["status"]],
                     ("+" if awarded > 0 else "\u2212" if awarded < 0 else "")
                     + format_marks(abs(awarded))])
    note = "Letters are as this candidate saw them" + (
        ": the questions and options were shuffled for them." if breakdown["shuffled_options"]
        else ": the questions were shuffled for them." if breakdown["shuffled_questions"]
        else ".")
    return [CondPageBreak(120), Paragraph("Answers", HEADING), Paragraph(note, SMALL),
            Spacer(1, 4),
            _table(rows, [18, WIDTH - 18 - 2 * 118 - 44 - 40, 118, 118, 44, 40], numeric=(0, 5))]


def _snapshot_section(events: list[Event], rules: dict, at, lasted) -> list:
    with_images = [e for e in events if e.snapshot_url]
    purged = sum(1 for e in events if (e.meta or {}).get("snapshot_purged"))
    if not with_images:
        if not purged:
            return []
        return [Paragraph("Snapshots", HEADING),
                Paragraph("The snapshots passed their retention period and were deleted.", BODY)]

    # Very long sessions: keep the most serious ones, still shown in the order they happened.
    chosen = sorted(with_images, key=lambda e: (RANK[e.severity], e.started_at))[:MAX_SNAPSHOTS]
    chosen.sort(key=lambda e: e.started_at)
    images = _load_snapshots(chosen)
    gap = 10
    width = (WIDTH - gap * (SNAPSHOT_COLUMNS - 1)) / SNAPSHOT_COLUMNS
    cells = [Snapshot(images[e.id], rules.get(e.type, {}).get("label", e.type),
                      f"{e.severity.capitalize()} severity, at {at(e)}, lasted {lasted(e)}",
                      e.severity, width) for e in chosen]
    cells += [""] * (-len(cells) % SNAPSHOT_COLUMNS)
    rows = [cells[i:i + SNAPSHOT_COLUMNS] for i in range(0, len(cells), SNAPSHOT_COLUMNS)]
    grid = Table(rows, colWidths=[width + gap] * (SNAPSHOT_COLUMNS - 1) + [width])
    grid.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    section = [CondPageBreak(200), Paragraph("Snapshots", HEADING)]
    if len(with_images) > len(chosen):
        section += [Paragraph(f"Showing the {len(chosen)} most serious of {len(with_images)}. "
                              "The rest are on the dashboard.", BODY), Spacer(1, 4)]
    return [*section, grid]
