"""IDAMP — Streamlit UI wrapping the whole Intent-Driven Agentic Medallion Pipeline."""
import json
import pathlib
import traceback
import uuid

import pandas as pd
import streamlit as st

from agents import profiler, sttm_generator, bronze_agent, silver_agent, gold_agent, reporter
from core.audit import AuditLogger
from core.config import ensure_dirs, AUDIT_DIR, RAW_DIR, UPLOADS_DIR, LLM_PROVIDER
from core.llm import llm_enabled
from core.state import PipelineState

st.set_page_config(page_title="IDAMP — Agentic Medallion Pipeline", page_icon="🥇",
                   layout="wide", initial_sidebar_state="expanded")
st.markdown("""
<style>
    #MainMenu {visibility: hidden;}
    footer    {visibility: hidden;}
    .block-container {padding-top: 1.5rem;}
</style>""", unsafe_allow_html=True)

ensure_dirs()

# Streamlit API compatibility (quickstart-era 1.3x ... current): stretch-width kwarg + HTML embedding
_VER = tuple(int(x) for x in st.__version__.split(".")[:2])
STRETCH = {"width": "stretch"} if _VER >= (1, 50) else {"use_container_width": True}


def embed_html(html_str: str, height: int = 900) -> None:
    if hasattr(st, "iframe"):
        st.iframe(html_str, height=height)
    else:
        st.components.v1.html(html_str, height=height, scrolling=True)


# ───────────────── session state ─────────────────
DEFAULTS = {"stage": "input", "state": None, "run_id": None, "input_files": [], "intent": "",
            "log_messages": [], "report_html": None, "edited_sttm": {}, "error": None}
for k, v in DEFAULTS.items():
    if k not in st.session_state:
        st.session_state[k] = v

STEPS = [  # (label, stages in which this step is the *current* one)
    ("Upload & Intent", ["input"]),
    ("Profile + Bronze STTM", ["running_phase1"]),
    ("[HITL] Review Bronze STTM", ["bronze_hitl"]),
    ("Bronze Agent + Silver STTM", ["running_phase2"]),
    ("[HITL] Review Silver STTM", ["silver_hitl"]),
    ("Silver Agent + Gold STTM", ["running_phase3"]),
    ("[HITL] Review Gold STTM", ["gold_hitl"]),
    ("Gold Agent + Report", ["running_phase4"]),
]
ORDER = ["input", "running_phase1", "bronze_hitl", "running_phase2", "silver_hitl",
         "running_phase3", "gold_hitl", "running_phase4", "complete"]


def log(msg: str) -> None:
    st.session_state["log_messages"].append(msg)


def reset() -> None:
    for key in list(st.session_state.keys()):
        del st.session_state[key]
    st.rerun()


# ───────────────── sidebar ─────────────────
with st.sidebar:
    st.header("Pipeline status")
    stage = st.session_state["stage"]
    cur = ORDER.index(stage) if stage in ORDER else -1
    for i, (label, stages) in enumerate(STEPS):
        if stage == "aborted":
            icon = "✅" if i < len(st.session_state.get("_done_steps", [])) else "⚪"
            if i == st.session_state.get("_abort_step", -1):
                icon = "❌"
        elif stage == "complete" or i < cur:
            icon = "✅"
        elif i == cur:
            icon = "🔵"
        else:
            icon = "⚪"
        st.markdown(f"{icon} {i + 1}. {label}")
    st.divider()
    mode_label = "🟢 Live LLM" if llm_enabled() else "🟠 Offline demo mode (rule-based)"
    st.caption(f"Mode: {mode_label}")
    if st.session_state["run_id"]:
        st.write("Run ID"); st.code(st.session_state["run_id"][:8])
    if st.session_state["intent"]:
        st.write("Business intent"); st.caption(st.session_state["intent"])
    st.caption(f"Log messages: {len(st.session_state['log_messages'])}")


# ───────────────── shared HITL widget ─────────────
def hitl_gate(layer: str, icon: str, info: str, path_attr: str, metric_defs: list, next_stage: str,
              regenerate, extra=None) -> None:
    state: PipelineState = st.session_state["state"]
    sttm_path = getattr(state, path_attr)
    st.subheader(f"{icon} Review {layer} STTM")
    st.info(info)
    if extra:
        extra()
    df = pd.read_csv(sttm_path).fillna("")
    edited_df = st.data_editor(df, **STRETCH, num_rows="dynamic",
                               key=f"{layer.lower()}_editor_{pathlib.Path(sttm_path).name}")
    cols = st.columns(len(metric_defs))
    cols[0].metric("Total rules", len(df))
    for col, (label, types) in zip(cols[1:], metric_defs):
        col.metric(label, int(df.transformation_type.isin(types).sum()))
    with st.expander("Business intent being answered"):
        st.write(st.session_state["intent"])

    b1, b2, b3 = st.columns(3)
    if b1.button("✅ Approve & Continue", type="primary", key=f"approve_{layer}"):
        edited_df.to_csv(sttm_path, index=False)
        AuditLogger(state.run_id).log("ui", "hitl_decision", layer=layer.lower(), approved=True,
                                      rules=len(edited_df), edited=not edited_df.equals(df))
        log(f"{layer} STTM approved ({len(edited_df)} rules)")
        st.session_state["stage"] = next_stage
        st.rerun()
    if b2.button(f"🔄 Regenerate {layer} STTM", key=f"regen_{layer}"):
        with st.spinner("Regenerating..."):
            setattr(state, path_attr, regenerate(state))
        log(f"{layer} STTM regenerated")
        st.rerun()
    if b3.button("❌ Abort Pipeline", key=f"abort_{layer}"):
        AuditLogger(state.run_id).log("ui", "hitl_decision", layer=layer.lower(), approved=False)
        st.session_state["_abort_step"] = {"Bronze": 2, "Silver": 4, "Gold": 6}[layer]
        st.session_state["stage"] = "aborted"
        st.rerun()


