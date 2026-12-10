"""Bank reconciliation workpaper as a PDF (1-2 pages). Read-only: it formats a finished run.

Same figures as the CSV workpaper (``reports.reconciliation``): the standard reconciliation
summary, a status line, the proposed matches, statement exceptions and outstanding ledger items,
and a sign-off block. Long sections are cut to keep the paper to two pages; the cut is stated on
the page and the CSV workpaper holds every line.

Uses fpdf2 with the built-in Helvetica font (no font files, works the same on every Windows PC);
text is reduced to Latin-1 for that font.
"""

from __future__ import annotations

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from private_ledger.agents.reconciliation_matcher import ReconResult
from private_ledger.reports.exports import GENERATOR, INTEGRITY, utc_label
from private_ledger.reports.reconciliation import reconciliation_state, reconciliation_summary

CATEGORY_TEXT = {"not_in_books": "not in the books: entry missing", "booked_backwards": "booked on the wrong side",
                 "timing": "timing difference / entry date", "other_account": "booked through another account",
                 "possible_duplicate": "possible duplicate charge", "transposed_digits": "possible transposed digits",
                 "ambiguous": "several entries fit: match by hand", "unverifiable": "not verifiable in the statement"}
LIMITS = {"match": 18, "exception": 14, "outstanding": 10}
_REPLACE = {"↔": "<->", "→": "->", "—": "-", "–": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "…": "...",
            "✓": "v", "≥": ">=", "≤": "<=", "•": "-"}
INK, MUTED, RULE = (31, 41, 55), (100, 110, 125), (210, 214, 220)
# the header bar of each state (reports.reconciliation.reconciliation_state): green only when reconciled
STATUS_COLORS = {"reconciled": (22, 120, 70), "open_items": (176, 112, 0), "awaiting_review": (40, 92, 160),
                 "difference": (176, 70, 20), "no_statement_balance": (60, 90, 150)}


def latin1(text) -> str:
    text = "" if text is None else str(text)
    for a, b in _REPLACE.items():
        text = text.replace(a, b)
    return text.encode("latin-1", "replace").decode("latin-1")


def _m(cents) -> str:
    return "" if cents is None else f"{cents / 100:,.2f}"


def _short(text, n: int) -> str:
    text = latin1(text).replace("\n", " ")
    return text if len(text) <= n else text[: n - 3] + "..."


class _Paper(FPDF):
    """The page frame every PDF export shares: a running header on every page (document and client on
    the left, period and generation time on the right), and a footer with the page number."""
    footer_text = ""
    running_left = ""
    running_right = ""

    def header(self):
        if not (self.running_left or self.running_right):
            return
        self.set_y(7)
        self.set_font("Helvetica", "", 7.5)
        self.set_text_color(*MUTED)
        width = self.w - self.l_margin - self.r_margin
        self.cell(width * 0.6, 4, _short(self.running_left, 95), align="L")
        self.cell(width * 0.4, 4, _short(self.running_right, 62), align="R")
        self.set_draw_color(*RULE)
        self.line(self.l_margin, 11.6, self.w - self.r_margin, 11.6)
        self.set_text_color(*INK)
        self.set_y(14)

    def footer(self):
        self.set_y(-12)
        self.set_draw_color(*RULE)
        self.line(self.l_margin, self.get_y() - 1, self.w - self.r_margin, self.get_y() - 1)
        self.set_font("Helvetica", "", 7)
        self.set_text_color(*MUTED)
        self.cell(0, 5, latin1(self.footer_text), align="L")
        self.set_x(self.l_margin)
        self.cell(0, 5, f"Page {self.page_no()} of {{nb}}", align="R")


def frame(pdf: "_Paper", title: str, client_name: str, period: str, generated: str) -> None:
    """Running header and footer text for every page."""
    pdf.running_left = f"{title} \u00b7 {client_name}"
    pdf.running_right = (f"{period} \u00b7 " if period else "") + f"generated {generated}"
    pdf.footer_text = "Private Ledger AI \u00b7 prepared on this computer \u00b7 confidential client information"


SUMMARY_FILL = {"good": (236, 247, 240), "attention": (253, 244, 230), "info": (238, 242, 248)}


