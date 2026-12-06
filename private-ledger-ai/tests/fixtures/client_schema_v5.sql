-- Frozen copy of the v5 client schema (for migration tests). Do not edit.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id            INTEGER PRIMARY KEY,
    sha256        TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    stored_name   TEXT NOT NULL,
    kind          TEXT NOT NULL,
    size_bytes    INTEGER NOT NULL,
    uploaded_at   TEXT NOT NULL,
    uploaded_by   TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('received','parsed','indexed','failed')),
    units         INTEGER,            -- pages (PDF) / data rows (CSV) / lines (text)
    chunks        INTEGER NOT NULL DEFAULT 0,
    embed_model   TEXT,
    warnings      TEXT,
    error         TEXT
);

CREATE TABLE IF NOT EXISTS chunks (
    id           TEXT PRIMARY KEY,
    document_id  INTEGER NOT NULL REFERENCES documents(id),
    ordinal      INTEGER NOT NULL,
    locator      TEXT NOT NULL,       -- JSON, e.g. {"page": 3} or {"rows": [2, 40]}
    label        TEXT NOT NULL,       -- human-readable locator, e.g. "p. 3"
    text         TEXT NOT NULL,
    UNIQUE (document_id, ordinal)
);

CREATE TABLE IF NOT EXISTS chat_log (
    id          INTEGER PRIMARY KEY,
    asked_at    TEXT NOT NULL,
    asked_by    TEXT NOT NULL,
    question    TEXT NOT NULL,
    answer      TEXT NOT NULL,
    chat_model  TEXT NOT NULL,
    embed_model TEXT NOT NULL,
    sources     TEXT NOT NULL         -- JSON list of chunk ids shown to the model
);

