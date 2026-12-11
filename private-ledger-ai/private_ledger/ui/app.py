"""Gradio UI: layout and wiring only.

Rendering lives in ``components`` (pure HTML helpers) and ``review_view``;
read-only data in ``queries``. Every handler resolves the client from the
selected id on each request: there is no server-side "current client".
Nothing here writes to a ledger: all ledger-affecting actions call the
review queue, the period-lock control or the agents' submit functions.
"""

from __future__ import annotations

import json
import logging
import time
import os
import re
from pathlib import Path

import gradio as gr

from private_ledger.controls import audit, chart, checkpoints, corrections, period, reconciliation, review_queue
from private_ledger.entries import bulk_csv, chart_file, form
from private_ledger.entries import common as entries_common
from private_ledger.entries.form import MAX_FORM_LINES
from private_ledger.entries.quick_text import QuickEntryError, parse_quick_entry
from private_ledger.ingest.loaders import SUPPORTED
from private_ledger.reports import close_package
from private_ledger.reports import journal as journal_report
from private_ledger.reports import reconciliation as recon_report
from private_ledger.reports import trial_balance as tb_report
from private_ledger import backup, install, practice, release, startup
from private_ledger import actions, archive, navigation
from private_ledger.agents import document_batch, investigator, month_end
from private_ledger.services import Services
from private_ledger.ui import agent_view
from private_ledger.ui.errors import explain as errors_explain
from private_ledger.ui.errors import guarded, set_log_dir
from private_ledger.ui import components as ui
from private_ledger.ui import delivery
from private_ledger.ui import linked
from private_ledger.ui import queries as q
from private_ledger.ui.review_view import proposal_summary_md
from private_ledger.ui.theme import CSS, HEAD_JS, TOGGLE_JS, build_theme
from private_ledger.workspaces import WorkspaceError

log = logging.getLogger(__name__)

MATCH_HEADERS = ["Proposal #", "Statement date", "Description", "Amount", "Matched to journal entry"]
MAX_FILES_PER_UPLOAD = 20
EXC_HEADERS = ["Statement date", "Description", "Amount", "Diagnosis", "What the books show", "Source"]
EXC_CATEGORY = {"not_in_books": "Missing from the books", "booked_backwards": "Booked on the wrong side",
                "timing": "Timing / entry date", "other_account": "Booked through another account",
                "possible_duplicate": "Possible duplicate charge", "transposed_digits": "Possible transposed digits",
                "ambiguous": "Several entries fit", "unverifiable": "Not verifiable"}
OUT_HEADERS = ["Journal entry #", "Date", "Memo", "Amount"]
PREV_HEADERS = ["Statement date", "Description", "Amount", "Status", "Proposal #"]
BULK_HEADERS = ["Row(s)", "Entry date", "Entry memo", "Problem"]
MANUAL_EXAMPLE = json.dumps({
    "date": "2026-03-31",
    "memo": "March bank service fee",
    "lines": [
        {"account": "6100", "debit": "25.00", "memo": "Monthly fee per statement"},
        {"account": "1000", "credit": "25.00"},
    ],
}, indent=2)
NO_CLIENT = ui.empty_state("No Client Selected",
                           "Every screen works on one client at a time.",
                           "Next: choose a client in Client workspace at the top, or click + New Client.")


def H(value="", **kwargs) -> gr.HTML:
    """HTML slot without its own frame or padding, so empty message slots take no space."""
    kwargs.setdefault("padding", False)
    kwargs.setdefault("container", False)
    return gr.HTML(value, **kwargs)


