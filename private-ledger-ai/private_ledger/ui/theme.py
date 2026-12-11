"""Visual system for Private Ledger AI.

Design principles (accounting software, not a demo):
* restrained neutral surfaces, one brand blue, and colour used only for meaning
  (success / warning / danger / info), with WCAG-AA contrast in both modes;
* a clear type scale (page title 22, section 17, body 15, meta 13 px) on the
  operating system's own fonts, so nothing is fetched from the internet;
* 4-px spacing rhythm, 8-px radii, 1-px hairlines, no decorative shadows.

Every colour is a CSS custom property defined for light (:root) and dark
(.dark), so both modes are designed rather than inverted.
"""

from __future__ import annotations

import gradio as gr

SANS = ["Segoe UI", "system-ui", "-apple-system", "Roboto", "Helvetica Neue", "Arial", "sans-serif"]
MONO = ["Cascadia Mono", "Consolas", "ui-monospace", "SFMono-Regular", "Menlo", "monospace"]

# Light / dark palette. Kept here so CSS and the Gradio theme use the same values.
LIGHT = {
    "bg": "#f4f6f8", "surface": "#ffffff", "surface-2": "#f8fafc", "border": "#dde3ea", "border-strong": "#c4ccd6",
    "text": "#17212d", "text-2": "#4b5767", "text-3": "#6b7684",
    "brand": "#1f4f8f", "brand-hover": "#183f73", "brand-soft": "#e8f0fb", "brand-ink": "#ffffff",
    "fill": "#1f4f8f", "fill-hover": "#183f73", "link": "#1d4f91", "focus": "#2563eb", "tab-active": "#1f4f8f",
    "header": "#14273f", "header-ink": "#ffffff", "header-ink-2": "#b9c6d8",
    "success": "#13723b", "success-bg": "#ecf8f0", "success-bd": "#9fd8b4",
    "warning": "#8a4b00", "warning-bg": "#fff7e6", "warning-bd": "#f1cf8b",
    "danger": "#b42318", "danger-bg": "#fdf1f0", "danger-bd": "#f2b8b2",
    "info": "#2f4058", "info-bg": "#f1f4f8", "info-bd": "#cfd8e3",
}
DARK = {
    "bg": "#0d131b", "surface": "#141c26", "surface-2": "#1a2330", "border": "#283444", "border-strong": "#384658",
    "text": "#e7ecf2", "text-2": "#aeb9c7", "text-3": "#8592a3",
    "brand": "#6ea5e8", "brand-hover": "#8dbaf0", "brand-soft": "#16283f", "brand-ink": "#ffffff",
    # filled buttons stay a deep blue so white text keeps AA contrast; links and accents use a lighter tone
    "fill": "#2b63a8", "fill-hover": "#3672bd", "link": "#8dbaf0", "focus": "#93c5fd", "tab-active": "#8dbaf0",
    "header": "#0a1420", "header-ink": "#f3f6fa", "header-ink-2": "#93a4ba",
    "success": "#6fd39a", "success-bg": "#0f2519", "success-bd": "#1f5636",
    "warning": "#f3c56b", "warning-bg": "#2a2010", "warning-bd": "#6a4f14",
    "danger": "#f6a097", "danger-bg": "#2c1412", "danger-bd": "#7c2c24",
    "info": "#c6d0dc", "info-bg": "#18212d", "info-bd": "#2e3b4c",
}


def _vars(palette: dict) -> str:
    return "".join(f"--pla-{k}:{v};" for k, v in palette.items())


def build_theme() -> gr.themes.Base:
    L, D = LIGHT, DARK
    return gr.themes.Base(
        primary_hue=gr.themes.colors.blue,
        secondary_hue=gr.themes.colors.slate,
        neutral_hue=gr.themes.colors.slate,
        radius_size=gr.themes.sizes.radius_md,
        text_size=gr.themes.sizes.text_md,
        spacing_size=gr.themes.sizes.spacing_md,
        font=[gr.themes.Font(f) for f in SANS],
        font_mono=[gr.themes.Font(f) for f in MONO],
    ).set(
        body_background_fill=L["bg"], body_background_fill_dark=D["bg"],
        body_text_color=L["text"], body_text_color_dark=D["text"],
        body_text_color_subdued=L["text-2"], body_text_color_subdued_dark=D["text-2"],
        background_fill_primary=L["surface"], background_fill_primary_dark=D["surface"],
        background_fill_secondary=L["surface-2"], background_fill_secondary_dark=D["surface-2"],
        block_background_fill=L["surface"], block_background_fill_dark=D["surface"],
        block_border_color=L["border"], block_border_color_dark=D["border"],
        block_border_width="1px", block_shadow="none", block_shadow_dark="none",
        block_label_text_color=L["text-2"], block_label_text_color_dark=D["text-2"],
        block_title_text_color=L["text"], block_title_text_color_dark=D["text"],
        border_color_primary=L["border"], border_color_primary_dark=D["border"],
        input_background_fill=L["surface"], input_background_fill_dark=D["surface-2"],
        input_border_color=L["border-strong"], input_border_color_dark=D["border-strong"],
        input_border_color_focus=L["brand"], input_border_color_focus_dark=D["brand"],
        input_border_width="1px", input_shadow="none", input_shadow_focus=f"0 0 0 3px {L['brand-soft']}",
        input_shadow_focus_dark=f"0 0 0 3px {D['brand-soft']}",
        button_primary_background_fill=L["fill"], button_primary_background_fill_dark=D["fill"],
        button_primary_background_fill_hover=L["fill-hover"], button_primary_background_fill_hover_dark=D["fill-hover"],
        button_primary_text_color=L["brand-ink"], button_primary_text_color_dark=D["brand-ink"],
        button_primary_border_color=L["fill"], button_primary_border_color_dark=D["fill"],
        button_secondary_background_fill=L["surface"], button_secondary_background_fill_dark=D["surface-2"],
        button_secondary_background_fill_hover=L["surface-2"], button_secondary_background_fill_hover_dark=D["border"],
        button_secondary_text_color=L["text"], button_secondary_text_color_dark=D["text"],
        button_secondary_border_color=L["border-strong"], button_secondary_border_color_dark=D["border-strong"],
        button_cancel_background_fill=L["surface"], button_cancel_background_fill_dark=D["surface-2"],
        button_cancel_background_fill_hover=L["danger-bg"], button_cancel_background_fill_hover_dark=D["danger-bg"],
        button_cancel_text_color=L["danger"], button_cancel_text_color_dark=D["danger"],
        button_cancel_border_color=L["danger-bd"], button_cancel_border_color_dark=D["danger-bd"],
        button_large_text_weight="600", button_small_text_weight="500",
        # the spacing scale (4 / 8 / 12 / 16 / 24 / 32) at the theme level too, so Gradio's own blocks agree
        layout_gap="16px", block_padding="12px 16px", input_padding="9px 12px",
        button_large_padding="8px 24px", button_medium_padding="8px 16px", button_small_padding="4px 12px",
        checkbox_label_padding="8px 12px", block_label_padding="4px 8px",
        table_border_color=L["border"], table_border_color_dark=D["border"],
        table_even_background_fill=L["surface"], table_even_background_fill_dark=D["surface"],
        table_odd_background_fill=L["surface-2"], table_odd_background_fill_dark=D["surface-2"],
        checkbox_label_background_fill_selected=L["brand-soft"],
        checkbox_label_background_fill_selected_dark=D["brand-soft"],
        link_text_color=L["link"], link_text_color_dark=D["link"],
    )


