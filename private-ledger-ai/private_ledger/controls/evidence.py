"""Deterministic evidence checks for agent drafts (pure; no I/O, no model).

An agent's draft is only as good as its citations. ``assess_entry`` checks, in code, that every
amount of a validated entry literally appears in the text the agent cited, and whether the entry
date does. The result is a plain-language strength:

* **strong**   - every amount and the date appear in the cited text;
* **moderate** - one total line is derived (it is the only line on its side, so it equals the sum
                 of the other side), or the date is not written in the cited text;
* **weak**     - an amount appears nowhere in the cited text. Agents decline weak drafts; they
                 are never queued.

This never decides whether an entry may be posted; the validator and the reviewer do that.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from private_ledger.controls.reconciliation import amount_appears_in
from private_ledger.controls.validation import ValidatedEntry

STRONG, MODERATE, WEAK = "strong", "moderate", "weak"
LABELS = {
    STRONG: "Strong citations",
    MODERATE: "Moderate evidence",
    WEAK: "Weak evidence - declined",
}
_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December"]


def _money(cents: int) -> str:
    return f"{cents / 100:,.2f}"


def date_forms(iso: str) -> list[str]:
    """How a date is commonly written on statements, invoices and receipts (lower case)."""
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return []
    full, short = _MONTHS[d.month - 1], _MONTHS[d.month - 1][:3]
    forms = {d.isoformat(), f"{d.month}/{d.day}/{d.year}", f"{d.month:02d}/{d.day:02d}/{d.year}",
             f"{d.month}/{d.day}/{d.year % 100:02d}", f"{d.month:02d}/{d.day:02d}/{d.year % 100:02d}",
             f"{d.day:02d}/{d.month:02d}/{d.year}", f"{d.day}.{d.month}.{d.year}"}
    for m in (full, short, short + "."):
        forms |= {f"{m} {d.day} {d.year}", f"{m} {d.day}, {d.year}", f"{d.day} {m} {d.year}",
                  f"{m} {d.day:02d} {d.year}", f"{m} {d.day:02d}, {d.year}", f"{d.day:02d} {m} {d.year}",
                  f"{d.day}-{m}-{d.year}", f"{d.day:02d}-{m}-{d.year}"}
    return sorted(f.lower() for f in forms)


def date_appears_in(text: str, iso: str) -> bool:
    low = " ".join((text or "").lower().split())
    return any(f in low for f in date_forms(iso))


@dataclass
class EvidenceCheck:
    strength: str
    notes: list[str] = field(default_factory=list)
    unsupported: list[dict] = field(default_factory=list)    # {"line": n, "account", "amount"}

    @property
    def label(self) -> str:
        return LABELS[self.strength]

    @property
    def summary(self) -> str:
        return f"{self.label}: " + "; ".join(self.notes)

    def as_citation(self, extra_notes: list[str] | None = None) -> dict:
        """Stored with the proposal (citations list) so the reviewer sees the check."""
        return {"type": "evidence", "strength": self.strength, "label": self.label,
                "notes": self.notes + list(extra_notes or [])}


def assess_entry(entry: ValidatedEntry, cited_texts: list[str]) -> EvidenceCheck:
    text = "\n".join(t for t in cited_texts if t)
    if not text.strip():
        return EvidenceCheck(WEAK, ["no cited text"])
    debits = [ln for ln in entry.lines if ln.debit_cents]
    credits = [ln for ln in entry.lines if ln.credit_cents]
    unsupported, derived = [], []
    for ln in entry.lines:
        cents = ln.debit_cents or ln.credit_cents
        if amount_appears_in(text, cents):
            continue
        own_side = debits if ln.debit_cents else credits
        if len(own_side) == 1 and len(entry.lines) > 2:
            derived.append(ln)          # e.g. cash paid = sum of the expense lines
        else:
            unsupported.append({"line": ln.line_no, "account": ln.account, "amount": _money(cents)})
    if len(derived) > 1:                # both sides derived: nothing anchors the figures
        unsupported += [{"line": ln.line_no, "account": ln.account, "amount": _money(ln.debit_cents or ln.credit_cents)}
                        for ln in derived]
        derived = []
    notes = []
    if unsupported:
        notes.append("amount(s) " + ", ".join(u["amount"] for u in unsupported) + " do not appear in the cited text")
    else:
        notes.append("every amount appears in the cited text" if not derived else
                     f"every amount appears in the cited text except the total {_money(derived[0].debit_cents or derived[0].credit_cents)}"
                     " on account " + derived[0].account + ", which is the sum of the other lines")
    dated = date_appears_in(text, entry.entry_date)
    notes.append("the date appears in the cited text" if dated else
                 f"the date {entry.entry_date} is not written in the cited text; check it")
    if unsupported:
        strength = WEAK
    elif derived or not dated:
        strength = MODERATE
    else:
        strength = STRONG
    return EvidenceCheck(strength, notes, unsupported)
