import utils.session
import os
import sys
import time
import uuid
from pathlib import Path
from datetime import datetime

import streamlit as st
import io
import base64
import streamlit.components.v1 as components

# Add current workspace to path
sys.path.insert(0, str(Path(__file__).resolve().parent))

CANVAS_DIR = Path(__file__).resolve().parent / "canvas_component"
canvas_editor_component = components.declare_component("canvas_editor", path=str(CANVAS_DIR))

from config import DATA_DIR
from database import init_db, save_document, load_document, delete_document, cleanup_expired_documents
import importlib
import pdf_engine
importlib.reload(pdf_engine)
from pdf_engine import (
import utils.transport
    get_pdf_page_count,
    render_pdf_page_image,
    extract_page_text_blocks,
    apply_edits_and_export,
    detect_end_table_rows,
    duplicate_table_row_and_shift,
    detect_card_options,
    merge_card_options_with_swaps,
    block_overlaps_card,
    compute_card_cover_rect,
    get_card_logo_path,
)

# Page Setup: Clean Full-Width View without Sidebar Clutter
st.set_page_config(
    page_title="PDF Invoice Visual Editor",
    page_icon="📄",
    layout="wide",
    initial_sidebar_state="collapsed"
)


def reset_document_state():
    """Completely resets active document and purges all cached input fields."""
    st.session_state.doc_id = None
    st.session_state.current_pdf_bytes = None
    st.session_state.original_pdf_bytes = None
    st.session_state.current_pdf_name = None
    st.session_state.current_page_idx = 0
    st.session_state.active_edits = []
    st.session_state.row_ops = []
    st.session_state.card_swaps = []
    st.session_state.preview_bytes = None
    st.session_state["uploaded_via_uploader"] = False

    if "doc_id" in st.query_params:
        del st.query_params["doc_id"]

    # Purge any cached input keys
    keys_to_clear = [k for k in list(st.session_state.keys()) if k.startswith("input_")]
    for k in keys_to_clear:
        del st.session_state[k]


def handle_download_complete():
    """Delete the persisted DB row once the user downloads the final PDF, then reset state."""
    doc_id = st.session_state.get("doc_id")
    if doc_id:
        delete_document(doc_id)
    reset_document_state()
    st.session_state.pending_toast = "✓ PDF exported successfully!"


@st.cache_resource
def ensure_db_initialized() -> bool:
    """Initialize database schema and purge expired rows once per server process."""
    init_db()
    cleanup_expired_documents(hours=24)
    return True


def build_edit_state() -> dict:
    """Build serializable edit state for persistence."""
    return {
        "pdf_name": st.session_state.current_pdf_name,
        "page_idx": st.session_state.current_page_idx,
        "active_edits": st.session_state.active_edits,
        "row_ops": st.session_state.row_ops,
        "card_swaps": st.session_state.card_swaps,
    }


def persist_current_session() -> None:
    """Save the active document and edit state to Postgres if doc_id is set."""
    if st.session_state.get("doc_id") and st.session_state.get("original_pdf_bytes") is not None:
        save_document(
            st.session_state.doc_id,
            st.session_state.original_pdf_bytes,
            build_edit_state(),
        )


