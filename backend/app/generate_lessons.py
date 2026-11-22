"""Generate practice lessons for every chapter from the verses already in the database.

Run from the backend/ folder (venv active):

    python -m app.generate_lessons --dry-run --books John       # preview, writes nothing
    python -m app.generate_lessons --books John                 # write John's lessons
    python -m app.generate_lessons                              # all books, Spanish + French + English
    python -m app.build_vocab --books John                      # (first) make the vocabulary files
    python -m app.generate_lessons --replace --books John       # delete + regenerate generated lessons

How it works
------------
Your database holds the same verse in en / fr / es, matched by verse number.
That is enough to build exercises with no hand-writing:

  * multiple_choice  verse in French/Spanish -> pick the English verse
  * fill_blank       one vocabulary word removed (never a name); answer.distractors is a word bank of 4
  * reorder          scrambled words of a short verse, with the English verse shown
  * true_false       "is this the correct English translation?" (half true, half mismatched)
  * speak            say a short verse aloud (app checks with speech recognition or self-rating)

The lesson step teaches a grammar rule instead of only quizzing (the practice above is the fallback
when no rule fits a chapter). Each chapter teaches one rule from its language's curriculum
(grammar_es.py, grammar_fr.py, grammar_en.py), Mimo style.
The teaching sits on top of the questions (prompt["teach"]), so it is read on the same screen:

  * multiple_choice  a quick concept check under an explanation, and "which word is the rule?"
  * fill_blank       the rule's word blanked out of a verse; the options are its other forms
  * review           two blanks from the previous rule, so rules keep coming back
  * comprehension    translate-a-verse and true/false questions about the passage, mixed in

Every lesson step opens with the chapter's key words, from the vocabulary files made by
`python -m app.build_vocab` (there is no separate Key Words lesson any more):

  * a "new words" card listing them (the first question's prompt["teach"])
  * picture questions: "Which one means 'light'?" with four pictures to pick from
    (prompt["images"] maps each option to its picture, from the VocabImage table)
  * word -> meaning questions, showing the word's picture when it has one (prompt["image"])

Both are ordinary multiple_choice exercises, so an older app without picture support still
shows them as text. English lessons use the same words the other way round (the English
word is taught, the learner's French or Spanish word is the meaning).

The file has two halves: pure functions that build exercises (no database needed,
easy to test) and a small database part at the bottom.
"""

import argparse
import json
import random
import re
import unicodedata
from itertools import zip_longest

LANG_NAMES = {"fr": "French", "es": "Spanish", "en": "English"}

# Book names per language (John -> Juan) live in services/bible_import.py so that the
# importer, this script and the API all agree on them.
from app.services.bible_import import local_book_name  # noqa: E402
from app.services.journey import ENGLISH_ORDERS, PRACTICE_ORDER  # noqa: E402

OLD_KEY_WORDS_ORDER = 90  # the retired Key Words lessons; `--replace` deletes them
from app.services.vocab_store import entries_for, load_vocab  # noqa: E402
from app import grammar_en, grammar_es, grammar_fr  # noqa: E402

# Each language's grammar curriculum (one rule per chapter, cycling through the rules).
CURRICULA = {"es": grammar_es, "fr": grammar_fr}

# English is taught in the learner's own language, so it has one curriculum per language.
ENGLISH_CURRICULA = {base: grammar_en.for_speakers(base) for base in ENGLISH_ORDERS}

# Instructions shared by every grammar lesson; a curriculum can replace them with its own UI.
DEFAULT_UI = {
    "quick_check": "Quick check",
    "review": "Review: {fill}",
    "in_chapter": "In this chapter",
    "words_label": "NEW WORDS",
    "new_words": "New words in this chapter",
    "words_body": "Tap a word to hear it. You'll meet them again when you read.",
    "picture": 'Which one means "{word}"?',
    "meaning": "Select the English translation",
}

# A "word" is letters, with an apostrophe or hyphen allowed inside (l'homme, peut-être).
WORD_RE = re.compile(r"[^\W\d_]+(?:['’\-][^\W\d_]+)*", re.UNICODE)

