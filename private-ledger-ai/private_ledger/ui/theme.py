"""Professional, offline-safe theme: system fonts only (no Google Fonts requests)."""

from __future__ import annotations

import gradio as gr

SANS = ["Segoe UI", "system-ui", "-apple-system", "Roboto", "Helvetica Neue", "Arial", "sans-serif"]
MONO = ["Cascadia Mono", "Consolas", "ui-monospace", "SFMono-Regular", "Menlo", "monospace"]


def build_theme() -> gr.themes.Base:
    return gr.themes.Base(
        primary_hue=gr.themes.colors.blue,
        secondary_hue=gr.themes.colors.slate,
        neutral_hue=gr.themes.colors.slate,
        radius_size=gr.themes.sizes.radius_sm,
        font=[gr.themes.Font(f) for f in SANS],
        font_mono=[gr.themes.Font(f) for f in MONO],
    ).set(
        body_background_fill="*neutral_50",
        body_background_fill_dark="*neutral_950",
        block_border_width="1px",
        block_shadow="none",
        button_primary_background_fill="*primary_700",
        button_primary_background_fill_hover="*primary_800",
        button_primary_background_fill_dark="*primary_600",
        button_primary_text_color="white",
    )


CSS = """
.pla-header { display:flex; align-items:center; justify-content:space-between; gap:12px; }
.pla-title h1 { margin:0; font-size:1.45rem; letter-spacing:-0.01em; }
.pla-title p { margin:2px 0 0; opacity:.75; font-size:.9rem; }
.pla-chips { display:flex; flex-wrap:wrap; gap:6px; justify-content:flex-end; }
.pla-chip { font-size:.78rem; padding:3px 9px; border-radius:999px; border:1px solid var(--border-color-primary);
            background: var(--background-fill-secondary); white-space:nowrap; }
.pla-chip.ok::before { content:"\\25CF  "; color:#16a34a; }
.pla-chip.warn::before { content:"\\25CF  "; color:#d97706; }
.pla-chip.bad::before { content:"\\25CF  "; color:#dc2626; }
.pla-clientbar { border:1px solid var(--border-color-primary); border-radius:8px; padding:10px 12px;
                 background: var(--background-fill-primary); }
.pla-note { font-size:.85rem; opacity:.8; }
#pla-theme-btn { max-width: 140px; }
#pla-create-btn { align-self: flex-end; max-height: 44px; margin-bottom: 10px; }
footer { display:none !important; }
"""

# Apply the saved theme on load (default: follow the OS).
HEAD_JS = """
() => {
  const saved = localStorage.getItem('pla-theme');
  if (saved === 'dark') document.body.classList.add('dark');
  if (saved === 'light') document.body.classList.remove('dark');
}
"""

TOGGLE_JS = """
() => {
  const dark = document.body.classList.toggle('dark');
  localStorage.setItem('pla-theme', dark ? 'dark' : 'light');
}
"""
