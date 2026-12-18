import sys
import os
import re
import base64
import asyncio

# Fix Windows Asyncio Subprocess Support for Playwright inside Streamlit worker threads
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import List, Tuple, Optional, Any, Dict

# Add project root to path
BASE_DIR = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(BASE_DIR))

import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from src.database.connection import init_db, get_db
from src.database.models import (
    Workspace,
    MonitoredObject,
    ProfileSnapshot,
    Post,
    Comment,
    CommentAnalysis,
    PublicLead,
    WorkspaceSchedule,
    SchedulerRunLog,
)
from src.domains import get_available_industries, get_domain_label
from src.ingestion.agents import (
    InstagramIngestionAgent,
    TikTokIngestionAgent,
    YouTubeIngestionAgent,
    ONMIngestionAgent,
    FacebookIngestionAgent,
    XIngestionAgent,
    ThreadsIngestionAgent,
    LinkedInIngestionAgent,
    ShopeeIngestionAgent,
    GoogleMapsIngestionAgent,
)
from src.ingestion.oa_manager import (
    SUPPORTED_PLATFORMS,
    format_object_label,
    normalize_oa_content,
    normalize_platform_name,
    expand_multiplatform_inputs,
    parse_oa_excel,
    export_oa_excel_bytes
)
from src.ingestion.playwright_utils import (
    get_session_status,
    launch_instagram_login_sync,
    launch_tiktok_login_sync,
    launch_facebook_login_sync,
    launch_x_login_sync,
    launch_threads_login_sync,
    launch_linkedin_login_sync,
    launch_shopee_login_sync,
    COOKIES_DIR
)
from src.ingestion.session_pool import get_default_session_pool
from src.engine.social_analytics import (
    compute_workspace_analytics,
    build_markdown_report,
    answer_ai_assistant_question,
    sync_monitored_objects_from_posts,
    recalculate_workspace_sentiments,
    set_manual_comment_sentiment,
    resolve_post_url,
)
from src.engine.scheduler_service import (
    ensure_background_scheduler_started,
    get_or_create_schedule,
    update_schedule_config,
    list_run_logs,
    run_workspace_ingestion_job,
)
from src.engine.report_exporter import (
    DEFAULT_BRANDING,
    validate_branding,
    build_pptx_report,
    build_pdf_report,
    get_default_nalarys_logo_bytes,
)
from src.engine.digest_alerts import (
    build_weekly_wa_digest,
    detect_viral_and_crisis_alerts,
    dispatch_alert_notification,
)
from src.nlp.sentiment_eval import evaluate_workspace_manual_sentiment
from src.nlp.classifiers import IntentClassifier

# --- Page Configuration ---
_PAGE_ICON_PATH = BASE_DIR / "asset" / "1.png"
st.set_page_config(
    page_title="Nalarys Studio | Social, KOL & Marketplace Intelligence",
    page_icon=str(_PAGE_ICON_PATH) if _PAGE_ICON_PATH.is_file() else None,
    layout="wide",
    initial_sidebar_state="expanded"
)

def _render_sidebar_brand():
    logo_bytes = get_default_nalarys_logo_bytes("wordmark", max_dim=(360, 120))
    if logo_bytes:
        b64 = base64.b64encode(logo_bytes).decode("ascii")
        st.markdown(
            f'<div style="display:flex; align-items:center; justify-content:space-between; gap:10px; margin-bottom:6px;">'
            f'<img src="data:image/png;base64,{b64}" alt="Nalarys" style="height:26px; width:auto; filter:brightness(0) invert(0.97);" />'
            f'<span style="font-size:0.66rem; font-weight:700; background:rgba(210,232,35,0.16); color:#D2E823; border:1px solid rgba(210,232,35,0.34); padding:2px 8px; border-radius:999px; letter-spacing:0.08em;">STUDIO</span>'
            f'</div>',
            unsafe_allow_html=True,
        )
    else:
        st.markdown("### Nalarys Studio")

# --- Nalarys Design System CSS (Synced with nalarys.web.id) ---
st.markdown("""
<style>
    @import url('https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:opsz,wght@12..96,600;12..96,700&family=DM+Sans:ital,opsz,wght@0,9..40,400;0,9..40,500;0,9..40,600;0,9..40,700&family=Inter:wght@400;500;600&display=swap');

    :root {
        --nl-charcoal: #1E2330;
        --nl-charcoal-deep: #141822;
        --nl-sand: #EFE8DD;
        --nl-sand-soft: #FAF8F5;
        --nl-teal: #76ABAE;
        --nl-teal-deep: #4A7D80;
        --nl-orange: #FF5722;
        --nl-orange-ledge: #C2360C;
        --nl-lime: #D2E823;
        --nl-forest: #254F1A;
        --nl-muted: #5C6773;
        --nl-border: rgba(30, 35, 48, 0.10);
    }

    html, body, [class*="css"] {
        font-family: 'DM Sans', 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
        -webkit-font-smoothing: antialiased;
        -moz-osx-font-smoothing: grayscale;
    }

    .stApp {
        background:
            radial-gradient(720px 260px at 92% 0%, rgba(118, 171, 174, 0.12), transparent 68%),
            radial-gradient(620px 240px at 12% 0%, rgba(255, 87, 34, 0.05), transparent 64%),
            #FAF8F5;
        color: var(--nl-charcoal);
    }

    .block-container {
        padding-top: 2rem;
        padding-bottom: 3rem;
        max-width: 1380px;
    }

    /* Editorial Display Headings matching nalarys.web.id */
    h1, h2, h3, .stApp h1, .stApp h2, .stApp h3 {
        font-family: 'Bricolage Grotesque', 'DM Sans', sans-serif !important;
        font-weight: 700 !important;
        letter-spacing: -0.02em;
        color: var(--nl-charcoal);
    }

    h4, h5, .stApp h4, .stApp h5 {
        font-family: 'DM Sans', sans-serif !important;
        font-weight: 700 !important;
        letter-spacing: -0.015em;
        color: var(--nl-charcoal);
    }

    p, li, .stMarkdown, .stCaption, [data-testid="stCaptionContainer"] {
        font-family: 'Inter', 'DM Sans', sans-serif;
    }

    /* Sidebar: Midnight Charcoal matching Nalarys Brand */
    [data-testid="stSidebar"] {
        background-color: var(--nl-charcoal);
        border-right: 1px solid #2A3142;
    }
    [data-testid="stSidebar"] * {
        color: #F1F5F9;
    }
    [data-testid="stSidebar"] h1,
    [data-testid="stSidebar"] h2,
    [data-testid="stSidebar"] h3,
    [data-testid="stSidebar"] h4 {
        color: #FFFFFF !important;
    }
    [data-testid="stSidebar"] [data-testid="stExpander"] {
        background: rgba(255, 255, 255, 0.05);
        border: 1px solid rgba(255, 255, 255, 0.11);
        border-radius: 16px;
    }
    [data-testid="stSidebar"] [data-testid="stMetricValue"] {
        color: #FFFFFF !important;
        font-family: 'Bricolage Grotesque', 'DM Sans', sans-serif !important;
    }
    [data-testid="stSidebar"] [data-testid="stMetricLabel"] {
        color: #CBD5E1 !important;
    }
    [data-testid="stSidebar"] .stButton button {
        position: relative;
        top: 0;
        background-color: #2B3345;
        color: #FFFFFF;
        border: 1px solid rgba(255, 255, 255, 0.14);
        border-radius: 13px;
        font-weight: 600;
        box-shadow: #121620 0px 4px 0px, rgba(0, 0, 0, 0.25) 0px 6px 10px;
        transition: background 0.15s ease, top 0.12s ease, box-shadow 0.12s ease;
    }
    [data-testid="stSidebar"] .stButton button:hover {
        background-color: var(--nl-orange);
        border-color: var(--nl-orange);
        box-shadow: var(--nl-orange-ledge) 0px 4px 0px, rgba(0, 0, 0, 0.25) 0px 6px 10px;
        color: #FFFFFF;
    }
    [data-testid="stSidebar"] .stButton button:active {
        top: 2px;
        box-shadow: #121620 0px 2px 0px;
    }

    /* Main Surface Cards: Soft Rounded 22px + Subtle Elevation */
    div[data-testid="stVerticalBlockBorderWrapper"],
    [data-testid="stVerticalBlock"].nl-bordered-card {
        background-color: #FFFFFF !important;
        border: 1.5px solid rgba(30, 35, 48, 0.09) !important;
        border-radius: 22px !important;
        box-shadow: 0 14px 34px -16px rgba(30, 35, 48, 0.10) !important;
        padding: 16px 18px !important;
    }

    /* Equal-Height Alignment Across Horizontal Card Rows */
    [data-testid="stHorizontalBlock"].nl-equal-row {
        align-items: stretch !important;
    }
    [data-testid="stVerticalBlock"].nl-bordered-card {
        display: flex !important;
        flex-direction: column !important;
    }
    .nl-bordered-card.nl-has-footer-btn > :last-child {
        margin-top: auto !important;
        padding-top: 10px;
    }

    [data-testid="stSidebar"] code {
        background: rgba(255, 255, 255, 0.14) !important;
        color: #D2E823 !important;
        border: 1px solid rgba(210, 232, 35, 0.28);
        border-radius: 6px;
        padding: 1px 6px;
    }

    /* KPI Metrics Card Polish */
    [data-testid="stMetricLabel"] {
        font-family: 'DM Sans', sans-serif !important;
        font-size: 0.76rem !important;
        font-weight: 700 !important;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: var(--nl-muted);
    }
    [data-testid="stMetricValue"] {
        font-family: 'Bricolage Grotesque', 'DM Sans', sans-serif !important;
        font-weight: 700 !important;
        font-size: 1.65rem !important;
        color: var(--nl-charcoal);
        letter-spacing: -0.02em;
    }

    /* Tactile 3D Push Buttons matching Nalarys Web (satyamchaudharydev/purple-rat-85) */
    .stMain .stButton button,
    .stMain .stDownloadButton button {
        position: relative;
        top: 0;
        border-radius: 14px !important;
        font-family: 'DM Sans', sans-serif !important;
        font-weight: 700 !important;
        font-size: 0.88rem !important;
        padding: 0.55rem 1.15rem !important;
        transition: transform 0.14s ease, top 0.12s ease, box-shadow 0.12s ease, filter 0.14s ease !important;
    }
    .stMain button[kind="primary"],
    .stMain button[data-testid="stBaseButton-primary"],
    .stMain button[data-testid="baseButton-primary"] {
        background: var(--nl-orange) !important;
        color: #FFFFFF !important;
        border: none !important;
        box-shadow: var(--nl-orange-ledge) 0px 5px 0px, rgba(15, 23, 42, 0.18) 0px 7px 12px !important;
    }
    .stMain button[kind="primary"]:hover,
    .stMain button[data-testid="stBaseButton-primary"]:hover,
    .stMain button[data-testid="baseButton-primary"]:hover {
        filter: brightness(1.04);
        transform: translateY(-1px);
    }
    .stMain button[kind="primary"]:active,
    .stMain button[data-testid="stBaseButton-primary"]:active,
    .stMain button[data-testid="baseButton-primary"]:active {
        top: 3px !important;
        transform: translateY(0) !important;
        box-shadow: var(--nl-orange-ledge) 0px 2px 0px, rgba(15, 23, 42, 0.16) 0px 3px 5px !important;
    }
    .stMain button[kind="secondary"],
    .stMain button[data-testid="stBaseButton-secondary"],
    .stMain button[data-testid="baseButton-secondary"] {
        background: #FFFFFF !important;
        color: var(--nl-charcoal) !important;
        border: 1.5px solid #E2E8F0 !important;
        box-shadow: #CBD5E1 0px 4px 0px, rgba(15, 23, 42, 0.08) 0px 6px 10px !important;
    }
    .stMain button[kind="secondary"]:hover,
    .stMain button[data-testid="stBaseButton-secondary"]:hover,
    .stMain button[data-testid="baseButton-secondary"]:hover {
        background: #FAF8F5 !important;
        border-color: #CBD5E1 !important;
        transform: translateY(-1px);
    }
    .stMain button[kind="secondary"]:active,
    .stMain button[data-testid="stBaseButton-secondary"]:active,
    .stMain button[data-testid="baseButton-secondary"]:active {
        top: 2px !important;
        transform: translateY(0) !important;
        box-shadow: #CBD5E1 0px 2px 0px, rgba(15, 23, 42, 0.06) 0px 3px 5px !important;
    }

    /* Clean Modern Pill Navigation Tabs */
    [data-baseweb="tab-list"] {
        background: var(--nl-sand);
        padding: 5px;
        border-radius: 16px;
        gap: 6px;
        border: 1px solid rgba(30, 35, 48, 0.08);
    }
    [data-baseweb="tab"] {
        border-radius: 12px !important;
        padding: 8px 16px !important;
        font-family: 'DM Sans', sans-serif !important;
        font-weight: 700 !important;
        font-size: 0.88rem !important;
        color: var(--nl-muted) !important;
        background: transparent !important;
        border: none !important;
        transition: background 0.16s ease, color 0.16s ease;
    }
    [data-baseweb="tab"][aria-selected="true"] {
        background: var(--nl-charcoal) !important;
        color: #FFFFFF !important;
        box-shadow: 0 6px 14px -6px rgba(30, 35, 48, 0.35);
    }
    [data-baseweb="tab-highlight"] {
        display: none !important;
    }
    [data-baseweb="tab-border"] {
        display: none !important;
    }

    /* Inputs, Selectboxes & DataFrames */
    [data-baseweb="select"] > div,
    .stTextInput input,
    .stTextArea textarea,
    .stDateInput input {
        border-radius: 12px !important;
        border-color: rgba(30, 35, 48, 0.14) !important;
        font-family: 'DM Sans', sans-serif !important;
    }
    [data-testid="stDataFrame"] {
        border-radius: 16px !important;
        overflow: hidden;
        border: 1px solid var(--nl-border);
    }
    [data-testid="stExpander"] {
        border-radius: 18px !important;
        border-color: var(--nl-border) !important;
        background: #FFFFFF;
    }

    /* Workspace Hero Header Strip */
    .nl-studio-hero {
        background: #FFFFFF;
        border: 1.5px solid var(--nl-border);
        border-radius: 22px;
        padding: 18px 24px;
        margin-bottom: 12px;
        box-shadow: 0 14px 34px -16px rgba(30, 35, 48, 0.10);
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
        gap: 12px;
    }
    .nl-studio-kicker {
        font-family: 'DM Sans', sans-serif;
        font-size: 0.72rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.08em;
        color: var(--nl-teal-deep);
        margin-bottom: 2px;
    }
    .nl-studio-title {
        font-family: 'Bricolage Grotesque', 'DM Sans', sans-serif;
        font-size: 1.85rem;
        font-weight: 700;
        color: var(--nl-charcoal);
        line-height: 1.1;
        margin: 0;
        letter-spacing: -0.02em;
    }
    .nl-studio-sub {
        font-family: 'Inter', 'DM Sans', sans-serif;
        font-size: 0.85rem;
        color: var(--nl-muted);
        margin-top: 4px;
    }
</style>
""", unsafe_allow_html=True)

# Prevent browser Auto-Translate from wrapping React text nodes in <font> tags
components.html(
    """
    <script>
    (function() {
        try {
            const doc = window.parent.document;
            doc.documentElement.setAttribute('lang', 'id');
            doc.documentElement.setAttribute('translate', 'no');
            doc.documentElement.classList.add('notranslate');
            if (!doc.querySelector('meta[name="google"][content="notranslate"]')) {
                const meta = doc.createElement('meta');
                meta.name = 'google';
                meta.content = 'notranslate';
                doc.head.appendChild(meta);
            }
            const equalizeRows = () => {
                // Measure and match heights per horizontal row (and globally across Hub rows)
                const hubCards = [];
                doc.querySelectorAll('.stMain [data-testid="stHorizontalBlock"]').forEach((row) => {
                    const cols = Array.from(row.children).filter(
                        (c) => c.getAttribute('data-testid') === 'stColumn'
                    );
                    if (cols.length < 2) return;
                    const singleCards = [];
                    cols.forEach((col) => {
                        const cards = col.querySelectorAll('.nl-bordered-card');
                        if (cards.length === 1) singleCards.push(cards[0]);
                    });
                    if (singleCards.length < 2) return;
                    row.classList.add('nl-equal-row');
                    if (row.querySelector('.nl-has-footer-btn') && cols.length === 3) {
                        row.classList.add('nl-hub-row');
                        singleCards.forEach((c) => hubCards.push(c));
                        return;
                    }
                    singleCards.forEach((c) => { c.style.minHeight = ''; });
                    const maxH = Math.ceil(Math.max(...singleCards.map((c) => c.getBoundingClientRect().height)));
                    if (maxH > 0) {
                        singleCards.forEach((c) => { c.style.minHeight = `${maxH}px`; });
                    }
                });
                if (hubCards.length) {
                    hubCards.forEach((c) => { c.style.minHeight = ''; });
                    const maxHubH = Math.ceil(Math.max(...hubCards.map((c) => c.getBoundingClientRect().height)));
                    if (maxHubH > 0) {
                        hubCards.forEach((c) => { c.style.minHeight = `${maxHubH}px`; });
                    }
                }
            };
            let eqTimer = null;
            const scheduleEqualize = () => {
                if (eqTimer) clearTimeout(eqTimer);
                eqTimer = setTimeout(() => window.parent.requestAnimationFrame(equalizeRows), 60);
            };
            const tagCards = () => {
                doc.querySelectorAll('.stMain [data-testid="stVerticalBlock"]').forEach((el) => {
                    if (!el.classList.contains('nl-bordered-card')) {
                        const cs = window.parent.getComputedStyle(el);
                        if (cs.borderTopStyle === 'solid' && parseFloat(cs.borderTopWidth) >= 0.5) {
                            el.classList.add('nl-bordered-card');
                        }
                    }
                    if (el.classList.contains('nl-bordered-card')) {
                        const last = el.lastElementChild;
                        if (last && last.querySelector('.stButton') && !el.closest('[data-testid="stTabs"]')) {
                            el.classList.add('nl-has-footer-btn');
                        }
                    }
                });
                scheduleEqualize();
            };
            tagCards();
            if (!doc.__nlEqResizeBound) {
                doc.__nlEqResizeBound = true;
                window.parent.addEventListener('resize', scheduleEqualize, { passive: true });
            }
            if (!doc.__nlCardObs) {
                doc.__nlCardObs = new MutationObserver(() => tagCards());
                doc.__nlCardObs.observe(doc.body, { childList: true, subtree: true });
            }
        } catch (e) {}
    })();
    </script>
    """,
    height=0,
    width=0
)

# Ensure Database Tables & Migrated Columns Exist
init_db()


@st.cache_resource
def _start_background_scheduler_once() -> bool:
    """Starts the background auto-scheduler once across Streamlit reruns."""
    return ensure_background_scheduler_started()


_start_background_scheduler_once()


def _plotly_light_layout(fig, height: int = 320, show_legend: bool = True):
    fig.update_layout(
        template="plotly_white",
        paper_bgcolor="#FFFFFF",
        plot_bgcolor="#FFFFFF",
        font=dict(color="#1E2330", family="DM Sans, Inter, sans-serif", size=12),
        height=height,
        margin=dict(l=14, r=14, t=34, b=14),
        showlegend=show_legend,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        hoverlabel=dict(bgcolor="#1E2330", font_color="#FFFFFF", font_family="DM Sans, sans-serif"),
    )
    fig.update_xaxes(showgrid=False, linecolor="#E2E8F0", tickfont=dict(color="#5C6773"))
    fig.update_yaxes(gridcolor="#F1F5F9", linecolor="#E2E8F0", tickfont=dict(color="#5C6773"))
    return fig


def _slugify_ws_id(name: str) -> str:
    slug = re.sub(r'[^a-z0-9]+', '_', name.strip().lower()).strip('_')
    return f"ws_{slug or 'project'}"