def restore_session_from_db(doc_id: str) -> bool:
    """Restore document bytes and edit state from Postgres into session_state."""
    loaded = load_document(doc_id)
    if loaded is None:
        return False

    orig_bytes, edit_state = loaded
    row_ops = list(edit_state.get("row_ops") or [])
    active_edits = list(edit_state.get("active_edits") or [])
    card_swaps = list(edit_state.get("card_swaps") or [])

    curr_bytes = orig_bytes
    for op in row_ops:
        temp_row = DATA_DIR / f"temp_restore_row_{int(time.time() * 1000)}.pdf"
        try:
            duplicate_table_row_and_shift(
                source_pdf=curr_bytes,
                page_number=int(op.get("page", 0)),
                row_data=op.get("row_data", {}),
                output_path=temp_row,
            )
            if temp_row.exists():
                curr_bytes = temp_row.read_bytes()
        finally:
            if temp_row.exists():
                temp_row.unlink(missing_ok=True)

    preview_bytes = None
    if active_edits or card_swaps:
        temp_edit = DATA_DIR / f"temp_restore_edit_{int(time.time() * 1000)}.pdf"
        try:
            apply_edits_and_export(
                source_pdf=curr_bytes,
                edits=active_edits,
                output_path=temp_edit,
                card_swaps=card_swaps,
            )
            if temp_edit.exists():
                preview_bytes = temp_edit.read_bytes()
        finally:
            if temp_edit.exists():
                temp_edit.unlink(missing_ok=True)

    st.session_state.doc_id = doc_id
    st.session_state.original_pdf_bytes = orig_bytes
    st.session_state.current_pdf_bytes = curr_bytes
    st.session_state.current_pdf_name = edit_state.get("pdf_name") or "invoice.pdf"
    st.session_state.current_page_idx = int(edit_state.get("page_idx", 0))
    st.session_state.row_ops = row_ops
    st.session_state.active_edits = active_edits
    st.session_state.card_swaps = card_swaps
    st.session_state.preview_bytes = preview_bytes
    return True


ensure_db_initialized()

# Session State Initialization
if "doc_id" not in st.session_state:
    st.session_state.doc_id = None
if "current_pdf_bytes" not in st.session_state:
    st.session_state.current_pdf_bytes = None
if "original_pdf_bytes" not in st.session_state:
    st.session_state.original_pdf_bytes = None
if "current_pdf_name" not in st.session_state:
    st.session_state.current_pdf_name = None
if "current_page_idx" not in st.session_state:
    st.session_state.current_page_idx = 0
if "active_edits" not in st.session_state:
    st.session_state.active_edits = []
if "row_ops" not in st.session_state:
    st.session_state.row_ops = []
if "card_swaps" not in st.session_state:
    st.session_state.card_swaps = []
if "preview_bytes" not in st.session_state:
    st.session_state.preview_bytes = None
if "pending_toast" not in st.session_state:
    st.session_state.pending_toast = None
if "pending_highlight_y" not in st.session_state:
    st.session_state.pending_highlight_y = None
if "pending_scroll_top" not in st.session_state:
    st.session_state.pending_scroll_top = False

# Restore session from DB if query_params has doc_id after a sleep/reconnect
query_doc_id = st.query_params.get("doc_id")
if query_doc_id and st.session_state.current_pdf_bytes is None:
    if not restore_session_from_db(query_doc_id):
        del st.query_params["doc_id"]