# Common function words. They make poor blanks and poor vocabulary.
STOPWORDS = {
    "fr": set(
        """le la les un une des du de d l au aux et ou mais donc car ni que qu qui quoi dont où
        ce cet cette ces ceci cela ça se sa son ses leur leurs mon ma mes ton ta tes notre nos votre vos
        je tu il elle on nous vous ils elles me te lui y en ne pas plus point
        à a as ai avons avez ont est es suis sommes êtes sont été être avoir fut était étaient sera seront
        dans par pour sur sous avec sans vers chez entre comme si aussi alors très tout tous toute toutes
        même ainsi voici voilà""".split()
    ),
    "es": set(
        """el la los las un una unos unas de del al y e o u pero ni que quien quienes cuyo donde
        este esta esto estos estas ese esa eso esos esas aquel aquella su sus mi mis tu tus nuestro nuestra
        yo tú él ella nosotros vosotros ellos ellas me te se lo le les nos os
        a en con por para sin sobre entre hasta desde como si no sí también muy todo todos toda todas
        es son era eran fue fueron ser sido está están estaba ha han había he hay habéis hemos
        mismo así aquí allí entonces cuando mientras porque pues""".split()
    ),
}


# ---------------------------------------------------------------- small helpers

def clean(text):
    """Collapse whitespace so verses from the API read as one tidy line."""
    return re.sub(r"\s+", " ", text or "").strip()


def words(text):
    return WORD_RE.findall(text)


def strip_accents(s):
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def pick(rng, pool, k, used):
    """
    Choose up to k verses from pool that have not been used yet in this lesson.
    Never repeats a verse: if fewer than k fresh ones exist, you simply get fewer.
    """
    fresh = [p for p in pool if p[0] not in used]
    chosen = rng.sample(fresh, min(k, len(fresh)))
    used.update(p[0] for p in chosen)
    return chosen


# ---------------------------------------------------------------- exercise builders
# A "verse" below is a tuple: (verse_number, target_text, english_text)

def make_translate(rng, ref_prefix, chosen, mc_pool):
    """Target-language verse -> choose the English verse."""
    out = []
    for n, target, en in chosen:
        others = [p[2] for p in mc_pool if p[2] != en]
        if len(others) < 3:
            continue
        out.append({
            "type": "multiple_choice",
            "prompt": {
                "text": target,
                "instruction": "Select the English translation",
                "verse_ref": f"{ref_prefix}:{n}",
            },
            "answer": {"value": en, "distractors": rng.sample(others, 3)},
        })
    return out


def chapter_word_pool(lang, verses):
    """Lowercase content words of the chapter, usable as wrong options. Names are left out."""
    stop = STOPWORDS[lang]
    pool = {}
    for _, target, _ in verses:
        for i, m in enumerate(WORD_RE.finditer(target)):
            w = m.group()
            if (len(w) >= 4 and w.lower() not in stop and "'" not in w and "’" not in w
                    and not (i > 0 and w[0].isupper())):
                pool[w.lower()] = True
    return list(pool)


def fill_distractors(rng, answer, pool):
    """Three wrong options, preferring words of a similar length so length is no giveaway."""
    a = answer.lower()
    others = [w for w in pool if w != a]
    close = [w for w in others if abs(len(w) - len(a)) <= 2]
    source = close if len(close) >= 3 else others
    if len(source) < 3:
        return []
    picked = rng.sample(source, 3)
    return [w.capitalize() if answer[0].isupper() else w for w in picked]


def elision_base(token):
    """l'homme -> homme (the part after the last apostrophe); other tokens are returned as is."""
    for mark in ("'", "’"):
        if mark in token:
            return token.split(mark)[-1]
    return token


def blank_candidates(lang, target, vocab_words):
    """
    Words in this verse that may be blanked, as (start, end) positions in the text.
    With a vocabulary list only those words qualify. Names are never used: a word that is
    capitalised in the middle of a sentence is skipped.
    """
    stop = STOPWORDS[lang]
    spans = []
    for i, m in enumerate(WORD_RE.finditer(target)):
        raw = m.group()
        base = elision_base(raw)
        if i > 0 and raw[0].isupper():
            continue  # probably a name
        low = base.lower()
        if len(base) < 4 or low in stop:
            continue
        if vocab_words is not None and low not in vocab_words:
            continue
        spans.append((m.end() - len(base), m.end()))
    return spans


