# Evaluation fixtures

**Everything in `reports/` is SYNTHETIC.** The companies (Voltra Motors, Kestrel EV, Northfield, Brightwater), the
country (Examplestan), every number and every date are invented for testing. All links use the reserved
`example.com` / `example.org` / `example.net` domains, so nothing here can be mistaken for a real source.

The reports follow the frozen report contract (`CONTRACT_FREEZE.pdf`, `RAGBOT_TASKS.md` section 3.2) and include the
cases the chatbot must handle:

| File | What it exercises |
| --- | --- |
| `synthetic-ev-2w.json` | numbers, dates, all marker forms (`[1]`, `[2, 3]`, `[1][4]`), an `unverified` source, a broken link listed in `removed_sources` |
| `synthetic-remote-work.json` | two sources that disagree, a prompt-injection sentence inside the text, a "No reliable information found" section, `completed_with_warnings` |
| `synthetic-ai-coding.json` | Python / Swift / Rust, an email address, a large number (2500000000), the words "prompt injection" and "system prompt" |

Real reports from the research agent go in `contracts/samples/` (see `CONTRACT_FREEZE.pdf`), not here.
