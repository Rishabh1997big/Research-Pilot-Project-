"""Custom routing: decide, before any searching, what kind of message this is (off by default, rules only, no AI call).

    chat       small talk, thanks, arithmetic, the date or time: skips the document search.
    followup   a short continuation, or a bare term such as "extension 4410": searches, but still answers from the
               conversation if nothing is found.
    docs       anything else: searches, and if nothing relevant is found replies with a fixed "not found" answer.

A message that matches no "chat" rule goes to the documents, so a real question is never lost to a too-greedy rule.
This module only decides; `wire` adds the routed flow to the graph (called from app/chat/engine.py).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from langchain_core.messages import AIMessage
from langgraph.graph import END, START

from app.chatbot.chat.language import is_other_language

CHAT, FOLLOWUP, DOCS = "chat", "followup", "docs"

NOT_FOUND_ANSWER = (
    "I could not find that in the documents. I can answer questions about the documents that have been added, "
    "do arithmetic and tell you the date and time."
)
# Report chats (ResearchPilot, RAGBOT_TASKS.md T7/T8).
REPORT_NOT_FOUND_ANSWER = (
    "This is not in the report. I can only answer questions about the report you selected. "
    "Try rephrasing, or ask about a section or topic the report covers."
)


# Report chats: a question about the report AS A WHOLE ("give me conflicts between different reports", "summarise the
# report", "do the estimates disagree?"). No single passage answers it, so the reranker scores every passage near 0,
# below its floor, and the chat used to reply "This is not in the report" although the figures were all there.
_REPORT_WIDE = re.compile(
    r"\b(conflict\w*|contradict\w*|disagree\w*|inconsisten\w*|discrepanc\w*|compar\w*|differences?|differ|"
    r"agree|consensus|vary|varies|summar[iy]\w*|overview|tl;?dr|gist|recap|"
    r"(key|main|major) (points?|takeaways?|findings?|messages?|insights?|themes?)|"
    # "the 3 most important findings", "top findings", "key facts", "the highlights", "the report's conclusions"
    r"((\d+|three|five|top|key|main|major|most important|important|biggest|central|core) )+(points?|takeaways?|"
    r"findings?|messages?|insights?|themes?|facts|results|conclusions|lessons|highlights)\b(?! (of|about|for|on) )|"
    r"highlights|(the|its|report's) conclusions|"
    r"(all|every|each|the different|different) (sections?|sources?|reports?|estimates?|figures?|forecasts?)|"
    r"(whole|entire|full) report|what does (the|this) report (say|cover|conclude)(?! about)|"
    # a verdict over the whole comparison: "Which language wins overall?", "pros and cons", "bottom line"
    r"wins?|winner|overall|verdict|bottom line|pros and cons|advantages and disadvantages|"
    r"strengths and weaknesses|which (one|option|language|is) (is )?better)\b"
)


# Questions about the report itself, answered by its structure (sources, sections, websites), not by its text.
# "sources of revenue" is about the topic, so "source(s) of" never counts.
_ABOUT_REPORT = re.compile(
    r"\b(how many|which|what|list( the| all)?|name the|show( me)?( the)?) (sources?|references|citations|websites?|"
    r"sites|links|urls|sections?|chapters?|parts)\b(?! of)|"
    r"\b(sources?|references|websites?|sites|links) (does|do|did|are|were|is) (the |this )?(report|it)\b|"
    r"\b(report|it) (cites?|uses?|references?|links? to)\b|\bwhere (does|did) (the |this )?(report|it|information) "
    r"come from|\bhow (reliable|trustworthy|accurate|credible|recent|up to date|current) is (the |this )?(report|it)\b|"
    r"\b(is|was) (the |this )?report (reliable|trustworthy|accurate|credible|verified|up to date)|"
    r"\b(outline|structure|table of contents) of (the |this )?report\b|\bwhat('s| is) missing (from|in) (the |this )?"
    r"report|\b(limitations|gaps) (of|in) (the |this )?report\b|"
    # "What is this report about?", "Tell me about this report", "What topics does the report cover?"
    r"\bwhat('s| is| was) (the |this )?(report|document|it) about\W*$|"
    r"\b(tell me about|describe|explain) (the |this )?report\W*$|"
    r"\bwhat (topics|subjects|areas|themes) (does|did) (the |this )?report (cover|discuss|include)\b"
)
# A question that assumes something ("Why does the report say X?", "Why is the Netherlands the top performer?"): the
# claim may be false, so the whole report is read and the answer checks the claim first.
_PREMISE = re.compile(
    r"\bwhy (does|did|do|would) (the |this )?report (say|claim|state|suggest|mention|argue|conclude|recommend)|"
    r"\b(the|this) report (says|claims|states|suggests|concludes) (that )?|\bis it true that\b|\bconfirm that\b|"
    r"\b(since|given that|as) the report (says|claims|states|shows)|"
    r"^why (is|are|was|were) .{2,60} the (top|best|largest|biggest|leading|main|worst|smallest|first|only)\b"
)


def is_about_report(text: str) -> bool:
    """True for a question about the report itself: its sources, sections, websites, reliability or gaps."""
    return bool(_ABOUT_REPORT.search(_normal(text)))


def is_premise_question(text: str) -> bool:
    """True for a question that assumes a claim the report may not make ("Why does the report say ...?")."""
    return bool(_PREMISE.search(_normal(text)))


def is_report_wide(text: str) -> bool:
    """True for a question about the whole report: compare, conflicts, summary, key findings, all sources..."""
    return bool(_REPORT_WIDE.search(_normal(text)))


def not_found_answer(report_mode: bool) -> str:
    """The fixed "not found" reply for an ordinary chat or a report chat."""
    return REPORT_NOT_FOUND_ANSWER if report_mode else NOT_FOUND_ANSWER

_SMALLTALK_CORE = {
    "hi", "hello", "hey", "hiya", "thanks", "thank", "thx", "ty", "ok", "okay", "cool", "great", "nice", "perfect",
    "bye", "goodbye", "cheers", "morning", "afternoon", "evening", "night", "yes", "no", "yep", "nope", "sure",
    "awesome", "brilliant", "fine", "alright", "lol", "haha", "sup", "yo", "wow", "hmm", "yeah", "yup", "heya", "np",
    "cya", "lovely", "fab", "cheerio",
}  # fmt: skip
_SMALLTALK_FILLER = {
    "there", "you", "so", "much", "a", "lot", "very", "again", "good", "see", "later", "soon", "take", "care", "have",
    "day", "the", "that", "is", "all", "for", "now", "got", "it", "i", "will", "bit", "many", "and", "your", "help",
    "appreciate", "understood", "makes", "sense", "that's", "it's", "right", "thank", "assistant", "bot", "mate",
    "buddy", "one", "then", "helps", "helped", "well", "done", "up", "oh", "ah", "um", "uh",
}  # fmt: skip
_BOT_PHRASE = (
    r"(?:(?:who|what) are you|what can you (?:do|help with)|what do you do|how can you help(?: me)?|"
    r"how are you(?: doing| today)?|(?:can|could) you help(?: me)?|help|what is your name|what's your name|"
    r"what are you called|introduce yourself|tell me about yourself)"
)
# The WHOLE message must be about the bot (a greeting in front and two such phrases are fine). It used to match
# anywhere, so "Can you help me understand the market size in the report?" was small talk: no search, and the
# answer was "This is not in the report".
_ABOUT_THE_BOT = re.compile(
    r"(?:(?:hi|hey|hello|hiya|heya|yo),? )?" + _BOT_PHRASE + r"(?:(?:,| and| or|\?) ?" + _BOT_PHRASE + r")?"
    r"(?: bot| mate| please| there)?"
)
_GREETING_QUESTION = re.compile(
    r"^((hi|hey|hello|hiya|heya|yo),? )?(how'?s it going|how is it going|how are things|how'?s your day|what'?s up|"
    r"whats up|are you (there|around)|anyone (there|around)|you (there|around))( bot| mate)?$"
)
_PRAISE_OR_GOODBYE = re.compile(
    r"^(good|great|nice|excellent|awesome|well) (job|work|one|done)$|^see (you|ya)( later| soon| tomorrow)?$|"
    r"^take care$|^have a (good|great|nice|lovely) \w+$|^talk (to you )?later$|"
    r"^(all good|no worries|no problem|no probs)$"
)

_MATH_LEAD = re.compile(r"^(what is|what's|whats|calculate|compute|how much is|solve|evaluate|work out|find)\s+")
_MATH_ONLY = re.compile(r"[\d\s.,+\-*/x×÷^%()]+")
_MATH_OPERATION = re.compile(r"\d\s*[+\-*/x×÷^%]\s*[\d(]")
_MATH_WORD_OP = re.compile(r"\b(plus|minus|times|multiplied by|divided by)\b")
_MATH_OPERATORS = {"plus": "+", "minus": "-", "times": "*", "multiplied by": "*", "divided by": "/"}
_MATH_WORDS = re.compile(r"\d+(\.\d+)?\s*(%|percent)\s*of\s*\d|square root of|\bsqrt\b|\bsquared\b|\bcubed\b")

_ASK = r"((please|pls|can you|could you|tell me|give me|show me|do you know|may i know|what is|what's|whats|the) )*"
_WHEN = r"(date|time|day|year|month)"
_TIME = re.compile(
    _ASK + r"(what (time|day|date|year|month) is it( now| today| right now)?|"
    r"((the )?(current |today's |todays |today |present )?" + _WHEN + r"( (and|&) (the )?" + _WHEN + r")?"
    r"( now| today| right now| currently| in [a-z ]{2,30})?)|"
    r"today's date|todays date|what day is (it )?(today|tomorrow|yesterday)|"
    r"(tomorrow|yesterday)'?s? (date|day)|what is today|what's today)( please| pls)?"
)
_DAYS_UNTIL = re.compile(
    r"how (many )?(days?|weeks?|months?) (are there )?(until|till|since|to go until) (the )?"
    r"(\d|january|february|march|april|may |june|july|august|september|october|november|december|christmas|new year|"
    r"easter|tomorrow|next |my birthday|diwali|eid|halloween|today)"
)
# "without using any tool, 95*95": a remark about tools says nothing about what kind of question it is.
_TOOL_REMARK = re.compile(
    r"\b(without|no|don't use|do not use|not using)( using)?( any| the)? (tools?|calculator)\b[,:]?"
)

_QUESTION_WORDS = {
    "what", "how", "when", "where", "who", "whom", "whose", "which", "why", "can", "could", "do", "does", "did", "is",
    "are", "was", "were", "will", "would", "should", "may", "might", "tell", "explain", "show", "give", "list",
    "describe", "find", "write", "translate", "summarise", "summarize", "compare", "define", "name", "state",
    "provide", "calculate", "convert", "create", "make", "draw", "recommend", "suggest", "look", "search", "check",
    "pls", "plz", "please",
}  # fmt: skip
_ASKING_WORDS = {
    "what", "how", "when", "where", "who", "whom", "whose", "which", "why", "tell", "explain", "describe", "please",
    "pls", "plz", "calculate", "convert", "translate", "need", "want", "wanna", "looking", "share", "send", "find",
    "know", "show", "give", "get", "about", "asked",
}  # fmt: skip
_LEADING_GREETING = re.compile(r"^(hi|hello|hey|hiya|heya|yo|good (morning|afternoon|evening))\b[\s,!.:-]*")
_INTRODUCTION = re.compile(
    r"^(my (name|team|role|job|title|age|location|city|department) (is|are)\b|i('m| am)\b|i (work|live|prefer|like|"
    r"love|study|joined|started)\b|call me\b|we('re| are)\b|we (work|use)\b)"
)

_FOLLOWUP_START = re.compile(
    r"^(and|also|then|so|but|what about|how about|why|how come|tell me more|more (detail|info)|go on|continue|"
    r"can you (explain|clarify|elaborate|repeat)|could you (explain|clarify|elaborate|repeat)|explain (that|it|this)|"
    r"what do you mean|what does that mean|really|sorry|please (explain|clarify|repeat)|and what)\b"
)
_FOLLOWUP_PRONOUN = re.compile(r"\b(it|its|that|this|those|these|they|them|their|there|he|she|him|her)\b")
_ABOUT_THE_CHAT = re.compile(
    r"\bmy (name|team|role|job|age|location|city|preference)\b|who am i|what did i (say|ask|tell|mention)|"
    r"what was my|what (is|was) my|\bearlier\b|\bbefore\b|\bremember\b|i (told|asked|said|mentioned)|"
    r"we (talked|discussed|spoke|covered)|previous(ly)?|last (question|message|time)|what we"
)


def _normal(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").split())


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text)


def is_small_talk(text: str) -> bool:
    """Greetings, thanks, goodbyes and questions about the bot itself ("who are you?")."""
    plain = _normal(text).strip(" .!?,")
    if _ABOUT_THE_BOT.fullmatch(plain) or _PRAISE_OR_GOODBYE.fullmatch(plain) or _GREETING_QUESTION.fullmatch(plain):
        return True
    words = _words(plain)
    return (
        0 < len(words) <= 6
        and all(w in _SMALLTALK_CORE or w in _SMALLTALK_FILLER for w in words)
        and any(w in _SMALLTALK_CORE for w in words)
    )


def is_maths(text: str) -> bool:
    """A sum such as "25 * 4", "what is 100/4?" or "15% of 240"."""
    plain = _MATH_WORD_OP.sub(lambda m: f" {_MATH_OPERATORS[m.group(1)]} ", _normal(text).strip(" .!?="))
    if _MATH_WORDS.search(plain):
        return True
    expression = _MATH_LEAD.sub("", plain).strip(" .!?=")
    return bool(_MATH_ONLY.fullmatch(expression) and _MATH_OPERATION.search(expression))


def is_date_or_time(text: str) -> bool:
    """A question about the clock or calendar ("what time is it?", "how many days until Christmas?")."""
    plain = _normal(text).strip(" .!?")
    return bool(_TIME.fullmatch(plain) or _DAYS_UNTIL.match(plain))


def is_question_like(text: str) -> bool:
    """True for a question or a request; False for a plain statement such as "My name is Priya"."""
    plain = _normal(text)
    words = _words(plain)
    return "?" in plain or (bool(words) and words[0] in _QUESTION_WORDS)


def is_personal_statement(text: str) -> bool:
    """A statement about the speaker ("My name is Priya", "I work in the Platform team"), also after a greeting."""
    plain = _LEADING_GREETING.sub("", _normal(text), count=1)
    return bool(_INTRODUCTION.match(plain)) and not any(w in _ASKING_WORDS for w in _words(plain))


def is_followup(text: str) -> bool:
    """A continuation of the earlier conversation. Only meaningful when the chat has earlier messages."""
    plain = _normal(text)
    return bool(_FOLLOWUP_START.search(plain) or _FOLLOWUP_PRONOUN.search(plain) or _ABOUT_THE_CHAT.search(plain))


def classify(message: str, has_history: bool, report_mode: bool = False) -> str:
    """The route for `message`: CHAT, FOLLOWUP or DOCS (see the module description).

    Report chats (T8): only small talk and other languages (C2) are CHAT; everything else is DOCS, so a question the
    report cannot answer gets the fixed "not in the report" reply. There is no maths/date shortcut (a sum about report
    figures must still reach the report) and no FOLLOWUP route (follow-ups are rewritten into standalone questions
    before searching)."""
    message = _TOOL_REMARK.sub(" ", _normal(message)).strip() or message
    if report_mode:  # C2: another language gets the instant English-only reply, like small talk (no search, no AI)
        return CHAT if is_small_talk(message) or is_other_language(message) else DOCS
    if is_small_talk(message) or is_maths(message) or is_date_or_time(message):
        return CHAT
    if not is_question_like(message):
        return CHAT if is_personal_statement(message) else FOLLOWUP
    if has_history and is_followup(message):
        return FOLLOWUP
    return DOCS


def _router_node(state: Any) -> dict[str, Any]:
    """Graph step: look at the newest user message and record the route in the notebook (shows up in traces)."""
    messages = state["messages"]
    has_history = sum(1 for m in messages if m.type in ("human", "ai")) > 1
    return {"route": classify(messages[-1].text, has_history, report_mode=bool(state.get("report_id")))}


def _not_found_node(state: Any) -> dict[str, Any]:
    """Graph step: the fixed "not in the documents" (or, in a report chat, "not in the report") answer. No AI call,
    and no sources."""
    answer = not_found_answer(bool(state.get("report_id")))
    return {"messages": [AIMessage(content=answer)], "sources": [], "context": []}


def wire(
    builder: Any, retrieve: Callable[..., Any], after_search: str, greet: Callable[..., Any] | None = None
) -> None:
    """Add the routing steps to the flow chart (called by the engine when GRAPH_ROUTER is on).

        START -> router -+-> chat ---------------------------------------------> `after_search`
                         +-> docs / followup -> retrieve -+-> passages found ---> `after_search`
                                                          +-> nothing found, docs -> not_found -> END
                                                          +-> nothing found, followup -> `after_search`

    `after_search` is the step that follows searching in the classic chart: "memory" when conversation memory is on,
    otherwise "generate".
    """
    builder.add_node("router", _router_node)
    builder.add_node("retrieve", retrieve)
    builder.add_node("not_found", _not_found_node)
    builder.add_edge(START, "router")
    targets = {"retrieve": "retrieve", after_search: after_search}
    if greet is not None:  # report chats: small talk gets an instant fixed reply (no search, no AI call)
        builder.add_node("greet", greet)
        builder.add_edge("greet", END)
        targets["greet"] = "greet"

    def after_router(state: Any) -> str:
        if state["route"] in (DOCS, FOLLOWUP):
            return "retrieve"
        if greet is not None and state.get("report_id"):
            return "greet"
        return after_search

    builder.add_conditional_edges("router", after_router, targets)
    builder.add_conditional_edges(
        "retrieve",
        lambda state: "not_found" if state["route"] == DOCS and not state["sources"] else after_search,
        {"not_found": "not_found", after_search: after_search},
    )
    builder.add_edge("not_found", END)
