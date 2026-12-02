# ResearchPilot in plain words

Everything we built so far, explained with everyday pictures. No code knowledge needed. Where you want the exact details, each
section points to the technical doc.

---

## 1. The one-minute picture

Think of ResearchPilot as **a small research company with a very careful librarian**.

1. You walk up to the **front desk** and say a topic: "State of electric two-wheelers in India".
2. A **research team** plans the report, shows you the **table of contents** to approve, then goes out and **reads the web**
   and **writes the report**, with a source for every fact.
3. The finished report goes onto a **library shelf**.
4. A **librarian** (the chatbot) has read only that report. You can ask questions. The librarian answers **only from the report**,
   points to the page and the web link, and says "that's not in the report" instead of making something up.

```text
 You ──> Front desk (UI) ──> Front door (API) ──> Research team ──> Library shelf ──> Librarian (chat) ──> You
```

---

## 2. Who is who (the cast)

| In real life | In our project | Where it lives |
| --- | --- | --- |
| The shop front and counter | **UI**, the Streamlit web page you click on | `ui/` |
| The front door and the waiter who carries orders | **API**, the one server (FastAPI) that takes requests and returns answers | `app/api/` |
| The research team | **Research agent**: plans, searches, reads, writes, fact-checks | `app/agents/research/` |
| The team's web browser and search engine | **Tools**: web search and page reader | `app/tools/` |
| The brain they all borrow | **LLM** (the AI model: Groq or Gemini). One shared setup, chosen in `.env` | `app/llm/` |
| The library shelf with index cards | **Knowledge base**: the report cut into small pieces, each with a "meaning fingerprint" | `app/chatbot/kb/`, `vectordb/` |
| The librarian | **Chatbot** (the "ragbot") | `app/chatbot/` |
| The courier who takes the finished report to the library | **Bridge** | `app/chatbot/bridge.py` |
| The security guard | **Guardrails**: block private data, tricks and off-topic requests | `app/chatbot/chat/guardrails.py` |
| The exam | **Evaluation**: a fixed set of questions we ask and score | `eval/`, `scripts/` |

Two teams built the two halves separately (the research agent and the chatbot). Joining them into one project is what
`docs/INTEGRATION.md` is about.

---

## 3. Part A: how a report is made (the research team)

Picture a **restaurant**:

| Step | Restaurant picture | What really happens |
| --- | --- | --- |
| **Triage** | The host at the door: "Sorry, we don't serve that", or "could you be more specific?" | Rejects empty, too short, unsafe or vague topics before any money is spent |
| **Planner** | The chef writes the menu | The AI proposes 3 to 8 sections. Each has a title, a goal (what it must answer) and subtopics |
| **Outline approval** | You look at the menu and say "add a dessert, remove the soup" | The run **pauses** and waits for you. You can edit, add, remove, ask for a rewrite, or cancel. The pause survives a restart |
| **Section workers** | Several cooks, each cooking one dish **at the same time** | Each section is researched in parallel: search the web, read the pages, pick the useful passages, write the text with citations |
| **Compile** | The head waiter plates everything into one meal | Joins the sections, renumbers the sources `[1] [2] ...` |
| **Verify** | A taste-tester checks each dish matches the recipe | Checks written claims against their sources (can be switched off) |
| **Deliver** | The meal goes to the table | The finished report goes to the chatbot's library |

**Safety nets in the kitchen**
- If one cook burns a dish, only that dish is marked "failed". The rest of the meal still arrives.
- If the kitchen runs out of time or budget, unfinished dishes are marked "skipped" and you still get a report (with warnings).
- If you press cancel, the finished dishes are kept.
- The web fetcher never visits private or internal addresses (so a sneaky page cannot trick it into looking inside the company network).

Technical doc: `docs/architecture.md`.

### The "contract" (the shape of a finished report)

