"""C2: is a chat message written in another language than English? (Report chats answer in English only for now.)

Deliberately cautious: an English question, even with typos, shorthand or foreign names in it, must never be taken for
another language. A message counts as another language when
- most of its letters are not Latin (Hindi, Japanese, Chinese, Arabic, Russian, ...), or
- it is written in Latin letters, at least 2 of its words (and at least 40% of them) are common words of Spanish,
  French, German, Portuguese or Italian that are not English words, and those outnumber its common English words at
  least 3 to 1 ("Quali sono i risultati" has the English-looking "i"; an English question has many English words).
No AI call, no network: it runs before searching, so the reply is instant.
"""

from __future__ import annotations

import re
import unicodedata

ENGLISH_ONLY_REPLY = (
    "I can only answer in English for now. Please ask your question about {name} in English, for example: "
    '"What are the main findings?"'
)

_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)

# Common English words: one of them in a message means it is English (or mixed, which the chat can handle).
_ENGLISH = frozenset(
    "the a an is are was were be been what which who whom whose how why when where does do did can could would should "
    "will about of and or to in on at for with from by this that these those it its report give me tell show list "
    "explain summarise summarize compare there their they you your i my any all some more most than then".split()
)
# Common words of other Latin-script languages that are not English words (ambiguous ones like "was", "die", "also",
# "an", "as", "man", "do", "de", "la", "el", "e", "o" are left out on purpose).
_FOREIGN = frozenset(
    # Spanish
    "qué cuál cuáles cómo dónde cuándo cuánto cuántos por para los las del una sobre informe resumen dime dame "
    "explica principales hallazgos según es está son con pero también resultados conclusiones"
    # French
    " quel quelle quels quelles est les des du une sur rapport résumé dans avec pour qui cette sont mais aussi "
    "pourquoi comment quoi"
    # German
    " ist der das den dem und über bericht zusammenfassung wie warum welche welcher eine mit für nicht sind auch "
    "gibt wichtigsten ergebnisse berichts"
    # Portuguese
    " os um uma relatório resumo qual quais como é não são também principais conclusões mais"
    # Italian
    " il gli della delle che è sul rapporto riassunto quale quali perché sono anche risultati principali "
    "conclusioni".split()
)


def is_other_language(text: str) -> bool:
    """True when `text` is clearly written in another language than English (see the module description)."""
    letters = [ch for ch in text if ch.isalpha()]
    if len(letters) < 2:
        return False
    non_latin = sum(1 for ch in letters if not _is_latin(ch))
    if non_latin >= 2 and non_latin / len(letters) >= 0.5:
        return True
    words = [w.lower() for w in _WORD.findall(text)]
    if not words:
        return False
    foreign = sum(1 for w in words if w in _FOREIGN)
    english = sum(1 for w in words if w in _ENGLISH)
    return foreign >= 2 and foreign / len(words) >= 0.4 and english * 3 <= foreign


def _is_latin(ch: str) -> bool:
    if ch.isascii():
        return True
    try:
        return "LATIN" in unicodedata.name(ch)
    except ValueError:
        return False