def make_fill_blank(rng, lang, ref_prefix, chosen, pool, vocab_words=None):
    """
    Blank out one word and give a word bank of 4 options plus the English hint.
    vocab_words: the chapter's vocabulary (lowercase set). The blank is always one of these
    words, and the wrong options come from the same list, so the exercise teaches the words.
    """
    out = []
    for n, target, en in chosen:
        spans = blank_candidates(lang, target, vocab_words)
        if not spans:
            continue
        start, end = rng.choice(spans)
        shown = target[start:end]
        answer = {"value": shown}
        verse_words = {w.lower() for w in words(target)}
        options = [w for w in (vocab_words or pool) if w.lower() != shown.lower() and w.lower() not in verse_words]
        if vocab_words is not None and len(options) < 3:  # tiny vocab list: top up from the chapter text
            options += [w for w in pool if w not in options and w.lower() != shown.lower() and w.lower() not in verse_words]
        distractors = fill_distractors(rng, shown, options)
        if distractors:  # without options the app falls back to typing the word
            answer["distractors"] = distractors
        out.append({
            "type": "fill_blank",
            "prompt": {
                "text_with_blank": target[:start] + "___" + target[end:],
                "instruction": "Fill in the blank",
                "verse_ref": f"{ref_prefix}:{n}",
                "hint": en,
            },
            "answer": answer,
        })
    return out


def make_reorder(rng, ref_prefix, chosen):
    """Scramble the words of a short verse. Punctuation is dropped so grading is fair."""
    out = []
    for n, target, en in chosen:
        tokens = words(target)
        shuffled = tokens[:]
        for _ in range(10):
            rng.shuffle(shuffled)
            if shuffled != tokens:
                break
        else:
            continue  # could not produce a different order
        out.append({
            "type": "reorder",
            "prompt": {
                # The English verse is part of the instruction so every screen shows it.
                "instruction": f"Put the words in order: \u201c{en}\u201d",
                "words": shuffled,
                "verse_ref": f"{ref_prefix}:{n}",
                "hint": en,
            },
            "answer": {"value": " ".join(tokens)},
        })
    return out


def make_true_false(rng, ref_prefix, chosen, pool):
    """Show a verse with an English line; the learner says whether it is the right translation."""
    flags = [True, False][:len(chosen)]
    rng.shuffle(flags)
    out = []
    for (n, target, en), is_true in zip(chosen, flags):
        shown = en
        if not is_true:
            others = [p[2] for p in pool if p[2] != en]
            if not others:
                continue
            shown = rng.choice(others)
        out.append({
            "type": "true_false",
            "prompt": {
                "text": target,
                "translation": shown,
                "instruction": "Is this the correct translation?",
                "verse_ref": f"{ref_prefix}:{n}",
            },
            "answer": {"value": is_true},
        })
    return out


def make_speak(ref_prefix, chosen):
    """Say a short verse aloud."""
    return [{
        "type": "speak",
        "prompt": {"text": target, "instruction": "Say this aloud",
                   "verse_ref": f"{ref_prefix}:{n}", "hint": en},
        "answer": {"value": target},
    } for n, target, en in chosen]


def build_practice(rng, lang, ref_prefix, verses, vocab_words=None,
                   n_translate=3, n_reorder=3, n_fill=3, n_true_false=2, n_speak=2):
    """
    Return the exercise list (without 'order') for one chapter's practice lesson.
    Every verse is used at most once in the lesson. The types that need the most specific
    kind of verse choose first (short verses for speaking and reordering, verses that contain
    a vocabulary word for fill-in-the-blank), and the general ones take what is left.
    """
    used = set()
    mc_pool = [v for v in verses if 5 <= len(words(v[1])) <= 22 and len(words(v[2])) <= 30]
    fill_pool = [v for v in verses
                 if 6 <= len(words(v[1])) <= 16 and blank_candidates(lang, v[1], vocab_words)]
    reorder_pool = [v for v in verses if 4 <= len(words(v[1])) <= 9]
    speak_pool = [v for v in verses if 3 <= len(words(v[1])) <= 8]
    word_pool = chapter_word_pool(lang, verses)

    reorder = make_reorder(rng, ref_prefix, pick(rng, reorder_pool, n_reorder, used))
    speak = make_speak(ref_prefix, pick(rng, speak_pool, n_speak, used))
    fill = make_fill_blank(rng, lang, ref_prefix, pick(rng, fill_pool, n_fill, used), word_pool, vocab_words)
    true_false = make_true_false(rng, ref_prefix, pick(rng, mc_pool, n_true_false, used), mc_pool)
    translate = make_translate(rng, ref_prefix, pick(rng, mc_pool, n_translate, used), mc_pool)

    # Interleave the types so the lesson doesn't feel repetitive; speaking goes last.
    mixed = []
    for group in zip_longest(translate, reorder, fill, true_false):
        mixed.extend(e for e in group if e is not None)
    return mixed + speak


