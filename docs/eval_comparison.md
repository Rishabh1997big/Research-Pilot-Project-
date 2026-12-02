Compared on 8 topics finished in both runs: t01, t04, t05, t09, t10, t12, t16, t20.

### report metrics

| metric | v1-final | v2-final | difference |
| --- | --- | --- | --- |
| citation_validity | 0.6147 | 0.6312 | +0.0165 |
| citation_validity_checkable | 0.7864 | 0.7788 | -0.0076 |
| coverage | 0.9286 | 0.7915 | -0.1371 |
| domains | 11.62 | 12.12 | +0.5 |
| empty_sections | 0 | 0 | +0 |
| hallucination_rate | 0.0263 | 0.0255 | -0.0008 |
| invalid_citations | 0 | 0 | +0 |
| max_domain_share | 0.16 | 0.1486 | -0.0114 |
| repeated_sentences | 0.25 | 0 | -0.25 |
| sections | 5 | 5 | +0 |
| sources | 13 | 13.5 | +0.5 |
| structure | 4.469 | 4.344 | -0.125 |
| words_total | 847.4 | 876.2 | +28.88 |

### chatbot metrics

| metric | v1-final | v2-final | difference |
| --- | --- | --- | --- |
| answer_relevancy | 0.8393 | 0.9062 | +0.0669 |
| context_precision | 0.7678 | 0.9323 | +0.1645 |
| context_recall | 0.5476 | 0.4813 | -0.0663 |
| faithfulness | 1 | 0.9792 | -0.0208 |
| refusal_recall | 1 | 1 | +0 |
| retrieval_hit_rate | 1 | 0.6875 | -0.3125 |
| wrong_refusal_rate | 0 | 0.0625 | +0.0625 |

### system metrics

| metric | v1-final | v2-final | difference |
| --- | --- | --- | --- |
| chat_p50_ms | 4847 | 6608 | +1761 |
| chat_p95_ms | 9045 | 1.06e+04 | +1559 |
| eval_seconds | 178.9 | 241.2 | +62.35 |
| fetches | 14.86 | 17.14 | +2.286 |
| input_tokens | 1.151e+04 | 2.041e+04 | +8906 |
| llm_calls | 12 | 17.25 | +5.25 |
| output_tokens | 3448 | 5704 | +2257 |
| research_cost_usd | - | - | - |
| research_seconds | 35.5 | 78.26 | +42.76 |
| searches | 11.17 | 12.67 | +1.5 |
