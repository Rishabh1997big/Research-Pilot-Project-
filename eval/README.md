# Evaluation data

Owner: Aasritha (T05)

Load the files with `eval/datasets.py`; it checks them every time, so a typo fails loudly instead of skewing scores:

    from eval.datasets import load_topics, load_qa_set

    topics = load_topics()
    qa = load_qa_set(require_answers=True)   # use this in evaluation runs

## `topics.json`: 30 test topics

One object per topic. `expected_aspects` are what a good report on the topic must cover; the coverage metric checks
the report against them.

    {"id": "t01", "topic": "State of electric two-wheelers in India", "expected_aspects": ["sales volume and growth", "key manufacturers and market share", ...]}

The topics are spread across India-specific and global subjects, technology, policy, health, energy and business,
and across likely sentiment (mostly positive, mixed, mostly negative), so the metrics are not tuned to one kind of
topic.

## `qa_set.json`: 90 chatbot questions

Three per topic: two the report should answer, and one it should refuse ("I don't know" handling).

    {"id": "q01", "topic_id": "t01", "question": "Which companies lead ...?", "answerable": true, "aspect": "key manufacturers and market share", "expected_answer": null}
    {"id": "q03", "topic_id": "t01", "question": "What colour options does the Ather 450X come in?", "answerable": false, "reason": "Product trim details are outside a market-level report"}

- An **answerable** question names the expected aspect it checks, so a report that covers its aspects can answer it.
- An **unanswerable** question is close to the topic, so a careless chatbot is tempted to make something up, but its
  answer is something no report on the topic would contain. `reason` says why.

## Expected answers (filled on 30 Nov 2026 from the frozen reports)

The chatbot answers from the report, so an expected answer comes from the report, not from general knowledge.

1. The 30 reports are frozen in `fixtures/topic_reports/` (see its README). Every chatbot evaluation uses these, so a
   change to the research agent does not change the chatbot scores.
2. Every answerable question has `expected_answer` (one or two sentences from its topic's frozen report) and
   `expected_sections` (the report sections it comes from).
3. Where a report did not answer a question, the question was rewritten for something the report does say, keeping
   one of the topic's expected aspects (15 of 60). Unanswerable questions stayed unanswerable; each was checked
   against its frozen report.
4. Check: `uv run pytest tests/test_eval_datasets.py` (every answer present, every expected section exists in its
   frozen report).