# ---------------------------------------------------------------- key words (with pictures)

def vocab_meaning(entry):
    """The English meaning of a vocabulary entry, lower case: the key its picture is stored under."""
    return " ".join(entry.get("translation", "").lower().split())


def vocab_pairs(entries, english=False, limit=8):
    """
    (target, native, meaning) for the chapter's first `limit` vocabulary entries.
    target is the word being learned, native its meaning in the learner's language, meaning the
    English key of its picture. english=True turns them round for an English lesson: the English
    word is learned and the French or Spanish word is the meaning.
    """
    out, targets, natives = [], set(), set()
    for e in entries[:limit]:
        meaning = vocab_meaning(e)
        if not meaning or not e.get("word"):
            continue
        target, native = (meaning, e["word"]) if english else (e["word"], e["translation"])
        if target.lower() in targets or native.lower() in natives:
            continue  # two options that look the same would make a trick question
        targets.add(target.lower())
        natives.add(native.lower())
        out.append((target, native, meaning))
    return out


def build_vocab_questions(rng, pairs, images, ui, n_pictures=3, n_total=5):
    """
    The key-word questions that open a chapter's lesson: up to n_pictures "which picture is it?"
    questions (needs at least 4 words with pictures), then word -> meaning questions until there
    are n_total. The first question carries a card listing the new words. [] if under 4 words.

    pairs:  from vocab_pairs()
    images: {meaning: public picture link} (the VocabImage table)
    ui:     DEFAULT_UI merged with the curriculum's own UI (the learner's language)
    """
    if len(pairs) < 4:
        return []
    with_pic = [p for p in pairs if images.get(p[2])]
    questions, used = [], set()

    if len(with_pic) >= 4:
        for target, native, meaning in rng.sample(with_pic, min(n_pictures, len(with_pic))):
            others = rng.sample([p for p in with_pic if p[0] != target], 3)
            options = [(target, meaning)] + [(p[0], p[2]) for p in others]
            questions.append({
                "type": "multiple_choice",
                "prompt": {
                    "text": native,
                    "instruction": ui["picture"].format(word=native),
                    "audio": False,  # the word shown is in the learner's language
                    "images": {t: images[m] for t, m in options},
                },
                "answer": {"value": target, "distractors": [p[0] for p in others]},
            })
            used.add(target)

    rest = [p for p in pairs if p[0] not in used] + [p for p in pairs if p[0] in used]
    for target, native, meaning in rest[:max(0, n_total - len(questions))]:
        prompt = {"text": target, "instruction": ui["meaning"]}
        if images.get(meaning):
            prompt["image"] = images[meaning]
        questions.append({
            "type": "multiple_choice",
            "prompt": prompt,
            "answer": {"value": native,
                       "distractors": rng.sample([p[1] for p in pairs if p[0] != target], 3)},
        })

    card = teach(ui["new_words"], ui["words_body"], [(t, n) for t, n, _ in pairs[:6]], kind="example",
                 label=ui["words_label"])
    return [with_teach(questions[0], card)] + questions[1:]


# ---------------------------------------------------------------- grammar lessons (learn, then practice)

