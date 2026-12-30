"""
history_pdf.py - news tarixini PDF qilib beradi (faqat bazadagi HAQIQIY yozuvlardan).

Ustunlar: sana, narx (news chiqqan paytda), yo'nalish, yurish ($ va pips), otkat ($ va pips), otkat %, manba.
1 pt = $1 = 10 pips (1 pip = $0.10, XAU/USD).
"""
import io
import statistics
from datetime import datetime

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

PIPS_PER_POINT = 10

PLAIN_NAMES = {
    "CPI": "CPI (Inflyatsiya)",
    "NFP": "NFP (Mehnat bozori)",
    "FOMC": "FOMC / Stavka",
    "PPI": "PPI",
    "CORE_CPI": "Core CPI",
    "GDP": "GDP (YaIM)",
    "OTHER": "Boshqa muhim yangiliklar",
}


def _source(extra: str) -> str:
    e = (extra or "").lower()
    if e.startswith("avto"):
        return "Avto"
    if e.startswith("import"):
        return "Import"
    return "Webhook"


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 7)
    canvas.setFillColor(colors.grey)
    canvas.drawString(15 * mm, 8 * mm, "Moliyaviy maslahat emas. Otgan natija kelajakni kafolatlamaydi.")
    canvas.drawRightString(195 * mm, 8 * mm, f"{doc.page}-bet")
    canvas.restoreState()


def build_history_pdf(news_code: str, period_label: str, rows: list[dict]) -> bytes:
    rows = sorted(rows, key=lambda r: str(r["event_date"]), reverse=True)
    name = PLAIN_NAMES.get(news_code, news_code)

    styles = getSampleStyleSheet()
    title = ParagraphStyle("t", parent=styles["Title"], fontSize=16, spaceAfter=4)
    sub = ParagraphStyle("s", parent=styles["Normal"], fontSize=9, textColor=colors.grey, spaceAfter=8)
    body = ParagraphStyle("b", parent=styles["Normal"], fontSize=9, leading=12)
    small = ParagraphStyle("sm", parent=styles["Normal"], fontSize=7.5, leading=10, textColor=colors.grey)

    n = len(rows)
    moves = [r["move_pts"] for r in rows]
    otkats = [r["otkat_pts"] for r in rows]
    up = sum(1 for r in rows if r["direction"] == "▲")
    dn = n - up
    avg_m = sum(moves) / n
    avg_o = sum(otkats) / n
    med_m = statistics.median(moves)
    otkat_pct = (avg_o / avg_m * 100) if avg_m > 0 else 0.0
    pp = PIPS_PER_POINT

    story = [
        Paragraph(f"XAU/USD - {name}: tarixiy natijalar", title),
        Paragraph(f"Davr: {period_label} | Yaratilgan: {datetime.now():%Y-%m-%d %H:%M}", sub),
        Paragraph(
            f"<b>Holatlar:</b> {n} ta &nbsp;|&nbsp; <b>Yo'nalish:</b> {up} yuqoriga / {dn} pastga<br/>"
            f"<b>O'rtacha yurish:</b> {avg_m:.2f}$ ({avg_m * pp:.0f} pips) &nbsp;|&nbsp; "
            f"<b>Mediana:</b> {med_m:.2f}$ ({med_m * pp:.0f} pips)<br/>"
            f"<b>Eng katta:</b> {max(moves):.2f}$ ({max(moves) * pp:.0f} pips) &nbsp;|&nbsp; "
            f"<b>Eng kichik:</b> {min(moves):.2f}$ ({min(moves) * pp:.0f} pips)<br/>"
            f"<b>O'rtacha otkat:</b> {avg_o:.2f}$ ({avg_o * pp:.0f} pips), yurishning {otkat_pct:.0f}% i",
            body,
        ),
        Spacer(1, 8),
    ]

    data = [["#", "Sana", "Narx (news paytida)", "Yo'nalish", "Yurish $ / pips", "Otkat $ / pips", "Otkat %", "Manba"]]
    for i, r in enumerate(rows, 1):
        m, o = r["move_pts"], r["otkat_pts"]
        pct = (o / m * 100) if m > 0 else 0
        data.append([
            str(i), str(r["event_date"]), f"{r['price']:.2f}",
            "Yuqoriga" if r["direction"] == "▲" else "Pastga",
            f"{m:.2f} / {m * pp:.0f}", f"{o:.2f} / {o * pp:.0f}", f"{pct:.0f}%", _source(r.get("extra_info", "")),
        ])
    table = Table(data, repeatRows=1, colWidths=[9 * mm, 23 * mm, 33 * mm, 21 * mm, 30 * mm, 30 * mm, 15 * mm, 18 * mm])
    table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2937")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d1d5db")),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story += [
        table,
        Spacer(1, 8),
        Paragraph(
            "Izoh: narx - news chiqqan paytdagi XAU/USD narxi. Yurish - news'dan keyingi oynada narx "
            "ketgan eng katta masofa. Otkat - shu eng chekka nuqtadan oynaning oxirigacha qaytish. "
            "1 pt = $1 = 10 pips. Manba: Avto - bot o'zi o'lchagan (news'dan keyin 30 daqiqa), "
            "Import - admin yuklagan fayl, Webhook - TradingView orqali kelgan.",
            small,
        ),
    ]
    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                      topMargin=15 * mm, bottomMargin=15 * mm,
                      title=f"XAUUSD {name}").build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buf.getvalue()
