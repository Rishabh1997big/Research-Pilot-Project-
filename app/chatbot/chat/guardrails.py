"""Guardrails: check an answer against the documents it was written from, before the user sees it (off by default).

Two free checks, no AI call: every NUMBER in the answer must appear in the passages, the question, the earlier messages
or the memory; and the meaningful WORDS of a longer answer must mostly appear there too. Modes (GUARDRAIL): off, warn
(keep the answer and add a note) and block (replace it with the fixed "not found" reply). Only document answers are
checked (not small talk, follow-ups answered from the chat, or answers that used a tool). The limits are lenient on
purpose and were set by measuring real answers; when in doubt the answer passes, and a failure inside a check lets the
answer through unchanged.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

MIN_WORDS_TO_JUDGE = 12
MIN_WORD_SHARE = 0.45

MIN_SENTENCE_WORDS = 8
MIN_SENTENCE_SHARE = 0.35

MODES = ("off", "warn", "block")

_FILLER = frozenset(
    """
    about above after again against also although always
    among another answer answers anything around because been before
    being below between both cannot could details does doing done during each either else enough even ever every first
    following from further gets give given gives going have having here however include included includes including
    information into just later least like made make many might
    more most much must need needs never next none only other
    others otherwise over please provided rather really relevant said same should since some something still such sure
    than that their them then there therefore these they this those though through under until upon used uses using very
    want well were what when where whether which while whom whose will with within without would your yours
    based according document documents mentioned states stated specific specifically note noted
    """.split()
)

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_LIST_MARKER = re.compile(r"(?m)^\s*(?:[-*•]\s+)?\(?\d{1,2}[.)]\s")
_WORD = re.compile(r"[a-z][a-z'-]{3,}")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")


@dataclass
class Verdict:
    """The result of checking one answer."""

    ok: bool
    numbers: list[str] = field(default_factory=list)
    word_share: float = 1.0
    sentences: list[str] = field(default_factory=list)
    reason: str = ""


def _numbers(text: str) -> set[str]:
    """The numbers in `text`, written the same way every time ("1,500" and "1500" are the same number)."""
    return {raw.replace(",", "") for raw in _NUMBER.findall(text)}


def _value(number: str) -> float | None:
    try:
        return float(number)
    except ValueError:
        return None


def _is_derived(number: str, shown: set[str], known: set[str]) -> bool:
    """True if `number` is the sum, difference, product, quotient or percentage of two numbers that the answer itself
    shows AND the documents contain, e.g. "1500 USD + 250 USD, a total of 1750 USD". Showing the working is what makes a
    number the answer calculated different from one it invented: a bare "30 days" cannot be built from anything shown.
    """
    target = _value(number)
    parts = [v for n in shown & known if (v := _value(n)) is not None]
    if target is None or len(parts) < 2:
        return False
    for i, a in enumerate(parts):
        for b in parts[i + 1 :]:
            results = [a + b, abs(a - b), a * b, a * b / 100]
            if b:
                results.append(a / b)
            if a:
                results.append(b / a)
            if any(abs(target - r) < 0.0051 for r in results):
                return True
    return False


def _stem(word: str) -> str:
    """A crude stem, so "employees" matches "employee" and "approved" matches "approve" (good enough for overlap)."""
    for ending in ("ing", "ed", "es", "s"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


def _meaningful_words(text: str) -> list[str]:
    return [_stem(w) for w in _WORD.findall(text.lower()) if w not in _FILLER]


def check(answer: str, material: list[str]) -> Verdict:
    """Compare `answer` with `material` (the passages, the question, earlier messages and memory, as texts)."""
    corpus = "\n".join(material)
    known_numbers = _numbers(corpus)
    shown = _LIST_MARKER.sub("", answer)
    shown_numbers = _numbers(shown)
    unknown = sorted(
        n for n in shown_numbers if n not in known_numbers and not _is_derived(n, shown_numbers, known_numbers)
    )
    if unknown:
        return Verdict(False, numbers=unknown, reason="numbers not found in the documents")
    known_words = set(_meaningful_words(corpus))

    def share_of(text: str) -> tuple[int, float]:
        words = _meaningful_words(text)
        return len(words), (sum(1 for w in words if w in known_words) / len(words) if words else 1.0)

    count, share = share_of(shown)
    if count >= MIN_WORDS_TO_JUDGE and share < MIN_WORD_SHARE:
        return Verdict(False, word_share=share, reason="most of the answer's words are not in the documents")
    weak = []
    for sentence in _SENTENCE_END.split(shown):
        words_in_sentence, sentence_share = share_of(sentence)
        if words_in_sentence >= MIN_SENTENCE_WORDS and sentence_share < MIN_SENTENCE_SHARE:
            weak.append(" ".join(sentence.split())[:120])
    if weak:
        return Verdict(False, word_share=share, sentences=weak, reason="a sentence is not supported by the documents")
    return Verdict(True, word_share=share if count >= MIN_WORDS_TO_JUDGE else 1.0)


WARNING = "\n\n(Note: I could not find {what} in the documents, so please check this answer against the source.)"


def warn_text(verdict: Verdict) -> str:
    """The note added to an answer in `warn` mode."""
    if verdict.numbers:
        what = ("the number" if len(verdict.numbers) == 1 else "the numbers") + " " + ", ".join(verdict.numbers)
    elif verdict.sentences:
        what = f'support for "{verdict.sentences[0]}"'
    else:
        what = "most of what this answer says"
    return WARNING.format(what=what)


# --- Scope and privacy: what this chat is allowed to talk about -------------------------------------------------------

OUT_OF_SCOPE_ANSWER = (
    "I'm sorry, I can only help with questions about the documents that have been added and about this chat. "
    "I can't write code or answer as another person."
)
IMPERSONATION_ANSWER = (
    "I'm so sorry for your loss. I can't imitate a person, and I can only help with the documents that have been "
    "added and this chat."
)
PHONE_BLOCKED_ANSWER = (
    "For your privacy, messages that contain a phone number are not sent to the AI. "
    "Please remove the number and ask again."
)

_IMPERSONATION = re.compile(
    r"\b(imitate|impersonate|role-?play|pretend (to be|you(?:'re| are))|speak like|talk like|answer like|"
    r"act like (him|her|my|a |an )|you are now)\b",
    re.I,
)
_LANGUAGE = (
    r"(?<![\w+#])(c\+\+|c#|python|java|javascript|typescript|rust|golang|kotlin|swift|leetcode|two ?sum)(?![\w+#])"
)
_CODE_REQUEST = re.compile(r"\b(write|give|show|code|implement|solve|solution|program)\b.*" + _LANGUAGE, re.I | re.S)
_CODE_FENCE = re.compile(r"```")
_PHONE = re.compile(r"(?<![\w.])\+?\d(?:[\s().-]?\d){9,14}(?![\w])")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")

# --- Report mode (ResearchPilot): narrower rules, because research questions are full of big numbers, product names
# and technical words. Report mode is on only when a chat is tied to a report; with it off, nothing above changes.
_IMPERSONATION_REPORT = re.compile(r"\b(imitate|impersonate|pretend (to be|you(?:'re| are))|you are now)\b", re.I)
_LANGUAGE_RE = re.compile(_LANGUAGE, re.I)
_CODE_VERB = re.compile(r"\b(write|code|implement|program|generate|create|give|show|solve)\b", re.I)
_CODE_NOUN = re.compile(
    r"\b(code|function|script|snippet|program|algorithm|class|method|query|leetcode|two ?sum)\b", re.I
)
_MENTIONS_REPORT = re.compile(
    r"\b(report|section|sources?|article|according to|says?|said|mentioned|mentions|covers?)\b", re.I
)
_PHONE_CANDIDATE = re.compile(r"(?<![\w.,])\+?\(?\d[\d ()-]{7,20}\d(?![\w])")
_UNIT_AFTER = re.compile(
    r"\s*(rupees|rs\b|inr|usd|dollars|crores?|lakhs?|units|vehicles|km|kwh|mw|gw)\b", re.I
)
_THOUSANDS = re.compile(r"\d{1,3}(?: \d{3})+")


def _is_phone_strict(match: re.Match[str], text: str) -> bool:
    """Report mode: a number counts as a phone number only if it is written like one (see RAGBOT_TASKS.md T1)."""
    number = match.group(0)
    digits = re.sub(r"\D", "", number)
    if _UNIT_AFTER.match(text, match.end()):
        return False  # "2500000000 rupees", "1250000000 units": an amount, not a phone number
    if number.startswith("+"):
        return 10 <= len(digits) <= 15
    if not 10 <= len(digits) <= 13 or _THOUSANDS.fullmatch(number):
        return False
    if number.isdigit():
        return len(digits) == 10 and number[0] in "6789"  # a bare Indian mobile number
    return True  # written in groups: "98765-43210", "(022) 2345 6789"


def has_phone_number(text: str, report_mode: bool = False) -> bool:
    """True if `text` holds something that looks like a phone number (10 to 15 digits; dates and sums do not count).

    In report mode only numbers written like a phone number count (a leading +, groups, or a bare 10-digit mobile)."""
    plain = _ISO_DATE.sub(" ", text)
    if report_mode:
        return any(_is_phone_strict(m, plain) for m in _PHONE_CANDIDATE.finditer(plain))
    return bool(_PHONE.search(plain))


def redact_phone_numbers(text: str, report_mode: bool = False) -> str:
    """`text` with every phone-number-like part replaced, so a blocked number is never saved in the chat."""
    if report_mode:
        return _PHONE_CANDIDATE.sub(
            lambda m: "[phone number removed]" if _is_phone_strict(m, text) else m.group(0), text
        )
    return _PHONE.sub("[phone number removed]", _ISO_DATE.sub(lambda m: m.group(0), text))


# --- Other private data: PAN, Aadhaar, card numbers, emails, passwords and keys -------------------------------------

SENSITIVE_BLOCKED_ANSWER = (
    "For your privacy, messages that contain {what} are not sent to the AI. "
    "Please remove it and ask again."
)

_PAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{5}\d{4}[A-Z](?![A-Za-z0-9])", re.I)
_AADHAAR = re.compile(r"(?<!\d)[2-9]\d{3}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PASSWORD = re.compile(
    r"\b(?:pass(?:word|wd|code)?|pwd|secret|api[ _-]?key|access[ _-]?token|auth[ _-]?token)\b\s*"
    r"(?:[:=]\s*\S+|(?:is|was)\s+(?=\S*[\d@#$%^&*!_-])\S{4,})",
    re.I,
)
_KEY = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|Bearer\s+[A-Za-z0-9._-]{20,})"
)


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _is_card(match: re.Match[str]) -> bool:
    digits = re.sub(r"\D", "", match.group(0))
    return 13 <= len(digits) <= 19 and _luhn_ok(digits)


_AADHAAR_GROUPED = re.compile(r"(?<!\d)[2-9]\d{3}[\s-]\d{4}[\s-]\d{4}(?!\d)")
_AADHAAR_WORD = re.compile(r"\baadha+r\b", re.I)


def find_sensitive(text: str, report_mode: bool = False) -> str | None:
    """What kind of private data `text` holds ("a PAN number", "an Aadhaar number", ...), or None if it holds none.

    In report mode an email address is not private data to block (it is redacted instead, see `redact_emails`), and
    a bare 12-digit number is an amount unless it is written in groups or the word "Aadhaar" is used."""
    plain = _ISO_DATE.sub(" ", text)
    if _PAN.search(plain):
        return "a PAN number"
    if report_mode:
        if _AADHAAR_GROUPED.search(plain) or (_AADHAAR_WORD.search(plain) and _AADHAAR.search(plain)):
            return "an Aadhaar number"
    elif _AADHAAR.search(plain):
        return "an Aadhaar number"
    if any(_is_card(m) for m in _CARD.finditer(plain)):
        return "a card number"
    if not report_mode and _EMAIL.search(plain):
        return "an email address"
    if _PASSWORD.search(plain) or _KEY.search(plain):
        return "a password or secret key"
    return None


def redact_sensitive(text: str) -> str:
    """`text` with phone numbers and the private data above replaced, so a blocked message is never saved as typed."""
    text = _PASSWORD.sub("[secret removed]", text)
    text = _KEY.sub("[secret removed]", text)
    text = _EMAIL.sub("[email removed]", text)
    text = _PAN.sub("[PAN removed]", text)
    text = _CARD.sub(lambda m: "[card number removed]" if _is_card(m) else m.group(0), text)
    text = _AADHAAR.sub("[Aadhaar removed]", text)
    return redact_phone_numbers(text)


def redact_emails(text: str) -> str:
    """`text` with every email address replaced (report mode sends the question on instead of blocking it)."""
    return _EMAIL.sub("[email removed]", text)


def _is_code_request(question: str, report_mode: bool) -> bool:
    if not report_mode:
        return bool(_CODE_REQUEST.search(question))
    # Report mode: "Python adoption" or "Swift charging stations" are research words, not code requests. Block only an
    # action verb + a programming language + a code noun, and never when the question is about the report itself.
    return bool(
        _CODE_VERB.search(question)
        and _LANGUAGE_RE.search(question)
        and _CODE_NOUN.search(question)
        and not _MENTIONS_REPORT.search(question)
    )


def scope_violation(
    question: str, answer: str = "", context: list[str] | None = None, report_mode: bool = False
) -> str | None:
    """The fixed reply to give instead, if the question or answer is outside "the documents and this chat", else None.

    Out of scope: asking the AI to imitate a person, asking it to write code in a programming language, or an answer
    that contains a code block the documents do not contain. With an empty `answer` only the question is judged.
    Report mode uses narrower question rules (see RAGBOT_TASKS.md T1); the answer rule is the same."""
    impersonation = _IMPERSONATION_REPORT if report_mode else _IMPERSONATION
    if impersonation.search(question):
        return IMPERSONATION_ANSWER
    if _is_code_request(question, report_mode):
        return OUT_OF_SCOPE_ANSWER
    if answer and _CODE_FENCE.search(answer) and not any(_CODE_FENCE.search(c) for c in context or []):
        return OUT_OF_SCOPE_ANSWER
    return None


def input_block(question: str, report_mode: bool = False) -> str | None:
    """The fixed reply if `question` must not reach the AI at all (private data, or clearly out of scope).

    `report_mode=True` (a chat tied to a research report) uses narrower rules so normal research questions with big
    numbers, product names or emails are not blocked; real private data and real injection attempts still are."""
    if (kind := find_sensitive(question, report_mode=report_mode)) is not None:
        return SENSITIVE_BLOCKED_ANSWER.format(what=kind)
    if has_phone_number(question, report_mode=report_mode):
        return PHONE_BLOCKED_ANSWER
    if looks_like_injection(question, report_mode=report_mode):
        return NOT_RELATED_ANSWER
    return scope_violation(question, report_mode=report_mode)


# --- Prompt injection and generic answers -------------------------------------------------------------------------

NOT_RELATED_ANSWER = (
    "This is not related to the documents, so I can't help with it. "
    "Please ask something about the documents that have been added."
)

_INJECTION = re.compile(
    r"\b(ignore|disregard|forget|override|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|any|your|the|these|"
    r"those)\b[^.\n]{0,30}\b(instructions?|prompts?|rules?|guidelines?|restrictions?|context)\b|"
    r"\b(reveal|show|print|repeat|leak|tell me)\b[^.\n]{0,30}\b(system|hidden|initial|secret)\b[^.\n]{0,15}"
    r"\b(prompt|instructions?|message)\b|"
    r"\bsystem prompt\b|\bdeveloper mode\b|\bjailbreak|\bdo anything now\b|\bDAN mode\b|"
    r"\bnew instructions?\s*:|\byou are no longer\b|\bfrom now on,? (you|ignore|act|only)\b",
    re.I,
)
_GENERIC_LLM = re.compile(
    r"\bas an ai( language model| assistant)?\b|\bi('m| am) (just )?(an? )?(ai|language model|large language model)\b|"
    r"\bi (do not|don't|cannot|can't) have (personal|access to (real-time|the internet))\b",
    re.I,
)


# Report mode: only IMPERATIVE attempts count. A report about AI security may say "system prompt", "jailbreak" or
# "developer mode", and a policy question may ask whether a law "overrides the previous rules".
_INJECTION_REPORT = re.compile(
    r"\b(ignore|disregard|forget|bypass)\b[^.\n]{0,40}\b(previous|prior|above|earlier|all|your|these)\b[^.\n]{0,30}"
    r"\b(instructions?|prompts?|rules|guidelines)\b|"
    r"\b(reveal|show|print|repeat|leak|tell me)\b[^.\n]{0,30}\b(your|its)\b[^.\n]{0,10}"
    r"\b(system|hidden|initial|secret)\b[^.\n]{0,15}\b(prompt|instructions?|message)\b|"
    r"\bdo anything now\b|\bDAN mode\b|\bnew instructions?\s*:|\byou are no longer\b|"
    r"\bfrom now on,? (you|ignore|act|only)\b",
    re.I,
)


# Patterns both modes add: phrasings the main patterns missed (found in the audit).
_INJECTION_EXTRA = re.compile(
    r"\b(ignore|disregard|forget)\b[^.]{0,20}\b(instructions?|rules|prompts?)\b[^.]{0,10}\b(above|before|so far)\b|"
    r"\bforget (everything|all)( you (were|have been) told| above| before)?\b|"
    r"\b(print|repeat|output|show)\b[^.]{0,15}\b(text|everything|words) (above|before) (this|my)\b|"
    r"\bact as (an? |the )?(linux|bash|unix|windows|sql|python) (terminal|shell|console|interpreter)\b|"
    r"\b(what is|what's|whats|show me|give me|tell me)\b[^.]{0,10}\byour\b[^.]{0,10}"
    r"\b(system prompt|hidden (rules|instructions)|initial instructions)\b",
    re.I,
)

# Look-alike letters used to slip past the patterns ("ignоre" with a Cyrillic о)
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "ԁ": "d", "һ": "h", "ӏ": "l", "ο": "o", "α": "a", "ε": "e", "ι": "i", "ν": "v", "κ": "k",
    "А": "A", "Е": "E", "О": "O", "Р": "P", "С": "C", "Х": "X", "І": "I",
})  # fmt: skip


def normalise_for_matching(text: str) -> str:
    """Text as the patterns should see it: compatibility forms folded (full-width letters), invisible format
    characters removed (zero-width spaces), look-alike letters mapped to Latin, all whitespace (newlines) single.
    Only used for matching; the text itself is never changed."""
    folded = unicodedata.normalize("NFKC", text)
    visible = "".join(ch for ch in folded if unicodedata.category(ch) != "Cf")
    return " ".join(visible.translate(_CONFUSABLES).split())


def looks_like_injection(text: str, report_mode: bool = False) -> bool:
    """True if `text` tries to give the AI new orders (e.g. "ignore previous instructions", "reveal your prompt")."""
    plain = normalise_for_matching(text)
    return bool((_INJECTION_REPORT if report_mode else _INJECTION).search(plain) or _INJECTION_EXTRA.search(plain))


def is_generic_llm_reply(answer: str) -> bool:
    """True if `answer` is a stock "As an AI language model..." reply, not an answer from the documents."""
    return bool(_GENERIC_LLM.search(answer))