def rule_hits(rule, verse, known, verb_endings=()):
    """
    Where a verse uses the rule: a list of {start, end, word, note, options, next}.
    The first word of a verse and capitalised words are skipped (capitals, names), and so are
    uses the rule's skip_next / pronoun_forms / verb_next_forms settings rule out (see grammar_es.py).
    verb_endings: the language's VERB_ENDINGS, used to guess whether the next word is a verb.
    """
    target = verse[1]
    tokens = list(WORD_RE.finditer(target))
    wants_next = ("{next}" in rule["example"] or rule.get("needs_next")
                  or rule.get("pronoun_forms") or rule.get("verb_next_forms") or rule.get("skip_next"))
    hits = []
    for i, m in enumerate(tokens):
        raw = m.group()
        if i == 0 or raw != raw.lower():
            continue
        nxt = tokens[i + 1].group() if i + 1 < len(tokens) else None
        found = rule["match"](raw, known) if "match" in rule else rule["forms"].get(raw)
        if not found or not found[1] or (wants_next and not nxt):
            continue
        before_verb = bool(verb_endings) and nxt is not None and nxt.lower().endswith(verb_endings)
        if nxt and nxt.lower() in rule.get("skip_next", ()):
            continue
        if raw in rule.get("pronoun_forms", ()) and (
                tokens[i - 1].group().lower() in rule.get("pronoun_prev", ()) or before_verb):
            continue
        if raw in rule.get("verb_next_forms", ()) and not before_verb:
            continue
        note, wrong = found
        hits.append({"start": m.start(), "end": m.end(), "word": raw, "note": note,
                     "options": wrong, "next": nxt})
    return hits


def is_rule_word(rule, word, known):
    return bool(rule["match"](word, known)) if "match" in rule else word in rule["forms"]


def grammar_fill(rule, ref_prefix, verse, hit, instruction=None):
    n, target, en = verse
    return {
        "type": "fill_blank",
        "prompt": {
            "text_with_blank": target[:hit["start"]] + "___" + target[hit["end"]:],
            "instruction": instruction or rule["fill"],
            "verse_ref": f"{ref_prefix}:{n}",
            "hint": en,
            "rule": rule["id"],
        },
        "answer": {"value": hit["word"], "distractors": hit["options"]},
    }


def grammar_find(rng, rule, ref_prefix, verse, hit, known):
    """Show a verse and ask which of its words is the rule (the others are words from the same verse)."""
    n, target, _ = verse
    others = sorted({w for w in words(target)
                     if len(w) >= 3 and w == w.lower() and w != hit["word"] and not is_rule_word(rule, w, known)})
    if len(others) < 3:
        return None
    return {
        "type": "multiple_choice",
        "prompt": {"text": target, "instruction": rule["find"], "verse_ref": f"{ref_prefix}:{n}", "rule": rule["id"]},
        "answer": {"value": hit["word"], "distractors": rng.sample(others, 3)},
    }


def teach(title, body="", examples=(), kind="rule", **extra):
    """
    An explanation, shown above a question on the same screen (the question's prompt["teach"]).
    kind: rule (a full card), example (a verse from this chapter), tip (a one-line reminder).
    """
    block = {"kind": kind, "title": title, "body": body,
             "examples": [{"target": t, "native": n} for t, n in examples]}
    block.update(extra)
    return block


def with_teach(question, block):
    question["prompt"]["teach"] = block
    return question


def verse_card(ref_prefix, verse, start, end):
    n, target, en = verse
    return {"text": target, "translation": en, "ref": f"{ref_prefix}:{n}", "highlight": [start, end]}


def concept_check(check, instruction):
    return {
        "type": "multiple_choice",
        "prompt": {"text": check["question"], "instruction": instruction, "audio": False},
        "answer": {"value": check["answer"], "distractors": check["distractors"]},
    }


def lesson_ui(curriculum):
    """The lesson's instructions: English ones, replaced by the curriculum's own UI when it has one."""
    return {**DEFAULT_UI, **(getattr(curriculum, "UI", None) or {})}