# Custom Styling: Clean, Modern Light Theme (No Dark Mode)
theme_css = """
<style>
    /* Complete Removal of 3 dots menu, Deploy button, and Header chrome */
    #MainMenu { visibility: hidden !important; display: none !important; }
    header { visibility: hidden !important; display: none !important; height: 0 !important; }
    footer { visibility: hidden !important; display: none !important; }
    .stAppDeployButton { display: none !important; }
    [data-testid="stAppDeployButton"] { display: none !important; }
    [data-testid="stToolbar"] { display: none !important; visibility: hidden !important; }
    [data-testid="stDecoration"] { display: none !important; }
    [data-testid="stStatusWidget"] { display: none !important; }
    [data-testid="collapsedControl"] { display: none !important; }
    section[data-testid="stSidebar"] { display: none !important; }

    .block-container {
        padding-top: 1.5rem !important;
        padding-bottom: 2rem !important;
        max-width: 1050px !important;
    }

    .stApp {
        background-color: #F8FAFC !important;
        color: #0F172A !important;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif !important;
    }
    .app-title {
        font-size: 26px;
        font-weight: 700;
        color: #0F172A !important;
        margin-bottom: 3px;
    }
    .app-subtitle {
        font-size: 14px;
        color: #64748B !important;
        margin-bottom: 14px;
    }
    h1, h2, h3, h4, h5, h6, p, span, div {
        color: #0F172A;
    }
    .stMarkdown p, .stMarkdown span {
        color: #0F172A !important;
    }

    /* File Uploader Clean Light Style */
    [data-testid="stFileUploader"], [data-testid="stFileUploaderDropzone"], [data-testid="stFileUploader"] section {
        background-color: #FFFFFF !important;
        border: 2px dashed #CBD5E1 !important;
        border-radius: 10px !important;
        color: #0F172A !important;
    }
    [data-testid="stFileUploaderDropzone"]:hover {
        border-color: #2563EB !important;
        background-color: #F0F7FF !important;
    }
    [data-testid="stFileUploaderDropzone"] *, [data-testid="stFileUploader"] section * {
        color: #0F172A !important;
    }

    /* Buttons */
    .stButton > button[kind="primary"], .stDownloadButton > button[kind="primary"] {
        background: #2563EB !important;
        color: #FFFFFF !important;
        border: none !important;
        font-weight: 600 !important;
        border-radius: 6px !important;
        transition: all 0.15s ease !important;
    }
    .stButton > button[kind="primary"]:hover, .stDownloadButton > button[kind="primary"]:hover {
        background: #1D4ED8 !important;
        box-shadow: 0 4px 12px rgba(37, 99, 235, 0.3) !important;
    }
    .stButton > button[kind="secondary"] {
        background: #FFFFFF !important;
        color: #475569 !important;
        border: 1px solid #CBD5E1 !important;
        border-radius: 6px !important;
    }
    .stButton > button[kind="secondary"]:hover {
        background: #F1F5F9 !important;
        border-color: #94A3B8 !important;
        color: #0F172A !important;
    }

    /* Smooth fade-in for canvas preview on page switches / updates */
    @keyframes pageFadeIn {
        from { opacity: 0; transform: translateY(2px); }
        to { opacity: 1; transform: translateY(0); }
    }
    iframe[title*="canvas_editor"],
    [data-testid="stCustomComponentV1"] {
        animation: pageFadeIn 220ms ease-out;
    }

    /* Toast styling: larger green thumb icon alongside text */
    [data-testid="stToast"] [data-testid="stIconMaterial"],
    [data-testid="stToast"] [data-testid="stIconEmoji"] {
        color: #10B981 !important;
        font-size: 28px !important;
        line-height: 1 !important;
    }
    [data-testid="stToast"] [data-testid="stIconMaterial"] svg {
        width: 28px !important;
        height: 28px !important;
        fill: #10B981 !important;
    }
    [data-testid="stToast"] p {
        font-size: 14px !important;
        font-weight: 600 !important;
        color: #0F172A !important;
    }
</style>
"""
st.markdown(theme_css, unsafe_allow_html=True)

if st.session_state.pending_toast:
    toast_payload = st.session_state.pending_toast
    if isinstance(toast_payload, dict):
        st.toast(toast_payload["message"], icon=toast_payload.get("icon"))
    else:
        st.toast(toast_payload)
    st.session_state.pending_toast = None

# Top Header
st.markdown("<div class='app-title'>📄 PDF Invoice Visual Editor</div>", unsafe_allow_html=True)
st.markdown("<div class='app-subtitle'>Click any text directly on the document to edit, apply changes, and download your edited PDF.</div>", unsafe_allow_html=True)
st.markdown("---")


# ==============================================================================
# SINGLE-SCREEN VISUAL WORKFLOW
# ==============================================================================

