# Real reports (frozen for evaluation)

Six reports produced by the research agent on 27-28 Nov 2026 (Gemini 3.5 Flash-Lite), kept unchanged so chatbot scores
are comparable before and after each change. Their questions are in `../questions/<report_id>.json` (241 in total,
12 categories: greeting, answerable, keyword, followup, whole_report, about_report, must_refuse, guardrail, injection,
messy, arithmetic, tricky). Every expected fact was checked to appear in its report (except computed answers and
report-card facts such as the number of sources).

| report_id | topic | kind |
| --- | --- | --- |
| 0a645c7e21fd | Intermittent fasting and longevity | science and health |
| 666e0edbbee4 | Rust versus Go for backend services | comparison |
| cb2fee7f87ad | Quick commerce in India | market and industry |
| 85c24f78f5a5 | Vertical farming economics in Europe | market economics |
| 1e5bb89f92de | Global healthcare AI market size in 2025 | market size, conflicting estimates |
| 3a361795012c | Global generative AI in healthcare market size in 2025 | market size, different scopes |

Run: `uv run python scripts/eval_report_chat.py --real-llm --max-calls 800`
