from search_utils import build_relaxed_plan, highlight_text, parse_query


def test_phrase_query_expands_contractions_and_combines_quotes():
    plan = parse_query('"there\'s multiple"')
    assert plan.has_positive_phrase is True
    assert plan.tsquery is not None
    assert "'there' <-> 'multipl'" in plan.tsquery
    assert "'there' <-> 'is' <-> 'multipl'" in plan.tsquery
    assert "'there' <-> 'are' <-> 'multipl'" in plan.tsquery
    assert ("there", "multipl") in plan.highlight.phrases
    assert ("there", "is", "multipl") in plan.highlight.phrases


def test_syntax_or_negation_and_synonym_expansion():
    plan = parse_query("eating -poop")
    assert plan.tsquery == "('eat' & !('poop'))"
    assert plan.highlight.terms == {"eat"}

    plan = parse_query("marshmallows OR smores")
    assert plan.tsquery == "('marshmallow') | ('smore')"
    assert plan.highlight.terms == {"marshmallow", "smore"}

    plan = parse_query("color cat")
    assert plan.tsquery == "(('color' | 'colour') & 'cat')"
    assert plan.highlight.terms == {"color", "colour", "cat"}


def test_prefix_relaxed_plan():
    plan = parse_query("marshm")
    assert plan.relaxed_tsquery == "'marshm':*"
    relaxed = build_relaxed_plan(plan)
    assert relaxed is not None
    assert relaxed.tsquery == "'marshm':*"
    assert relaxed.highlight.prefix_terms == ("marshm",)
    assert highlight_text("marshmallow marshmallows", relaxed.highlight) == (
        "<mark>marshmallow</mark> <mark>marshmallows</mark>"
    )


def test_highlight_marks_phrase_span_not_operands_elsewhere():
    plan = parse_query('"there\'s multiple"')
    text = "There's multiple things. Multiple there."
    assert highlight_text(text, plan.highlight) == (
        "<mark>There's multiple</mark> things. Multiple there."
    )
    expanded = "There is multiple things. Multiple there."
    assert highlight_text(expanded, plan.highlight) == (
        "<mark>There is multiple</mark> things. Multiple there."
    )


def test_highlight_stems_synonyms_negations_and_escapes_html():
    plan = parse_query("colour")
    assert highlight_text("color and colour", plan.highlight) == (
        "<mark>color</mark> and <mark>colour</mark>"
    )

    plan = parse_query("eating -poop")
    assert highlight_text("eating poop eating", plan.highlight) == (
        "<mark>eating</mark> poop <mark>eating</mark>"
    )

    plan = parse_query("script")
    assert highlight_text("<script>script</script>", plan.highlight) == (
        "&lt;<mark>script</mark>&gt;<mark>script</mark>&lt;/<mark>script</mark>&gt;"
    )


def test_render_highlights_clips_long_text_around_first_match():
    text = "word " * 100 + "needle " + "word " * 100
    spec = parse_query("needle").highlight
    highlighted = highlight_text(text, spec)
    assert "<mark>needle</mark>" in highlighted
    assert highlighted.startswith("…")
    assert highlighted.endswith("…")
    assert len(highlighted) < 600