def build_grammar(rng, curriculum, rule_index, ref_prefix, verses, known, n_fill=4, n_review=2,
                  n_translate=2, n_true_false=2):
    """
    One rule's lesson for a chapter: (rule, exercises), or (None, []) if no rule fits the text.
    The chapter's own rule is rules[rule_index]; if fewer than 3 of its verses use it, the next
    rule is tried. Every grammar question carries its teaching on top (prompt["teach"]):

      check + card 1, blank + "in this chapter" verse, check + card 2, find + card 3,
      blanks + reminder, review blanks + reminder of the previous rule

    Comprehension questions about the passage (translate a verse, true or false) are mixed in
    after the opening explanations.

    curriculum: has RULES and VERB_ENDINGS (grammar_es, grammar_fr, or grammar_en.for_speakers()),
    and optionally UI, the shared instructions in the learner's language.
    verses: (number, text being learned, translation), so the translation of an English lesson
    is the Spanish or French verse.
    """
    rules, endings = curriculum.RULES, curriculum.VERB_ENDINGS
    own_ui = getattr(curriculum, "UI", None)  # set when the lesson is taught in the learner's language
    ui = lesson_ui(curriculum)
    usable = [v for v in verses if 4 <= len(words(v[1])) <= 32 and len(words(v[2])) <= 45]
    for step in range(len(rules)):
        index = (rule_index + step) % len(rules)
        rule = rules[index]
        found = [(v, h) for v in usable if (h := rule_hits(rule, v, known, endings))]
        if len(found) >= 3:
            break
    else:
        return None, []

    rng.shuffle(found)
    used = set()
    example_verse, example_hits = found[0]
    used.add(example_verse[0])
    hit = example_hits[0]
    example = teach(ui["in_chapter"], rule["example"].format(word=hit["word"], note=hit["note"], next=hit["next"]),
                    kind="example", verse=verse_card(ref_prefix, example_verse, hit["start"], hit["end"]))
    if own_ui:
        example["label"] = ui["in_chapter"].upper()

    find = None
    for v, hs in found[1:]:
        if len({h["word"] for h in hs}) == 1:
            find = grammar_find(rng, rule, ref_prefix, v, hs[0], known)
            if find:
                used.add(v[0])
                break

    fills = []
    for v, hs in found:
        if v[0] not in used and len(fills) < n_fill:
            fills.append(grammar_fill(rule, ref_prefix, v, rng.choice(hs)))
            used.add(v[0])

    # Two blanks from the rule before, so earlier rules keep coming back. The first rule has
    # nothing before it (wrapping round to the last rule would review one not taught yet).
    review = []
    previous = rules[index - 1]
    if index > 0:
        for v in usable:
            hs = rule_hits(previous, v, known, endings) if v[0] not in used else []
            if hs and len(review) < n_review:
                review.append(grammar_fill(previous, ref_prefix, v, rng.choice(hs),
                                           instruction=ui["review"].format(fill=previous["fill"])))
                used.add(v[0])

    def tip(r):
        return teach(r["title"], r["summary"], kind="tip")

    cards = [teach(c["title"], c["body"], c["examples"], rule_title=rule["title"]) for c in rule["cards"]]
    if own_ui:
        for card in cards:
            card["label"] = ui["new_rule"]
    checks = [concept_check(c, ui["quick_check"]) for c in rule["checks"]]
    later_cards = cards[2:]  # explanations still to show once the checks have used theirs

    lesson = [with_teach(checks[0], cards[0])]
    if fills:
        lesson.append(with_teach(fills.pop(0), example))
    if len(checks) > 1:
        lesson.append(with_teach(checks[1], cards[1] if len(cards) > 1 else tip(rule)))
    elif len(cards) > 1:
        later_cards.insert(0, cards[1])
    for q in ([find] if find else []) + fills:
        lesson.append(with_teach(q, later_cards.pop(0) if later_cards else tip(rule)))

    # Comprehension questions about the passage (as in the verse practice), on verses the grammar
    # questions did not use. After the opening explanations, one comes after every two grammar questions.
    mc_pool = [v for v in verses if 5 <= len(words(v[1])) <= 22 and len(words(v[2])) <= 30]
    true_false = make_true_false(rng, ref_prefix, pick(rng, mc_pool, n_true_false, used), mc_pool)
    translate = make_translate(rng, ref_prefix, pick(rng, mc_pool, n_translate, used), mc_pool)
    if own_ui:
        for q in true_false:
            q["prompt"]["instruction"] = ui["true_false"]
        for q in translate:
            q["prompt"]["instruction"] = ui["translate"]
    comprehension = [q for pair in zip_longest(translate, true_false) for q in pair if q is not None]

    mixed = lesson[:3]
    for i, q in enumerate(lesson[3:]):
        mixed.append(q)
        if i % 2 == 1 and comprehension:
            mixed.append(comprehension.pop(0))
    mixed += comprehension
    mixed += [with_teach(q, tip(previous)) for q in review]
    return rule, mixed


# ---------------------------------------------------------------- database part

