# ResearchPilot web UI

A Next.js front end for the existing ResearchPilot API: a landing page (`/`) and the working app (`/app`). The research
agent, the chatbot and the API are unchanged; this app talks to them through `/api/*`, which a small server route
(`src/app/api/[...path]/route.ts`) forwards to the API. The Streamlit UI in `ui/` keeps working as before.

## Run

```bash
# terminal 1, project root: the API (no --reload while reports are being written)
uv run uvicorn app.api.main:app

# terminal 2: this app
cd web
npm install          # first time only
npm run dev          # http://localhost:3000   (or: npm run build && npm start)
```

Settings (optional, in `web/.env.local`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `RESEARCHPILOT_API_URL` | `http://127.0.0.1:8000` | where the API runs |
| `RESEARCHPILOT_API_KEY` | empty | the API's `API_KEY`, if it has one; added on the server, never sent to the browser |

## What is where

| Path | What |
| --- | --- |
| `src/app/page.tsx` | landing: load curtain, split-text hero, scroll-world (6 chapters), pinned horizontal report gallery, counters, a real chat exchange, topic input |
| `src/app/app/page.tsx` + `src/components/app/ResearchApp.tsx` | the app: topic, outline review (edit, add, remove, approve), writing with drafts as sections finish and Resume after a restart, report with citations and sources, report chat. `/app?topic=...` starts a run; `/app?run=<id>` reopens a finished report |
| `src/components/app/AnalysisPanel.tsx` | the analysis under the report: run it, sentiment by section and source, recommendations, "out of date" after a change |
| `src/components/app/ChangeRequest.tsx` | "Ask for a change" under the report: the server plans the change, the person applies or drops it, only the affected sections are rewritten and the report shows the new version (a waiting plan or a running change is picked up again after a reload) |
| `src/lib/api.ts` | the API calls and outline rules (a copy of `ui/api_client.py`'s behaviour) |
| `src/lib/content.ts` | landing copy, the six real reports, measured numbers, the Unsplash photos (each checked to load) |
| `src/app/globals.css` | design tokens: paper `#F2EDE4`, ink `#14181F`, slate `#5B6672`, ember `#E4572E` (small text on paper uses `#A93B1A` for contrast), z-index scale |

Design: Fraunces (display) and Instrument Sans (body); GSAP + ScrollTrigger with Lenis smooth scroll; a custom cursor
for mouse users; every animation has a `prefers-reduced-motion` path (the scroll-world becomes plain stacked chapters,
counters show their final values, no smooth scroll, no curtain).
