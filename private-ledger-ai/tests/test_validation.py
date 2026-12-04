from private_ledger.controls.ledger import STARTER_CHART
from private_ledger.controls.validation import Account, parse_payload, validate_journal_entry

CHART = {c: Account(c, n, t) for c, n, t in STARTER_CHART}
CHART["9999"] = Account("9999", "Old", "expense", active=False)


def entry(lines, date="2026-03-31", memo="Bank fees"):
    return {"date": date, "memo": memo, "lines": lines}


def codes(result):
    return {e["code"] for e in result.errors}


def test_balanced_entry_passes_and_converts_to_cents():
    r = validate_journal_entry(entry([{"account": "6100", "debit": "25.10"}, {"account": "1000", "credit": "25.10"}]), CHART)
    assert r.ok, r.errors
    assert [(ln.debit_cents, ln.credit_cents) for ln in r.entry.lines] == [(2510, 0), (0, 2510)]
    assert r.entry.total_cents == 2510


def test_split_entry_and_thousands_separator():
    r = validate_journal_entry(entry([
        {"account": "6200", "debit": "1,000.00"},
        {"account": "6100", "debit": "0.01"},
        {"account": "1000", "credit": "1000.01"},
    ]), CHART)
    assert r.ok, r.errors


def test_unbalanced_is_rejected():
    r = validate_journal_entry(entry([{"account": "6100", "debit": "25.00"}, {"account": "1000", "credit": "24.99"}]), CHART)
    assert not r.ok and "unbalanced" in codes(r)


def test_floats_are_rejected_even_when_balanced():
    payload = parse_payload('{"date":"2026-03-31","lines":[{"account":"6100","debit":0.1},{"account":"1000","credit":0.1}]}')
    r = validate_journal_entry(payload, CHART)
    assert not r.ok and "amount_type" in codes(r)


def test_precision_negative_and_garbage_amounts():
    r = validate_journal_entry(entry([
        {"account": "6100", "debit": "1.005"},
        {"account": "6100", "debit": "-5"},
        {"account": "1000", "credit": "abc"},
        {"account": "1000", "credit": "NaN"},
    ]), CHART)
    assert {"amount_precision", "amount_negative", "amount_format"} <= codes(r)


def test_line_must_have_exactly_one_side():
    r = validate_journal_entry(entry([{"account": "6100", "debit": "5", "credit": "5"}, {"account": "1000"}]), CHART)
    assert "line_sides" in codes(r)


def test_accounts_must_exist_and_be_active():
    r = validate_journal_entry(entry([{"account": "7777", "debit": "5"}, {"account": "9999", "credit": "5"}]), CHART)
    assert {"account_unknown", "account_inactive"} <= codes(r)


def test_structure_checks():
    assert "too_few_lines" in codes(validate_journal_entry(entry([{"account": "1000", "debit": "1"}]), CHART))
    assert "date_format" in codes(validate_journal_entry(entry([], date="03/31/2026"), CHART))
    assert "unknown_field" in codes(validate_journal_entry({**entry([]), "post_now": True}, CHART))
    assert "payload_type" in codes(validate_journal_entry([], CHART))


def test_deterministic():
    p = entry([{"account": "6100", "debit": "3"}, {"account": "1000", "credit": "2"}])
    assert validate_journal_entry(p, CHART).to_json() == validate_journal_entry(p, CHART).to_json()
