# IDAMP — Intent-Driven Agentic Medallion Pipeline (demo)

Built from `IDAMP_QUICKSTART.docx`. Raw dirty CSVs → **Bronze → Silver → Gold** → HTML analytics report,
with an LLM planning each layer as an STTM (source-to-target mapping) that **you approve** before it runs.

```
raw_files/*.csv ─▶ Profiler ─▶ Bronze STTM ─▶ [HITL] ─▶ Bronze Agent ─▶ Silver STTM ─▶ [HITL]
                 ─▶ Silver Agent ─▶ Gold STTM ─▶ [HITL] ─▶ Gold Agent ─▶ Reporter ─▶ report.html
```

## Run it

```bash
pip install -r requirements.txt
cp .env.example .env            # then edit it (see modes below)
streamlit run app.py --server.port 8501
```

CLI alternative (terminal approval gates):
`python cli.py --files raw_files/sales_data.csv raw_files/products.csv raw_files/stores.csv --intent "Which category had the highest Q1 2024 revenue?"`
(add `--auto-approve` to skip prompts). Then `python verify_checkpoints.py` ticks off the quickstart checkpoints.

### Two modes
| Mode | `.env` | What happens |
|---|---|---|
| **Live** | `LLM_PROVIDER=github` + `GITHUB_TOKEN` (firm enterprise GitHub only) | LLM writes the STTMs, SQL, and narrative |
| **Offline demo** | `LLM_PROVIDER=offline` | Same pipeline, same HITL gates, but STTMs/narrative come from deterministic rules — no network or token needed. The UI shows an orange "Offline" badge. |

Agents always fall back to deterministic SQL built from the approved STTM if the LLM's SQL fails, so a flaky model never breaks the demo.

## Demo run-sheet (~20 min)
1. **Set the scene (2 min)** — open `raw_files/sales_data.csv`: mixed date formats, `Elec.`/`ELECTRONICS`, `Prem`/`Bgt`, blank IDs, duplicates.
2. **Start** with the sample files and the intent *"Which product category had the highest Q1 2024 revenue, and how does it break down by region?"*
3. **Profiler findings** — point at the issues list on the Bronze gate (12 duplicate rows, 3 date formats, outliers…).
4. **Bronze gate** — one rule per column + 2 metadata rows per table. Show editing a cell.
5. **Silver gate** — `drop_nulls` on `transaction_id`, `fill_unknown` on `store_id`, `standardize_date`, `normalize_*`, `dedup`. Try **Regenerate**.
6. **Gold gate** — joins, `group_by`, `aggregate`: the plan that answers the question.
7. **Report** — Executive summary, charts, **Data Lineage** (186 → 166 rows), SQL, and the **Audit Log** tab.
8. **Re-run** with another question ("average order value per store") to show it's *intent-driven*, not a fixed ETL.

## Expected results (sample data)
Bronze 186/20/10 rows → Silver 166/20/10 (8 null-ID rows + 12 duplicates removed) → Gold 23 rows for category × region.
Electronics ≈ $126.5K of $199.8K total (63%).

## Deliberate deviations from the quickstart (and why)
1. **Bronze keeps `transaction_date` as text.** The quickstart casts it to `TIMESTAMP`, but DuckDB's `TRY_CAST` silently turns every `MM/DD/YYYY` value into `NULL` — Silver would then have nothing to standardize. Silver converts to `YYYY-MM-DD`.
2. **Silver handles a 3rd date format** (`MM-DD-YYYY`, 25 rows) that the quickstart's two-format `COALESCE` would miss, and maps the `Lyl` loyalty abbreviation.
3. **Outliers are flagged, not removed.** Two `9999.99` and two `0.01` unit prices (~$20K, ~10% of revenue) are retained and called out by the profiler/report — a good discussion point on human judgment vs. automation.
4. **OpenAI-compatible client, not `anthropic`.** The quickstart's checkpoint says `import anthropic`, but its code uses `openai` against GitHub Models; this project follows the code. Endpoint/model are configurable via `LLM_BASE_URL` / `GITHUB_MODEL`.
5. Shared `core/llm.py` replaces copy-pasting `_call_llm` into every agent; Plotly.js is embedded in the report so it works offline; `datetime.utcnow()` replaced with timezone-aware UTC.

## Layout
`core/` config · state · audit · llm  |  `agents/` profiler · sttm_generator · bronze · silver · gold · reporter · orchestrator  |  `app.py` Streamlit UI  |  `cli.py` terminal UI  |  `data/` all outputs (git-ignored)

> Per the program Do's & Don'ts: use only firm-approved AI tools, keep your token in `.env` (git-ignored), and push only to the firm's enterprise GitHub.