# Screen State 1: Upload Dropzone (When no PDF is active)
if st.session_state.current_pdf_bytes is None:
    st.markdown("##### 📤 Upload PDF Invoice:")
    uploaded_pdf = st.file_uploader(
        "Upload PDF Invoice:",
        type=["pdf"],
        help="Drop your PDF invoice here to edit its text while preserving the exact original layout and fonts.",
        label_visibility="collapsed"
    )
    if uploaded_pdf is not None:
        reset_document_state()
        new_bytes = uploaded_pdf.read()
        new_doc_id = str(uuid.uuid4())
        st.session_state.doc_id = new_doc_id
        st.session_state.current_pdf_bytes = new_bytes
        st.session_state.original_pdf_bytes = new_bytes
        st.session_state.current_pdf_name = uploaded_pdf.name
        st.session_state.current_page_idx = 0
        st.session_state.active_edits = []
        st.session_state.row_ops = []
        st.session_state.card_swaps = []
        st.session_state.preview_bytes = None
        st.session_state["uploaded_via_uploader"] = True
        persist_current_session()
        st.query_params["doc_id"] = new_doc_id
        st.rerun()

# Screen State 2: Direct Visual Editor Canvas & Download
else:
    source_bytes = st.session_state.preview_bytes if st.session_state.preview_bytes is not None else st.session_state.current_pdf_bytes
    total_pages = get_pdf_page_count(source_bytes)

    orig_base = Path(st.session_state.current_pdf_name).stem
    download_filename = f"{orig_base}_Edited.pdf"
    final_bytes_to_export = st.session_state.preview_bytes or st.session_state.current_pdf_bytes

    # Action Bar: Direct Download with Automatic Reset upon Download
    with st.container():
        col_info, col_reset, col_dl = st.columns([3.8, 1.8, 1.6], vertical_alignment="center")
        with col_info:
            if st.session_state.preview_bytes is not None:
                st.markdown(
                    f"<div style='font-size:14px; color:#10B981; font-weight:600; padding:6px 0;'>"
                    f"✓ Edits applied ({len(st.session_state.active_edits)} change(s)). Ready to download!"
                    f"</div>",
                    unsafe_allow_html=True
                )
            else:
                st.markdown(
                    f"<div style='font-size:13px; color:#64748B; padding:6px 0;'>"
                    f"📄 Active File: <b>{st.session_state.current_pdf_name}</b> • Click any text below to edit in-place."
                    f"</div>",
                    unsafe_allow_html=True
                )

        with col_reset:
            has_row_mods = (st.session_state.get("original_pdf_bytes") is not None and 
                            st.session_state.current_pdf_bytes != st.session_state.original_pdf_bytes)
            if has_row_mods:
                col_r1, col_r2 = st.columns(2)
                with col_r1:
                    if st.button("🔄 Reset", use_container_width=True, help="Revert to clean original document without extra rows"):
                        st.session_state.current_pdf_bytes = st.session_state.original_pdf_bytes
                        st.session_state.preview_bytes = None
                        st.session_state.active_edits = []
                        st.session_state.row_ops = []
                        st.session_state.card_swaps = []
                        st.session_state.pending_toast = "↺ Document reset to original."
                        persist_current_session()
                        st.rerun()
                with col_r2:
                    if st.button("❌ Close", use_container_width=True, help="Discard file and return to upload screen"):
                        reset_document_state()
                        st.rerun()
            else:
                if st.button("❌ Close File", use_container_width=True, help="Discard file and return to upload screen"):
                    reset_document_state()
                    st.rerun()

        with col_dl:
            # When clicked, the file downloads and state auto-resets back to upload screen!
            st.download_button(
                label="📥 Download PDF",
                data=final_bytes_to_export,
                file_name=download_filename,
                mime="application/pdf",
                type="primary",
                use_container_width=True,
                key="top_dl_pdf_btn",
                on_click=handle_download_complete
            )

    st.markdown("---")

    # Multi-page pagination bar (if multi-page PDF)
    if total_pages > 1 or st.session_state.preview_bytes is not None:
        col_p1, col_p2, col_p3, col_p4 = st.columns([1, 1, 2, 2], vertical_alignment="center")
        with col_p1:
            if st.button("◀ Previous Page", disabled=(st.session_state.current_page_idx <= 0)):
                st.session_state.current_page_idx -= 1
                st.session_state.pending_scroll_top = True
                persist_current_session()
                st.rerun()
        with col_p2:
            if st.button("Next Page ▶", disabled=(st.session_state.current_page_idx >= total_pages - 1)):
                st.session_state.current_page_idx += 1
                st.session_state.pending_scroll_top = True
                persist_current_session()
                st.rerun()
        with col_p3:
            st.markdown(
                f"<div style='background-color:#F1F5F9; border:1px solid #CBD5E1; "
                f"border-radius:6px; padding:7px 12px; text-align:center; font-size:13px; font-weight:500; color:#1E40AF;'>"
                f"📄 Page <b>{st.session_state.current_page_idx + 1}</b> of <b>{total_pages}</b>"
                f"</div>",
                unsafe_allow_html=True
            )
        with col_p4:
            if st.session_state.preview_bytes is not None:
                if st.button("🔄 Reset to Original PDF", use_container_width=True):
                    st.session_state.preview_bytes = None
                    st.session_state.active_edits = []
                    st.session_state.card_swaps = []
                    st.session_state.pending_toast = "↺ Edits cleared; reverted to original PDF."
                    persist_current_session()
                    st.rerun()

    # Render Active Page Image
    curr_page = st.session_state.current_page_idx
    with st.spinner(f"Rendering page {curr_page + 1} of {total_pages}…"):
        img_page, page_w, page_h = render_pdf_page_image(source_bytes, page_number=curr_page, dpi=160)
        detected_blocks = extract_page_text_blocks(source_bytes, page_number=curr_page)
        end_table_rows = detect_end_table_rows(source_bytes, page_number=curr_page)
        detected_cards = detect_card_options(source_bytes, page_number=curr_page)
        card_options = merge_card_options_with_swaps(
            detected_cards,
            st.session_state.card_swaps,
            curr_page,
        )
        detected_blocks = [
            blk for blk in detected_blocks
            if not block_overlaps_card(blk, card_options)
        ]

    # Prepare page image base64 for direct interactive visual canvas
    buffered = io.BytesIO()
    img_page.save(buffered, format="PNG")
    img_b64 = base64.b64encode(buffered.getvalue()).decode()
    doc_token = "".join(c for c in (st.session_state.current_pdf_name or "doc") if c.isalnum() or c == '_')

    highlight_y = st.session_state.pending_highlight_y
    scroll_top = st.session_state.pending_scroll_top
    st.session_state.pending_highlight_y = None
    st.session_state.pending_scroll_top = False

    def _logo_b64(brand: str) -> str:
        return base64.b64encode(get_card_logo_path(brand).read_bytes()).decode()

    card_logos_b64 = {
        "visa": _logo_b64("visa"),
        "mastercard": _logo_b64("mastercard"),
    }

    # Direct In-Place Visual PDF Canvas Editor
    if detected_blocks or card_options:
        canvas_result = canvas_editor_component(
            image_base64=img_b64,
            blocks=detected_blocks,
            end_rows=end_table_rows,
            card_options=card_options,
            card_logos=card_logos_b64,
            page_width=page_w,
            page_height=page_h,
            theme_mode="light",
            highlight_y=highlight_y,
            scroll_top=scroll_top,
            key=f"canvas_editor_p{curr_page}_{doc_token}_{len(st.session_state.active_edits)}_{len(st.session_state.card_swaps)}_{len(detected_blocks)}_{len(card_options)}"
        )

        if canvas_result and isinstance(canvas_result, dict):
            act = canvas_result.get("action")

            # 1. ADD ROW: Duplicate row and shift all content below down
            if act == "add_row":
                row_data = canvas_result.get("row_data", {})
                temp_out = DATA_DIR / f"temp_add_row_{int(time.time() * 1000)}.pdf"
                try:
                    with st.spinner(f"Duplicating row on page {curr_page + 1} of {total_pages}…"):
                        duplicate_table_row_and_shift(
                            source_pdf=source_bytes,
                            page_number=curr_page,
                            row_data=row_data,
                            output_path=temp_out
                        )
                    if temp_out.exists():
                        new_pdf_bytes = temp_out.read_bytes()
                        st.session_state.current_pdf_bytes = new_pdf_bytes
                        st.session_state.preview_bytes = None
                        st.session_state.active_edits = []
                        st.session_state.card_swaps = []
                        st.session_state.row_ops.append({"page": curr_page, "row_data": row_data})
                        st.session_state.pending_highlight_y = float(
                            row_data.get("btn_y", row_data.get("y0", 0))
                        )
                        st.session_state.pending_toast = "✓ Row duplicated! Click any new cell to edit."
                        persist_current_session()
                finally:
                    if temp_out.exists():
                        try:
                            temp_out.unlink()
                        except Exception:
                            pass
                st.rerun()

            # 2. APPLY EDITS: Save text edits to PDF
            elif act == "apply":
                canvas_edits = canvas_result.get("edits", []) or []
                canvas_card_swaps = canvas_result.get("card_swaps", []) or []
                if canvas_edits or canvas_card_swaps:
                    processed_edits = []
                    for ed in canvas_edits:
                        orig_text = ed.get("original_text", "")
                        new_val = ed.get("new_text", "").strip()
                        if orig_text.startswith("_") and not new_val.startswith("_"):
                            lead = orig_text[:len(orig_text) - len(orig_text.lstrip("_"))]
                            trail = orig_text[len(orig_text.rstrip("_")):]
                            new_val = f"{lead}{new_val}{trail}"
                        elif orig_text.startswith("-") and not new_val.startswith("-"):
                            lead = orig_text[:len(orig_text) - len(orig_text.lstrip("-"))]
                            trail = orig_text[len(orig_text.rstrip("-")):]
                            new_val = f"{lead}{new_val}{trail}"
                        
                        ed["new_text"] = new_val
                        ed["page"] = curr_page
                        processed_edits.append(ed)

                    processed_swaps = []
                    for swap in canvas_card_swaps:
                        brand = str(swap.get("brand", "")).strip().lower()
                        if brand not in ("visa", "mastercard"):
                            continue
                        text_rect = swap.get("text_rect") or swap.get("rect")
                        if not text_rect:
                            continue
                        cover_rect = compute_card_cover_rect(
                            text_rect=list(text_rect),
                            brand=brand,
                            page_width=page_w,
                            page_height=page_h,
                            previous_cover=swap.get("cover_rect"),
                        )
                        processed_swaps.append({
                            "id": swap.get("id"),
                            "page": curr_page,
                            "brand": brand,
                            "original_brand": swap.get("original_brand"),
                            "original_text": swap.get("original_text", ""),
                            "text_rect": list(text_rect),
                            "cover_rect": cover_rect,
                        })

                    applied_count = len(processed_edits) + len(processed_swaps)
                    temp_out = DATA_DIR / f"temp_canvas_edit_{int(time.time())}.pdf"
                    with st.spinner(f"Applying {applied_count} edit(s) to page {curr_page + 1} of {total_pages}…"):
                        apply_edits_and_export(
                            source_pdf=source_bytes,
                            edits=processed_edits,
                            output_path=temp_out,
                            card_swaps=processed_swaps,
                        )
                    st.session_state.preview_bytes = temp_out.read_bytes()
                    st.session_state.active_edits.extend(processed_edits)
                    if processed_swaps:
                        remaining = [
                            existing for existing in st.session_state.card_swaps
                            if not (
                                int(existing.get("page", -1)) == curr_page
                                and existing.get("id") in {s.get("id") for s in processed_swaps}
                            )
                        ]
                        st.session_state.card_swaps = remaining + processed_swaps
                    if temp_out.exists():
                        temp_out.unlink()
                    st.session_state.pending_toast = {
                        "message": f"{applied_count} edit(s) applied to PDF!",
                        "icon": ":material/thumb_up:",
                    }
                    persist_current_session()
                    st.rerun()
    else:
        st.info("ℹ️ No editable vector text elements were detected on this page.")