CSS = (
    ":root{" + _vars(LIGHT) + "}"
    ".dark{" + _vars(DARK) + "}"
    + """
.gradio-container { width: 100% !important; max-width: 1320px !important; margin: 0 auto !important; }
.gradio-container .main, .gradio-container main.contain, .gradio-container .wrap { width: 100% !important; }
body, .gradio-container { font-size: 15px; }
footer { display: none !important; }

.pla-pill.sample { background: #f59e0b !important; color: #1f2937 !important; border-color: #f59e0b !important;
  font-weight: 700; }
.pla-pill.sample * { color: #1f2937 !important; }
.pla-pill.sample .dot { background: #1f2937 !important; }

/* ---------- navigation links and one-click actions (one look everywhere, light and dark) ---------- */
a.pla-link, a[href^="#nav:"]:not(.pla-act):not([href^="#nav:act:"]) {
  color: var(--pla-brand) !important; text-decoration: underline dotted; text-underline-offset: 3px;
  cursor: pointer; font-weight: 500; }
a.pla-link:hover, a[href^="#nav:"]:not(.pla-act):not([href^="#nav:act:"]):hover { text-decoration: underline solid; }
a.pla-link::after, a[href^="#nav:"]:not(.pla-act):not([href^="#nav:act:"])::after {
  content: "↗"; font-size: 0.75em; margin-left: 2px; opacity: .65; }
a.pla-act, a[href^="#nav:act:"] { display: inline-block; padding: 2px 10px; margin: 2px 4px 2px 0; border-radius: 6px;
  border: 1px solid var(--pla-brand); color: var(--pla-brand) !important; background: var(--pla-brand-soft);
  font-weight: 600; font-size: 13px; text-decoration: none !important; cursor: pointer; white-space: nowrap; }
a.pla-act::before, a[href^="#nav:act:"]::before { content: "+ "; }
a.pla-act:hover, a[href^="#nav:act:"]:hover { background: var(--pla-brand); color: var(--pla-brand-ink) !important; }
a.pla-act-busy { opacity: .55; pointer-events: none; }
#pla-nav-bus { display: none !important; }

/* ---------- archive confirmation and archived clients ---------- */
.pla-dialog { border: 2px solid var(--pla-warning-bd) !important; border-radius: 12px !important;
  background: var(--pla-surface) !important; padding: 14px 16px !important; margin: 8px 0 !important; }
.pla-archive-name, .pla-archived-name { overflow-wrap: anywhere; word-break: break-word; }
.pla-archived-name { font-weight: 650; font-size: 15.5px; }
.pla-archived-row { border-bottom: 1px solid var(--pla-border); padding: 6px 0; align-items: center; }
.pla-archived-text { min-width: 0; }

/* ---------- collapsed help ("How this works") ---------- */
.pla-tip { margin: 4px 0 10px; font-size: 13.5px; color: var(--pla-text-2, inherit); }
.pla-tip summary { cursor: pointer; font-weight: 600; width: fit-content; }
.pla-tip summary::marker { color: var(--pla-accent, currentColor); }
.pla-tip > div { margin: 6px 0 0 18px; line-height: 1.5; max-width: 980px; }

/* ---------- agent results ---------- */
.pla-draft { border: 1px solid var(--pla-border); border-radius: 10px; padding: 10px 14px; margin: 8px 0;
  background: var(--pla-surface, transparent); }
.pla-draft ul { margin: 6px 0 0 18px; padding: 0; font-size: 13.5px; }
.pla-ev { display: inline-block; margin-left: 8px; padding: 1px 9px; border-radius: 999px; font-size: 12px;
  font-weight: 600; border: 1px solid currentColor; }
.pla-ev-good { color: #15803d; } .pla-ev-attn { color: #b45309; } .pla-ev-bad { color: #b91c1c; }
.dark .pla-ev-good { color: #4ade80; } .dark .pla-ev-attn { color: #fbbf24; } .dark .pla-ev-bad { color: #f87171; }

/* ---------- header (sticky) ----------
   Gradio gives .gradio-container overflow:hidden, which makes it the scroll container for
   position:sticky (so the header never stuck). overflow:clip clips the same way without
   creating a scroll container. The sticky element is the header's own block, whose parent
   column spans the whole page. A solid page-coloured band hides content scrolling beneath. */
.gradio-container { overflow: clip !important; }
#pla-header-block { position: sticky !important; top: 0; z-index: 45;  /* labels use 40, popups 50+ */
  background: var(--body-background-fill); padding-top: 6px; padding-bottom: 6px; }
.pla-header { background: var(--pla-header); color: var(--pla-header-ink);
  border-radius: 10px; padding: 12px 18px; display: flex; align-items: center; gap: 18px; flex-wrap: wrap; }
.pla-header, .pla-header * { color: var(--pla-header-ink) !important; }
.dark .pla-header { border: 1px solid var(--pla-border); }
.pla-brand { display: flex; flex-direction: column; min-width: 190px; }
.pla-brand b { font-size: 18px; letter-spacing: -0.01em; }
.pla-brand span { font-size: 12px; color: var(--pla-header-ink-2) !important; }
.pla-header-client { flex: 1; min-width: 240px; }
.pla-header-client .lbl { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: var(--pla-header-ink-2) !important; }
.pla-header-client .name { font-size: 20px; font-weight: 650; line-height: 1.2; }
.pla-header-client .name.none { color: var(--pla-header-ink-2) !important; font-weight: 500; font-size: 16px; }
.pla-pills { display: flex; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }
.pla-pill { font-size: 12.5px; padding: 4px 10px; border-radius: 999px; border: 1px solid rgba(255,255,255,.22);
  color: var(--pla-header-ink); background: rgba(255,255,255,.06); white-space: nowrap; }
.pla-pill .dot { display: inline-block; width: 7px; height: 7px; border-radius: 50%; margin-right: 6px; vertical-align: 1px; }
.pla-pill.ok .dot { background: #4ade80; } .pla-pill.warn .dot { background: #fbbf24; }
.pla-pill.bad .dot { background: #f87171; } .pla-pill.lock .dot { background: #93c5fd; }
.pla-pill.open .dot { background: #cbd5e1; }
#pla-theme-btn { max-width: 120px; min-width: 96px; }

/* ---------- workspace bar ---------- */
.pla-bar { border: 1px solid var(--pla-border); border-radius: 10px; background: var(--pla-surface); padding: 6px 10px;
  align-items: flex-end !important; }
.pla-bar button { margin-bottom: 4px; }
.pla-compact { max-width: 220px; }
.pla-actionrow { align-items: flex-end !important; }
.pla-actionrow > button { margin-bottom: 4px; }
.pla-nextrow { align-items: center !important; }

/* ---------- type ---------- */
.pla-page-title { font-size: 22px; font-weight: 650; margin: 6px 0 2px; color: var(--pla-text); letter-spacing: -0.01em; }
.pla-page-sub { font-size: 14px; color: var(--pla-text-2); margin: 0 0 6px; }
.pla-section { font-size: 17px; font-weight: 600; margin: 14px 0 4px; color: var(--pla-text); }
.pla-section .count { font-weight: 500; color: var(--pla-text-3); font-size: 14px; margin-left: 6px; }
.pla-help, .pla-help p { font-size: 13.5px; color: var(--pla-text-2) !important; }
.pla-mono { font-family: Consolas, ui-monospace, monospace; }

/* ---------- account discrepancy investigation ---------- */
.pla-inv { border: 1px solid var(--pla-border); border-radius: 12px; background: var(--pla-surface); padding: 14px 16px;
  margin: 8px 0; }
.pla-inv .k { font-size: 12px; text-transform: uppercase; letter-spacing: .05em; color: var(--pla-text-3); margin-bottom: 4px; }
.pla-inv-head .h { font-size: 17px; font-weight: 650; color: var(--pla-text); line-height: 1.35; }
.pla-inv-note { font-size: 13.5px; color: var(--pla-text-2); margin-top: 4px; }
.pla-inv-step { border: 2px solid var(--pla-brand); border-radius: 10px; background: var(--pla-brand-soft);
  padding: 10px 14px; margin: 12px 0; font-size: 15px; }
.pla-inv-step.manual { border-color: var(--pla-warning-bd); background: var(--pla-warning-bg); }
.pla-inv-step.none { border-color: var(--pla-border); background: var(--pla-surface-2); }
.pla-inv-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; margin: 6px 0 10px; }
@media (max-width: 1000px) { .pla-inv-grid { grid-template-columns: 1fr; } }
.pla-inv-box { border: 1px solid var(--pla-border); border-radius: 10px; padding: 10px 12px; font-size: 14px; }
.pla-inv-box tr.tot td { font-weight: 650; border-top: 2px solid var(--pla-border-strong); }
.pla-inv-box tr.bad td { color: var(--pla-danger); }
.pla-inv-big { font-size: 24px; font-weight: 650; font-variant-numeric: tabular-nums; }
.pla-inv-dim { font-size: 13px; color: var(--pla-text-2); }
.pla-inv-none { color: var(--pla-text-2); }
.pla-inv-causes { margin: 6px 0 10px 0; padding: 0; list-style: none; }
.pla-inv-cause { border: 1px solid var(--pla-border); border-left-width: 4px; border-radius: 8px; padding: 8px 12px;
  margin: 6px 0; }
.pla-inv-cause.high { border-left-color: var(--pla-danger); }
.pla-inv-cause.medium { border-left-color: var(--pla-warning-bd); }
.pla-inv-cause.low { border-left-color: var(--pla-border-strong); }
.pla-inv-cause .t { font-weight: 650; } .pla-inv-cause .why, .pla-inv-cause .refs, .pla-inv-cause .fix { margin-top: 3px; font-size: 14px; }
.pla-inv-conf { display: inline-block; font-size: 11.5px; font-weight: 700; padding: 1px 8px; border-radius: 999px;
  margin-right: 4px; border: 1px solid var(--pla-border-strong); color: var(--pla-text-2); }
.pla-inv-conf.high { color: var(--pla-danger); border-color: var(--pla-danger-bd); background: var(--pla-danger-bg); }
.pla-inv-conf.medium { color: var(--pla-warning); border-color: var(--pla-warning-bd); background: var(--pla-warning-bg); }
.pla-inv-focus { font-size: 12px; font-weight: 600; color: var(--pla-brand); margin-left: 6px; }
.pla-inv-gaps li { color: var(--pla-warning); }
.pla-inv-sources { font-size: 14px; line-height: 1.8; }

/* ---------- banners (messages next to the control that caused them) ---------- */
.pla-banner { border: 1px solid; border-left-width: 4px; border-radius: 8px; padding: 10px 14px; margin: 6px 0;
  font-size: 14.5px; line-height: 1.45; }
.pla-banner .t { font-weight: 650; display: block; margin-bottom: 2px; }
.pla-banner ul { margin: 4px 0 0 18px; padding: 0; } .pla-banner li { margin: 2px 0; }
.pla-banner.success { color: var(--pla-success); background: var(--pla-success-bg); border-color: var(--pla-success-bd); }
.pla-banner.warning { color: var(--pla-warning); background: var(--pla-warning-bg); border-color: var(--pla-warning-bd); }
.pla-banner.danger  { color: var(--pla-danger);  background: var(--pla-danger-bg);  border-color: var(--pla-danger-bd); }
.pla-banner.info    { color: var(--pla-info);    background: var(--pla-info-bg);    border-color: var(--pla-info-bd); }
.pla-banner .body { color: var(--pla-text); }
.pla-banner code { font-size: 13px; }

/* ---------- empty states ---------- */
.pla-empty { border: 1px dashed var(--pla-border-strong); border-radius: 10px; padding: 22px; text-align: center;
  background: var(--pla-surface); color: var(--pla-text-2); }
.pla-empty .t { font-size: 16px; font-weight: 600; color: var(--pla-text); margin-bottom: 4px; }
.pla-empty .next { margin-top: 8px; font-size: 14px; }

/* ---------- dashboard ---------- */
.pla-kpis { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 10px; margin: 6px 0 4px; }
@media (max-width: 1000px) { .pla-kpis { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.pla-attn { border: 1px solid var(--pla-border); border-radius: 10px; background: var(--pla-surface); padding: 12px 16px; margin: 10px 0; }
.pla-attn.hot { border-color: var(--pla-warning-bd); background: var(--pla-warning-bg); }
.pla-attn .t { font-weight: 650; margin-bottom: 4px; } .pla-attn ul { margin: 4px 0 4px 20px; }
.pla-attn .run { font-size: 13px; color: var(--pla-text-2); margin-top: 6px; }
.pla-impact { font-size: 13px; color: var(--pla-text-2); }
.pla-closepack ol { margin: 6px 0 10px 20px; } .pla-closepack li { margin: 3px 0; }
.pla-cash { width: 100%; border-collapse: collapse; font-size: 14px; margin: 4px 0 6px; }
.pla-cash th, .pla-cash td { border-bottom: 1px solid var(--pla-border); padding: 5px 8px; text-align: left; }
.pla-cash td.n, .pla-cash th:not(:first-child) { text-align: right; font-variant-numeric: tabular-nums; }
.pla-kpi { border: 1px solid var(--pla-border); border-radius: 10px; background: var(--pla-surface); padding: 12px 14px; }
.pla-kpi .k { font-size: 12px; text-transform: uppercase; letter-spacing: .05em; color: var(--pla-text-3); }
.pla-kpi .v { font-size: 24px; font-weight: 650; color: var(--pla-text); margin-top: 2px; line-height: 1.2; }
.pla-kpi .s { font-size: 13px; color: var(--pla-text-2); margin-top: 2px; }
.pla-kpi.attn { border-color: var(--pla-warning-bd); background: var(--pla-warning-bg); }
.pla-kpi.attn .v { color: var(--pla-warning); }
.pla-kpi.good .v { color: var(--pla-success); } .pla-kpi.bad { border-color: var(--pla-danger-bd); }
.pla-kpi.bad .v { color: var(--pla-danger); }
.pla-activity { list-style: none; margin: 0; padding: 0; border: 1px solid var(--pla-border); border-radius: 10px;
  background: var(--pla-surface); }
.pla-activity li { padding: 8px 14px; border-top: 1px solid var(--pla-border); font-size: 14px; display: grid;
  grid-template-columns: 170px 240px 1fr; gap: 12px; }
.pla-activity li:first-child { border-top: 0; }
.pla-activity .when { color: var(--pla-text-3); font-size: 13px; font-variant-numeric: tabular-nums; }
.pla-activity .who { color: var(--pla-text-2); }

/* ---------- journal voucher ---------- */
.pla-balance { font-size: 17px; font-weight: 650; padding: 12px 16px; border-radius: 8px; border: 2px solid;
  font-variant-numeric: tabular-nums; }
.pla-balance-balanced { color: var(--pla-success); background: var(--pla-success-bg); border-color: var(--pla-success); }
.pla-balance-unbalanced, .pla-balance-invalid { color: var(--pla-danger); background: var(--pla-danger-bg); border-color: var(--pla-danger); }
.pla-balance-empty { color: var(--pla-text-3); background: var(--pla-surface-2); border-color: var(--pla-border); font-weight: 500; }
.pla-voucher-head { font-size: 12px; text-transform: uppercase; letter-spacing: .05em; color: var(--pla-text-3); }
.pla-lines .form { border: 0 !important; }
.pla-issues ul { margin-top: 2px; }

/* ---------- review ---------- */
.pla-workload { display: flex; gap: 10px; flex-wrap: wrap; margin: 4px 0; }
.pla-count { border: 1px solid var(--pla-border); background: var(--pla-surface); border-radius: 8px; padding: 6px 12px;
  font-size: 14px; color: var(--pla-text-2); }
.pla-count b { color: var(--pla-text); font-size: 18px; margin-right: 6px; font-variant-numeric: tabular-nums; }
.pla-count.attn { border-color: var(--pla-warning-bd); background: var(--pla-warning-bg); }
.pla-count.attn b { color: var(--pla-warning); }
.pla-summary { border: 1px solid var(--pla-border); border-radius: 10px; padding: 6px 18px 12px; background: var(--pla-surface); }
.pla-summary table { font-variant-numeric: tabular-nums; }
.pla-summary h3 { margin-top: 10px !important; }
.pla-decision { border: 1px solid var(--pla-border-strong); border-radius: 10px; padding: 8px 12px; background: var(--pla-surface-2); }

/* ---------- reconciliation summary ---------- */
.pla-recon { border: 1px solid var(--pla-border-strong); border-radius: 10px; background: var(--pla-surface);
  padding: 14px 18px; margin: 8px 0; }
.pla-recon .head { display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; margin-bottom: 8px; }
.pla-recon .head .t { font-size: 16px; font-weight: 650; color: var(--pla-text); }
.pla-recon .head .c { font-size: 14px; color: var(--pla-text-2); }
.pla-recon table { width: 100%; max-width: 760px; border-collapse: collapse; font-variant-numeric: tabular-nums; }
.pla-recon table, .pla-recon tr, .pla-recon td, .pla-recon tbody { border: 0 !important; background: transparent !important; }
.pla-recon td { padding: 5px 4px; color: var(--pla-text); font-size: 14.5px; }
.pla-recon td.amt { text-align: right; white-space: nowrap; }
.pla-recon tr.em td { font-weight: 650; border-top: 1px solid var(--pla-border-strong) !important; }

/* ---------- tables ---------- */
.table-wrap table th, table thead th { font-weight: 600 !important; }
.pla-num { font-variant-numeric: tabular-nums; }

/* subordinate actions look quieter than the primary one */
button.secondary.pla-quiet, .pla-quiet button { opacity: .92; }

/* =====================================================================================
   Polish layer (v1.1): one spacing scale, one type scale, one application chrome,
   visible keyboard focus everywhere, calmer tables. Later rules win over the above.
   Spacing: 4 · 8 · 12 · 16 · 24 · 32 px.   Type: 22 / 17 / 15 / 14 / 13 / 12 px.
   ===================================================================================== */
:root, .dark { --pla-s1: 4px; --pla-s2: 8px; --pla-s3: 12px; --pla-s4: 16px; --pla-s5: 24px; --pla-s6: 32px; }
.gradio-container { --layout-gap: 12px; }

/* Empty message areas take no space until they have something to say (they still show a
   spinner while their operation runs, because the status tracker is then not hidden). */
.block:has(> .html-container > .prose:empty):has(> [data-testid="status-tracker"].hide) { display: none !important; }

/* ---------- application chrome: header + workspace bar + tabs read as one unit ---------- */
#pla-header-block { padding-bottom: 0 !important; margin-bottom: 0 !important; }
#pla-header-block .html-container, #pla-header-block .prose { padding: 0 !important; margin: 0 !important; }
.pla-header { border-radius: 12px 12px 0 0; padding: 10px 18px; min-height: 58px; }
.pla-bar { border-radius: 0 0 12px 12px !important; border-top: 0 !important; margin-top: calc(-1 * var(--layout-gap)) !important;
  padding: 6px 12px 8px !important; background: var(--pla-surface) !important; box-shadow: 0 1px 0 var(--pla-border); }
.dark .pla-bar { background: var(--pla-surface) !important; border-color: var(--pla-border) !important; }
.pla-bar > .block, .pla-bar .form { border: 0 !important; box-shadow: none !important; background: transparent !important; }
.pla-bar button { margin-bottom: 2px; white-space: nowrap; }
.pla-bar label span[data-testid="block-info"] { font-size: 12px !important; text-transform: uppercase; letter-spacing: .05em;
  color: var(--pla-text-3) !important; }
#pla-theme-btn { max-width: 140px; }

/* tab bar */
.tab-wrapper { margin-bottom: var(--pla-s2); }
.tab-container button[role="tab"] { font-size: 14.5px; font-weight: 500; padding: 10px 14px !important; color: var(--pla-text-2) !important;
  border-radius: 6px 6px 0 0; }
.tab-container button[role="tab"]:hover { color: var(--pla-text) !important; background: var(--pla-surface-2); }
.tab-container button[role="tab"][aria-selected="true"] { color: var(--pla-tab-active) !important; font-weight: 650; }
.tab-container button[role="tab"][aria-selected="true"]::after { background: var(--pla-tab-active) !important; height: 3px !important; }
/* sub-tabs are quieter than the main tabs */
.tabs .tabs .tab-container button[role="tab"] { font-size: 14px; padding: 8px 12px !important; }

/* ---------- keyboard focus: always visible, same ring everywhere ---------- */
button:focus-visible, [role="tab"]:focus-visible, a:focus-visible, summary:focus-visible, [tabindex]:focus-visible,
input[type="checkbox"]:focus-visible, input[type="radio"]:focus-visible, select:focus-visible {
  outline: 2px solid var(--pla-focus) !important; outline-offset: 2px !important; border-radius: 6px; }
input:focus-visible, textarea:focus-visible { outline: 2px solid var(--pla-focus) !important; outline-offset: 0 !important; }
label:has(input[type="radio"]:focus-visible), label:has(input[type="checkbox"]:focus-visible) {
  outline: 2px solid var(--pla-focus); outline-offset: 2px; border-radius: 6px; }
td:focus-visible, th:focus-visible { outline: 2px solid var(--pla-focus) !important; outline-offset: -2px !important; }
a.pla-link:focus-visible, a.pla-act:focus-visible { outline: 2px solid var(--pla-focus) !important; outline-offset: 2px; }
.pla-skip { position: absolute; left: -9999px; top: 8px; z-index: 60; background: var(--pla-surface); color: var(--pla-text);
  padding: 8px 14px; border: 2px solid var(--pla-focus); border-radius: 8px; }
.pla-skip:focus { left: 16px; }

/* ---------- links, actions and pills in both modes ---------- */
a.pla-link, a[href^="#nav:"]:not(.pla-act):not([href^="#nav:act:"]) { color: var(--pla-link) !important; }
a.pla-act, a[href^="#nav:act:"] { color: var(--pla-link) !important; border-color: var(--pla-link); }
a.pla-act:hover, a[href^="#nav:act:"]:hover { background: var(--pla-fill); border-color: var(--pla-fill); color: #fff !important; }
.pla-ev-good { color: var(--pla-success) !important; } .pla-ev-attn { color: var(--pla-warning) !important; }
.pla-ev-bad { color: var(--pla-danger) !important; }
.dark .pla-pill { border-color: var(--pla-border-strong); background: var(--pla-surface-2); }
.dark .pla-pill.sample { background: #f59e0b !important; border-color: #f59e0b !important; }

/* ---------- rhythm: titles, sections, help, banners ---------- */
.pla-page-title { font-size: 22px; margin: var(--pla-s2) 0 var(--pla-s1); line-height: 1.25; }
.pla-page-sub { font-size: 14px; margin: 0 0 var(--pla-s2); max-width: 980px; line-height: 1.45; }
.pla-section { font-size: 17px; margin: var(--pla-s4) 0 var(--pla-s2); line-height: 1.3; }
.pla-help, .pla-help p { line-height: 1.5; max-width: 1100px; }
.pla-banner { margin: var(--pla-s2) 0; }
.pla-empty { padding: var(--pla-s5) var(--pla-s4); }
.pla-empty .next b { color: var(--pla-text); }

/* ---------- tables: denser, calmer, numbers aligned ---------- */
table td, table th { font-size: 13.5px !important; }
/* data tables use the interface font (not a code font) with aligned figures; Gradio 6 draws rows as
   div.virtual-row > div.body-cell (and sets a code font on them), older tables as td */
.virtual-table-viewport .virtual-row, .virtual-table-viewport .virtual-row *, .virtual-table-viewport .body-cell * {
  font-family: "Segoe UI", system-ui, -apple-system, Roboto, "Helvetica Neue", Arial, sans-serif !important;
  font-variant-numeric: tabular-nums; }
/* data tables use the interface font (not a code font) with aligned figures */
.virtual-table-viewport td, .virtual-table-viewport th, .table-wrap td, .table-wrap th,
.virtual-table-viewport td *, .table-wrap td * { font-family: var(--font) !important; font-variant-numeric: tabular-nums; }
.table-wrap td .cell-wrap, .virtual-table-viewport td .cell-wrap { padding: 5px 8px !important; line-height: 1.4; }
.table-wrap th, .virtual-table-viewport th { background: var(--pla-surface-2) !important; color: var(--pla-text-2) !important;
  font-size: 12.5px !important; font-weight: 650 !important; }
/* header words never split in the middle ("Amou / nt"): a column is at least as wide as its longest word */
.table-wrap th *, .virtual-table-viewport th * { word-break: keep-all !important; overflow-wrap: normal !important;
  hyphens: none !important; }
.table-wrap tr:hover td, .virtual-table-viewport tbody tr:hover td { background: var(--pla-brand-soft) !important; }

/* ---------- first screen ---------- */
.pla-start { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--pla-s3); margin: var(--pla-s3) 0; }
@media (max-width: 1000px) { .pla-start { grid-template-columns: 1fr; } }
.pla-start-card { border: 1px solid var(--pla-border); border-radius: 12px; background: var(--pla-surface); padding: var(--pla-s4); }
.pla-start-card .n { font-size: 12px; font-weight: 700; letter-spacing: .06em; text-transform: uppercase; color: var(--pla-text-3); }
.pla-start-card .t { font-size: 17px; font-weight: 650; color: var(--pla-text); margin: var(--pla-s1) 0; }
.pla-start-card .d { font-size: 14px; color: var(--pla-text-2); line-height: 1.5; }
.pla-start-card ul { margin: var(--pla-s2) 0 0 18px; padding: 0; font-size: 14px; color: var(--pla-text-2); }
.pla-start-card.will li::marker { color: var(--pla-success); }
.pla-startcol .pla-start-card { border: 0; padding: 0 0 var(--pla-s2); background: transparent; }
.pla-startcol > .block, .pla-startcol .form { border: 0 !important; box-shadow: none !important; padding-left: 0 !important;
  padding-right: 0 !important; background: transparent !important; }
.pla-startrow { gap: var(--pla-s3) !important; }
.pla-nextrow > button { padding-left: 20px; padding-right: 20px; }
.pla-startcol { border: 1px solid var(--pla-border) !important; border-radius: 12px !important; background: var(--pla-surface) !important;
  padding: var(--pla-s3) var(--pla-s4) !important; }

/* ---------- what's new / about ---------- */
.pla-new { border: 1px solid var(--pla-info-bd); border-left: 4px solid var(--pla-link); border-radius: 10px; background: var(--pla-surface);
  padding: var(--pla-s3) var(--pla-s4); }
.pla-new .t { font-weight: 650; color: var(--pla-text); } .pla-new ul { margin: var(--pla-s1) 0 0 18px; padding: 0; }
.pla-new li { font-size: 14px; color: var(--pla-text-2); margin: 2px 0; }
.pla-newrow { align-items: center !important; gap: var(--pla-s3) !important; }
.pla-about { display: flex; gap: var(--pla-s4); align-items: center; border: 1px solid var(--pla-border); border-radius: 12px;
  background: var(--pla-surface); padding: var(--pla-s4); }
.pla-about img { width: 56px; height: 56px; border-radius: 12px; }
.pla-about .t { font-size: 20px; font-weight: 650; color: var(--pla-text); }
.pla-about .v { font-size: 13px; color: var(--pla-text-3); font-variant-numeric: tabular-nums; }
.pla-about .d { font-size: 14.5px; color: var(--pla-text-2); margin-top: 2px; }
.pla-about .local { display: inline-block; margin-top: var(--pla-s2); font-size: 13px; font-weight: 600; color: var(--pla-success);
  border: 1px solid var(--pla-success-bd); background: var(--pla-success-bg); border-radius: 999px; padding: 2px 10px; }
.pla-kv { width: 100%; border-collapse: collapse; font-size: 14px; margin-top: var(--pla-s2); }
.pla-kv, .pla-kv tbody, .pla-kv tr, .pla-kv td { border: 0 !important; background: transparent !important; }
/* tables inside cards: hairlines between rows only (the default prose table draws a full grid) */
.pla-cash, .pla-cash tbody, .pla-cash tr, .pla-cash td, .pla-cash th { border-left: 0 !important; border-right: 0 !important;
  border-top: 0 !important; background: transparent !important; }
.pla-cash td, .pla-cash th { border-bottom: 1px solid var(--pla-border) !important; color: var(--pla-text); }
.pla-cash tr.tot td, .pla-inv-box tr.tot td { border-top: 2px solid var(--pla-border-strong) !important; }
.pla-kv td { padding: 6px 8px; border-bottom: 1px solid var(--pla-border) !important; vertical-align: top; color: var(--pla-text); }
.pla-kv td:first-child { color: var(--pla-text-3); width: 210px; }
.pla-kv code { font-size: 13px; overflow-wrap: anywhere; }

/* ---------- buttons: the whole label is always visible ----------
   A button grows to fit its label (wrapping into balanced lines only when the window is narrow), and
   rows of actions wrap onto a second line instead of squeezing their buttons. */
.gradio-container button.lg, .gradio-container button.md, .gradio-container button.sm {
  white-space: normal !important; height: auto !important; min-height: 38px; line-height: 1.25 !important;
  text-wrap: balance; overflow: visible !important; text-overflow: clip !important; padding-top: 7px; padding-bottom: 7px; }
.gradio-container button.sm { min-height: 30px; padding-top: 4px; padding-bottom: 4px; }
.pla-actionrow, .pla-bar, .pla-nextrow { flex-wrap: wrap !important; row-gap: 8px; }
.pla-suggestrow { align-items: center !important; }
.pla-suggestrow .pla-help { max-width: 760px; }

/* ---------- narrower windows (laptops at 125-150 % scaling): every main tab stays visible ---------- */
/* Gradio decides which tabs fit by measuring a hidden copy of the buttons, so the copy gets the same sizes. */
@media (max-width: 1180px) {
  .tab-wrapper .tab-container button { padding: 9px 9px !important; font-size: 13.8px !important; }
  .tabs .tabs .tab-wrapper .tab-container button { padding: 7px 8px !important; font-size: 13.5px !important; }
  .gradio-container { padding-left: 10px !important; padding-right: 10px !important; }
}
@media (max-width: 980px) {
  .tab-wrapper .tab-container button { padding: 8px 6px !important; font-size: 13px !important; letter-spacing: -0.1px; }
  .pla-header { gap: 10px; } .pla-brand span { display: none; }
  .pla-kpis { grid-template-columns: repeat(3, minmax(0, 1fr)); }
}

/* ---------- saved files: path and Open / Show in folder ---------- */
code.pla-path { display: block; overflow-wrap: anywhere; font-size: 13px; margin: 2px 0 6px; padding: 4px 8px;
  border-radius: 6px; background: var(--pla-surface-2); color: var(--pla-text); }
.pla-fileacts a[href^="#nav:file:"] { display: inline-block; padding: 3px 12px; margin-right: 6px; border-radius: 6px;
  border: 1px solid var(--pla-border-strong); background: var(--pla-surface); color: var(--pla-text) !important;
  text-decoration: none !important; font-weight: 600; font-size: 13px; }
.pla-fileacts a[href^="#nav:file:"]::after { content: none !important; }
.pla-fileacts a[href^="#nav:file:"]:hover { border-color: var(--pla-link); color: var(--pla-link) !important; }

/* ---------- brand mark ---------- */
.pla-brand-row { display: flex; align-items: center; gap: 10px; }
svg.pla-logo { width: 32px; height: 32px; flex: none; }
svg.pla-logo-lg { width: 56px; height: 56px; flex: none; }
.dark .pla-header svg.pla-logo rect:first-child { stroke: var(--pla-border-strong); stroke-width: 1; }

/* ---------- progress: buttons that started something look busy ---------- */
.pla-progress { display: flex; align-items: center; gap: var(--pla-s2); font-size: 14px; color: var(--pla-text-2); padding: var(--pla-s2) 0; }
.pla-spinner { width: 16px; height: 16px; border-radius: 50%; border: 2px solid var(--pla-border-strong); border-top-color: var(--pla-link);
  animation: pla-spin .8s linear infinite; flex: none; }
@keyframes pla-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .pla-spinner { animation: none; } }
.progress-text, .eta-bar { font-variant-numeric: tabular-nums; }

/* ---------- wayfinding: grouped main tabs ----------
   The main tabs keep their order and names; four light groups (Daily work, Review & reconcile, Close,
   Controls) get a small label above their first tab and a thin divider. Gradio measures a hidden copy of
   the tab buttons to decide which fit, so the copy gets the same extra width. The labels' alternative
   text is empty, so a tab's accessible name stays its own label. */
#pla-main > .tab-wrapper > .tab-container[role="tablist"] { padding-top: 17px; overflow: visible !important; }
#pla-main > .tab-wrapper { overflow: visible !important; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id] { position: relative; overflow: visible !important; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id]::before {
  position: absolute; top: -15px; left: 14px; font-size: 10.5px; font-weight: 650; letter-spacing: .06em;
  text-transform: uppercase; color: var(--pla-text-3); white-space: nowrap; pointer-events: none; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="home"]::before { content: "Daily Work"; content: "Daily Work" / ""; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="review"]::before { content: "Review & Reconcile"; content: "Review & Reconcile" / ""; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="close"]::before { content: "Close"; content: "Close" / ""; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="audit"]::before { content: "Controls"; content: "Controls" / ""; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="review"],
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="close"],
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="audit"],
#pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(5),
#pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(7),
#pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(8) {
  margin-left: 9px !important; border-left: 1px solid var(--pla-border) !important; border-radius: 0; }
@media (max-width: 1180px) {
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id]::before { left: 9px; font-size: 10px; }
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id="review"],
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id="close"],
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id="audit"],
  #pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(5),
  #pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(7),
  #pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(8) { margin-left: 5px !important; }
}

/* ---------- wayfinding: the monthly workflow strip (You are here + Next) ---------- */
.pla-flow, .pla-flow li, .pla-flow a, .pla-nextcard { text-align: left; }
.pla-flow { border: 1px solid var(--pla-border); border-radius: 10px; background: var(--pla-surface); padding: 12px 8px 6px; margin: 2px 0 12px; }
.pla-flow-title { font-size: 12px; font-weight: 650; letter-spacing: .05em; text-transform: uppercase; color: var(--pla-text-3); padding: 2px 8px 4px; }
.pla-flow ol { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 2px 14px; }
.pla-flow-step { flex: 1 1 0; min-width: 160px; position: relative; margin: 0 !important; }
.pla-flow-step + .pla-flow-step::before { content: "›"; content: "›" / ""; position: absolute; left: -11px; top: 9px;
  color: var(--pla-text-3); font-size: 18px; line-height: 1; }
.pla-flow .pla-flow-step a { display: flex; gap: 9px; align-items: flex-start; padding: 6px 8px; border-radius: 8px;
  color: var(--pla-text) !important; text-decoration: none !important; font-weight: 400; }
.pla-flow .pla-flow-step a::after { content: none !important; }
.pla-flow .pla-flow-step a:hover { background: var(--pla-surface-2); }
.pla-flow-step .num { flex: none; width: 22px; height: 22px; border-radius: 50%; display: inline-flex; align-items: center;
  justify-content: center; font-size: 12px; font-weight: 700; border: 1.5px solid var(--pla-border-strong); color: var(--pla-text-2);
  background: var(--pla-surface); margin-top: 1px; }
.pla-flow-step.done .num { border-color: var(--pla-success); color: var(--pla-success); background: var(--pla-success-bg); }
.pla-flow-step.attn .num { border-color: var(--pla-warning); color: var(--pla-warning); background: var(--pla-warning-bg); }
.pla-flow-step .txt { display: flex; flex-direction: column; min-width: 0; }
.pla-flow-step .lab { font-weight: 650; font-size: 13.5px; color: var(--pla-text); }
.pla-flow-step .st { font-size: 12.5px; color: var(--pla-text-2); line-height: 1.3; }
.pla-flow-step.attn .st { color: var(--pla-warning); font-weight: 550; }
.pla-flow .pla-flow-step.here a { background: var(--pla-brand-soft); box-shadow: inset 0 0 0 1.5px var(--pla-brand); }
.pla-flow-step .here-tag { position: absolute; top: -8px; right: 8px; padding: 1px 7px; border-radius: 999px; font-size: 9.5px;
  font-weight: 700; letter-spacing: .05em; text-transform: uppercase; white-space: nowrap; line-height: 1.45;
  background: var(--pla-brand); color: var(--pla-brand-ink); }
.pla-flow-next { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 10px; margin: 6px 4px 2px; padding: 6px 4px 2px;
  border-top: 1px dashed var(--pla-border); font-size: 13.5px; color: var(--pla-text); }
.pla-flow-next .lbl { font-size: 11px; font-weight: 750; letter-spacing: .06em; text-transform: uppercase; color: var(--pla-brand); }
a.pla-go { font-weight: 650; text-decoration: none !important; white-space: nowrap; }
a.pla-go::after { content: none !important; }
a.pla-go:hover { text-decoration: underline !important; }
.dark .pla-flow-next .lbl { color: var(--pla-link); }
.dark .pla-flow-step .here-tag { background: var(--pla-link); color: var(--pla-bg); }
.dark .pla-flow .pla-flow-step.here a { box-shadow: inset 0 0 0 1.5px var(--pla-link); }

/* ---------- Home: next action, key figures that open where they are acted on, shortcuts ---------- */
.pla-nextcard { border: 1px solid var(--pla-brand); background: var(--pla-brand-soft); border-radius: 10px; padding: 12px 16px; }
.pla-nextcard .eb { font-size: 11px; font-weight: 750; letter-spacing: .06em; text-transform: uppercase; color: var(--pla-brand); }
.pla-nextcard .t { font-size: 17px; font-weight: 650; color: var(--pla-text); margin-top: 2px; }
.pla-nextcard .d { font-size: 14px; color: var(--pla-text-2); margin-top: 2px; }
.dark .pla-nextcard { border-color: var(--pla-link); } .dark .pla-nextcard .eb { color: var(--pla-link); }
.pla-kpis.six { grid-template-columns: repeat(6, minmax(0, 1fr)); }
.pla-kpis.six .pla-kpi .v { font-size: 21px; }
@media (max-width: 1180px) { .pla-kpis.six { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
a.pla-kpi-link { display: block; text-align: left; text-decoration: none !important; color: var(--pla-text) !important; font-weight: 400;
  transition: border-color .12s, box-shadow .12s; }
a.pla-kpi-link::after { content: none !important; }
a.pla-kpi-link:hover { border-color: var(--pla-link); box-shadow: 0 1px 4px rgba(0, 0, 0, .08); }
a.pla-kpi-link .s::after { content: " →"; content: " →" / ""; color: var(--pla-link); }
.pla-shortcuts { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; margin: 4px 0 12px; }
.pla-shortcuts .lbl { font-size: 12px; font-weight: 650; letter-spacing: .05em; text-transform: uppercase; color: var(--pla-text-3); margin-right: 4px; }
a.pla-chip { display: inline-block; padding: 4px 12px; border-radius: 999px; border: 1px solid var(--pla-border-strong);
  background: var(--pla-surface); color: var(--pla-text) !important; text-decoration: none !important; font-size: 13px; font-weight: 550; }
a.pla-chip::after { content: none !important; }
a.pla-chip:hover { border-color: var(--pla-link); color: var(--pla-link) !important; }
.pla-flow a:focus-visible, a.pla-kpi-link:focus-visible, a.pla-chip:focus-visible, a.pla-go:focus-visible {
  outline: 2px solid var(--pla-focus) !important; outline-offset: 2px; }
.pla-flow-hint { font-size: 13.5px; color: var(--pla-text-2); margin: -4px 0 10px 4px; }

/* =====================================================================================
   Spacing & sizing system (v2). The last layer: it wins over every rule above.
   Spacing scale (every margin, padding and gap):  4 · 8 · 12 · 16 · 24 · 32 px
   Control heights:  40 px (buttons, inputs, dropdowns, radio and checkbox chips)
                     32 px (small buttons, shortcut chips)
                     44 px (main tabs), 40 px (sub-tabs)
   Rhythm: 16 px between blocks on a screen; 24 px between a screen's major sections;
           32 px above a page title.
   ===================================================================================== */
:root, .dark { --pla-s1: 4px; --pla-s2: 8px; --pla-s3: 12px; --pla-s4: 16px; --pla-s5: 24px; --pla-s6: 32px;
  --pla-h: 40px; --pla-h-sm: 32px; --pla-h-tab: 44px; --pla-h-subtab: 40px; --pla-radius: 8px; }
.gradio-container { --layout-gap: var(--pla-s4) !important; }

/* ---------- controls: one height family ---------- */
.gradio-container button.lg, .gradio-container button.md {
  min-height: var(--pla-h) !important; padding: var(--pla-s2) var(--pla-s4) !important; border-radius: var(--pla-radius) !important;
  font-size: 14.5px !important; line-height: 1.3 !important; }
.gradio-container button.lg.primary { padding-left: var(--pla-s5) !important; padding-right: var(--pla-s5) !important; }
.gradio-container button.sm { min-height: var(--pla-h-sm) !important; padding: var(--pla-s1) var(--pla-s3) !important;
  border-radius: var(--pla-radius) !important; font-size: 13.5px !important; }
.gradio-container textarea, .gradio-container input[type="text"]:not(.border-none), .gradio-container input[type="number"],
.gradio-container input[type="password"], .gradio-container input[type="email"] {
  min-height: var(--pla-h); padding: 9px var(--pla-s3) !important; line-height: 1.4 !important; }
.gradio-container .wrap-inner { min-height: calc(var(--pla-h) - 2px); padding: 0 var(--pla-s2) 0 var(--pla-s3) !important; }
.gradio-container label:has(> input[type="radio"]), .gradio-container label:has(> input[type="checkbox"]) {
  min-height: var(--pla-h); padding: var(--pla-s2) var(--pla-s3) !important; gap: var(--pla-s2); align-items: center; }
.gradio-container .block.padded:not(.gr-accordion) { padding: var(--pla-s3) var(--pla-s4) !important; }
/* text and cards share the left edge of the inputs and buttons around them (no extra inset) */
.gradio-container .block.hide-container > .html-container { padding: 0 !important; }
.gradio-container .form { gap: 0 !important; }
.gradio-container .block span[data-testid="block-info"] { margin-bottom: var(--pla-s2) !important; }

/* ---------- rows of actions: one gap, aligned to the field baseline ----------
   A button beside a labelled field keeps its own 40 px height and lines up with the field's input
   (Gradio's equal-height rows would otherwise stretch it to the field's full height). */
.gradio-container .row { gap: var(--pla-s3) !important; }
.gradio-container .row:not(.pla-nextrow) > button { align-self: flex-end !important; height: auto !important; }
.gradio-container .row:not(.pla-nextrow):has(> .block.padded, > .form) > button { margin-bottom: var(--pla-s3) !important; }
.pla-actionrow { gap: var(--pla-s3) !important; row-gap: var(--pla-s2) !important; }
.pla-actionrow > button, .pla-bar button { margin-bottom: 0 !important; }
.pla-bar { padding: var(--pla-s3) var(--pla-s4) var(--pla-s4) !important; gap: var(--pla-s3) !important; align-items: flex-end !important; }

/* ---------- main tabs: roomier, still all visible at 1024 px ---------- */
#pla-main > .tab-wrapper { margin: var(--pla-s4) 0 var(--pla-s5) !important; }
#pla-main > .tab-wrapper, .tabs .tabs > .tab-wrapper { height: auto !important; }
#pla-main > .tab-wrapper > .tab-container, .tabs .tabs > .tab-wrapper > .tab-container { height: auto !important; align-items: flex-end; }
#pla-main > .tab-wrapper > .tab-container[role="tablist"] { padding-top: 24px !important; gap: 0; }
#pla-main > .tab-wrapper > .tab-container > button {
  min-height: var(--pla-h-tab); padding: 11px 18px !important; font-size: 14.5px !important; letter-spacing: 0 !important; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id]::before {
  top: -22px; left: 18px; font-size: 10.5px; letter-spacing: .08em; color: var(--pla-text-3); opacity: .9; }
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="review"],
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="close"],
#pla-main > .tab-wrapper > .tab-container > button[data-tab-id="audit"],
#pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(5),
#pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(7),
#pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(8) { margin-left: var(--pla-s3) !important; }
/* sub-tabs (Journal Entries, Close & Review, Audit & Controls): one step quieter */
.tabs .tabs > .tab-wrapper { margin: var(--pla-s2) 0 var(--pla-s4) !important; }
.tabs .tabs > .tab-wrapper > .tab-container > button { min-height: var(--pla-h-subtab); padding: 9px 16px !important;
  font-size: 14px !important; }
@media (max-width: 1260px) {
  #pla-main > .tab-wrapper > .tab-container > button { padding: 11px 13px !important; }
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id]::before { left: 13px; }
}
@media (max-width: 1100px) {
  #pla-main > .tab-wrapper > .tab-container > button { padding: 11px 10px !important; font-size: 14px !important; }
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id]::before { left: 10px; font-size: 10px; }
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id="review"],
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id="close"],
  #pla-main > .tab-wrapper > .tab-container > button[data-tab-id="audit"],
  #pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(5),
  #pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(7),
  #pla-main > .tab-wrapper > .tab-container.visually-hidden > button:nth-of-type(8) { margin-left: var(--pla-s2) !important; }
  .tabs .tabs > .tab-wrapper > .tab-container > button { padding: 9px 12px !important; }
}

/* ---------- type rhythm: titles, sections, long explanations ---------- */
.pla-page-title { font-size: 22px; line-height: 1.25; margin: 0 0 var(--pla-s1) !important; }
.pla-page-sub { font-size: 14.5px; line-height: 1.55; margin: 0 0 var(--pla-s2) !important; max-width: 1000px; }
.pla-section { font-size: 17px; line-height: 1.3; margin: var(--pla-s5) 0 var(--pla-s2) !important; }
.pla-help, .pla-help p { font-size: 14px !important; line-height: 1.6 !important; max-width: 1040px; }
.pla-help { margin: 0 0 var(--pla-s2) !important; }
.pla-help p { margin: 0 0 var(--pla-s2) !important; }
.pla-tip { margin: var(--pla-s1) 0 var(--pla-s2) !important; line-height: 1.55; }
.pla-tip > div { margin: var(--pla-s2) 0 0 var(--pla-s4) !important; line-height: 1.6 !important; }

/* ---------- cards, banners, empty states ---------- */
.pla-banner { padding: var(--pla-s3) var(--pla-s4) !important; margin: var(--pla-s2) 0 !important; line-height: 1.5; }
.pla-empty { padding: var(--pla-s5) var(--pla-s4) !important; margin: var(--pla-s2) 0 !important; line-height: 1.5; }
.pla-empty .t { margin-bottom: var(--pla-s1) !important; } .pla-empty .next { margin-top: var(--pla-s2) !important; }
.pla-attn, .pla-recon, .pla-inv, .pla-summary, .pla-new, .pla-about, .pla-draft {
  padding: var(--pla-s4) !important; margin: var(--pla-s2) 0 !important; border-radius: 10px !important; }
.pla-decision { padding: var(--pla-s3) var(--pla-s4) !important; }
.pla-workload { gap: var(--pla-s2) !important; margin: 0 0 var(--pla-s2) !important; }
.pla-count { min-height: var(--pla-h); display: inline-flex; align-items: center; padding: var(--pla-s1) var(--pla-s3) !important; }
.gr-accordion { padding: var(--pla-s3) var(--pla-s4) !important; }
.gr-accordion > .label-wrap { min-height: 24px; font-size: 15px; font-weight: 600; padding-right: var(--pla-s2) !important; }
.gr-accordion > .label-wrap + * { margin-top: var(--pla-s3); }
.pla-activity li { padding: var(--pla-s2) var(--pla-s4) !important; gap: var(--pla-s3) !important; }

/* ---------- tables: even row padding, framed like the cards around them ---------- */
.gradio-container .table-wrap { border-radius: 10px !important; }
.table-wrap td .cell-wrap, .virtual-table-viewport td .cell-wrap, .gradio-container td .cell-wrap {
  padding: var(--pla-s2) var(--pla-s3) !important; line-height: 1.45 !important; }
.gradio-container th.header-cell, .gradio-container thead th { padding: 0 !important; }
/* a header's padding is on its cell only: also padding the text inside it took 2 x 12 px more room and
   clipped short headers ("Statu", "Validat", "Amour") at 1024 px */
.gradio-container th .cell-wrap { padding: var(--pla-s2) var(--pla-s3) !important; }
.gradio-container th .header-content { padding: 0 !important; }
.gradio-container .block:has(> .table-container), .gradio-container .block:has(.table-wrap) { margin-top: var(--pla-s1); }

/* ---------- Home: next action + button, six even cards, then the workflow ---------- */
.pla-nextrow { align-items: stretch !important; gap: var(--pla-s4) !important; margin-top: var(--pla-s2); }
.pla-nextrow > .block { display: flex; flex-direction: column; }
.pla-nextrow > .block > .html-container, .pla-nextrow > .block > .html-container > .prose { flex: 1; display: flex;
  flex-direction: column; height: 100%; }
.pla-nextcard { flex: 1; display: flex; flex-direction: column; justify-content: center; padding: var(--pla-s4) var(--pla-s5) !important;
  border-radius: 10px !important; min-height: 96px; box-sizing: border-box; }
.pla-nextcard .eb { margin-bottom: var(--pla-s1); } .pla-nextcard .t { margin: 0 0 var(--pla-s1) !important; line-height: 1.3; }
.pla-nextcard .d { line-height: 1.5; margin: 0 !important; }
.pla-nextrow > button { min-height: 96px !important; height: auto !important; align-self: stretch !important;
  border-radius: 10px !important; font-size: 16px !important; padding: var(--pla-s3) var(--pla-s5) !important; }
.pla-kpis, .pla-kpis.six { gap: var(--pla-s3) !important; margin: var(--pla-s2) 0 var(--pla-s2) !important; grid-auto-rows: 1fr; }
.pla-tip + .pla-kpis { margin-top: var(--pla-s4) !important; }
.pla-kpi, a.pla-kpi-link.pla-kpi { display: flex !important; flex-direction: column; gap: var(--pla-s1); padding: var(--pla-s4) !important; min-height: 112px;
  box-sizing: border-box; border-radius: 10px !important; height: 100%; }
.pla-kpi .k { font-size: 11.5px !important; line-height: 1.3; letter-spacing: .06em; margin: 0 !important; }
.pla-kpi .v, .pla-kpis.six .pla-kpi .v { font-size: 20px !important; line-height: 1.25 !important; margin: 0 !important; }
.pla-kpi .s { font-size: 13px !important; line-height: 1.4; margin: auto 0 0 !important; }
.pla-flow { padding: var(--pla-s4) var(--pla-s3) var(--pla-s2) !important; margin: 0 !important; }
.pla-flowbox { margin-bottom: var(--pla-s2) !important; }
.pla-flow + .pla-flow-hint { margin-top: var(--pla-s3) !important; }
.pla-flow-title { padding: 0 var(--pla-s2) var(--pla-s2) !important; }
.pla-flow .pla-flow-step a { padding: var(--pla-s2) !important; }
.pla-flow-next { margin: var(--pla-s2) var(--pla-s1) 0 !important; padding: var(--pla-s2) var(--pla-s1) 0 !important; }
.pla-flow-hint { margin: 0 0 var(--pla-s3) var(--pla-s1) !important; font-size: 14px; line-height: 1.55; max-width: 1040px; }
.pla-shortcuts { gap: var(--pla-s2) !important; margin: 0 !important; }
.pla-shortcuts .lbl { margin-right: var(--pla-s2) !important; }
a.pla-chip { min-height: var(--pla-h-sm); display: inline-flex !important; align-items: center; padding: 0 var(--pla-s4) !important;
  border-radius: var(--pla-radius) !important; font-size: 13.5px !important; font-weight: 600 !important; }
#pla-prepare { margin-top: var(--pla-s2); }
"""
)