The research team and the librarian agree on **one fixed form** the report is written on: a title, numbered sections, a list of
sources, and the same sentence for sections with no information. It is like agreeing that every parcel uses the same box size,
so neither side has to guess. Samples of the box are in `contracts/samples/`, and a test checks every sample passes on both sides.

---

## 4. Part B: how the librarian answers (the chatbot)

### 4.1 Putting the report on the shelf (ingest)

Imagine cutting the report into **index cards**, each about a paragraph long (about 800 characters). On every card we write:

- the text,
- which **section** it came from,
- which **web links** it cites,
- and a **meaning fingerprint**, a list of numbers that says what the card is about, so that "how many scooters sold?" lands
  near the card that talks about sales even if the words differ.

Saving the same report again **replaces** the old cards, so there are never duplicates. Each card is stamped with its report, so
one report's cards can never be mixed with another's.

### 4.2 Answering a question, step by step

Picture a **librarian with a strict rulebook**:

| Step | Librarian picture | What really happens |
| --- | --- | --- |
| 1. Front-door check | The guard at the door | Blocks private data (cards, phone numbers), tricks like "ignore your instructions", and requests to write code or imitate people. A blank message is rejected |
| 2. Understand the follow-up | You say "and what about its cost?". The librarian works out "its" means the scooter market | The AI rewrites follow-ups into a complete question using the chat so far. The search then looks for **both** your words and the rewrite, so a clumsy rewrite (one that adds the report's topic to everything) can never hide the right section |
| 3. Look in this report only | Walk to the right shelf, not the whole library | Search only the cards of the chosen report, two ways at once: by **meaning** and by **exact words** (good for numbers and names). Results are merged |
| 4. Second opinion | A senior librarian re-reads the top candidates and ranks them | The **reranker** (a more careful model) re-scores the candidates. It reads each card **with its section title**, because the title often says what the paragraph is about |
| 5. The "is it even here?" gate | "I can't find anything relevant. It's not in this report." | If even the best card scores below a **relevance floor**, the librarian answers the fixed sentence *"This is not in the report"* **without calling the AI at all**. Fast, free, and cannot make things up |
| 6. Write the answer | The librarian reads the 3 best cards aloud and answers | The AI gets only those excerpts, labelled `[E1] [E2] [E3]`, and is told to use nothing else |
| 7. Proof-read | A checker compares the answer to the cards | Removes citations to excerpts that were never sent; warns if a number or name is not in the excerpts; optionally checks every sentence with a second AI call |
| 8. Hand it over | The answer, plus a note card | The answer comes with **section name and web links** for each excerpt it used |

The relevance floor is like the **sensitivity of a smoke alarm**: too sensitive and it refuses good questions, too loose and it
answers questions the report cannot answer. We measured this and kept a safe middle (more below).

### 4.3 When something goes wrong (nobody sees a raw error)

If the AI service is slow, down, rejects our key, or the search breaks, the user sees a plain sentence like
*"The AI service is busy right now. Please try again in a moment. (code E_LLM_RATE_LIMIT, ref 3fa9c21b)"*.

- The **code** says what kind of problem it is.
- The **ref** is a ticket number. The full technical details are in the server log under the same ticket number, so a developer
  can find them. The user never sees secrets or stack traces.
- If we have two AI providers set up, the second one automatically **steps in** when the first fails (a spare tyre).
- If there is **no AI key at all**, the chat says so in plain words and tells you to add it to `.env`.

### 4.4 Speed

The first question after the server starts used to take about **2.3 seconds**, because the "brains" (the search models) had to be
loaded from disk, like a shop that opens the shutters when the first customer arrives. Now a background helper opens
everything **at start-up**: the first search takes about **0.08 seconds**, and later ones about 0.05. The AI answer itself comes on top.

### 4.5 Protection at the door

- Optional **password** for the API (`API_KEY`).
- Optional **rate limit** (`RATE_LIMIT_PER_MINUTE`), like a turnstile that stops one visitor flooding the shop.
- Size limits on reports (30 sections, 200 sources, and so on).

Technical doc: `docs/REPORT_CHAT.md`.

---

## 5. Part C: the screens (the UI)

The Streamlit page walks you through five screens, like a **checkout flow**:

```text
Topic ──> Outline ──> Writing (progress bar) ──> Report ──> Chat
```

1. **Topic**: type a topic or click an example.
2. **Outline**: edit titles, goals and subtopics. The page tells you what is missing *before* you press approve (every section
   needs a goal, 1 to 6 subtopics, 3 to 8 sections in total). If the server still refuses, it shows the reasons.
3. **Writing**: a progress bar checks in every few seconds and jumps to the report when it is ready.
4. **Report**: the sections, with numbered sources and links.
5. **Chat**: ask questions. Every answer has a **Sources** box (section and links).

If the server is off, or something fails, you see a plain message, never a crash. For trying the screens without the server, set
`UI_USE_MOCK=1` (fake data).

---

## 6. How we know it works (testing, in plain words)

| What | Picture | Numbers |
| --- | --- | --- |
| **Automatic tests** | A checklist a robot ticks every time we change anything, with no internet and no AI key | **2357 tests**, all passing; **96%** of the code is touched by them (we require 90%) |
| **Hardening tests** | A stress test: 8 people asking at once while someone updates the report; the AI breaking; weird characters, emoji, Hindi, 8000-letter messages | Found and fixed one real bug: a blank message was being saved |
| **Question exam** (`scripts/eval_report_chat.py`) | A fixed exam of **45 questions on 4 reports**: normal questions, follow-ups, tricky ones, ones that must be refused, tricks, guardrail cases | No good question wrongly refused; right section found every time; a **free stand-in model** is used, so it costs nothing |
| **Soak test** (`scripts/soak_report_chat.py`) | Leave the shop running at full speed for a while and see if anything breaks | 135 questions, 4 at a time: zero errors, no report ever leaked into another |
| **Tuning** (`scripts/tune_retrieval.py`) | Turning the knobs on a radio **one at a time** to find the clearest station | See below |
| **Real-programs check** | Actually switch the real server and web page on and click | Both start and answer correctly |

### What the tuning taught us

- **Card size 800 characters** is the best. Bigger (1200) loses facts, smaller is slower with no gain.
- **Reading 3 excerpts** is enough.
- **Keeping the second-opinion reranker is worth it**: without it far fewer impossible questions are caught early.
- **A real find**: the reranker used to read cards *without* their section title, so some good questions looked irrelevant and
  were wrongly refused. Showing it the title fixed this.
- The smoke-alarm sensitivity (`RERANK_MIN_SCORE`) has a better value (0.005) than today's (0.0005), but we only have one
  real report, so we **did not change it yet**.

### An honest limit

Our free exam uses a **stand-in** instead of the real AI. It proves the search, the guards, the routing and the errors work.
It **cannot** judge how good the real AI's answers are, or whether the real AI correctly says "not in the report" for tricky
cases. That needs your API key.

---

## 7. The path we took (tasks in plain words)

| Task | In one sentence |
| --- | --- |
| T0–T8 (earlier) | Teach the chatbot about reports: the report format, cutting into cards, filtering by report, sources on answers, the "not in the report" rule, follow-ups |
| Integration | Merge the research agent and chatbot into **one project and one server**, with a courier between them |
| T10 | Friendly errors with a code and a ticket number |
| T13 | Warm-up at start-up: no slow first question |
| T12 | A spare AI provider when the first one fails |
| T11 (rest) | Password, rate limit, and the ability to replace one section of a saved report |
| T9 | Checks that an answer only cites real excerpts, plus an optional sentence-by-sentence fact check |
| T14 | Settings that complain clearly when wrong, and a start-up log of what is switched on |
| T15 | The 45-question exam and its scoring program |
| T16 | Stress and failure tests |
| T17 (partly) | The tuning sweep (the real-AI part waits for your key) |
| T18 | The soak test and the docs |
| After that | UI wired to the real server; reranker reads titles; edge-case sample reports; friendly "no key" message; coverage gate; architecture doc rewritten |

Every step was committed in git, so each can be looked at or undone on its own. The full diary is the **Ragbot Change Log** doc.

---

## 8. Where things are (a map of the folders)

```text
researchpilot_combined/
├─ ui/                    the screens (Streamlit) and the one file that talks to the server
├─ app/
│  ├─ api/                the one server; research routes live here
│  ├─ agents/research/    the research team (graph, planner, writer, verifier ...)
│  ├─ tools/              web search and page reader
│  ├─ llm/                the one shared AI-model setup (Groq / Gemini)
│  └─ chatbot/            the librarian: ingest, search, answer, guardrails, errors, API routes, bridge
├─ contracts/samples/     example finished reports (the shared box shape)
├─ eval/                  the 45-question exam files and the scoring program
├─ scripts/               exam, soak test, tuning sweep, smoke test, latency check
├─ tests/                 the automatic checklists
├─ docs/                  this guide and the technical docs
└─ .env                   YOUR keys (you create this from .env.example; never share it, never commit it)
```

Other docs: `docs/architecture.md` (how the research team and graph work), `docs/REPORT_CHAT.md` (how the librarian works, all
routes, error codes and settings), `docs/INTEGRATION.md` (how the two halves were joined and what is open),
`docs/tasks/` (the task lists).

---

## 9. How to run it

```text
1. Copy .env.example to .env and put your Groq or Gemini key in it.
2. Start the server:     uv run uvicorn app.api.main:app      (not with --reload: saving any code file would restart it and stop a running report)
3. Start the screens:    uv run streamlit run ui/streamlit_app.py      (opens http://localhost:8501)
4. Just looking around, no server and no key:   UI_USE_MOCK=1 uv run streamlit run ui/streamlit_app.py
```

Checks you can run any time: `uv run pytest` (the checklist), `uv run ruff check .` (tidiness),
`uv run python scripts/eval_report_chat.py` (the exam), `uv run python scripts/soak_report_chat.py` (the stress run).

---

## 10. What is left

- **Your key + a real run**: create `.env`, run one real topic start to finish, then
  `uv run python scripts/eval_report_chat.py --real-llm --max-calls 60`. This unlocks the final tuning (T17) and tells us how
  good the real answers are.
- **More real reports** (at least 5) to choose the final smoke-alarm sensitivity with confidence.
- **Done since**: the web app has the analysis panel and an "Ask for a change" box under the report ("shorten section 2"): you see the plan, confirm it, and only those sections are rewritten.
- **Writer quality** (Rishabh): sometimes the same fact appears in two sections.
- **Two libraries exist**: Deepanshu's older knowledge base (`app/kb/`) is untouched and unused by chat; decide whether to retire it.

---

## 11. Mini glossary

| Word | Meaning |
| --- | --- |
| **LLM** | The AI model that writes text (Groq or Gemini here) |
| **RAG** | "Look it up first, then answer": find the relevant cards, then let the AI answer from them |
| **Chunk** | One index card: a small piece of the report |
| **Embedding** | The "meaning fingerprint" of a chunk, used to find similar meaning |
| **Reranker** | The careful second reader that re-orders the top candidates |
| **Relevance floor** | The minimum score below which we say "not in the report" |
| **Guardrail** | A safety rule (block private data, tricks, off-topic) |
| **Citation `[1]` / `[E1]`** | `[1]` is a source in the report; `[E1]` is the excerpt number inside one answer |
| **Human-in-the-loop** | The run pauses so a person can approve or edit the outline |
| **Checkpoint** | A save point, so a paused or interrupted run can continue |
| **Contract** | The agreed shape of a finished report both teams use |
| **API** | The doorway the screens (and other programs) use to talk to the server |
| **Stand-in model** | A free fake AI used for testing the plumbing |
| **Warm-up** | Loading the models at start-up so the first question is fast |