def build_app(services: Services) -> gr.Blocks:
    s = services.settings
    set_log_dir(s.data_dir / "logs")      # unexpected errors: details saved here, plain message on screen

    # ================================================================ shared helpers
    def ws_of(cid):
        return services.workspace(cid)

    # Selections that drive actions remember the client they were made in, so a selection can
    # never act on another client after a switch (entry #5 of one client is not entry #5 of another).
    tag, mine = ui.tag_for, ui.owned_by

    def client_choices():
        return [(w.name, w.id) for w in services.workspaces.list()]

    def ai_state() -> str:
        st = services.system_status()
        if st.ollama_ok and st.chat_model_ok and st.embed_model_ok:
            return "ok"
        return "models_missing" if st.ollama_ok else "down"

    def lock_of(cid):
        return entries_common.read_lock(ws_of(cid)) if cid else None

    def header(cid):
        guard_on, blocked = services.guard_status()
        name = ws_of(cid).name if cid else None
        sample = bool(cid) and q.is_practice(ws_of(cid))
        return ui.header_html(ui.HeaderState(name, lock_of(cid), ai_state(), guard_on, len(blocked), sample))

    def header_quiet(cid):
        """The header for the periodic status refresh: never raises (a failed refresh just waits a minute)."""
        try:
            return header(cid)
        except Exception:                     # e.g. the client was archived in another window
            return gr.skip()

    def lock_banner(cid, where: str):
        lock = lock_of(cid)
        if not lock:
            return ""
        return ui.banner("info", f"Books are locked through {lock}",
                         f"{where} dated on or before {lock} will be refused. Use a later date, or change the "
                         "lock on Audit & Controls → Period Lock.")

    def audit_note(cid, action: str) -> str:
        seq = q.latest_event_seq(ws_of(cid), action)
        return f" Recorded in the audit trail as event #{seq}." if seq else ""

    # ================================================================ home
    HOME_HINT = ('<div class="pla-flow-hint">The usual month runs left to right. <b>Prepare the Period</b> (below) '
                 "does the preparation for steps 1 to 4 for a whole period in one run: entries, bank matches, review "
                 "notes, workpapers and the close package. You still decide every item in the Review Queue.</div>")

    # The practice path's own next click (q.practice_step), so the button always matches the card.
    PRACTICE_BUTTON = {1: ("Open Review Queue", "review"), 2: ("Open Bank Reconciliation", "screen:recon"),
                       3: ("Open Review Queue", "review"), 4: ("Open Bank Reconciliation", "screen:recon"),
                       5: ("Open Trial Balance", "screen:trial-balance")}

    def shortcuts(f) -> str:
        links = ([("High-Priority Items", navigation.queue("high"))] if f.high else []) + [
            ("Everything Waiting for Review", navigation.queue("pending")),
            ("Latest Reconciliation", f.recon_target),
            ("Prepare Period Close", navigation.screen("period-close")),
            ("Month-End Checklist", navigation.screen("checklist")),
            ("Posted Journal", navigation.screen("journal")),
            ("Trial Balance", navigation.screen("trial-balance")),
            ("Audit Trail", navigation.screen("audit"))]
        return ui.shortcuts_html(links)

    def home_cards(d, f) -> str:
        r = f.readiness
        period = f"{f.period[0]} to {f.period[1]}" if f.period[0] else "no period yet"
        if f.unmatched or f.cash_issues:
            recon = (f"{f.unmatched} open" if f.unmatched else "Out of date",
                     "statement lines not in the books" if f.unmatched else "process the statement again", "attn")
        elif f.pending_matches:
            recon = (f"{f.pending_matches} to approve", "proposed matches in the Review Queue", "attn")
        elif f.reconciled:
            recon = ("Reconciled", period, "good")
        else:
            recon = ("Not run", "no statement reconciled yet", "")
        detail = " · ".join(x for x in [f"{f.high} high priority" if f.high else "",
                                         ui.plural(f.pending_entries, "entry", "entries") if f.pending_entries else "",
                                         ui.plural(f.pending_matches, "match", "matches") if f.pending_matches else "",
                                         ui.plural(f.pending_notes, "note") if f.pending_notes else ""] if x)
        cards = [
            ui.kpi("Waiting for Review", str(d.pending), detail or "nothing waiting", "attn" if d.pending else "good",
                   navigation.queue("high") if f.high else navigation.queue("pending"),
                   "Open the Review Queue"),
            ui.kpi("Bank Reconciliation", recon[0], recon[1], recon[2], f.recon_target,
                   "Open the latest reconciliation"),
            ui.kpi("Documents", str(d.docs_total),
                   f"{d.docs_waiting} not searchable yet" if d.docs_waiting else
                   ("all searchable" if d.docs_total else "none uploaded"), "attn" if d.docs_waiting else "",
                   navigation.screen("docs"), "Open Documents"),
            ui.kpi("Close Readiness", r.label.split(" (")[0] if r is not None and not f.locked else
                   ("Locked" if f.locked else "Not prepared"),
                   (f"{r.label.split(' (', 1)[1].rstrip(')')} · " if r is not None and " (" in r.label and
                    not f.locked else "") + period,
                   "good" if (f.locked or (r is not None and r.level == "ready")) else
                   ("attn" if r is not None and r.level in ("blocked", "needs_documents") else ""),
                   navigation.screen("period-close"), "Open Prepare Period Close"),
            ui.kpi("Period Lock", "Locked" if d.lock_date else "Open",
                   f"through {d.lock_date}" if d.lock_date else "no lock set", "",
                   navigation.screen("lock"), "Open Period Lock"),
            ui.kpi("Audit Trail", "Verified" if d.audit_ok else "BROKEN",
                   f"{d.audit_events} events, hash chain intact" if d.audit_ok else d.audit_problem,
                   "good" if d.audit_ok else "bad", navigation.screen("audit"), "Open the audit trail"),
        ]
        return ui.kpi_grid(cards).replace('class="pla-kpis"', 'class="pla-kpis six"', 1)

    @guarded("loading the overview")
    def home(cid):
        """Returns: title, kpis, next html, next button, next target, activity, welcome col, dash col, flow."""
        if not cid:
            has_clients = bool(client_choices())
            title = ui.page_title("Welcome to Private Ledger AI",
                                  "Private, local bookkeeping assistance. AI proposes; you approve.")
            choose = ui.empty_state("Choose a Client to Begin",
                                    "Pick a client in the Client workspace list above to see its overview.",
                                    "Next: open the Client workspace list at the top and choose a client, or click "
                                    "+ New Client.") if has_clients else ""
            return (title, choose, "", gr.Button(visible=False), "home", "",
                    gr.Column(visible=not has_clients), gr.Column(visible=has_clients), "")
        ws = ws_of(cid)
        d = q.dashboard(ws)
        if d.audit_ok:   # also compare with the independent checkpoints (see controls.checkpoints)
            conn = ws.connect()
            try:
                cps = checkpoints.check(conn, services.workspaces.checkpoints(cid))
            finally:
                conn.close()
            if not cps.ok:
                d.audit_ok, d.audit_problem = False, "history rewritten: " + cps.problems[0]
        att = q.attention(ws)
        f = q.workflow(ws, d, att)
        title_, why, label, target = q.primary_action(d, f)
        eyebrow = ""
        path = ""
        if d.practice and d.audit_ok:
            step, what, click = q.practice_step(ws)
            eyebrow, title_, why = f"Practice client · step {step} of 5", what, f"Next click: {click}"
            label, target = PRACTICE_BUTTON.get(step, (label, target))
            path = ui.tip("The whole practice path (5 steps)",
                          "1. Approve the 7 sample journal entries in the Review Queue (nothing is posted until you "
                          "do). 2. On Bank Reconciliation, process practice_bank_statement.csv against 1000 - "
                          "Operating cash: you will see one-to-one matches, two split matches, an outstanding check "
                          "and the interest line (if the local AI is running it also drafts an entry for it). "
                          "3. Approve those proposals. 4. Process the statement again: if the AI drafted an entry in "
                          "step 2, this run matches it (approve that match and process once more); the statement now "
                          "reconciles; download the PDF workpaper. 5. Look at the trial balance and export a backup. "
                          "Everything you do is recorded in the audit trail. This client holds sample data only and "
                          "is separate from your real clients.")
        next_html = ui.next_action_html(title_, why, eyebrow)
        if not d.audit_ok:
            next_html = ui.banner("danger", "The audit trail failed verification",
                                  f"{d.audit_problem}. Stop and investigate before approving anything.")
        flow = (ui.workflow_html(f.steps, None, None, "This Client's Monthly Workflow") + HOME_HINT + shortcuts(f))
        page = ui.page_title(d.client_name, "Where this client stands, and the next thing to do")
        return (page, path + home_cards(d, f), next_html, gr.Button(value=label, visible=True), target,
                ui.attention_card(att.high, att.lines, att.last_run, att.readiness, att.period, att.links,
                                  att.run_id)
                + ui.section("Recent Activity") + ui.activity_list(d.recent), gr.Column(visible=False),
                gr.Column(visible=True), flow)

    FLOW_KEYS = ("docs", "journal", "review", "recon", "close")

    def flow_strip(cid, key: str) -> str:
        """The workflow strip at the top of a workflow screen: where the client stands, You are here, Next."""
        if not cid:
            return ""
        try:
            f = q.workflow(ws_of(cid))
        except Exception:                      # wayfinding must never break the screen it sits on
            log.exception("workflow strip")
            return ""
        return ui.workflow_html(f.steps, key, q.flow_next(f, key))

    def flow_all(cid):
        """All five strips at once (client switch): one reading of the books for all of them."""
        if not cid:
            return ("",) * len(FLOW_KEYS)
        try:
            f = q.workflow(ws_of(cid))
        except Exception:
            log.exception("workflow strip")
            return ("",) * len(FLOW_KEYS)
        return tuple(ui.workflow_html(f.steps, k, q.flow_next(f, k)) for k in FLOW_KEYS)

    @guarded("creating the client")
    def create_client(name):
        try:
            ws = services.workspaces.create(name, services.actor)
        except WorkspaceError as exc:
            return gr.skip(), gr.skip(), ui.banner("danger", "Could not create the workspace", str(exc)), gr.skip()
        gr.Info(f"Created and opened {ws.name}", duration=3)
        return (gr.Dropdown(choices=client_choices(), value=ws.id), "",
                ui.banner("success", f"Created {ws.name}", "This client now has its own private database, "
                          "documents folder and search index."), gr.Row(visible=False))

    @guarded("creating the practice client")
    def practice_client(progress=gr.Progress()):
        progress(0.3, desc="Creating the practice client and loading sample data…")
        try:
            res = practice.create_practice_workspace(services, services.actor)
        except WorkspaceError as exc:
            return gr.skip(), ui.banner("danger", "Could not create the practice client", str(exc))
        except (OSError, ValueError) as exc:
            return gr.skip(), ui.banner("danger", "Could not create the practice client", errors_explain(exc))
        gr.Info(f"Opened {res.name}: {res.queued} sample entries are waiting for your review", duration=4)
        return gr.Dropdown(choices=client_choices(), value=res.client_id), ""

    @guarded("opening the practice client")
    def open_practice(fresh=False, progress=gr.Progress()):
        """The practice client you already have (or a new one when there is none, or when ``fresh``).
        Returns: client, message."""
        if not fresh:
            found = practice.find_practice_clients(services)
            if found:
                cid, name = found[0]
                gr.Info(f"Opened {name}", duration=3)
                return (gr.Dropdown(choices=client_choices(), value=cid),
                        ui.banner("success", f"Opened {name}", "Your existing practice client (sample data only). "
                                  "To practice again from the beginning, click Start a Fresh Practice Client on the "
                                  "System tab."))
        dropdown, msg = practice_client(progress)
        return dropdown, msg or (ui.banner("success", "Practice client ready", "Sample entries are waiting in the "
                                           "Review Queue; Home shows the next click.") if fresh else "")

    # ================================================================ about / what's new
    def about():
        s = services.settings
        ai = {"ok": "Ready", "models_missing": "Running, but a model is missing (see Status below)",
              "down": "Not running: start 'Ollama' from the Start menu (documents, entries and reviews work without "
                      "it)"}.get(ai_state(), "Unknown")
        rows = [("Data folder", f"<code>{ui.esc(s.data_dir)}</code>"),
                ("Address", f"<code>http://{ui.esc(s.host)}:{s.port}</code> (this computer only)"
                 + (", password protected" if s.ui_password else "")),
                ("Local AI", ui.esc(ai)),
                ("Error logs", f"<code>{ui.esc(s.data_dir / 'logs')}</code>"),
                ("Clients", f"{len(client_choices())} active, {len(services.archived_clients())} archived")]
        return ui.about_html(release.VERSION, release.DESCRIPTION, release.LOCAL, rows)

    def open_data_folder():
        path = services.settings.data_dir
        if startup.open_folder(path):
            return ui.banner("success", "Opened the data folder", f"{path}")
        return ui.banner("info", "Open the data folder yourself",
                         f"It could not be opened automatically on this computer. The folder is: {path} "
                         "(copy it into the File Explorer address bar).")

    def whats_new_now():
        has = bool(client_choices()) or bool(services.archived_clients())
        notes = release.whats_new(services.settings.data_dir, has)
        return gr.Row(visible=bool(notes)), ui.whats_new_html(release.VERSION, notes)

    def show_whats_new():
        return gr.Row(visible=True), ui.whats_new_html(release.VERSION, release.NOTES.get(release.VERSION, []))

    def dismiss_whats_new():
        release.dismiss_whats_new(services.settings.data_dir)
        return gr.Row(visible=False)

    # ================================================================ archive / restore
    def archived_items():
        return [{"client_id": a.client_id, "name": a.name, "archived_at": a.archived_at, "by": a.archived_by,
                 "folder": a.folder, "files": a.files, "bytes": a.bytes, "ready": a.ready, "problem": a.problem}
                for a in services.archived_clients()]

    def archived_row_html(it) -> str:
        size = f"{it['bytes'] / 1_048_576:,.1f} MB" if it["bytes"] >= 1_048_576 else f"{it['bytes'] / 1024:,.0f} KB"
        state = ("" if it["ready"] else
                 f'<div class="pla-help" style="color:var(--pla-danger)">Cannot be restored: {ui.esc(it["problem"])}</div>')
        return (f'<div class="pla-archived-name">{ui.esc(it["name"])}</div><div class="pla-help">Archived '
                f'{ui.esc(ui.fmt_ts(it["archived_at"]))} by {ui.esc(it["by"])} · {it["files"]} file(s), {size} · '
                f'kept in <code>archived/{ui.esc(it["folder"])}</code></div>{state}')

    def open_archive(cid):
        """Show the confirmation for the selected client. Returns: dialog, head, typed, go, target, error."""
        if not cid:
            return (gr.Column(visible=False), "", "", gr.Button(interactive=False), None, "")
        name = ws_of(cid).name
        head = ui.banner(
            "warning", "Archive this client?",
            f"<b class='pla-archive-name'>{ui.esc(name)}</b> will disappear from the client list. Its data is "
            "<b>kept</b>: the whole folder (database, documents, search index, reports) moves to the archive "
            "folder, nothing is deleted, and you can restore it from System → Archived Clients. To confirm, "
            "type the client name exactly as shown (capital letters count).", raw_body=True)
        return gr.Column(visible=True), head, "", gr.Button(interactive=False), cid, ""

    def confirm_typed(target, typed):
        if not target:
            return gr.Button(interactive=False)
        try:
            return gr.Button(interactive=typed == ws_of(target).name)
        except WorkspaceError:
            return gr.Button(interactive=False)

    def do_archive(cid, target, typed, progress=gr.Progress()):
        """Returns: client, dialog, typed, go, target, error, message, archived list."""
        keep = [gr.skip()] * 8
        if not target or cid != target:
            keep[5] = ui.banner("warning", "The selected client changed", "Open Archive Client again.")
            return keep
        progress(0.3, desc="Archiving: moving the client's folder to the archive…")
        try:
            a = services.archive_client(target, typed or "")
        except archive.ArchiveError as exc:
            keep[5] = ui.banner("danger", "Not archived", str(exc))
            return keep
        gr.Info(f"Archived {a.name}", duration=4)
        msg = ui.banner(
            "success", f"Archived {a.name}",
            f"It is no longer in the client list. Nothing was deleted: its folder is kept in "
            f"<code>archived/{ui.esc(a.folder)}</code> ({a.files} file(s)). "
            + navigation.a(navigation.screen("archived"), "Open Archived Clients") + " to restore it.", raw_body=True)
        return (gr.Dropdown(choices=client_choices(), value=None), gr.Column(visible=False), "",
                gr.Button(interactive=False), None, "", msg, archived_items())

    def restore(client_id, progress=gr.Progress()):
        """Returns: client, restore message, archived list, header message, tabs."""
        progress(0.3, desc="Restoring the client folder and checking its records…")
        try:
            ws = services.restore_client(client_id)
        except archive.ArchiveError as exc:
            return gr.skip(), ui.banner("danger", "Not restored", str(exc)), archived_items(), gr.skip(), gr.skip()
        gr.Info(f"Restored {ws.name}", duration=4)
        msg = ui.banner("success", f"Restored {ws.name}", "It is back in the client list and selected, with all its "
                        "documents, entries and history.")
        return (gr.Dropdown(choices=client_choices(), value=ws.id), msg, archived_items(), msg,
                gr.Tabs(selected="home"))

    def on_switch(cid):
        if cid:
            gr.Info(f"Now working in: {ws_of(cid).name}", duration=3)
        return header(cid), ""

    def gates(cid):
        has = bool(cid)
        return [gr.HTML(visible=not has) for _ in range(7)] + [gr.Column(visible=has) for _ in range(7)]

    # ================================================================ documents
    @guarded("listing the documents")
    def docs_view(cid):
        if not cid:
            return gr.Dataframe(value=[], visible=False), "", ui.section("Documents", 0)
        rows = q.doc_rows(ws_of(cid))
        empty = "" if rows else ui.empty_state(
            "No Documents Yet", "Drop bank statements, invoices or exports above, then click Upload and Index.",
            "Supported: " + ", ".join(sorted(SUPPORTED)))
        return gr.Dataframe(value=rows, visible=bool(rows)), empty, ui.section("Documents", len(rows))

    @guarded("uploading and indexing the documents")
    def upload(cid, files, progress=gr.Progress()):
        if not cid:
            return ui.banner("warning", "Select a client first"), gr.skip(), gr.skip(), gr.skip(), gr.skip()
        if not files:
            return (ui.banner("warning", "No files chosen", "Drop files on the area above or click it to choose."),
                    gr.skip(), gr.skip(), gr.skip(), gr.skip())
        paths = [Path(f if isinstance(f, str) else f.name) for f in files]
        done, problems = [], []
        try:
            if len(paths) > MAX_FILES_PER_UPLOAD:
                return (ui.banner("warning", f"{len(paths)} files chosen; upload at most {MAX_FILES_PER_UPLOAD} at a time",
                                  "Nothing was uploaded. Choose fewer files and try again (large batches are indexed "
                                  "one by one and can take a long time)."), gr.skip(), gr.skip(), gr.skip(), None)
            for i, p in enumerate(paths):
                progress((i, len(paths)), desc=f"Reading and indexing {p.name} ({i + 1} of {len(paths)})…")
                try:
                    (res,) = services.ingest(cid, [(p, p.name)])
                except Exception as exc:  # one bad file never stops the others
                    problems.append(f"{p.name}: could not be processed. {errors_explain(exc)}")
                    continue
                line = f"{res.name}: {res.message}"
                (done if res.status in ("indexed", "duplicate") else problems).append(line)
        finally:
            for p in paths:  # uploads are client data: never leave copies in the temp folder
                try:
                    os.remove(p)
                except OSError:
                    pass
        if problems and not done:
            msg = ui.banner("danger", f"{len(problems)} file(s) need attention", items=problems)
        elif problems:
            msg = ui.banner("warning", f"{len(done)} file(s) ready, {len(problems)} need attention", items=done + problems)
        else:
            msg = ui.banner("success", f"{len(done)} file(s) uploaded and searchable", items=done)
        table, empty, title = docs_view(cid)
        return msg, table, empty, title, None

    @guarded("indexing the documents")
    def retry_index(cid, progress=gr.Progress()):
        progress(0.2, desc="Indexing documents that were waiting for the local AI…")
        results = services.index_pending(cid)
        if not results:
            msg = ui.banner("info", "Nothing is waiting to be indexed")
        else:
            ok = [r for r in results if r.status == "indexed"]
            msg = ui.banner("success" if len(ok) == len(results) else "warning",
                            f"{len(ok)} of {len(results)} document(s) indexed",
                            items=[f"{r.name}: {r.message}" for r in results])
        return (msg, *docs_view(cid))

    @guarded("rebuilding the search index")
    def rebuild(cid, progress=gr.Progress()):
        progress(0.2, desc="Rebuilding the search index from the stored text…")
        results = services.rebuild_index(cid)
        ok = sum(r.status == "indexed" for r in results)
        return (ui.banner("success" if ok == len(results) else "warning", f"Search index rebuilt: {ok} of {len(results)} "
                          "documents indexed"), *docs_view(cid))

    # ================================================================ ask
    def ask_hint(cid):
        if not cid:
            return ""
        d = q.dashboard(ws_of(cid))
        if d.docs_indexed == 0:
            return ui.banner("info", "No searchable documents yet",
                             "Upload documents on the Documents tab first; answers only come from this client's files.")
        return ""

    @guarded("answering the question")
    def ask(cid, question, history):
        """Streams (chat, question box, message, sources)."""
        question = (question or "").strip()
        if not cid or not question:
            yield gr.skip(), gr.skip(), ui.banner("warning", "Type a question first"), gr.skip()
            return
        history = list(history or [])
        prior = [m for m in history if isinstance(m, dict)]
        history += [{"role": "user", "content": question},
                    {"role": "assistant", "content": "_Searching this client's documents…_"}]
        yield history, "", "", ""
        try:
            for partial, final in services.ask(cid, question, prior):
                if final is None:
                    history[-1] = {"role": "assistant", "content": partial}
                    yield history, "", "", ""
                    continue
                text = final.text
                for w in final.warnings:
                    text += f"\n\n> ⚠️ {w}"
                history[-1] = {"role": "assistant", "content": text}
                yield history, "", "", sources_md(final)
        except Exception as exc:  # surface Ollama / index problems next to the question
            history[-1] = {"role": "assistant", "content": "I could not answer that."}
            yield history, "", ui.banner("danger", "The local AI could not answer", errors_explain(exc)), ""

    def sources_md(final) -> str:
        if not final.sources:
            return ""
        cited = set(final.cited)
        ordered = sorted(final.sources, key=lambda src: (src.tag not in cited, int(src.tag[1:])))
        parts = ['<div class="pla-section">Sources</div>']
        for src in ordered:
            mark = "cited in the answer" if src.tag in cited else "retrieved, not cited"
            parts.append(f"<details {'open' if src.tag in cited else ''}><summary><b>[{src.tag}] "
                         f"{navigation.a(navigation.docname(src.document), src.document)}, "
                         f"{ui.esc(src.label)}</b> · {mark} · relevance {src.score:.2f}</summary>"
                         f'<pre class="pla-mono" style="white-space:pre-wrap">{ui.esc(src.text[:900])}</pre></details>')
        return "".join(parts)

    # ================================================================ journal entries: form
    def _rows(count, vals):
        count = max(1, min(int(count or 2), MAX_FORM_LINES))
        return [tuple(vals[i * 4:(i + 1) * 4]) for i in range(count)]

    def entry_accounts(cid):
        choices = entries_common.account_choices(ws_of(cid)) if cid else []
        return [gr.Dropdown(choices=choices) for _ in range(MAX_FORM_LINES)]

    def change_lines(count, delta):
        new = max(1, min(int(count or 2) + delta, MAX_FORM_LINES))
        rows = [gr.Row(visible=i < new) for i in range(MAX_FORM_LINES)]
        cleared = []
        for i in range(MAX_FORM_LINES):  # a removed row is emptied so it can never be submitted
            cleared += [None, "", "", ""] if i >= new else [gr.skip()] * 4
        return [new, *rows, *cleared]

    def live_check(cid, entry_date, memo, who, count, *vals):
        """Every edit: balance badge, the real validator's problems in plain words, and typed account
        codes expanded to "code - name"."""
        rows = _rows(count, vals)
        badge = form.balance_html(rows)
        no_change = [gr.skip()] * MAX_FORM_LINES
        typed = any(str(v or "").strip() for row in rows for v in row) or str(memo or "").strip()
        if not cid or not typed:
            return [badge, "", *no_change]
        ws = ws_of(cid)
        chart = entries_common.read_chart(ws)
        expand = []
        for i in range(MAX_FORM_LINES):
            raw = str(vals[i * 4] or "").strip()
            expand.append(f"{raw} - {chart[raw].name}" if raw in chart else gr.skip())
        payload = form.build_payload(entry_date, memo, rows)
        problems = form.form_problems(payload, chart, entries_common.read_lock(ws))
        if not str(who or "").strip():
            problems.append("Enter your name or initials in Proposed by.")
        if not problems:
            return [badge, ui.banner("success", "Ready to submit", "This entry passes every check."), *expand]
        return [badge, ui.banner("warning", "Before you can submit", items=problems), *expand]

    def _form_values(lines, labels):
        values = []
        for i in range(MAX_FORM_LINES):
            if i < len(lines):
                acct, dr, cr, lm = lines[i]
                values += [labels.get(acct, acct) if acct else None, dr, cr, lm]
            else:
                values += [None, "", "", ""]
        return values

    def _labels(cid):
        if not cid:
            return {}
        return {c: f"{c} - {a.name}" for c, a in entries_common.read_chart(ws_of(cid)).items()}

    def fill_from_text(cid, text, count, *vals):
        try:
            parsed = parse_quick_entry(text)
        except QuickEntryError as exc:  # leave the form exactly as it is
            return [ui.banner("warning", "Could not read that entry", str(exc))] + \
                [gr.skip()] * (3 + MAX_FORM_LINES + 4 * MAX_FORM_LINES)
        new = max(2, len(parsed.lines))
        msg = ui.banner("success", f"Filled {len(parsed.lines)} line(s) from your text",
                        "Check the voucher below, then click Add to Review Queue."
                        + ("" if parsed.date else " No date was given: pick one."))
        rows = [gr.Row(visible=i < new) for i in range(MAX_FORM_LINES)]
        return [msg, parsed.date or gr.skip(), parsed.memo or gr.skip(), new, *rows,
                *_form_values(parsed.lines, _labels(cid))]

    def _blank_form():
        rows = [gr.Row(visible=i < 2) for i in range(MAX_FORM_LINES)]
        return [None, "", 2, *rows, *([None, "", "", ""] * MAX_FORM_LINES)]

    @guarded("adding the entry to the review queue")
    def submit_form(cid, entry_date, memo, who, count, *vals):
        keep = [gr.skip()] * (3 + MAX_FORM_LINES + 4 * MAX_FORM_LINES)
        if not cid:
            return [ui.banner("warning", "Select a client first"), gr.skip(), gr.Button(visible=False), *keep]
        try:
            who = entries_common.check_proposer(who)
        except ValueError as exc:
            return [ui.banner("warning", "Who is proposing this entry?", str(exc)), gr.skip(),
                    gr.Button(visible=False), *keep]
        payload = form.build_payload(entry_date, memo, _rows(count, vals))
        result = entries_common.submit_user_entry(ws_of(cid), f"user:{who}", payload,
                                                  f"Entered with the journal entry form by {who}")
        if not result.queued:
            return [ui.banner("danger", "Not added to the queue. Fix these first:",
                              items=entries_common.describe_errors(result.errors)),
                    gr.skip(), gr.Button(visible=False), *keep]
        msg = ui.banner("success", f"Proposal #{result.proposal_id} is now in the Review Queue",
                        "Nothing has been posted. A reviewer approves it on the Review Queue tab. "
                        "The form has been cleared for the next entry.")
        return [msg, result.proposal_id, gr.Button(visible=True), *_blank_form()]

    def clear_form():
        return [*_blank_form(), "", ""]

    @guarded("adding the JSON proposal")
    def propose_json(cid, raw, proposed_by):
        if not cid:
            return ui.banner("warning", "Select a client first"), gr.skip()
        try:
            who = entries_common.check_proposer(proposed_by)
            payload = json.loads(raw or "")
            if not isinstance(payload, dict):
                raise ValueError("The proposal must be a JSON object.")
        except (ValueError, json.JSONDecodeError) as exc:
            return ui.banner("danger", "Not queued", str(exc)), gr.skip()
        conn = ws_of(cid).connect()
        try:
            new_id = review_queue.enqueue(conn, source=f"user:{who}", kind="journal_entry", payload=payload,
                                          rationale="Proposed as JSON (advanced)")
        except review_queue.ReviewError as exc:
            return ui.banner("danger", "Not queued", str(exc)), gr.skip()
        finally:
            conn.close()
        return ui.banner("success", f"Proposal #{new_id} is in the Review Queue",
                         "JSON proposals are queued even when invalid; the reviewer sees the problems."), new_id

    # ================================================================ journal entries: AI and bulk
    @guarded("drafting with the AI")
    def draft_with_agent(cid, instruction, doc, line, progress=gr.Progress()):
        if not cid:
            return ui.banner("warning", "Select a client first"), gr.skip(), gr.Button(visible=False)
        progress(0.15, desc="Reading this client's documents and books and drafting with the local model "
                            "(can take a minute on a laptop)…")
        result = services.draft_entry(cid, instruction or "", document_id=int(doc) if doc else None,
                                      statement_line=line or None)
        html = agent_view.drafter_result_html(result, audit_note(cid, "agent.run"))
        if result.status == "proposed":
            return html, result.proposal_id, gr.Button(visible=True)
        return html, gr.skip(), gr.Button(visible=False)

    def drafter_docs(cid):
        docs = [(f"{d['original_name']}", str(d["id"])) for d in q.list_documents(ws_of(cid))
                if d["status"] == "indexed"] if cid else []
        return gr.Dropdown(choices=[("Search all of this client's documents", "")] + docs)

    def pick_document(cid, evt: gr.SelectData):
        row = evt.row_value or []
        try:
            doc_id, name, status = int(row[0]), row[1], row[5]
        except (IndexError, TypeError, ValueError):
            return gr.skip(), gr.skip(), gr.skip()
        if status != "Ready":
            return None, gr.Row(visible=True), ui.banner("info", f"{name} is not searchable yet",
                                                         "Index it first (Maintenance below).")
        return tag(cid, (doc_id, name)), gr.Row(visible=True), document_uses(cid, doc_id, name)

    def summary_card(cid, doc_id):
        from private_ledger.agents.document_summarizer import TYPE_LABELS, latest_summaries
        sm = latest_summaries(ws_of(cid)).get(doc_id) if cid and doc_id else None
        if not sm:
            return ""
        facts = [f"{f['label']}: {f['value']} ({f['locator']})" for f in sm.get("facts", [])]
        return ui.banner("info", f"{TYPE_LABELS.get(sm.get('doc_type'), sm.get('doc_type'))} · type "
                         f"{sm.get('type_check', '')}", f"{sm.get('summary', '')} (summarized {ui.fmt_ts(sm['ts'])}; "
                         "every fact below was found in the document text)", items=facts or None)

    @guarded("summarizing the document")
    def summarize_doc(cid, pick, progress=gr.Progress()):
        pick = mine(cid, pick)
        if not cid or not pick:
            return ui.banner("warning", "Click a document in the list first"), gr.skip()
        progress(0.2, desc="Reading the document with the local model…")
        r = services.summarize_document(cid, pick[0])
        if r.status == "summarized":
            return summary_card(cid, pick[0]) + ui.banner("success", r.message, "Saved as an audit note."
                                                          + audit_note(cid, "document.summarized")), q.doc_rows(ws_of(cid))
        kind = "danger" if r.status == "error" else "info"
        return ui.banner(kind, "No summary saved", r.message + " Nothing was stored.") , gr.skip()

    @guarded("building the month-end checklist")
    def build_month_end(cid, month, progress=gr.Progress()):
        if not cid:
            return "", gr.Dataframe(visible=False), None, "", gr.DownloadButton(visible=False)
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", (month or "").strip()):
            return (ui.banner("warning", "Enter the month as YYYY-MM, e.g. 2026-03"), gr.Dataframe(visible=False), None,
                    "", gr.DownloadButton(visible=False))
        cl = services.month_end_checklist(cid, month.strip())
        icon = {"done": "✅ Done", "open": "⬜ Open", "attention": "⚠️ Needs attention"}
        rows = linked.checklist_rows(ws_of(cid), cl, icon)
        n_att, n_open = len(cl.by_status("attention")), len(cl.by_status("open"))
        kind = "warning" if n_att else "info" if n_open else "success"
        head = ui.banner(kind, f"{cl.month}: {len(cl.by_status('done'))} done · {n_open} open · {n_att} need attention",
                         "Built from the books as they are now (read-only)." + audit_note(cid, "agent.run"))
        return head, gr.Dataframe(value=rows, visible=True), tag(cid, cl), "", gr.DownloadButton(visible=False)

    @guarded("preparing the month-end pack")
    def prepare_pack(cid, month, progress=gr.Progress()):
        hide = gr.Dataframe(value=[], visible=False)
        no = gr.DownloadButton(visible=False)
        if not cid:
            return ui.banner("warning", "Select a client first"), hide, hide, no, no, ""
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", (month or "").strip()):
            return ui.banner("warning", "Enter the month as YYYY-MM, e.g. 2026-03"), hide, hide, no, no, ""
        pack = services.prepare_month_end_pack(cid, month.strip(), progress=lambda f, d: progress(max(f, 0.05), desc=d))
        order = linked.order_rows(pack.priority, with_origin=True)
        unmatched = linked.unmatched_rows(pack.unmatched, navigation.context(ws_of(cid))[1])
        msg = ui.banner("success", f"Month-end pack for {pack.month} is ready", pack.message +
                        " Work through the Review Queue in the order below; each item is still checked again when you "
                        "approve it." + audit_note(cid, "agent.run"))
        return (msg, gr.Dataframe(value=order, visible=bool(order)), gr.Dataframe(value=unmatched, visible=bool(unmatched)),
                gr.DownloadButton(value=str(pack.export.download), visible=True) if pack.export else no,
                gr.DownloadButton(value=str(pack.export_pdf.download), visible=True) if pack.export_pdf else no,
                ui.close_package_html(pack.package, *navigation.context(ws_of(cid))) if pack.package else "")

    @guarded("exporting the checklist")
    def export_month_end(cid, cl):
        cl = mine(cid, cl)
        if not cid or cl is None:
            return ui.banner("warning", "Build the checklist first"), gr.DownloadButton(visible=False)
        from private_ledger.reports import month_end as month_end_report
        out = month_end_report.export_workbook(ws_of(cid), cl, services.actor, services.settings.upload_tmp_dir / "reports",
                                          audit.utc_now())
        return (ui.banner("success", "Checklist ready", "Click Download Checklist (Excel) to save it. A copy is kept "
                          "in this client's folder." + audit_note(cid, "month_end.exported")),
                gr.DownloadButton(value=str(out.download),
                                                                                         visible=True))

    @guarded("raising review notes")
    def month_end_notes(cid, cl):
        cl = mine(cid, cl)
        if not cid or cl is None:
            return ui.banner("warning", "Build the checklist first")
        if not cl.by_status("attention"):
            return ui.banner("info", "Nothing needs attention", "No review notes were raised.")
        ids = services.month_end_notes(cid, cl)
        if not ids:
            return ui.banner("info", "Already raised", "Every item needing attention already has a review note.")
        return ui.banner("success", f"{ui.plural(len(ids), 'review note')} raised in the Review Queue",
                         "Acknowledge or dismiss each one there. Nothing in the books changed."
                         + audit_note(cid, "agent.run"))

    @guarded("reviewing the books")
    def review_books(cid, date_from, date_to, progress=gr.Progress()):
        if not cid:
            return ui.banner("warning", "Select a client first"), gr.Dataframe(visible=False)
        f = str(date_from)[:10] if date_from else None
        t = str(date_to)[:10] if date_to else None
        r = services.review_anomalies(cid, f, t)
        if r.status == "error":
            return ui.banner("danger", "The review failed", r.message), gr.Dataframe(visible=False)
        sev = {"high": "🔴 High", "medium": "🟡 Medium", "low": "⚪ Low"}
        rows = [[sev[x.severity], x.title, ", ".join(navigation.md(navigation.entry(e), f"#{e}") for e in x.entry_ids),
                 (navigation.md(navigation.proposal(x.proposal_id), f"Review note #{x.proposal_id}")
                  + (f"; {navigation.md(navigation.proposal(x.correction_id), f'reversal #{x.correction_id}')}"
                     if x.correction_id else "")
                  if x.status == "queued" else "Already raised"), x.suggested_action] for x in r.findings]
        if not rows:
            return (ui.banner("success", "No findings", "Every rule passed for these dates." + audit_note(cid, "agent.run")),
                    gr.Dataframe(visible=False))
        return (ui.banner("warning" if r.proposal_ids else "info", r.message,
                          "Open the Review Queue (type: Review notes) to acknowledge or dismiss each finding."
                          + audit_note(cid, "agent.run")), gr.Dataframe(value=rows, visible=True))

    def doc_context(cid, doc):
        """Choosing a document replaces any statement-line context and says what will be read."""
        if not cid or not doc:
            return gr.skip(), gr.skip(), gr.skip()
        name = next((d["original_name"] for d in q.list_documents(ws_of(cid)) if str(d["id"]) == str(doc)), "")
        return (None, ui.banner("info", f"Reading from {name}", "Click Draft Proposals. Add an instruction to focus "
                                "the AI on one transaction, or leave it empty to draft every entry the document "
                                "supports."), gr.Button(visible=False))

    PC_START, PC_END = month_end.month_bounds(ui.last_month())
    AUTO_ACCOUNT = "__auto__"

    def hands_accounts(cid):
        accts = services.cash_accounts(cid) if cid else []
        return gr.Dropdown(choices=[("Automatic (one bank account only)", AUTO_ACCOUNT), *accts], value=AUTO_ACCOUNT)

    @guarded("preparing the period close")
    def run_period_close(cid, start, end, files, account, assemble=True, progress=gr.Progress()):
        hide = gr.Dataframe(value=[], visible=False)
        no = gr.DownloadButton(visible=False)
        blank = (hide, hide, no, no, gr.File(value=None, visible=False), None)
        if not cid:
            return (ui.banner("warning", "Select a client first"), "", *blank)
        paths = [Path(f if isinstance(f, str) else f.name) for f in (files or [])]
        if len(paths) > MAX_FILES_PER_UPLOAD:
            return (ui.banner("warning", f"{len(paths)} files chosen; upload at most {MAX_FILES_PER_UPLOAD} at a time",
                              "Nothing was done. Choose fewer files and try again."), "", *blank[:-1], gr.skip())
        progress(0.01, desc="Starting the period close: documents first, then statements, one at a time…")
        try:
            r = services.prepare_period_close(cid, (start or "").strip(), (end or "").strip(),
                                              [(p, p.name) for p in paths] or None,
                                              None if account in (None, "", AUTO_ACCOUNT) else account,
                                              assemble=bool(assemble),
                                              progress=lambda f, d: progress(max(f, 0.01), desc=d))
        finally:
            for p in paths:  # uploads are client data: never leave copies in the temp folder
                try:
                    os.remove(p)
                except OSError:
                    pass
        if r.status == "refused":
            return (ui.banner("warning", "Period close not prepared", r.message + audit_note(cid, "agent.run")), "",
                    *blank[:-1], gr.skip())
        prep = r.preparation
        rows = [[u.name, "uploaded" if u.status == "indexed" else u.status, "", u.message] for u in prep.uploads]
        rows += [[e.partition(":")[0], "could not be read", "", e.partition(":")[2].strip()] for e in prep.upload_errors]
        rows += [[" + ".join(a.names), "assembled into one entry" if a.status == "proposed" else
                  "not assembled (drafted one by one)", ", ".join(f"#{i}" for i in a.proposal_ids),
                  _short_reason(a.message)] for a in prep.assemblies]
        rows += [[o.name, o.status_text, ", ".join([f"#{i}" for i in [*o.proposal_ids, *o.alternative_ids]]
                                                   + ([f"note #{o.note_proposal_id}"] if o.note_proposal_id else [])),
                  _short_reason(o.message)] for o in (prep.documents.outcomes if prep.documents else [])]
        rows += [[s.name, "statement " + s.status, ", ".join(f"#{i}" for i in s.proposal_ids), _short_reason(s.message)]
                 for s in prep.statements]
        rows += [[name, "statement processed again", ", ".join(f"#{i}" for i in pr.proposal_ids),
                  "entries were approved since it was last processed; " + _short_reason(pr.message)]
                 for _, name, pr in r.refreshed]
        if prep.anomaly_ids:
            rows.append(["Books (anomaly review)", "notes raised", ", ".join(f"#{i}" for i in prep.anomaly_ids), ""])
        for cl in r.checklists:
            rows.append([f"Checklist {cl.month}", f"{len(cl.by_status('attention'))} need attention",
                         "", f"{len(cl.by_status('done'))} done, {len(cl.by_status('open'))} open"])
        if r.checklist_note_ids:
            rows.append(["Checklist notes", "raised", ", ".join(f"#{i}" for i in r.checklist_note_ids), ""])
        for o in r.outside_period:
            rows.append([f"Proposal #{o['proposal_id']}", "dated outside the period", f"#{o['proposal_id']}",
                         f"{o['date']} {o['memo']}: check it belongs to this period"])
        order = linked.order_rows(r.priority)
        rows = linked.item_rows(rows, navigation.context(ws_of(cid))[1])
        rd = r.package.readiness if r.package else None
        kind = "warning" if r.status == "stopped" or r.warnings or any(s.status == "skipped" for s in prep.statements) \
            or (rd and rd.level in ("blocked", "needs_documents")) else "success"
        body = r.message + "".join(f" ⚠ {w}" for w in r.warnings) + (
            " Start with Home → Review high-priority items, or work down the order below; each item is checked again "
            "when you approve it." + audit_note(cid, "agent.run"))
        msg = ui.banner(kind, (f"{rd.label} · " if rd else "")
                        + f"{len(r.proposal_ids)} proposal(s) prepared for review", body)
        wps = [str(w.download) for w in r.workpapers]
        return (msg, ui.close_package_html(r.package, *navigation.context(ws_of(cid))) if r.package else "",
                gr.Dataframe(value=rows, visible=bool(rows)), gr.Dataframe(value=order, visible=bool(order)),
                gr.DownloadButton(value=str(r.export.download), visible=True) if r.export else no,
                gr.DownloadButton(value=str(r.export_pdf.download), visible=True) if r.export_pdf else no,
                gr.File(value=wps or None, visible=bool(wps)), None)

    def batch_doc_choices(cid):
        if not cid:
            return gr.CheckboxGroup(choices=[], value=[])
        new = set(document_batch.new_document_ids(ws_of(cid)))
        docs = [(f"{d['original_name']}" + (" (new)" if d["id"] in new else ""), d["id"])
                for d in q.list_documents(ws_of(cid)) if d["status"] == "indexed"]
        return gr.CheckboxGroup(choices=docs, value=[])

    @guarded("processing the documents")
    def run_batch_docs(cid, selected, only_new: bool, progress=gr.Progress()):
        hide = gr.Dataframe(value=[], visible=False)
        if not cid:
            return ui.banner("warning", "Select a client first"), hide, gr.skip()
        if not only_new and not selected:
            return ui.banner("warning", "Tick the documents to process first",
                             "Or click Process All New Documents."), hide, gr.skip()
        ids = None if only_new else [int(x) for x in selected]
        if only_new and not document_batch.new_document_ids(ws_of(cid)):
            return (ui.banner("info", "No new documents", "Every searchable document is already used by a proposal or "
                              "was processed before. Tick documents to process them again."), hide, gr.skip())
        progress(0.02, desc="Starting: each document is summarized, then drafted (one at a time)…")
        r = services.process_documents(cid, ids, progress=lambda f, d: progress(max(f, 0.02), desc=d))
        ev = {"strong": "Strong citations", "moderate": "Moderate evidence"}
        _, documents = navigation.context(ws_of(cid))
        rows = [[navigation.md(navigation.document(o.document_id), o.name), o.status_text, o.doc_type.replace("_", " "),
                 linked.ids_md(", ".join([f"#{i}" for i in [*o.proposal_ids, *o.alternative_ids]]
                                         + ([f"note #{o.note_proposal_id}"] if o.note_proposal_id else []))),
                 ev.get(o.evidence, ""), navigation.linkify((o.summary + " " if o.summary else "")
                                                            + _short_reason(o.message), markdown=True,
                                                            documents=documents)]
                for o in r.outcomes]
        kind = "success" if r.proposal_ids else "info"
        msg = ui.banner(kind, f"Document run {r.batch_id}: {len(r.entry_proposal_ids)} journal proposal(s) queued"
                        + (f", {len(r.note_proposal_ids)} need your judgment" if r.note_proposal_ids else ""),
                        r.message + " In the Review Queue, choose this run under Approve several proposals at once "
                        "to review just its proposals." + audit_note(cid, "agent.run"))
        return msg, gr.Dataframe(value=rows, visible=True), batch_doc_choices(cid)

    def asm_choices(cid):
        if not cid:
            return gr.CheckboxGroup(choices=[], value=[])
        return gr.CheckboxGroup(choices=[(d["original_name"], d["id"]) for d in q.list_documents(ws_of(cid))
                                         if d["status"] == "indexed"], value=[])

    @guarded("assembling the entry")
    def run_assembly(cid, selected, instruction, progress=gr.Progress()):
        if not cid:
            return ui.banner("warning", "Select a client first"), gr.skip()
        if not 2 <= len(selected or []) <= 4:
            return ui.banner("warning", "Tick 2 to 4 documents", "They should all describe the same transaction, "
                             "for example an invoice and the receipt for its payment."), gr.skip()
        progress(0.2, desc="Checking the documents share an amount, then drafting one entry…")
        r = services.assemble_entry(cid, [int(x) for x in selected], instruction or "")
        note = audit_note(cid, "agent.run")
        if r.status == "proposed":
            ev = {"strong": "Strong citations", "moderate": "Moderate evidence"}.get(r.evidence, r.evidence)
            n = len(r.entry_proposal_ids)
            ctx = (" Already in the books (used as context): " + "; ".join(r.context[:2]) + ".") if r.context else ""
            msg = ui.banner("success", f"{'One entry' if n == 1 else f'{n} entries'} assembled from {len(r.names)} "
                            f"documents ({', '.join(f'#{p}' for p in r.entry_proposal_ids)})",
                            f"{r.message} Evidence: {ev}.{ctx} Open {'it' if n == 1 else 'them'} in the Review Queue "
                            "to approve or reject." + note)
        elif r.status == "refused":
            msg = ui.banner("warning", "Not assembled", r.message + note)
        elif r.status == "error":
            msg = ui.banner("danger", "The assembly failed", r.message + note)
        else:
            msg = ui.banner("info", "Needs your judgment: no entry was proposed",
                            r.message + (f" What to check: {r.check}" if r.check else "") + note)
        return msg, gr.CheckboxGroup(value=[])

    def _short_reason(text: str) -> str:
        text = (text or "").removeprefix("No proposal made: ")
        return text if len(text) <= 220 else text[:217] + "…"

    def doc_to_drafter(cid, pick):
        pick = mine(cid, pick)
        if not cid or not pick:
            return gr.skip(), gr.skip(), gr.skip(), gr.skip(), gr.skip(), gr.skip(), gr.skip()
        doc_id, name = pick
        dd = drafter_docs(cid)
        return (gr.Tabs(selected="journal"), gr.Tabs(selected="je_ai"),
                gr.Dropdown(choices=dd.choices, value=str(doc_id)), "", None,
                ui.banner("info", f"Reading from {name}", "Click Draft Proposals. Add an instruction to focus the "
                          "AI on one transaction, or leave it empty to draft every entry the document supports."),
                gr.Button(visible=False))

    @guarded("checking the bulk upload")
    def upload_bulk(cid, file, progress=gr.Progress()):
        if not cid:
            return ui.banner("warning", "Select a client first"), gr.Dataframe(visible=False), None, gr.Button(visible=False)
        if not file:
            return (ui.banner("warning", "No file chosen", "Drop a CSV or Excel file on the area above."),
                    gr.Dataframe(visible=False), gr.skip(), gr.Button(visible=False))
        path = Path(file if isinstance(file, str) else file.name)
        progress(0.3, desc=f"Checking every entry in {path.name}…")
        try:
            result = bulk_csv.process_bulk_csv(ws_of(cid), path, path.name, services.actor)
        except bulk_csv.BulkUploadError as exc:
            text = str(exc)
            if "already uploaded" in text:
                msg = ui.banner("warning", "This file was already uploaded",
                                f"{text} The app recognises a file by its fingerprint (SHA-256), so the same file "
                                "can never queue the same entries twice. To resubmit corrected rows, save them "
                                "as a new file containing only those entries.")
            else:
                msg = ui.banner("danger", "The file could not be used", text)
            return msg, gr.Dataframe(value=[], visible=False), None, gr.Button(visible=False)
        finally:
            try:
                os.remove(path)  # the upload is client data: never leave a copy in the temp folder
            except OSError:
                pass
        nq, nr = len(result.queued), len(result.rejected)
        ids = ", ".join(f"#{o.proposal_id}" for o in result.queued)
        body = (f"Queued as proposals {ids}. " if ids else "") + (
            "Rejected entries were not queued: fix the rows listed below and upload only those entries again."
            if nr else "Every entry passed the checks.")
        msg = ui.banner("success" if not nr else ("warning" if nq else "danger"),
                        f"{nq} entr{'y' if nq == 1 else 'ies'} queued for review · {nr} rejected", body)
        rejected = [[where, o.date, o.memo, problem] for o in result.rejected for where, problem in o.problem_rows()]
        return msg, gr.Dataframe(value=rejected, visible=bool(rejected)), None, gr.Button(visible=bool(nq))

    # ================================================================ review queue
    @guarded("loading the review queue")
    def queue_view(cid, status_label, kind_label):
        """Returns: workload html, table, empty html, tab label, bulk-selection choices, bulk panel, run selector."""
        if not cid:
            return ("", gr.Dataframe(value=[], visible=False), "", gr.Tab(label="Review Queue"),
                    gr.CheckboxGroup(choices=[], value=[]), gr.Accordion(visible=False),
                    gr.Dropdown(choices=[], value=None))
        ws = ws_of(cid)
        c = q.queue_counts(ws)
        rows = q.queue_rows(ws, status_label, kind_label)
        if rows:
            empty = ""
        elif status_label == "Pending":
            step = q.next_step(q.dashboard(ws))
            empty = ui.empty_state("Nothing Is Waiting for Review",
                                   "Proposals from the journal entry form, bulk uploads and the AI agents appear here.",
                                   f"Next: {step[0]} ({step[2].removeprefix('Open ')}).")
        else:
            empty = ui.empty_state("No Proposals Match This Filter",
                                   f"Showing {status_label or 'Pending'} · {kind_label or 'All types'}: nothing in this client fits.",
                                   "Next: under Show, click All (and under Type, All types) to see every proposal.")
        label = f"Review Queue ({c['pending']})" if c["pending"] else "Review Queue"
        pending = q.queue_rows(ws, "Pending", kind_label)
        choices = [(f"#{r[0]} · {r[2]} · {r[5]} · {r[6]} · {r[7]} · {'passes validation now' if r[4] == 'Passes' else 'FAILS validation now'}",
                    r[0]) for r in pending]
        return (ui.workload_html(c["pending"], c["journal"], c["matches"], c["approved"], c["rejected"]),
                gr.Dataframe(value=rows, visible=bool(rows)), empty, gr.Tab(label=label),
                gr.CheckboxGroup(choices=choices, value=[]), gr.Accordion(visible=bool(pending)),
                gr.Dropdown(choices=[(f"{label} ({len(ids)} waiting)", key) for label, key, ids in q.pending_runs(ws)],
                            value=None))

    def open_from_table(evt: gr.SelectData):
        row = evt.row_value or []
        try:
            return int(row[0])
        except (IndexError, TypeError, ValueError):
            return gr.skip()

    @guarded("opening the proposal")
    def load_proposal(cid, pid):
        """Returns: summary, json, decision panel visibility."""
        if not cid or not pid:
            return (ui.empty_state("Select a Proposal", "Its details, evidence and checks open here.",
                                   "Next: click a row in the list above, or any #number link in the app."), None,
                    gr.Column(visible=False))
        ws = ws_of(cid)
        conn = ws.connect()
        try:
            row = dict(review_queue.get_proposal(conn, int(pid)))
        except review_queue.ReviewError as exc:
            return ui.banner("warning", "Proposal not found", str(exc)), None, gr.Column(visible=False)
        finally:
            conn.close()
        context = q.review_context(ws, row)
        context["accounts"], context["documents"] = navigation.context(ws)
        context["actions"] = actions.for_proposal(ws, row)
        context["links"] = proposal_links(ws, row)
        detail = {k: row[k] for k in ("id", "status", "source", "kind", "rationale", "decided_by", "decided_at",
                                      "decision_note")}
        detail.update(payload=json.loads(row["payload"]), citations=json.loads(row["citations"]),
                      validation=json.loads(row["validation"] or "{}"))
        live = q.live_validation(ws, row) if row["status"] == "pending" else None
        origin = q.proposal_origin(ws, int(pid))
        md = proposal_summary_md(row, entries_common.read_chart(ws), None, live, context)
        if origin:
            md = md.replace("\n", f"\n\n🤖 **Prepared by automated run:** "
                            f"{navigation.md(navigation.run(origin['batch_id']), origin['label'])} "
                            f"({origin['ts'][:16].replace('T', ' ')} UTC)\n", 1)
        return (md, detail,
                gr.Column(visible=row["status"] == "pending"))

    @guarded("recording the decision")
    def decide(cid, pid, reviewer, note, approve: bool):
        if not cid or not pid:
            return ui.banner("warning", "Open a proposal first", "Click a row in the list above.")
        conn = ws_of(cid).connect()
        try:
            d = (review_queue.approve if approve else review_queue.reject)(conn, int(pid), reviewer, note or "")
        except review_queue.ReviewError as exc:
            return ui.banner("warning", "Decision not recorded", str(exc))
        finally:
            conn.close()
        who = reviewer.strip()
        if d.status == "approved" and d.bank_match_id:
            return ui.banner("success", f"Proposal #{d.proposal_id} approved: bank match #{d.bank_match_id} recorded",
                             "The statement line and the posted entry are now linked. No journal entry was created or "
                             f"changed. Approved by {who}.")
        if d.status == "approved" and d.group_id:
            return ui.banner("success", f"Proposal #{d.proposal_id} approved: split match #{d.group_id} recorded",
                             "The statement and ledger lines are now linked; both sides total the same. No journal "
                             f"entry was created or changed. Approved by {who}.")
        if d.status == "approved" and d.note_acknowledged:
            return ui.banner("success", f"Review note #{d.proposal_id} acknowledged",
                             f"Recorded with your name ({who}). The books did not change; make any correction as a "
                             "separate proposal.")
        if d.status == "approved" and d.void_id:
            return ui.banner("success", f"Proposal #{d.proposal_id} approved: the match was undone",
                             "Its lines are open for matching again. The match stays in the history with the reason "
                             f"and your name ({who}). No journal entry was changed.")
        if d.status == "approved":
            return ui.banner("success", f"Proposal #{d.proposal_id} approved and posted as journal entry "
                             f"#{d.journal_entry_id}", f"Approved by {who}; the validator re-checked it before posting.")
        if d.status == "rejected":
            return ui.banner("info", f"Proposal #{d.proposal_id} rejected",
                             f"Recorded with your name ({who}). It will not reach the ledger.")
        return ui.banner("danger", f"Proposal #{d.proposal_id}: approval blocked by the validator. Nothing was posted.",
                         items=entries_common.describe_errors(d.validation.errors))

    def next_pending(cid, current, decision_html, auto: bool, status_label: str = "Pending"):
        """After a decision, open the next pending proposal (if the user asked for that). In the High
        priority view, the next one in the suggested order."""
        if not cid or not auto or "pla-banner success" not in (decision_html or "") and \
                "pla-banner info" not in (decision_html or ""):
            return gr.skip()
        if status_label == "High priority":
            high = [r[0] for r in q.queue_rows(ws_of(cid), "High priority", "All types")]
            if high:
                return high[0]
        ids = [r[0] for r in q.queue_rows(ws_of(cid), "Pending", "All types")]
        later = [i for i in ids if i > int(current or 0)]
        return (later or ids or [None])[0] if (later or ids) else gr.skip()

    @guarded("approving the selected proposals")
    def approve_selected(cid, selected, reviewer, note):
        if not cid:
            return ui.banner("warning", "Select a client first")
        if not selected:
            return ui.banner("warning", "Nothing selected", "Tick the proposals to approve, or use Select All Shown.")
        alts = q.alternatives_among(ws_of(cid), selected)
        selected = [i for i in selected if int(i) not in alts]
        if not selected:
            return ui.banner("warning", "Alternatives are approved one at a time",
                             "The ticked proposals are alternative entries drafted beside a review note. Open each one "
                             "and approve at most one of them; approving two would record the same item twice.")
        conn = ws_of(cid).connect()
        try:
            result = review_queue.approve_batch(conn, selected, reviewer, note or "")
        except review_queue.ReviewError as exc:
            return ui.banner("warning", "Batch not approved", str(exc))
        finally:
            conn.close()
        ok, blocked, skipped = (result.by_outcome(o) for o in ("approved", "blocked", "skipped"))
        lines = [f"#{i.proposal_id}: {i.detail}" for i in ok]
        lines += [f"#{i.proposal_id}: NOT approved, stays pending. "
                  + "; ".join(entries_common.describe_errors(list(i.errors)) or [i.detail]) for i in blocked]
        lines += [f"#{i.proposal_id}: skipped ({i.detail})" for i in skipped]
        kind = "success" if not blocked and not skipped else ("warning" if ok else "danger")
        return ui.banner(kind, f"Batch approval by {result.reviewer}: {len(ok)} approved · {len(blocked)} blocked · "
                         f"{len(skipped)} skipped",
                         "Each proposal was re-validated on its own; blocked ones stay pending."
                         + (f" {len(alts)} alternative entr{'y was' if len(alts) == 1 else 'ies were'} left out: open "
                            "each and approve at most one." if alts else "")
                         + audit_note(cid, "proposal.batch_completed"), items=lines)

    # ================================================================ posted journal (read-only)
    @guarded("loading the posted journal")
    def journal_view(cid, search, date_from, date_to, account=""):
        """Returns: summary html, empty html, table."""
        if not cid:
            return "", "", gr.Dataframe(value=[], visible=False)
        everything = q.posted_journal(ws_of(cid))
        shown = q.filter_journal(everything, search, date_from, date_to)
        if account:
            shown = [e for e in shown if any(ln["account"] == account for ln in e["lines"])]
        if not everything:
            d = q.dashboard(ws_of(cid))
            nxt = (f"Approve the {d.pending_journal} waiting in the Review Queue." if d.pending_journal else
                   "Enter your first entry on the Enter an entry tab (or Draft with AI, or Bulk upload).")
            return ("", ui.empty_state("No Posted Entries Yet",
                                       "Entries appear here only after a reviewer approves them in the Review Queue.",
                                       f"Next: {nxt}"),
                    gr.Dataframe(value=[], visible=False))
        dr, cr = sum(e["debit_cents"] for e in shown), sum(e["credit_cents"] for e in shown)
        filtered = len(shown) != len(everything)
        if account:
            lines = [ln for e in shown for ln in e["lines"] if ln["account"] == account]
            name = next((ln["name"] for ln in lines), "")
            bal = sum(ln["debit_cents"] - ln["credit_cents"] for ln in lines)
            head = ui.banner("info", f"Account {account} {name}: {ui.plural(len(shown), 'posted entry', 'posted entries')}"
                             f" · debits {ui.money(sum(ln['debit_cents'] for ln in lines))} · credits "
                             f"{ui.money(sum(ln['credit_cents'] for ln in lines))} · balance {ui.money(bal)}",
                             "The account is shown in bold in each entry. Choose All accounts above to see every "
                             "entry; click an entry to see its lines.")
            empty = "" if shown else ui.empty_state(
                f"Nothing posted to account {account} yet" + (" in these dates" if (date_from or date_to) else ""),
                "Entries appear here once a reviewer approves them in the Review Queue.",
                "Next: choose All accounts" + (" or clear the From/To dates" if (date_from or date_to) else "")
                + ", or check the Review Queue for entries waiting on this account.")
            return head, empty, gr.Dataframe(value=linked.journal_rows(shown, account), visible=bool(shown))
        summary = ui.banner("info" if dr == cr else "danger",
                            f"{ui.plural(len(shown), 'entry', 'entries')}"
                            + (f" of {len(everything)} (filtered)" if filtered else "")
                            + f" · debits {ui.money(dr)} · credits {ui.money(cr)}"
                            + (" · balanced" if dr == cr else " · OUT OF BALANCE"),
                            "Read-only. Posted entries cannot be edited or deleted; correct them with a reversing "
                            "entry, which goes through the Review Queue.")
        empty = "" if shown else ui.empty_state("No Entries Match the Filter",
                                                f"{ui.plural(len(everything), 'posted entry', 'posted entries')} in "
                                                "total; none matches the search and dates above.",
                                                "Next: clear the search box and the From/To dates.")
        return summary, empty, gr.Dataframe(value=linked.journal_rows(shown), visible=bool(shown))

    def open_entry(cid, evt: gr.SelectData):
        """Returns: entry id state, detail head, lines table, detail column."""
        try:
            entry_id = int((evt.row_value or [None])[0])
        except (TypeError, ValueError):
            return gr.skip(), gr.skip(), gr.skip(), gr.skip()
        return entry_detail(cid, entry_id)

    def account_choices(cid, current=""):
        """The account filter: every account with postings (plus the current choice)."""
        if not cid:
            return gr.Dropdown(choices=[("All accounts", "")], value="")
        conn = ws_of(cid).connect()
        try:
            used = [(f"{r['code']} {r['name']}", r["code"]) for r in chart.chart_rows(conn) if r["used"]]
        finally:
            conn.close()
        codes = {c for _, c in used}
        return gr.Dropdown(choices=[("All accounts", ""), *used], value=current if current in codes else "")

    def entry_detail(cid, entry_id):
        entry = next((e for e in q.posted_journal(ws_of(cid)) if e["entry_id"] == entry_id), None)
        if entry is None:
            return None, ui.banner("warning", "Entry not found"), [], gr.Column(visible=True)
        head = ui.banner(
            "info", f"Journal entry #{entry['entry_id']} · {entry['date']} · {entry['memo'] or '(no memo)'}",
            f"Proposed by {ui.esc(ui.actor_label(entry['proposed_by']))} on {ui.fmt_ts(entry['proposed_at'])} as "
            f"{navigation.a(navigation.proposal(entry['proposal_id']), 'proposal #' + str(entry['proposal_id']))}. "
            f"Approved and posted by {ui.esc(entry['approved_by'])} on {ui.fmt_ts(entry['approved_at'])}."
            + (f" Rationale: {navigation.linkify(entry['rationale'])}" if entry["rationale"] else ""), raw_body=True)
        return tag(cid, entry_id), head, linked.journal_line_rows(entry), gr.Column(visible=True)

    def revise_visible(cid, pid):
        if not cid or not pid:
            return gr.Row(visible=False)
        conn = ws_of(cid).connect()
        try:
            row = review_queue.get_proposal(conn, int(pid))
        except review_queue.ReviewError:
            return gr.Row(visible=False)
        finally:
            conn.close()
        return gr.Row(visible=row["kind"] == "journal_entry" and row["status"] != "approved")

    @guarded("preparing the revision")
    def revise_proposal(cid, pid):
        """Prefill the voucher from a journal-entry proposal so a corrected version can be proposed.
        The original proposal is immutable and stays as recorded."""
        n = 6 + MAX_FORM_LINES + 4 * MAX_FORM_LINES
        if not cid or not pid:
            return [gr.skip()] * n
        conn = ws_of(cid).connect()
        try:
            row = review_queue.get_proposal(conn, int(pid))
        finally:
            conn.close()
        payload = json.loads(row["payload"])
        raw_lines = [ln for ln in payload.get("lines") or [] if isinstance(ln, dict)][:MAX_FORM_LINES]
        lines = [(str(ln.get("account", "")), str(ln.get("debit", "") or ""), str(ln.get("credit", "") or ""),
                  str(ln.get("memo", "") or "")) for ln in raw_lines]
        rows = [gr.Row(visible=i < max(2, len(lines))) for i in range(MAX_FORM_LINES)]
        status = "is still pending" if row["status"] == "pending" else f"was {row['status']}"
        msg = ui.banner("info", f"Revising proposal #{row['id']} as a new entry",
                        f"Proposal #{row['id']} {status} and is kept exactly as recorded. Correct the voucher below and "
                        "add it to the queue; if it replaces the original, reject the original in the Review Queue.")
        date = payload.get("date") if isinstance(payload.get("date"), str) else None
        return [gr.Tabs(selected="journal"), gr.Tabs(selected="je_form"), msg, date,
                str(payload.get("memo") or "")[:200], max(2, len(lines)), *rows, *_form_values(lines, _labels(cid))]

    @guarded("proposing the reversal")
    def propose_reversal(cid, entry_id, rev_date, who, reason):
        entry_id = mine(cid, entry_id)
        if not cid or not entry_id:
            return ui.banner("warning", "Open a posted entry first"), gr.skip()
        conn = ws_of(cid).connect()
        try:
            pid = corrections.propose_reversal(conn, int(entry_id), rev_date or "", who, reason)
        except corrections.CorrectionError as exc:
            return ui.banner("warning", "Reversal not proposed", str(exc)), gr.skip()
        finally:
            conn.close()
        return (ui.banner("success", f"Proposal #{pid} (reversal of journal entry #{entry_id}) is in the Review Queue",
                          "Nothing has been posted. A reviewer approves it in the Review Queue; the original entry "
                          f"stays unchanged.{audit_note(cid, 'proposal.queued')}"), "")

    def tb_dates(date_from, date_to):
        return (str(date_from)[:10] if date_from else None), (str(date_to)[:10] if date_to else None)

    @guarded("building the trial balance")
    def tb_view(cid, date_from, date_to):
        if not cid:
            return "", [], gr.DownloadButton(visible=False), ""
        f, t = tb_dates(date_from, date_to)
        if f and t and f > t:
            return ui.banner("warning", "The start date is after the end date"), [], gr.DownloadButton(visible=False), ""
        tb = q.trial_balance(ws_of(cid), f, t)
        rows = linked.tb_rows(q.trial_balance_rows(ws_of(cid), tb=tb))
        if not rows:
            status = ui.empty_state("Nothing Posted for These Dates",
                                    "Approved journal entries appear here. " + tb.lock_status)
        else:
            tone = "success" if tb.balanced else "danger"
            head = (f"{tb.basis}: debits {ui.money(tb.total_debit)} = credits {ui.money(tb.total_credit)}"
                    if tb.balanced else f"{tb.basis}: NOT balanced (debits {ui.money(tb.total_debit)}, credits "
                                        f"{ui.money(tb.total_credit)})")
            status = ui.banner(tone, head, ("🔒 " if tb.lock_date else "") + tb.lock_status)
        return status, rows, gr.DownloadButton(visible=False), ""

    def tb_preset(preset, cur_from, cur_to):
        if preset == "Custom dates":
            return gr.skip(), gr.skip()
        f, t = q.period_range(preset, ui.today_iso())
        return f, t

    @guarded("exporting the trial balance")
    def export_tb(cid, date_from, date_to, progress=gr.Progress()):
        if not cid:
            return ui.banner("warning", "Choose a client first"), gr.DownloadButton(visible=False)
        f, t = tb_dates(date_from, date_to)
        tb = q.trial_balance(ws_of(cid), f, t)
        if not tb.lines:
            return ui.banner("info", "Nothing to export", "No posted entries for these dates."), \
                gr.DownloadButton(visible=False)
        progress(0.5, desc="Saving the trial balance…")
        out = tb_report.export_workbook(ws_of(cid), tb, services.actor, services.settings.upload_tmp_dir / "reports",
                                   audit.utc_now())
        return (ui.banner("success", f"Trial balance exported ({tb.basis.lower()})",
                          "Click Download Trial Balance (Excel) to save it. A copy is kept in this client's folder."
                          + audit_note(cid, "trial_balance.exported")),
                gr.DownloadButton(value=str(out.download), visible=True))

    @guarded("listing the recorded matches")
    def matches_view(cid):
        rows = linked.recorded_match_rows(ws_of(cid)) if cid else []
        none = "" if rows else ui.empty_state("No Matches Recorded Yet",
                                              "Approved bank matches appear here, with who approved them and when.",
                                              "Next: click Run Matching above, then approve the proposed matches in "
                                              "the Review Queue.")
        return gr.Dataframe(value=rows, visible=bool(rows)), none, gr.Column(visible=False), None, ""

    def pick_match(cid, evt: gr.SelectData):
        row = evt.row_value or []
        if not row or not str(row[0])[:1] in ("M", "S"):
            return gr.skip(), gr.skip(), gr.skip()
        ref = str(row[0])
        if row[-1] != "Active":
            return (None, gr.Column(visible=False),
                    ui.banner("info", f"Match {ref} cannot be undone now", f"Status: {row[-1]}."))
        card = ui.banner("info", f"Undo match {ref}?",
                         f"{row[3]} · {row[4]} · journal entries {row[5]} · recorded by {row[6]} on {row[7]}. "
                         "The request goes to the Review Queue; the match stays in the history either way.")
        return tag(cid, ("single" if ref[0] == "M" else "group", int(ref[1:]))), gr.Column(visible=True), card

    @guarded("requesting the undo")
    def request_unmatch(cid, pick, reason, who):
        pick = mine(cid, pick)
        if not cid or not pick:
            return ui.banner("warning", "Click a recorded match first"), gr.skip()
        conn = ws_of(cid).connect()
        try:
            pid = reconciliation.propose_unmatch(conn, pick[0], pick[1], who, reason)
        except reconciliation.UnmatchError as exc:
            return ui.banner("warning", "Undo not requested", str(exc)), gr.skip()
        finally:
            conn.close()
        return (ui.banner("success", f"Proposal #{pid} (undo match) is in the Review Queue",
                          "Nothing has changed yet: the match stays active until a reviewer approves the request."
                          f"{audit_note(cid, 'proposal.queued')}"), "")

    def reverse_entry(cid, entry_id):
        """Prefill the voucher with the entry's lines, sides swapped. Nothing is posted until approved."""
        n = 6 + MAX_FORM_LINES + 4 * MAX_FORM_LINES
        entry_id = mine(cid, entry_id)
        if not cid or not entry_id:
            return [gr.skip()] * n
        entry = next((e for e in q.posted_journal(ws_of(cid)) if e["entry_id"] == int(entry_id)), None)
        if entry is None or len(entry["lines"]) > MAX_FORM_LINES:
            return [gr.skip(), gr.skip(), ui.banner("warning", "This entry cannot be reversed from the form",
                                                    "It has more lines than the voucher holds; use a bulk upload."),
                    *([gr.skip()] * (n - 3))]
        labels = _labels(cid)
        lines = [(ln["account"], ui.money(ln["credit_cents"]) if ln["credit_cents"] else "",
                  ui.money(ln["debit_cents"]) if ln["debit_cents"] else "", ln["memo"]) for ln in entry["lines"]]
        rows = [gr.Row(visible=i < max(2, len(lines))) for i in range(MAX_FORM_LINES)]
        msg = ui.banner("info", f"Reversing entry for journal entry #{entry['entry_id']} prepared",
                        "Debits and credits are swapped. Pick the reversal date (it must be after any period lock), "
                        "enter your name, then click Add to Review Queue. Nothing is posted until it is approved.")
        return [gr.Tabs(selected="journal"), gr.Tabs(selected="je_form"), msg, None,
                f"Reversal of journal entry #{entry['entry_id']}: {entry['memo']}"[:200], max(2, len(lines)), *rows,
                *_form_values(lines, labels)]

    @guarded("exporting the posted journal")
    def export_journal(cid, progress=gr.Progress()):
        if not cid:
            return ui.banner("warning", "Select a client first"), gr.DownloadButton(visible=False)
        progress(0.3, desc="Preparing the posted journal export…")
        entries = q.posted_journal(ws_of(cid))
        if not entries:
            return (ui.banner("info", "Nothing to export yet", "Entries appear after a reviewer approves them."),
                    gr.DownloadButton(visible=False))
        path, seq = journal_report.export_workbook(ws_of(cid), entries, services.actor,
                                                  services.settings.upload_tmp_dir / "reports")
        lines = sum(len(e["lines"]) for e in entries)
        return (ui.banner("success", f"Posted journal exported: {ui.plural(len(entries), 'entry', 'entries')}, "
                          f"{ui.plural(lines, 'line')}",
                          f"A copy is saved in this client's folder. Recorded in the audit trail as event #{seq}."),
                gr.DownloadButton(value=str(path), visible=True, label="Download Posted Journal (Excel)"))

    # ================================================================ reconciliation
    def recon_pair(cid, doc_now=None, acct_now=None):
        """The statement and cash-account choices and the selected pair: a selection that is still valid
        is kept (a link may have just chosen it), otherwise the first of each."""
        if not cid:
            return [], [], None, None, ""
        docs = [(f"{d['original_name']}", d["id"]) for d in q.list_documents(ws_of(cid)) if d["status"] == "indexed"]
        accts = services.cash_accounts(cid)
        doc_ok = doc_now in {d[1] for d in docs}
        acct_ok = acct_now in {a[1] for a in accts}
        if not docs:
            hint = ui.empty_state("No Statements to Reconcile Yet", "Only searchable documents can be reconciled.",
                                  "Next: upload a bank statement (CSV export or PDF) on the Documents tab.")
        elif not accts:
            hint = ui.empty_state("No Cash Account to Reconcile", "Reconciliation needs an active asset account.",
                                  "Next: add one in Audit & Controls → Chart of Accounts (type asset).")
        else:
            hint = ""
        return (docs, accts, doc_now if doc_ok else (docs[0][1] if docs else None),
                acct_now if acct_ok else (accts[0][1] if accts else None), hint)

    def recon_choices(cid, doc_now=None, acct_now=None):
        """The two lists (as updates) and the hint."""
        docs, accts, doc, acct, hint = recon_pair(cid, doc_now, acct_now)
        return gr.Dropdown(choices=docs, value=doc), gr.Dropdown(choices=accts, value=acct), hint

    RECON_LOADING = ('<div class="pla-progress"><span class="pla-spinner"></span>Loading the latest '
                     "reconciliation…</div>")

    def recon_after_switch(cid):
        """A client just chosen: its first statement and cash account (nothing kept from the last client)
        and their latest reconciliation, in one step (read-only). Returns the two lists, the hint,
        recon_clear and the key of what is shown."""
        docs, accts, doc, acct, hint = recon_pair(cid)
        lists = (gr.Dropdown(choices=docs, value=doc), gr.Dropdown(choices=accts, value=acct), hint)
        key = recon_shown_key(cid, doc, acct)
        return (*lists, *(recon_last(cid, doc, acct) if key else no_run_view()), key)

    RECON_OUTPUTS = 15                     # len(recon_clear): what recon_last and run_recon fill

    def recon_shown_key(cid, document_id, account) -> str:
        """Which result is on screen: statement, account and the time of its latest run ("" when none)."""
        if not cid or not document_id or not account:
            return ""
        conn = ws_of(cid).connect()
        try:
            run = actions.latest_run_for(conn, int(document_id), account)
        finally:
            conn.close()
        return f"{document_id}:{account}:{run['_ts'] if run else ''}"

    def recon_open(cid, document_id, account, shown):
        """A client chosen, Bank Reconciliation opened, or another statement/account picked: show the
        latest run of the selected pair, read from the audit trail (nothing is run again), unless exactly
        that run is already on screen. Returns recon_clear + the key of what is now shown."""
        key = recon_shown_key(cid, document_id, account)
        if not key:                        # no statement or cash account to show: say what to do
            return (*no_run_view(), "")
        if key == shown:
            return (*[gr.skip()] * RECON_OUTPUTS, gr.skip())
        return (*recon_last(cid, document_id, account), key)

    def no_run_view():
        hide = gr.Dataframe(value=[], visible=False)
        return (ui.empty_state("No Reconciliation Run Yet", "Matches, open statement lines and outstanding items "
                               "appear here.", "Next: choose a statement and a cash account, then click Run Matching."),
                "", hide, "", hide, "", hide, "", hide, gr.DownloadButton(visible=False), [], "",
                gr.Column(visible=False), gr.Accordion(visible=False), gr.DownloadButton(visible=False))

    @guarded("processing the statement")
    def process_recon(cid, document_id, account, progress=gr.Progress()):
        return run_recon(cid, document_id, account, progress, end_to_end=True)

    def recon_card(cid, r, account) -> str:
        """The reconciliation summary card: the standard reconciliation and the one status line every view
        shows (reports.reconciliation.reconciliation_state, read now)."""
        n_m, n_e, n_o = len({p["proposal_id"] for p in r.proposals}), len(r.exceptions), len(r.outstanding)
        n_split = len({p["proposal_id"] for p in r.proposals if p.get("split")})
        counts = (f"{ui.plural(n_m, 'match', 'matches')} proposed" + (f" ({n_split} split)" if n_split else "")
                  + f" · {ui.plural(n_e, 'statement exception')} · "
                  f"{ui.plural(n_o, 'outstanding ledger item')}")
        sm = recon_report.reconciliation_summary(r)
        acct_label = _labels(cid).get(account, account)
        m = ui.money
        rows = [("Statement closing balance", m(sm["statement_closing"]), False),
                ("Add (deduct): outstanding ledger items (in the books, not on the statement)", m(sm["outstanding_total"]), False),
                ("Adjusted bank balance", m(sm["adjusted_bank"]), True),
                ("Book balance at period end", m(sm["book"]), False),
                ("Add (deduct): statement items not yet in the books (exceptions)", m(sm["exceptions_total"]), False),
                ("Adjusted book balance", m(sm["adjusted_book"]), True),
                ("Unexplained difference", m(sm["difference"]), True)]
        state = recon_report.current_state(ws_of(cid), r)      # the same three states as the PDF and Excel
        return ui.recon_summary_html(f"{r.document_name} · {r.period_start} to {r.period_end} · {acct_label}",
                                     counts, rows, state.banner, state.sentence + ".")

    @guarded("reconciling the statement")
    def run_recon(cid, document_id, account, progress=gr.Progress(), end_to_end: bool = False):
        hide = gr.Dataframe(value=[], visible=False)
        blank = ("", hide, "", hide, "", hide, "", hide, gr.DownloadButton(visible=False), [], "", gr.Column(visible=False),
                 gr.Accordion(visible=False), gr.DownloadButton(visible=False))
        if not cid or not document_id or not account:
            return (ui.banner("warning", "Choose a statement and a cash account first"), *blank)
        progress(0.15, desc="Reading the statement and comparing it with posted cash entries "
                            "(PDF statements are read by the local model and can take a minute)…")
        steps_html = ""
        if end_to_end:
            progress(0.1, desc="Processing the statement end to end: matching, diagnosing exceptions and drafting "
                               "entries for lines missing from the books (can take a few minutes)…")
            pr = services.process_statement(cid, int(document_id), account,
                                            progress=lambda f, d: progress(max(f, 0.05), desc=d))
            icon = {"done": "✅", "skipped": "⏭️", "refused": "⛔", "failed": "❌"}
            items = [f"{icon.get(st.status, '')} {st.name}: {st.detail}" for st in pr.steps]
            if pr.suggestions is not None:
                for o in pr.suggestions.outcomes:
                    if o.status in ("declined", "error"):
                        why, _ = agent_view.explain_decline(o.message, getattr(o.result, "errors", []))
                        items.append(f"Not drafted: {o.exception.get('date')} {o.exception.get('description', '')} "
                                     f"{o.exception.get('amount')}. {why}")
            kind = {"completed": "success", "refused": "warning"}.get(pr.status, "danger")
            steps_html = ui.banner(kind, "Statement processed end to end" if pr.status == "completed" else
                                   "The statement was not processed", pr.message + audit_note(cid, "agent.run"),
                                   items=items)
            if pr.recon is None or pr.status != "completed":
                return (steps_html, *blank)
            r = pr.recon
        else:
            r = services.reconcile(cid, int(document_id), account)
        trail = audit_note(cid, "agent.run")
        if r.status != "completed":
            kind = "info" if r.status == "declined" else "danger"
            return (ui.banner(kind, "Reconciliation did not run", r.message + trail), *blank)
        n_m, n_e, n_o = len({p["proposal_id"] for p in r.proposals}), len(r.exceptions), len(r.outstanding)
        n_split = len({p["proposal_id"] for p in r.proposals if p.get("split")})
        sm = recon_report.reconciliation_summary(r)
        card = recon_card(cid, r, account)
        details = [r.completeness]
        if sm["unverified"]:
            details.append(f"{sm['unverified']} statement line(s) could not be verified against the document and are "
                           "excluded from the totals.")
        if r.already:
            details.append(f"{len(r.already)} statement line(s) were matched earlier or are awaiting review.")
        if n_split:
            details.append(f"{ui.plural(n_split, 'split match', 'split matches')} proposed: one statement line equals "
                           "several ledger lines (or the reverse), and it was the only combination that adds up.")
        if r.undone:
            details.append(f"{ui.plural(r.undone, 'earlier match was', 'earlier matches were')} undone on this "
                           "statement; the lines were considered afresh.")
        if n_m:
            details.append("Approve or reject the proposed matches on the Review Queue tab.")
        dl_dir = services.settings.upload_tmp_dir / "reports"
        path = recon_report.export_workbook(ws_of(cid), r, services.actor, dl_dir).download
        pdf = recon_report.export_pdf(ws_of(cid), r, services.actor, dl_dir)
        details.append("Workpaper ready as PDF and Excel (the buttons below save them). A copy of each is kept in this "
                       f"client's folder and recorded in the audit trail.{audit_note(cid, 'reconciliation.report_saved')}")
        msg = steps_html + card + ui.banner("info", "Notes", items=details)
        _, documents = navigation.context(ws_of(cid))
        props = linked.match_rows(r.proposals)
        exc = linked.exception_rows(r.exceptions, EXC_CATEGORY, documents)
        outs = linked.outstanding_rows(r.outstanding)
        prev = linked.previous_rows(r.already)

        def table(rows, title, n, none):
            return ui.section(title, n), gr.Dataframe(value=rows, visible=bool(rows)), "" if rows else \
                f'<div class="pla-help">{ui.esc(none)}</div>'

        s1 = table(props, "Proposed matches", n_m, "No new matches were found.")
        s2 = table(exc, "Statement exceptions", n_e, "Every statement line was matched or is already being reviewed.")
        s3 = table(outs, "Outstanding ledger items", n_o, "No posted cash entries in this period are missing from the statement.")
        return (msg, s1[0], s1[1], s2[0] + s2[2], s2[1], s3[0] + s3[2], s3[1], s1[2],
                gr.Dataframe(value=prev, visible=bool(prev)),
                gr.DownloadButton(value=str(path), visible=True, label="Download Workpaper (Excel)"),
                [{**e, "document_id": e.get("document_id") or int(document_id)} for e in r.exceptions], account,
                gr.Column(visible=False), gr.Accordion(visible=bool(prev)),
                gr.DownloadButton(value=str(pdf.download), visible=True, label="Download Workpaper (PDF)"))

    # ================================================================ delivering files (installed app: Downloads)
    def deliver(cid, value, title):
        """Copy an offered file into Downloads (the installed app's window does not download by itself).
        From source in a browser, the browser downloads it and this does nothing."""
        if not delivery.saves_to_downloads():
            return gr.skip()
        if not value:
            return ui.banner("info", f"Nothing to save yet", f"Create the {title.lower()} first.")
        try:                                   # a blank template belongs to no client
            client_name = ws_of(cid).name if cid and not title.endswith("template") else ""
        except WorkspaceError:
            client_name = ""
        try:
            d = delivery.save_copy(value, client_name, title)
        except delivery.DeliveryError as exc:
            return ui.banner("danger", f"{title} not saved", str(exc))
        gr.Info(f"Saved to Downloads: {d.path.name}", duration=6)
        return ui.saved_html(title, d.path, d.token)

    def deliver_many(cid, values, title):
        """Several files (for example one workpaper per statement): each into Downloads."""
        if not delivery.saves_to_downloads():
            return gr.skip()
        items = [v if isinstance(v, str) else getattr(v, "path", None) or getattr(v, "name", None)
                 for v in (values or [])]
        out = [deliver(cid, v, f"{title} {i}" if len(items) > 1 else title) for i, v in enumerate(items, 1) if v]
        return "".join(x for x in out if isinstance(x, str))

    def deliver_workpaper(cid, evt: gr.DownloadData):
        """A workpaper picked from a list of files (gr.File download event)."""
        return deliver(cid, getattr(evt.file, "path", None), "Reconciliation workpaper")

    # ================================================================ navigation (one router for every link)
    N_NAV = 21          # outputs of `navigate` before the reconciliation outputs (see nav_outputs)

    @guarded("opening the link")
    def navigate(cid, raw, reviewer):
        """Open what a "#nav:" link points at, in THIS client (navigation.resolve), or run a one-click
        action (actions.perform: enqueue only). Returns updates for nav_outputs + recon_clear."""
        skip = [gr.skip()] * (N_NAV + 15) + [time.time(), None]     # ..., nav_ts, investigation request
        if not raw:
            return skip
        kind, args = navigation.parse(raw)
        if kind == "file" and len(args) == 2 and args[0] in ("open", "show"):
            ok, text = delivery.open_saved(args[1], reveal=args[0] == "show")
            out = list(skip)
            out[20] = ui.banner("success" if ok else "info", "Downloads", text)
            return out
        if not cid and kind == "screen" and args and args[0] in ("system", "archived"):
            out = list(skip)                     # screens that do not belong to a client
            out[0], out[20] = gr.Tabs(selected="system"), ""
            return out
        if not cid:
            out = list(skip)
            out[20] = ui.banner("warning", "Select a client first")
            return out
        out = list(skip)
        if kind == "act":
            r = actions.perform(services, cid, "act:" + ":".join(args), (reviewer or "").strip() or services.actor)
            if r.ok:
                gr.Info("Added to the Review Queue: " + ", ".join(f"#{i}" for i in r.proposal_ids))
            out[20] = ui.banner("success" if r.ok else "info", "Added to the Review Queue" if r.ok else
                                "Nothing was added", navigation.linkify(r.message) + audit_note(cid, "agent.run"),
                                raw_body=True)
            return out
        d = navigation.resolve(ws_of(cid), raw)
        if not d.ok:
            out[20] = ui.banner("warning", "That link cannot be opened", d.message)
            return out
        out[0] = gr.Tabs(selected=d.tab)
        if d.tab == "journal":
            out[1] = gr.Tabs(selected=d.subtab or "je_posted")
        if d.tab == "audit":
            out[2] = gr.Tabs(selected=d.subtab or "au_trail")
        if d.tab == "close":
            out[3] = gr.Tabs(selected=d.subtab or "cl_period")
        if d.queue_status:
            out[4], out[5] = d.queue_status, d.queue_kind or "All types"
        if d.proposal:
            out[6] = d.proposal
        if d.tab == "journal" and d.subtab == "je_posted":
            out[7] = f"#{d.entry}" if d.entry else ""
            out[8] = account_choices(cid, d.account or "")
            if d.entry:
                out[9:13] = list(entry_detail(cid, d.entry))
            else:
                out[12] = gr.Column(visible=False)
        if d.document:
            out[13] = tag(cid, (d.document, d.document_name))
            out[14] = gr.Row(visible=True)
            out[15] = document_uses(cid, d.document, d.document_name)
            out[16] = summary_card(cid, d.document)
        if d.recon_document:
            docs = [(x["original_name"], x["id"]) for x in q.list_documents(ws_of(cid)) if x["status"] == "indexed"]
            out[17] = gr.Dropdown(choices=docs, value=d.recon_document)
            out[18] = gr.Dropdown(choices=services.cash_accounts(cid), value=d.recon_account)
            out[N_NAV:N_NAV + 15] = list(recon_last(cid, d.recon_document, d.recon_account))
        if d.activity_filter is not None:
            out[19] = d.activity_filter
        if d.extra.get("investigate"):
            out[-1] = d.extra["investigate"]
        out[20] = ui.banner("info", d.message)
        return out

    def proposal_links(ws, row) -> list[tuple[str, str]]:
        """Where a proposal's subject is resolved: its reconciliation (statement findings and bank
        matches), its run's activity. Read-only."""
        out = []
        p = json.loads(row["payload"])
        docs = [d for d in (p.get("document_ids") or []) if isinstance(d, int)] if isinstance(p, dict) else []
        rule = str(p.get("rule", "")) if isinstance(p, dict) else ""
        if row["kind"] in ("bank_match", "bank_match_group") and isinstance(p, dict):
            lines = p.get("bank_lines") or [p.get("bank_line") or {}]
            doc = next((b.get("document_id") for b in lines if isinstance(b, dict) and b.get("document_id")), None)
            if doc and p.get("account"):
                out.append(("Open the reconciliation", navigation.recon(doc, p["account"])))
        elif rule.startswith("reconciliation:") and docs:
            conn = ws.connect()
            try:
                acct = next((d.get("account") for d in actions._runs_of(conn, docs[0])), None)
            finally:
                conn.close()
            if acct:
                out.append(("Open the reconciliation", navigation.recon(docs[0], acct)))
        return out

    def document_uses(cid, doc_id, name):
        """Where a document is used: the proposals that cite it (each a link). Read-only."""
        conn = ws_of(cid).connect()
        try:
            rows = conn.execute("SELECT id, status, kind FROM proposals WHERE citations LIKE ? ORDER BY id",
                                (f"%{name}%",)).fetchall()
        finally:
            conn.close()
        uses = ", ".join(navigation.a(navigation.proposal(r["id"]), f"#{r['id']}") + f" ({ui.esc(r['status'])})"
                         for r in rows[:15])
        return (f'<div class="pla-help">Selected: <b>{ui.esc(name)}</b>. '
                + (f"Cited by proposal(s) {uses}." if rows else "No proposal cites it yet.") + "</div>")

    def recon_last(cid, document_id, account):
        """The latest reconciliation of a statement against an account, read from the audit trail (no new
        run): matches it proposed, open exceptions and outstanding items. Outputs match ``recon_clear``."""
        hide = gr.Dataframe(value=[], visible=False)
        no = gr.DownloadButton(visible=False)
        ws = ws_of(cid)
        conn = ws.connect()
        try:
            run = actions.latest_run_for(conn, int(document_id), account)
            # exception rows name their statement only through the run: carry it on each row
            open_now = [{**e, "document_id": e.get("document_id") or int(document_id)}
                        for e in (month_end.open_lines(conn, run) if run else [])]
            shown = recon_report.result_from_run(conn, run) if run else None
        finally:
            conn.close()
        if not run:
            msg = ui.empty_state("This Statement Has Not Been Reconciled Against This Account Yet",
                                 "Run Matching proposes matches; Process End to End also drafts entries.",
                                 "Next: click Run Matching or Process End to End.")
            return (msg, "", hide, "", hide, "", hide, "", hide, no, [], account, gr.Column(visible=False),
                    gr.Accordion(visible=False), no)
        _, documents = navigation.context(ws)
        ids = run.get("proposal_ids") or []
        msg = recon_card(cid, shown, account) + ui.banner(
            "info", f"Latest reconciliation: {ui.fmt_ts(run['_ts'])} · statement {run.get('period_start')} "
                        f"to {run.get('period_end')}",
                        f"It proposed {len(ids)} item(s)"
                        + (": " + ", ".join(navigation.a(navigation.proposal(i), f"#{i}") for i in ids[:20]) if ids
                           else "") + f". {len(open_now)} statement line(s) are still open below; click one to draft "
                        "it in one click. Run Matching or Process End to End to refresh.", raw_body=True)
        exc = linked.exception_rows(open_now, EXC_CATEGORY, documents)
        outs = linked.outstanding_rows(run.get("outstanding") or [])
        return (msg, "", hide, ui.section("Statement Exceptions Still Open", len(exc)),
                gr.Dataframe(value=exc, visible=bool(exc)), ui.section("Outstanding Ledger Items", len(outs)),
                gr.Dataframe(value=outs, visible=bool(outs)), "", hide, no, open_now, account,
                gr.Column(visible=False), gr.Accordion(visible=False), no)

    def pick_exception(exceptions, evt: gr.SelectData):
        try:
            e = exceptions[evt.index[0]]
        except (IndexError, TypeError, KeyError):
            return gr.skip(), gr.Column(visible=False)
        return e, gr.Column(visible=True)

    def exception_actions(cid, e, account):
        """The one-click buttons for a picked statement exception: enabled only when safe now."""
        off = gr.Button(interactive=False)
        if not cid or not e or not e.get("document_id") or not account:
            return off, off, ""
        ws = ws_of(cid)
        draft = actions.target("draft_line", e["document_id"], account, e.get("line_ref", ""))
        sketch = actions.target("sketch_line", e["document_id"], account, e.get("line_ref", ""))
        ok, why = actions.available(ws, draft)
        note = "" if ok else f'<div class="pla-help">One-click drafting is not offered: {ui.esc(why)}.</div>'
        return gr.Button(interactive=ok), gr.Button(interactive=actions.available(ws, sketch)[0]), note

    @guarded("drafting the entry")
    def exception_act(cid, e, account, which, progress=gr.Progress()):
        if not cid or not e or not e.get("document_id"):
            return ui.banner("warning", "Click an exception first")
        progress(0.2, desc="Drafting with the evidence and duplicate checks…")
        r = actions.perform(services, cid, actions.target(which, e["document_id"], account, e.get("line_ref", "")))
        if r.ok:
            gr.Info(r.message.split(":")[0] if len(r.message) > 120 else r.message)
        return ui.banner("success" if r.ok else "info", "Added to the Review Queue" if r.ok else "Nothing was added",
                         navigation.linkify(r.message) + audit_note(cid, "agent.run"), raw_body=True)

    # ================================================================ account discrepancy investigation
    def investigate_choices(cid, current=None):
        """Every account of the client (an investigation may concern an account with no postings yet)."""
        if not cid:
            return gr.Dropdown(choices=[], value=None)
        conn = ws_of(cid).connect()
        try:
            choices = [(f"{r['code']} {r['name']}", r["code"]) for r in chart.chart_rows(conn)]
        finally:
            conn.close()
        return gr.Dropdown(choices=choices, value=current if current in {c for _, c in choices} else None)

    @guarded("investigating the account")
    def run_investigation(cid, account, date_from, date_to, amount, line, progress=gr.Progress()):
        """Read-only investigation of one account. Returns: focus html, card html, draft row, draft target,
        message (the conclusion is also kept as one review note, never raised twice)."""
        progress(0.3, desc="Reading the books, the reconciliation and the waiting proposals…")
        none = gr.Row(visible=False)
        if not cid:
            return "", ui.banner("warning", "Select a client first"), none, "", ""
        if not account:
            return "", ui.banner("warning", "Choose an account first",
                                 "Pick the account whose difference you want explained."), none, "", ""
        line = line if isinstance(line, dict) and line.get("account") == account else None
        try:
            inv = services.investigate(cid, account, str(date_from or "")[:10] or None,
                                       str(date_to or "")[:10] or None, amount=(amount or "").strip() or None,
                                       document_id=line["document_id"] if line else None,
                                       line_ref=line["line_ref"] if line else None)
        except investigator.InvestigationError as exc:
            return "", ui.banner("warning", "The investigation could not start", str(exc)), none, "", ""
        accounts, documents = navigation.context(ws_of(cid))
        focus = ui.banner("info", f"Explaining statement line {line['line_ref']}",
                          "Opened from a statement exception; it is marked “the item you asked about” below. Choose "
                          "another account (or click Investigate after changing it) to look at the account as a "
                          "whole.") if line else ""
        draft = inv.recommended.target if inv.recommended.drafts_entry else ""
        return focus, ui.investigation_html(inv, accounts, documents), gr.Row(visible=bool(draft)), draft, ""

    def investigation_from_link(cid, req):
        """After a link or an entry-point button opened the Investigate screen: fill it in and run."""
        n = 10
        if not cid or not req:
            return [gr.skip()] * n
        account, start, end, doc, line_ref = (list(req) + [""] * 5)[:5]
        line = ({"account": account, "document_id": int(doc), "line_ref": line_ref}
                if str(doc).isdigit() and line_ref else None)
        result = run_investigation(cid, account, start, end, "", line)
        return [investigate_choices(cid, account), start or None, end or None, "", line, *result]

    @guarded("drafting the recommended entry")
    def investigation_draft(cid, step, progress=gr.Progress()):
        if not cid or not str(step or "").startswith("act:draft_line:"):
            return ui.banner("info", "Nothing to draft", "Run an investigation first.")
        progress(0.2, desc="Drafting with the evidence and duplicate checks…")
        r = actions.perform(services, cid, step)
        if r.ok:
            gr.Info("Added to the Review Queue: " + ", ".join(f"#{i}" for i in r.proposal_ids))
        return ui.banner("success" if r.ok else "info", "Added to the Review Queue" if r.ok else "Nothing was added",
                         navigation.linkify(r.message) + audit_note(cid, "agent.run"), raw_body=True)

    def exception_card(e):
        if not e:
            return ""
        missing = e.get("category", "not_in_books") == "not_in_books"
        advice = ("If the statement is right, prepare a journal entry for it; it goes to the Review Queue like any "
                  "other proposal." if missing else
                  "A new entry would double-count this: correct the existing entry instead (Posted Journal → Reverse "
                  "this entry, then book it correctly).")
        return ui.banner("info" if missing else "warning",
                         f"{EXC_CATEGORY.get(e.get('category'), 'Exception')}: {e['date']} · {e['description']} · "
                         f"{e['amount']}", f"{e.get('explanation') or e['reason']} {advice}")

    @guarded("drafting entries for the exceptions")
    def suggest_all(cid, exceptions, account, progress=gr.Progress()):
        if not cid or not exceptions:
            return ui.banner("info", "No exceptions to work on", "Run Matching first.")
        missing = [e for e in exceptions if e.get("category") == "not_in_books"]
        if not missing:
            return ui.banner("info", "Nothing is missing from the books",
                             "Every exception points at an existing entry (see Diagnosis); correct those entries "
                             "instead of booking new ones, so nothing is counted twice.")
        progress(0.1, desc=f"Drafting entries for {len(missing)} statement line(s) with the local model…")
        out = services.suggest_exception_entries(cid, exceptions, account)
        items = []
        for o in out.outcomes:
            e = o.exception
            label = f"{e.get('date')} {e.get('description', '')} {e.get('amount')}"
            if o.status == "proposed":
                ev = agent_view.STRENGTH_TEXT.get(o.evidence, ("", o.evidence or "", ""))[1]
                items.append(f"{label}: proposal #{', #'.join(map(str, o.proposal_ids))} queued ({ev})")
            elif o.status == "skipped":
                items.append(f"{label}: {o.message}")
            elif o.status == "declined":
                why, _ = agent_view.explain_decline(o.message, getattr(o.result, "errors", []))
                items.append(f"{label}: not drafted. {why}")
            else:
                items.append(f"{label}: the drafter failed ({o.message})")
        n = len(out.proposal_ids)
        return ui.banner("success" if n else "info",
                         f"{ui.plural(n, 'journal proposal')} queued for review" if n else "No entries were queued",
                         "Each one records a statement line that is missing from the books, cites the statement, and "
                         "passed the validator, the evidence check and the duplicate guard. Nothing is posted or "
                         f"matched until a reviewer approves it.{audit_note(cid, 'agent.run')}", items=items)

    def exception_to_form(cid, e, account):
        """Prefill the voucher from a statement exception; the user picks the other account."""
        if not cid or not e:
            return [gr.skip()] * (6 + MAX_FORM_LINES + 4 * MAX_FORM_LINES)
        amount = str(e.get("amount", "")).replace(",", "")
        out = amount.startswith("-")
        amt = amount.lstrip("-")
        cash = _labels(cid).get(account, account)
        desc = e.get("description", "")
        lines = ([("", amt, "", desc), (cash, "", amt, "")] if out else [(cash, amt, "", ""), ("", "", amt, desc)])
        msg = ui.banner("info", "Prefilled from the bank statement",
                        f"{e['date']} · {desc} · {e['amount']}. Choose the {'expense or other account to debit' if out else 'account to credit'} "
                        "on the empty line, enter your name, then click Add to Review Queue.")
        rows = [gr.Row(visible=i < 2) for i in range(MAX_FORM_LINES)]
        return [gr.Tabs(selected="journal"), gr.Tabs(selected="je_form"), msg, e.get("date"), desc, 2, *rows,
                *_form_values(lines, {})]

    def exception_to_ai(e, account):
        if not e:
            return [gr.skip()] * 7
        line = {"date": e.get("date"), "description": e.get("description", ""), "amount": e.get("amount"),
                "chunk_id": e.get("chunk_id"), "account": account, "document": e.get("document", "")}
        ctx = ui.banner("info", f"Statement line: {e.get('date')} · {e.get('description', '')} · {e.get('amount')}",
                        f"From {e.get('document', 'the statement')}. The AI must record this line on account {account} "
                        "with the same amount and direction and cite the statement; it chooses the other account "
                        "from the chart, this client's past entries and other documents. Add an instruction if you "
                        "know what it was (e.g. 'customer refund').")
        return (gr.Tabs(selected="journal"), gr.Tabs(selected="je_ai"), "", line, ctx, gr.Button(visible=True), "")

    # ================================================================ audit & controls
    @guarded("verifying the audit trail")
    def verify(cid):
        if not cid:
            return ui.banner("warning", "Select a client first")
        conn = ws_of(cid).connect()
        try:
            chk = audit.verify_chain(conn)
            cps = checkpoints.check(conn, services.workspaces.checkpoints(cid))
        finally:
            conn.close()
        if not chk.ok:
            return ui.banner("danger", f"Audit trail BROKEN at event #{chk.first_bad_seq}",
                             f"{chk.reason}. The database was changed outside the app. Stop and investigate; restore "
                             "from a backup if needed.")
        if not cps.ok:
            return ui.banner("danger", "Audit trail REWRITTEN: it no longer matches its independent checkpoints",
                             "Every hash links up, but the history differs from what was recorded earlier in the "
                             "client list database. Someone rewrote this client's database outside the app. Stop and "
                             "investigate; restore from a backup.", items=cps.problems[:5])
        anchored = (f" It also matches all {ui.plural(cps.checked, 'independent checkpoint')} recorded in the client "
                    "list database (at exports and lock changes), so the whole history has not been rewritten."
                    if cps.checked else " No independent checkpoints yet: one is recorded at every export and period "
                    "lock change, or with Record checkpoint now.")
        return ui.banner("success", f"Audit trail verified: {chk.events} events, every hash checked",
                         "No event has been edited, removed or reordered since it was written." + anchored +
                         f" Checked {ui.fmt_ts(audit.utc_now(), seconds=True)}.")

    @guarded("recording a checkpoint")
    def record_checkpoint(cid):
        if not cid:
            return ui.banner("warning", "Select a client first")
        cp = services.workspaces.anchor(ws_of(cid), services.actor, "recorded from Audit & Controls")
        return ui.banner("success", f"Checkpoint recorded: {checkpoints.label(cp)}",
                         "Kept in the client list database, separate from this client's own database. Verification "
                         "will flag any later rewrite of the history up to this point. Note it in your working "
                         "papers for extra assurance.")


    def coa_view(cid):
        if not cid:
            return []
        conn = ws_of(cid).connect()
        try:
            return linked.coa_rows([[r["code"], r["name"], r["type"], "yes" if r["active"] else "no",
                                     "yes" if r["used"] else ""] for r in chart.chart_rows(conn)])
        finally:
            conn.close()

    @guarded("importing the chart of accounts")
    def import_coa(cid, file, who, progress=gr.Progress()):
        hidden = gr.Dataframe(value=[], visible=False)
        if not cid:
            return ui.banner("warning", "Select a client first"), hidden, gr.skip(), gr.skip()
        if not file:
            return ui.banner("warning", "No file chosen", "Drop a CSV or Excel file on the area above."), hidden, \
                gr.skip(), gr.skip()
        path = Path(file if isinstance(file, str) else file.name)
        progress(0.3, desc=f"Checking every account in {path.name}…")
        try:
            rows, digest = chart_file.read_chart_file(path)
            conn = ws_of(cid).connect()
            try:
                result = chart.import_chart(conn, rows, who, path.name, digest)
            finally:
                conn.close()
        except chart.ChartImportError as exc:
            return ui.banner("danger", "Chart of accounts not imported", str(exc)), hidden, gr.skip(), gr.skip()
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        rej = [[r, c, why] for r, c, why in result.rejected]
        kind = "success" if not rej else "warning"
        msg = ui.banner(kind, f"Chart of accounts: {len(result.added)} added · {len(result.updated)} updated · "
                        f"{len(result.unchanged)} unchanged · {len(rej)} not applied",
                        ("Rows not applied are listed below. " if rej else "")
                        + f"Imported by {who.strip()}.{audit_note(cid, 'accounts.imported')}")
        return msg, gr.Dataframe(value=rej, visible=bool(rej)), coa_view(cid), None

    def lock_panel(cid):
        if not cid:
            return ""
        lock = lock_of(cid)
        if lock:
            return ui.banner("info", f"Books are locked through {lock}",
                             "No journal entry dated on or before this date can be queued, approved or posted.")
        return ui.banner("info", "No period lock is set", "Every date is open for new entries.")

    @guarded("changing the period lock")
    def change_lock(cid, new_date, who, reason, clear: bool):
        if not cid:
            return ui.banner("warning", "Select a client first"), gr.skip(), gr.skip(), gr.skip()
        if not clear and not new_date:
            return ui.banner("warning", "Pick the last date to lock"), gr.skip(), gr.skip(), gr.skip()
        conn = ws_of(cid).connect()
        try:
            new = period.set_period_lock(conn, None if clear else new_date, who, reason)
        except period.PeriodLockError as exc:
            return ui.banner("warning", "Lock not changed", str(exc)), gr.skip(), gr.skip(), gr.skip()
        finally:
            conn.close()
        services.workspaces.anchor(ws_of(cid), who, f"period lock {'cleared' if not new else 'set to ' + new}")
        msg = (ui.banner("success", f"Books locked through {new}", "Recorded in the audit trail with your name.")
               if new else ui.banner("success", "Period lock cleared", "Recorded in the audit trail with your reason."))
        return msg, lock_panel(cid), header(cid), ""

    def backup_listing(cid):
        if not cid:
            return ""
        items = backup.list_backups(services.workspaces, cid)
        if not items:
            return ui.empty_state("No Backup of This Client Yet", "A backup is one file with the whole client: "
                                  "database, documents and history.",
                                  "Next: click Export Client Backup, then copy the file to a USB drive or the "
                                  "firm's file server.")
        rows = [f"{b['name']} ({b['bytes'] / 1024 / 1024:.1f} MB)" for b in items[:10]]
        return ui.banner("info", f"{ui.plural(len(items), 'backup')} in {backup.backups_dir(services.workspaces, cid)}",
                         "Newest first. Only the copies you keep elsewhere protect against losing this computer.",
                         items=rows)

    @guarded("exporting the backup")
    def export_backup(cid, progress=gr.Progress()):
        if not cid:
            return ui.banner("warning", "Choose a client first"), gr.DownloadButton(visible=False), ""
        progress(0.2, desc="Copying the database, documents and search index…")
        try:
            r = backup.export_client_backup(services.workspaces, ws_of(cid), services.actor)
        except OSError as exc:
            return (ui.banner("danger", "The backup could not be written",
                              f"{exc}. Check free disk space and that the data folder is writable ({install.check_hint()}). "
                              "Nothing was changed."), gr.DownloadButton(visible=False), backup_listing(cid))
        dl = services.settings.upload_tmp_dir / "backups"
        dl.mkdir(parents=True, exist_ok=True)
        copy = dl / r.path.name
        import shutil as _sh
        _sh.copy2(r.path, copy)
        return (ui.banner("success", f"Backup saved: {r.path.name}",
                          f"{r.files} files, {r.bytes / 1024 / 1024:.1f} MB, kept in {r.path.parent}. Click Download "
                          "the Backup to save a copy, then keep it off this computer (a USB drive or the firm's file "
                          "server)." + audit_note(cid, "client.backup_exported")), gr.DownloadButton(value=str(copy), visible=True), backup_listing(cid))

    @guarded("checking the installation")
    def install_check(progress=gr.Progress()):
        from private_ledger import doctor
        progress(0.3, desc="Checking the installation (read-only)…")
        checks = doctor.run_checks(include_port=False)
        kind = {"OK": "success", "WARN": "warning", "FAIL": "danger"}
        fails = sum(c.status == "FAIL" for c in checks)
        warns = sum(c.status == "WARN" for c in checks)
        head = (ui.banner("danger", f"{ui.plural(fails, 'problem')} to fix", "Each one says how to fix it.") if fails
                else ui.banner("warning", f"Ready, with {ui.plural(warns, 'warning')}", "The app works; the warned "
                               "parts may be limited.") if warns else
                ui.banner("success", "Everything is ready", f"{len(checks)} checks passed."))
        rows = "".join(ui.banner(kind[c.status], f"{c.name}: {c.status}", c.detail + (f" Fix: {c.fix}" if c.fix else ""))
                       for c in checks if c.status != "OK")
        ok = ", ".join(c.name for c in checks if c.status == "OK")
        return head + rows + f'<div class="pla-help">Passed: {ui.esc(ok)}.</div>'

    def system_html():
        st = services.system_status()
        guard_on, blocked = services.guard_status()
        reg = services.workspaces.registry_audit_ok()
        items = [
            ("success" if st.ollama_ok else "danger", "Local AI (Ollama)",
             f"Reachable at {s.ollama_url}, version {st.ollama_version}." if st.ollama_ok else
             f"Not reachable at {s.ollama_url}. Start Ollama from the Start menu, then click Check Again."),
            ("success" if st.chat_model_ok else "warning", f"Language model (answers and drafting): {s.chat_model}",
             "Installed." if st.chat_model_ok else f"Missing. In Command Prompt run: ollama pull {s.chat_model}"),
            ("success" if st.embed_model_ok else "warning", f"Search model (document search): {s.embed_model}",
             "Installed." if st.embed_model_ok else f"Missing. In Command Prompt run: ollama pull {s.embed_model}"),
            ("success" if guard_on and not blocked else "warning", "Offline network guard",
             ("On: this app can only connect to this computer." if guard_on else "Off.")
             + (f" Blocked {len(blocked)} outbound attempt(s): {', '.join(blocked[-3:])}" if blocked else "")),
            ("success", "Telemetry", "Off: Gradio analytics, Chroma telemetry and the Hugging Face hub are disabled."),
            ("info", "Where your data lives", f"{s.data_dir} (this computer only). The app is served at "
             f"http://{s.host}:{s.port}" + (", password protected." if s.ui_password else ".")),
            ("success" if reg.ok else "danger", "Client list audit trail",
             f"Verified, {reg.events} events." if reg.ok else f"BROKEN at event #{reg.first_bad_seq}."),
            ui.log_status(s.data_dir / "logs"),
        ]
        return "".join(ui.banner(k, t, b) for k, t, b in items)

    LINKS_TIP = ui.tip("Links and one-click actions",
                 "Anything underlined with ↗ is a link: a proposal, journal entry, account, document, statement or "
                 "automated run. One click opens it exactly (the right screen, filter and item). A small button with "
                 "<b>+</b> is a <b>one-click action</b>: it only adds a proposal to the Review Queue (for example "
                 "<i>Draft Entry for This Line</i>), checked like any other, and says which proposal it added; "
                 "nothing is approved, posted or matched. Actions appear only where the app has already found a "
                 "safe, specific next step, and are checked again when clicked.")

    # ================================================================ layout
    with gr.Blocks(title="Private Ledger AI", analytics_enabled=False, delete_cache=(1800, 3600),
                   fill_width=True) as demo:
        header_box = H(header(None), elem_id="pla-header-block")
        with gr.Row(elem_classes="pla-bar", equal_height=True):
            client = gr.Dropdown(choices=client_choices(), value=None, label="Client workspace", scale=5)
            new_client_btn = gr.Button("+ New Client", scale=0, min_width=150, size="md")
            archive_open_btn = gr.Button("Archive Client…", scale=0, min_width=170, size="md", visible=False,
                                         elem_id="pla-archive-open")
            theme_btn = gr.Button("Light / Dark", scale=0, min_width=130, size="md", elem_id="pla-theme-btn")
        with gr.Row(visible=False, elem_classes="pla-actionrow") as new_client_row:
            new_name = gr.Textbox(label="New client name", placeholder="e.g. Acme Plumbing LLC", scale=4)
            create_btn = gr.Button("Create Workspace", variant="primary", scale=1)
            cancel_new_btn = gr.Button("Cancel", scale=0)
            new_practice_btn = gr.Button("Or Open the Practice Client (Sample Data)", scale=0, min_width=320)
        # "What's new": once after an update (release.whats_new), dismissed with "Got it".
        with gr.Row(visible=False, elem_classes="pla-newrow", equal_height=False) as new_row:
            new_html = H()
            new_ok = gr.Button("Got It", scale=0, min_width=110, size="sm")
        client_msg = H()
        # Archive confirmation (opened from the header button or from System). Archiving moves the client's
        # whole folder to the archive and hides it from the list; nothing is deleted (private_ledger/archive.py).
        with gr.Column(visible=False, elem_classes="pla-dialog", elem_id="pla-archive-dialog") as archive_dlg:
            archive_head = H()
            archive_confirm = gr.Textbox(label="Type the client name exactly to confirm (case-sensitive)",
                                         placeholder="the client name, exactly as shown above", max_lines=1)
            with gr.Row(elem_classes="pla-actionrow"):
                archive_go = gr.Button("Archive Client", variant="stop", interactive=False, scale=0, min_width=200)
                archive_cancel = gr.Button("Cancel", scale=0, min_width=120)
            archive_err = H()
        archive_target = gr.State(None)     # the client the open dialog is about
        archive_msg = H()                   # archive / restore results (a client switch does not clear it)
        # Navigation: every "#nav:" link in the page writes its target here (theme.HEAD_JS); one router
        # opens it (navigation.resolve) or runs a one-click action that only queues proposals (actions).
        nav_bus = gr.Textbox(visible="hidden", elem_id="pla-nav-bus", show_label=False, container=False)
        nav_sink = gr.State(None)
        nav_ts = gr.State(0.0)              # when the last navigation message was written
        nav_msg = H()
        with gr.Tabs(selected="home", elem_id="pla-main") as tabs:
            # ---------------------------------------------------------------- Home
            with gr.Tab("Home", id="home") as home_tab:
                home_title = H()
                with gr.Column(visible=True) as welcome_col:
                    with gr.Row(equal_height=True, elem_classes="pla-startrow"):
                        with gr.Column(elem_classes="pla-startcol"):
                            H('<div class="pla-start-card"><div class="n">Start Here</div><div class="t">Create a '
                              'Client Workspace</div><div class="d">One per client: its own database, documents '
                              "folder and search index, on this computer. Nothing is sent anywhere.</div></div>")
                            first_name = gr.Textbox(label="Client name", placeholder="e.g. Acme Plumbing LLC")
                            first_create = gr.Button("Create Client Workspace", variant="primary")
                        with gr.Column(elem_classes="pla-startcol"):
                            H('<div class="pla-start-card"><div class="n">Try It First</div><div class="t">Open the '
                              'Practice Client</div><div class="d">Sample entries and a sample bank statement. '
                              "Approve the entries, reconcile the statement, download the workpaper: about ten "
                              "minutes, guided step by step. It is a separate client; real data is never touched."
                              "</div></div>")
                            practice_btn = gr.Button("Open a Practice Client (Sample Data)", variant="secondary")
                        with gr.Column(elem_classes="pla-startcol"):
                            H('<div class="pla-start-card will"><div class="n">Before You Start</div><div class="t">'
                              'What It Will and Will Not Do</div><ul><li>Prepares entries, matches, '
                              "reconciliations and workpapers from your documents.</li><li>Never posts, matches or "
                              "locks anything: a named reviewer approves every change.</li><li>Runs entirely on "
                              "this computer; nothing is uploaded.</li></ul></div>")
                            read_btn = gr.Button("Read the One-Page Summary", variant="secondary")
                    first_msg = H()
                with gr.Column(visible=False) as dash_col:
                    with gr.Row(elem_classes="pla-nextrow", equal_height=True):
                        next_html = H()
                        next_btn = gr.Button("Next Step", variant="primary", visible=False, scale=0, min_width=280)
                    next_target = gr.State("home")
                    home_kpis = H()
                    home_flow = H()
                    with gr.Accordion("Prepare the Period: Steps 1 to 4 for a Whole Period, in One Run",
                                      open=False, elem_id="pla-prepare") as hands_acc:
                        H('<div class="pla-help">Choose the period, drop its documents and bank statements (or use '
                          "what is already uploaded), and click <b>Prepare the Period</b>. You get the fullest package "
                          "that can be prepared safely: entries (one entry for related documents such as an invoice "
                          "and its receipt), bank matches, review notes for anything unusual or needing your judgment "
                          "with alternative entries where the client's history suggests them, a checklist for each "
                          "month, the reconciliation workpaper, the cash position, a <b>close readiness</b> status and "
                          "a prioritized review list. <b>Nothing is approved, posted, matched or locked</b>: every item "
                          "waits in the Review Queue for you. After approving, click it again: statements are processed "
                          "again so the new entries get their matches.</div>"
                          + ui.tip("What it automates and what it refuses",
                                   "The same run as Close &amp; Review → Prepare Period Close. In order: checks the "
                                   "period (refuses a period that is already locked); uploads the files; assembles "
                                   "related documents (same amount, amounts that add up, an invoice with its partial "
                                   "payment); processes every other new document; processes every new statement end "
                                   "to end, and statements again when entries were approved since; reviews the "
                                   "period's books for anomalies; builds the checklists; saves the workpapers and the "
                                   "close package (Excel and PDF). It never approves, posts, matches, locks the period or "
                                   "changes posted data; never guesses the cash account when there are several; "
                                   "drafts nothing from a statement it could not read in full. Up to 25 documents and "
                                   "5 statements per run, one at a time; <b>Stop</b> ends it after the current step."))
                        with gr.Row(equal_height=True):
                            hands_from = gr.Textbox(label="From (YYYY-MM-DD)", value=PC_START, scale=1)
                            hands_to = gr.Textbox(label="To (YYYY-MM-DD)", value=PC_END, scale=1)
                            hands_acct = gr.Dropdown(label="Cash account for bank statements", choices=[], value=None,
                                                     scale=2, info="Leave on Automatic only if this client has one "
                                                     "bank account.")
                        hands_files = gr.File(label="The period's documents and bank statements (optional)",
                                              file_count="multiple", type="filepath")
                        hands_assemble = gr.Checkbox(value=True, label="Assemble related documents into one entry "
                                                     "first (same amount, amounts that add up, partial payments)")
                        with gr.Row(elem_classes="pla-actionrow"):
                            hands_btn = gr.Button("Prepare the Period", variant="primary", scale=0, min_width=240)
                            hands_stop = gr.Button("Stop After the Current Step", variant="stop", scale=0,
                                                   min_width=240)
                            hands_dl = gr.DownloadButton("Download Close Package (Excel)", visible=False, scale=0)
                            hands_pdf = gr.DownloadButton("Download Close Package (PDF)", visible=False, scale=0)
                        hands_saved = H()
                        hands_msg = H()
                        hands_card = H()
                        hands_table = gr.Dataframe(headers=["Item", "Result", "Proposals", "Notes"], value=[],
                                                   datatype=linked.ITEMS_TYPES,
                                                   interactive=False, wrap=True, visible=False, show_label=False,
                                                   column_widths=["24%", "16%", "14%", "46%"])
                        hands_order = gr.Dataframe(datatype=linked.ORDER_TYPES, headers=["#", "Proposal", "Group", "Type", "What", "Amount",
                                                            "Why here"], value=[], interactive=False, wrap=True,
                                                   visible=False, label="Suggested review order",
                                                   column_widths=["5%", "8%", "14%", "10%", "24%", "9%", "30%"])
                        hands_wp = gr.File(label="Reconciliation workpapers (PDF)", file_count="multiple",
                                           interactive=False, visible=False)
                        hands_wp_saved = H()
                    activity = H()
                    H(LINKS_TIP)

            # ---------------------------------------------------------------- Documents
            with gr.Tab("Documents", id="docs") as docs_tab:
                docs_gate = H(NO_CLIENT)
                with gr.Column(visible=False) as docs_body:
                    flow_docs = H(elem_classes="pla-flowbox")
                    H(ui.page_title("Documents", "Statements, invoices and exports for this client. Originals "
                                          "are kept read-only and fingerprinted; text is indexed on this computer."))
                    files = gr.File(label="Drop files here, or click to choose (" + ", ".join(sorted(SUPPORTED)) + ")",
                                    file_count="multiple", file_types=sorted(SUPPORTED), height=150)
                    upload_btn = gr.Button("Upload and Index", variant="primary")
                    upload_msg = H()
                    docs_title = H(ui.section("Documents", 0))
                    docs_empty = H()
                    docs_table = gr.Dataframe(headers=q.DOC_HEADERS, value=[], interactive=False, wrap=True,
                                              show_label=False, visible=False)
                    with gr.Row(visible=False, elem_classes="pla-actionrow") as doc_actions:
                        doc_pick_msg = H()
                        doc_sum_btn = gr.Button("Summarize and Classify", scale=0, min_width=220)
                        doc_draft_btn = gr.Button("Draft Entries from This Document", variant="secondary", scale=0,
                                                  min_width=300)
                    doc_card = H()
                    doc_pick = gr.State(None)
                    with gr.Accordion("Process Documents Automatically", open=False) as batch_docs_acc:
                        H('<div class="pla-help">For each document: a cited summary and its type, then the journal '
                          "entries it clearly supports, each checked before it is queued (accounting rules, every "
                          "amount in the document, not already in the books). Everything lands in the Review Queue "
                          "for you to approve; nothing is posted.</div>"
                          + ui.tip("What it does and will not do",
                                   "Bank and card statements are recognised and left to Bank Reconciliation → Process "
                                   "End to End, which knows which lines are already in the books. <b>All new "
                                   "documents</b> means searchable documents that no proposal uses yet and no earlier "
                                   "run processed. Up to 25 documents per run, one at a time; <b>Stop After the Current "
                                   "Document</b> ends the run cleanly and keeps what was already queued. It needs the "
                                   "local AI; without it each document is reported as failed and nothing is queued."))
                        batch_doc_select = gr.CheckboxGroup(choices=[], value=[], label="Documents to process")
                        with gr.Row(elem_classes="pla-actionrow"):
                            batch_doc_btn = gr.Button("Process Selected Documents", variant="primary", scale=0,
                                                      min_width=260)
                            batch_new_btn = gr.Button("Process All New Documents", scale=0, min_width=240)
                            batch_stop_btn = gr.Button("Stop After the Current Document", variant="stop", scale=0,
                                                       min_width=260)
                        batch_doc_msg = H()
                        batch_doc_table = gr.Dataframe(datatype=["markdown", "str", "str", "markdown", "str", "markdown"],
                                                       headers=["Document", "Result", "Type", "Proposals",
                                                                "Evidence", "Notes"], value=[], interactive=False,
                                                       wrap=True, visible=False, show_label=False,
                                                       column_widths=["20%", "15%", "12%", "10%", "11%", "32%"])
                    with gr.Accordion("Assemble One Entry from Several Documents", open=False):
                        H('<div class="pla-help">For one transaction told by several documents, for example an '
                          "invoice and the receipt for its payment, or a bill and the bank statement showing it "
                          "paid. Drafting each document on its own would record it two or three times; this "
                          "records it <b>once</b> and cites every document. The entry waits in the Review Queue."
                          "</div>" + ui.tip("What it checks and when it declines",
                                            "Before the AI is asked, the code works out how the documents relate: "
                                            "<b>the same amount</b> on every document (an invoice and its receipt); "
                                            "<b>amounts that add up</b> (two receipts = one card charge); or a "
                                            "<b>partial payment</b> (an invoice, a smaller payment citing the same "
                                            "invoice number, optionally a note showing the balance: the invoice "
                                            "and the payment become two entries, the balance stays open). It also "
                                            "reads what the books already hold, so an invoice already recorded is "
                                            "not recorded again. After drafting: every document cited, the right "
                                            "totals, the accounting rules, the evidence check and the duplicate "
                                            "check. Otherwise nothing is queued except a <b>review note</b> with "
                                            "the figures, the likely explanations and what to check. "
                                            "2 to 4 documents."))
                        asm_select = gr.CheckboxGroup(choices=[], value=[], label="Documents that describe one "
                                                      "transaction (2 to 4)")
                        asm_instr = gr.Textbox(label="Optional instruction", placeholder="e.g. Record invoice 2041 "
                                               "and its payment as one cash sale", lines=1)
                        with gr.Row(elem_classes="pla-actionrow"):
                            asm_btn = gr.Button("Assemble Entry from Selected Documents", variant="primary", scale=0,
                                                min_width=320)
                        asm_msg = H()
                    with gr.Accordion("Maintenance", open=False):
                        H('<div class="pla-help">Use these only if documents show "Waiting for AI" or you '
                                "changed the search model (PLA_EMBED_MODEL).</div>")
                        with gr.Row():
                            retry_btn = gr.Button("Index Documents Waiting for the AI", size="sm")
                            rebuild_btn = gr.Button("Rebuild the Search Index", size="sm")
                        maint_msg = H()

            # ---------------------------------------------------------------- Ask
            with gr.Tab("Ask", id="ask") as ask_tab:
                ask_gate = H(NO_CLIENT)
                with gr.Column(visible=False) as ask_body:
                    H(ui.page_title("Ask", "Questions are answered only from this client's documents, with "
                                          "sources cited as [S1], [S2]… Verify figures against the source."))
                    ask_info = H()
                    chat = gr.Chatbot(show_label=False, height=420, buttons=["copy"], feedback_options=None,
                                      placeholder="Ask about this client's documents, e.g. "
                                                  "“What was the ending balance on the March statement?”")
                    with gr.Row(elem_classes="pla-actionrow"):
                        question = gr.Textbox(placeholder="Type a question and press Enter", show_label=False,
                                              scale=6, lines=1)
                        ask_btn = gr.Button("Ask", variant="primary", scale=1)
                        clear_chat_btn = gr.Button("New Conversation", scale=0, size="sm")
                    ask_msg = H()
                    sources = H()

            # ---------------------------------------------------------------- Journal Entries
            with gr.Tab("Journal Entries", id="journal") as journal_tab:
                je_gate = H(NO_CLIENT)
                with gr.Column(visible=False) as je_body:
                    flow_journal = H(elem_classes="pla-flowbox")
                    H(ui.page_title("Journal Entries", "Every entry becomes a proposal in the Review Queue. "
                                          "Nothing is posted until a named reviewer approves it."))
                    je_lock = H()
                    with gr.Tabs(selected="je_form") as je_tabs:
                        with gr.Tab("Enter an Entry", id="je_form"):
                            with gr.Row(elem_classes="pla-actionrow"):
                                quick_text = gr.Textbox(
                                    label="Quick entry (optional): type the entry in plain words, then fill the voucher",
                                    placeholder="e.g. Dr 6100 25.00, Cr 1000 25.00, memo: Bank fee, date: 4/28/2026",
                                    scale=5)
                                quick_btn = gr.Button("Fill Voucher", scale=1)
                            quick_msg = H()
                            with gr.Row():
                                form_date = gr.DateTime(label="Date", include_time=False, type="string", scale=1)
                                form_memo = gr.Textbox(label="Memo", placeholder="e.g. Monthly bank service fee",
                                                       scale=3)
                                form_by = gr.Textbox(label="Proposed by", placeholder="your name or initials", scale=1)
                            H('<div class="pla-voucher-head" style="display:grid;grid-template-columns:'
                                    '3fr 1fr 1fr 2fr;gap:16px;padding:0 12px"><span>Account</span><span>Debit</span>'
                                    "<span>Credit</span><span>Line memo (optional)</span></div>")
                            line_rows, line_inputs = [], []
                            for i in range(MAX_FORM_LINES):
                                with gr.Row(visible=i < 2, elem_classes="pla-lines") as row:
                                    acct = gr.Dropdown(show_label=False, choices=[], value=None,
                                                       allow_custom_value=True, filterable=True, scale=3,
                                                       label=f"Line {i + 1} account")
                                    dr = gr.Textbox(show_label=False, placeholder="0.00", scale=1,
                                                    label=f"Line {i + 1} debit")
                                    cr = gr.Textbox(show_label=False, placeholder="0.00", scale=1,
                                                    label=f"Line {i + 1} credit")
                                    lm = gr.Textbox(show_label=False, scale=2, label=f"Line {i + 1} memo")
                                line_rows.append(row)
                                line_inputs += [acct, dr, cr, lm]
                            line_count = gr.State(2)
                            with gr.Row():
                                add_line_btn = gr.Button("+ Add Line", size="sm", scale=0)
                                remove_line_btn = gr.Button("− Remove Last Line", size="sm", scale=0)
                            balance = H(form.balance_html([]))
                            form_issues = H()
                            with gr.Row():
                                form_submit = gr.Button("Add to Review Queue", variant="primary", scale=3)
                                form_clear = gr.Button("Clear", scale=1)
                            form_msg = H()
                            with gr.Row():
                                form_goto = gr.Button("Open Review Queue →", visible=False, scale=0, min_width=240)
                            with gr.Accordion("Advanced: Propose as JSON (For Technical Users)", open=False):
                                H('<div class="pla-help">Not needed for normal work. JSON proposals go through '
                                        "the same queue and validator.</div>")
                                manual_json = gr.Code(value=MANUAL_EXAMPLE, language="json", label="Proposed entry")
                                manual_by = gr.Textbox(label="Proposed by", placeholder="your name or initials")
                                manual_btn = gr.Button("Add JSON Proposal to the Queue", size="sm")
                                manual_msg = H()
                        with gr.Tab("Draft with AI", id="je_ai"):
                            H('<div class="pla-help">The local AI reads this client\'s documents and books and '
                              "drafts balanced entries (as many lines as each transaction needs) with a rationale and "
                              "citations. Before anything is queued, code checks every draft: the accounting rules, "
                              "that every amount appears in the cited document, and that the entry is not already in "
                              "the books. Weak or duplicate drafts are declined, never queued. It cannot approve or "
                              "post.</div>")
                            agent_ctx = H()
                            with gr.Row(equal_height=True):
                                agent_doc = gr.Dropdown(label="Read from", choices=[("Search all of this client's "
                                                        "documents", "")], value="", scale=2)
                                agent_clear_ctx = gr.Button("Clear Statement Line", visible=False, scale=0,
                                                            min_width=200)
                            agent_task = gr.Textbox(label="What should be recorded? (optional when you read from one "
                                                          "document or a statement line)", lines=2,
                                                    placeholder="e.g. Record the March bank service fee from the statement")
                            agent_btn = gr.Button("Draft Proposals", variant="primary")
                            agent_line = gr.State(None)
                            agent_msg = H()
                            with gr.Row():
                                agent_goto = gr.Button("Open Review Queue →", visible=False, scale=0, min_width=240)
                        with gr.Tab("Bulk Upload", id="je_bulk"):
                            H('<div class="pla-help"><b>Accepted: CSV (.csv) and Excel (.xlsx, first sheet).'
                                    "</b> One row per journal line with columns <code>entry, date, memo, account, "
                                    "debit, credit, line_memo</code> (<code>entry</code> and <code>line_memo</code> "
                                    "are optional). Valid entries are queued for review; invalid ones are listed with "
                                    "their row and reason and are not queued.</div>")
                            bulk_file = gr.File(label="Drop a CSV or Excel file here, or click to choose",
                                                file_types=[".csv", ".xlsx"], file_count="single", height=140)
                            with gr.Row():
                                bulk_btn = gr.Button("Check and Add to Review Queue", variant="primary", scale=3)
                                bulk_tpl_csv = gr.DownloadButton("CSV Template", value=str(bulk_csv.TEMPLATE_PATH),
                                                                 size="sm", scale=1)
                                bulk_tpl_xlsx = gr.DownloadButton("Excel Template",
                                                                  value=str(bulk_csv.XLSX_TEMPLATE_PATH), size="sm",
                                                                  scale=1)
                            bulk_saved = H()
                            bulk_msg = H()
                            bulk_table = gr.Dataframe(headers=BULK_HEADERS, value=[], interactive=False, wrap=True,
                                                      label="Problems to fix (these entries were not queued)",
                                                      visible=False)
                            with gr.Row():
                                bulk_goto = gr.Button("Open Review Queue →", visible=False, scale=0, min_width=240)

                        with gr.Tab("Posted Journal", id="je_posted") as posted_tab:
                            H('<div class="pla-help">Every journal entry posted after approval, oldest first. '
                              "<b>Read-only</b>: posted entries cannot be edited or deleted. To correct one, open it "
                              "and prepare a reversing entry; it goes through the Review Queue like any other "
                              "proposal. Choose an <b>Account</b> to see only its postings (the account is shown in "
                              "bold); clicking an account anywhere in the app opens this view for it.</div>"
                              + ui.tip("How to reverse an entry",
                                       "Click the entry in the list, then under <b>Reverse This Entry</b> pick the "
                                       "reversal date (after any period lock), enter your name and the reason, and click "
                                       "<b>Propose Reversal</b>. The reversal is a new entry with every debit and credit "
                                       "swapped, linked to the original; it posts only when a reviewer approves it. It "
                                       "never edits or deletes the original, and an entry can be reversed only once. For "
                                       "a partial correction, use <b>Copy into the voucher instead</b> and edit the "
                                       "amounts before submitting."))
                            with gr.Row(elem_classes="pla-actionrow"):
                                pj_search = gr.Textbox(label="Search memo, account or entry # (e.g. #12)", scale=3)
                                pj_account = gr.Dropdown(label="Account", choices=[("All accounts", "")], value="",
                                                         scale=2)
                                pj_from = gr.DateTime(label="From", include_time=False, type="string", scale=1)
                                pj_to = gr.DateTime(label="To", include_time=False, type="string", scale=1)
                            with gr.Row(visible=False, elem_classes="pla-actionrow") as pj_inv_row:
                                pj_inv_btn = gr.Button("Investigate This Account", scale=0, min_width=260)
                            pj_summary = H()
                            pj_empty = H()
                            pj_table = gr.Dataframe(headers=q.JOURNAL_HEADERS, value=[], interactive=False, wrap=True,
                                                    datatype=linked.JOURNAL_TYPES,
                                                    column_widths=q.JOURNAL_WIDTHS, visible=False,
                                                    elem_classes="pla-grid pla-grid-journal",
                                                    label="Click an entry to see its lines")
                            with gr.Column(visible=False) as pj_detail:
                                pj_head = H()
                                pj_lines = gr.Dataframe(headers=q.JOURNAL_LINE_HEADERS, value=[], interactive=False,
                                                        datatype=linked.JOURNAL_LINE_TYPES,
                                                        show_label=False)
                                with gr.Column(elem_classes="pla-decision") as pj_reverse_panel:
                                    H('<div class="pla-section" style="margin-top:4px">Reverse This Entry</div>'
                                      '<div class="pla-help">Creates the exact opposite entry as a proposal in the '
                                      "Review Queue. Nothing is posted until a named reviewer approves it, and the "
                                      "original entry is never changed.</div>")
                                    with gr.Row(elem_classes="pla-actionrow"):
                                        rev_date = gr.DateTime(label="Reversal date", include_time=False, type="string",
                                                               scale=1)
                                        rev_by = gr.Textbox(label="Proposed by", placeholder="your name or initials",
                                                            scale=1)
                                        rev_reason = gr.Textbox(label="Reason (required)", scale=2)
                                        rev_btn = gr.Button("Propose Reversal", variant="primary", scale=1)
                                    rev_msg = H()
                                with gr.Row():
                                    pj_reverse_btn = gr.Button("Copy into the Voucher Instead (For a Partial Correction)",
                                                               scale=0, min_width=380, size="sm")
                            pj_entry = gr.State(None)
                            with gr.Row():
                                pj_export_btn = gr.Button("Export the Full Posted Journal (Excel)", scale=0,
                                                          min_width=320)
                                pj_download = gr.DownloadButton(visible=False, scale=0, min_width=320)
                            pj_msg = H()
                            pj_saved = H()

            # ---------------------------------------------------------------- Review Queue
            with gr.Tab("Review Queue", id="review") as review_tab:
                rq_gate = H(NO_CLIENT)
                with gr.Column(visible=False) as rq_body:
                    flow_review = H(elem_classes="pla-flowbox")
                    H(ui.page_title("Review Queue", "The only way anything reaches the ledger. Each decision "
                                          "is recorded with the reviewer's name; approvals are re-validated."))
                    rq_lock = H()
                    workload = H()
                    with gr.Row(elem_classes="pla-actionrow"):
                        reviewer = gr.Textbox(label="Reviewer: your name or initials (required for every decision)",
                                              scale=2)
                        auto_next = gr.Checkbox(value=True, label="After each decision, open the next pending proposal",
                                                scale=2)
                    with gr.Row():
                        status_filter = gr.Radio(list(q.STATUS_FILTERS), value="Pending", label="Show", scale=2,
                                                 info="High priority: what to review first, in the suggested order")
                        kind_filter = gr.Radio(list(q.KIND_FILTERS), value="All types", label="Type", scale=2)
                    queue_empty = H()
                    queue_table = gr.Dataframe(headers=q.QUEUE_HEADERS, value=[], interactive=False, wrap=True,
                                               column_widths=q.QUEUE_WIDTHS, visible=False,
                                               elem_classes="pla-grid pla-grid-queue",
                                               label="Click a row to open it. Validation is re-checked now.")
                    with gr.Accordion("Approve Several Proposals at Once", open=False, visible=False) as batch_acc:
                        H('<div class="pla-help">Each ticked proposal is still re-validated on its own before it is '
                          "approved under your name; any that fail stay pending and are listed with the reason. "
                          "<b>Alternative entries</b> (drafted beside a review note) are never included: open each "
                          "and approve at most one.</div>"
                          + ui.tip("When to use it, and what it will not do",
                                   "Use it for proposals you have already read, such as a reviewed bulk upload or matches "
                                   "you checked on the reconciliation screen. It never skips a check, never approves "
                                   "anything that fails, and never rejects (rejections are one at a time, with a reason). "
                                   "It is a convenience, not a lighter review: open a proposal first if you have not read "
                                   "it. The whole batch is recorded in the audit trail."))
                        batch_run = gr.Dropdown(label="Select everything from one automated run (optional)",
                                                choices=[], value=None, interactive=True)
                        batch_select = gr.CheckboxGroup(choices=[], value=[], label="Pending proposals")
                        with gr.Row():
                            batch_all_btn = gr.Button("Select All Shown", size="sm", scale=0, min_width=160)
                            batch_none_btn = gr.Button("Clear Selection", size="sm", scale=0, min_width=160)
                        with gr.Row(elem_classes="pla-actionrow"):
                            batch_note = gr.Textbox(label="Note for every approval (optional)", scale=3)
                            batch_approve_btn = gr.Button("Approve Selected", variant="primary", scale=1)
                    batch_msg = H()   # outside the panel: stays visible when the panel closes after approving
                    with gr.Row():
                        pid = gr.Number(value=None, precision=0, minimum=1, label="Open proposal #",
                                        elem_classes="pla-compact", scale=0, min_width=180)
                        H('<div class="pla-help" style="padding-top:28px">Click a row above, or type a proposal '
                          "number.</div>")
                    summary = gr.Markdown(elem_classes="pla-summary")
                    with gr.Column(visible=False, elem_classes="pla-decision") as decision_col:
                        note = gr.Textbox(label="Note (optional). Press Enter to approve")
                        with gr.Row():
                            approve_btn = gr.Button("Approve", variant="primary", scale=3)
                            reject_btn = gr.Button("Reject", variant="stop", scale=1)
                    decision_msg = H()
                    with gr.Row(visible=False) as revise_row:
                        revise_btn = gr.Button("Revise as a New Entry", scale=0, min_width=240)
                    with gr.Accordion("Raw Proposal Data (JSON, for Auditors)", open=False):
                        detail_json = gr.JSON(show_label=False)

            # ---------------------------------------------------------------- Bank Reconciliation
            with gr.Tab("Bank Reconciliation", id="recon") as recon_tab:
                rc_gate = H(NO_CLIENT)
                with gr.Column(visible=False) as rc_body:
                    flow_recon = H(elem_classes="pla-flowbox")
                    H(ui.page_title(
                        "Bank Reconciliation",
                        "Compares a bank statement with posted cash entries (exact amount and direction, within "
                        f"{reconciliation.MATCH_WINDOW_DAYS} days). Matches become proposals in the Review Queue; "
                        "approving one links the two and never changes the ledger."))
                    rc_hint = H()
                    H('<div class="pla-help"><b>Run Matching</b> reads the statement and proposes matches with posted '
                      "cash entries, including split matches when exactly one combination adds up. <b>Process End to "
                      "End</b> does that too, then explains every unmatched line from the books and, only if the whole "
                      "statement was read and proven complete, drafts one entry for each line that is missing from "
                      "the books. <b>Neither one</b> approves, posts or records anything: everything goes to the Review "
                      "Queue. Lines that point at an existing entry (wrong side, wrong date, other account, possible "
                      "duplicate) are never drafted, so nothing is counted twice. After approving drafted entries, run "
                      "it again to match them.</div>")
                    with gr.Row(elem_classes="pla-actionrow"):
                        recon_doc = gr.Dropdown(label="Bank statement", choices=[], scale=3)
                        recon_acct = gr.Dropdown(label="Cash account", choices=[], scale=2)
                        recon_btn = gr.Button("Run Matching", variant="primary", scale=0, min_width=170)
                        recon_all_btn = gr.Button("Process End to End", variant="secondary", scale=0, min_width=200)
                    # filled as soon as a client is chosen: its latest run, or what to do when there is none
                    recon_msg = H(RECON_LOADING)
                    with gr.Row():
                        recon_dl = gr.DownloadButton("Download Workpaper (Excel)", visible=False, scale=0,
                                                     min_width=300)
                        recon_pdf = gr.DownloadButton("Download Workpaper (PDF)", visible=False, scale=0,
                                                      min_width=300)
                    recon_saved = H()
                    m_title = H()
                    m_table = gr.Dataframe(headers=MATCH_HEADERS, value=[], interactive=False, visible=False,
                                           datatype=linked.MATCH_TYPES,
                                           show_label=False)
                    m_none = H()
                    e_title = H()
                    e_table = gr.Dataframe(headers=EXC_HEADERS, value=[], interactive=False, wrap=True, visible=False,
                                           datatype=linked.EXC_TYPES,
                                           label="Click an exception to see what can be done about it",
                                           column_widths=["11%", "17%", "9%", "15%", "34%", "14%"])
                    with gr.Row(visible=False, elem_classes="pla-actionrow pla-suggestrow") as suggest_row:
                        suggest_btn = gr.Button("Draft Entries for All Missing Lines", variant="secondary", scale=0,
                                                min_width=300)
                        H('<div class="pla-help">One journal entry for each statement line that is missing from the '
                          "books, each checked against the statement and the books. Lines that point at an existing "
                          "entry are never drafted. Everything goes to the Review Queue.</div>")
                    suggest_msg = H()
                    with gr.Column(visible=False) as exc_panel:
                        exc_card = H()
                        with gr.Row(elem_classes="pla-actionrow"):
                            exc_draft_btn = gr.Button("Draft Entry for This Line", variant="primary", scale=0,
                                                      min_width=240)
                            exc_sketch_btn = gr.Button("Draft Alternative from History", scale=0, min_width=260)
                            exc_explain_btn = gr.Button("Explain This Difference", scale=0, min_width=240)
                        exc_act_msg = H()
                        with gr.Row():
                            exc_form_btn = gr.Button("Prepare a Journal Entry from This Line by Hand", scale=0,
                                                     min_width=340)
                            exc_ai_btn = gr.Button("Ask the AI Drafter with an Instruction", scale=0, min_width=300)
                    o_title = H()
                    o_table = gr.Dataframe(headers=OUT_HEADERS, value=[], interactive=False, visible=False,
                                           datatype=linked.OUT_TYPES,
                                           show_label=False)
                    with gr.Accordion("Statement Lines Matched Earlier or Awaiting Review", open=False,
                                      visible=False) as p_acc:
                        p_table = gr.Dataframe(headers=PREV_HEADERS, value=[], interactive=False, visible=False,
                                               datatype=linked.PREV_TYPES,
                                               show_label=False)
                    exc_state = gr.State([])
                    acct_state = gr.State("")
                    picked_exc = gr.State(None)
                    with gr.Accordion("Recorded Matches: Review or Undo", open=False) as rm_acc:
                        H('<div class="pla-help">Every match approved so far, newest first. To undo one, click it, '
                          "give the reason and your name: this sends an <b>Undo match</b> request to the Review Queue. "
                          "Nothing changes until a reviewer approves it, and an undone match stays in the history."
                          "</div>")
                        rm_table = gr.Dataframe(headers=q.MATCH_HEADERS, value=[], interactive=False, wrap=True,
                                                datatype=linked.RECORDED_MATCH_TYPES,
                                                show_label=False, column_widths=q.MATCH_WIDTHS)
                        rm_none = H()
                        with gr.Column(visible=False) as rm_panel:
                            rm_card = H()
                            with gr.Row():
                                rm_reason = gr.Textbox(label="Why should this match be undone?", scale=3,
                                                       placeholder="e.g. matched to the wrong deposit")
                                rm_by = gr.Textbox(label="Your name or initials", scale=1)
                                rm_btn = gr.Button("Request Undo (Goes to the Review Queue)", variant="secondary",
                                                   scale=1, min_width=260)
                        rm_msg = H()
                        rm_pick = gr.State(None)

            # ---------------------------------------------------------------- Close & Review
            with gr.Tab("Close & Review", id="close") as close_tab:
                cl_gate = H(NO_CLIENT)
                with gr.Column(visible=False) as cl_body:
                    flow_close = H(elem_classes="pla-flowbox")
                    H(ui.page_title("Close & Review", "The period close, the month-end checklist and an automatic review of the books. "
                                    "These agents only list items or raise review notes in the Review Queue; nothing "
                                    "in the books changes until a named reviewer acts."))
                    with gr.Tabs(selected="cl_period") as cl_tabs:
                        with gr.Tab("Prepare Period Close", id="cl_period"):
                            H('<div class="pla-help"><b>The whole close in one run.</b> Choose the period, drop the '
                              "period's documents and bank statements (or use what is already uploaded), and get "
                              "everything prepared for your review: entries assembled from related documents and "
                              "drafted from the others, statement matches (including split matches), review notes "
                              "for anything unusual or needing your judgment, a checklist for each month, the "
                              "reconciliation workpaper, the cash position and a prioritized review list. "
                              "<b>Nothing is approved, posted, matched or locked</b>: you approve each item in the "
                              "Review Queue.</div>" + ui.tip("What it automates and what it refuses",
                              "In order: checks the period (it refuses a period that is already locked); uploads "
                              "the files; assembles documents with the same total into one entry (if ticked); "
                              "processes the other new documents; processes each new statement end to end; reviews "
                              "the period's books for anomalies; builds the checklist for each month and raises a "
                              "note for each item needing attention; saves the reconciliation workpaper (PDF) for "
                              "each statement; then the close package, as one audited Excel workbook and a PDF. It lists "
                              "prepared entries dated outside the period so you can check them. It never approves, "
                              "posts, matches, locks the period or changes posted data, never guesses the cash "
                              "account when there are several, and drafts nothing from a statement it could not "
                              "read in full. Up to 25 documents and 5 statements per run; <b>Stop</b> ends it after "
                              "the current step."))
                            with gr.Row(equal_height=True):
                                pc_from = gr.Textbox(label="From (YYYY-MM-DD)", value=PC_START, scale=1)
                                pc_to = gr.Textbox(label="To (YYYY-MM-DD)", value=PC_END, scale=1)
                                pc_acct = gr.Dropdown(label="Cash account for bank statements", choices=[], value=None,
                                                      scale=2)
                            pc_files = gr.File(label="The period's documents and bank statements (optional)",
                                               file_count="multiple", type="filepath")
                            pc_assemble = gr.Checkbox(value=True, label="Assemble related documents (same total) into "
                                                      "one entry first")
                            with gr.Row(elem_classes="pla-actionrow"):
                                pc_btn = gr.Button("Prepare Period Close", variant="primary", scale=0, min_width=260)
                                pc_stop = gr.Button("Stop After the Current Step", variant="stop", scale=0,
                                                    min_width=240)
                                pc_csv = gr.DownloadButton("Download Close Package (Excel)", visible=False, scale=0)
                                pc_pdf = gr.DownloadButton("Download Close Package (PDF)", visible=False, scale=0)
                            pc_saved = H()
                            pc_msg = H()
                            pc_card = H()
                            pc_table = gr.Dataframe(headers=["Item", "Result", "Proposals", "Notes"], value=[],
                                                   datatype=linked.ITEMS_TYPES,
                                                    interactive=False, wrap=True, visible=False, show_label=False,
                                                    column_widths=["24%", "16%", "14%", "46%"])
                            pc_order = gr.Dataframe(datatype=linked.ORDER_TYPES, headers=["#", "Proposal", "Group", "Type", "What", "Amount",
                                                             "Why here"], value=[], interactive=False, wrap=True,
                                                    visible=False, label="Suggested review order",
                                                    column_widths=["5%", "8%", "14%", "10%", "24%", "9%", "30%"])
                            pc_wp = gr.File(label="Reconciliation workpapers (PDF)", file_count="multiple",
                                            interactive=False, visible=False)
                            pc_wp_saved = H()
                        with gr.Tab("Month-End Checklist", id="cl_checklist"):
                            with gr.Row(equal_height=True):
                                me_month = gr.Textbox(label="Month (YYYY-MM)", value=ui.last_month(), scale=1)
                                me_btn = gr.Button("Build Checklist", variant="primary", scale=1)
                                me_export = gr.Button("Export to Excel", scale=1)
                                me_notes_btn = gr.Button("Raise Review Notes for Items Needing Attention", scale=2)
                            me_summary = H()
                            me_table = gr.Dataframe(headers=["Status", "Item", "Detail", "Where to fix it", "One click"],
                                                    datatype=linked.CHECKLIST_TYPES, value=[],
                                                    interactive=False, wrap=True, show_label=False, visible=False,
                                                    column_widths=["11%", "20%", "33%", "20%", "16%"])
                            me_msg = H()
                            me_dl = gr.DownloadButton("Download Checklist (Excel)", visible=False)
                            me_saved = H()
                            me_state = gr.State(None)
                            H(ui.section("Prepare the Whole Month-End Pack") +
                              '<div class="pla-help">One run for the month above: the anomaly review (findings '
                              "become review notes), the checklist, a review note for each item that needs attention, "
                              "the statement lines still unmatched, a <b>suggested order</b> for everything waiting "
                              "in the Review Queue, the <b>cash position</b> from posted entries and the <b>next "
                              "actions</b>, as one audited Excel workbook and a PDF close package. It only prepares: nothing is "
                              "approved, posted or locked.</div>")
                            with gr.Row(elem_classes="pla-actionrow"):
                                pack_btn = gr.Button("Prepare Month-End Pack", variant="primary", scale=0,
                                                     min_width=260)
                                pack_dl = gr.DownloadButton("Download Month-End Pack (Excel)", visible=False, scale=0,
                                                            min_width=300)
                                pack_pdf = gr.DownloadButton("Download Close Package (PDF)", visible=False, scale=0,
                                                             min_width=300)
                            pack_saved = H()
                            pack_msg = H()
                            pack_card = H()
                            pack_order = gr.Dataframe(headers=["#", "Proposal", "Group", "Type", "What", "Amount",
                                                               "Why here", "From run"],
                                                      datatype=[*linked.ORDER_TYPES, "markdown"], value=[],
                                                      interactive=False, wrap=True, visible=False,
                                                      label="Suggested review order",
                                                      column_widths=["5%", "8%", "13%", "9%", "22%", "8%", "23%",
                                                                     "12%"])
                            pack_unmatched = gr.Dataframe(headers=["Account", "Date", "Description", "Amount",
                                                                   "Diagnosis", "Explanation"], value=[],
                                                          datatype=["markdown", "str", "str", "str", "str", "markdown"],
                                                          interactive=False, wrap=True, visible=False,
                                                          label="Statement lines still unmatched")
                        with gr.Tab("Anomaly Review", id="cl_anomaly"):
                            H('<div class="pla-help">Checks posted entries and documents with fixed rules: duplicate '
                              "entries, postings into a period that had been closed, negative cash at a month end, "
                              "uncategorized/suspense postings, large manual entries without a document, round "
                              "amounts, revenue debited or expenses credited, future dates, and documents nothing "
                              "cites. Each finding becomes a <b>review note</b> in the Review Queue (acknowledge or "
                              "dismiss it); an exact duplicate also gets a proposed reversal. Findings already raised "
                              "are not repeated. No AI model is used, so the same books give the same findings.</div>")
                            with gr.Row(equal_height=True):
                                an_from = gr.DateTime(label="From (optional)", include_time=False, type="string")
                                an_to = gr.DateTime(label="To (optional)", include_time=False, type="string")
                                an_btn = gr.Button("Review the Books", variant="primary")
                            an_msg = H()
                            an_table = gr.Dataframe(headers=["Severity", "Finding", "Entries", "Review Queue",
                                                             "Suggested action"], value=[], interactive=False,
                                                    datatype=linked.ANOMALY_TYPES,
                                                    wrap=True, show_label=False, visible=False,
                                                    column_widths=["9%", "34%", "10%", "17%", "30%"])

                        with gr.Tab("Investigate a Difference", id="cl_investigate"):
                            H('<div class="pla-help">Point at an account (and, if you know it, a date range or the '
                              "exact amount) and get a plain-English explanation: what the books show, what the bank "
                              "statement shows, the exact difference, the likely causes ranked by confidence with the "
                              "entries and statement lines involved, and <b>one recommended next step</b>. It reads "
                              "the books only; it never estimates a figure. Its conclusion is kept as a <b>review "
                              "note</b> in the Review Queue (once: running it again on the same facts does not add "
                              "another). You can also start it from the Posted journal (one account), a statement "
                              "exception (Bank Reconciliation) or the month-end checklist.</div>")
                            with gr.Row(elem_classes="pla-actionrow"):
                                inv_account = gr.Dropdown(label="Account", choices=[], value=None, scale=2)
                                inv_from = gr.DateTime(label="From (optional)", include_time=False, type="string",
                                                       scale=1)
                                inv_to = gr.DateTime(label="To (optional)", include_time=False, type="string",
                                                     scale=1)
                                inv_amount = gr.Textbox(label="Amount to explain (optional)",
                                                        placeholder="e.g. -25.00", scale=1)
                                inv_btn = gr.Button("Investigate", variant="primary", scale=1)
                            inv_focus = H()
                            inv_card = H(ui.empty_state("No Investigation Yet",
                                                        "Choose an account and click Investigate.",
                                                        "Tip: the dates default to the latest reconciled statement "
                                                        "of the account, or its latest month of activity."))
                            with gr.Row(visible=False, elem_classes="pla-actionrow") as inv_draft_row:
                                inv_draft_btn = gr.Button("Draft the Recommended Entry", variant="primary", scale=0,
                                                          min_width=300)
                            inv_msg = H()
                            inv_line = gr.State(None)
                            inv_step = gr.State("")
                            inv_req = gr.State(None)

            # ---------------------------------------------------------------- Audit & Controls
            with gr.Tab("Audit & Controls", id="audit") as audit_tab:
                au_gate = H(NO_CLIENT)
                with gr.Column(visible=False) as au_body:
                    H(ui.page_title("Audit & Controls", "The tamper-evident record of everything that happened "
                                          "in this workspace, the period lock, and the posted ledger."))
                    with gr.Tabs(selected="au_trail") as au_tabs:
                        with gr.Tab("Audit Trail", id="au_trail"):
                            H('<div class="pla-help">Every event in this client is chained to the one before it '
                              "by a hash: an edited, removed or reordered event breaks the chain. <b>Checkpoints</b> "
                              "(copied into the separate client list at every export, backup and lock change) also "
                              "catch a rewrite of the whole history. If this ever says BROKEN or REWRITTEN, stop "
                              "working in this client and restore it from a backup (Backup tab).</div>")
                            with gr.Row():
                                verify_btn = gr.Button("Verify Audit Trail Integrity", variant="primary", scale=3)
                                checkpoint_btn = gr.Button("Record Checkpoint Now", scale=1, min_width=220)
                            verify_msg = H()
                            audit_table = gr.Dataframe(headers=q.AUDIT_HEADERS, value=[], interactive=False,
                                                       datatype=linked.AUDIT_TYPES,
                                                       wrap=True, show_label=False,
                                                       column_widths=["6%", "13%", "11%", "30%", "14%", "26%"])
                        with gr.Tab("Agent Activity", id="au_activity"):
                            H('<div class="pla-help">Every AI agent run in this workspace, newest first: what it was '
                              "asked, what it read, what it proposed, or why it declined. Agents can only propose; "
                              "the Review Queue shows what was decided.</div>"
                              + ui.tip("How to read a run record",
                                       "Each row is one run: when, which agent, who started it, what it was asked, the "
                                       "outcome, the proposals it placed in the Review Queue (each still needs your "
                                       "approval), and what it read. <b>Declined</b> means a check failed, for example "
                                       "<i>Weak evidence - declined</i> or <i>Already recorded</i>: nothing was queued, "
                                       "which is the safe outcome; the last column says why. <b>Failed</b> means the run "
                                       "could not finish, usually because the local AI was not running."))
                            agent_filter = gr.Textbox(label="Filter (run id, agent, proposal # or text)", scale=1,
                                                      placeholder="e.g. a run id such as 3b45379b2f")
                            agent_table = gr.Dataframe(headers=q.AGENT_HEADERS, value=[], interactive=False, wrap=True,
                                                       datatype=linked.AGENT_TYPES,
                                                       show_label=False,
                                                       column_widths=["11%", "12%", "9%", "24%", "10%", "10%", "24%"])
                        with gr.Tab("Backup", id="au_backup"):
                            H('<div class="pla-help"><b>Export Client Backup</b> saves this client in one ZIP file. '
                              "<b>Then copy that file off this computer</b> (USB drive or the firm's file server): a "
                              "backup on the same disk does not survive a lost or broken computer.</div>"
                              + ui.tip("Where it is saved and what it contains",
                                       "Saved in the data folder under <code>backups\\&lt;client id&gt;</code> (the exact "
                                       "path is shown after each export), outside the client's own folder. It contains a "
                                       "consistent copy of the client's database (every approved entry, proposal, match "
                                       "and the full audit trail), the original documents, the search index and the saved "
                                       "reports, with a checksum for every file. To restore: close the app and drag the "
                                       "ZIP onto <code>restore.bat</code> (see <i>Backup and recovery</i> in the "
                                       "README)."))
                            with gr.Row():
                                backup_btn = gr.Button("Export Client Backup", variant="primary", scale=0,
                                                       min_width=260)
                                backup_dl = gr.DownloadButton("Download the Backup", visible=False, scale=0,
                                                              min_width=240)
                            backup_msg = H()
                            backup_saved = H()
                            backup_list = H()
                        with gr.Tab("Period Lock", id="au_lock"):
                            lock_status = H()
                            with gr.Row():
                                lock_date = gr.DateTime(label="Lock entries dated on or before", include_time=False,
                                                        type="string")
                                lock_by = gr.Textbox(label="Your name or initials")
                                lock_reason = gr.Textbox(label="Reason (required to unlock or move the date earlier)")
                            with gr.Row():
                                lock_set_btn = gr.Button("Set Lock Date", variant="primary", scale=3)
                                lock_clear_btn = gr.Button("Clear Lock", variant="stop", scale=1)
                            lock_msg = H()
                        with gr.Tab("Chart of Accounts", id="au_chart"):
                            H('<div class="pla-help">Add accounts or update them from a CSV or Excel file with the '
                              "columns <code>code, name, type</code> and optionally <code>active</code> (start from the "
                              "CSV or Excel template). Example rows: <code>6150, Software subscriptions, expense</code> "
                              "adds a new account; <code>6200, Rent and occupancy, expense</code> renames 6200 if "
                              "nothing has been posted to it yet; <code>6900, Uncategorized expense, expense, no</code> "
                              "deactivates 6900. Types: asset, liability, equity, revenue, expense. <b>Rules:</b> once an "
                              "account has journal lines its name and type are fixed (it can still be deactivated); codes "
                              "are never renamed and accounts are never deleted. Valid rows are applied together; rows "
                              "that break a rule are listed with the reason and not applied. The import never creates "
                              "journal entries and is recorded in the audit trail.</div>")
                            coa_table = gr.Dataframe(headers=["Code", "Name", "Type", "Active", "Has postings"],
                                                     datatype=linked.COA_TYPES,
                                                     value=[], interactive=False, show_label=False, max_height=360)
                            coa_file = gr.File(label="Drop a chart of accounts (CSV or Excel), or click to choose",
                                               file_types=[".csv", ".xlsx"], file_count="single", height=120)
                            with gr.Row(elem_classes="pla-actionrow"):
                                coa_by = gr.Textbox(label="Imported by (your name or initials)", scale=2)
                                coa_btn = gr.Button("Check and Import", variant="primary", scale=1)
                                coa_tpl_csv = gr.DownloadButton("CSV Template", value=str(chart_file.TEMPLATE_PATH),
                                                                size="sm", scale=0, min_width=140)
                                coa_tpl_xlsx = gr.DownloadButton("Excel Template", value=str(
                                    chart_file.TEMPLATE_PATH.with_suffix(".xlsx")), size="sm", scale=0, min_width=140)
                            coa_saved = H()
                            coa_msg = H()
                            coa_rejected = gr.Dataframe(headers=["Row", "Code", "Why it was not applied"], value=[],
                                                        interactive=False, wrap=True, visible=False,
                                                        label="Rows not applied")
                        with gr.Tab("Trial Balance", id="au_tb"):
                            H('<div class="pla-help">Read-only, from posted entries. Leave <b>From</b> empty for '
                              "balances <b>as of</b> the end date (the usual trial balance); give both dates for the "
                              "<b>activity</b> of that period. Accounts with no balance are hidden.</div>"
                              + ui.tip("As of vs activity, and what the lock status means",
                                       "<b>As of</b> a date: each account's cumulative balance from every posted entry up "
                                       "to that date. <b>Activity</b> for a period: only the movements posted between the "
                                       "two dates, for example one month's revenue and expenses; balance-sheet accounts "
                                       "then show their net change, not their balance. <b>Final</b> in the status line "
                                       "means every date shown is inside the locked period, so no entry can change these "
                                       "figures; otherwise entries still posted to open dates can change them."))
                            with gr.Row(equal_height=True):
                                tb_period = gr.Dropdown(q.TB_PERIODS, value="As of today", label="Period", scale=2)
                                tb_from = gr.DateTime(label="From (optional)", include_time=False, type="string",
                                                      scale=2)
                                tb_to = gr.DateTime(label="To", include_time=False, type="string", scale=2,
                                                    value=ui.today_iso())
                                tb_btn = gr.Button("Show", variant="primary", scale=1, min_width=100)
                            tb_status = H()
                            tb_table = gr.Dataframe(headers=q.TB_HEADERS, value=[], interactive=False, show_label=False,
                                                    datatype=linked.TB_TYPES,
                                                    column_widths=["14%", "40%", "14%", "16%", "16%"])
                            with gr.Row():
                                tb_export_btn = gr.Button("Export to Excel (Saved and Recorded in the Audit Trail)",
                                                          scale=0, min_width=420)
                                tb_dl = gr.DownloadButton("Download Trial Balance (Excel)", visible=False, scale=0,
                                                          min_width=280)
                            tb_msg = H()
                            tb_saved = H()

            # ---------------------------------------------------------------- System
            with gr.Tab("System", id="system") as system_tab:
                H(ui.page_title("System", "About this installation, the local AI and privacy status, sample "
                                "data, and archived clients."))
                H(ui.section("About"))
                about_box = H()
                with gr.Row(elem_classes="pla-actionrow"):
                    open_data_btn = gr.Button("Open the Data Folder", scale=0, min_width=220)
                    verify_install_btn = gr.Button("Run the Installation Check", scale=0, min_width=260)
                    show_new_btn = gr.Button("What's New in This Version", scale=0, min_width=240)
                H('<div class="pla-help">The installation check is read-only: Python, components, the data folder, '
                  "free space, the local AI and its models, and every client database (integrity, audit trail, "
                  "checkpoints). " + ("The same check is in the Start menu: <b>Private Ledger AI → Check the "
                                       "installation</b>." if install.is_installed() else
                                       "The same check runs from <code>verify.bat</code>.") + "</div>")
                about_msg = H()
                verify_install_box = H()
                H(ui.section("Status"))
                sys_box = H()
                sys_btn = gr.Button("Check Again", scale=0, min_width=160, size="sm")
                H(ui.section("Sample Data") + '<div class="pla-help">The <b>practice client</b> holds sample entries '
                  "and a sample bank statement, separate from your real clients, with a guided five-step path on "
                  "Home. Open the one you have, or start a fresh one to practice again from the beginning.</div>")
                with gr.Row(elem_classes="pla-actionrow"):
                    sys_practice_btn = gr.Button("Open the Practice Client (Sample Data)", variant="primary",
                                                 scale=0, min_width=380)
                    sys_practice_new_btn = gr.Button("Start a Fresh Practice Client", scale=0, min_width=260)
                sys_practice_msg = H()
                H(ui.section("Client Workspace") + '<div class="pla-help"><b>Archive</b> takes a client out of the '
                  "client list without deleting anything: its whole folder (database, documents, search index, "
                  "reports) moves to the <code>archived</code> folder in the data folder, and the archive is "
                  "recorded in the audit trails. Restore it below at any time.</div>")
                sys_archive_btn = gr.Button("Archive the Selected Client…", scale=0, min_width=280)
                H(ui.section("Archived Clients"))
                archived_state = gr.State([])
                restore_msg = H()

                @gr.render(inputs=[archived_state])
                def archived_list(items):
                    if not items:
                        H(ui.empty_state("No Archived Clients", "Archived clients appear here, with a Restore button. "
                                         "Archiving never deletes anything.",
                                         "To archive one: select it at the top, then click Archive Client…"))
                        return
                    for it in items:
                        with gr.Row(elem_classes="pla-archived-row", equal_height=True):
                            H(archived_row_html(it), elem_classes="pla-archived-text")
                            btn = gr.Button("Restore", variant="primary", scale=0, min_width=140,
                                            interactive=bool(it["ready"]), key=f"restore-{it['client_id']}")
                            btn.click(lambda c=it["client_id"], pr=gr.Progress(): restore(c, pr), None,
                                      [client, restore_msg, archived_state, archive_msg, tabs])

                archived_refresh_btn = gr.Button("Refresh the List", scale=0, min_width=200, size="sm")
                H(ui.section("Help") + LINKS_TIP)
                with gr.Accordion("What This Tool Will and Will Not Do", open=False) as will_acc:
                    gr.Markdown(ui.what_it_does())

        # ================================================================ events
        theme_btn.click(None, js=TOGGLE_JS)
        # Window title follows the client ("Acme Plumbing LLC · Private Ledger AI").
        header_box.change(None, None, None, js="() => { setTimeout(() => { const n = document.querySelector("
                          "'.pla-header-client .name:not(.none)'); document.title = n ? n.textContent.trim() + "
                          "' · Private Ledger AI' : 'Private Ledger AI'; }, 50); }")
        # The status pills (local AI, offline guard, lock) refresh every minute, so starting Ollama while the
        # app is open clears "Local AI not running" without a reload. One local check; nothing else runs.
        status_timer = gr.Timer(60)
        status_timer.tick(header_quiet, [client], [header_box], queue=False, show_progress="hidden")
        new_ok.click(dismiss_whats_new, None, [new_row], queue=False)
        show_new_btn.click(show_whats_new, None, [new_row, new_html], queue=False,
                           js="() => { window.scrollTo({top: 0, behavior: 'smooth'}); }")
        open_data_btn.click(open_data_folder, None, [about_msg])
        system_tab.select(about, None, [about_box])
        read_btn.click(lambda: (gr.Tabs(selected="system"), gr.Accordion(open=True)), None, [tabs, will_acc])
        practice_btn.click(open_practice, None, [client, first_msg])
        sys_practice_btn.click(lambda pr=gr.Progress(): open_practice(False, pr), None, [client, sys_practice_msg]).then(
            lambda: gr.Tabs(selected="home"), None, [tabs])
        sys_practice_new_btn.click(lambda pr=gr.Progress(): open_practice(True, pr), None,
                                   [client, sys_practice_msg]).then(lambda: gr.Tabs(selected="home"), None, [tabs])
        new_practice_btn.click(lambda pr=gr.Progress(): open_practice(False, pr), None, [client, client_msg]).then(
            lambda: (gr.Row(visible=False), gr.Tabs(selected="home")), None, [new_client_row, tabs])
        new_client_btn.click(lambda: gr.Row(visible=True), None, [new_client_row])
        archive_outputs = [archive_dlg, archive_head, archive_confirm, archive_go, archive_target, archive_err]
        FOCUS_CONFIRM = ("() => { setTimeout(() => { const box = document.querySelector('#pla-archive-dialog input, "
                         "#pla-archive-dialog textarea'); if (box) box.focus(); }, 150); }")
        archive_open_btn.click(open_archive, [client], archive_outputs).then(None, js=FOCUS_CONFIRM)
        sys_archive_btn.click(open_archive, [client], archive_outputs, js="(c) => { window.scrollTo({top: 0, "
                              "behavior: 'smooth'}); return c; }").then(None, js=FOCUS_CONFIRM).then(
            lambda c: "" if c else ui.banner("warning", "Select a client first",
                                             "Choose the client to archive in the Client workspace list."),
            [client], [restore_msg])
        # Queued, latest keystroke last: an earlier keystroke's answer can never re-disable the button.
        archive_confirm.input(confirm_typed, [archive_target, archive_confirm], [archive_go],
                              trigger_mode="always_last")
        archive_cancel.click(lambda: (gr.Column(visible=False), "", "", gr.Button(interactive=False), None, ""),
                             None, archive_outputs, queue=False)
        archive_go.click(do_archive, [client, archive_target, archive_confirm],
                         [client, archive_dlg, archive_confirm, archive_go, archive_target, archive_err, archive_msg,
                          archived_state])
        archived_refresh_btn.click(lambda: ("", archived_items()), None, [restore_msg, archived_state])
        system_tab.select(lambda: archived_items(), None, [archived_state])
        cancel_new_btn.click(lambda: (gr.Row(visible=False), ""), None, [new_client_row, new_name])
        create_btn.click(create_client, [new_name], [client, new_name, client_msg, new_client_row])
        new_name.submit(create_client, [new_name], [client, new_name, client_msg, new_client_row])
        first_create.click(create_client, [first_name], [client, first_name, first_msg, new_client_row])
        first_name.submit(create_client, [first_name], [client, first_name, first_msg, new_client_row])

        refresh_queue = lambda c, st, k: queue_view(c, st, k)  # noqa: E731
        home_outputs = [home_title, home_kpis, next_html, next_btn, next_target, activity, welcome_col, dash_col,
                        home_flow]
        gate_outputs = [docs_gate, ask_gate, je_gate, rq_gate, rc_gate, au_gate, cl_gate,
                        docs_body, ask_body, je_body, rq_body, rc_body, au_body, cl_body]
        queue_outputs = [workload, queue_table, queue_empty, review_tab, batch_select, batch_acc, batch_run]
        batch_run.change(lambda c, key: next((ids for _, k, ids in q.pending_runs(ws_of(c)) if k == key), [])
                         if c and key else gr.skip(), [client, batch_run], [batch_select])
        recon_clear = [recon_msg, m_title, m_table, e_title, e_table, o_title, o_table, m_none, p_table, recon_dl,
                       exc_state, acct_state, exc_panel, p_acc, recon_pdf]

        # A client switch first blanks, instantly (outside the queue), every panel that shows one client's
        # data and every selection; only THEN do the refresh handlers run (each registered with switch.then),
        # so a refresh can never be overwritten by the blank and nothing from the previous client stays on
        # screen.
        hide = lambda: gr.Dataframe(value=[], visible=False)  # noqa: E731
        client_scoped = [pj_summary, pj_empty, pj_table, pj_detail, pj_entry, docs_table, docs_empty, doc_actions,
                         doc_pick, doc_card, queue_table, queue_empty, summary, decision_col, pid, detail_json, rm_table,
                         rm_pick, rm_panel, me_state, me_table, an_table, tb_table, tb_status, audit_table, agent_table,
                         agent_line, agent_ctx, home_kpis, activity, coa_table, picked_exc, exc_panel, recon_msg]
        blank = lambda: ("", "", hide(), gr.Column(visible=False), None, hide(), "", gr.Row(visible=False),  # noqa: E731
                         None, "", hide(), "", "", gr.Column(visible=False), None, None, hide(), None,
                         gr.Column(visible=False), None, hide(), hide(), [], "", [], [], None, "", "", "", [],
                         None, gr.Column(visible=False), RECON_LOADING)
        # ... except Bank Reconciliation: the chosen client's latest reconciliation is put on screen in the
        # same instant step (also after the app was closed and opened again, and with that tab already
        # open, when no "tab opened" event follows). Read-only: one audit-trail read, nothing re-runs.
        recon_shown = gr.State("")          # "document:account:run time" of the result on screen
        recon_after = [recon_doc, recon_acct, rc_hint, *recon_clear, recon_shown]
        switch_outputs = list(dict.fromkeys([*client_scoped, *recon_after]))

        def switch_view(cid):
            shown = dict(zip(client_scoped, blank()))
            try:
                shown.update(zip(recon_after, recon_after_switch(cid)))
            except Exception:                   # the blank still happens; opening the tab loads it again
                log.exception("Could not show the latest reconciliation for the selected client")
            return shown

        switch = client.change(switch_view, [client], switch_outputs, queue=False)
        switch.then(on_switch, [client], [header_box, client_msg])
        # the New client form is closed whenever a client is selected; only "+ New client" opens it
        switch.then(lambda c: gr.Row(visible=False) if c else gr.skip(), [client], [new_client_row])
        # The archive button is offered only with a client selected; a switch closes an open confirmation;
        # an archive/restore message stays when the switch is the archive's own (to "no client").
        switch.then(lambda c: (gr.Button(visible=bool(c)), gr.Column(visible=False), "", None, "",
                               "" if c else gr.skip()),
                    [client], [archive_open_btn, archive_dlg, archive_confirm, archive_target, archive_err,
                               archive_msg])
        switch.then(home, [client], home_outputs)
        switch.then(gates, [client], gate_outputs)
        switch.then(docs_view, [client], [docs_table, docs_empty, docs_title])
        switch.then(lambda c: ([], "", "", ask_hint(c), ""), [client], [chat, sources, ask_msg, ask_info, question])
        # Unsent drafts belong to the previous client: clear them so nothing is submitted to the wrong books.
        switch.then(lambda: (*_blank_form(), "", "", "", gr.Button(visible=False), "", "", gr.Button(visible=False),
                               None, "", gr.Dataframe(value=[], visible=False), gr.Button(visible=False), "",
                               gr.Row(visible=False)), None,
                      [form_date, form_memo, line_count, *line_rows, *line_inputs, quick_text, quick_msg, form_msg,
                       form_goto, agent_task, agent_msg, agent_goto, bulk_file, bulk_msg, bulk_table, bulk_goto,
                       manual_msg, revise_row])
        switch.then(entry_accounts, [client], line_inputs[0::4])
        switch.then(lambda c: (lock_banner(c, "Entries"), lock_banner(c, "Journal entries"), lock_panel(c)),
                      [client], [je_lock, rq_lock, lock_status])
        switch.then(lambda c, st, k: queue_view(c, st, k), [client, status_filter, kind_filter], queue_outputs)
        switch.then(lambda: (None, ui.empty_state("Select a Proposal", "Click a row in the list above to open it."),
                               None, gr.Column(visible=False), "", ""), None,
                      [pid, summary, detail_json, decision_col, decision_msg, batch_msg])
        switch.then(lambda c: (linked.audit_rows(ws_of(c)) if c else [], ""), [client], [audit_table, verify_msg])
        tb_outputs = [tb_status, tb_table, tb_dl, tb_msg]
        switch.then(tb_view, [client, tb_from, tb_to], tb_outputs)
        def go_next(cid, target):
            """Home's primary button: the high-priority queue or the queue with its first item open, or any
            navigation target (handed to the one router, like every "#nav:" link)."""
            if target == "review_high" and cid:
                high = [p for p in q.priority_items(ws_of(cid)) if p.high]
                return (gr.Tabs(selected="review"), "High priority", "All types",
                        high[0].proposal_id if high else gr.skip(), gr.skip())
            if target == "review" and cid:
                pending = q.queue_rows(ws_of(cid), "Pending", "All types")
                return (gr.Tabs(selected="review"), "Pending", "All types",
                        (pending[0][0] if pending else gr.skip()), gr.skip())
            if ":" in str(target):
                return gr.skip(), gr.skip(), gr.skip(), gr.skip(), f"{target}|{time.time()}"
            return gr.Tabs(selected=target), gr.skip(), gr.skip(), gr.skip(), gr.skip()

        next_btn.click(go_next, [client, next_target], [tabs, status_filter, kind_filter, pid, nav_bus])
        home_tab.select(home, [client], home_outputs)

        # documents
        upload_btn.click(upload, [client, files], [upload_msg, docs_table, docs_empty, docs_title, files]).then(
            lambda c: (asm_choices(c), batch_doc_choices(c)), [client], [asm_select, batch_doc_select])
        retry_btn.click(retry_index, [client], [maint_msg, docs_table, docs_empty, docs_title])
        rebuild_btn.click(rebuild, [client], [maint_msg, docs_table, docs_empty, docs_title])
        docs_tab.select(docs_view, [client], [docs_table, docs_empty, docs_title])
        docs_tab.select(batch_doc_choices, [client], [batch_doc_select])
        switch.then(lambda c: (batch_doc_choices(c), "", gr.Dataframe(value=[], visible=False)), [client],
                    [batch_doc_select, batch_doc_msg, batch_doc_table])
        batch_doc_btn.click(lambda c, sel, pr=gr.Progress(): run_batch_docs(c, sel, False, pr),
                            [client, batch_doc_select], [batch_doc_msg, batch_doc_table, batch_doc_select]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(home, [client], home_outputs)
        batch_new_btn.click(lambda c, pr=gr.Progress(): run_batch_docs(c, [], True, pr),
                            [client], [batch_doc_msg, batch_doc_table, batch_doc_select]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(home, [client], home_outputs)
        # After any close run (Prepare the Period, Prepare Period Close, month-end pack, Raise review notes,
        # Review the books) the queue, the workflow strips and Home are read again at once, so no status on
        # screen can contradict the result the run just produced.
        flow_targets = [flow_docs, flow_journal, flow_review, flow_recon, flow_close]   # FLOW_KEYS order

        def after_close_run(event):
            return event.then(refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(
                flow_all, [client], flow_targets).then(home, [client], home_outputs)

        hands_outputs = [hands_msg, hands_card, hands_table, hands_order, hands_dl, hands_pdf, hands_wp, hands_files]
        busy = lambda: gr.Button(interactive=False, value="Preparing… (See Progress)")  # noqa: E731
        after_close_run(hands_btn.click(busy, None, [hands_btn], queue=False).then(
            run_period_close, [client, hands_from, hands_to, hands_files, hands_acct, hands_assemble],
            hands_outputs).then(lambda: gr.Button(interactive=True, value="Prepare the Period"), None, [hands_btn]))
        hands_stop.click(lambda c: (services.stop_automation(c), ui.banner(
            "info", "Stopping after the current step", "Proposals already queued stay in the Review Queue."))[1]
                         if c else "", [client], [hands_msg], queue=False)
        home_tab.select(hands_accounts, [client], [hands_acct])
        def client_periods(cid):
            """Prepare the period, Prepare Period Close and the month-end checklist default to the period of
            this client's records (reports.close_package.default_period), not to the calendar."""
            if not cid:
                return PC_START, PC_END, PC_START, PC_END, ui.last_month()
            start, end = close_package.default_period(ws_of(cid))
            return start, end, start, end, end[:7]

        switch.then(client_periods, [client], [hands_from, hands_to, pc_from, pc_to, me_month])
        switch.then(lambda c: (hands_accounts(c), "", "", gr.Dataframe(value=[], visible=False),
                               gr.Dataframe(value=[], visible=False), gr.DownloadButton(visible=False),
                               gr.DownloadButton(visible=False), gr.File(value=None, visible=False), None),
                    [client], [hands_acct, *hands_outputs])
        docs_tab.select(asm_choices, [client], [asm_select])
        switch.then(lambda c: (asm_choices(c), "", ""), [client], [asm_select, asm_msg, asm_instr])
        asm_btn.click(run_assembly, [client, asm_select, asm_instr], [asm_msg, asm_select]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(home, [client], home_outputs)
        pc_outputs = [pc_msg, pc_card, pc_table, pc_order, pc_csv, pc_pdf, pc_wp, pc_files]
        after_close_run(pc_btn.click(busy, None, [pc_btn], queue=False).then(
            run_period_close, [client, pc_from, pc_to, pc_files, pc_acct, pc_assemble], pc_outputs).then(
            lambda: gr.Button(interactive=True, value="Prepare Period Close"), None, [pc_btn]))
        pc_stop.click(lambda c: (services.stop_automation(c), ui.banner(
            "info", "Stopping after the current step", "Proposals already queued stay in the Review Queue."))[1]
                      if c else "", [client], [pc_msg], queue=False)
        close_tab.select(hands_accounts, [client], [pc_acct])
        switch.then(lambda c: (hands_accounts(c), "", "", gr.Dataframe(value=[], visible=False),
                               gr.Dataframe(value=[], visible=False), gr.DownloadButton(visible=False),
                               gr.DownloadButton(visible=False), gr.File(value=None, visible=False), None),
                    [client], [pc_acct, *pc_outputs])
        batch_stop_btn.click(lambda c: (services.stop_automation(c), ui.banner(
            "info", "Stopping after the current document", "Proposals already queued stay in the Review Queue."))[1]
            if c else "", [client], [batch_doc_msg], queue=False)

        # ask
        ask_btn.click(ask, [client, question, chat], [chat, question, ask_msg, sources])
        question.submit(ask, [client, question, chat], [chat, question, ask_msg, sources])
        clear_chat_btn.click(lambda: ([], "", ""), None, [chat, sources, ask_msg])
        ask_tab.select(ask_hint, [client], [ask_info])

        # journal entries
        form_outputs = [form_date, form_memo, line_count, *line_rows, *line_inputs]
        add_line_btn.click(lambda c: change_lines(c, +1), [line_count], [line_count, *line_rows, *line_inputs])
        remove_line_btn.click(lambda c: change_lines(c, -1), [line_count], [line_count, *line_rows, *line_inputs])
        gr.on([box.change for box in [form_date, form_memo, form_by, *line_inputs]], live_check,
              [client, form_date, form_memo, form_by, line_count, *line_inputs],
              [balance, form_issues, *line_inputs[0::4]],
              trigger_mode="always_last", queue=False, show_progress="hidden")
        for box in [*line_inputs[1::4], *line_inputs[2::4]]:
            box.blur(form.tidy_amount, [box], [box], queue=False, show_progress="hidden")
        quick_btn.click(fill_from_text, [client, quick_text, line_count, *line_inputs], [quick_msg, *form_outputs])
        quick_text.submit(fill_from_text, [client, quick_text, line_count, *line_inputs], [quick_msg, *form_outputs])
        form_submit.click(submit_form, [client, form_date, form_memo, form_by, line_count, *line_inputs],
                          [form_msg, pid, form_goto, *form_outputs]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        form_clear.click(clear_form, None, [*form_outputs, form_msg, quick_msg])
        manual_btn.click(propose_json, [client, manual_json, manual_by], [manual_msg, pid]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        agent_btn.click(draft_with_agent, [client, agent_task, agent_doc, agent_line], [agent_msg, pid, agent_goto]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        bulk_btn.click(upload_bulk, [client, bulk_file], [bulk_msg, bulk_table, bulk_file, bulk_goto]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        journal_tab.select(lambda c: (lock_banner(c, "Entries"), *entry_accounts(c)), [client],
                           [je_lock, *line_inputs[0::4]])
        journal_tab.select(lambda c, cur: gr.Dropdown(choices=drafter_docs(c).choices, value=cur), [client, agent_doc],
                           [agent_doc])
        for goto in (form_goto, agent_goto, bulk_goto):
            goto.click(lambda: gr.Tabs(selected="review"), None, [tabs])

        # review queue
        review_tab.select(refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        review_tab.select(lambda c: lock_banner(c, "Journal entries"), [client], [rq_lock])
        status_filter.change(refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        kind_filter.change(refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        queue_table.select(open_from_table, None, [pid]).then(lambda: "", None, [decision_msg])
        pid.input(lambda: "", None, [decision_msg])
        pid.change(load_proposal, [client, pid], [summary, detail_json, decision_col])
        pid.change(revise_visible, [client, pid], [revise_row])
        revise_btn.click(revise_proposal, [client, pid],
                         [tabs, je_tabs, quick_msg, form_date, form_memo, line_count, *line_rows, *line_inputs])
        for trigger, approve in ((approve_btn.click, True), (note.submit, True), (reject_btn.click, False)):
            trigger(lambda c, p, r, n, a=approve: decide(c, p, r, n, a), [client, pid, reviewer, note],
                    [decision_msg]).then(
                load_proposal, [client, pid], [summary, detail_json, decision_col]).then(
                refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(
                lambda: "", None, [note]).then(
                next_pending, [client, pid, decision_msg, auto_next, status_filter], [pid]).then(
                lambda c: flow_strip(c, "review"), [client], [flow_review])
        def select_all_shown(c, k):
            if not c:
                return []
            ids = [r[0] for r in q.queue_rows(ws_of(c), "Pending", k)]
            alts = q.alternatives_among(ws_of(c), ids)
            return [i for i in ids if i not in alts]

        batch_all_btn.click(select_all_shown, [client, kind_filter], [batch_select])
        batch_none_btn.click(lambda: [], None, [batch_select])
        batch_approve_btn.click(approve_selected, [client, batch_select, reviewer, batch_note], [batch_msg]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(
            load_proposal, [client, pid], [summary, detail_json, decision_col]).then(
            lambda: "", None, [batch_note]).then(lambda c: flow_strip(c, "review"), [client], [flow_review])

        # posted journal
        pj_inputs = [client, pj_search, pj_from, pj_to, pj_account]
        pj_outputs = [pj_summary, pj_empty, pj_table]
        posted_tab.select(journal_view, pj_inputs, pj_outputs)
        posted_tab.select(account_choices, [client, pj_account], [pj_account])
        for box in (pj_search, pj_from, pj_to, pj_account):
            box.change(journal_view, pj_inputs, pj_outputs, trigger_mode="always_last")
        pj_account.change(lambda a: gr.Row(visible=bool(a)), [pj_account], [pj_inv_row], queue=False)
        pj_inv_btn.click(lambda a, f, t: navigation.investigate(a, str(f or "")[:10], str(t or "")[:10])
                         + f"|{time.time()}" if a else gr.skip(), [pj_account, pj_from, pj_to], [nav_bus])
        pj_table.select(open_entry, [client], [pj_entry, pj_head, pj_lines, pj_detail])
        rev_btn.click(propose_reversal, [client, pj_entry, rev_date, rev_by, rev_reason], [rev_msg, rev_reason]).then(
            journal_view, pj_inputs, pj_outputs).then(refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        pj_table.select(lambda: (ui.today_iso(), ""), None, [rev_date, rev_msg])
        pj_reverse_btn.click(reverse_entry, [client, pj_entry],
                             [tabs, je_tabs, quick_msg, form_date, form_memo, line_count, *line_rows, *line_inputs])
        pj_export_btn.click(export_journal, [client], [pj_msg, pj_download])
        switch.then(lambda c: (*journal_view(c, "", None, None), gr.Column(visible=False), None,
                                 gr.DownloadButton(visible=False), "", "", account_choices(c, "")),
                      [client], [*pj_outputs, pj_detail, pj_entry, pj_download, pj_msg, pj_search, pj_account])

        # reconciliation
        # Opening the tab shows the latest run of the selected statement and account (fresh sessions too)
        recon_tab.select(recon_choices, [client, recon_doc, recon_acct], [recon_doc, recon_acct, rc_hint]).then(
            recon_open, [client, recon_doc, recon_acct, recon_shown], [*recon_clear, recon_shown])
        for box in (recon_doc, recon_acct):
            box.input(recon_open, [client, recon_doc, recon_acct, recon_shown], [*recon_clear, recon_shown])
        rm_outputs = [rm_table, rm_none, rm_panel, rm_pick, rm_msg]
        recon_tab.select(matches_view, [client], rm_outputs)
        switch.then(matches_view, [client], rm_outputs)
        rm_table.select(pick_match, [client], [rm_pick, rm_panel, rm_card])
        rm_btn.click(request_unmatch, [client, rm_pick, rm_reason, rm_by], [rm_msg, rm_reason]).then(
            lambda c: q.match_rows(ws_of(c)) if c else [], [client], [rm_table]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        mark_shown = (lambda c, d, a: recon_shown_key(c, d, a))
        recon_all_btn.click(process_recon, [client, recon_doc, recon_acct], recon_clear).then(
            mark_shown, [client, recon_doc, recon_acct], [recon_shown]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(home, [client], home_outputs).then(
            lambda c: flow_strip(c, "recon"), [client], [flow_recon])
        recon_btn.click(run_recon, [client, recon_doc, recon_acct], recon_clear).then(
            mark_shown, [client, recon_doc, recon_acct], [recon_shown]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(
            lambda c: flow_strip(c, "recon"), [client], [flow_recon])
        e_table.select(pick_exception, [exc_state], [picked_exc, exc_panel]).then(
            exception_actions, [client, picked_exc, acct_state], [exc_draft_btn, exc_sketch_btn, exc_act_msg])
        exc_draft_btn.click(lambda c, e, a, pr=gr.Progress(): exception_act(c, e, a, "draft_line", pr),
                            [client, picked_exc, acct_state], [exc_act_msg]).then(
            exception_actions, [client, picked_exc, acct_state], [exc_draft_btn, exc_sketch_btn, nav_sink]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(home, [client], home_outputs)
        exc_sketch_btn.click(lambda c, e, a, pr=gr.Progress(): exception_act(c, e, a, "sketch_line", pr),
                             [client, picked_exc, acct_state], [exc_act_msg]).then(
            exception_actions, [client, picked_exc, acct_state], [exc_draft_btn, exc_sketch_btn, nav_sink]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(home, [client], home_outputs)
        exc_explain_btn.click(lambda e, a: navigation.investigate(a, "", "", e["document_id"], e.get("line_ref", ""))
                              + f"|{time.time()}" if e and a and e.get("document_id") else gr.skip(),
                              [picked_exc, acct_state], [nav_bus])
        exc_state.change(lambda ex: (gr.Row(visible=bool(ex)), ""), [exc_state], [suggest_row, suggest_msg])

        # investigation
        inv_run_outputs = [inv_focus, inv_card, inv_draft_row, inv_step, inv_msg]
        inv_link_outputs = [inv_account, inv_from, inv_to, inv_amount, inv_line, *inv_run_outputs]
        inv_btn.click(run_investigation, [client, inv_account, inv_from, inv_to, inv_amount, inv_line],
                      inv_run_outputs).then(refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        inv_account.input(lambda: (None, ""), None, [inv_line, inv_focus], queue=False)
        inv_draft_btn.click(investigation_draft, [client, inv_step], [inv_msg]).then(
            lambda c, a, f, t, m, ln: run_investigation(c, a, f, t, m, ln)[:4],
            [client, inv_account, inv_from, inv_to, inv_amount, inv_line],
            [inv_focus, inv_card, inv_draft_row, inv_step]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(home, [client], home_outputs)
        close_tab.select(lambda c, a: investigate_choices(c, a), [client, inv_account], [inv_account])
        switch.then(lambda c: (investigate_choices(c), None, None, "", None, "", ui.empty_state(
            "No Investigation Yet", "Choose an account and click Investigate.",
            "Tip: the dates default to the latest reconciled statement of the account, or its latest month of "
            "activity."), gr.Row(visible=False), "", "",
                               gr.Row(visible=False)),
                    [client], [inv_account, inv_from, inv_to, inv_amount, inv_line, *inv_run_outputs, pj_inv_row])
        suggest_btn.click(suggest_all, [client, exc_state, acct_state], [suggest_msg]).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs)
        picked_exc.change(exception_card, [picked_exc], [exc_card])
        exc_form_btn.click(exception_to_form, [client, picked_exc, acct_state],
                           [tabs, je_tabs, quick_msg, form_date, form_memo, line_count, *line_rows, *line_inputs])
        exc_ai_btn.click(exception_to_ai, [picked_exc, acct_state],
                         [tabs, je_tabs, agent_task, agent_line, agent_ctx, agent_clear_ctx, agent_doc])
        agent_clear_ctx.click(lambda: (None, "", gr.Button(visible=False)), None, [agent_line, agent_ctx, agent_clear_ctx])
        agent_doc.change(doc_context, [client, agent_doc], [agent_line, agent_ctx, agent_clear_ctx])
        docs_table.select(pick_document, [client], [doc_pick, doc_actions, doc_pick_msg]).then(
            lambda c, pk: summary_card(c, (mine(c, pk) or (None,))[0]), [client, doc_pick], [doc_card])
        doc_sum_btn.click(summarize_doc, [client, doc_pick], [doc_card, docs_table])
        me_btn.click(build_month_end, [client, me_month], [me_summary, me_table, me_state, me_msg, me_dl])
        after_close_run(pack_btn.click(prepare_pack, [client, me_month],
                                       [pack_msg, pack_order, pack_unmatched, pack_dl, pack_pdf, pack_card]))
        switch.then(lambda: ("", gr.Dataframe(value=[], visible=False), gr.Dataframe(value=[], visible=False),
                             gr.DownloadButton(visible=False), gr.DownloadButton(visible=False), ""), None,
                    [pack_msg, pack_order, pack_unmatched, pack_dl, pack_pdf, pack_card])
        me_export.click(export_month_end, [client, me_state], [me_msg, me_dl])
        after_close_run(me_notes_btn.click(month_end_notes, [client, me_state], [me_msg]))
        after_close_run(an_btn.click(review_books, [client, an_from, an_to], [an_msg, an_table]))
        switch.then(lambda: ("", gr.Dataframe(visible=False), None, "", gr.DownloadButton(visible=False), "",
                               gr.Dataframe(visible=False), ""), None,
                      [me_summary, me_table, me_state, me_msg, me_dl, an_msg, an_table, doc_card])
        audit_tab.select(lambda c, f: linked.agent_rows(ws_of(c), f) if c else [], [client, agent_filter], [agent_table])
        agent_filter.change(lambda c, f: linked.agent_rows(ws_of(c), f) if c else [], [client, agent_filter],
                            [agent_table], trigger_mode="always_last")
        doc_draft_btn.click(doc_to_drafter, [client, doc_pick],
                            [tabs, je_tabs, agent_doc, agent_task, agent_line, agent_ctx, agent_clear_ctx])
        switch.then(lambda c: (drafter_docs(c), None, "", gr.Button(visible=False), None, gr.Row(visible=False)),
                      [client], [agent_doc, agent_line, agent_ctx, agent_clear_ctx, doc_pick, doc_actions])

        # audit & controls
        verify_btn.click(verify, [client], [verify_msg])
        checkpoint_btn.click(record_checkpoint, [client], [verify_msg])
        audit_tab.select(verify, [client], [verify_msg])
        audit_tab.select(lambda c: (linked.audit_rows(ws_of(c)) if c else [], lock_panel(c)),
                         [client], [audit_table, lock_status])
        audit_tab.select(tb_view, [client, tb_from, tb_to], tb_outputs)
        tb_period.change(tb_preset, [tb_period, tb_from, tb_to], [tb_from, tb_to]).then(
            tb_view, [client, tb_from, tb_to], tb_outputs)
        tb_btn.click(tb_view, [client, tb_from, tb_to], tb_outputs)
        tb_export_btn.click(export_tb, [client, tb_from, tb_to], [tb_msg, tb_dl])
        coa_btn.click(import_coa, [client, coa_file, coa_by], [coa_msg, coa_rejected, coa_table, coa_file]).then(
            entry_accounts, [client], line_inputs[0::4])
        audit_tab.select(coa_view, [client], [coa_table])
        switch.then(lambda c: (coa_view(c), "", gr.Dataframe(value=[], visible=False)), [client],
                      [coa_table, coa_msg, coa_rejected])
        lock_set_btn.click(lambda c, d, w, r: change_lock(c, d, w, r, False), [client, lock_date, lock_by, lock_reason],
                           [lock_msg, lock_status, header_box, lock_reason])
        lock_clear_btn.click(lambda c, d, w, r: change_lock(c, d, w, r, True), [client, lock_date, lock_by, lock_reason],
                             [lock_msg, lock_status, header_box, lock_reason])

        # system
        system_tab.select(lambda c: (system_html(), header(c)), [client], [sys_box, header_box])
        sys_btn.click(lambda c: (system_html(), header(c)), [client], [sys_box, header_box])
        verify_install_btn.click(install_check, None, [verify_install_box])
        backup_btn.click(export_backup, [client], [backup_msg, backup_dl, backup_list])
        audit_tab.select(backup_listing, [client], [backup_list])
        switch.then(lambda c: ("", gr.DownloadButton(visible=False), backup_listing(c)), [client],
                      [backup_msg, backup_dl, backup_list])
        # Each page load reads the client list afresh (clients created since start-up must appear).
        # navigation: every "#nav:" link (tables, cards, proposal details, notes) lands here
        nav_outputs = [tabs, je_tabs, au_tabs, cl_tabs, status_filter, kind_filter, pid, pj_search, pj_account,
                       pj_entry, pj_head, pj_lines, pj_detail, doc_pick, doc_actions, doc_pick_msg, doc_card,
                       recon_doc, recon_acct, agent_filter, nav_msg, *recon_clear]
        nav_outputs += [nav_ts, inv_req]
        assert len(nav_outputs) == N_NAV + 17
        # wayfinding: the workflow strip at the top of each workflow screen (where the client stands, You are
        # here, what comes next), refreshed on a client switch and whenever its screen is opened
        flow_boxes = {"docs": flow_docs, "journal": flow_journal, "review": flow_review, "recon": flow_recon,
                      "close": flow_close}
        switch.then(flow_all, [client], [flow_boxes[k] for k in FLOW_KEYS])
        for key, tab_ in (("docs", docs_tab), ("journal", journal_tab), ("review", review_tab),
                          ("recon", recon_tab), ("close", close_tab)):
            tab_.select(lambda c, k=key: flow_strip(c, k), [client], [flow_boxes[key]])

        nav_bus.change(navigate, [client, nav_bus, reviewer], nav_outputs).then(
            investigation_from_link, [client, inv_req], inv_link_outputs).then(
            refresh_queue, [client, status_filter, kind_filter], queue_outputs).then(home, [client], home_outputs)
        switch.then(lambda: ("", "", None), None, [nav_msg, agent_filter, nav_sink])
        # A navigation message belongs to the screen it opened: a tab chosen by hand clears it.
        # Gradio also fires .select when a link switches the tab, so only a message older than a few seconds
        # (the person has moved on by hand) is cleared.
        for t in (home_tab, docs_tab, ask_tab, journal_tab, review_tab, recon_tab, close_tab, audit_tab, system_tab):
            t.select(lambda ts: "" if time.time() - (ts or 0) > 4 else gr.skip(), [nav_ts], [nav_msg], queue=False)

        # Every download point: in the installed app the file is copied into Downloads, with Open / Show in folder.
        for btn, title, where in [
                (hands_dl, "Close package", hands_saved), (hands_pdf, "Close package", hands_saved),
                (pc_csv, "Close package", pc_saved), (pc_pdf, "Close package", pc_saved),
                (pack_dl, "Month-end pack", pack_saved), (pack_pdf, "Close package", pack_saved),
                (me_dl, "Month-end checklist", me_saved), (pj_download, "Posted journal", pj_saved),
                (recon_dl, "Bank reconciliation workpaper", recon_saved),
                (recon_pdf, "Bank reconciliation workpaper", recon_saved),
                (tb_dl, "Trial balance", tb_saved), (backup_dl, "Client backup", backup_saved),
                (bulk_tpl_csv, "Journal entries template", bulk_saved),
                (bulk_tpl_xlsx, "Journal entries template", bulk_saved),
                (coa_tpl_csv, "Chart of accounts template", coa_saved),
                (coa_tpl_xlsx, "Chart of accounts template", coa_saved)]:
            btn.click(lambda c, f, t=title: deliver(c, f, t), [client, btn], [where])
        for files_out, where in ((hands_wp, hands_wp_saved), (pc_wp, pc_wp_saved)):
            files_out.download(deliver_workpaper, [client], [where])
        switch.then(lambda: [""] * 12, None, [hands_saved, hands_wp_saved, pj_saved, recon_saved, pc_saved,
                                               pc_wp_saved, me_saved, pack_saved, backup_saved, tb_saved, bulk_saved,
                                               coa_saved])
        demo.load(archived_items, None, [archived_state])
        demo.load(whats_new_now, None, [new_row, new_html])
        demo.load(about, None, [about_box])
        demo.load(lambda: (system_html(), gr.Dropdown(choices=client_choices(), value=None), *home(None)), None,
                  [sys_box, client, *home_outputs])

    return demo


ICON_PATH = Path(__file__).resolve().parent / "assets" / "icon.png"


def launch_kwargs(services: Services) -> dict:
    s = services.settings
    kwargs = dict(
        server_name=s.host,
        server_port=s.port,
        share=False,
        inbrowser=True,
        favicon_path=str(ICON_PATH),
        theme=build_theme(),
        css=CSS,
        js=HEAD_JS,
        footer_links=[],
        mcp_server=False,
        max_file_size=f"{s.max_upload_mb}mb",
        allowed_paths=[str(bulk_csv.TEMPLATE_PATH.parent)],  # the example templates only
        show_error=True,
        # FastAPI's built-in OpenTelemetry instrumentation: off (privacy, and it has broken start-up with some
        # OpenTelemetry releases). Older FastAPI versions accept and ignore this setting.
        app_kwargs={"telemetry": {"tracing": False, "metrics": False, "logs": False, "operation_spans": False,
                                  "auto_configure": False}},
    )
    if s.ui_password:
        kwargs["auth"] = lambda _user, password: password == s.ui_password
        kwargs["auth_message"] = "Private Ledger AI: enter the password set in PLA_UI_PASSWORD."
    return kwargs