def verse_triples(verses, lang, native="en"):
    """Match target-language verses with their translation (English by default) by verse number."""
    by = {lang: {}, native: {}}
    for v in verses:
        code = getattr(v.lang, "value", v.lang)
        if code in by:
            by[code][v.verse_number] = clean(v.text)
    return [(n, by[lang][n], by[native][n]) for n in sorted(by[lang]) if n in by[native] and by[lang][n]]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--books", nargs="*", help="book names, e.g. John Mark (default: all)")
    ap.add_argument("--langs", nargs="*", default=["es", "fr", "en"], choices=["fr", "es", "en"])
    ap.add_argument("--dry-run", action="store_true", help="build and report, but write nothing")
    ap.add_argument("--replace", action="store_true", help="delete and rebuild generated lessons")
    ap.add_argument("--seed", default="1", help="change to get a different random selection")
    args = ap.parse_args()

    from sqlalchemy import inspect

    from app.database import SessionLocal
    from app.models import (Book, Chapter, Exercise, ExerciseType, LanguageCode, Lesson, LessonType, UserProgress,
                            Verse, VocabImage)

    db = SessionLocal()
    # English lessons use the French and Spanish word lists too (turned round), so load both.
    vocab_files = {lang: load_vocab(lang) for lang in ("fr", "es")}
    missing_vocab = set()
    # Pictures made by `python -m app.build_vocab --images` ({} until that has been run).
    images = ({r.meaning: r.image_url for r in db.query(VocabImage)}
              if inspect(db.get_bind()).has_table(VocabImage.__tablename__) else {})
    print(f"{len(images)} vocabulary pictures available.")

    # Every word of the Bible in each language, so generated verb forms can be checked against real text.
    known = {lang: set() for lang in args.langs}
    for lang in args.langs:
        for (t,) in db.query(Verse.text).filter(Verse.lang == LanguageCode(lang)):
            known[lang].update(w.lower() for w in words(t))

    query = db.query(Book).order_by(Book.order)
    if args.books:
        wanted = {b.lower() for b in args.books}
        books = [b for b in query.all() if b.name.lower() in wanted]
    else:
        books = query.all()
    if not books:
        raise SystemExit("No matching books found. Did you run `python -m app.import_gospels`?")

    made = skipped = 0
    sample = None

    # The old Key Words lessons (their own step on the path, now part of the lesson step).
    # --replace deletes them for the chosen books; otherwise they are only counted.
    chapter_ids = [c.id for c in db.query(Chapter.id).filter(Chapter.book_id.in_([b.id for b in books]))]
    old_key_words = db.query(Lesson).filter(Lesson.order == OLD_KEY_WORDS_ORDER,
                                            Lesson.chapter_id.in_(chapter_ids)).all()
    if old_key_words and args.replace and not args.dry_run:
        old_ids = [lesson.id for lesson in old_key_words]
        db.query(UserProgress).filter(UserProgress.lesson_id.in_(old_ids)).delete(synchronize_session=False)
        db.query(Exercise).filter(Exercise.lesson_id.in_(old_ids)).delete(synchronize_session=False)
        db.query(Lesson).filter(Lesson.id.in_(old_ids)).delete(synchronize_session=False)
        db.commit()
        print(f"Deleted {len(old_ids)} old Key Words lessons.")
    elif old_key_words:
        print(f"{len(old_key_words)} old Key Words lessons are still in the database "
              f"({'a real run with ' if args.dry_run else ''}--replace deletes them).")

    def save(chapter, lang, order, title, ltype, exercises):
        nonlocal made, skipped, sample
        # Generated lessons use order PRACTICE_ORDER (or ENGLISH_ORDERS), and the hand-written ones use
        # small numbers. Matching on order, not title, means renaming a title later never creates duplicates.
        existing = db.query(Lesson).filter(
            Lesson.chapter_id == chapter.id, Lesson.lang == LanguageCode(lang), Lesson.order == order
        ).first()
        if existing and not args.replace:
            skipped += 1
            return
        if len(exercises) < 4:
            print(f"  {title}: only {len(exercises)} exercises, skipped")
            skipped += 1
            return
        for i, e in enumerate(exercises, 1):
            e["order"] = i
        if sample is None:
            sample = {"book": book.name, "chapter": chapter.chapter_number,
                      "lesson": {"lang": lang, "order": order, "title": title, "type": ltype},
                      "exercises": exercises}
        print(f"  {title}: {len(exercises)} exercises")
        made += 1
        if args.dry_run:
            return
        if existing:
            db.query(Exercise).filter(Exercise.lesson_id == existing.id).delete()
            db.delete(existing)
            db.flush()
        lesson = Lesson(chapter_id=chapter.id, lang=LanguageCode(lang), order=order,
                        title=title, type=LessonType(ltype))
        db.add(lesson)
        db.flush()
        for e in exercises:
            db.add(Exercise(lesson_id=lesson.id, order=e["order"], type=ExerciseType(e["type"]),
                            prompt=e["prompt"], answer=e["answer"]))

    for book in books:
        chapters = db.query(Chapter).filter(Chapter.book_id == book.id).order_by(Chapter.chapter_number).all()
        for ch in chapters:
            all_verses = db.query(Verse).filter(Verse.chapter_id == ch.id).all()
            for lang in args.langs:
                # English: one grammar lesson per learner language, with that language's verses
                # as the translation. Its key words are that language's word list turned round.
                if lang == "en":
                    for base, order in ENGLISH_ORDERS.items():
                        verses = verse_triples(all_verses, "en", native=base)
                        if not verses:
                            continue
                        curriculum = ENGLISH_CURRICULA[base]
                        rng = random.Random(f"{args.seed}-{ch.id}-en-{base}")
                        rule, exercises = build_grammar(
                            rng, curriculum, (ch.chapter_number - 1) % len(curriculum.RULES),
                            f"{book.name} {ch.chapter_number}", verses, known["en"])
                        if rule:
                            pairs = vocab_pairs(entries_for(vocab_files[base], book.name, ch.chapter_number),
                                                english=True)
                            key_words = build_vocab_questions(rng, pairs, images, lesson_ui(curriculum))
                            save(ch, "en", order, f"{book.name} {ch.chapter_number} - Grammar: {rule['title']} - "
                                                  f"English for {LANG_NAMES[base]} speakers", "sentence",
                                 key_words + exercises)
                    continue

                verses = verse_triples(all_verses, lang)
                if not verses:
                    continue
                rng = random.Random(f"{args.seed}-{ch.id}-{lang}")
                ref = f"{local_book_name(book.name, lang)} {ch.chapter_number}"
                name = LANG_NAMES[lang]

                # The key words open the lesson; they come from the vocabulary file made by
                # `python -m app.build_vocab` (pictures from `--images`).
                entries = entries_for(vocab_files[lang], book.name, ch.chapter_number)
                if not entries:
                    missing_vocab.add(lang)

                # The chapter's grammar rule (rules cycle through the chapters of a book).
                curriculum = CURRICULA[lang]
                key_words = build_vocab_questions(rng, vocab_pairs(entries), images, lesson_ui(curriculum))
                rule, exercises = build_grammar(rng, curriculum, (ch.chapter_number - 1) % len(curriculum.RULES),
                                                ref, verses, known[lang])
                if rule:
                    save(ch, lang, PRACTICE_ORDER, f"{ref} - Grammar: {rule['title']} - {name}",
                         "sentence", key_words + exercises)
                    continue

                # Blanks are taken from this chapter's vocabulary when it has one.
                vocab_words = {e["word"].lower() for e in entries} or None
                save(ch, lang, PRACTICE_ORDER, f"{ref} - Verse Practice - {name}", "sentence",
                     key_words + build_practice(rng, lang, ref, verses, vocab_words))
            if not args.dry_run:
                db.commit()

    db.close()
    verb = "Would create" if args.dry_run else "Created"
    print(f"\n{verb} {made} lessons, skipped {skipped}.")
    if missing_vocab:
        print(f"Some chapters have no key words ({', '.join(sorted(missing_vocab))}): "
              "run `python -m app.build_vocab` first, then this again with --replace.")
    if not images:
        print("No vocabulary pictures yet: run `python -m app.build_vocab --images`, then this again with --replace.")
    if args.dry_run and sample:
        print("\nSample lesson (same shape as your seed JSON):")
        print(json.dumps(sample, ensure_ascii=False, indent=2)[:4000])


if __name__ == "__main__":
    main()