def table_css(cls: str, nowrap: tuple[int, ...], right: tuple[int, ...]) -> str:
    """Layout rules for one data table (``elem_classes`` ``cls``; Gradio 6 draws body cells as
    ``.body-cell[data-col=N]``, measures rows in ``.sizing-body`` and headers as ``th[data-heading=N]``):
    header text stays on one line (the column widths leave room for it), the ``nowrap`` columns
    (statuses, dates, amounts) never break inside a value, and the ``right`` columns are right-aligned."""
    keep = "white-space: nowrap !important; word-break: keep-all !important; overflow-wrap: normal !important;"
    out = [f".{cls} th .header-content, .{cls} th .header-content span {{ {keep} }}"]
    for c in nowrap:
        out.append(f".{cls} .body-cell[data-col=\"{c}\"] .cell-wrap, .{cls} .body-cell[data-col=\"{c}\"] .cell-wrap span, "
                   f".{cls} .sizing-body td:nth-child({c + 1}) .cell-wrap {{ {keep} }}")
    for c in right:
        out.append(f".{cls} .body-cell[data-col=\"{c}\"] .cell-wrap, .{cls} .sizing-body td:nth-child({c + 1}) .cell-wrap, "
                   f".{cls} th[data-heading=\"{c}\"] .cell-wrap, .{cls} th[data-heading=\"{c}\"] .header-content "
                   "{ justify-content: flex-end !important; text-align: right !important; }")
        out.append(f".{cls} .body-cell[data-col=\"{c}\"] .cell-wrap span, .{cls} th[data-heading=\"{c}\"] .header-content span "
                   "{ margin-left: auto !important; text-align: right !important; }")
    return "\n".join(out) + "\n"