-- ---------------------------------------------------------------- audit trail
CREATE TABLE IF NOT EXISTS audit_log (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT NOT NULL,
    details    TEXT NOT NULL,
    prev_hash  TEXT NOT NULL,
    hash       TEXT NOT NULL UNIQUE
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

-- ---------------------------------------------------------- chart of accounts
CREATE TABLE IF NOT EXISTS accounts (
    code    TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    type    TEXT NOT NULL CHECK (type IN ('asset','liability','equity','revenue','expense')),
    active  INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

-- ----------------------------------------------------------- review queue
CREATE TABLE IF NOT EXISTS proposals (
    id            INTEGER PRIMARY KEY,
    created_at    TEXT NOT NULL,
    source        TEXT NOT NULL,      -- 'agent:<name>' or 'user:<name>'
    kind          TEXT NOT NULL CHECK (kind IN ('journal_entry','bank_match','bank_match_group','bank_unmatch')),
    payload       TEXT NOT NULL,      -- JSON, exactly as proposed (immutable)
    rationale     TEXT NOT NULL DEFAULT '',
    citations     TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    validation    TEXT,               -- JSON result of the deterministic validator
    decided_by    TEXT,
    decided_at    TEXT,
    decision_note TEXT
);
CREATE TRIGGER IF NOT EXISTS proposals_insert_pending BEFORE INSERT ON proposals
WHEN NEW.status <> 'pending'
BEGIN SELECT RAISE(ABORT, 'proposals must enter the queue as pending'); END;
CREATE TRIGGER IF NOT EXISTS proposals_payload_immutable BEFORE UPDATE OF payload, kind, source, created_at ON proposals
BEGIN SELECT RAISE(ABORT, 'a proposal cannot be altered once queued'); END;
CREATE TRIGGER IF NOT EXISTS proposals_decided_once BEFORE UPDATE OF status ON proposals
WHEN OLD.status <> 'pending'
BEGIN SELECT RAISE(ABORT, 'proposal already decided'); END;
CREATE TRIGGER IF NOT EXISTS proposals_need_reviewer BEFORE UPDATE OF status ON proposals
WHEN NEW.status <> 'pending' AND (NEW.decided_by IS NULL OR trim(NEW.decided_by) = '' OR NEW.decided_at IS NULL)
BEGIN SELECT RAISE(ABORT, 'a decision needs a named human reviewer'); END;
CREATE TRIGGER IF NOT EXISTS proposals_no_delete BEFORE DELETE ON proposals
BEGIN SELECT RAISE(ABORT, 'proposals are never deleted'); END;


-- ---------------------------------------------------------------- ledger
CREATE TABLE IF NOT EXISTS journal_entries (
    id          INTEGER PRIMARY KEY,
    proposal_id INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
    entry_date  TEXT NOT NULL,
    memo        TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL CHECK (status IN ('staging','posted')),
    posted_by   TEXT,
    posted_at   TEXT
);
CREATE TABLE IF NOT EXISTS journal_lines (
    id           INTEGER PRIMARY KEY,
    entry_id     INTEGER NOT NULL REFERENCES journal_entries(id),
    line_no      INTEGER NOT NULL,
    account_code TEXT NOT NULL REFERENCES accounts(code),
    debit_cents  INTEGER NOT NULL DEFAULT 0 CHECK (debit_cents >= 0),
    credit_cents INTEGER NOT NULL DEFAULT 0 CHECK (credit_cents >= 0),
    memo         TEXT NOT NULL DEFAULT '',
    CHECK ((debit_cents > 0) + (credit_cents > 0) = 1),
    UNIQUE (entry_id, line_no)
);
CREATE TRIGGER IF NOT EXISTS je_insert_staging BEFORE INSERT ON journal_entries
WHEN NEW.status <> 'staging'
BEGIN SELECT RAISE(ABORT, 'journal entries are created as staging'); END;
CREATE TRIGGER IF NOT EXISTS je_post_rules BEFORE UPDATE OF status ON journal_entries
WHEN NEW.status = 'posted' AND (
       (SELECT COUNT(*) FROM journal_lines WHERE entry_id = NEW.id) < 2
    OR (SELECT COALESCE(SUM(debit_cents), 0) FROM journal_lines WHERE entry_id = NEW.id)
       <> (SELECT COALESCE(SUM(credit_cents), 0) FROM journal_lines WHERE entry_id = NEW.id)
    OR (SELECT status FROM proposals WHERE id = NEW.proposal_id) IS NOT 'approved'
    OR NEW.posted_by IS NULL OR trim(NEW.posted_by) = '' OR NEW.posted_at IS NULL)
BEGIN SELECT RAISE(ABORT, 'entry is unbalanced, has < 2 lines, or lacks human approval'); END;
CREATE TRIGGER IF NOT EXISTS je_posted_immutable BEFORE UPDATE ON journal_entries
WHEN OLD.status = 'posted'
BEGIN SELECT RAISE(ABORT, 'posted entries are immutable; post a reversing entry'); END;
CREATE TRIGGER IF NOT EXISTS je_no_delete_posted BEFORE DELETE ON journal_entries
WHEN OLD.status = 'posted'
BEGIN SELECT RAISE(ABORT, 'posted entries are immutable; post a reversing entry'); END;
CREATE TRIGGER IF NOT EXISTS jl_insert_staging BEFORE INSERT ON journal_lines
WHEN (SELECT status FROM journal_entries WHERE id = NEW.entry_id) IS NOT 'staging'
BEGIN SELECT RAISE(ABORT, 'lines can only be added to a staging entry'); END;
CREATE TRIGGER IF NOT EXISTS jl_no_update BEFORE UPDATE ON journal_lines
BEGIN SELECT RAISE(ABORT, 'journal lines are immutable'); END;
CREATE TRIGGER IF NOT EXISTS jl_no_delete_posted BEFORE DELETE ON journal_lines
WHEN (SELECT status FROM journal_entries WHERE id = OLD.entry_id) = 'posted'
BEGIN SELECT RAISE(ABORT, 'posted entries are immutable'); END;

-- A journal entry can only come from a journal_entry proposal (an approved
-- bank_match proposal must never be usable to post an entry).
CREATE TRIGGER IF NOT EXISTS je_requires_journal_proposal BEFORE INSERT ON journal_entries
WHEN (SELECT kind FROM proposals WHERE id = NEW.proposal_id) IS NOT 'journal_entry'
BEGIN SELECT RAISE(ABORT, 'journal entries can only come from journal_entry proposals'); END;

-- ------------------------------------------------------- bank reconciliation
-- An approved bank_match proposal records that one statement line corresponds
-- to one line of a POSTED entry. It never creates or changes ledger rows.
CREATE TABLE IF NOT EXISTS bank_matches (
    id                INTEGER PRIMARY KEY,
    proposal_id       INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
    journal_line_id   INTEGER NOT NULL UNIQUE REFERENCES journal_lines(id),
    account_code      TEXT NOT NULL REFERENCES accounts(code),
    bank_document_id  INTEGER NOT NULL REFERENCES documents(id),
    bank_chunk_id     TEXT NOT NULL REFERENCES chunks(id),
    bank_line_ref     TEXT NOT NULL,
    bank_date         TEXT NOT NULL,
    bank_description  TEXT NOT NULL DEFAULT '',
    bank_amount_cents INTEGER NOT NULL CHECK (bank_amount_cents <> 0),  -- negative = withdrawal
    matched_by        TEXT NOT NULL CHECK (trim(matched_by) <> ''),
    matched_at        TEXT NOT NULL,
    UNIQUE (bank_document_id, bank_line_ref)
);
CREATE TRIGGER IF NOT EXISTS bm_insert_rules BEFORE INSERT ON bank_matches
WHEN (SELECT kind FROM proposals WHERE id = NEW.proposal_id) IS NOT 'bank_match'
  OR (SELECT status FROM proposals WHERE id = NEW.proposal_id) IS NOT 'approved'
  OR (SELECT e.status FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id
      WHERE l.id = NEW.journal_line_id) IS NOT 'posted'
  OR (SELECT account_code FROM journal_lines WHERE id = NEW.journal_line_id) IS NOT NEW.account_code
  OR NOT (
       (NEW.bank_amount_cents < 0 AND (SELECT credit_cents FROM journal_lines WHERE id = NEW.journal_line_id) = -NEW.bank_amount_cents)
    OR (NEW.bank_amount_cents > 0 AND (SELECT debit_cents  FROM journal_lines WHERE id = NEW.journal_line_id) =  NEW.bank_amount_cents))
  OR (SELECT document_id FROM chunks WHERE id = NEW.bank_chunk_id) IS NOT NEW.bank_document_id
BEGIN SELECT RAISE(ABORT, 'match needs an approved bank_match proposal and a posted line with the same account, amount and side'); END;
CREATE TRIGGER IF NOT EXISTS bm_no_update BEFORE UPDATE ON bank_matches
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
CREATE TRIGGER IF NOT EXISTS bm_no_delete BEFORE DELETE ON bank_matches
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;

CREATE TRIGGER IF NOT EXISTS je_period_lock_insert BEFORE INSERT ON journal_entries
WHEN NEW.entry_date <= (SELECT value FROM meta WHERE key = 'period_lock')
BEGIN SELECT RAISE(ABORT, 'entry date is in a locked period'); END;
CREATE TRIGGER IF NOT EXISTS je_period_lock_update BEFORE UPDATE OF entry_date, status ON journal_entries
WHEN OLD.status <> 'posted' AND NEW.entry_date <= (SELECT value FROM meta WHERE key = 'period_lock')
BEGIN SELECT RAISE(ABORT, 'entry date is in a locked period'); END;

CREATE TRIGGER IF NOT EXISTS accounts_code_fixed BEFORE UPDATE OF code ON accounts
WHEN NEW.code IS NOT OLD.code
BEGIN SELECT RAISE(ABORT, 'account codes cannot be changed; add a new account instead'); END;
CREATE TRIGGER IF NOT EXISTS accounts_frozen_when_used BEFORE UPDATE OF name, type ON accounts
WHEN (NEW.name IS NOT OLD.name OR NEW.type IS NOT OLD.type)
 AND EXISTS (SELECT 1 FROM journal_lines WHERE account_code = OLD.code)
BEGIN SELECT RAISE(ABORT, 'this account has journal lines; its name and type can no longer change'); END;
CREATE TRIGGER IF NOT EXISTS accounts_no_delete BEFORE DELETE ON accounts
BEGIN SELECT RAISE(ABORT, 'accounts are never deleted; deactivate them instead'); END;

CREATE TABLE IF NOT EXISTS bank_match_voids (
    id            INTEGER PRIMARY KEY,
    proposal_id   INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
    bank_match_id INTEGER UNIQUE REFERENCES bank_matches(id),
    group_id      INTEGER UNIQUE REFERENCES bank_match_groups(id),
    reason        TEXT NOT NULL CHECK (length(trim(reason)) >= 5),
    voided_by     TEXT NOT NULL CHECK (trim(voided_by) <> ''),
    voided_at     TEXT NOT NULL,
    CHECK ((bank_match_id IS NULL) <> (group_id IS NULL))
);
CREATE TABLE IF NOT EXISTS bank_match_groups (
    id           INTEGER PRIMARY KEY,
    proposal_id  INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
    account_code TEXT NOT NULL REFERENCES accounts(code),
    status       TEXT NOT NULL CHECK (status IN ('staging','recorded')),
    matched_by   TEXT NOT NULL CHECK (trim(matched_by) <> ''),
    matched_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bank_match_group_items (
    id               INTEGER PRIMARY KEY,
    group_id         INTEGER NOT NULL REFERENCES bank_match_groups(id),
    journal_line_id  INTEGER REFERENCES journal_lines(id),
    bank_document_id INTEGER REFERENCES documents(id),
    bank_chunk_id    TEXT REFERENCES chunks(id),
    bank_line_ref    TEXT,
    bank_date        TEXT,
    bank_description TEXT NOT NULL DEFAULT '',
    amount_cents     INTEGER NOT NULL CHECK (amount_cents <> 0),  -- bank-side sign: negative = money out
    CHECK ((journal_line_id IS NULL) <> (bank_document_id IS NULL)),
    CHECK (bank_document_id IS NULL OR (bank_chunk_id IS NOT NULL AND bank_line_ref IS NOT NULL
                                        AND bank_date IS NOT NULL))
);
CREATE TRIGGER IF NOT EXISTS bmg_insert_rules BEFORE INSERT ON bank_match_groups
WHEN NEW.status <> 'staging'
  OR (SELECT kind FROM proposals WHERE id = NEW.proposal_id) IS NOT 'bank_match_group'
  OR (SELECT status FROM proposals WHERE id = NEW.proposal_id) IS NOT 'approved'
  OR (SELECT type FROM accounts WHERE code = NEW.account_code) IS NOT 'asset'
BEGIN SELECT RAISE(ABORT, 'a split match needs an approved bank_match_group proposal on a cash account'); END;
CREATE TRIGGER IF NOT EXISTS bmg_record_rules BEFORE UPDATE ON bank_match_groups
WHEN OLD.status <> 'staging' OR NEW.status <> 'recorded'
  OR NEW.id IS NOT OLD.id OR NEW.proposal_id IS NOT OLD.proposal_id OR NEW.account_code IS NOT OLD.account_code
  OR NEW.matched_by IS NOT OLD.matched_by OR NEW.matched_at IS NOT OLD.matched_at
  OR (SELECT COUNT(*) FROM bank_match_group_items WHERE group_id = NEW.id AND journal_line_id IS NOT NULL) < 1
  OR (SELECT COUNT(*) FROM bank_match_group_items WHERE group_id = NEW.id AND bank_document_id IS NOT NULL) < 1
  OR (SELECT SUM(amount_cents) FROM bank_match_group_items WHERE group_id = NEW.id AND journal_line_id IS NOT NULL)
     IS NOT (SELECT SUM(amount_cents) FROM bank_match_group_items WHERE group_id = NEW.id AND bank_document_id IS NOT NULL)
BEGIN SELECT RAISE(ABORT, 'a split match is immutable once recorded, and both sides must total the same'); END;
CREATE TRIGGER IF NOT EXISTS bmg_no_delete BEFORE DELETE ON bank_match_groups
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
CREATE TRIGGER IF NOT EXISTS bmgi_insert_rules BEFORE INSERT ON bank_match_group_items
WHEN (SELECT status FROM bank_match_groups WHERE id = NEW.group_id) IS NOT 'staging'
  OR (NEW.journal_line_id IS NOT NULL AND (
        (SELECT e.status FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id
         WHERE l.id = NEW.journal_line_id) IS NOT 'posted'
     OR (SELECT account_code FROM journal_lines WHERE id = NEW.journal_line_id)
        IS NOT (SELECT account_code FROM bank_match_groups WHERE id = NEW.group_id)
     OR (SELECT debit_cents - credit_cents FROM journal_lines WHERE id = NEW.journal_line_id) IS NOT NEW.amount_cents
     OR EXISTS (SELECT 1 FROM bank_matches m WHERE m.journal_line_id = NEW.journal_line_id AND NOT EXISTS (SELECT 1 FROM bank_match_voids v WHERE v.bank_match_id = m.id))
     OR EXISTS (SELECT 1 FROM bank_match_group_items i JOIN bank_match_groups g ON g.id = i.group_id
                WHERE i.journal_line_id = NEW.journal_line_id AND (g.id = NEW.group_id OR (g.status = 'recorded' AND NOT EXISTS (SELECT 1 FROM bank_match_voids v WHERE v.group_id = g.id))))))
  OR (NEW.bank_document_id IS NOT NULL AND (
        (SELECT document_id FROM chunks WHERE id = NEW.bank_chunk_id) IS NOT NEW.bank_document_id
     OR EXISTS (SELECT 1 FROM bank_matches m WHERE m.bank_document_id = NEW.bank_document_id
                AND m.bank_line_ref = NEW.bank_line_ref AND NOT EXISTS (SELECT 1 FROM bank_match_voids v WHERE v.bank_match_id = m.id))
     OR EXISTS (SELECT 1 FROM bank_match_group_items i JOIN bank_match_groups g ON g.id = i.group_id
                WHERE i.bank_document_id = NEW.bank_document_id AND i.bank_line_ref = NEW.bank_line_ref
                  AND (g.id = NEW.group_id OR (g.status = 'recorded' AND NOT EXISTS (SELECT 1 FROM bank_match_voids v WHERE v.group_id = g.id))))))
BEGIN SELECT RAISE(ABORT, 'split match item must be a posted line on this account with this amount, or a cited statement line, and not already matched'); END;
CREATE TRIGGER IF NOT EXISTS bmgi_no_update BEFORE UPDATE ON bank_match_group_items
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
CREATE TRIGGER IF NOT EXISTS bmgi_no_delete BEFORE DELETE ON bank_match_group_items
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
CREATE TRIGGER IF NOT EXISTS bm_not_in_active_group BEFORE INSERT ON bank_matches
WHEN EXISTS (SELECT 1 FROM bank_match_group_items i JOIN bank_match_groups g ON g.id = i.group_id
             WHERE (g.status = 'recorded' AND NOT EXISTS (SELECT 1 FROM bank_match_voids v WHERE v.group_id = g.id))
               AND (i.journal_line_id = NEW.journal_line_id
                    OR (i.bank_document_id = NEW.bank_document_id AND i.bank_line_ref = NEW.bank_line_ref)))
BEGIN SELECT RAISE(ABORT, 'that line is already part of a split match'); END;
CREATE TRIGGER IF NOT EXISTS bmv_insert_rules BEFORE INSERT ON bank_match_voids
WHEN (SELECT kind FROM proposals WHERE id = NEW.proposal_id) IS NOT 'bank_unmatch'
  OR (SELECT status FROM proposals WHERE id = NEW.proposal_id) IS NOT 'approved'
  OR (NEW.bank_match_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM bank_matches WHERE id = NEW.bank_match_id))
  OR (NEW.group_id IS NOT NULL AND (SELECT status FROM bank_match_groups WHERE id = NEW.group_id) IS NOT 'recorded')
BEGIN SELECT RAISE(ABORT, 'undoing a match needs an approved bank_unmatch proposal for a recorded match'); END;
CREATE TRIGGER IF NOT EXISTS bmv_no_update BEFORE UPDATE ON bank_match_voids
BEGIN SELECT RAISE(ABORT, 'undone matches are part of the history and cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS bmv_no_delete BEFORE DELETE ON bank_match_voids
BEGIN SELECT RAISE(ABORT, 'undone matches are part of the history and cannot be changed'); END;