def run_phase(label: str, fn, next_stage: str) -> None:
    """Run one synchronous pipeline phase; surface errors instead of a blank screen."""
    try:
        with st.spinner(label):
            fn()
        st.session_state["stage"] = next_stage
        st.rerun()
    except Exception as e:  # noqa: BLE001
        if type(e).__name__ in ("RerunException", "StopException"):
            raise
        st.error(f"Pipeline step failed: {e}")
        st.code(traceback.format_exc())
        if st.button("🔁 Start over"):
            reset()
        st.stop()


# ───────────────── stages ─────────────────
stage = st.session_state["stage"]

if stage == "input":
    st.title("🥇 Intent-Driven Agentic Medallion Pipeline")
    st.markdown("Upload your raw CSV files and enter a business question. The pipeline will profile, "
                "clean, aggregate, and generate an HTML analytics report — with you approving each "
                "transformation plan (STTM) along the way.")
    if not llm_enabled():
        st.warning("Running in **offline demo mode** — STTM rules and narrative come from deterministic "
                   "rules, not an LLM. Set `LLM_PROVIDER=github` and `GITHUB_TOKEN` in `.env` for live mode.")

    use_sample = st.checkbox("Use the sample files in raw_files/ (sales_data, products, stores)", value=True)
    uploaded_files = None
    if not use_sample:
        uploaded_files = st.file_uploader(
            "Upload raw CSV files", type=["csv"], accept_multiple_files=True,
            help="Upload all source CSV files (e.g. sales_data.csv, products.csv, stores.csv)")

    intent = st.text_area("Business Question / Intent",
                          placeholder="Which category had the highest Q1 2024 revenue, and how does it break down by region?",
                          height=80)
    with st.expander("Example business questions"):
        for q in ["Which product category had the highest Q1 2024 revenue, and how does it break down by region?",
                  "Which customer segment had the highest total spending?",
                  "How does revenue break down by region and payment method?",
                  "Which products have the highest return rate?",
                  "What is the average order value per store?",
                  "Which month in Q1 2024 had the most transactions?"]:
            st.markdown(f"- {q}")

    ready = bool(intent.strip()) and (use_sample or bool(uploaded_files))
    if st.button("🚀 Start Pipeline", type="primary", disabled=not ready):
        pathlib.Path(UPLOADS_DIR).mkdir(parents=True, exist_ok=True)
        if use_sample:
            paths = [str(p) for p in sorted(RAW_DIR.glob("*.csv"))]
        else:
            paths = []
            for f in uploaded_files:
                dest = UPLOADS_DIR / f.name
                dest.write_bytes(f.read())
                paths.append(str(dest))
        st.session_state.update(run_id=str(uuid.uuid4()), intent=intent.strip(),
                                input_files=paths, stage="running_phase1")
        st.rerun()

elif stage == "running_phase1":
    def phase1():
        s = PipelineState(run_id=st.session_state["run_id"], input_files=st.session_state["input_files"],
                          business_intent=st.session_state["intent"])
        AuditLogger(s.run_id).log("ui", "run_started", intent=s.business_intent, files=s.input_files)
        s.profile_path = profiler.profile(s.input_files, s.run_id)
        s.bronze_sttm_path = sttm_generator.generate_bronze_sttm(s.profile_path, s.business_intent, s.run_id)
        st.session_state["state"] = s
        log("Phase 1 complete: profile + Bronze STTM")
    run_phase("Phase 1 — Profiling data and generating Bronze STTM...", phase1, "bronze_hitl")

elif stage == "bronze_hitl":
    def show_profile():
        s = st.session_state["state"]
        prof = json.loads(pathlib.Path(s.profile_path).read_text(encoding="utf-8"))
        issues = prof.get("llm_analysis", {}).get("critical_issues", [])
        with st.expander(f"🔍 Profiler findings ({len(issues)} issues)", expanded=True):
            for i in issues:
                st.markdown(f"- {i}")
    hitl_gate("Bronze", "🔶",
              "The pipeline has generated the Bronze transformation rules. Review them below. "
              "You can edit any cell before approving.",
              "bronze_sttm_path",
              [("type_cast rules", ["type_cast"]), ("metadata_inject rules", ["metadata_inject"])],
              "running_phase2",
              lambda s: sttm_generator.generate_bronze_sttm(s.profile_path, s.business_intent, s.run_id),
              extra=show_profile)

