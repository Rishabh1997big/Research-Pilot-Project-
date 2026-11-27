"""Compare chunking strategies on the extra sample files.  Run:  uv run python scripts/compare_samples.py

Uses your 5 real documents plus the files in data/chunking_samples/ (different file types), with the 30 questions from
scripts/compare_chunking.py plus new ones for the samples. Nothing is written to your real vector store.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import os

# This script only measures: never send its hundreds of runs to LangSmith (tracing is on in .env).
os.environ["LANGSMITH_TRACING"] = "false"


import numpy as np
from compare_chunking import QUESTIONS, SKIP_FILES, _norm, plain

from app.chatbot.config import get_settings
from app.chatbot.ingest.pipeline import load_document
from app.chatbot.vectordb.embeddings import get_embedder

SAMPLES_DIR = Path("data/chunking_samples")

NEW_QUESTIONS = [
    ("How often are production passwords rotated?", "security_memo.txt", "every 90 days"),
    ("How soon must a lost laptop be reported?", "security_memo.txt", "within 2 hours"),
    ("How often must executives get updates in a high severity incident?", "security_memo.txt", "every 4 hours"),
    ("How long after a breach must a vendor notify us?", "security_memo.txt", "within 72 hours"),
    ("What is the security training completion target?", "security_memo.txt", "98 percent"),
    ("How long does a USB exception last?", "security_memo.txt", "expire after 30 days"),
    ("What share of traffic does the canary get?", "deployment_runbook.md", "5 percent of traffic"),
    ("How long does a rollback take?", "deployment_runbook.md", "about 6 minutes"),
    ("On which days are deploys allowed?", "deployment_runbook.md", "Tuesday to Thursday"),
    ("At what error budget use may only fixes ship?", "deployment_runbook.md", "80 percent"),
    ("How soon after a rollback must an incident ticket be opened?", "deployment_runbook.md", "within 30 minutes"),
    ("How are hotfix branches named?", "deployment_runbook.md", "hotfix/ followed by the ticket number"),
    ("What did sign-up completion rise to?", "meeting_notes.md", "57 percent"),
    ("How many customers can join the beta?", "meeting_notes.md", "250 customers"),
    ("When is the mobile app launch?", "meeting_notes.md", "22 April"),
    ("What is the user research budget?", "meeting_notes.md", "12000 USD"),
    ("When are invoices due?", "service_agreement.txt", "within 45 days"),
    ("How much notice is needed to terminate for convenience?", "service_agreement.txt", "90 days written notice"),
    ("How long does confidentiality last?", "service_agreement.txt", "5 years"),
    ("Which law governs the agreement?", "service_agreement.txt", "England and Wales"),
    ("What interest applies to late payments?", "service_agreement.txt", "1.5 percent per month"),
    ("What is the liability cap?", "service_agreement.txt", "fees paid in the 12 months"),
    ("Which release added SAML single sign-on?", "changelog.md", "single sign-on with SAML"),
    ("What is the API rate limit?", "changelog.md", "600 requests per minute"),
    ("What crashed with large uploads?", "changelog.md", "larger than 2 GB"),
    ("Which release added CSV export?", "changelog.md", "CSV export"),
    ("What is the minimum Node version?", "changelog.md", "minimum Node version to 20"),
    ("How long does a standard laptop take to arrive?", "it_helpdesk_faq.txt", "within 5 working days"),
    ("What extension do I call for printer problems?", "it_helpdesk_faq.txt", "extension 4410"),
    ("When does the VPN disconnect automatically?", "it_helpdesk_faq.txt", "after 12 hours"),
    ("How often does the guest Wi-Fi password change?", "it_helpdesk_faq.txt", "changes every Monday"),
    ("What status does the API return when the rate limit is exceeded?", "api_reference.md", "status 429"),
    ("What is the maximum number of items in one order?", "api_reference.md", "items in one order is 200"),
    ("How many requests per minute does the Pro plan allow?", "api_reference.md", "| Pro | 600"),
    ("When do API keys expire?", "api_reference.md", "expire after 365 days"),
    ("What does the API return when cancelling a shipped order?", "api_reference.md", "status 409"),
    ("What is the hotel nightly rate cap?", "travel_booking_steps.txt", "180 USD"),
    ("How early should flights be booked?", "travel_booking_steps.txt", "at least 14 days before departure"),
    ("When must the expense report be submitted?", "travel_booking_steps.txt", "within 30 days"),
    ("When are trains used instead of rental cars?", "travel_booking_steps.txt", "under 400 kilometres"),
    ("How long was checkout down?", "incident_postmortem.md", "47 minutes"),
    ("What was the root cause of the outage?", "incident_postmortem.md", "pool size to 5 instead of 50"),
    ("Who owns the validation action item?", "incident_postmortem.md", "Owner: Marcus"),
    ("How many reviewers must approve configuration changes?", "incident_postmortem.md", "Require two reviewers"),
    ("What are the core working hours?", "company_handbook.docx", "10:00 to 16:00"),
    ("How many days a week can I work remotely?", "company_handbook.docx", "up to 3 days per week"),
    ("How much is the monitor allowance?", "company_handbook.docx", "Monitor | 250 USD"),
    ("What is the annual learning budget?", "company_handbook.docx", "1500 USD"),
    ("When is Founders Day?", "holiday_calendar.html", "Founders Day: 12 May"),
    ("How many floating days do I get?", "holiday_calendar.html", "3 floating days per year"),
    ("How much is holiday pay when on call?", "holiday_calendar.html", "1.5 times normal pay"),
    ("Where is Marcus Lee based?", "employee_directory.csv", "name: Marcus Lee; department: Platform"),
    ("Who is the Head of Security?", "employee_directory.csv", "role: Head of Security"),
    ("What is Dana Whitfield's email?", "employee_directory.csv", "dana.whitfield@acmecloud.example"),
    ("When did Chen Wei start?", "employee_directory.csv", "start_date: 2023-02-27"),
    ("How much does the Pro plan cost per month?", "pricing_plans.json", "name: Pro; price_usd_per_month: 29"),
    ("How much storage does the Free plan include?", "pricing_plans.json", "storage_gb: 5"),
    ("What support does Enterprise get?", "pricing_plans.json", "24/7 phone"),
    ("How many high severity findings did the audit raise?", "security_audit_report.pdf", "3 high severity findings"),
    ("How long was the exposed test database reachable?", "security_audit_report.pdf", "about 9 days"),
    ("What percent of accounts have multi-factor authentication?", "security_audit_report.pdf", "100 percent"),
    ("How long did the longest backup restore take?", "security_audit_report.pdf", "3 hours and 40 minutes"),
    ("What log retention period is recommended?", "security_audit_report.pdf", "365 days"),
]


def main() -> None:
    settings = get_settings()
    k = settings.top_k
    embedder = get_embedder()
    paths = [p for p in sorted(Path(settings.documents_dir).iterdir()) if p.suffix and p.name not in SKIP_FILES]
    paths += sorted(SAMPLES_DIR.iterdir())
    docs = [load_document(p) for p in paths]
    questions = QUESTIONS + NEW_QUESTIONS
    sources = sorted({s for _, s, _ in questions})
    query_vectors = np.array([embedder.embed_query(q) for q, _, _ in questions])

    print(f"{len(docs)} documents, {len(questions)} questions, top-k = {k}\n")
    for size, overlap in [(400, 50), (800, 100)]:
        print(f"chunk size {size}, overlap {overlap}")
        header = f"{'strategy':<11}{'chunks':>7}{'hit@1':>7}{'hit@k':>7}{'MRR':>6}"
        print(header)
        per_file: dict[str, dict[str, float]] = {}
        for name in ["fixed", "recursive", "paragraph", "heading", "auto"]:
            items = plain(name, size, overlap)(docs, embedder)
            vectors = np.array(embedder.embed_documents([it.text for it in items]))
            scores = query_vectors @ vectors.T
            ranks: list[int | None] = []
            for qi, (_, source, phrase) in enumerate(questions):
                top = [items[i] for i in np.argsort(-scores[qi])[:k]]
                ranks.append(
                    next(
                        (r for r, it in enumerate(top, 1) if it.source == source and _norm(phrase) in _norm(it.text)),
                        None,
                    )
                )
            n = len(questions)
            print(
                f"{name:<11}{len(items):>7}{sum(r == 1 for r in ranks) / n:>7.0%}"
                f"{sum(r is not None for r in ranks) / n:>7.0%}{sum(1 / r for r in ranks if r) / n:>6.2f}"
            )
            per_file[name] = {
                s: sum(ranks[i] == 1 for i, (_, src, _) in enumerate(questions) if src == s)
                / sum(src == s for _, src, _ in questions)
                for s in sources
            }
        print("\nhit@1 per file")
        print(f"{'file':<24}" + "".join(f"{n:>11}" for n in per_file))
        for s in sources:
            print(f"{s:<24}" + "".join(f"{per_file[n][s]:>11.0%}" for n in per_file))
        print()


if __name__ == "__main__":
    main()