def _render_ig_session_sidebar():
    session_info = get_session_status("instagram")
    with st.expander("Sesi Login Instagram", expanded=False):
        if session_info["state_file"]:
            st.caption(f"Status: Aktif ({session_info['state_file'].name})")
        elif session_info["cookie_file"]:
            st.caption(f"Status: Cookies Aktif ({session_info['cookie_file'].name})")
        else:
            st.caption("Status: Mode Publik (batas ~12 post & ~10 komen/post)")

        if st.button("Login Akun Instagram", width="stretch", key="sb_ig_login"):
            st.info("Membuka jendela browser... Silakan login di jendela tersebut (batas 3 menit).")
            login_res = launch_instagram_login_sync(timeout_sec=180)
            if login_res["success"]:
                st.success(login_res["message"])
                st.rerun()
            else:
                st.error(login_res["message"])

        if session_info["authenticated"]:
            if st.button("Hapus Sesi Login IG", width="stretch", key="sb_ig_logout"):
                for p_path in [COOKIES_DIR / "instagram_state.json", COOKIES_DIR / "instagram_cookies.json"]:
                    if p_path.is_file():
                        p_path.unlink()
                st.info("Sesi login Instagram dihapus.")
                st.rerun()

    tt_session = get_session_status("tiktok")
    with st.expander("Sesi Login TikTok", expanded=False):
        if tt_session["state_file"]:
            st.caption(f"Status: Aktif ({tt_session['state_file'].name})")
        elif tt_session["cookie_file"]:
            st.caption(f"Status: Cookies Aktif ({tt_session['cookie_file'].name})")
        else:
            st.caption("Status: Mode Publik (search/keyword TikTok lebih stabil dengan login)")

        if st.button("Login Akun TikTok", width="stretch", key="sb_tt_login"):
            st.info("Membuka jendela browser TikTok... Silakan login di jendela tersebut (batas 3 menit).")
            tt_res = launch_tiktok_login_sync(timeout_sec=180)
            if tt_res["success"]:
                st.success(tt_res["message"])
                st.rerun()
            else:
                st.error(tt_res["message"])

        if tt_session["authenticated"]:
            if st.button("Hapus Sesi Login TikTok", width="stretch", key="sb_tt_logout"):
                for p_path in [COOKIES_DIR / "tiktok_state.json", COOKIES_DIR / "tiktok_cookies.json"]:
                    if p_path.is_file():
                        p_path.unlink()
                st.info("Sesi login TikTok dihapus.")
                st.rerun()

    extra_channels = [
        ("facebook", "Facebook", launch_facebook_login_sync, "Login disarankan bila halaman Facebook memunculkan login gate."),
        ("x", "X (Twitter)", launch_x_login_sync, "Login X dibutuhkan agar timeline/search X tidak terkena authwall."),
        ("threads", "Threads", launch_threads_login_sync, "Mode publik terbatas; login Threads memperluas penarikan post."),
        ("linkedin", "LinkedIn", launch_linkedin_login_sync, "Login LinkedIn dibutuhkan bila muncul /authwall."),
        ("shopee", "Shopee", launch_shopee_login_sync, "Cookies/proxy Shopee opsional membantu stabilitas penarikan tren produk."),
    ]
    with st.expander("Sesi OA Channels & Marketplace (Opsional)", expanded=False):
        for plat_k, plat_lbl, login_fn, hint_txt in extra_channels:
            st_info = get_session_status(plat_k)
            if st_info["state_file"]:
                st_txt = f"Aktif ({st_info['state_file'].name})"
            elif st_info["cookie_file"]:
                st_txt = f"Cookies ({st_info['cookie_file'].name})"
            else:
                st_txt = "Belum Login (Mode Publik)"
            st.markdown(f"**{plat_lbl}** — `{st_txt}`")
            st.caption(hint_txt)
            bc1, bc2 = st.columns(2)
            with bc1:
                if st.button(f"Login {plat_lbl}", width="stretch", key=f"sb_{plat_k}_login"):
                    st.info(f"Membuka jendela browser {plat_lbl}... Silakan login (batas 3 menit).")
                    res_l = login_fn(timeout_sec=180)
                    if res_l["success"]:
                        st.success(res_l["message"])
                        st.rerun()
                    else:
                        st.error(res_l["message"])
            with bc2:
                if st_info["authenticated"]:
                    if st.button(f"Hapus {plat_lbl}", width="stretch", key=f"sb_{plat_k}_logout"):
                        for p_path in [COOKIES_DIR / f"{plat_k}_state.json", COOKIES_DIR / f"{plat_k}_cookies.json"]:
                            if p_path.is_file():
                                p_path.unlink()
                        st.info(f"Sesi {plat_lbl} dihapus.")
                        st.rerun()

    with st.expander("Status Pool Sesi & Proxy", expanded=False):
        try:
            pool_sum = get_default_session_pool().get_pool_summary()
            st.caption(
                f"Slot Aktif: **{pool_sum.get('active_slots', 0)}/{pool_sum.get('total_slots', 0)}** · "
                f"Cooldown: **{pool_sum.get('cooled_down_slots', 0)}** · "
                f"Sesi Tersedia: **{pool_sum.get('sessions_count', 0)}** · "
                f"Proxy Konfigurasi: **{pool_sum.get('proxies_count', 0)}**"
            )
            if pool_sum.get("proxies_count", 0) == 0 and pool_sum.get("sessions_count", 0) == 0:
                st.caption("Berjalan dalam mode publik zero-config (tambahkan cookies atau `PROXY_URLS` di `.env` jika diperlukan).")
        except Exception as exc:
            st.caption(f"Pool status tidak tersedia: {exc}")

    return session_info


_PLATFORM_LABELS = {
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "youtube": "YouTube",
    "onm": "ONM (Media Online)",
    "facebook": "Facebook",
    "x": "X (Twitter)",
    "threads": "Threads",
    "linkedin": "LinkedIn",
    "shopee": "Shopee (Marketplace)",
    "gmaps": "Google Maps (Review)",
}
_ALL_PLATFORMS = list(_PLATFORM_LABELS.keys())

_expand_multiplatform_inputs = expand_multiplatform_inputs


def _render_scrape_options(
    prefix: str,
    session_authenticated: bool,
    selected_platforms: Optional[List[str]] = None
):
    """Reusable clean date-range & comment-depth controls tailored to selected platforms."""
    plats = {str(p).lower() for p in (selected_platforms or ["instagram"]) if p}
    if not plats:
        plats = {"instagram"}
    needs_comments = bool(plats & {"instagram", "tiktok", "youtube", "facebook", "x", "threads", "linkedin", "shopee", "gmaps"})
    needs_browser = bool(plats & {"instagram", "tiktok", "facebook", "x", "threads", "linkedin", "shopee", "gmaps"})

    c1, c2, c3, c4 = st.columns([1.35, 1.35, 1.0, 0.9])
    with c1:
        post_fetch_mode = st.selectbox(
            "Rentang Pengambilan",
            options=[
                "14 Hari Terakhir",
                "7 Hari Terakhir",
                "30 Hari Terakhir",
                "Pilih Tanggal Sendiri",
                "Jumlah Post Terbaru"
            ],
            index=0,
            key=f"{prefix}_fetch_mode"
        )
        today_date = datetime.date.today()
        date_from = None
        date_to = None
        if post_fetch_mode == "7 Hari Terakhir":
            date_from = today_date - datetime.timedelta(days=7)
            date_to = today_date
            limit_posts = st.number_input("Batas Maks Post/Objek", min_value=5, max_value=150, value=40, step=5, key=f"{prefix}_lim7")
        elif post_fetch_mode == "14 Hari Terakhir":
            date_from = today_date - datetime.timedelta(days=14)
            date_to = today_date
            limit_posts = st.number_input("Batas Maks Post/Objek", min_value=5, max_value=200, value=50, step=5, key=f"{prefix}_lim14")
        elif post_fetch_mode == "30 Hari Terakhir":
            date_from = today_date - datetime.timedelta(days=30)
            date_to = today_date
            limit_posts = st.number_input("Batas Maks Post/Objek", min_value=5, max_value=300, value=60, step=10, key=f"{prefix}_lim30")
        elif post_fetch_mode == "Pilih Tanggal Sendiri":
            dc1, dc2 = st.columns(2)
            with dc1:
                date_from = st.date_input("Dari", value=today_date - datetime.timedelta(days=30), key=f"{prefix}_df")
            with dc2:
                date_to = st.date_input("Sampai", value=today_date, key=f"{prefix}_dt")
            limit_posts = st.number_input("Batas Maks Post/Objek", min_value=5, max_value=300, value=80, step=10, key=f"{prefix}_limc")
        else:
            limit_posts = st.slider("Jumlah Post Terbaru", min_value=1, max_value=100, value=15, key=f"{prefix}_limn")

    with c2:
        if needs_comments:
            comment_mode = st.selectbox(
                "Kedalaman Komentar",
                options=["Maksimal Tersedia (Auto Load More)", "Cepat (Top 15 Komentar)"],
                index=0,
                key=f"{prefix}_cmode"
            )
            fetch_all_comments = comment_mode.startswith("Maksimal")
            if fetch_all_comments:
                max_comments_cap = st.selectbox(
                    "Batas Aman Komentar/Post",
                    options=[150, 300, 500],
                    index=1,
                    key=f"{prefix}_ccap"
                )
                limit_comments = 15
            else:
                limit_comments = st.slider("Maks Komentar/Post", min_value=5, max_value=30, value=15, key=f"{prefix}_clim")
                max_comments_cap = limit_comments
        else:
            st.caption("Mode Berita ONM")
            st.info("Artikel media online (RSS) tidak memiliki kolom komentar sosial.")
            fetch_all_comments = False
            limit_comments = 0
            max_comments_cap = 0

    with c3:
        if needs_comments:
            rate_limit_sec = st.slider("Jeda Antar Post (Detik)", min_value=0.5, max_value=5.0, value=1.5 if needs_browser else 0.5, step=0.5, key=f"{prefix}_delay")
        else:
            rate_limit_sec = 0.5
    with c4:
        if needs_browser:
            st.markdown("<br>", unsafe_allow_html=True)
            show_browser = st.checkbox("Tampilkan Browser", value=False, key=f"{prefix}_vis")
        else:
            show_browser = False

    notes = []
    if "instagram" in plats and not session_authenticated:
        notes.append("IG sedang Mode Publik (~12 post terbaru & akun publik saja; Login IG di sidebar untuk riwayat panjang).")
    if "tiktok" in plats and not get_session_status("tiktok")["authenticated"]:
        notes.append("TikTok sedang Mode Publik (Login TikTok di sidebar disarankan bila menarik keyword/hashtag).")
    for extra_p in ("facebook", "x", "threads", "linkedin", "shopee"):
        if extra_p in plats and not get_session_status(extra_p)["authenticated"]:
            notes.append(f"{_PLATFORM_LABELS.get(extra_p, extra_p.capitalize())} belum login (opsional login/proxy di sidebar bila terkena authwall).")
    if "youtube" in plats and not needs_browser:
        notes.append("YouTube berjalan langsung via ekstraksi cepat tanpa perlu membuka jendela browser.")
    if notes:
        st.caption("Catatan Sesi: " + " | ".join(notes))

    return {
        "date_from": date_from,
        "date_to": date_to,
        "limit_posts": int(limit_posts),
        "limit_comments": int(limit_comments),
        "fetch_all_comments": fetch_all_comments,
        "max_comments_cap": int(max_comments_cap),
        "rate_limit_sec": float(rate_limit_sec),
        "show_browser": bool(show_browser)
    }


def _render_selective_pull_controls(
    prefix: str,
    mon_objects: List[Any],
    workspace_id_str: str,
    ig_authenticated: bool,
    rerun_on_success: bool = False
):
    """
    Renders a 2-step selective ingestion panel:
    1) Choose which platform(s) to pull right now (e.g. only Instagram + YouTube).
    2) Fine-tune which specific objects inside those platforms to pull.
    """
    active_objs = [m for m in mon_objects if getattr(m, "is_active", True)] or list(mon_objects)
    plat_order = list(_ALL_PLATFORMS)
    present_plats = [
        p for p in plat_order
        if any((m.platform or "instagram").lower() == p for m in mon_objects)
    ]
    for m in mon_objects:
        pl = (m.platform or "instagram").lower()
        if pl not in present_plats:
            present_plats.append(pl)

    plat_counts = {
        p: sum(1 for m in mon_objects if (m.platform or "instagram").lower() == p)
        for p in present_plats
    }

    sp1, sp2 = st.columns([1.15, 1.85])
    with sp1:
        chosen_plats = st.multiselect(
            "1. Filter Platform yang Mau Ditarik",
            options=present_plats,
            default=present_plats,
            format_func=lambda p: f"{_PLATFORM_LABELS.get(p, p.capitalize())} ({plat_counts.get(p, 0)})",
            key=f"{prefix}_sel_plats"
        )

    filtered_objs = [
        m for m in mon_objects
        if (m.platform or "instagram").lower() in chosen_plats
    ]
    obj_map = {
        f"[{(m.platform or 'instagram').upper() if (m.platform or '').lower() == 'onm' else (m.platform or 'instagram').capitalize()}/{m.stream_type}] "
        f"{format_object_label(m.username, m.stream_type)} ({'Brand' if m.brand_type == 'own' else 'Kompetitor'})": m
        for m in filtered_objs
    }
    default_obj_keys = [lbl for lbl, m in obj_map.items() if getattr(m, "is_active", True)]

    with sp2:
        picked_labels = st.multiselect(
            "2. Pilih Objek Spesifik yang Akan Ditarik",
            options=list(obj_map.keys()),
            default=default_obj_keys,
            key=f"{prefix}_sel_objs_{'_'.join(sorted(chosen_plats))}"
        )

    skipped_cnt = len(mon_objects) - len(picked_labels)
    st.caption(
        f"Terpilih **{len(picked_labels)} dari {len(mon_objects)} objek** terdaftar"
        + (f" ({skipped_cnt} objek lain tetap tersimpan di Watchlist dan tidak ikut ditarik sekarang)." if skipped_cnt > 0 else ".")
    )

    pull_cfg = _render_scrape_options(prefix, ig_authenticated, selected_platforms=chosen_plats)
    btn_disabled = len(picked_labels) == 0
    if st.button(
        f"Mulai Tarik Data Terpilih ({len(picked_labels)} Objek)",
        type="primary",
        width="stretch",
        disabled=btn_disabled,
        key=f"{prefix}_run_btn"
    ):
        targets_payload = [
            {
                "platform": obj_map[lbl].platform,
                "username": obj_map[lbl].username,
                "brand_type": obj_map[lbl].brand_type,
                "stream_type": obj_map[lbl].stream_type,
                "include_keywords": obj_map[lbl].include_keywords,
                "exclude_keywords": obj_map[lbl].exclude_keywords,
                "group_name": obj_map[lbl].group_name,
                "content_value": obj_map[lbl].content_value,
            }
            for lbl in picked_labels if lbl in obj_map
        ]
        ok = _execute_scrape_targets(workspace_id_str, targets_payload, pull_cfg)
        if ok and rerun_on_success:
            st.rerun()


def _execute_scrape_targets(
    workspace_id_str: str,
    targets: List[Any],
    cfg: dict
) -> bool:
    """Runs live Instagram & TikTok scraping for OA objects (account / hashtag / keyword)."""
    if not targets:
        st.error("Belum ada objek target yang dipilih.")
        return False

    normalized_targets = []
    for t in targets:
        if isinstance(t, dict):
            normalized_targets.append(t)
        else:
            uname, b_type = t
            normalized_targets.append({
                "platform": "instagram",
                "username": uname,
                "brand_type": b_type,
                "stream_type": "hashtag" if str(uname).startswith("#") else ("keyword" if " " in str(uname) else "account"),
                "include_keywords": None,
                "exclude_keywords": None,
                "group_name": None,
                "content_value": None,
            })

    progress_bar = st.progress(0.0)
    log_box = st.empty()
    log_lines = [f"Memulai penarikan data untuk {len(normalized_targets)} objek..."]
    log_box.code("\n".join(log_lines))

    agents_map = {
        "instagram": InstagramIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"],
            "headless": not cfg["show_browser"]
        }),
        "tiktok": TikTokIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"],
            "headless": not cfg["show_browser"]
        }),
        "youtube": YouTubeIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"]
        }),
        "onm": ONMIngestionAgent({}),
        "facebook": FacebookIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"],
            "headless": not cfg["show_browser"]
        }),
        "x": XIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"],
            "headless": not cfg["show_browser"]
        }),
        "threads": ThreadsIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"],
            "headless": not cfg["show_browser"]
        }),
        "linkedin": LinkedInIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"],
            "headless": not cfg["show_browser"]
        }),
        "shopee": ShopeeIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"],
            "headless": not cfg["show_browser"]
        }),
        "gmaps": GoogleMapsIngestionAgent({
            "rate_limit_sec": cfg["rate_limit_sec"],
            "headless": not cfg["show_browser"]
        }),
    }

    total_steps = len(normalized_targets)
    total_added = 0
    total_updated = 0
    total_comments_added = 0
    total_rejected_oa = 0
    errors_found = []

    with get_db() as db:
        for idx, t_item in enumerate(normalized_targets, 1):
            account_name = t_item["username"]
            b_type = t_item["brand_type"]
            st_type = t_item.get("stream_type") or "account"
            plat = (t_item.get("platform") or "instagram").lower()
            agent = agents_map.get(plat)
            if agent is None:
                errors_found.append(f"{plat}/{account_name}: platform belum didukung.")
                progress_bar.progress(idx / total_steps)
                continue
            disp_lbl = format_object_label(account_name, st_type)
            type_label = "Brand Sendiri" if b_type == "own" else "Kompetitor"
            log_lines.append(f"[{idx}/{total_steps}] Memproses [{plat}/{st_type}] {disp_lbl} ({type_label})...")
            log_box.code("\n".join(log_lines[-12:]))

            def live_callback(msg: str):
                log_lines.append(msg)
                log_box.code("\n".join(log_lines[-12:]))

            res = agent.ingest_account_to_db(
                db=db,
                workspace_id=workspace_id_str,
                target_account=account_name,
                brand_type=b_type,
                product_category="",
                price_mentioned=None,
                limit_posts=cfg["limit_posts"],
                limit_comments_per_post=cfg["limit_comments"],
                date_from=cfg["date_from"],
                date_to=cfg["date_to"],
                fetch_all_comments=cfg["fetch_all_comments"],
                max_comments_cap=cfg["max_comments_cap"],
                progress_callback=live_callback,
                stream_type=st_type,
                include_rules=t_item.get("include_keywords"),
                exclude_rules=t_item.get("exclude_keywords"),
                group_name=t_item.get("group_name"),
                content_value=t_item.get("content_value")
            )

            total_added += res.get("posts_added", 0)
            total_updated += res.get("posts_updated", 0)
            total_comments_added += res.get("comments_added", 0)
            total_rejected_oa += res.get("rejected_by_oa", 0)
            s_info = res.get("status_info", {})
            if s_info.get("status") not in (None, "ok"):
                errors_found.append(f"{disp_lbl}: {s_info.get('message')}")
                log_lines.append(f"PERINGATAN {disp_lbl}: {s_info.get('message')}")
            else:
                oa_note = f" (Ditolak filter OA: {res.get('rejected_by_oa', 0)})" if res.get("rejected_by_oa", 0) > 0 else ""
                log_lines.append(
                    f"SELESAI {disp_lbl}: +{res.get('posts_added', 0)} post baru, "
                    f"{res.get('posts_updated', 0)} diperbarui, +{res.get('comments_added', 0)} komentar baru.{oa_note}"
                )
            log_box.code("\n".join(log_lines[-12:]))
            progress_bar.progress(idx / total_steps)

    if errors_found and total_added == 0 and total_updated == 0:
        st.error("Penarikan selesai tanpa data baru karena akses dibatasi atau objek tidak ditemukan:")
        for err in errors_found:
            st.error(err)
        return False

    if total_added == 0 and total_updated == 0:
        oa_note = f" ({total_rejected_oa} post ditolak aturan Include/Exclude OA)" if total_rejected_oa > 0 else ""
        st.warning(
            f"Tidak ada postingan baru yang tersimpan pada rentang tanggal/filter yang dipilih{oa_note}. "
            "Jika mengambil akun lama atau lebih dari ~12 post, pastikan sudah Login IG di sidebar dan target bukan akun privat."
        )
        return False

    oa_summary = f" | {total_rejected_oa} post ditolak aturan Include/Exclude OA." if total_rejected_oa > 0 else ""
    st.success(
        f"Selesai: {total_added + total_updated} post diproses ({total_added} baru, {total_updated} diperbarui) "
        f"dan +{total_comments_added} komentar baru tersimpan.{oa_summary}"
    )
    if errors_found:
        for err in errors_found:
            st.warning(err)
    return True