elif stage == "running_phase2":
    def phase2():
        s = st.session_state["state"]
        s.bronze_paths = bronze_agent.run(s.input_files, s.bronze_sttm_path, s.run_id)
        s.silver_sttm_path = sttm_generator.generate_silver_sttm(
            s.bronze_paths, s.bronze_sttm_path, s.business_intent, s.run_id)
        log("Phase 2 complete: Bronze written + Silver STTM")
    run_phase("Phase 2 — Running Bronze Agent + generating Silver STTM...", phase2, "silver_hitl")

elif stage == "silver_hitl":
    hitl_gate("Silver", "⬜",
              "Silver rules cleanse and standardize the Bronze data. Review normalization rules carefully — "
              "especially normalize_category and standardize_date.",
              "silver_sttm_path",
              [("null_handler rules", ["null_handler"]),
               ("normalize rules", ["normalize_category", "normalize_segment"]),
               ("dedup rules", ["dedup"])],
              "running_phase3",
              lambda s: sttm_generator.generate_silver_sttm(s.bronze_paths, s.bronze_sttm_path, s.business_intent, s.run_id))

elif stage == "running_phase3":
    def phase3():
        s = st.session_state["state"]
        s.silver_paths = silver_agent.run(s.bronze_paths, s.silver_sttm_path, s.run_id)
        s.gold_sttm_path = sttm_generator.generate_gold_sttm(
            s.silver_paths, s.silver_sttm_path, s.business_intent, s.run_id)
        log("Phase 3 complete: Silver written + Gold STTM")
    run_phase("Phase 3 — Running Silver Agent + generating Gold STTM...", phase3, "gold_hitl")

elif stage == "gold_hitl":
    hitl_gate("Gold", "🥇",
              "Gold rules define how tables are joined and aggregated to answer your business question. "
              "Verify the join keys and aggregate columns match your intent.",
              "gold_sttm_path",
              [("join rules", ["join"]), ("group_by rules", ["group_by"]), ("aggregate rules", ["aggregate"])],
              "running_phase4",
              lambda s: sttm_generator.generate_gold_sttm(s.silver_paths, s.silver_sttm_path, s.business_intent, s.run_id))

elif stage == "running_phase4":
    def phase4():
        s = st.session_state["state"]
        s.gold_paths = gold_agent.run(s.silver_paths, s.gold_sttm_path, s.business_intent, s.run_id)
        s.report_path = reporter.generate_report(s.gold_paths, s.business_intent, s.run_id)
        st.session_state["report_html"] = pathlib.Path(s.report_path).read_text(encoding="utf-8")
        log("Phase 4 complete: Gold + report")
    run_phase("Phase 4 — Running Gold Agent and generating your analytics report...", phase4, "complete")

elif stage == "complete":
    state: PipelineState = st.session_state["state"]
    st.success("✅ Pipeline complete!")
    st.subheader("📊 Analytics Report")
    tab1, tab2, tab3, tab4 = st.tabs(["📄 Report", "🥇 Gold Data", "📋 All STTMs", "🪵 Audit Log"])
    with tab1:
        report_html = st.session_state["report_html"]
        embed_html(report_html, 900)
        st.download_button("⬇️ Download HTML Report", data=report_html,
                           file_name=f"report_{state.run_id[:8]}.html", mime="text/html")
    with tab2:
        for gp in state.gold_paths:
            df = pd.read_parquet(gp)
            st.dataframe(df, **STRETCH)
            st.caption(f"Source: {gp}  │  {len(df)} rows, {len(df.columns)} columns")
    with tab3:
        s1, s2, s3 = st.tabs(["🔶 Bronze", "⬜ Silver", "🥇 Gold"])
        for tab, p in ((s1, state.bronze_sttm_path), (s2, state.silver_sttm_path), (s3, state.gold_sttm_path)):
            with tab:
                if p:
                    st.dataframe(pd.read_csv(p), **STRETCH)
    with tab4:
        audit_file = AUDIT_DIR / f"{state.run_id}.jsonl"
        if audit_file.exists():
            entries = [json.loads(l) for l in audit_file.read_text(encoding="utf-8").splitlines() if l.strip()]
            st.metric("Total audit entries", len(entries))
            st.dataframe(pd.DataFrame(entries), **STRETCH)
        else:
            st.info("No audit log found for this run.")
    st.divider()
    if st.button("🔁 Start a New Run"):
        reset()

elif stage == "aborted":
    st.error("❌ Pipeline aborted.")
    st.markdown("The pipeline was stopped at the HITL review stage. No report was generated.")
    state = st.session_state.get("state")
    if state:
        if state.bronze_paths:
            st.success(f"Bronze layer: {len(state.bronze_paths)} files written")
        if state.silver_paths:
            st.success(f"Silver layer: {len(state.silver_paths)} files written")
    if st.button("🔁 Start a New Run"):
        reset()
