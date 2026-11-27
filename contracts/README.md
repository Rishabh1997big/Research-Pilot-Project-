# Report contract samples

Sample exports of the research agent, in the frozen report format shared by the research agent (exporter, task RA11)
and the knowledge base and chatbot (importer). See "Report Contract Freeze: Research Agent and Ragbot".

The `research_*.json` samples are invented: the topic is about the fictional country "Testland" and every source is
an `example.org` page. Do not treat any of it as fact. `sample_report.json` is a real run (real LLM, search and web
pages, 27 Nov 2026), produced with `uv run python scripts/export_sample_report.py`; its text is web content that was
not checked by a person.

| File | Owner | What it shows |
|---|---|---|
| `samples/sample_report.json` | research agent | a real export: "State of electric two-wheelers in India", 5 sections (one failed), 9 verified sources |
| `samples/research_normal.json` | research agent | a verified report: 3 sections, 9 cited sources |
| `samples/research_no_info_section.json` | research agent | a section with no evidence: the fixed no-info text, no citations |
| `samples/research_broken_source.json` | research agent | a cited page that died before verification: removed from the citations, listed in `removed_sources` |
| `samples/edge_one_source.json` | ragbot | one source cited by every section (invented, made by `scripts/make_edge_samples.py`) |
| `samples/edge_25_sources.json` | ragbot | 25 sources, 5 each per section: the citation numbers run to 25 (same script) |

Every file here is checked by `tests/test_contract_research_to_kb.py`:
1. `validate_report_json(sample) == []` (the research agent's contract checker).
2. The sample validates as the chatbot's `Report` model and `ingest_report` stores chunks with the right section and
   URL metadata.
3. A question about a section is answered from that section, and a must-refuse question gets "not in the report"
   (now runs against the chatbot for every sample).

The research samples are generated from deterministic fake runs:

    uv run python -m tests.research.scenarios