def _tables() -> str:
    from private_ledger.ui import queries as q
    return (table_css("pla-grid-queue", q.QUEUE_NOWRAP, q.QUEUE_RIGHT)
            + table_css("pla-grid-journal", q.JOURNAL_NOWRAP, q.JOURNAL_RIGHT))


CSS += _tables()

# Apply the saved theme on load (default: follow the OS).
HEAD_JS = """
() => {
  const saved = localStorage.getItem('pla-theme');
  if (saved === 'dark') document.body.classList.add('dark');
  if (saved === 'light') document.body.classList.remove('dark');
  // Navigation: every link whose href starts with "#nav:" (in HTML, tables and proposal details) is
  // handed to the app through one hidden field; the app opens the target (private_ledger/navigation.py)
  // or runs a one-click action that only queues proposals (private_ledger/actions.py).
  if (window.__plaNav) return;
  window.__plaNav = true;
  const go = (a) => {
    const box = document.querySelector('#pla-nav-bus textarea, #pla-nav-bus input');
    if (!box) return;
    const target = decodeURIComponent(a.getAttribute('href').slice(5));
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(box), 'value').set;
    setter.call(box, target + '|' + Date.now());
    box.dispatchEvent(new Event('input', {bubbles: true}));
    if (target.startsWith('act:')) { a.classList.add('pla-act-busy'); setTimeout(() => a.classList.remove('pla-act-busy'), 4000); }
    else if (!target.startsWith('file:')) window.scrollTo({top: 0, behavior: 'smooth'});   // Open / Show in folder: stay put
  };
  const link = (ev) => ev.target.closest && ev.target.closest('a[href^="#nav:"]');
  // Tables re-render a cell on mouse-down, so a link is followed on pointer-down (capture phase, before
  // the table sees it); the click that follows is swallowed. Keyboard activation (Enter) arrives as a
  // click with detail 0 and is followed then.
  document.addEventListener('pointerdown', (ev) => {
    const a = link(ev);
    if (!a || ev.button !== 0) return;
    ev.preventDefault(); ev.stopPropagation();
    go(a);
  }, true);
  document.addEventListener('click', (ev) => {
    const a = link(ev);
    if (!a) return;
    ev.preventDefault(); ev.stopPropagation();
    if (ev.detail === 0) go(a);
  }, true);
}
"""

TOGGLE_JS = """
() => {
  const dark = document.body.classList.toggle('dark');
  localStorage.setItem('pla-theme', dark ? 'dark' : 'light');
}
"""
