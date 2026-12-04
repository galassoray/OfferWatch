"""Gradio UI. Every handler receives the selected client id explicitly."""

from __future__ import annotations

import html
import json
import os
from pathlib import Path

import gradio as gr

from private_ledger.controls import audit, ledger, reconciliation, review_queue
from private_ledger.entries import bulk_csv, form
from private_ledger.entries import common as entries_common
from private_ledger.entries.form import MAX_FORM_LINES
from private_ledger.entries.quick_text import QuickEntryError, parse_quick_entry
from private_ledger.ingest.loaders import SUPPORTED
from private_ledger.ingest.pipeline import list_documents
from private_ledger.services import Services
from private_ledger.ui.theme import CSS, HEAD_JS, TOGGLE_JS, build_theme
from private_ledger.workspaces import WorkspaceError

DOC_HEADERS = ["ID", "File", "Type", "Pages/rows", "Chunks", "Status", "Uploaded (UTC)", "By", "Notes"]
QUEUE_HEADERS = ["ID", "Created (UTC)", "Source", "Kind", "Status", "Valid", "Date", "Memo", "Amount"]
EXC_HEADERS = ["Date", "Description", "Amount", "Reason", "Where"]
OUT_HEADERS = ["Entry", "Date", "Memo", "Amount"]
RECON_PROPOSAL_HEADERS = ["Proposal", "Date", "Description", "Amount", "Journal entry"]
AUDIT_HEADERS = ["#", "Time (UTC)", "Actor", "Action", "Target", "Details"]
TB_HEADERS = ["Account", "Name", "Type", "Debits", "Credits"]
BULK_HEADERS = ["Rows", "Date", "Memo", "Problems"]
MANUAL_EXAMPLE = json.dumps({
    "date": "2026-03-31",
    "memo": "March bank service fee",
    "lines": [
        {"account": "6100", "debit": "25.00", "memo": "Monthly fee per statement"},
        {"account": "1000", "credit": "25.00"},
    ],
}, indent=2)


def _money(cents: int) -> str:
    return f"{cents / 100:,.2f}"


def _short_ts(ts: str | None) -> str:
    return (ts or "")[:19].replace("T", " ")


def _err(exc: Exception) -> gr.Error:
    return gr.Error(str(exc))