# Ensure default workspace exists if DB is completely blank
with get_db() as db:
    workspaces = db.query(Workspace).order_by(Workspace.id.asc()).all()
    if not workspaces:
        w_init = Workspace(workspace_id="ws_default", name="Project Utama", domain_type="fnb_retail")
        db.add(w_init)
        db.commit()
        workspaces = [w_init]

    # Sync watchlist objects silently from existing posts
    for w_row in workspaces:
        sync_monitored_objects_from_posts(db, w_row.id)

    hub_projects = []
    for w in workspaces:
        p_cnt = db.query(Post).filter(Post.workspace_id == w.id).count()
        c_cnt = db.query(Comment).filter(Comment.workspace_id == w.id).count()
        objs = db.query(MonitoredObject).filter(MonitoredObject.workspace_id == w.id).all()
        hub_projects.append(SimpleNamespace(
            id=w.id,
            workspace_id=w.workspace_id,
            name=w.name,
            domain_type=w.domain_type,
            post_count=p_cnt,
            comment_count=c_cnt,
            objects=[
                SimpleNamespace(
                    username=o.username,
                    stream_type=getattr(o, "stream_type", "account") or "account",
                    brand_type=o.brand_type,
                    is_active=o.is_active
                )
                for o in objs
            ]
        ))

if "active_ws_id" not in st.session_state:
    st.session_state["active_ws_id"] = None
if "project_action_panel" not in st.session_state:
    st.session_state["project_action_panel"] = None

valid_ws_ids = {p.workspace_id for p in hub_projects}
if st.session_state["active_ws_id"] not in valid_ws_ids:
    st.session_state["active_ws_id"] = None


# ==============================================================================
# PINTU 1: PROJECT HUB (PILIH PROJECT DULU AGAR DATA TIDAK TERCAMPUR)
# ==============================================================================
if not st.session_state["active_ws_id"]:
    with st.sidebar:
        _render_sidebar_brand()
        st.caption("nalarys.web.id · Social & Marketplace Intelligence")
        st.divider()
        _render_ig_session_sidebar()
        st.divider()
        with get_db() as db:
            recent_leads = (
                db.query(PublicLead)
                .order_by(PublicLead.created_at.desc())
                .limit(20)
                .all()
            )
            lead_cnt = db.query(PublicLead).count()
        with st.expander(f"Lead Web Publik ({lead_cnt})", expanded=False):
            if recent_leads:
                lead_rows = [{
                    "Nama": l.name,
                    "WA": l.contact_wa,
                    "Akun": l.brand_or_account or (f"@{l.scanned_username}" if l.scanned_username else "-"),
                    "Platform": (l.platform or "instagram").capitalize(),
                    "Paket": l.package_interest,
                    "Waktu (WIB)": (l.created_at + datetime.timedelta(hours=7)).strftime("%Y-%m-%d %H:%M") if l.created_at else "-"
                } for l in recent_leads]
                st.dataframe(pd.DataFrame(lead_rows), width="stretch", hide_index=True)
            else:
                st.caption("Belum ada permintaan upgrade dari Web Audit Publik (`port 8000`).")

    st.title("Pilih Project")
    st.caption("Masuk ke salah satu project untuk melihat data khusus brand dan kompetitornya secara terpisah.")

    for row_start in range(0, len(hub_projects), 3):
        cols = st.columns(3)
        for col_idx, proj in enumerate(hub_projects[row_start:row_start + 3]):
            with cols[col_idx]:
                with st.container(border=True):
                    st.subheader(proj.name)
                    st.caption(f"ID: `{proj.workspace_id}` | Industri: {get_domain_label(proj.domain_type)}")
                    own_list = [format_object_label(o.username, o.stream_type) for o in proj.objects if o.brand_type == "own"]
                    comp_list = [format_object_label(o.username, o.stream_type) for o in proj.objects if o.brand_type == "competitor"]
                    st.markdown(f"**Brand / Fokus:** {', '.join(own_list) if own_list else '-'}")
                    st.markdown(f"**Kompetitor / Pembanding:** {', '.join(comp_list) if comp_list else '-'}")
                    st.caption(f"{proj.post_count:,} Post | {proj.comment_count:,} Komentar")
                    if st.button("Masuk ke Project", key=f"enter_{proj.workspace_id}", type="primary", width="stretch"):
                        st.session_state["active_ws_id"] = proj.workspace_id
                        st.session_state["project_action_panel"] = None
                        st.rerun()

    st.markdown("---")
    with st.container(border=True):
        st.markdown("#### Buat Project Baru")
        st.caption("Buat ruang kerja terpisah untuk brand, klien, atau riset tren baru.")
        industry_map = get_available_industries()
        industry_keys = list(industry_map.keys()) + ["__custom__"]

        nc1, nc2 = st.columns([1.6, 1.4])
        with nc1:
            new_proj_name = st.text_input("Nama Project / Brand", placeholder="Misal: Kopi Senja Bandung atau Riset Tren Baju 2025", key="hub_new_name")
        with nc2:
            new_proj_domain_choice = st.selectbox(
                "Jenis Industri",
                options=industry_keys,
                format_func=lambda k: "+ Tulis Industri Custom..." if k == "__custom__" else industry_map.get(k, k),
                key="hub_new_domain"
            )

        custom_industry_name = ""
        if new_proj_domain_choice == "__custom__":
            custom_industry_name = st.text_input(
                "Nama Industri Custom",
                placeholder="Misal: Kesehatan & Klinik Kecantikan, Properti, Logistic...",
                key="hub_new_custom_domain"
            )

        nc0, nc3, nc4 = st.columns([1.05, 1.05, 1.05])
        with nc0:
            new_proj_plats = st.multiselect(
                "Platform Awal (Bisa Pilih Banyak)",
                options=_ALL_PLATFORMS,
                default=["instagram"],
                format_func=lambda x: _PLATFORM_LABELS.get(x, x),
                key="hub_new_plat"
            )
        with nc3:
            new_proj_own = st.text_input(
                "Objek Brand / Fokus (Opsional, pisah koma)",
                placeholder="Misal: @kopisenja, tt:kopisenja.id, atau #tag",
                key="hub_new_own"
            )
        with nc4:
            new_proj_comp = st.text_input(
                "Objek Kompetitor (Opsional, pisah koma)",
                placeholder="Misal: @saingan1, yt:@channelsaingan",
                key="hub_new_comp"
            )
        st.caption("Tip: Bisa pilih beberapa platform sekaligus, atau gunakan prefix `ig:`, `tt:`, `yt:`, `fb:`, `x:`, `th:`, `li:`, `sp:`, `onm:` / paste link profil langsung bila username tiap platform berbeda.")

        if st.button("Buat & Masuk ke Project", type="primary"):
            if not new_proj_name.strip():
                st.error("Nama Project wajib diisi.")
            elif new_proj_domain_choice == "__custom__" and not custom_industry_name.strip():
                st.error("Silakan tulis nama Industri Custom terlebih dahulu.")
            else:
                final_domain = (
                    f"custom:{custom_industry_name.strip()}"
                    if new_proj_domain_choice == "__custom__"
                    else new_proj_domain_choice
                )
                base_slug = _slugify_ws_id(new_proj_name)
                cand_slug = base_slug
                suffix = 2
                while cand_slug in valid_ws_ids:
                    cand_slug = f"{base_slug}_{suffix}"
                    suffix += 1

                chosen_init_plats = new_proj_plats or ["instagram"]
                with get_db() as db:
                    ws_new = Workspace(workspace_id=cand_slug, name=new_proj_name.strip(), domain_type=final_domain)
                    db.add(ws_new)
                    db.flush()
                    if new_proj_own.strip():
                        for item_o in _expand_multiplatform_inputs(new_proj_own, chosen_init_plats):
                            db.add(MonitoredObject(
                                workspace_id=ws_new.id,
                                platform=item_o["platform"],
                                stream_type=item_o["stream_type"],
                                username=item_o["username"],
                                content_value=item_o["content_value"],
                                brand_type="own",
                                group_name="Brand Utama",
                                is_active=True
                            ))
                    if new_proj_comp.strip():
                        for item_c in _expand_multiplatform_inputs(new_proj_comp, chosen_init_plats):
                            db.add(MonitoredObject(
                                workspace_id=ws_new.id,
                                platform=item_c["platform"],
                                stream_type=item_c["stream_type"],
                                username=item_c["username"],
                                content_value=item_c["content_value"],
                                brand_type="competitor",
                                group_name="Kompetitor",
                                is_active=True
                            ))
                    db.commit()

                st.session_state["active_ws_id"] = cand_slug
                st.session_state["project_action_panel"] = None
                st.rerun()

    st.stop()


# ==============================================================================
# PINTU 2: DI DALAM PROJECT AKTIF (DATA KHUSUS PROJECT INI SAJA)
# ==============================================================================
active_ws = next(p for p in hub_projects if p.workspace_id == st.session_state["active_ws_id"])
current_ws_id = active_ws.workspace_id

with get_db() as db:
    mon_rows = (
        db.query(MonitoredObject)
        .filter(MonitoredObject.workspace_id == active_ws.id)
        .order_by(MonitoredObject.brand_type.desc(), MonitoredObject.username.asc())
        .all()
    )
    mon_cache = [
        SimpleNamespace(
            id=m.id,
            username=m.username,
            platform=m.platform,
            stream_type=getattr(m, "stream_type", "account") or "account",
            content_value=getattr(m, "content_value", None),
            brand_type=m.brand_type,
            group_name=m.group_name or "Umum",
            include_keywords=getattr(m, "include_keywords", None),
            exclude_keywords=getattr(m, "exclude_keywords", None),
            note=getattr(m, "note", None),
            is_active=m.is_active,
            last_synced_at=m.last_synced_at
        )
        for m in mon_rows
    ]

# --- SIDEBAR (Nalarys Left Navigation) ---
with st.sidebar:
    _render_sidebar_brand()
    st.caption("PROJECT AKTIF")
    st.markdown(f"**{active_ws.name}**")
    st.caption(f"Industri: {get_domain_label(active_ws.domain_type)} · `{active_ws.workspace_id}`")
    if st.button("Switch Project", width="stretch"):
        st.session_state["active_ws_id"] = None
        st.session_state["project_action_panel"] = None
        st.rerun()

    st.divider()
    sidebar_stats_placeholder = st.empty()
    st.divider()

    session_info = _render_ig_session_sidebar()

    with st.expander("Kelola Project", expanded=False):
        st.markdown("**Edit Nama & Industri Project**")
        ind_map_sb = get_available_industries()
        ind_keys_sb = list(ind_map_sb.keys()) + ["__custom__"]
        cur_dom = active_ws.domain_type if active_ws.domain_type in ind_map_sb else "__custom__"
        edit_name_val = st.text_input("Nama Project", value=active_ws.name, key="sb_edit_ws_name")
        edit_dom_choice = st.selectbox(
            "Jenis Industri",
            options=ind_keys_sb,
            index=ind_keys_sb.index(cur_dom),
            format_func=lambda k: "+ Tulis Industri Custom..." if k == "__custom__" else ind_map_sb.get(k, k),
            key="sb_edit_ws_dom"
        )
        edit_custom_dom = ""
        if edit_dom_choice == "__custom__":
            cur_cust_lbl = active_ws.domain_type[7:] if str(active_ws.domain_type).startswith("custom:") else str(active_ws.domain_type or "")
            edit_custom_dom = st.text_input("Nama Industri Custom", value=cur_cust_lbl, key="sb_edit_ws_cust")

        if st.button("Simpan Perubahan Project", width="stretch", key="sb_save_ws"):
            if not edit_name_val.strip():
                st.error("Nama project tidak boleh kosong.")
            elif edit_dom_choice == "__custom__" and not edit_custom_dom.strip():
                st.error("Isi nama industri custom terlebih dahulu.")
            else:
                new_dom_save = f"custom:{edit_custom_dom.strip()}" if edit_dom_choice == "__custom__" else edit_dom_choice
                with get_db() as db:
                    ws_upd = db.query(Workspace).filter(Workspace.id == active_ws.id).first()
                    if ws_upd:
                        ws_upd.name = edit_name_val.strip()
                        ws_upd.domain_type = new_dom_save
                        db.commit()
                st.success("Pengaturan project disimpan.")
                st.rerun()

        st.divider()
        st.caption("Hapus seluruh data postingan & komentar di project ini, atau hapus project.")
        if st.button("Kosongkan Data Project", width="stretch"):
            with get_db() as db:
                for p_obj in db.query(Post).filter(Post.workspace_id == active_ws.id).all():
                    db.delete(p_obj)
                for s_obj in db.query(ProfileSnapshot).filter(ProfileSnapshot.workspace_id == active_ws.id).all():
                    db.delete(s_obj)
                db.commit()
            st.warning("Data project dikosongkan.")
            st.rerun()

        if len(hub_projects) > 1:
            if st.button("Hapus Project Ini", width="stretch"):
                with get_db() as db:
                    ws_del = db.query(Workspace).filter(Workspace.id == active_ws.id).first()
                    if ws_del:
                        db.delete(ws_del)
                        db.commit()
                st.session_state["active_ws_id"] = None
                st.rerun()

    with st.expander("Auto-Scheduler & Snapshot Harian", expanded=False):
        with get_db() as db:
            ws_sched = get_or_create_schedule(db, active_ws.id)
            sched_enabled_cur = bool(ws_sched.enabled)
            sched_iv_cur = int(ws_sched.interval_hours or 24)
            sched_hour_cur = int(ws_sched.cron_hour_wib if ws_sched.cron_hour_wib is not None else 7)
            sched_days_cur = int(ws_sched.days_lookback or 7)
            sched_plats_cur = [
                p for p in (ws_sched.platforms_json or ["instagram", "tiktok", "youtube", "onm"])
                if p in _ALL_PLATFORMS
            ] or ["instagram", "tiktok", "youtube", "onm"]
            sched_last_status = ws_sched.last_status or "IDLE"
            sched_last_run = ws_sched.last_run_at
            sched_next_run = ws_sched.next_run_at
            sched_last_summary = ws_sched.last_summary or ""
            sched_logs = list_run_logs(db, active_ws.id, limit=8)

        st.caption(
            f"Status: **{sched_last_status}** · "
            f"Run Terakhir: **{(sched_last_run + datetime.timedelta(hours=7)).strftime('%Y-%m-%d %H:%M') + ' WIB' if sched_last_run else 'Belum pernah'}**"
        )
        if sched_next_run and sched_enabled_cur:
            st.caption(
                f"Jadwal Berikutnya: **{(sched_next_run + datetime.timedelta(hours=7)).strftime('%Y-%m-%d %H:%M')} WIB**"
            )
        if sched_last_summary:
            st.caption(sched_last_summary)

        sch_en = st.checkbox("Aktifkan Auto-Scheduler Harian", value=sched_enabled_cur, key=f"sch_en_{active_ws.id}")
        sc_1, sc_2 = st.columns(2)
        with sc_1:
            sch_iv = st.number_input("Interval (Jam)", min_value=1, max_value=168, value=sched_iv_cur, step=1, key=f"sch_iv_{active_ws.id}")
        with sc_2:
            sch_hr = st.number_input("Jam Target (WIB)", min_value=0, max_value=23, value=sched_hour_cur, step=1, key=f"sch_hr_{active_ws.id}")
        sch_days = st.number_input("Lookback Hari", min_value=1, max_value=90, value=sched_days_cur, step=1, key=f"sch_days_{active_ws.id}")
        sch_plats = st.multiselect(
            "Platform Jadwal",
            options=_ALL_PLATFORMS,
            default=sched_plats_cur,
            format_func=lambda x: _PLATFORM_LABELS.get(x, x),
            key=f"sch_plats_{active_ws.id}",
        )

        sb_sc1, sb_sc2 = st.columns(2)
        with sb_sc1:
            if st.button("Simpan Jadwal", width="stretch", key=f"sch_save_{active_ws.id}"):
                with get_db() as db:
                    update_schedule_config(
                        db=db,
                        workspace_db_id=active_ws.id,
                        enabled=sch_en,
                        interval_hours=int(sch_iv),
                        cron_hour_wib=int(sch_hr),
                        days_lookback=int(sch_days),
                        platforms=sch_plats or ["instagram", "tiktok", "youtube", "onm"],
                    )
                st.success("Jadwal auto-scheduler disimpan.")
                st.rerun()
        with sb_sc2:
            if st.button("Jalankan Sekarang (Trigger Manual)", width="stretch", key=f"sch_run_{active_ws.id}"):
                with st.spinner("Menjalankan sinkronisasi & snapshot harian..."):
                    run_res = run_workspace_ingestion_job(active_ws.workspace_id, trigger_type="manual")
                if run_res.get("ok"):
                    al_n = int(run_res.get("alerts_count", 0) or 0)
                    al_suffix = f" · Terdeteksi {al_n} alert viral/krisis!" if al_n > 0 else ""
                    st.success(run_res.get("message", "Sinkronisasi selesai.") + al_suffix)
                else:
                    st.warning(run_res.get("message", "Sinkronisasi selesai dengan catatan."))
                st.rerun()

        if sched_logs:
            log_df = pd.DataFrame([{
                "Waktu (WIB)": (lg.started_at + datetime.timedelta(hours=7)).strftime("%m-%d %H:%M") if lg.started_at else "-",
                "Trigger": lg.trigger_type,
                "Status": lg.status,
                "Post+": int(lg.posts_added or 0),
                "Snapshots": int(lg.snapshots_saved or 0),
                "SLA Unans": lg.sla_unanswered_count if lg.sla_unanswered_count is not None else "N/A",
                "SLA Jam": lg.sla_avg_reply_hours if lg.sla_avg_reply_hours is not None else "N/A",
            } for lg in sched_logs])
            st.dataframe(log_df, width="stretch", hide_index=True)
        else:
            st.caption("Belum ada riwayat eksekusi auto-scheduler.")


# --- PROJECT HEADER & ACTION BAR ---
hdr_col, btn_col1, btn_col2 = st.columns([2.6, 1.0, 1.1])
with hdr_col:
    obj_summary = ", ".join([
        f"{format_object_label(m.username, m.stream_type)} ({'Brand' if m.brand_type == 'own' else 'Kompetitor'})"
        for m in mon_cache
    ])
    ind_label = get_domain_label(active_ws.industry) if hasattr(active_ws, "industry") else ""
    st.markdown(
        f'<div class="nl-studio-hero">'
        f'<div>'
        f'<div class="nl-studio-kicker">Workspace Analis Nalarys{(" | " + ind_label) if ind_label else ""}</div>'
        f'<h1 class="nl-studio-title">{active_ws.name}</h1>'
        f'<div class="nl-studio-sub">Objek Terpantau: {obj_summary if obj_summary else "Belum ada objek terdaftar"}</div>'
        f'</div>'
        f'</div>',
        unsafe_allow_html=True,
    )

with btn_col1:
    st.markdown("<br>", unsafe_allow_html=True)
    if st.button("Manage Objects", width="stretch"):
        st.session_state["project_action_panel"] = (
            None if st.session_state["project_action_panel"] == "objects" else "objects"
        )

