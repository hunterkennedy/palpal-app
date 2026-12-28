"""Query parsing, tsquery generation, contraction/synonym expansion, and
syntax-aware highlighting for transcript search.

Postgres does the heavy matching via the `palpal_search` configuration (English
stemming, no stopword removal, apostrophes stripped by normalize_search_text).
We build the tsquery ourselves so we can:

* expand common contractions ("there's" -> "there is" / "there are") and
  spelling variants ("color" -> "colour") without touching user syntax;
* generate a prefix/OR fallback query when strict search finds nothing;
* highlight the exact phrase span (including stopwords/contractions) rather
  than asking ts_headline to mark query lexemes independently.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

import snowballstemmer

_WORD_RE = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)
_SIMPLE_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_STEMMER = snowballstemmer.stemmer("english")

_APOSTROPHES = ("'", "’")

# Contractions that should also match their expanded spelling. The first
# normalized single-token form is always kept (the search index strips
# apostrophes before tokenizing), so these are additive variants.
_S_CONTRACTIONS = {
    "there": [("there", "is"), ("there", "are")],
    "it": [("it", "is")],
    "that": [("that", "is")],
    "what": [("what", "is")],
    "who": [("who", "is")],
    "he": [("he", "is")],
    "she": [("she", "is")],
    "here": [("here", "is")],
    "where": [("where", "is")],
    "how": [("how", "is")],
}
_NO_APOSTROPHE_S_CONTRACTIONS = {
    "theres": "there",
    "its": "it",
    "thats": "that",
    "whats": "what",
    "whos": "who",
    "hes": "he",
    "shes": "she",
    "heres": "here",
    "wheres": "where",
    "hows": "how",
}
_NT_CONTRACTIONS = {
    "dont": ("do", "not"),
    "doesnt": ("does", "not"),
    "didnt": ("did", "not"),
    "cant": ("can", "not"),
    "couldnt": ("could", "not"),
    "wouldnt": ("would", "not"),
    "shouldnt": ("should", "not"),
    "wont": ("will", "not"),
    "isnt": ("is", "not"),
    "arent": ("are", "not"),
    "wasnt": ("was", "not"),
    "werent": ("were", "not"),
    "havent": ("have", "not"),
    "hasnt": ("has", "not"),
    "hadnt": ("had", "not"),
    "mustnt": ("must", "not"),
    "neednt": ("need", "not"),
}

# Conservative spelling/transcription variants. Values are normalized word
# sequences; sequences with more than one word are emitted as phrases.
_SYNONYM_PAIRS = [
    ("color", "colour"),
    ("favorite", "favourite"),
    ("favor", "favour"),
    ("flavor", "flavour"),
    ("humor", "humour"),
    ("honor", "honour"),
    ("labor", "labour"),
    ("neighbor", "neighbour"),
    ("behavior", "behaviour"),
    ("armor", "armour"),
    ("harbor", "harbour"),
    ("rumor", "rumour"),
    ("savory", "savoury"),
    ("glamor", "glamour"),
    ("center", "centre"),
    ("theater", "theatre"),
    ("meter", "metre"),
    ("liter", "litre"),
    ("fiber", "fibre"),
    ("caliber", "calibre"),
    ("gray", "grey"),
    ("analyze", "analyse"),
    ("organize", "organise"),
    ("realize", "realise"),
    ("recognize", "recognise"),
    ("apologize", "apologise"),
    ("criticize", "criticise"),
    ("emphasize", "emphasise"),
    ("normalize", "normalise"),
    ("specialize", "specialise"),
    ("optimize", "optimise"),
    ("summarize", "summarise"),
    ("memorize", "memorise"),
    ("defense", "defence"),
    ("offense", "offence"),
    ("license", "licence"),
    ("traveling", "travelling"),
    ("traveled", "travelled"),
    ("canceled", "cancelled"),
    ("canceling", "cancelling"),
    ("modeling", "modelling"),
    ("labeled", "labelled"),
    ("fueled", "fuelled"),
    ("program", "programme"),
    ("catalog", "catalogue"),
    ("dialog", "dialogue"),
    ("okay", "ok"),
]

_SYNONYMS: dict[str, list[tuple[str, ...]]] = {}
for _a, _b in _SYNONYM_PAIRS:
    _SYNONYMS.setdefault(_a, []).append((_b,))
    _SYNONYMS.setdefault(_b, []).append((_a,))

_SYNONYMS.update(
    {
        "gonna": [("going", "to")],
        "wanna": [("want", "to")],
        "gotta": [("got", "to")],
        "kinda": [("kind", "of")],
        "sorta": [("sort", "of")],
        "outta": [("out", "of")],
        "lemme": [("let", "me")],
        "gimme": [("give", "me")],
        "dunno": [("dont", "know")],
    }
)

_MAX_PHRASE_VARIANTS = 32


def normalize_word(word: str) -> str:
    """Lowercase a word and strip apostrophes (matches normalize_search_text)."""
    return word.replace("'", "").replace("’", "").lower()


def stem_word(word: str) -> str:
    """Stem a normalized word with the same Snowball English algorithm as PG."""
    normalized = normalize_word(word)
    if not normalized:
        return ""
    return _STEMMER.stemWord(normalized)


def _word_alternatives(raw_word: str) -> list[tuple[str, ...]]:
    raw = raw_word.lower()
    normalized = normalize_word(raw)
    if not normalized:
        return []

    alternatives: list[tuple[str, ...]] = [(normalized,)]
    seen = {alternatives[0]}

    def add(seq: tuple[str, ...]) -> None:
        seq = tuple(normalize_word(part) for part in seq if normalize_word(part))
        if seq and seq not in seen:
            seen.add(seq)
            alternatives.append(seq)

    raw_apostrophe = raw.replace("’", "'")
    if "'" in raw_apostrophe:
        if raw_apostrophe.endswith("n't"):
            base = raw_apostrophe[:-3]
            if base == "wo":
                base = "will"
            elif base == "ca":
                base = "can"
            elif base == "sha":
                base = "shall"
            if base:
                add((base, "not"))
                if base == "can":
                    add(("cannot",))
        elif raw_apostrophe.endswith("'s"):
            base = raw_apostrophe[:-2]
            for expansion in _S_CONTRACTIONS.get(base, []):
                add(expansion)
        elif raw_apostrophe.endswith("'re"):
            add((raw_apostrophe[:-3], "are"))
        elif raw_apostrophe.endswith("'ve"):
            add((raw_apostrophe[:-3], "have"))
        elif raw_apostrophe.endswith("'ll"):
            add((raw_apostrophe[:-3], "will"))
        elif raw_apostrophe.endswith("'d"):
            base = raw_apostrophe[:-2]
            add((base, "would"))
            add((base, "had"))
        elif raw_apostrophe.endswith("'m") and raw_apostrophe[:-2] == "i":
            add(("i", "am"))
    else:
        # Normalized n't contractions without an apostrophe still expand, but
        # only for the known unambiguous forms.
        if normalized in _NT_CONTRACTIONS:
            add(_NT_CONTRACTIONS[normalized])
            if normalized == "cant":
                add(("cannot",))
        elif normalized in _NO_APOSTROPHE_S_CONTRACTIONS:
            # "theres"/"its"/"thats" are commonly typed without the apostrophe.
            base = _NO_APOSTROPHE_S_CONTRACTIONS[normalized]
            for expansion in _S_CONTRACTIONS.get(base, []):
                add(expansion)

    for synonym in _SYNONYMS.get(normalized, []):
        add(synonym)
    return alternatives


@dataclass
class QueryOperand:
    negated: bool
    is_phrase: bool
    variants: list[tuple[str, ...]]


@dataclass
class QueryPlan:
    tsquery: str | None
    highlight: HighlightSpec
    has_positive_phrase: bool = False
    relaxed_tsquery: str | None = None
    relaxed_highlight: HighlightSpec | None = None


@dataclass
class HighlightSpec:
    terms: set[str] = field(default_factory=set)
    phrases: set[tuple[str, ...]] = field(default_factory=set)
    prefix_terms: tuple[str, ...] = ()


def _extract_raw_words(text: str) -> list[str]:
    return _WORD_RE.findall(text)


def _parse_tokens(query: str):
    """Split websearch-like syntax into OR separators and operands."""
    tokens: list[tuple[str, object, bool]] = []
    i = 0
    n = len(query)
    while i < n:
        if query[i].isspace():
            i += 1
            continue
        negated = False
        if query[i] == "-":
            negated = True
            i += 1
            if i >= n or query[i].isspace():
                continue
        if i < n and query[i] == '"':
            end = query.find('"', i + 1)
            if end == -1:
                content = query[i + 1 :]
                i = n
            else:
                content = query[i + 1 : end]
                i = end + 1
            words = _extract_raw_words(content)
            if words:
                tokens.append(("phrase", words, negated))
            continue
        start = i
        while i < n and not query[i].isspace() and query[i] != '"':
            i += 1
        raw = query[start:i]
        if not raw:
            continue
        if not negated and raw.lower() == "or":
            tokens.append(("or", None, False))
            continue
        words = _extract_raw_words(raw)
        if words:
            tokens.append(("word", words, negated))
    return tokens


def _phrase_variants(words: list[str]) -> list[tuple[str, ...]]:
    variants: list[tuple[str, ...]] = [()]
    for word in words:
        alts = _word_alternatives(word)
        if not alts:
            continue
        next_variants: list[tuple[str, ...]] = []
        seen: set[tuple[str, ...]] = set()
        for prefix in variants:
            for alt in alts:
                candidate = prefix + alt
                if candidate not in seen:
                    seen.add(candidate)
                    next_variants.append(candidate)
                    if len(next_variants) >= _MAX_PHRASE_VARIANTS:
                        break
            if len(next_variants) >= _MAX_PHRASE_VARIANTS:
                break
        variants = next_variants
    return [variant for variant in variants if variant]


def parse_query(query: str) -> QueryPlan:
    tokens = _parse_tokens(query)
    clauses: list[list[QueryOperand]] = []
    current: list[QueryOperand] = []
    positive_words: list[str] = []

    for kind, payload, negated in tokens:
        if kind == "or":
            if current:
                clauses.append(current)
                current = []
            continue
        words = payload
        if kind == "phrase":
            variants = _phrase_variants(words)
            if variants:
                current.append(QueryOperand(negated=negated, is_phrase=True, variants=variants))
            if not negated:
                positive_words.extend(words)
        else:
            for word in words:
                alts = _word_alternatives(word)
                if alts:
                    current.append(QueryOperand(negated=negated, is_phrase=False, variants=alts))
                if not negated:
                    positive_words.append(word)
    if current:
        clauses.append(current)

    if not clauses:
        return QueryPlan(tsquery=None, highlight=HighlightSpec())

    has_positive_phrase = False

    def lexeme_term(word: str, prefix: bool = False) -> str:
        stem = stem_word(word)
        escaped = stem.replace("'", "''")
        return f"'{escaped}':*" if prefix else f"'{escaped}'"

    def sequence_expr(seq: tuple[str, ...], prefix: bool = False) -> str | None:
        parts = [lexeme_term(word, prefix=prefix) for word in seq if normalize_word(word)]
        if not parts:
            return None
        return " <-> ".join(parts) if len(parts) > 1 else parts[0]

    def operand_expr(operand: QueryOperand) -> str | None:
        nonlocal has_positive_phrase
        exprs: list[str] = []
        for seq in operand.variants:
            expr = sequence_expr(seq)
            if expr and expr not in exprs:
                exprs.append(expr)
            if not operand.negated and len(seq) > 1:
                has_positive_phrase = True
        if not exprs:
            return None
        combined = (
            exprs[0]
            if len(exprs) == 1
            else "(" + " | ".join(f"({expr})" if " <-> " in expr else expr for expr in exprs) + ")"
        )
        if operand.negated:
            return f"!({combined})"
        return combined

    clause_exprs: list[str] = []
    for clause in clauses:
        parts = [expr for operand in clause if (expr := operand_expr(operand))]
        if not parts:
            continue
        expr = parts[0] if len(parts) == 1 else "(" + " & ".join(parts) + ")"
        clause_exprs.append(expr)
    if not clause_exprs:
        tsquery = None
    elif len(clause_exprs) == 1:
        tsquery = clause_exprs[0]
    else:
        tsquery = " | ".join(f"({part})" for part in clause_exprs)

    # Highlight spec from positive operands (all expanded variants).
    terms: set[str] = set()
    phrases: set[tuple[str, ...]] = set()
    for clause in clauses:
        for operand in clause:
            if operand.negated:
                continue
            for seq in operand.variants:
                stems = tuple(s for s in (stem_word(w) for w in seq) if s)
                if not stems:
                    continue
                if len(stems) == 1:
                    terms.add(stems[0])
                else:
                    phrases.add(stems)
    highlight = HighlightSpec(terms=terms, phrases=phrases)

    relaxed_tsquery = None
    relaxed_highlight = None
    relaxed_stems: list[str] = []
    for word in positive_words:
        stem = stem_word(word)
        if stem and stem not in relaxed_stems:
            relaxed_stems.append(stem)
    if relaxed_stems:
        relaxed_tsquery = " | ".join(
            f"'{stem.replace(chr(39), chr(39) * 2)}':*" for stem in relaxed_stems
        )
        relaxed_highlight = HighlightSpec(prefix_terms=tuple(relaxed_stems))

    return QueryPlan(
        tsquery=tsquery,
        highlight=highlight,
        has_positive_phrase=has_positive_phrase,
        relaxed_tsquery=relaxed_tsquery,
        relaxed_highlight=relaxed_highlight,
    )


def build_relaxed_plan(plan: QueryPlan) -> QueryPlan | None:
    if not plan.relaxed_tsquery:
        return None
    return QueryPlan(
        tsquery=plan.relaxed_tsquery,
        highlight=plan.relaxed_highlight or HighlightSpec(),
        has_positive_phrase=False,
        relaxed_tsquery=None,
        relaxed_highlight=None,
    )


@dataclass(frozen=True)
class HighlightToken:
    start: int
    end: int
    stem: str


def _tokenize_text(text: str) -> list[HighlightToken]:
    tokens: list[HighlightToken] = []
    for match in _WORD_RE.finditer(text):
        stem = stem_word(match.group(0))
        if stem:
            tokens.append(HighlightToken(match.start(), match.end(), stem))
    return tokens


def highlight_ranges(text: str, spec: HighlightSpec) -> list[tuple[int, int]]:
    if not text or (not spec.terms and not spec.phrases and not spec.prefix_terms):
        return []
    tokens = _tokenize_text(text)
    if not tokens:
        return []
    ranges: list[tuple[int, int]] = []

    for phrase in spec.phrases:
        plen = len(phrase)
        if plen < 2:
            if plen == 1:
                spec_term = phrase[0]
                for token in tokens:
                    if token.stem == spec_term:
                        ranges.append((token.start, token.end))
            continue
        i = 0
        while i + plen <= len(tokens):
            if all(tokens[i + j].stem == phrase[j] for j in range(plen)):
                ranges.append((tokens[i].start, tokens[i + plen - 1].end))
                i += plen
            else:
                i += 1

    for token in tokens:
        if token.stem in spec.terms or any(
            token.stem.startswith(prefix) for prefix in spec.prefix_terms
        ):
            ranges.append((token.start, token.end))

    if not ranges:
        return []
    ranges.sort()
    merged: list[tuple[int, int]] = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def render_highlights(text: str, ranges: list[tuple[int, int]], max_chars: int = 420) -> str:
    """Escape text and wrap the given match ranges in <mark> tags.

    Long chunks are clipped to a word-bounded window around the first match so
    the interesting phrase stays visible.
    """
    if not text:
        return ""
    original_length = len(text)
    if len(text) > max_chars and ranges:
        first_start, first_end = ranges[0]
        window_start = max(0, first_start - 120)
        window_end = min(len(text), max(first_end, window_start + max_chars))
        if window_start > 0:
            next_space = text.find(" ", window_start, first_start)
            if next_space != -1:
                window_start = next_space + 1
        if window_end < len(text):
            prev_space = text.rfind(" ", first_end, window_end)
            if prev_space != -1:
                window_end = prev_space
        offset = window_start
        clipped: list[tuple[int, int]] = []
        for start, end in ranges:
            if end <= window_start or start >= window_end:
                continue
            clipped.append((max(start, window_start) - offset, min(end, window_end) - offset))
        text = text[window_start:window_end]
        ranges = clipped
        prefix = "…" if window_start > 0 else ""
        suffix = "…" if window_end < original_length else ""
    else:
        prefix = suffix = ""

    parts: list[str] = [prefix]
    pos = 0
    for start, end in ranges:
        if start > pos:
            parts.append(html.escape(text[pos:start], quote=False))
        parts.append("<mark>")
        parts.append(html.escape(text[start:end], quote=False))
        parts.append("</mark>")
        pos = end
    if pos < len(text):
        parts.append(html.escape(text[pos:], quote=False))
    parts.append(suffix)
    return "".join(parts)


def highlight_text(text: str, spec: HighlightSpec) -> str:
    ranges = highlight_ranges(text, spec)
    return render_highlights(text, ranges)
