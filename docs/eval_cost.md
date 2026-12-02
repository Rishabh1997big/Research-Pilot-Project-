# Estimated research cost

Written by `scripts/estimate_cost.py v1-final v2-final` from the run files and `eval/prices.json` (paid list prices checked on 2026-12-02). Mean over the 8 topics finished in every run: t01, t04, t05, t09, t10, t12, t16, t20. The project ran on free tiers, so it paid 0.

| Run | Input tokens per report | Output tokens per report | Cost per report at gemini/gemini-3.1-flash-lite | Cost per report at groq/openai/gpt-oss-120b | Per 100 reports |
| --- | --- | --- | --- | --- | --- |
| v1-final | 11,506 | 3,448 | $0.0080 | $0.0038 | $0.38 to $0.80 |
| v2-final | 20,412 | 5,704 | $0.0137 | $0.0065 | $0.65 to $1.37 |

The runs do not record which provider answered each call, so the true cost lies between the two model columns. Only the research is counted, not the evaluation's judge or chat calls.
