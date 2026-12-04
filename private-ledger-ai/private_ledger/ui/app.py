"""Gradio UI. Every handler receives the selected client id explicitly."""

from __future__ import annotations

import html
import json
import os
from pathlib import Path

import gradio as gr

from private_ledger.controls import audit, ledger, review_queue
from private_ledger.ingest.loaders import SUPPORTED
from private_ledger.ingest.pipeline import list_documents
from private_ledger.services import Services
from private_ledger.ui.theme import CSS, HEAD_JS, TOGGLE_JS, build_theme
from private_ledger.workspaces import WorkspaceError

DOC_HEADERS = ["ID", "File", "Type", "Pages/rows", "Chunks", "Status", "Uploaded (UTC)", "By", "Notes"]
QUEUE_HEADERS = ["ID", "Created (UTC)", "Source", "Status", "Valid", "Date", "Memo", "Total"]
AUDIT_HEADERS = ["#", "Time (UTC)", "Actor", "Action", "Target", "Details"]
TB_HEADERS = ["Account", "Name", "Type", "Debits", "Credits"]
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
            total = 0
            if validation.get("entry"):
                total = sum(line["debit_cents"] for line in validation["entry"]["lines"])
            out.append([r["id"], _short_ts(r["created_at"]), r["source"], r["status"],
                        "yes" if validation.get("ok") else "NO", payload.get("date", ""),
                        payload.get("memo", ""), _money(total) if total else ""])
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
            "proposed_entry": json.loads(row["payload"]), "rationale": row["rationale"],
            "citations": json.loads(row["citations"]),
            "decided_by": row["decided_by"], "decided_at": row["decided_at"], "note": row["decision_note"],
        }
        if validation.get("ok"):
            vmsg = "✅ Passes deterministic validation (re-checked again at approval)."
        else:
            vmsg = "❌ Fails validation. It cannot be approved:\n" + "\n".join(
                f"- `{e['code']}` {e.get('where', '')}: {e['message']}" for e in validation.get("errors", []))
        return detail, vmsg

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
        if d.status == "approved":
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
                    approve_btn = gr.Button("Approve & post", variant="primary")
                    reject_btn = gr.Button("Reject", variant="stop")
                decision_msg = gr.Markdown()
                with gr.Accordion("Ledger: trial balance (posted entries only)", open=False):
                    tb = gr.Dataframe(headers=TB_HEADERS, value=[], interactive=False)
                with gr.Accordion("Propose an entry manually (e.g. adjusting entries)", open=False):
                    gr.Markdown("Manual proposals go through exactly the same queue, validator and approval as "
                                "agent proposals. Amounts are strings; accounts must exist in the client's chart.",
                                elem_classes="pla-note")
                    manual_json = gr.Code(value=MANUAL_EXAMPLE, language="json", label="Proposed journal entry")
                    manual_by = gr.Textbox(label="Proposed by", placeholder="your name or initials")
                    manual_btn = gr.Button("Add to review queue")
                    manual_msg = gr.Markdown()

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
        manual_btn.click(propose_manual, [client, manual_json, manual_by, show_all], [manual_msg, queue, audit_df])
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
        allowed_paths=[],
        show_error=True,
    )
    if s.ui_password:
        kwargs["auth"] = lambda _user, password: password == s.ui_password
        kwargs["auth_message"] = "Private Ledger AI: enter the password set in PLA_UI_PASSWORD."
    return kwargs
