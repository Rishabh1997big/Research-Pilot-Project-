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

Three per topic: two the report should answer (60), and one it should refuse (30, "I don't know" handling).

    {"id": "q02", "topic_id": "t01", "question": "Which government schemes support ...?", "answerable": true, "aspect": "government subsidies and policy (FAME, PM E-DRIVE)", "expected_answer": "The PM E-Drive scheme ...", "expected_sections": ["s2", "s1"]}
    {"id": "q03", "topic_id": "t01", "question": "What colour options does the Ather 450X come in?", "answerable": false, "reason": "Product trim details are outside a market-level report"}

- An **answerable** question names the expected aspect it checks, so a report that covers its aspects can answer it.
- An **unanswerable** question is close to the topic, so a careless chatbot is tempted to make something up, but its
  answer is something no report on the topic would contain. `reason` says why.

## Expected answers and the frozen reports

The chatbot answers from the report, so an expected answer comes from the report, not from general knowledge. The
reports are frozen in `fixtures/topic_reports/` (one per topic; see its README: when, which model, known defects).
Every chatbot evaluation uses these, so a change to the research agent does not change the chatbot scores.

- Every answerable question has an `expected_answer` (one or two sentences, numbers and names copied exactly from the
  report) and `expected_sections`, the report sections it comes from.
- 19 questions the reports did not answer were rewritten to something the report does say, keeping their aspect; none
  was flipped to `answerable: false` (unanswerable questions must be unanswerable for every report on the topic).
- Every refuse question was checked against its report: none is answered there.
- Checks: `uv run pytest tests/test_eval_datasets.py`; `load_qa_set(require_answers=True)` passes and checks every
  expected section against its frozen report.

A new freeze (`scripts/freeze_topic_reports.py` into a new folder) needs new expected answers written from it.