def build_app(services: Services) -> gr.Blocks:
    s = services.settings

    # ------------------------------------------------------------- helpers
    def client_choices() -> list[tuple[str, str]]:
        return [(w.name, w.id) for w in services.workspaces.list()]

    def status_chips(client_id: str | None) -> str:
        st = services.system_status()
        guard_on, blocked = services.guard_status()
        chips = []
        if st.ollama_ok and st.chat_model_ok and st.embed_model_ok:
            chips.append(("ok", f"Ollama {st.ollama_version} · models ready"))
        elif st.ollama_ok:
            chips.append(("warn", "Ollama up · models missing"))
        else:
            chips.append(("bad", "Ollama not running"))
        if guard_on and not blocked:
            chips.append(("ok", "Offline guard on"))
        elif guard_on:
            chips.append(("warn", f"Offline guard blocked {len(blocked)} attempt(s)"))
        else:
            chips.append(("warn", "Offline guard off"))
        chips.append(("ok", "No telemetry"))
        if client_id:
            try:
                chips.append(("ok", f"Client: {services.workspace(client_id).name}"))
            except (WorkspaceError, ValueError):
                pass
        return '<div class="pla-chips">' + "".join(
            f'<span class="pla-chip {cls}">{html.escape(text)}</span>' for cls, text in chips) + "</div>"

    def docs_table(client_id: str | None) -> list[list]:
        if not client_id:
            return []
        rows = []
        for d in list_documents(services.workspace(client_id)):
            notes = d["error"] or d["warnings"] or ""
            rows.append([d["id"], d["original_name"], d["kind"], d["units"] or "", d["chunks"], d["status"],
                         _short_ts(d["uploaded_at"]), d["uploaded_by"], notes])
        return rows

    def queue_table(client_id: str | None, show_all: bool) -> list[list]:
        if not client_id:
            return []
        conn = services.workspace(client_id).connect()
        try:
            rows = review_queue.list_proposals(conn, None if show_all else "pending")
        finally:
            conn.close()
        out = []
        for r in rows:
            payload = json.loads(r["payload"])
            validation = json.loads(r["validation"] or "{}")
            valid = "yes" if validation.get("ok") else "NO"
            if r["kind"] == "bank_match":
                bank = payload.get("bank_line") or {}
                memo = f"Match: {bank.get('description', '')} ↔ ledger line {payload.get('journal_line_id')}"
                out.append([r["id"], _short_ts(r["created_at"]), r["source"], "bank match", r["status"], valid,
                            bank.get("date", ""), memo, bank.get("amount", "")])
                continue
            total = 0
            if validation.get("entry"):
                total = sum(line["debit_cents"] for line in validation["entry"]["lines"])
            out.append([r["id"], _short_ts(r["created_at"]), r["source"], "journal entry", r["status"], valid,
                        payload.get("date", ""), payload.get("memo", ""), _money(total) if total else ""])
        return out

    def trial_balance_table(client_id: str | None) -> list[list]:
        if not client_id:
            return []
        conn = services.workspace(client_id).connect()
        try:
            return [[r["code"], r["name"], r["type"], _money(r["debit_cents"]), _money(r["credit_cents"])]
                    for r in ledger.trial_balance(conn)]
        finally:
            conn.close()

    def audit_table(client_id: str | None) -> list[list]:
        if not client_id:
            return []
        conn = services.workspace(client_id).connect()
        try:
            return [[r["seq"], _short_ts(r["ts"]), r["actor"], r["action"], r["target"], r["details"][:300]]
                    for r in audit.recent(conn, 300)]
        finally:
            conn.close()

    def system_md() -> str:
        st = services.system_status()
        guard_on, blocked = services.guard_status()
        reg = services.workspaces.registry_audit_ok()
        lines = [
            "### Local runtime",
            f"- **Ollama** at `{s.ollama_url}`: {'reachable, version ' + st.ollama_version if st.ollama_ok else 'NOT reachable'}",
            f"- **Chat model** `{s.chat_model}`: {'installed' if st.chat_model_ok else 'missing'}",
            f"- **Embedding model** `{s.embed_model}`: {'installed' if st.embed_model_ok else 'missing'}",
            f"- Status: {st.message}",
            "",
            "### Privacy",
            f"- Offline network guard: **{'ON' if guard_on else 'OFF'}** (this process may only connect to loopback)",
            f"- Blocked outbound attempts this session: **{len(blocked)}**"
            + (f" (`{'`, `'.join(blocked[-5:])}`)" if blocked else ""),
            "- Telemetry: Gradio analytics, Chroma telemetry and Hugging Face hub are forced off at startup.",
            f"- UI bound to `{s.host}:{s.port}` (this computer only)."
            + (" Password required." if s.ui_password else ""),
            "",
            "### Storage",
            f"- Data folder: `{s.data_dir}`",
            f"- Client registry audit chain: {'intact' if reg.ok else 'BROKEN at #' + str(reg.first_bad_seq)} ({reg.events} events)",
        ]
        return "\n".join(lines)

    def recon_choices(client_id):
        if not client_id:
            return gr.Dropdown(choices=[], value=None), gr.Dropdown(choices=[], value=None)
        docs = [(f"{d['original_name']} ({d['kind']})", d["id"])
                for d in list_documents(services.workspace(client_id)) if d["status"] == "indexed"]
        accts = services.cash_accounts(client_id)
        return (gr.Dropdown(choices=docs, value=docs[0][1] if docs else None),
                gr.Dropdown(choices=accts, value=accts[0][1] if accts else None))

    def run_recon(client_id, document_id, account, show_all, progress=gr.Progress()):
        if not client_id:
            raise gr.Error("Select a client first.")
        if not document_id or not account:
            raise gr.Error("Choose a statement document and a cash account.")
        progress(0.1, desc="Reading the statement and matching…")
        r = services.reconcile(client_id, int(document_id), account)
        icon = {"completed": "✅", "declined": "ℹ️", "error": "⚠️"}[r.status]
        lines = [f"{icon} {html.escape(r.message)}"]
        if r.completeness:
            lines.append(f"- **Completeness:** {html.escape(r.completeness)}")
        if r.book_balance_cents is not None:
            lines.append(f"- **Book balance of {account}** at the last statement date: {_money(r.book_balance_cents)}")
        if r.proposals:
            lines.append("- Approve or reject the match proposals on the **Review queue** tab.")
        if r.exceptions:
            lines.append("- Select an exception to copy it into the journal-drafter on the Review queue tab.")
        exc = [[e["date"], e["description"], e["amount"], e["reason"], f"{e.get('document', '')} {e.get('locator', '')}"]
               for e in r.exceptions]
        outs = [[o["journal_entry_id"], o["date"], o["memo"], o["amount"]] for o in r.outstanding]
        props = [[p["proposal_id"], p["date"], p["description"], p["amount"], p["journal_entry_id"]] for p in r.proposals]
        return "\n".join(lines), props, exc, outs, queue_table(client_id, show_all), audit_table(client_id)

    def exception_to_drafter(evt: gr.SelectData):
        row = evt.row_value or []
        if len(row) < 3:
            return gr.skip(), gr.skip()
        text = f"Record the bank statement line dated {row[0]}: '{row[1]}' for {row[2]}"
        return text, f"Copied to the journal-drafter on the Review queue tab: _{html.escape(text)}_"

    def refresh_all(client_id):
        show_all = False
        return (status_chips(client_id), docs_table(client_id), [], "", queue_table(client_id, show_all),
                trial_balance_table(client_id), audit_table(client_id), "")

    # ------------------------------------------------------------ handlers
    def create_client(name: str):
        try:
            ws = services.workspaces.create(name, services.actor)
        except WorkspaceError as exc:
            raise _err(exc)
        return gr.Dropdown(choices=client_choices(), value=ws.id), "", f"Created workspace **{ws.name}**."

    def upload(client_id, files, progress=gr.Progress()):
        if not client_id:
            raise gr.Error("Select or create a client first.")
        if not files:
            raise gr.Error("Choose one or more files to upload.")
        paths = [Path(f if isinstance(f, str) else f.name) for f in files]
        lines = []
        try:
            for i, p in enumerate(paths):
                progress((i, len(paths)), desc=f"Indexing {p.name}")
                (res,) = services.ingest(client_id, [(p, p.name)])
                icon = {"indexed": "✅", "parsed": "⏳", "duplicate": "↺", "failed": "❌", "rejected": "⛔"}[res.status]
                lines.append(f"{icon} **{html.escape(res.name)}**: {res.status}. {html.escape(res.message)}")
        except (WorkspaceError, ValueError) as exc:
            raise _err(exc)
        finally:
            for p in paths:  # uploads are client data: never leave copies in the temp folder
                try:
                    os.remove(p)
                except OSError:
                    pass
        return "\n\n".join(lines), docs_table(client_id), status_chips(client_id), audit_table(client_id), None

    def retry_index(client_id):
        if not client_id:
            raise gr.Error("Select a client first.")
        results = services.index_pending(client_id)
        msg = "\n\n".join(f"**{html.escape(r.name)}**: {r.status}. {html.escape(r.message)}" for r in results) \
            or "Nothing waiting to be indexed."
        return msg, docs_table(client_id), audit_table(client_id)

    def rebuild(client_id):
        if not client_id:
            raise gr.Error("Select a client first.")
        results = services.rebuild_index(client_id)
        ok = sum(r.status == "indexed" for r in results)
        return f"Rebuilt index: {ok}/{len(results)} documents indexed.", docs_table(client_id), audit_table(client_id)

    def ask(client_id, question, history):
        if not client_id:
            raise gr.Error("Select a client first.")
        question = (question or "").strip()
        if not question:
            raise gr.Error("Type a question.")
        history = list(history or [])
        prior = [m for m in history if isinstance(m, dict)]
        history += [{"role": "user", "content": question}, {"role": "assistant", "content": "Searching documents…"}]
        yield history, "", ""
        try:
            for partial, final in services.ask(client_id, question, prior):
                if final is None:
                    history[-1] = {"role": "assistant", "content": partial}
                    yield history, "", ""
                    continue
                text = final.text
                for w in final.warnings:
                    text += f"\n\n> ⚠️ {w}"
                history[-1] = {"role": "assistant", "content": text}
                yield history, "", sources_md(final)
        except Exception as exc:  # surface Ollama / index problems in the chat itself
            history[-1] = {"role": "assistant", "content": f"⚠️ {exc}"}
            yield history, "", ""

    def sources_md(final) -> str:
        if not final.sources:
            return ""
        cited = set(final.cited)
        ordered = sorted(final.sources, key=lambda src: (src.tag not in cited, int(src.tag[1:])))
        parts = ["#### Sources"]
        for src in ordered:
            mark = "cited" if src.tag in cited else "retrieved, not cited"
            snippet = src.text[:600].replace("```", "'''")
            parts.append(f"**[{src.tag}] {html.escape(src.document)}, {src.label}** · relevance {src.score:.2f} · _{mark}_\n"
                         f"```text\n{snippet}{'…' if len(src.text) > 600 else ''}\n```")
        return "\n\n".join(parts)

    def voucher_md(client_id, payload) -> str:
        """Plain table of a proposed entry for reviewers (display only)."""
        names = {code: acc.name for code, acc in entries_common.read_chart(services.workspace(client_id)).items()}
        cell = lambda v: html.escape(str(v if v is not None else "")).replace("|", "\\|")
        out = [f"\n\n**{cell(payload.get('date', ''))} · {cell(payload.get('memo', ''))}**\n",
               "| Account | Name | Debit | Credit | Line memo |", "|---|---|--:|--:|---|"]
        for line in payload.get("lines") or []:
            if not isinstance(line, dict):
                continue
            code = str(line.get("account", ""))
            out.append(f"| {cell(code)} | {cell(names.get(code, '(not in chart)'))} | {cell(line.get('debit', ''))} | "
                       f"{cell(line.get('credit', ''))} | {cell(line.get('memo', ''))} |")
        return "\n".join(out)

    def load_proposal(client_id, proposal_id):
        if not client_id or not proposal_id:
            return None, ""
        conn = services.workspace(client_id).connect()
        try:
            row = review_queue.get_proposal(conn, int(proposal_id))
        except review_queue.ReviewError as exc:
            raise _err(exc)
        finally:
            conn.close()
        validation = json.loads(row["validation"] or "{}")
        detail = {
            "id": row["id"], "status": row["status"], "source": row["source"],
            "kind": row["kind"],
            ("proposed_match" if row["kind"] == "bank_match" else "proposed_entry"): json.loads(row["payload"]),
            "rationale": row["rationale"],
            "citations": json.loads(row["citations"]),
            "decided_by": row["decided_by"], "decided_at": row["decided_at"], "note": row["decision_note"],
        }
        voucher = ""
        if row["kind"] == "journal_entry":
            voucher = voucher_md(client_id, json.loads(row["payload"]))
        if validation.get("ok"):
            vmsg = "✅ Passes deterministic validation (re-checked again at approval)."
        else:
            vmsg = "❌ Fails validation. It cannot be approved:\n" + "\n".join(
                f"- `{e['code']}` {e.get('where', '')}: {e['message']}" for e in validation.get("errors", []))
        return detail, vmsg + voucher

    def decide(client_id, proposal_id, reviewer, note, approve: bool, show_all):
        if not client_id or not proposal_id:
            raise gr.Error("Choose a proposal ID first.")
        conn = services.workspace(client_id).connect()
        try:
            fn = review_queue.approve if approve else review_queue.reject
            d = fn(conn, int(proposal_id), reviewer, note or "")
        except review_queue.ReviewError as exc:
            raise _err(exc)
        finally:
            conn.close()
        if d.status == "approved" and d.bank_match_id:
            msg = (f"✅ Proposal {d.proposal_id} approved: bank match {d.bank_match_id} recorded "
                   "(no ledger entries were created or changed).")
        elif d.status == "approved":
            msg = f"✅ Proposal {d.proposal_id} approved and posted as journal entry {d.journal_entry_id}."
        elif d.status == "rejected":
            msg = f"Proposal {d.proposal_id} rejected."
        else:
            msg = "❌ Approval blocked by the validator:\n" + "\n".join(
                f"- `{e['code']}`: {e['message']}" for e in d.validation.errors)
        return msg, queue_table(client_id, show_all), trial_balance_table(client_id), audit_table(client_id)

    def draft_with_agent(client_id, instruction, show_all, progress=gr.Progress()):
        if not client_id:
            raise gr.Error("Select a client first.")
        progress(0.1, desc="Reading documents and drafting…")
        result = services.draft_entry(client_id, instruction or "")
        if result.status == "proposed":
            cites = ", ".join(f"{html.escape(c['document'])} ({c['locator']})" for c in result.citations)
            msg = (f"✅ {result.message} Based on: {cites}. Review it below; it is loaded in the form.")
            new_pid = result.proposal_id
        else:
            icon = "ℹ️" if result.status == "declined" else "⚠️"
            msg = f"{icon} {html.escape(result.message)}"
            if result.errors:
                msg += "\n" + "\n".join(f"- `{e['code']}`: {html.escape(e['message'])}" for e in result.errors)
            new_pid = gr.skip()
        return msg, queue_table(client_id, show_all), audit_table(client_id), new_pid

    # ------------------------------------------------- journal entry form
    def _rows(count, vals):
        count = max(1, min(int(count or 2), MAX_FORM_LINES))
        return [tuple(vals[i * 4:(i + 1) * 4]) for i in range(count)]

    def entry_accounts(client_id):
        choices = entries_common.account_choices(services.workspace(client_id)) if client_id else []
        return [gr.Dropdown(choices=choices) for _ in range(MAX_FORM_LINES)]

    def change_lines(count, delta):
        new = max(1, min(int(count or 2) + delta, MAX_FORM_LINES))
        rows = [gr.Row(visible=i < new) for i in range(MAX_FORM_LINES)]
        cleared = []
        for i in range(MAX_FORM_LINES):  # a removed row is emptied so it can never be submitted
            cleared += [None, "", "", ""] if i >= new else [gr.skip()] * 4
        return [new, *rows, *cleared]

    def live_totals(count, *vals):
        return form.totals_text(_rows(count, vals))

    def fill_from_text(text, count, *vals):
        try:
            q = parse_quick_entry(text)
        except QuickEntryError as exc:  # leave the form exactly as it is
            return [f"⚠️ {html.escape(str(exc))}"] + [gr.skip()] * (3 + MAX_FORM_LINES + 4 * MAX_FORM_LINES + 1)
        new = max(2, len(q.lines))
        values = []
        for i in range(MAX_FORM_LINES):
            values += list(q.lines[i]) if i < len(q.lines) else [None, "", "", ""]
        msg = (f"✅ Filled {len(q.lines)} line(s) from your text. Check the form, then click **Add to review queue**."
               + ("" if q.date else " No date was given: pick one."))
        rows = [gr.Row(visible=i < new) for i in range(MAX_FORM_LINES)]
        totals_md = form.totals_text(q.lines)
        return [msg, q.date or gr.skip(), q.memo or gr.skip(), new, *rows, *values, totals_md]

    def submit_form(client_id, entry_date, memo, who, count, show_all, *vals):
        if not client_id:
            raise gr.Error("Select a client first.")
        try:
            who = entries_common.check_proposer(who)
        except ValueError as exc:
            raise _err(exc)
        payload = form.build_payload(entry_date, memo, _rows(count, vals))
        ws = services.workspace(client_id)
        result = entries_common.submit_user_entry(ws, f"user:{who}", payload,
                                                  f"Entered with the journal entry form by {who}")
        if not result.queued:
            problems = "\n".join(f"- {html.escape(p)}" for p in entries_common.describe_errors(result.errors))
            return [f"❌ Not queued. Fix these and try again:\n{problems}", gr.skip(), gr.skip(), gr.skip()]
        msg = f"✅ Queued as proposal **{result.proposal_id}** for review. It is loaded in the review form above."
        return [msg, queue_table(client_id, show_all), audit_table(client_id), result.proposal_id]

    def clear_form():
        rows = [gr.Row(visible=i < 2) for i in range(MAX_FORM_LINES)]
        values = [None, "", "", ""] * MAX_FORM_LINES
        return [None, "", 2, *rows, *values, form.totals_text([]), ""]

    def upload_bulk(client_id, file, show_all):
        if not client_id:
            raise gr.Error("Select a client first.")
        if not file:
            raise gr.Error("Choose a CSV file.")
        path = Path(file if isinstance(file, str) else file.name)
        try:
            result = bulk_csv.process_bulk_csv(services.workspace(client_id), path, path.name, services.actor)
        except bulk_csv.BulkUploadError as exc:
            return (f"❌ {html.escape(str(exc))}", gr.Dataframe(value=[], visible=False),
                    queue_table(client_id, show_all), audit_table(client_id))
        finally:
            try:
                os.remove(path)  # the upload is client data: never leave a copy in the temp folder
            except OSError:
                pass
        ids = ", ".join(str(o.proposal_id) for o in result.queued)
        msg = f"{'✅' if not result.rejected else '⚠️'} {html.escape(result.summary)}"
        if ids:
            msg += f" Queued proposal IDs: {ids}."
        rejected = [[o.rows, o.date, o.memo, "; ".join(o.errors)] for o in result.rejected]
        return (msg, gr.Dataframe(value=rejected, visible=bool(rejected)),
                queue_table(client_id, show_all), audit_table(client_id))

    def propose_manual(client_id, raw, proposed_by, show_all):
        if not client_id:
            raise gr.Error("Select a client first.")
        who = (proposed_by or "").strip()
        if len(who) < 2:
            raise gr.Error("Enter who is proposing the entry.")
        try:
            payload = json.loads(raw or "")
        except json.JSONDecodeError as exc:
            raise gr.Error(f"Not valid JSON: {exc}")
        if not isinstance(payload, dict):
            raise gr.Error("The proposal must be a JSON object.")
        conn = services.workspace(client_id).connect()
        try:
            new_id = review_queue.enqueue(conn, source=f"user:{who}", kind="journal_entry", payload=payload,
                                          rationale="Manual proposal from the Review tab")
        except review_queue.ReviewError as exc:
            raise _err(exc)
        finally:
            conn.close()
        return (f"Queued as proposal **{new_id}**. Enter that ID above to review it.",
                queue_table(client_id, show_all), audit_table(client_id))

    def verify(client_id):
        if not client_id:
            raise gr.Error("Select a client first.")
        conn = services.workspace(client_id).connect()
        try:
            chk = audit.verify_chain(conn)
        finally:
            conn.close()
        if chk.ok:
            return f"✅ Audit chain intact: {chk.events} events, every hash verified."
        return f"❌ Audit chain BROKEN at event #{chk.first_bad_seq}: {chk.reason}"

    # ---------------------------------------------------------------- layout
    with gr.Blocks(title="Private Ledger AI", analytics_enabled=False, delete_cache=(1800, 3600)) as demo:
        with gr.Row(elem_classes="pla-header"):
            gr.HTML('<div class="pla-title"><h1>Private Ledger AI</h1>'
                    '<p>Local-only document intelligence for client books. Nothing leaves this computer.</p></div>')
            chips = gr.HTML(status_chips(None))
            theme_btn = gr.Button("◐ Light / Dark", size="sm", elem_id="pla-theme-btn", scale=0)

        with gr.Row(elem_classes="pla-clientbar"):
            client = gr.Dropdown(choices=client_choices(), value=None, label="Client workspace",
                                 info="Each client has its own database, files and index.", scale=3)
            new_name = gr.Textbox(label="New client", placeholder="e.g. Acme Plumbing LLC", scale=2)
            create_btn = gr.Button("Create workspace", variant="primary", scale=1, elem_id="pla-create-btn")
        client_msg = gr.Markdown()

        with gr.Tabs():
            with gr.Tab("Documents"):
                gr.Markdown(f"Upload statements, invoices and exports ({', '.join(sorted(SUPPORTED))}). "
                            "Originals are kept read-only and fingerprinted (SHA-256).", elem_classes="pla-note")
                files = gr.File(label="Files", file_count="multiple", file_types=sorted(SUPPORTED))
                with gr.Row():
                    upload_btn = gr.Button("Upload & index", variant="primary")
                    retry_btn = gr.Button("Retry pending indexing")
                    rebuild_btn = gr.Button("Rebuild index")
                upload_msg = gr.Markdown()
                docs = gr.Dataframe(headers=DOC_HEADERS, value=[], interactive=False, wrap=True, label="Documents")

            with gr.Tab("Ask"):
                gr.Markdown("Answers come only from this client's documents and cite them as [S1], [S2]… "
                            "Always verify figures against the cited source.", elem_classes="pla-note")
                chat = gr.Chatbot(label="Document Q&A", height=460, buttons=["copy"], feedback_options=None)
                with gr.Row():
                    question = gr.Textbox(placeholder="e.g. What was the ending balance on the March statement?",
                                          show_label=False, scale=5, lines=1)
                    ask_btn = gr.Button("Ask", variant="primary", scale=1)
                    clear_btn = gr.Button("Clear", scale=0)
                sources = gr.Markdown()

            with gr.Tab("Review queue") as review_tab:
                gr.Markdown(
                    "Every ledger-affecting suggestion lands here first. Nothing is posted until a named reviewer "
                    "approves it, and the deterministic double-entry validator runs again at that moment.",
                    elem_classes="pla-note")
                with gr.Accordion("Draft an entry with the AI agent (journal-drafter)", open=True):
                    gr.Markdown(
                        "The agent reads this client's documents, drafts one entry with a rationale and "
                        "citations, and adds it to the queue below as a **pending proposal**. It cannot approve "
                        "or post. Check its citations before approving.", elem_classes="pla-note")
                    with gr.Row():
                        agent_task = gr.Textbox(show_label=False, scale=5, lines=1,
                                                placeholder="e.g. Record the March bank service fee from the statement")
                        agent_btn = gr.Button("Draft proposal", variant="primary", scale=1)
                    agent_msg = gr.Markdown()
                with gr.Row():
                    show_all = gr.Checkbox(label="Show decided proposals too", value=False)
                    refresh_q = gr.Button("Refresh", size="sm", scale=0)
                queue = gr.Dataframe(headers=QUEUE_HEADERS, value=[], interactive=False, label="Proposals")
                with gr.Row():
                    pid = gr.Number(label="Proposal ID", value=None, precision=0, minimum=1)
                    reviewer = gr.Textbox(label="Reviewer (name or initials)", placeholder="required")
                    note = gr.Textbox(label="Decision note", placeholder="optional")
                vstatus = gr.Markdown()
                detail = gr.JSON(label="Proposal detail")
                with gr.Row():
                    approve_btn = gr.Button("Approve", variant="primary")
                    reject_btn = gr.Button("Reject", variant="stop")
                decision_msg = gr.Markdown()
                with gr.Accordion("Ledger: trial balance (posted entries only)", open=False):
                    tb = gr.Dataframe(headers=TB_HEADERS, value=[], interactive=False)
                with gr.Accordion("New journal entry", open=True):
                    gr.Markdown("Fill in the entry like a journal voucher: one row per account, an amount in "
                                "**Debit** or **Credit**. It goes to the queue above as a pending proposal; "
                                "nothing is posted until a reviewer approves it.", elem_classes="pla-note")
                    with gr.Row(equal_height=True):
                        quick_text = gr.Textbox(
                            label="Quick entry (optional): type it in plain English, then fill the form", scale=5,
                            placeholder="Debit 6100 25.00, Credit 1000 25.00, memo: Monthly service fee, date: 2026-04-28")
                        quick_btn = gr.Button("Fill form from text", scale=1)
                    quick_msg = gr.Markdown()
                    with gr.Row():
                        form_date = gr.DateTime(label="Date", include_time=False, type="string", scale=1)
                        form_memo = gr.Textbox(label="Memo", placeholder="e.g. Monthly bank service fee", scale=2)
                        form_by = gr.Textbox(label="Proposed by", placeholder="your name or initials", scale=1)
                    line_rows, line_inputs = [], []
                    for i in range(MAX_FORM_LINES):
                        with gr.Row(visible=i < 2) as row:
                            first = i == 0
                            acct = gr.Dropdown(label="Account", show_label=first, choices=[], value=None,
                                               allow_custom_value=True, filterable=True, scale=3)
                            dr = gr.Textbox(label="Debit", show_label=first, placeholder="0.00", scale=1)
                            cr = gr.Textbox(label="Credit", show_label=first, placeholder="0.00", scale=1)
                            lm = gr.Textbox(label="Line memo (optional)", show_label=first, scale=2)
                        line_rows.append(row)
                        line_inputs += [acct, dr, cr, lm]
                    line_count = gr.State(2)
                    with gr.Row():
                        add_line_btn = gr.Button("+ Add line", size="sm", scale=0)
                        remove_line_btn = gr.Button("− Remove last line", size="sm", scale=0)
                        totals = gr.Markdown(form.totals_text([]))
                    with gr.Row():
                        form_submit = gr.Button("Add to review queue", variant="primary")
                        form_clear = gr.Button("Clear form")
                    form_msg = gr.Markdown()

                gr.Markdown("**Bulk upload.** One row per journal line with columns `date, memo, account, debit, "
                            "credit` (optional `entry`, `line_memo`). Valid entries are queued as pending "
                            "proposals from `user:bulk-upload`; invalid ones are listed below and not queued.",
                            elem_classes="pla-note")
                with gr.Row():
                    bulk_upload = gr.UploadButton("Upload journal entries (CSV)", file_types=[".csv"],
                                                  file_count="single", variant="primary")
                    gr.DownloadButton("Download example CSV template", value=str(bulk_csv.TEMPLATE_PATH))
                bulk_msg = gr.Markdown()
                bulk_rejected = gr.Dataframe(headers=BULK_HEADERS, value=[], interactive=False, wrap=True,
                                             label="Rejected entries (not queued)", visible=False)

                with gr.Accordion("Advanced: propose from JSON", open=False):
                    manual_json = gr.Code(value=MANUAL_EXAMPLE, language="json", label="Proposed journal entry")
                    manual_by = gr.Textbox(label="Proposed by", placeholder="your name or initials")
                    manual_btn = gr.Button("Add to review queue")
                    manual_msg = gr.Markdown()

            with gr.Tab("Bank reconciliation") as recon_tab:
                gr.Markdown(
                    "The reconciliation agent reads a bank statement and the posted lines of a cash account, "
                    "then proposes matches (exact amount and direction, within "
                    f"{reconciliation.MATCH_WINDOW_DAYS} days) as **pending bank-match proposals** in the Review "
                    "queue. Lines it cannot match are listed as exceptions. Approving a match records it; it "
                    "never creates or changes ledger entries.", elem_classes="pla-note")
                with gr.Row():
                    recon_doc = gr.Dropdown(label="Bank statement", choices=[], scale=3)
                    recon_acct = gr.Dropdown(label="Cash account", choices=[], scale=2)
                    recon_btn = gr.Button("Run matching", variant="primary", scale=1)
                recon_msg = gr.Markdown()
                recon_props = gr.Dataframe(headers=RECON_PROPOSAL_HEADERS, value=[], interactive=False,
                                           label="Match proposals queued for review")
                recon_exc = gr.Dataframe(headers=EXC_HEADERS, value=[], interactive=False, wrap=True,
                                         label="Exceptions: statement lines not matched")
                recon_copy = gr.Markdown()
                recon_out = gr.Dataframe(headers=OUT_HEADERS, value=[], interactive=False,
                                         label="Ledger items in the statement period not on the statement (outstanding)")

            with gr.Tab("Audit trail") as audit_tab:
                gr.Markdown("Append-only and hash-chained. Edits made to the database outside the app are detected "
                            "by **Verify integrity**.", elem_classes="pla-note")
                with gr.Row():
                    verify_btn = gr.Button("Verify integrity", variant="primary", scale=0)
                    refresh_a = gr.Button("Refresh", scale=0)
                verify_msg = gr.Markdown()
                audit_df = gr.Dataframe(headers=AUDIT_HEADERS, value=[], interactive=False, wrap=True)

            with gr.Tab("System") as system_tab:
                sys_md = gr.Markdown(system_md())
                sys_btn = gr.Button("Check again", scale=0)

        # ------------------------------------------------------------- events
        theme_btn.click(None, js=TOGGLE_JS)
        create_btn.click(create_client, [new_name], [client, new_name, client_msg])
        new_name.submit(create_client, [new_name], [client, new_name, client_msg])
        client.change(refresh_all, [client], [chips, docs, chat, sources, queue, tb, audit_df, verify_msg])

        upload_btn.click(upload, [client, files], [upload_msg, docs, chips, audit_df, files])
        retry_btn.click(retry_index, [client], [upload_msg, docs, audit_df])
        rebuild_btn.click(rebuild, [client], [upload_msg, docs, audit_df])

        ask_btn.click(ask, [client, question, chat], [chat, question, sources])
        question.submit(ask, [client, question, chat], [chat, question, sources])
        clear_btn.click(lambda: ([], ""), None, [chat, sources])

        refresh_q.click(lambda c, a: (queue_table(c, a), trial_balance_table(c)), [client, show_all], [queue, tb])
        show_all.change(lambda c, a: queue_table(c, a), [client, show_all], [queue])
        pid.change(load_proposal, [client, pid], [detail, vstatus])
        approve_btn.click(lambda c, p, r, n, a: decide(c, p, r, n, True, a),
                          [client, pid, reviewer, note, show_all], [decision_msg, queue, tb, audit_df])
        reject_btn.click(lambda c, p, r, n, a: decide(c, p, r, n, False, a),
                         [client, pid, reviewer, note, show_all], [decision_msg, queue, tb, audit_df])

        agent_btn.click(draft_with_agent, [client, agent_task, show_all], [agent_msg, queue, audit_df, pid])
        agent_task.submit(draft_with_agent, [client, agent_task, show_all], [agent_msg, queue, audit_df, pid])
        form_outputs = [form_date, form_memo, line_count, *line_rows, *line_inputs]
        add_line_btn.click(lambda c: change_lines(c, +1), [line_count], [line_count, *line_rows, *line_inputs])
        remove_line_btn.click(lambda c: change_lines(c, -1), [line_count], [line_count, *line_rows, *line_inputs])
        for box in line_inputs:
            box.change(live_totals, [line_count, *line_inputs], [totals])
        quick_btn.click(fill_from_text, [quick_text, line_count, *line_inputs], [quick_msg, *form_outputs, totals])
        quick_text.submit(fill_from_text, [quick_text, line_count, *line_inputs], [quick_msg, *form_outputs, totals])
        form_submit.click(submit_form, [client, form_date, form_memo, form_by, line_count, show_all, *line_inputs],
                          [form_msg, queue, audit_df, pid])
        form_clear.click(clear_form, None, [*form_outputs, totals, form_msg])
        client.change(entry_accounts, [client], line_inputs[0::4])
        review_tab.select(entry_accounts, [client], line_inputs[0::4])
        bulk_upload.upload(upload_bulk, [client, bulk_upload, show_all], [bulk_msg, bulk_rejected, queue, audit_df])
        manual_btn.click(propose_manual, [client, manual_json, manual_by, show_all], [manual_msg, queue, audit_df])
        recon_tab.select(recon_choices, [client], [recon_doc, recon_acct])
        client.change(recon_choices, [client], [recon_doc, recon_acct])
        recon_btn.click(run_recon, [client, recon_doc, recon_acct, show_all],
                        [recon_msg, recon_props, recon_exc, recon_out, queue, audit_df])
        recon_exc.select(exception_to_drafter, None, [agent_task, recon_copy])
        review_tab.select(lambda c, a: (queue_table(c, a), trial_balance_table(c)), [client, show_all], [queue, tb])
        audit_tab.select(audit_table, [client], [audit_df])
        system_tab.select(lambda c: (system_md(), status_chips(c)), [client], [sys_md, chips])
        verify_btn.click(verify, [client], [verify_msg])
        refresh_a.click(audit_table, [client], [audit_df])
        sys_btn.click(lambda c: (system_md(), status_chips(c)), [client], [sys_md, chips])

    return demo


def launch_kwargs(services: Services) -> dict:
    s = services.settings
    kwargs = dict(
        server_name=s.host,
        server_port=s.port,
        share=False,
        inbrowser=True,
        theme=build_theme(),
        css=CSS,
        js=HEAD_JS,
        footer_links=[],
        mcp_server=False,
        max_file_size=f"{s.max_upload_mb}mb",
        allowed_paths=[str(bulk_csv.TEMPLATE_PATH.parent)],  # the example CSV template only
        show_error=True,
    )
    if s.ui_password:
        kwargs["auth"] = lambda _user, password: password == s.ui_password
        kwargs["auth_message"] = "Private Ledger AI: enter the password set in PLA_UI_PASSWORD."
    return kwargs