with btn_col2:
    st.markdown("<br>", unsafe_allow_html=True)
    if st.button("Tarik Ulang Data", type="primary", width="stretch"):
        st.session_state["project_action_panel"] = (
            None if st.session_state["project_action_panel"] == "refresh" else "refresh"
        )


# --- PANEL AKSI 1: MANAGE OBJECTS (FORMAT OA NOLIMIT: ACCOUNT / HASHTAG / KEYWORD + EXCEL) ---
if st.session_state["project_action_panel"] == "objects":
    with st.container(border=True):
        st.markdown("#### Manage Objects — Object Assessment (OA)")
        st.caption(
            "Kelola objek pemantauan mengikuti standar OA NoLimit (`account`, `hashtag`, `keyword` + rule pembersih `Include` / `Exclude`)."
        )

        if mon_cache:
            mon_df = pd.DataFrame([{
                "Platform": (m.platform or "instagram").capitalize(),
                "Objek / Target": format_object_label(m.username, m.stream_type),
                "Stream Type": m.stream_type,
                "Kepemilikan": "Brand Sendiri" if m.brand_type == "own" else "Kompetitor",
                "Grup": m.group_name,
                "Include Rules": m.include_keywords or "-",
                "Exclude Rules": m.exclude_keywords or "-",
                "Status": "Aktif" if m.is_active else "Nonaktif",
                "Sync Terakhir (WIB)": (m.last_synced_at + datetime.timedelta(hours=7)).strftime("%Y-%m-%d %H:%M") if m.last_synced_at else "Belum ditarik"
            } for m in mon_cache])
            st.dataframe(mon_df, width="stretch", hide_index=True)

        tab_oa_manual, tab_oa_excel = st.tabs(["Tambah / Hapus Objek Manual", "Import / Export Excel OA (.xlsx)"])

        with tab_oa_manual:
            mc0, mc1, mc2, mc3, mc4 = st.columns([1.05, 0.9, 1.35, 0.85, 0.9])
            with mc0:
                add_plats = st.multiselect(
                    "Platform (Bisa Pilih Banyak)",
                    options=_ALL_PLATFORMS,
                    default=["instagram"],
                    format_func=lambda x: _PLATFORM_LABELS[x],
                    key="mo_add_plat"
                )
            only_onm_selected = (add_plats == ["onm"])
            st_opts_mo = ["keyword", "hashtag"] if only_onm_selected else ["account", "hashtag", "keyword"]
            with mc1:
                add_st = st.selectbox(
                    "Stream Type",
                    options=st_opts_mo,
                    format_func=lambda x: {"account": "Account (@akun)", "hashtag": "Hashtag (#tag)", "keyword": "Keyword (frasa)"}[x],
                    key="mo_add_st"
                )
            with mc2:
                ph_map = {
                    "account": "Misal: kopituku, ig:kopituku, tt:kopituku.id, atau URL",
                    "hashtag": "Misal: #trenbaju2025",
                    "keyword": "Misal: tren baju 2025"
                }
                add_u = st.text_input("Content Target (pisah koma untuk banyak)", placeholder=ph_map[add_st], key="mo_add_u")
            with mc3:
                add_t = st.selectbox(
                    "Kepemilikan",
                    options=["competitor", "own"],
                    format_func=lambda x: "Brand Sendiri" if x == "own" else "Kompetitor",
                    key="mo_add_t"
                )
            with mc4:
                add_g = st.text_input("Grup", value="Kompetitor" if add_t == "competitor" else "Brand Utama", key="mo_add_g")

            rc1, rc2 = st.columns(2)
            with rc1:
                add_inc = st.text_input(
                    "Include Rules (Opsional, pisahkan ;)",
                    placeholder="Misal: baju; dress; gamis; bahan; linen",
                    key="mo_add_inc"
                )
            with rc2:
                add_exc = st.text_input(
                    "Exclude Rules (Opsional, pisahkan ;)",
                    placeholder="Misal: loker; slot; judi; spam",
                    key="mo_add_exc"
                )

            mo_cfg = _render_scrape_options("mo", session_info["authenticated"], selected_platforms=add_plats or ["instagram"])

            ac1, ac2, ac2b, ac3 = st.columns([1.05, 1.35, 1.15, 1.15])
            with ac1:
                if st.button("Simpan ke Watchlist", width="stretch"):
                    if not add_plats:
                        st.error("Pilih minimal 1 platform.")
                    else:
                        parsed_items = _expand_multiplatform_inputs(add_u, add_plats, explicit_stream_type=add_st)
                        if not parsed_items:
                            st.error("Isi Content target terlebih dahulu.")
                        else:
                            with get_db() as db:
                                for it in parsed_items:
                                    ex = db.query(MonitoredObject).filter(
                                        MonitoredObject.workspace_id == active_ws.id,
                                        MonitoredObject.platform == it["platform"],
                                        MonitoredObject.username == it["username"]
                                    ).first()
                                    if ex:
                                        ex.stream_type = it["stream_type"]
                                        ex.content_value = it["content_value"]
                                        ex.brand_type = add_t
                                        ex.group_name = add_g.strip() or "Umum"
                                        ex.include_keywords = add_inc.strip() or None
                                        ex.exclude_keywords = add_exc.strip() or None
                                        ex.is_active = True
                                    else:
                                        db.add(MonitoredObject(
                                            workspace_id=active_ws.id,
                                            platform=it["platform"],
                                            stream_type=it["stream_type"],
                                            username=it["username"],
                                            content_value=it["content_value"],
                                            brand_type=add_t,
                                            group_name=add_g.strip() or "Umum",
                                            include_keywords=add_inc.strip() or None,
                                            exclude_keywords=add_exc.strip() or None,
                                            is_active=True
                                        ))
                                db.commit()
                            st.success(f"+{len(parsed_items)} objek ditambahkan ke Watchlist.")
                            st.rerun()
            with ac2:
                if st.button("Simpan & Langsung Tarik Ini", type="primary", width="stretch"):
                    if not add_plats:
                        st.error("Pilih minimal 1 platform.")
                    else:
                        parsed_items = _expand_multiplatform_inputs(add_u, add_plats, explicit_stream_type=add_st)
                        if not parsed_items:
                            st.error("Isi Content target terlebih dahulu.")
                        else:
                            target_payload = []
                            with get_db() as db:
                                for it in parsed_items:
                                    ex = db.query(MonitoredObject).filter(
                                        MonitoredObject.workspace_id == active_ws.id,
                                        MonitoredObject.platform == it["platform"],
                                        MonitoredObject.username == it["username"]
                                    ).first()
                                    if not ex:
                                        db.add(MonitoredObject(
                                            workspace_id=active_ws.id,
                                            platform=it["platform"],
                                            stream_type=it["stream_type"],
                                            username=it["username"],
                                            content_value=it["content_value"],
                                            brand_type=add_t,
                                            group_name=add_g.strip() or "Umum",
                                            include_keywords=add_inc.strip() or None,
                                            exclude_keywords=add_exc.strip() or None,
                                            is_active=True
                                        ))
                                    else:
                                        ex.stream_type = it["stream_type"]
                                        ex.content_value = it["content_value"]
                                        ex.brand_type = add_t
                                        ex.group_name = add_g.strip() or "Umum"
                                        ex.include_keywords = add_inc.strip() or None
                                        ex.exclude_keywords = add_exc.strip() or None
                                    target_payload.append({
                                        "platform": it["platform"],
                                        "username": it["username"],
                                        "brand_type": add_t,
                                        "stream_type": it["stream_type"],
                                        "include_keywords": add_inc.strip() or None,
                                        "exclude_keywords": add_exc.strip() or None,
                                        "group_name": add_g.strip() or "Umum",
                                        "content_value": it["content_value"],
                                    })
                                db.commit()
                            _execute_scrape_targets(current_ws_id, target_payload, mo_cfg)
            with ac2b:
                if mon_cache:
                    if st.button("Pilih Platform & Tarik Watchlist", width="stretch"):
                        st.session_state["project_action_panel"] = "refresh"
                        st.rerun()
            with ac3:
                if mon_cache:
                    del_map = {
                        f"[{m.platform}/{m.stream_type}] {format_object_label(m.username, m.stream_type)}": (m.platform, m.username)
                        for m in mon_cache
                    }
                    del_opt = st.selectbox(
                        "Hapus Objek",
                        options=list(del_map.keys()),
                        label_visibility="collapsed",
                        key="mo_del_pick"
                    )
                    if st.button("Hapus Objek Terpilih", width="stretch"):
                        t_plat, target_u = del_map[del_opt]
                        with get_db() as db:
                            obj = db.query(MonitoredObject).filter(
                                MonitoredObject.workspace_id == active_ws.id,
                                MonitoredObject.platform == t_plat,
                                MonitoredObject.username == target_u
                            ).first()
                            if obj:
                                db.delete(obj)
                                db.commit()
                        st.warning(f"{del_opt} dihapus dari Watchlist.")
                        st.rerun()

        with tab_oa_excel:
            st.caption("Unggah file Excel OA NoLimit (.xlsx) berisi kolom Group, Stream Type, Social Media (IG/TikTok/YouTube/FB/X/Threads/LinkedIn/Shopee/Google Maps/ONM), Content, Include, Exclude.")
            ex_c1, ex_c2 = st.columns([1.2, 2.0])
            with ex_c1:
                oa_xlsx_bytes = export_oa_excel_bytes(mon_cache)
                st.download_button(
                    label="Unduh Excel OA (.xlsx)",
                    data=oa_xlsx_bytes,
                    file_name=f"OA_{active_ws.workspace_id}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    width="stretch"
                )
            with ex_c2:
                uploaded_oa = st.file_uploader("Upload File OA NoLimit (.xlsx)", type=["xlsx"], key="oa_xlsx_upload")

            if uploaded_oa is not None:
                parsed_oa_rows = parse_oa_excel(
                    uploaded_oa,
                    platform_filter=list(_ALL_PLATFORMS),
                    default_workspace_name=active_ws.name
                )
                if not parsed_oa_rows:
                    st.warning("Tidak ditemukan baris platform OA yang valid (IG/TikTok/YouTube/FB/X/Threads/LinkedIn/Shopee/Google Maps/ONM) di file Excel ini.")
                else:
                    st.dataframe(pd.DataFrame(parsed_oa_rows)[[
                        "platform", "group_name", "stream_type", "username", "brand_type", "include_keywords", "exclude_keywords"
                    ]], width="stretch", hide_index=True)
                    def_own_mode = st.selectbox(
                        "Aturan Kepemilikan Hasil Import",
                        options=["auto", "own", "competitor"],
                        format_func=lambda x: {
                            "auto": "Deteksi Otomatis dari Nama Group (Brand/Nama Project -> Brand Sendiri)",
                            "own": "Semua Set sebagai Brand Sendiri",
                            "competitor": "Semua Set sebagai Kompetitor / Riset"
                        }[x],
                        key="oa_import_own_mode"
                    )
                    imp_c1, imp_c2 = st.columns(2)
                    do_save_only = imp_c1.button(f"Simpan {len(parsed_oa_rows)} Objek ke Watchlist", width="stretch")
                    do_save_and_pick = imp_c2.button(
                        f"Simpan {len(parsed_oa_rows)} Objek & Pilih Platform Tarik",
                        type="primary",
                        width="stretch"
                    )
                    if do_save_only or do_save_and_pick:
                        added_cnt = 0
                        updated_cnt = 0
                        with get_db() as db:
                            for row_oa in parsed_oa_rows:
                                btype_final = row_oa["brand_type"] if def_own_mode == "auto" else def_own_mode
                                ex = db.query(MonitoredObject).filter(
                                    MonitoredObject.workspace_id == active_ws.id,
                                    MonitoredObject.platform == row_oa["platform"],
                                    MonitoredObject.username == row_oa["username"]
                                ).first()
                                if ex:
                                    ex.stream_type = row_oa["stream_type"]
                                    ex.content_value = row_oa["content_value"]
                                    ex.brand_type = btype_final
                                    ex.group_name = row_oa["group_name"]
                                    ex.include_keywords = row_oa["include_keywords"]
                                    ex.exclude_keywords = row_oa["exclude_keywords"]
                                    ex.note = row_oa["note"]
                                    ex.is_active = True
                                    updated_cnt += 1
                                else:
                                    db.add(MonitoredObject(
                                        workspace_id=active_ws.id,
                                        platform=row_oa["platform"],
                                        stream_type=row_oa["stream_type"],
                                        username=row_oa["username"],
                                        content_value=row_oa["content_value"],
                                        brand_type=btype_final,
                                        group_name=row_oa["group_name"],
                                        include_keywords=row_oa["include_keywords"],
                                        exclude_keywords=row_oa["exclude_keywords"],
                                        note=row_oa["note"],
                                        is_active=True
                                    ))
                                    added_cnt += 1
                            db.commit()
                        if do_save_and_pick:
                            st.session_state["project_action_panel"] = "refresh"
                        st.success(f"Import OA selesai: +{added_cnt} objek baru, {updated_cnt} diperbarui.")
                        st.rerun()


# --- PANEL AKSI 2: TARIK ULANG / UPDATE DATA (PILIH PLATFORM & OBJEK SELEKTIF) ---
if st.session_state["project_action_panel"] == "refresh":
    with st.container(border=True):
        st.markdown("#### Tarik Data Project — Pilih Platform & Objek")
        st.caption(
            "Pilih platform mana saja yang ingin ditarik sekarang (misal hanya Instagram & YouTube) tanpa harus menarik semua objek sekaligus."
        )

        if not mon_cache:
            st.warning("Belum ada objek di project ini. Buka Manage Objects untuk menambahkan akun, #hashtag, atau keyword terlebih dahulu.")
        else:
            _render_selective_pull_controls(
                prefix="ref",
                mon_objects=mon_cache,
                workspace_id_str=current_ws_id,
                ig_authenticated=session_info["authenticated"],
                rerun_on_success=False
            )


# --- CHECK WHETHER PROJECT HAS DATA OR NEEDS INITIAL SETUP ---
with get_db() as db:
    current_post_count = db.query(Post).filter(Post.workspace_id == active_ws.id).count()

if current_post_count == 0 and st.session_state["project_action_panel"] is None:
    # KONDISI A: PROJECT BARU / BELUM ADA DATA -> SUSUN DAFTAR MULTI-PLATFORM & TARIK SELEKTIF
    with st.container(border=True):
        st.markdown("### Setup Awal Project")
        st.caption(
            "Susun daftar target lintas platform (Instagram, TikTok, YouTube, Facebook, X, Threads, LinkedIn, Shopee, Google Maps, ONM), lalu pilih platform/objek mana saja yang mau ditarik terlebih dahulu."
        )

        with st.expander("➕ Tambah Target Baru ke Watchlist Project", expanded=(len(mon_cache) == 0)):
            sc0, sc0b, sc1, sc2 = st.columns([1.05, 0.85, 1.1, 1.1])
            with sc0:
                setup_plats = st.multiselect(
                    "Platform (Bisa Pilih Banyak)",
                    options=_ALL_PLATFORMS,
                    default=["instagram"],
                    format_func=lambda x: _PLATFORM_LABELS[x],
                    key="setup_plat"
                )
            only_onm_setup = (setup_plats == ["onm"])
            setup_st_opts = ["keyword", "hashtag"] if only_onm_setup else ["account", "hashtag", "keyword"]
            with sc0b:
                setup_st = st.selectbox(
                    "Stream Type",
                    options=setup_st_opts,
                    format_func=lambda x: {"account": "Account", "hashtag": "Hashtag", "keyword": "Keyword"}[x],
                    key="setup_st"
                )
            with sc1:
                setup_own = st.text_input(
                    "Objek Brand / Fokus (pisah koma)",
                    placeholder="Misal: majakoffie, tt:majakoffie.id, #tag",
                    key="setup_own"
                )
            with sc2:
                setup_comp = st.text_input(
                    "Objek Kompetitor (pisah koma)",
                    placeholder="Misal: moons.cafe_, yt:@kompetitor",
                    key="setup_comp"
                )

            sr1, sr2 = st.columns(2)
            with sr1:
                setup_inc = st.text_input("Include Rules OA (Opsional, pisah ;)", placeholder="Misal: kopi; latte; menu", key="setup_inc")
            with sr2:
                setup_exc = st.text_input("Exclude Rules OA (Opsional, pisah ;)", placeholder="Misal: loker; spam; judi", key="setup_exc")

            sb_a1, sb_a2 = st.columns([1.4, 1.1])
            with sb_a1:
                if st.button("Simpan ke Daftar Target Project", type="primary" if not mon_cache else "secondary", width="stretch"):
                    if not setup_plats:
                        st.error("Pilih minimal 1 platform.")
                    else:
                        staged: List[Dict[str, Any]] = []
                        for it_o in _expand_multiplatform_inputs(setup_own, setup_plats, explicit_stream_type=setup_st):
                            staged.append({**it_o, "brand_type": "own", "group_name": "Brand Utama"})
                        for it_c in _expand_multiplatform_inputs(setup_comp, setup_plats, explicit_stream_type=setup_st):
                            staged.append({**it_c, "brand_type": "competitor", "group_name": "Kompetitor"})

                        if not staged:
                            st.error("Silakan isi minimal 1 target Brand atau Kompetitor.")
                        else:
                            with get_db() as db:
                                for t_obj in staged:
                                    ex = db.query(MonitoredObject).filter(
                                        MonitoredObject.workspace_id == active_ws.id,
                                        MonitoredObject.platform == t_obj["platform"],
                                        MonitoredObject.username == t_obj["username"]
                                    ).first()
                                    if not ex:
                                        db.add(MonitoredObject(
                                            workspace_id=active_ws.id,
                                            platform=t_obj["platform"],
                                            stream_type=t_obj["stream_type"],
                                            username=t_obj["username"],
                                            content_value=t_obj["content_value"],
                                            brand_type=t_obj["brand_type"],
                                            group_name=t_obj["group_name"],
                                            include_keywords=setup_inc.strip() or None,
                                            exclude_keywords=setup_exc.strip() or None,
                                            is_active=True
                                        ))
                                    else:
                                        ex.stream_type = t_obj["stream_type"]
                                        ex.brand_type = t_obj["brand_type"]
                                        if setup_inc.strip():
                                            ex.include_keywords = setup_inc.strip()
                                        if setup_exc.strip():
                                            ex.exclude_keywords = setup_exc.strip()
                                        ex.is_active = True
                                db.commit()
                            st.success(f"+{len(staged)} target tersimpan ke daftar project. Pilih platform di bawah untuk mulai menarik data.")
                            st.rerun()
            with sb_a2:
                if st.button("Import dari Excel OA (.xlsx)", width="stretch"):
                    st.session_state["project_action_panel"] = "objects"
                    st.rerun()

        if mon_cache:
            st.markdown("---")
            st.markdown("#### Daftar Target Terdaftar & Eksekusi Penarikan Selektif")
            st.dataframe(pd.DataFrame([{
                "Platform": _PLATFORM_LABELS.get((m.platform or "instagram").lower(), (m.platform or "instagram").capitalize()),
                "Stream Type": m.stream_type,
                "Target": format_object_label(m.username, m.stream_type),
                "Kepemilikan": "Brand Sendiri" if m.brand_type == "own" else "Kompetitor",
                "Include OA": m.include_keywords or "-",
                "Exclude OA": m.exclude_keywords or "-",
            } for m in mon_cache]), width="stretch", hide_index=True)

            _render_selective_pull_controls(
                prefix="setup_pull",
                mon_objects=mon_cache,
                workspace_id_str=current_ws_id,
                ig_authenticated=session_info["authenticated"],
                rerun_on_success=True
            )