def summary_box(pdf: FPDF, what: str, key_label: str, key_value: str, next_step: str, tone: str = "info") -> None:
    """The plain-language summary at the top: what this document is, the key figure, the one next step."""
    width = pdf.w - pdf.l_margin - pdf.r_margin
    x, y = pdf.l_margin, pdf.get_y()
    pdf.set_fill_color(*SUMMARY_FILL.get(tone, SUMMARY_FILL["info"]))
    pdf.set_draw_color(*RULE)
    # measure the height first (dry run), then draw the box behind the text
    lines = [("What this is", what), (key_label, key_value), ("Next step", next_step)]
    height = 3
    for label, text in lines:
        pdf.set_font("Helvetica", "", 9)
        n = len(pdf.multi_cell(width - 36, 4.6, latin1(text), dry_run=True, output="LINES"))
        height += max(1, n) * 4.6 + 1.6
    pdf.rect(x, y, width, height, style="DF")
    pdf.set_xy(x, y + 1.5)
    for label, text in lines:
        top = pdf.get_y()
        pdf.set_xy(x + 3, top)
        pdf.set_font("Helvetica", "B", 8.5)
        pdf.set_text_color(*MUTED)
        pdf.cell(31, 4.6, latin1(label))
        pdf.set_xy(x + 34, top)
        pdf.set_font("Helvetica", "B" if label == key_label else "", 9)
        pdf.set_text_color(*INK)
        pdf.multi_cell(width - 36, 4.6, latin1(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(1.6)
    pdf.set_y(y + height + 3)


def verification_note(pdf: FPDF, checkpoint: str) -> None:
    """Technical integrity details, kept out of the main view: small print at the end."""
    pdf.ln(3)
    pdf.set_font("Helvetica", "B", 7.5)
    pdf.set_text_color(*MUTED)
    pdf.cell(0, 4, "Verification", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 7)
    pdf.multi_cell(0, 3.6, latin1(f"{GENERATOR}. Integrity: {INTEGRITY} Audit checkpoint: "
                                  f"{checkpoint or 'not available'}."), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*INK)


def recon_next_step(sm: dict, pending_matches: int, state=None) -> tuple[str, str]:
    """(next step, tone) for a reconciliation, in the order a reviewer would act (``state``:
    reports.reconciliation.ReconState)."""
    if sm["status"] == "difference":
        return (f"Find the unexplained difference of {_m(sm['difference'])} before signing: in the app, Close & Review "
                "-> Investigate a difference explains it line by line.", "attention")
    if state is not None and state.key == "awaiting_review":
        return (f"{state.label}. Approve or reject them in the Review Queue, then reconcile again; the reviewer "
                "signs once it reads Reconciled.", "info")
    missing = sm.get("exceptions", 0)
    if missing:
        return (f"Record the {missing} statement item(s) that are not in the books yet (Bank Reconciliation -> Draft "
                "entries for all missing lines), approve them in the Review Queue, then reconcile again.", "attention")
    if pending_matches:
        return (f"Approve the {pending_matches} proposed match(es) in the Review Queue, then have the reviewer sign "
                "below.", "info")
    if sm["status"] == "no_statement_balance":
        return ("Compare the adjusted book balance with the closing balance printed on the bank statement, then sign "
                "below.", "info")
    return "Reconciled: have the reviewer sign below and file this workpaper with the period's records.", "good"


def render_pdf(result: ReconResult, client_name: str, statuses: dict[int, str], prepared_by: str = "",
               account_name: str = "", checkpoint: str = "", generated_at: str = "", state=None) -> bytes:
    sm = reconciliation_summary(result)
    state = state or reconciliation_state(result, statuses)
    generated = utc_label(generated_at)
    pdf = _Paper(format="Letter", unit="mm")
    period = f"{result.period_start} to {result.period_end}" if result.period_start else ""
    frame(pdf, "Bank reconciliation", client_name, period, generated)
    pdf.set_title(latin1(f"Bank reconciliation - {client_name}"))
    pdf.set_author(latin1(prepared_by or "Private Ledger AI"))
    pdf.set_creator("Private Ledger AI")
    pdf.set_margins(16, 16, 16)
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_page()
    width = pdf.w - pdf.l_margin - pdf.r_margin

    # ---- heading
    pdf.set_text_color(*INK)
    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 8, "Bank reconciliation", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9.5)
    start, end = result.period_start, result.period_end
    lines = [f"Client: {client_name}",
             f"Cash account: {result.account} {account_name}".strip(),
             f"Statement: {result.document_name}" + (f"   Period: {start} to {end}" if start else ""),
             f"Prepared by: {prepared_by or '-'}   Matching run: {utc_label(result.run_at)}   Generated: {generated}"]
    for text in lines:
        pdf.cell(0, 5, _short(text, 120), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)

    # ---- status
    status = f"{state.label.upper()} - {state.short}"
    pdf.set_fill_color(*STATUS_COLORS[state.key])
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 10)
    pdf.cell(0, 8, " " + latin1(status), fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*INK)
    pdf.ln(3)
    pending = len({p["proposal_id"] for p in result.proposals if statuses.get(p["proposal_id"], "pending") == "pending"})
    step, tone = recon_next_step(sm, pending, state)
    acct = f"{result.account} {account_name}".strip()
    summary_box(pdf, f"The bank reconciliation of cash account {acct}" + (f" for {period}" if period else "")
                + f": the bank statement '{result.document_name}' compared with the posted books.",
                "Key figure", f"Unexplained difference {_m(sm['difference']) or 'n/a'}"
                + {"reconciled": " (reconciled)", "difference": " (not reconciled)",
                   "no_statement_balance": " (statement balance not available)",
                   "awaiting_review": " (awaiting review)",
                   "open_items": f" ({state.label[0].lower()}{state.label[1:]})"}[state.key], step, tone)

    # ---- summary
    _heading(pdf, "Reconciliation summary")
    summary = [("Statement closing balance", sm["statement_closing"], False),
               ("Add (deduct): outstanding ledger items (in the books, not on the statement)", sm["outstanding_total"], False),
               ("Adjusted bank balance", sm["adjusted_bank"], True),
               ("Book balance at period end", sm["book"], False),
               ("Add (deduct): statement items not yet in the books (exceptions)", sm["exceptions_total"], False),
               ("Adjusted book balance", sm["adjusted_book"], True),
               ("Unexplained difference", sm["difference"], True)]
    if sm["statement_opening"] is not None:
        summary.insert(0, ("Statement opening balance", sm["statement_opening"], False))
    for label, cents, strong in summary:
        pdf.set_font("Helvetica", "B" if strong else "", 9.5)
        pdf.cell(width * 0.72, 5.6, latin1(label))
        pdf.cell(width * 0.28, 5.6, _m(cents) or "n/a", align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        if strong:
            pdf.set_draw_color(*RULE)
            pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + width, pdf.get_y())
    pdf.ln(2)
    pdf.set_font("Helvetica", "", 8.5)
    pdf.set_text_color(*MUTED)
    notes = [f"{sm['matches']} proposed match(es)"
             + (f", {sm['split_matches']} of them split (one statement line to several ledger lines or the reverse)"
                if sm["split_matches"] else "")
             + f"; {sm['exceptions']} statement exception(s)"
             + (f" ({sm['unverified']} unverifiable, excluded from totals)" if sm["unverified"] else "")
             + f"; {sm['outstanding']} outstanding ledger item(s); {sm['earlier']} line(s) matched earlier.",
             result.completeness]
    if sm["undone"]:
        notes.append(f"{sm['undone']} earlier match(es) on this statement were undone through the review queue; "
                     "the history is kept.")
    notes.append("Matches are proposals until a named reviewer approves them in the Review Queue.")
    for n in notes:
        if n:
            pdf.multi_cell(0, 4.2, latin1(n), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(*INK)
    pdf.ln(2)

    # ---- detail sections
    def status_of(p):
        word = statuses.get(p["proposal_id"], "pending")
        return f"split, {word}" if p.get("split") else word

    def ref_of(p):
        entries = p.get("journal_entry_ids") or [] if p.get("split") else [p["journal_entry_id"]]
        return f"#{p['proposal_id']} · " + ("entries " if len(entries) > 1 else "entry ") + ", ".join(map(str, entries))

    _table(pdf, "Proposed matches", ["Date", "Statement description", "Amount", "Status", "Review # · journal entry"],
           [0.12, 0.40, 0.14, 0.14, 0.20],
           [[p["date"], p["description"], p["amount"], status_of(p), ref_of(p)] for p in result.proposals],
           LIMITS["match"], "No new matches were proposed.")
    _table(pdf, "Statement exceptions (on the statement, not in the books)",
           ["Date", "Description", "Amount", "Reason"], [0.12, 0.33, 0.14, 0.41],
           [[e.get("date", ""), e.get("description", ""), e.get("amount", ""),
             CATEGORY_TEXT.get(e.get("category"), e.get("reason", ""))]
            for e in result.exceptions], LIMITS["exception"], "None.")
    _table(pdf, "Outstanding ledger items (in the books, not on the statement)",
           ["Date", "Memo", "Amount", "Journal entry"], [0.12, 0.54, 0.14, 0.20],
           [[o["date"], o["memo"], o["amount"], f"#{o['journal_entry_id']}"] for o in result.outstanding],
           LIMITS["outstanding"], "None.")

    # ---- sign-off
    if pdf.get_y() > pdf.h - 62:            # keep the sign-off table and integrity note together
        pdf.add_page()
    pdf.ln(4)
    _heading(pdf, "Sign-off")
    cols = [("", 0.16), ("Name", 0.30), ("Signature", 0.34), ("Date", 0.20)]
    pdf.set_draw_color(*RULE)
    pdf.set_fill_color(241, 243, 246)
    pdf.set_font("Helvetica", "B", 8.5)
    for label, w in cols:
        pdf.cell(width * w, 6, label, border=1, fill=True)
    pdf.ln(6)
    pdf.set_font("Helvetica", "", 9.5)
    for role in ("Prepared by", "Reviewed by"):
        pdf.set_font("Helvetica", "B", 9)
        pdf.cell(width * cols[0][1], 11, " " + role, border=1)
        pdf.set_font("Helvetica", "", 9.5)
        for _, w in cols[1:]:
            pdf.cell(width * w, 11, "", border=1)
        pdf.ln(11)
    verification_note(pdf, checkpoint)
    return bytes(pdf.output())


def _heading(pdf: FPDF, text: str) -> None:
    pdf.set_font("Helvetica", "B", 10.5)
    pdf.set_text_color(*INK)
    pdf.cell(0, 6.5, latin1(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def _table(pdf: FPDF, title: str, headers: list[str], widths: list[float], rows: list[list], limit: int,
           empty: str) -> None:
    if pdf.get_y() > pdf.h - 40:
        pdf.add_page()
    _heading(pdf, f"{title} ({len(rows)})")
    if not rows:
        pdf.set_font("Helvetica", "", 8.5)
        pdf.set_text_color(*MUTED)
        pdf.cell(0, 5, latin1(empty), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*INK)
        pdf.ln(1.5)
        return
    width = pdf.w - pdf.l_margin - pdf.r_margin
    cols = [width * w for w in widths]
    chars = [max(8, int(c / 1.55)) for c in cols]
    numeric = {i for i, h in enumerate(headers) if h in ("Amount", "Opening", "In", "Out", "Closing", "Statement",
                                                          "Difference")}

    def line(cells, bold=False, fill=False):
        pdf.set_font("Helvetica", "B" if bold else "", 8)
        for i, (text, w) in enumerate(zip(cells, cols)):
            pdf.cell(w, 5, _short(text, chars[i]), border="B", fill=fill,
                     align="R" if i in numeric else "L")
        pdf.ln(5)

    pdf.set_draw_color(*RULE)
    pdf.set_fill_color(241, 243, 246)
    line(headers, bold=True, fill=True)
    for r in rows[:limit]:
        line(r)
    if len(rows) > limit:
        pdf.set_font("Helvetica", "I", 8)
        pdf.set_text_color(*MUTED)
        pdf.cell(0, 5, f"... and {len(rows) - limit} more line(s): see the CSV workpaper for every line.",
                 new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(*INK)
    pdf.ln(2)