else:
    # KONDISI B: PROJECT SUDAH ADA DATA -> GLOBAL FILTER BAR LINTAS SEMUA TAB
    with get_db() as db:
        acc_type_rows = (
            db.query(Post.brand_name, Post.brand_type)
            .filter(Post.workspace_id == active_ws.id)
            .distinct()
            .all()
        )
        raw_tag_rows = db.query(Post.hashtags).filter(Post.workspace_id == active_ws.id).all()
        tag_freq = {}
        for (tag_list,) in raw_tag_rows:
            if isinstance(tag_list, list):
                for t in tag_list:
                    tag_freq[t] = tag_freq.get(t, 0) + 1
        avail_hashtags = [t for t, _ in sorted(tag_freq.items(), key=lambda x: x[1], reverse=True)]

    own_accounts = sorted([b for b, t in acc_type_rows if t == "own"])
    comp_accounts = sorted([b for b, t in acc_type_rows if t != "own"])
    all_accounts = sorted({b for b, _ in acc_type_rows})

    if own_accounts and comp_accounts:
        scope_options = ["Benchmark (Brand vs Kompetitor)", "Brand Sendiri", "Kompetitor"]
    elif own_accounts:
        scope_options = ["Brand Sendiri", "Benchmark (Brand vs Kompetitor)"]
    else:
        scope_options = ["Kompetitor", "Benchmark (Brand vs Kompetitor)"]

    with st.container(border=True):
        st.caption("GLOBAL FILTER (Mengontrol Overview, Stream Preview, & AI Report)")
        gf1, gf2, gf3, gf4, gf5 = st.columns([1.45, 1.1, 1.15, 0.8, 1.1])
        with gf1:
            gf_scope = st.selectbox("Fokus Data", options=scope_options, index=0, key="gf_scope")
        with gf2:
            if gf_scope == "Brand Sendiri":
                acc_candidates = own_accounts
            elif gf_scope == "Kompetitor":
                acc_candidates = comp_accounts
            else:
                acc_candidates = all_accounts
            acc_opts = ["Semua"] + [format_object_label(a) for a in acc_candidates]
            if st.session_state.get("gf_acc") not in acc_opts:
                st.session_state["gf_acc"] = "Semua"
            gf_account = st.selectbox(
                "Objek / Akun",
                options=acc_opts,
                index=0,
                key="gf_acc"
            )
        with gf3:
            gf_period = st.selectbox(
                "Rentang Waktu",
                options=["30 Hari Terakhir", "7 Hari Terakhir", "14 Hari Terakhir", "90 Hari Terakhir", "Semua Waktu", "Pilih Tanggal"],
                index=0,
                key="gf_period"
            )
        with gf4:
            gf_format = st.selectbox("Format", options=["Semua", "POST", "CAROUSEL", "REEL", "VIDEO", "ARTICLE", "PRODUCT"], index=0, key="gf_fmt")
        with gf5:
            gf_hashtag = st.selectbox("Tracker #Tag", options=["Semua"] + avail_hashtags, index=0, key="gf_tag")

        gf_date_from = None
        gf_date_to = datetime.date.today()
        if gf_period == "7 Hari Terakhir":
            gf_date_from = gf_date_to - datetime.timedelta(days=7)
        elif gf_period == "14 Hari Terakhir":
            gf_date_from = gf_date_to - datetime.timedelta(days=14)
        elif gf_period == "30 Hari Terakhir":
            gf_date_from = gf_date_to - datetime.timedelta(days=30)
        elif gf_period == "90 Hari Terakhir":
            gf_date_from = gf_date_to - datetime.timedelta(days=90)
        elif gf_period == "Pilih Tanggal":
            dcol1, dcol2, _ = st.columns([1, 1, 2])
            with dcol1:
                gf_date_from = st.date_input("Dari (WIB)", value=gf_date_to - datetime.timedelta(days=30), key="gf_dfrom")
            with dcol2:
                gf_date_to = st.date_input("Sampai (WIB)", value=gf_date_to, key="gf_dto")
        else:
            gf_date_to = None

        opt_col0, opt_col1, opt_col2 = st.columns([0.9, 1.3, 1.8])
        with opt_col0:
            gf_platform = st.selectbox(
                "Platform",
                options=["Semua", "Instagram", "TikTok", "YouTube", "ONM", "Facebook", "X", "Threads", "LinkedIn", "Shopee", "Google Maps"],
                index=0,
                key="gf_plat"
            )
        with opt_col1:
            gf_exclude_outliers = st.checkbox(
                "Kecualikan post outlier / viral ekstrem (>3.5x median)",
                value=False,
                key="gf_no_outlier"
            )

    ownership_arg = "Semua" if gf_scope.startswith("Benchmark") else gf_scope
    period_str = (
        f"{gf_date_from.strftime('%Y-%m-%d')} s/d {gf_date_to.strftime('%Y-%m-%d')}"
        if gf_date_from and gf_date_to else gf_period
    )
    filter_summary_label = f"{gf_scope} · Platform: {gf_platform} · Akun: {gf_account} · {period_str} · Format: {gf_format}"
    if gf_hashtag != "Semua":
        filter_summary_label += f" · {gf_hashtag}"
    if gf_exclude_outliers:
        filter_summary_label += " · Tanpa Outlier"

    with get_db() as db:
        analytics = compute_workspace_analytics(
            db=db,
            workspace_id=active_ws.id,
            ownership_filter=ownership_arg,
            account_filter=gf_account,
            date_from=gf_date_from,
            date_to=gf_date_to,
            hashtag_filter=gf_hashtag,
            format_filter=gf_format,
            exclude_outliers=gf_exclude_outliers,
            platform_filter=gf_platform
        )

    with opt_col2:
        outlier_list = analytics.get("excluded_outliers", [])
        notes = [f"Filter aktif: **{filter_summary_label}**"]
        if outlier_list:
            notes.append(f"{len(outlier_list)} post outlier dikecualikan")
        st.caption(" · ".join(notes))

    tab_overview, tab_stream, tab_marketplace, tab_ai = st.tabs([
        "Overview",
        "Stream Preview",
        "Marketplace Trends",
        "AI Assistant & Report"
    ])

    # ==========================================================================
    # TAB 1: OVERVIEW (WIDGET BENCHMARK TERPISAH & GRAFIK PUTIH PROFESIONAL)
    # ==========================================================================
    with tab_overview:
        if not analytics["has_data"]:
            with get_db() as db:
                all_p_cnt = db.query(Post).filter(Post.workspace_id == active_ws.id).count()
                min_dt = db.query(Post.posted_at).filter(Post.workspace_id == active_ws.id).order_by(Post.posted_at.asc()).first()
                max_dt = db.query(Post.posted_at).filter(Post.workspace_id == active_ws.id).order_by(Post.posted_at.desc()).first()
            hint_range = ""
            if all_p_cnt > 0 and min_dt and max_dt and min_dt[0] and max_dt[0]:
                d_min_s = (min_dt[0] + datetime.timedelta(hours=7)).strftime("%Y-%m-%d")
                d_max_s = (max_dt[0] + datetime.timedelta(hours=7)).strftime("%Y-%m-%d")
                hint_range = f" (Data project tersimpan antara **{d_min_s} s/d {d_max_s}**, total {all_p_cnt} postingan)"
            st.info(
                f"Tidak ada postingan pada filter `{filter_summary_label}`.{hint_range} "
                "Ubah Rentang Waktu / Filter di atas untuk melihat seluruh data."
            )
            if all_p_cnt > 0 and st.session_state.get("gf_period") != "Semua Waktu":
                def _reset_to_all_time():
                    st.session_state["gf_period"] = "Semua Waktu"
                    st.session_state["gf_plat"] = "Semua"
                    st.session_state["gf_acc"] = "Semua"
                    st.session_state["gf_fmt"] = "Semua"
                    st.session_state["gf_tag"] = "Semua"
                st.button("Tampilkan Semua Data Project Ini", on_click=_reset_to_all_time, type="primary")
        else:
            k = analytics["kpis"]
            bvc = analytics.get("brand_vs_competitor", {})
            own_s = bvc.get("own", {})
            comp_s = bvc.get("competitor", {})
            is_benchmark = (
                gf_scope.startswith("Benchmark")
                and gf_account == "Semua"
                and own_s.get("total_posts", 0) > 0
                and comp_s.get("total_posts", 0) > 0
            )

            missing_f = bvc.get("missing_followers_accounts", [])
            if missing_f:
                st.warning(
                    f"Snapshot followers belum tersedia untuk: **{', '.join(missing_f)}** sehingga `ER (%)` akun tersebut ditandai N/A. "
                    "Jalankan **Tarik Ulang Data** agar metrik followers & ER terisi lengkap."
                )

            st.markdown("#### Ringkasan Performa")
            c1, c2, c3, c4 = st.columns(4)
            if is_benchmark:
                with c1:
                    with st.container(border=True):
                        st.metric(
                            "Engagement Brand vs Kompetitor",
                            f"{own_s['total_engagement']:,} vs {comp_s['total_engagement']:,}"
                        )
                        st.caption(
                            f"Share of Engagement: Brand {own_s['share_of_engagement']}% · Kompetitor {comp_s['share_of_engagement']}%"
                        )
                with c2:
                    with st.container(border=True):
                        own_er_txt = f"{own_s['avg_engagement_rate']}%" if own_s["avg_engagement_rate"] is not None else "N/A"
                        comp_er_txt = f"{comp_s['avg_engagement_rate']}%" if comp_s["avg_engagement_rate"] is not None else "N/A"
                        st.metric("Avg ER (Brand vs Komp)", f"{own_er_txt} vs {comp_er_txt}")
                        own_f = f"{own_s['total_followers']:,}" if own_s["total_followers"] > 0 else "N/A"
                        comp_f = f"{comp_s['total_followers']:,}" if comp_s["total_followers"] > 0 else "N/A"
                        st.caption(f"Followers: Brand {own_f} · Komp {comp_f}")
                with c3:
                    with st.container(border=True):
                        st.metric(
                            "Share of Voice & Talk",
                            f"Brand {own_s['share_of_voice']}%",
                            delta=f"{k['total_talk_captured']} komen publik"
                        )
                        st.caption(
                            f"Talk Brand {own_s['total_talk_captured']} ({own_s['admin_response_rate']}% dibalas) · "
                            f"Komp {comp_s['total_talk_captured']}"
                        )
                with c4:
                    with st.container(border=True):
                        st.metric(
                            "Konsistensi & Median",
                            f"{own_s['post_per_week']} vs {comp_s['post_per_week']} /mgg"
                        )
                        st.caption(
                            f"Median Eng/Post: Brand {own_s['median_engagement']} · Komp {comp_s['median_engagement']} ({k['total_posts']} post)"
                        )
            else:
                with c1:
                    with st.container(border=True):
                        st.metric("Total Engagement", f"{k['total_engagement']:,}")
                        extra_ss = (
                            f" · {k.get('total_saves', 0):,} Saves · {k.get('total_shares', 0):,} Shares"
                            if (k.get("total_saves", 0) + k.get("total_shares", 0)) > 0 else ""
                        )
                        st.caption(
                            f"{k['total_likes']:,} Likes · {k['total_comments_metric']:,} Komentar{extra_ss} · Median {k['median_engagement']}/post"
                        )
                with c2:
                    with st.container(border=True):
                        er_lbl = f"{k['avg_engagement_rate']}%" if any(
                            pd.notna(r) for r in analytics["account_comparison_df"]["Avg ER (%)"].tolist()
                        ) else "N/A"
                        st.metric("Avg. Engagement Rate", er_lbl)
                        foll_disp = f"{k['total_followers']:,}" if k["total_followers"] > 0 else "N/A"
                        st.caption(f"Followers terpantau: {foll_disp} · {k['total_views']:,} Total Views")
                with c3:
                    with st.container(border=True):
                        st.metric("Komentar Audiens Ter-scrape", f"{k['total_talk_captured']:,}")
                        st.caption(
                            f"{k['unique_talkers']:,} Unique Talkers · {k['admin_replies_count']} Balasan Admin ({k['admin_response_rate']}%)"
                        )
                with c4:
                    with st.container(border=True):
                        st.metric("Frekuensi Konten", f"{k['post_per_week']} Post / Minggu")
                        st.caption(f"Total {k['total_posts']} postingan pada periode filter")

            st.markdown("---")

            g1, g2 = st.columns(2)
            with g1:
                with st.container(border=True):
                    st.markdown("##### Tren Performa Harian")
                    tl_metric = st.radio(
                        "Metrik Tren",
                        options=["Engagement", "Likes", "Komentar", "Post Made"],
                        horizontal=True,
                        label_visibility="collapsed",
                        key="tl_metric"
                    )
                    tl_grp_df = analytics.get("timeline_by_group_df", pd.DataFrame())
                    tl_df = analytics["timeline_df"]
                    if is_benchmark and not tl_grp_df.empty:
                        fig_eng = px.line(
                            tl_grp_df, x="Tanggal", y=tl_metric, color="Tipe", markers=True,
                            color_discrete_map={"Brand Sendiri": "#4A7D80", "Kompetitor": "#FF5722"}
                        )
                        _plotly_light_layout(fig_eng, height=300)
                        st.plotly_chart(fig_eng, width="stretch")
                    elif not tl_df.empty:
                        fig_eng = go.Figure()
                        fig_eng.add_trace(go.Scatter(
                            x=tl_df["Tanggal"], y=tl_df[tl_metric],
                            mode="lines+markers", name=tl_metric, line=dict(color="#4A7D80", width=2.8),
                            marker=dict(color="#1E2330", size=6)
                        ))
                        if tl_metric != "Post Made":
                            fig_eng.add_trace(go.Bar(
                                x=tl_df["Tanggal"], y=tl_df["Post Made"],
                                name="Post Made", marker_color="rgba(148, 163, 184, 0.35)", yaxis="y2"
                            ))
                            fig_eng.update_layout(
                                yaxis=dict(title=tl_metric),
                                yaxis2=dict(title="Jumlah Post", overlaying="y", side="right", showgrid=False)
                            )
                        else:
                            fig_eng.update_layout(yaxis=dict(title="Jumlah Konten / Berita"))
                        _plotly_light_layout(fig_eng, height=300)
                        st.plotly_chart(fig_eng, width="stretch")

            with g2:
                with st.container(border=True):
                    st.markdown("##### Sentimen Komentar & Topik")
                    if is_benchmark:
                        pov_options = [
                            "Brand vs Kompetitor (Terpisah)",
                            "POV Peluang Bisnis",
                            "Gabungan Scope Aktif"
                        ]
                    else:
                        pov_options = ["POV Standar (Per Akun)", "POV Peluang Bisnis"]
                    if st.session_state.get("ov_sentiment_pov") not in pov_options:
                        st.session_state["ov_sentiment_pov"] = pov_options[0]
                    pov_choice = st.radio(
                        "Sudut Pandang Sentimen",
                        options=pov_options,
                        horizontal=True,
                        label_visibility="collapsed",
                        key="ov_sentiment_pov"
                    )
                    sub_g1, sub_g2 = st.columns(2)
                    with sub_g1:
                        if pov_choice == "Brand vs Kompetitor (Terpisah)":
                            s_grp = analytics.get("sentiment_by_group", {})
                            b_col1, b_col2 = st.columns(2)
                            for col_box, grp_k, grp_title in [
                                (b_col1, "own", "Brand Sendiri"),
                                (b_col2, "competitor", "Kompetitor")
                            ]:
                                with col_box:
                                    st.caption(grp_title)
                                    g_sc = s_grp.get(grp_k, {"positive": 0, "neutral": 0, "negative": 0})
                                    g_df = pd.DataFrame([
                                        {"Sentimen": "Positif", "Jumlah": g_sc["positive"]},
                                        {"Sentimen": "Netral", "Jumlah": g_sc["neutral"]},
                                        {"Sentimen": "Negatif", "Jumlah": g_sc["negative"]}
                                    ])
                                    if g_df["Jumlah"].sum() > 0:
                                        fig_g = px.pie(
                                            g_df, values="Jumlah", names="Sentimen", hole=0.55,
                                            color="Sentimen",
                                            color_discrete_map={"Positif": "#16A34A", "Netral": "#94A3B8", "Negatif": "#DC2626"}
                                        )
                                        _plotly_light_layout(fig_g, height=230, show_legend=(grp_k == "own"))
                                        st.plotly_chart(fig_g, width="stretch")
                                    else:
                                        st.info("0 komentar")
                        elif pov_choice.startswith("POV Peluang"):
                            pov_c = analytics.get("pov_sentiment_counts", {})
                            pov_df = pd.DataFrame([
                                {"Kategori POV": k_pov, "Jumlah": v_pov}
                                for k_pov, v_pov in pov_c.items() if v_pov > 0
                            ])
                            if not pov_df.empty:
                                fig_pov = px.bar(
                                    pov_df, x="Jumlah", y="Kategori POV", orientation="h",
                                    color="Kategori POV",
                                    color_discrete_map={
                                        "Brand Kita: Positif": "#16A34A",
                                        "Brand Kita: Keluhan/Risiko": "#E11D48",
                                        "Kompetitor Dikeluhkan (Peluang Kita)": "#4A7D80",
                                        "Kompetitor Dipuji (Ancaman/Benchmark)": "#FF5722",
                                        "Netral / Umum": "#94A3B8"
                                    }
                                )
                                _plotly_light_layout(fig_pov, height=270, show_legend=False)
                                fig_pov.update_layout(yaxis=dict(autorange="reversed"))
                                st.plotly_chart(fig_pov, width="stretch")
                            else:
                                st.info("Belum ada komentar untuk analisis POV.")
                        else:
                            sc = analytics["sentiment_counts"]
                            sent_df = pd.DataFrame([
                                {"Sentimen": "Positif", "Jumlah": sc["positive"]},
                                {"Sentimen": "Netral", "Jumlah": sc["neutral"]},
                                {"Sentimen": "Negatif", "Jumlah": sc["negative"]}
                            ])
                            if sent_df["Jumlah"].sum() > 0:
                                fig_sent = px.pie(
                                    sent_df, values="Jumlah", names="Sentimen", hole=0.55,
                                    color="Sentimen",
                                    color_discrete_map={"Positif": "#16A34A", "Netral": "#94A3B8", "Negatif": "#DC2626"}
                                )
                                _plotly_light_layout(fig_sent, height=270)
                                st.plotly_chart(fig_sent, width="stretch")
                            else:
                                st.info("Belum ada komentar audiens.")
                    with sub_g2:
                        topic_df = analytics["topic_counts_df"]
                        if not topic_df.empty:
                            fig_top = px.bar(
                                topic_df.head(6), x="Jumlah", y="Topik", orientation="h",
                                color_discrete_sequence=["#4A7D80"]
                            )
                            _plotly_light_layout(fig_top, height=270, show_legend=False)
                            fig_top.update_layout(yaxis=dict(autorange="reversed"))
                            st.plotly_chart(fig_top, width="stretch")
                        else:
                            st.info("Topik muncul setelah ada komentar.")

            g3, g4 = st.columns(2)
            with g3:
                with st.container(border=True):
                    st.markdown("##### Performa Format Konten (REEL vs POST)")
                    fmt_df = analytics["format_comparison_df"]
                    if not fmt_df.empty:
                        fmt_metric = st.radio(
                            "Statistik Format",
                            options=["Median Engagement", "Rata-rata Likes & Komentar"],
                            horizontal=True,
                            label_visibility="collapsed",
                            key="fmt_stat_mode"
                        )
                        if fmt_metric == "Median Engagement":
                            fig_fmt = px.bar(
                                fmt_df, x="Format", y=["Median Engagement", "Rata-rata Engagement"],
                                barmode="group", color_discrete_sequence=["#1E2330", "#76ABAE"]
                            )
                        else:
                            fig_fmt = px.bar(
                                fmt_df, x="Format", y=["Rata-rata Likes", "Rata-rata Komentar"],
                                barmode="group", color_discrete_sequence=["#4A7D80", "#FF5722"]
                            )
                        _plotly_light_layout(fig_fmt, height=250)
                        st.plotly_chart(fig_fmt, width="stretch")
                        st.dataframe(fmt_df, width="stretch", hide_index=True)
                        reel_rows = fmt_df[fmt_df["Format"] == "REEL"]
                        if not reel_rows.empty and float(reel_rows["Rata-rata Views"].iloc[0] or 0) == 0:
                            st.caption("Catatan: Reel views bernilai 0 pada data ini karena belum terekam saat sesi publik.")

            with g4:
                with st.container(border=True):
                    st.markdown("##### Waktu Posting Terbaik (WIB)")
                    bt_df = analytics["best_time_df"]
                    bd_df = analytics.get("best_day_df", pd.DataFrame())
                    hm_df = analytics.get("best_time_heatmap_df", pd.DataFrame())

                    bt_c1, bt_c2 = st.columns([1.8, 1])
                    with bt_c1:
                        bt_mode = st.radio(
                            "Tampilan Waktu",
                            options=["Per Jam (WIB)", "Per Hari", "Heatmap"],
                            horizontal=True,
                            label_visibility="collapsed",
                            key="bt_view_mode"
                        )
                    with bt_c2:
                        bt_stat = st.selectbox(
                            "Agregasi",
                            options=["Median Engagement", "Rata-rata Engagement"],
                            index=0,
                            label_visibility="collapsed",
                            key="bt_stat_mode"
                        )

                    if bt_mode == "Per Jam (WIB)" and not bt_df.empty:
                        bt_plot = bt_df.copy()
                        bt_plot["Jam Label"] = bt_plot["Jam (WIB)"].apply(lambda h: f"{int(h):02d}:00")
                        fig_bt = px.bar(
                            bt_plot, x="Jam Label", y=bt_stat,
                            hover_data=["Jumlah Post", "Likes", "Komentar"],
                            color=bt_stat,
                            color_continuous_scale=["#DCECEC", "#76ABAE", "#1E2330"]
                        )
                        _plotly_light_layout(fig_bt, height=260, show_legend=False)
                        st.plotly_chart(fig_bt, width="stretch")
                        best_row = bt_df.sort_values(bt_stat, ascending=False).iloc[0]
                        st.caption(
                            f"Jam optimal ({bt_stat}): Pukul {int(best_row['Jam (WIB)']):02d}:00 WIB "
                            f"({best_row[bt_stat]} engagement/post dari {int(best_row['Jumlah Post'])} post)."
                        )
                    elif bt_mode == "Per Hari" and not bd_df.empty:
                        fig_bd = px.bar(
                            bd_df, x="Hari", y=bt_stat,
                            hover_data=["Jumlah Post", "Likes", "Komentar"],
                            color=bt_stat,
                            color_continuous_scale=["#DCECEC", "#76ABAE", "#1E2330"]
                        )
                        _plotly_light_layout(fig_bd, height=260, show_legend=False)
                        st.plotly_chart(fig_bd, width="stretch")
                        best_d = bd_df.sort_values(bt_stat, ascending=False).iloc[0]
                        st.caption(f"Hari optimal ({bt_stat}): {best_d['Hari']} ({best_d[bt_stat]} engagement/post).")
                    elif bt_mode == "Heatmap" and not hm_df.empty:
                        hm_plot = hm_df.copy()
                        hm_plot.columns = [f"{int(c):02d}:00" for c in hm_plot.columns]
                        fig_hm = px.imshow(
                            hm_plot, aspect="auto", color_continuous_scale=["#FAF8F5", "#76ABAE", "#1E2330"],
                            labels=dict(x="Jam (WIB)", y="Hari", color="Median Eng")
                        )
                        _plotly_light_layout(fig_hm, height=280, show_legend=False)
                        st.plotly_chart(fig_hm, width="stretch")

            # --- ROW BARU: PETA CONTENT PILLAR & FORMULA KONTEN vs PELUANG BELUM DIBALAS & SUPERFANS ---
            ov_deep = analytics.get("overview_insights") or {}
            d_col1, d_col2 = st.columns([1.15, 1.15])

            with d_col1:
                with st.container(border=True):
                    st.markdown("##### Peta Content Pillar & Formula Efektivitas Konten")
                    cf_view = st.radio(
                        "Dimensi Strategi Konten",
                        options=["Adu Content Pillar", "Formula Caption & CTA", "Durasi Video & Platform"],
                        horizontal=True,
                        label_visibility="collapsed",
                        key="ov_content_formula_mode"
                    )

                    if cf_view == "Adu Content Pillar":
                        pil_cmp_df = ov_deep.get("pillar_comparison_df", pd.DataFrame())
                        if not pil_cmp_df.empty:
                            pil_metric = st.selectbox(
                                "Metrik Pillar",
                                options=["Median Engagement", "Porsi (%)", "Jumlah Post"],
                                index=0,
                                label_visibility="collapsed",
                                key="ov_pil_metric"
                            )
                            fig_pc = px.bar(
                                pil_cmp_df,
                                x=pil_metric,
                                y="Content Pillar",
                                color="Tipe",
                                barmode="group",
                                orientation="h",
                                hover_data=["Jumlah Post", "Porsi (%)", "Median Engagement", "Rata-rata Komentar"],
                                color_discrete_map={"Brand Sendiri": "#4A7D80", "Kompetitor": "#FF5722"}
                            )
                            _plotly_light_layout(fig_pc, height=270)
                            fig_pc.update_layout(yaxis=dict(autorange="reversed"))
                            st.plotly_chart(fig_pc, width="stretch")
                        else:
                            st.info("Belum ada data postingan untuk memetakan Content Pillar.")

                    elif cf_view == "Formula Caption & CTA":
                        form_df = ov_deep.get("content_formula_df", pd.DataFrame())
                        if not form_df.empty:
                            fig_cf = px.bar(
                                form_df,
                                x="Median Engagement",
                                y="Kategori",
                                color="Faktor Konten",
                                orientation="h",
                                text="Rata-rata Komentar",
                                hover_data=["Jumlah Post", "Rata-rata Komentar"],
                                color_discrete_sequence=["#1E2330", "#4A7D80", "#FF5722"]
                            )
                            fig_cf.update_traces(texttemplate="%{text} komen/post", textposition="outside")
                            _plotly_light_layout(fig_cf, height=255)
                            fig_cf.update_layout(yaxis=dict(autorange="reversed"))
                            st.plotly_chart(fig_cf, width="stretch")
                            st.dataframe(form_df, width="stretch", hide_index=True)
                        else:
                            st.info("Belum cukup variasi postingan untuk menghitung formula konten.")

                    else:
                        dur_df = ov_deep.get("duration_insights_df", pd.DataFrame())
                        plat_bd_df = ov_deep.get("platform_breakdown_df", pd.DataFrame())
                        if not dur_df.empty:
                            st.caption("**Durasi Video Optimal (Reels / TikTok / YouTube):**")
                            st.dataframe(dur_df, width="stretch", hide_index=True)
                        else:
                            st.caption("Durasi video belum terekam pada data lama — akan otomatis terisi saat menarik video TikTok, YouTube, atau Reels baru.")
                        if not plat_bd_df.empty:
                            st.caption("**Kontribusi Performa per Platform:**")
                            st.dataframe(plat_bd_df, width="stretch", hide_index=True)

            with d_col2:
                with st.container(border=True):
                    st.markdown("##### Peluang Belum Dibalas & Komunitas Audiens")
                    aud_view = st.radio(
                        "Mode Interaksi Audiens",
                        options=["Peluang & Keluhan Belum Dibalas", "Superfans & Irisan Audiens"],
                        horizontal=True,
                        label_visibility="collapsed",
                        key="ov_aud_insight_mode"
                    )

                    if aud_view == "Peluang & Keluhan Belum Dibalas":
                        sla = ov_deep.get("response_sla") or {}
                        unans_df = ov_deep.get("unanswered_leads_df", pd.DataFrame())
                        sla_txt = (
                            f"Rata-rata balas admin: **{sla['avg_reply_hours']} jam**"
                            if sla.get("avg_reply_hours") is not None
                            else "Belum ada balasan admin ber-timestamp"
                        )
                        st.caption(
                            f"Brand Sendiri belum dibalas: **{sla.get('unanswered_own_count', 0)} komentar penting** · "
                            f"Total di filter ini: **{sla.get('unanswered_actionable_count', 0)}** · {sla_txt}"
                        )
                        if not unans_df.empty:
                            st.dataframe(
                                unans_df[[
                                    "Prioritas", "Akun Post", "Penulis", "Topik", "Komentar", "Waktu (WIB)", "Link"
                                ]],
                                width="stretch",
                                height=265,
                                hide_index=True,
                                column_config={"Link": st.column_config.LinkColumn("Link", display_text="Buka")}
                            )
                        else:
                            st.success("Tidak ada komentar pertanyaan/harga/keluhan yang tertinggal tanpa balasan pada filter ini.")

                    else:
                        ovl_df = ov_deep.get("audience_overlap_df", pd.DataFrame())
                        sf_df = ov_deep.get("superfans_df", pd.DataFrame())
                        if not ovl_df.empty:
                            st.info(
                                f"Terdeteksi **{len(ovl_df)} akun audiens** yang aktif berkomentar di **Brand Sendiri sekaligus Kompetitor**!"
                            )
                            st.dataframe(ovl_df, width="stretch", height=120, hide_index=True)
                        else:
                            st.caption("Irisan audiens: Belum ditemukan akun yang sama-sama berkomentar di Brand Sendiri & Kompetitor pada periode ini.")

                        if not sf_df.empty:
                            st.caption("**Top Komentator Paling Aktif (Superfans / Advocates):**")
                            st.dataframe(sf_df, width="stretch", height=215, hide_index=True)
                        else:
                            st.info("Belum ada data penulis komentar audiens.")

            g5, g6 = st.columns([1.65, 1])
            with g5:
                with st.container(border=True):
                    st.markdown("##### Benchmark Kompetitif Antar Akun")
                    acc_df = analytics["account_comparison_df"]
                    if not acc_df.empty:
                        acc_disp = acc_df.copy()
                        acc_disp["Followers"] = acc_disp["Followers"].apply(lambda v: f"{int(v):,}" if pd.notna(v) else "Belum ditarik")
                        acc_disp["Avg ER (%)"] = acc_disp["Avg ER (%)"].apply(lambda v: f"{v}%" if pd.notna(v) else "N/A")
                        st.dataframe(acc_disp, width="stretch", hide_index=True)
            with g6:
                with st.container(border=True):
                    st.markdown("##### Snapshot & Tren Followers")
                    fh_df = analytics["followers_history_df"]
                    unique_snap_times = fh_df["Waktu (WIB)"].nunique() if not fh_df.empty else 0
                    if unique_snap_times >= 2:
                        fig_fol = px.line(fh_df, x="Waktu (WIB)", y="Followers", color="Akun", markers=True)
                        _plotly_light_layout(fig_fol, height=260)
                        st.plotly_chart(fig_fol, width="stretch")
                    elif not fh_df.empty:
                        st.dataframe(fh_df, width="stretch", hide_index=True)
                        st.caption("Grafik garis tren otomatis muncul setelah minimal 2x penarikan di waktu berbeda.")
                    else:
                        st.info("Belum ada snapshot followers untuk filter ini.")

            if analytics["anomalies"]:
                with st.container(border=True):
                    st.markdown("##### Deteksi Lonjakan Konten (Breakout >= 2x Median)")
                    for a in analytics["anomalies"]:
                        link_suffix = f" · [Buka Konten]({a['Link']})" if a.get("Link") else ""
                        st.info(
                            f"**{a['Akun']}** ({a['Format']} · {a['Tanggal']}): **{a['Engagement']:,} engagement "
                            f"({a['Multiplier']}x median akun)** — \"{a['Caption']}...\"{link_suffix}"
                        )

            b1, b2 = st.columns([1.5, 1])
            with b1:
                with st.container(border=True):
                    st.markdown("##### Top Konten Berdasarkan Engagement")
                    raw_tp = analytics["top_posts_df"].copy()
                    tp_cols = []
                    if "Cover" in raw_tp.columns and raw_tp["Cover"].notna().any():
                        tp_cols.append("Cover")
                    tp_cols.extend(["Akun", "Tipe", "Format"])
                    if "Pilar" in raw_tp.columns:
                        tp_cols.append("Pilar")
                    tp_cols.extend(["Tanggal Jam (WIB)", "Likes", "Komentar", "Views Reel"])
                    if "Saves" in raw_tp.columns and (raw_tp["Saves"].sum() + raw_tp["Shares"].sum()) > 0:
                        tp_cols.extend(["Saves", "Shares"])
                    if "Durasi (dtk)" in raw_tp.columns and pd.to_numeric(raw_tp["Durasi (dtk)"], errors="coerce").fillna(0).gt(0).any():
                        tp_cols.append("Durasi (dtk)")
                    tp_cols.extend(["ER (%)", "Caption", "Link"])

                    tp_df = raw_tp[tp_cols].copy()
                    tp_df["ER (%)"] = tp_df["ER (%)"].apply(lambda v: f"{v}%" if pd.notna(v) else "N/A")
                    tp_col_cfg = {"Link": st.column_config.LinkColumn("Link", display_text="Buka Konten")}
                    if "Cover" in tp_cols:
                        tp_col_cfg["Cover"] = st.column_config.ImageColumn("Cover", width="small")
                    st.dataframe(
                        tp_df, width="stretch", hide_index=True,
                        column_config=tp_col_cfg
                    )
            with b2:
                with st.container(border=True):
                    st.markdown("##### Top Hashtag, Collab & Audio")
                    top_aud_df = (analytics.get("overview_insights") or {}).get("top_audio_df", pd.DataFrame())
                    if not top_aud_df.empty:
                        th_t1, th_t2, th_t3 = st.tabs(["Hashtag", "Collab", "Audio / Musik"])
                    else:
                        th_t1, th_t2 = st.tabs(["Hashtag", "Partner Collab"])
                        th_t3 = None
                    with th_t1:
                        if not analytics["top_hashtags_df"].empty:
                            st.dataframe(analytics["top_hashtags_df"].head(7), width="stretch", hide_index=True)
                        else:
                            st.caption("Belum ada hashtag pada filter ini.")
                    with th_t2:
                        if not analytics["top_mentions_df"].empty:
                            st.dataframe(analytics["top_mentions_df"].head(7), width="stretch", hide_index=True)
                        else:
                            st.caption("Belum ada mention/kolaborasi pada filter ini.")
                    if th_t3 is not None:
                        with th_t3:
                            st.dataframe(top_aud_df.head(7), width="stretch", hide_index=True)

            kw_col, nc_col = st.columns([1.0, 1.4])
            with kw_col:
                with st.container(border=True):
                    st.markdown("##### Kata Kunci Dominan di Komentar Audiens")
                    kw_df = analytics.get("top_keywords_df", pd.DataFrame())
                    if not kw_df.empty:
                        fig_kw = px.bar(
                            kw_df.head(10), x="Total", y="Kata Kunci", orientation="h",
                            hover_data=["Brand Sendiri", "Kompetitor"],
                            color_discrete_sequence=["#4A7D80"]
                        )
                        _plotly_light_layout(fig_kw, height=260, show_legend=False)
                        fig_kw.update_layout(yaxis=dict(autorange="reversed"))
                        st.plotly_chart(fig_kw, width="stretch")
                    else:
                        st.info("Kata kunci komentar akan muncul setelah komentar audiens ter-scrape.")
            with nc_col:
                with st.container(border=True):
                    st.markdown("##### Sorotan Komentar Penting (Keluhan, Harga & Pertanyaan)")
                    notable = analytics.get("notable_comments", [])
                    if notable:
                        nc_df = pd.DataFrame(notable[:8])[[
                            "Akun Post", "Tipe Akun", "Penulis", "Sentimen", "Topik", "Komentar", "Link Komentar"
                        ]]
                        st.dataframe(
                            nc_df, width="stretch", height=260, hide_index=True,
                            column_config={"Link Komentar": st.column_config.LinkColumn("Link", display_text="Lihat")}
                        )
                    else:
                        st.info("Belum ada komentar dengan topik harga, pertanyaan, atau keluhan pada filter aktif.")

            # --- ROW: KUALITAS AUDIENS & DETEKSI FAKE ENGAGEMENT (KOL) ---
            kol_q = analytics.get("kol_quality") or {}
            with st.container(border=True):
                st.markdown("##### Kualitas Audiens & Deteksi Fake Engagement (KOL)")
                kol_df = kol_q.get("accounts_df")
                pod_df = kol_q.get("pod_suspects_df")
                if kol_q.get("has_data") and isinstance(kol_df, pd.DataFrame) and not kol_df.empty:
                    st.caption(f"Status Evaluasi KOL: **{kol_q.get('summary_status', 'PARTIAL')}**")
                    kol_disp = kol_df.copy()
                    for col_na in ["Followers", "Following", "Rasio F/F", "Avg ER (%)", "Benchmark ER (%)", "Skor Keaslian Followers", "Skor Komentar Organik"]:
                        if col_na in kol_disp.columns:
                            kol_disp[col_na] = kol_disp[col_na].apply(
                                lambda v: "N/A" if pd.isna(v) else (f"{int(v):,}" if isinstance(v, (int,)) or (isinstance(v, float) and v.is_integer() and col_na in ("Followers", "Following", "Skor Keaslian Followers", "Skor Komentar Organik")) else f"{v}")
                            )
                    st.dataframe(kol_disp, width="stretch", hide_index=True)
                    if isinstance(pod_df, pd.DataFrame) and not pod_df.empty:
                        st.warning(f"Terdeteksi **{len(pod_df)} akun komentator** berpola pengulangan / engagement pod (arisan).")
                        st.dataframe(pod_df.head(10), width="stretch", hide_index=True)
                    for knote in (kol_q.get("notes") or []):
                        st.caption(f"• {knote}")
                else:
                    st.info(
                        "Kualitas Audiens & Deteksi Fake Engagement (KOL): **N/A**. "
                        "Butuh minimal snapshot followers > 0 untuk akun sosial atau >= 5 komentar audiens per akun."
                    )

            # --- ROW: RINGKASAN TREN PRODUK MARKETPLACE (SHOPEE) ---
            mkt_ov = analytics.get("marketplace_trends") or {}
            with st.container(border=True):
                st.markdown("##### Tren Produk Marketplace (Shopee)")
                if mkt_ov.get("has_data"):
                    mk = mkt_ov.get("kpis") or {}
                    mc1, mc2, mc3, mc4 = st.columns(4)
                    mc1.metric("Produk Terpantau", f"{int(mk.get('total_products', 0)):,}")
                    mc2.metric("Total Terjual", f"{int(mk['total_sold']):,}" if mk.get("total_sold") is not None else "N/A")
                    mc3.metric("Rata-rata Harga", f"Rp {int(mk['avg_price']):,}" if mk.get("avg_price") is not None else "N/A")
                    mc4.metric("Rata-rata Rating", f"{mk['avg_rating']}" if mk.get("avg_rating") is not None else "N/A")
                    tp_ov = mkt_ov.get("trending_products_df")
                    if isinstance(tp_ov, pd.DataFrame) and not tp_ov.empty:
                        st.dataframe(tp_ov.head(5), width="stretch", hide_index=True, column_config={"Link": st.column_config.LinkColumn("Link", display_text="Buka")})
                    st.caption("Lihat rincian per kata kunci/toko dan friksi pembeli di tab **Marketplace Trends**.")
                else:
                    sp_sess = get_session_status("shopee")
                    sp_stat = "Aktif" if sp_sess["authenticated"] else "Belum dikonfigurasi (Mode Publik / Opsional)"
                    st.caption(
                        f"Status Sesi Shopee: **{sp_stat}** · Tren Produk Marketplace: **N/A** — "
                        f"{mkt_ov.get('status_note', 'Tambahkan kata kunci produk atau toko Shopee di Manage Objects.')}"
                    )

            # --- ROW: RINGKASAN REVIEW GOOGLE MAPS (UMKM / LOKASI) ---
            gm_ov = analytics.get("gmaps_summary") or {}
            with st.container(border=True):
                st.markdown("##### Ringkasan Review Google Maps")
                if gm_ov.get("has_data"):
                    gk = gm_ov.get("kpis") or {}
                    gc1, gc2, gc3, gc4 = st.columns(4)
                    gc1.metric("Ulasan Google Maps", f"{int(gk.get('total_reviews', 0)):,}")
                    gc2.metric("Rata-rata Rating", f"{gk['avg_rating']} / 5" if gk.get("avg_rating") is not None else "N/A")
                    gc3.metric("Ulasan <=3 Bintang", f"{int(gk.get('low_rating_count', 0)):,}")
                    gc4.metric("Respon Pemilik", f"{gk['owner_reply_rate']}%" if gk.get("owner_reply_rate") is not None else "N/A")
                    gp_df = gm_ov.get("places_df")
                    if isinstance(gp_df, pd.DataFrame) and not gp_df.empty:
                        st.dataframe(gp_df, width="stretch", hide_index=True)
                    gr_df = gm_ov.get("reviews_df")
                    if isinstance(gr_df, pd.DataFrame) and not gr_df.empty:
                        st.dataframe(
                            gr_df.head(6),
                            width="stretch",
                            hide_index=True,
                            column_config={"Link": st.column_config.LinkColumn("Link", display_text="Buka")},
                        )
                else:
                    st.caption(
                        "Review Google Maps: **N/A** — Tambahkan nama tempat atau URL Google Maps (misal `gmaps:Nama Kafe`) "
                        "di **Manage Objects** untuk memantau ulasan & rating pelanggan sekitar."
                    )

    # ==========================================================================
    # TAB 2: STREAM PREVIEW (TERHUBUNG GLOBAL FILTER, KOREKSI SENTIMEN & CSV)
    # ==========================================================================
    with tab_stream:
        st.markdown("#### Stream Preview — Data Mentah")
        st.caption(f"Menampilkan komentar & postingan sesuai Global Filter aktif: `{filter_summary_label}`.")

        with get_db() as db:
            stream_q = (
                db.query(
                    Post.post_id,
                    Post.platform,
                    Post.source_stream_type,
                    Post.post_type,
                    Post.post_url,
                    Post.hashtags,
                    Post.mentions,
                    Post.posted_at,
                    Post.last_scraped_at,
                    Post.created_at,
                    Post.brand_name,
                    Post.author_username,
                    Post.brand_type,
                    Post.likes_count,
                    Post.comments_count,
                    Post.views_count,
                    Post.content_text,
                    Comment.id.label("comment_pk"),
                    Comment.author,
                    Comment.text_raw,
                    Comment.comment_url,
                    Comment.is_brand_reply,
                    Comment.commented_at,
                    CommentAnalysis.sentiment,
                    CommentAnalysis.topic,
                    CommentAnalysis.is_manual_sentiment
                )
                .outerjoin(Comment, Post.id == Comment.post_id)
                .outerjoin(CommentAnalysis, Comment.id == CommentAnalysis.comment_id)
                .filter(Post.workspace_id == active_ws.id)
            )
            if gf_platform != "Semua":
                stream_q = stream_q.filter(Post.platform == normalize_platform_name(gf_platform))
            if ownership_arg == "Brand Sendiri":
                stream_q = stream_q.filter(Post.brand_type == "own")
            elif ownership_arg == "Kompetitor":
                stream_q = stream_q.filter(Post.brand_type == "competitor")
            if gf_account != "Semua":
                stream_q = stream_q.filter(Post.brand_name == gf_account.lstrip("@"))
            if gf_format in ("POST", "CAROUSEL", "REEL", "VIDEO", "ARTICLE", "PRODUCT", "REVIEW"):
                stream_q = stream_q.filter(Post.post_type == gf_format.lower())
            if gf_date_from:
                stream_q = stream_q.filter(Post.posted_at >= (datetime.datetime.combine(gf_date_from, datetime.time.min) - datetime.timedelta(hours=7)))
            if gf_date_to:
                stream_q = stream_q.filter(Post.posted_at <= (datetime.datetime.combine(gf_date_to, datetime.time.max) - datetime.timedelta(hours=7)))

            records = stream_q.all()

            snaps_latest = {}
            for s in db.query(ProfileSnapshot).filter(ProfileSnapshot.workspace_id == active_ws.id).order_by(ProfileSnapshot.captured_at.desc()).all():
                s_key = ((s.platform or "instagram").lower(), s.username.lower())
                if s_key not in snaps_latest and s.followers_count:
                    snaps_latest[s_key] = s.followers_count

            df_rows = []
            for r in records:
                if gf_hashtag != "Semua":
                    if not (isinstance(r.hashtags, list) and any(t.lower() == gf_hashtag.lower() for t in r.hashtags)):
                        continue
                plat_low = (r.platform or "instagram").lower()
                fallback_post_url = resolve_post_url(
                    platform=plat_low,
                    post_id=r.post_id,
                    brand_name=r.brand_name,
                    post_type=r.post_type,
                    post_url=None,
                    author_username=getattr(r, "author_username", None),
                )
                post_link = r.post_url or fallback_post_url
                comment_link = r.comment_url or post_link

                hashtags_str = " ".join(r.hashtags) if isinstance(r.hashtags, list) and r.hashtags else "-"
                mentions_str = " ".join(r.mentions) if isinstance(r.mentions, list) and r.mentions else "-"
                author_display = "-"
                if r.author:
                    author_display = f"@{r.author} [Admin]" if r.is_brand_reply else f"@{r.author}"

                foll = snaps_latest.get((plat_low, r.brand_name.lower()), 0)
                er_str = f"{round(((int(r.likes_count or 0) + int(r.comments_count or 0)) / foll) * 100, 2)}%" if foll > 0 else "N/A"
                dt_wib = (r.posted_at + datetime.timedelta(hours=7)) if r.posted_at else None
                scraped_ts = r.last_scraped_at or r.created_at or r.posted_at

                sent_str = "-"
                sent_mode_str = "-"
                if r.text_raw:
                    sent_str = (r.sentiment or "neutral").capitalize()
                    sent_mode_str = "Manual" if r.is_manual_sentiment else "Auto"

                creator_raw = getattr(r, "author_username", None) or (r.brand_name if (r.source_stream_type or "account") == "account" and plat_low != "onm" else None)
                if creator_raw:
                    creator_disp = creator_raw if plat_low in ("onm", "youtube") and " " in creator_raw else f"@{creator_raw.lstrip('@')}"
                else:
                    creator_disp = "-"

                df_rows.append({
                    "_comment_pk": r.comment_pk,
                    "Platform": plat_low.upper() if plat_low == "onm" else plat_low.capitalize(),
                    "Tanggal Post (WIB)": dt_wib.strftime("%Y-%m-%d %H:%M") if dt_wib else "-",
                    "Format": (r.post_type or "post").upper(),
                    "Akun Target": format_object_label(r.brand_name, getattr(r, "source_stream_type", None)),
                    "Kreator / Sumber": creator_disp,
                    "Tipe Akun": "Brand Sendiri" if r.brand_type == "own" else "Kompetitor",
                    "Likes": r.likes_count,
                    "Total Komen": r.comments_count,
                    "Views Reel": int(r.views_count or 0),
                    "ER (%)": er_str,
                    "Penulis Komentar": author_display,
                    "Teks Komentar Asli": r.text_raw if r.text_raw else "(0 komentar / belum terbuka)",
                    "Sentimen": sent_str,
                    "Mode Sentimen": sent_mode_str,
                    "Topik": r.topic or ("-" if not r.text_raw else "Obrolan Umum"),
                    "Link Komentar": comment_link if r.text_raw else None,
                    "Hashtags": hashtags_str,
                    "Mentions / Collab": mentions_str,
                    "Caption Postingan": r.content_text,
                    "Link Konten": post_link,
                    "_scraped_sort": scraped_ts.timestamp() if scraped_ts else 0.0,
                    "_posted_sort": r.posted_at.timestamp() if r.posted_at else 0.0
                })

            df = pd.DataFrame(df_rows)
            if df.empty:
                st.info("Tidak ada data komentar atau postingan yang cocok dengan Global Filter di atas.")
            else:
                col_f1, col_f2, col_f3 = st.columns([1.1, 1.2, 1.8])
                with col_f1:
                    selected_sent = st.selectbox("Filter Sentimen", options=["Semua", "Positive", "Neutral", "Negative"], key="st_sent")
                with col_f2:
                    sort_mode = st.selectbox("Urutkan", options=["Tanggal Post Terbaru", "Baru Ditarik"], key="st_sort")
                with col_f3:
                    search_query = st.text_input("Cari Teks Komentar / Caption", placeholder="Ketik kata kunci...", key="st_search")

                fdf = df.copy()
                if selected_sent != "Semua":
                    fdf = fdf[fdf["Sentimen"] == selected_sent]
                if search_query.strip():
                    ql = search_query.strip().lower()
                    fdf = fdf[
                        fdf["Teks Komentar Asli"].str.lower().str.contains(ql, na=False) |
                        fdf["Caption Postingan"].str.lower().str.contains(ql, na=False) |
                        fdf["Hashtags"].str.lower().str.contains(ql, na=False)
                    ]

                if sort_mode == "Baru Ditarik":
                    fdf = fdf.sort_values(by=["_scraped_sort", "_posted_sort"], ascending=[False, False])
                else:
                    fdf = fdf.sort_values(by=["_posted_sort", "_scraped_sort"], ascending=[False, False])

                display_cols = [
                    "Platform", "Tanggal Post (WIB)", "Format", "Akun Target", "Kreator / Sumber", "Tipe Akun", "Likes", "Total Komen",
                    "Views Reel", "ER (%)", "Penulis Komentar", "Teks Komentar Asli", "Sentimen", "Mode Sentimen", "Topik",
                    "Link Komentar", "Hashtags", "Mentions / Collab", "Caption Postingan", "Link Konten"
                ]

                st.caption(f"Menampilkan {len(fdf):,} baris dari total {len(df):,} baris pada filter aktif.")
                st.dataframe(
                    fdf[display_cols],
                    width="stretch",
                    height=440,
                    hide_index=True,
                    column_config={
                        "Link Komentar": st.column_config.LinkColumn("Link Komentar", display_text="Lihat Komentar"),
                        "Link Konten": st.column_config.LinkColumn("Link Konten", display_text="Buka Konten")
                    }
                )

                col_dl, col_view = st.columns([1.4, 3])
                with col_dl:
                    csv_data = fdf[display_cols].to_csv(index=False).encode("utf-8")
                    st.download_button(
                        label="Export CSV Lengkap",
                        data=csv_data,
                        file_name=f"export_{active_ws.workspace_id}_{datetime.datetime.now().strftime('%Y%m%d_%H%M')}.csv",
                        mime="text/csv",
                        width="stretch"
                    )
                with col_view:
                    with st.expander("Ringkasan per Postingan (1 Baris per Konten)"):
                        post_df_summary = fdf[[
                            "Format", "Akun Target", "Tipe Akun", "Tanggal Post (WIB)",
                            "Likes", "Total Komen", "Views Reel", "ER (%)", "Hashtags", "Caption Postingan", "Link Konten"
                        ]].drop_duplicates(subset=["Akun Target", "Tanggal Post (WIB)", "Caption Postingan", "Link Konten"])
                        st.dataframe(
                            post_df_summary, width="stretch", height=250, hide_index=True,
                            column_config={"Link Konten": st.column_config.LinkColumn("Link Konten", display_text="Buka Konten")}
                        )

                with st.expander("Sesuaikan Sentimen Manual & Kamus Kata Project", expanded=False):
                    st.caption("Koreksi manual akan dikunci (Manual) agar tidak tertimpa saat hitung ulang otomatis.")
                    adj_c1, adj_c2 = st.columns(2)

                    with adj_c1:
                        st.markdown("**Koreksi Sentimen per Komentar**")
                        comment_candidates = fdf[fdf["_comment_pk"].notna()]
                        if comment_candidates.empty:
                            st.info("Tidak ada komentar pada filter saat ini.")
                        else:
                            cand_map = {}
                            for _, crow in comment_candidates.head(100).iterrows():
                                pk_val = int(crow["_comment_pk"])
                                lbl = f"[{crow['Sentimen']}] {crow['Penulis Komentar']} ({crow['Akun Target']}): {str(crow['Teks Komentar Asli'])[:65]}"
                                cand_map[lbl] = pk_val

                            chosen_lbl = st.selectbox("Pilih Komentar", options=list(cand_map.keys()), key="man_sent_pick")
                            chosen_sent = st.radio("Ubah Sentimen Menjadi", options=["positive", "neutral", "negative"], horizontal=True, key="man_sent_val")
                            if st.button("Simpan Koreksi Manual", type="primary", width="stretch"):
                                if set_manual_comment_sentiment(db, active_ws.id, cand_map[chosen_lbl], chosen_sent):
                                    st.success(f"Sentimen komentar dikunci menjadi '{chosen_sent}'.")

                    with adj_c2:
                        st.markdown("**Kamus Kata Sentimen Custom (Per Project)**")
                        ws_row = db.query(Workspace).filter(Workspace.id == active_ws.id).first()
                        cur_pos_str = ", ".join(ws_row.custom_positive_words or []) if ws_row and isinstance(ws_row.custom_positive_words, list) else ""
                        cur_neg_str = ", ".join(ws_row.custom_negative_words or []) if ws_row and isinstance(ws_row.custom_negative_words, list) else ""

                        new_pos_str = st.text_input("Kata Positif Custom (pisahkan koma)", value=cur_pos_str, placeholder="Misal: gaskeun, pecah, mantul", key="cfg_custom_pos")
                        new_neg_str = st.text_input("Kata Negatif Custom (pisahkan koma)", value=cur_neg_str, placeholder="Misal: sempit, antri, mahal", key="cfg_custom_neg")
                        if st.button("Simpan Kamus & Hitung Ulang", width="stretch"):
                            if ws_row:
                                ws_row.custom_positive_words = [w.strip().lower() for w in new_pos_str.split(",") if w.strip()]
                                ws_row.custom_negative_words = [w.strip().lower() for w in new_neg_str.split(",") if w.strip()]
                                db.commit()
                                recalc_cnt = recalculate_workspace_sentiments(db, active_ws.id, overwrite_manual=False)
                                st.success(f"Kamus disimpan & {recalc_cnt} komentar otomatis diperbarui.")

        with st.expander("Evaluasi Akurasi Sentimen vs Koreksi Manual", expanded=False):
            llm_cfg = IntentClassifier()._resolve_llm_config()
            llm_enabled_flag = llm_cfg.get("enabled_env") in ("true", "1", "yes", "on")
            has_llm_key = bool(llm_cfg.get("api_key"))
            if llm_enabled_flag and has_llm_key:
                llm_status_txt = f"Aktif ({llm_cfg.get('provider')} · {llm_cfg.get('model')})"
            elif has_llm_key:
                llm_status_txt = f"API Key Siap ({llm_cfg.get('provider')}) — mode default Lokal (centang uji LLM di bawah bila ingin mengaktifkan)"
            else:
                llm_status_txt = "Fallback Lokal (Heuristik Sarkasme & Negasi Indonesia; API Key LLM opsional belum dikonfigurasi)"
            st.caption(f"**Status AI Konteks Sarkasme (LLM):** {llm_status_txt}")

            eval_use_llm = st.checkbox(
                "Jalankan Uji Evaluasi dengan LLM Konteks (jika API Key tersedia; otomatis fallback lokal jika kosong)",
                value=False,
                key=f"eval_use_llm_{active_ws.id}",
            )
            with get_db() as eval_db:
                eval_res = evaluate_workspace_manual_sentiment(eval_db, active_ws.id, use_llm=eval_use_llm)

            ev_c1, ev_c2, ev_c3, ev_c4 = st.columns(4)
            ev_c1.metric("Sampel Koreksi Manual", f"{eval_res.get('total_manual_samples', 0):,}")
            ev_c2.metric(
                "Akurasi Sentimen",
                f"{eval_res['accuracy_pct']}%" if eval_res.get("accuracy_pct") is not None else "N/A",
            )
            ev_c3.metric(
                "Macro F1",
                f"{eval_res['macro_f1']}" if eval_res.get("macro_f1") is not None else "N/A",
            )
            ev_c4.metric("Sarkasme Terdeteksi", f"{eval_res.get('sarcasm_flagged_count', 0):,}")

            if eval_res.get("stored_prediction_accuracy_pct") is not None:
                st.caption(
                    f"Akurasi Prediksi Awal Tersimpan (`predicted_sentiment`): "
                    f"**{eval_res['stored_prediction_accuracy_pct']}%** dari {eval_res.get('stored_prediction_samples', 0)} sampel · "
                    f"Mode aktif: `{eval_res.get('mode_used', 'local')}`"
                )

            if eval_res.get("has_samples"):
                cm_col, mis_col = st.columns([1.0, 1.4])
                with cm_col:
                    st.markdown("**Confusion Matrix (3x3: Manual vs Prediksi)**")
                    st.dataframe(eval_res["confusion_matrix_df"], width="stretch")
                with mis_col:
                    st.markdown("**Sampel Salah Klasifikasi (Misclassified)**")
                    mis_df = eval_res["misclassified_df"]
                    if not mis_df.empty:
                        st.dataframe(mis_df, width="stretch", hide_index=True)
                    else:
                        st.success("Seluruh sampel koreksi manual terklasifikasi dengan tepat.")
            else:
                st.info(
                    "Akurasi Sentimen: **N/A** (0 sampel koreksi manual). "
                    "Gunakan panel **Sesuaikan Sentimen Manual** di atas untuk mengunci label ground-truth komentar."
                )

    # ==========================================================================
    # TAB 3: MARKETPLACE TRENDS (SHOPEE PRODUK, HARGA, TERJUAL & FRIKSI PEMBELI)
    # ==========================================================================
    with tab_marketplace:
        st.markdown("#### Tren Produk Marketplace (Shopee)")
        mkt_data = analytics.get("marketplace_trends") or {}
        sp_sess_tab = get_session_status("shopee")
        st.caption(
            f"Status Sesi Shopee: **{'Terotentikasi' if sp_sess_tab['authenticated'] else 'Mode Publik / Cookies Belum Dikonfigurasi'}** · "
            f"Filter: `{filter_summary_label}`"
        )
        if not mkt_data.get("has_data"):
            st.info(
                f"Tren Produk Marketplace: **N/A**. "
                f"{mkt_data.get('status_note', 'Belum ada data produk Shopee. Tambahkan keyword produk atau nama toko Shopee di Manage Objects.')}"
            )
        else:
            mk = mkt_data.get("kpis") or {}
            mk1, mk2, mk3, mk4, mk5 = st.columns(5)
            mk1.metric("Total Produk", f"{int(mk.get('total_products', 0)):,}")
            mk2.metric("Total Terjual", f"{int(mk['total_sold']):,}" if mk.get("total_sold") is not None else "N/A")
            mk3.metric("Rata-rata Harga", f"Rp {int(mk['avg_price']):,}" if mk.get("avg_price") is not None else "N/A")
            mk4.metric("Median Harga", f"Rp {int(mk['median_price']):,}" if mk.get("median_price") is not None else "N/A")
            mk5.metric("Rata-rata Rating", f"{mk['avg_rating']}" if mk.get("avg_rating") is not None else "N/A")

            with st.container(border=True):
                st.markdown("##### Produk Paling Tren (Diurutkan berdasarkan Terjual & Ulasan)")
                tp_mkt_df = mkt_data.get("trending_products_df", pd.DataFrame())
                if not tp_mkt_df.empty:
                    tp_disp = tp_mkt_df.copy()
                    for m_col in ["Harga (Rp)", "Terjual", "Rating", "Sentimen Positif (%)"]:
                        if m_col in tp_disp.columns:
                            tp_disp[m_col] = tp_disp[m_col].apply(
                                lambda v: "N/A" if pd.isna(v) else (f"{int(v):,}" if m_col in ("Harga (Rp)", "Terjual") else f"{v}")
                            )
                    st.dataframe(
                        tp_disp,
                        width="stretch",
                        hide_index=True,
                        column_config={"Link": st.column_config.LinkColumn("Link", display_text="Buka Produk")},
                    )
                else:
                    st.info("Belum ada daftar produk marketplace.")

            mk_left, mk_right = st.columns(2)
            with mk_left:
                with st.container(border=True):
                    st.markdown("##### Ringkasan per Kata Kunci / Toko")
                    kw_sum_df = mkt_data.get("keyword_summary_df", pd.DataFrame())
                    if not kw_sum_df.empty:
                        st.dataframe(kw_sum_df, width="stretch", hide_index=True)
                    else:
                        st.caption("Belum ada perbandingan kata kunci/toko.")
            with mk_right:
                with st.container(border=True):
                    st.markdown("##### Friksi Pembeli & Sensitivitas Harga")
                    pain_df = mkt_data.get("buyer_pain_points_df", pd.DataFrame())
                    if not pain_df.empty:
                        st.dataframe(pain_df, width="stretch", hide_index=True)
                    else:
                        st.caption("Belum ada keluhan/friksi terdeteksi pada ulasan Shopee.")

    # ==========================================================================
    # TAB 4: BRAND CONTENT & IDENTITY REPORT, WHITE-LABEL DECK & AI ASSISTANT
    # ==========================================================================
    with tab_ai:
        ai_analytics = analytics
        bi = ai_analytics.get("brand_intelligence") or {}
        report_md = build_markdown_report(ai_analytics, active_ws.name, filter_summary_label)

        hdr_r1, hdr_r2 = st.columns([2.4, 1.0])
        with hdr_r1:
            st.markdown("#### Brand Content, Identity Report & Saran Konten")
            st.caption(f"Analisis cara brand berkonten, citra branding, & rekomendasi aksi dari data riil: `{filter_summary_label}`.")
        with hdr_r2:
            st.download_button(
                label="Unduh Laporan Lengkap (.md)",
                data=report_md.encode("utf-8"),
                file_name=f"brand_report_{active_ws.workspace_id}_{datetime.datetime.now().strftime('%Y%m%d')}.md",
                mime="text/markdown",
                width="stretch",
                type="primary"
            )

        with st.expander("Export White-Label Client Deck (.pptx & .pdf)", expanded=False):
            st.caption("Kustomisasi branding agensi & klien untuk menghasilkan slide PowerPoint (.pptx) dan PDF laporan klien.")
            wl_c1, wl_c2, wl_c3 = st.columns([1.2, 1.2, 1.0])
            with wl_c1:
                wl_agency = st.text_input("Nama Agensi / Konsultan", value=DEFAULT_BRANDING["agency_name"], key=f"wl_ag_{active_ws.id}")
                wl_footer = st.text_input("Teks Footer", value=DEFAULT_BRANDING["footer_text"], key=f"wl_ft_{active_ws.id}")
            with wl_c2:
                wl_client = st.text_input("Nama Klien", value=active_ws.name, key=f"wl_cl_{active_ws.id}")
                wl_logo_file = st.file_uploader("Upload Logo Agensi (.png / .jpg)", type=["png", "jpg", "jpeg"], key=f"wl_logo_{active_ws.id}")
                wl_use_default_logo = st.checkbox(
                    "Gunakan Logo Default Nalarys",
                    value=True,
                    disabled=(wl_logo_file is not None),
                    key=f"wl_def_logo_{active_ws.id}",
                )
            with wl_c3:
                wl_primary = st.color_picker("Warna Utama", value=DEFAULT_BRANDING["primary_color"], key=f"wl_prim_{active_ws.id}")
                wl_accent = st.color_picker("Warna Aksen", value=DEFAULT_BRANDING["accent_color"], key=f"wl_acc_{active_ws.id}")

            wl_logo_bytes = (
                wl_logo_file.getvalue()
                if wl_logo_file is not None
                else (get_default_nalarys_logo_bytes("wordmark") if wl_use_default_logo else None)
            )
            try:
                wl_branding = validate_branding({
                    "agency_name": wl_agency,
                    "client_name": wl_client,
                    "primary_color": wl_primary,
                    "accent_color": wl_accent,
                    "footer_text": wl_footer,
                    "logo_bytes": wl_logo_bytes,
                })
                pptx_bytes = build_pptx_report(ai_analytics, active_ws.name, filter_summary_label, branding=wl_branding)
                pdf_bytes = build_pdf_report(ai_analytics, active_ws.name, filter_summary_label, branding=wl_branding)

                dl_b1, dl_b2 = st.columns(2)
                with dl_b1:
                    st.download_button(
                        label="Unduh Client Deck (.pptx)",
                        data=pptx_bytes,
                        file_name=f"client_deck_{active_ws.workspace_id}_{datetime.datetime.now().strftime('%Y%m%d')}.pptx",
                        mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                        width="stretch",
                        key=f"dl_pptx_{active_ws.id}",
                    )
                with dl_b2:
                    st.download_button(
                        label="Unduh Client Report (.pdf)",
                        data=pdf_bytes,
                        file_name=f"client_report_{active_ws.workspace_id}_{datetime.datetime.now().strftime('%Y%m%d')}.pdf",
                        mime="application/pdf",
                        width="stretch",
                        key=f"dl_pdf_{active_ws.id}",
                    )
            except ValueError as logo_err:
                st.error(f"Logo tidak valid: {logo_err}")
            except Exception as exp_err:
                st.error(f"Gagal membuat dokumen white-label: {exp_err}")

        with st.expander("Weekly WhatsApp Digest & Alert Krisis/Viral", expanded=False):
            st.caption(
                "Ringkasan mingguan singkat siap kirim ke WhatsApp pemilik bisnis/kafe (3 bahasan pelanggan, review Maps, alert kompetitor >3x, & 1 saran aksi)."
            )
            wa_c1, wa_c2 = st.columns([1.4, 1.2])
            with wa_c1:
                wa_target_phone = st.text_input(
                    "Nomor WhatsApp Klien (Opsional)",
                    placeholder="Misal: 081234567890 atau 6281234567890",
                    key=f"wa_digest_phone_{active_ws.id}",
                )
            with wa_c2:
                wa_sender_brand = st.text_input(
                    "Nama Pengirim / Agensi",
                    value=DEFAULT_BRANDING["agency_name"],
                    key=f"wa_digest_sender_{active_ws.id}",
                )

            wa_digest = build_weekly_wa_digest(
                analytics=ai_analytics,
                workspace_name=active_ws.name,
                period_label=filter_summary_label,
                client_wa=wa_target_phone,
                sender_brand=wa_sender_brand or "Nalarys",
            )
            active_alerts = wa_digest.get("alerts") or []
            if active_alerts:
                st.warning(f"Terdeteksi **{len(active_alerts)} alert aktif** (Viral Kompetitor / Krisis / Komentar Belum Dibalas):")
                for al in active_alerts:
                    st.markdown(f"- **[{al['severity']}] {al['title']}:** {al['detail']}")
            else:
                st.caption("Radar Alert: Belum ada lonjakan krisis negatif (>=35%) atau post breakout kompetitor (>=3x median).")

            st.text_area(
                "Pratinjau Pesan WhatsApp (Siap Salin / Kirim)",
                value=wa_digest["text"],
                height=240,
                key=f"wa_digest_preview_{active_ws.id}",
            )
            wa_btn1, wa_btn2, wa_btn3 = st.columns([1.2, 1.0, 1.2])
            with wa_btn1:
                st.link_button(
                    "Kirim via WhatsApp",
                    url=wa_digest["whatsapp_url"],
                    width="stretch",
                    type="primary",
                )
            with wa_btn2:
                st.download_button(
                    label="Unduh Digest (.txt)",
                    data=wa_digest["text"].encode("utf-8"),
                    file_name=f"weekly_digest_{active_ws.workspace_id}_{datetime.datetime.now().strftime('%Y%m%d')}.txt",
                    mime="text/plain",
                    width="stretch",
                    key=f"dl_wa_digest_{active_ws.id}",
                )
            with wa_btn3:
                if st.button("Kirim ke Webhook / Telegram", width="stretch", key=f"send_alert_hook_{active_ws.id}"):
                    disp_res = dispatch_alert_notification(wa_digest["text"], alerts=active_alerts)
                    if disp_res.get("sent"):
                        st.success(f"Notifikasi terkirim via {disp_res.get('channel')}.")
                    else:
                        st.info(disp_res.get("reason", "Webhook/Telegram belum dikonfigurasi."))

        if not bi.get("has_data"):
            st.info("Belum ada data pada filter aktif untuk menyusun Brand Content & Identity Report.")
        else:
            arch = bi["archetype"]
            cs = bi["content_strategy"]
            bid = bi["brand_identity"]
            perc = bid["audience_perception"]

            with st.container(border=True):
                st.caption(
                    f"FOKUS ANALISIS: **{', '.join(bi['focus_accounts'])}** ({bi['focus_label']} · Industri: {bi['domain_label']})"
                )
                st.markdown(f"##### Karakter Branding Saat Ini: {arch['title']}")
                st.write(arch["reason"])

            sub_rec, sub_how, sub_id, sub_chat = st.tabs([
                "Saran Konten & Celah Kompetitor",
                "Cara Brand Membuat Konten",
                "Citra & Tampilan Branding",
                "AI Brand Assistant & Dokumen"
            ])

            # ------------------------------------------------------------------
            # SUB-TAB 1: SARAN KONTEN KONKRET & CELAH KOMPETITOR
            # ------------------------------------------------------------------
            with sub_rec:
                if bi["competitor_gaps"]:
                    with st.container(border=True):
                        st.markdown("##### Celah Kompetitor yang Bisa Direbut (Competitor Gap)")
                        for cg in bi["competitor_gaps"]:
                            st.markdown(f"- **{cg['kategori']}:** {cg['temuan']}")

                st.markdown("##### Rencana & Saran Konten Konkret (Berbasis Data Akun)")
                recs = bi.get("recommendations", [])
                for idx_r in range(0, len(recs), 2):
                    r_cols = st.columns(2)
                    for offset in range(2):
                        if idx_r + offset < len(recs):
                            rec = recs[idx_r + offset]
                            with r_cols[offset]:
                                with st.container(border=True):
                                    st.caption(rec["prioritas"].upper())
                                    st.markdown(f"**{rec['judul']}**")
                                    st.markdown(f"**Alasan Data:** {rec['alasan_data']}")
                                    st.markdown(f"**Saran Eksekusi:** {rec['eksekusi']}")
                                    st.caption(f"Waktu Tayang Optimal: {rec['waktu_tayang']}")

            # ------------------------------------------------------------------
            # SUB-TAB 2: CARA BRAND MEMBUAT KONTEN (CONTENT PILLAR, RITME, GAYA)
            # ------------------------------------------------------------------
            with sub_how:
                m1, m2, m3, m4 = st.columns(4)
                m1.metric(
                    "Pilar Konten Dominan",
                    f"{cs['dominant_pillar_pct']}%",
                    cs["dominant_pillar"],
                    delta_color="off"
                )
                gap_sub = f"Jeda rata-rata {cs['avg_gap_days']} hr (maks {cs['max_gap_days']} hr)" if cs.get("avg_gap_days") is not None else "1 waktu tayang"
                m2.metric("Ritme Upload", f"{cs['posts_per_week']} /mgg", gap_sub, delta_color="off")
                m3.metric("Porsi Video / Reels", f"{cs['video_share_pct']}%", f"Terkuat: {cs['best_format']}", delta_color="off")
                m4.metric(
                    "Hook & CTA Diskusi",
                    f"{cs['hook_pct']}% Hook",
                    f"CTA Diskusi {cs['engage_cta_pct']}% · Aksi {cs['action_cta_pct']}%",
                    delta_color="off"
                )

                ch_col, anat_col = st.columns([1.2, 1.15])
                with ch_col:
                    with st.container(border=True):
                        st.markdown("##### Distribusi & Efektivitas Content Pillar")
                        pil_df = cs["pillar_df"]
                        fig_pil = px.bar(
                            pil_df,
                            x="Porsi (%)",
                            y="Content Pillar",
                            orientation="h",
                            text="Median Engagement",
                            color="Median Engagement",
                            color_continuous_scale=["#DCECEC", "#76ABAE", "#1E2330"]
                        )
                        fig_pil.update_traces(texttemplate="Median %{text} eng", textposition="inside")
                        _plotly_light_layout(fig_pil, height=290, show_legend=False)
                        fig_pil.update_layout(coloraxis_showscale=False, yaxis=dict(autorange="reversed"))
                        st.plotly_chart(fig_pil, width="stretch")
                        if cs["missing_pillars"]:
                            st.caption("Pilar yang belum terisi (0 post pada filter ini): **" + ", ".join(cs["missing_pillars"]) + "**.")

                with anat_col:
                    with st.container(border=True):
                        st.markdown("##### Anatomi Gaya Konten & Komunikasi")
                        st.markdown(
                            f"- **Tone of Voice:** {cs['tone_of_voice']}\n"
                            f"- **Gaya Panjang Caption:** {cs['caption_length_style']} *(rata-rata {cs['avg_words']} kata, {cs['avg_emojis']} emoji/post)*\n"
                            f"- **Pilar Paling Disukai Audiens:** **{cs['best_engagement_pillar']}** *(median {cs['best_engagement_pillar_median']} engagement/post)*\n"
                            f"- **Penggunaan Hashtag & Kolaborasi:** Rata-rata **{cs['avg_hashtags']} hashtag/post** · **{cs['collab_pct']}%** post menandai akun kolaborator/partner\n"
                            f"- **Gaya Ajakan (CTA):** **{cs['action_cta_pct']}%** post mengarahkan konversi/aksi, **{cs['engage_cta_pct']}%** post memancing tanya-jawab di komentar"
                        )

                with st.container(border=True):
                    st.markdown("##### Tabel Performa per Content Pillar")
                    st.dataframe(cs["pillar_df"], width="stretch", hide_index=True)

            # ------------------------------------------------------------------
            # SUB-TAB 3: CITRA & TAMPILAN BRANDING DI MEDIA SOSIAL
            # ------------------------------------------------------------------
            with sub_id:
                id_left, id_right = st.columns([1.25, 1.0])
                with id_left:
                    with st.container(border=True):
                        st.markdown("##### Audit Tampilan Profil & Kelengkapan Bio")
                        if not bid["bio_audits"]:
                            st.info("Target terpilih berupa hashtag/keyword (bukan profil akun).")
                        else:
                            for ba in bid["bio_audits"]:
                                foll_txt = f"{ba['followers']:,} followers" if ba.get("followers") else "Followers belum terekam"
                                st.markdown(
                                    f"**{ba['username']}** ({ba['platform']} · {foll_txt}) — "
                                    f"Skor Kelengkapan Bio: **`{ba['completeness_score']}/100`**"
                                )
                                st.code(ba["bio_text"], language=None)
                                chk_df = pd.DataFrame(ba["checks"]).rename(columns={
                                    "elemen": "Elemen Branding Bio",
                                    "status": "Status",
                                    "bukti": "Temuan Saat Ini",
                                    "saran": "Saran Optimasi"
                                })
                                st.dataframe(chk_df, width="stretch", hide_index=True)

                with id_right:
                    with st.container(border=True):
                        st.markdown("##### Persepsi Audiens & Konsistensi Identitas")
                        p_c1, p_c2 = st.columns(2)
                        p_c1.metric(
                            "Sentimen Positif Audiens",
                            f"{perc['positive_pct']}%",
                            f"Negatif {perc['negative_pct']}% ({perc['total_comments']} komen)",
                            delta_color="off"
                        )
                        p_c2.metric(
                            "Kedalaman Diskusi",
                            f"{perc['comment_to_like_pct']}%",
                            f"Komen/100 Likes · Dibalas Admin {perc['admin_response_rate']}%",
                            delta_color="off"
                        )

                        if bid["top_hashtags"]:
                            ht_badges = ", ".join([f"`{h['hashtag']}` ({h['count']}x)" for h in bid["top_hashtags"]])
                            st.markdown(f"**Hashtag Identitas Paling Konsisten:** {ht_badges}")
                        else:
                            st.markdown("**Hashtag Identitas:** Belum ada penggunaan hashtag berulang di caption.")

                        if perc["top_topics"]:
                            tp_badges = ", ".join([f"**{t['topic']}** ({t['count']})" for t in perc["top_topics"]])
                            st.markdown(f"**Asosiasi Topik di Komentar Audiens:** {tp_badges}")

                        if perc["sample_questions_or_complaints"]:
                            st.markdown("**Suara / Pertanyaan Audiens yang Membentuk Citra Brand:**")
                            for sq in perc["sample_questions_or_complaints"][:4]:
                                st.markdown(f"- `{sq['author']}` (*{sq['topic']}*): *\"{sq['text']}\"*")

            # ------------------------------------------------------------------
            # SUB-TAB 4: AI BRAND ASSISTANT & PRATINJAU DOKUMEN LAPORAN
            # ------------------------------------------------------------------
            with sub_chat:
                col_chat, col_rep = st.columns([1.25, 1.05])
                with col_chat:
                    with st.container(border=True):
                        has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
                        mode_badge = "Gemini AI" if has_gemini else "Mesin Analisis Data Lokal"
                        st.markdown(f"##### AI Brand Assistant ({mode_badge})")

                        chat_key = f"ai_chat_history_{active_ws.workspace_id}"
                        if chat_key not in st.session_state:
                            st.session_state[chat_key] = []

                        q_col1, q_col2, q_col3, q_col4 = st.columns([1.2, 1.15, 1.15, 0.7])
                        preset_q = None
                        with q_col1:
                            if st.button("Bedah Branding & Konten", width="stretch"):
                                preset_q = "Bagaimana cara brand membuat konten, audit bio branding, dan saran konten paling berdampak?"
                        with q_col2:
                            if st.button("Top Konten & Saingan", width="stretch"):
                                preset_q = "Akun mana yang unggul dan konten apa yang paling ramai?"
                        with q_col3:
                            if st.button("Sentimen & Komplain", width="stretch"):
                                preset_q = "Bagaimana sentimen komentar, pertanyaan, dan keluhan audiens?"
                        with q_col4:
                            if st.button("Reset Chat", width="stretch"):
                                st.session_state[chat_key] = []

                        for msg in st.session_state[chat_key]:
                            with st.chat_message(msg["role"]):
                                st.markdown(msg["content"])

                        custom_q = st.text_input("Pertanyaan Analisis", placeholder="Misal: Ide 3 konten minggu depan untuk mengalahkan kompetitor?", key="ai_custom_q")
                        ask_btn = st.button("Kirim Pertanyaan", type="primary")

                        final_q = preset_q or (custom_q.strip() if ask_btn and custom_q.strip() else None)
                        if final_q:
                            res_ai = answer_ai_assistant_question(final_q, ai_analytics, active_ws.name, chat_history=st.session_state[chat_key])
                            st.session_state[chat_key].append({"role": "user", "content": final_q})
                            st.session_state[chat_key].append({"role": "assistant", "content": res_ai["answer"]})
                            with st.chat_message("user"):
                                st.markdown(final_q)
                            with st.chat_message("assistant"):
                                st.markdown(res_ai["answer"])

                with col_rep:
                    with st.container(border=True):
                        st.markdown("##### Pratinjau Dokumen Laporan (.md)")
                        with st.expander("Buka Isi Lengkap Laporan Markdown", expanded=True):
                            st.markdown(report_md)


# Populate sidebar stats at end of run
with get_db() as db:
    total_posts = db.query(Post).filter(Post.workspace_id == active_ws.id).count()
    total_comments = db.query(Comment).filter(Comment.workspace_id == active_ws.id).count()
    total_accounts = db.query(MonitoredObject).filter(MonitoredObject.workspace_id == active_ws.id).count()

with sidebar_stats_placeholder.container():
    st.markdown("**Data Project Ini**")
    st.metric("Objek Dipantau", f"{total_accounts} Akun")
    st.metric("Postingan", f"{total_posts:,}")
    st.metric("Komentar", f"{total_comments:,}")
