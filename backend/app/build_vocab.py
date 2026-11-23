"""
Builds the vocabulary files whose words open every chapter's lesson (with pictures).

For each chapter and language it:
  1. reads the chapter's verses from the database,
  2. lists the content words (no "le", "et", "de"... and no names),
  3. keeps only words that are ALSO common in everyday French/Spanish
     (looked up in the `wordfreq` frequency list), so learners study useful words,
     not rare biblical ones,
  4. ranks them by how often they occur in the chapter,
  5. translates the best ones to English once with Google Translate (cached on disk),
  6. writes backend/app/vocab_data/vocab_<lang>.json.

Run from the backend folder (venv active). One-time setup:  pip install wordfreq

  python -m app.build_vocab --dry-run --books John     # shows the chosen words; no Google, no files
  python -m app.build_vocab --books John               # build John (translates with Google)
  python -m app.build_vocab                            # all books, French + Spanish
  python -m app.build_vocab --refresh --books John     # redo chapters that are already in the file
  python -m app.build_vocab --books John --images      # also draw a picture for each word (see below)

Chapters already in the file are skipped, so your hand edits to the JSON are kept.
Then run `python -m app.generate_lessons` to put the words into each chapter's grammar lesson.

Pictures (--images): one per English meaning, shared by French and Spanish ("lumière" and "luz"
both show "light"). Each is drawn by Cloudflare Workers AI (FLUX.1 schnell), uploaded to the public
Supabase Storage bucket vocab_images, and saved as a VocabImage row (meaning -> public link).
Words that already have a picture are skipped, so re-runs only draw new words, and --images also
covers chapters that are already in the file. --max-images caps how many one run draws.
Needs in backend/.env: CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN, SUPABASE_URL, SUPABASE_SERVICE_KEY.
"""
import argparse
import base64
import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from app.generate_lessons import STOPWORDS, WORD_RE, clean, strip_accents, verse_triples, vocab_meaning
from app.services.vocab_store import entries_for, load_vocab, save_vocab, set_entries

DEFAULT_MIN_ZIPF = 3.0  # Zipf scale: 3 = about 1 use per million words, 5 = very common

# Words that should never become vocabulary (compared without accents, lowercase).
# Add any name or word you don't want learners to study.
EXCLUDE_WORDS = {
    "jesus", "christ", "cristo",
}


# ---------------------------------------------------------------- choosing words (pure, testable)

def base_form(token):
    """Drop French elision: l'homme -> homme, qu'il -> il (too short, dropped later)."""
    for mark in ("'", "’"):
        if mark in token:
            return token.split(mark)[-1]
    return token


def select_candidates(lang, verses, n, min_zipf, zipf):
    """
    Words that appear in this chapter AND are common in the language.

    verses: [(verse_number, target_text, english_text)]
    zipf:   function(word, lang) -> frequency score (higher = more common)
    Returns [(word, count_in_chapter, zipf_score)], best first.
    """
    stop = STOPWORDS[lang]
    count, caps, total = {}, {}, {}
    for _, target, _ in verses:
        for i, m in enumerate(WORD_RE.finditer(target)):
            raw = m.group()
            word = base_form(raw).lower()
            if len(word) < 4 or word in stop or strip_accents(word) in EXCLUDE_WORDS:
                continue
            total[word] = total.get(word, 0) + 1
            count[word] = count.get(word, 0) + 1
            if i > 0 and raw[0].isupper():
                caps[word] = caps.get(word, 0) + 1  # capitalised mid-sentence: probably a name

    scored = []
    for word, c in count.items():
        if caps.get(word) and caps[word] == total[word]:
            continue  # always capitalised -> a name (Jean, Jérusalem)
        z = zipf(word, lang)
        if z >= min_zipf:
            scored.append((word, c, round(z, 2)))
    scored.sort(key=lambda t: (-t[1], -t[2], t[0]))
    return scored[:n]


def usable_translations(candidates, translations, keep):
    """
    Pair each candidate with its English translation and drop the bad ones:
    echoes (translation is the same word, e.g. a name) and duplicates (two words meaning
    the same thing would make a trick question).
    """
    out, seen = [], set()
    for word, count, z in candidates:
        english = translations.get(word, "")
        if not english or strip_accents(english.lower()) == strip_accents(word.lower()):
            continue
        if english.lower() in seen:
            continue
        seen.add(english.lower())
        out.append({"word": word, "translation": english, "zipf": z, "count": count})
        if len(out) == keep:
            break
    return out


# ---------------------------------------------------------------- Google Translate

class Translator:
    """Translate single words to English, with a disk cache and a character budget."""

    def __init__(self, max_chars, cache_path=".translate_cache.json"):
        self.max_chars = max_chars
        self.used = 0
        self.path = Path(cache_path)
        self.cache = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google.cloud import translate_v2 as translate
            from app.config import settings

            creds = settings.google_application_credentials
            self._client = (translate.Client.from_service_account_json(creds)
                            if creds else translate.Client())
        return self._client

    def many(self, lang, words):
        todo = [w for w in words if f"{lang}:{w}" not in self.cache]
        if todo:
            chars = sum(len(w) for w in todo)
            if self.used + chars > self.max_chars:
                raise RuntimeError(
                    f"Character budget reached ({self.used}+{chars} > {self.max_chars}). "
                    "Raise --max-chars if you really want to continue."
                )
            result = self._get_client().translate(
                todo, source_language=lang, target_language="en", format_="text"
            )
            for w, r in zip(todo, result):
                self.cache[f"{lang}:{w}"] = clean(r["translatedText"]).lower()
            self.used += chars
            self.path.write_text(json.dumps(self.cache, ensure_ascii=False, indent=1), "utf-8")
        return {w: self.cache[f"{lang}:{w}"] for w in words}


# ---------------------------------------------------------------- pictures (Cloudflare -> Supabase)

FLUX_URL = "https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/@cf/black-forest-labs/flux-1-schnell"
IMAGE_BUCKET = "vocab_images"  # public Supabase Storage bucket, made on the first upload


def image_prompt(meaning):
    """What to ask the model to draw for one English meaning."""
    return (f"A simple, friendly flat illustration of '{meaning}', one clear subject in the centre, "
            "soft colours, plain light background, no text, no letters, no words")


def fallback_prompt(meaning):
    """Shorter wording, tried once when Cloudflare's content filter refuses image_prompt.
    The filter wrongly refuses everyday words ("bread", "says") now and then, and different
    wording usually gets through."""
    return f"{meaning}, children's book illustration"


class ContentRefused(RuntimeError):
    """Cloudflare's content filter refused the prompt (its error code 8007)."""


def image_file_name(meaning):
    """'the one' -> 'the-one-1a2b3c.jpg'. Safe in a URL; the short hash keeps every meaning distinct."""
    slug = re.sub(r"[^a-z0-9]+", "-", strip_accents(meaning).lower()).strip("-")[:60] or "word"
    return f"{slug}-{hashlib.md5(meaning.encode('utf-8')).hexdigest()[:6]}.jpg"


def generate_image(prompt):
    """Ask Cloudflare Workers AI (FLUX.1 schnell) for one picture. Returns the JPEG bytes."""
    from app.config import settings

    if not settings.cloudflare_account_id or not settings.cloudflare_api_token:
        raise SystemExit("Set CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN in backend/.env (see env.example).")
    request = urllib.request.Request(
        FLUX_URL.format(account=settings.cloudflare_account_id),
        data=json.dumps({"prompt": prompt, "steps": 4}).encode("utf-8"),
        headers={"Authorization": f"Bearer {settings.cloudflare_api_token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = response.read()
            if response.headers.get_content_type().startswith("image/"):
                return body  # some models answer with the image itself
    except urllib.error.HTTPError as err:
        detail = err.read().decode("utf-8", "replace")[:300]
        if err.code in (401, 403):
            raise SystemExit(f"Cloudflare refused the token ({err.code}). Check CLOUDFLARE_API_TOKEN. {detail}")
        if '"code":8007' in detail.replace(" ", ""):
            raise ContentRefused("Cloudflare's content filter refused the prompt")
        if err.code == 429 and "daily free allocation" in detail:
            raise SystemExit("Cloudflare's free daily allowance (10,000 neurons) is used up. Everything drawn so far "
                             "is saved; run the same command tomorrow to carry on.")
        raise RuntimeError(f"Cloudflare error {err.code}: {detail}")
    data = json.loads(body.decode("utf-8"))
    if not data.get("success", True) or not (data.get("result") or {}).get("image"):
        raise RuntimeError(f"Cloudflare sent no image: {data.get('errors') or data}")
    return base64.b64decode(data["result"]["image"])  # the picture comes back as base64 text


def _storage(path, body=None, headers=None, method="POST"):
    """One Supabase Storage API call with the service key (same headers as app.import_audio)."""
    from app.config import settings
    from app.import_audio import _storage_headers

    request = urllib.request.Request(
        f"{settings.supabase_url.rstrip('/')}/storage/v1/{path}",
        data=body, headers={**_storage_headers(), **(headers or {})}, method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"Supabase Storage error {err.code}: {err.read().decode('utf-8', 'replace')[:300]}")


def ensure_image_bucket():
    """Make the public bucket if it doesn't exist yet (the app loads the pictures from public links)."""
    if any(b["id"] == IMAGE_BUCKET for b in _storage("bucket", method="GET")):
        return
    _storage("bucket", json.dumps({"id": IMAGE_BUCKET, "name": IMAGE_BUCKET, "public": True}).encode("utf-8"))
    print(f"Created the public Supabase bucket {IMAGE_BUCKET}.")


def upload_image(name, jpeg):
    """Put one picture in the bucket (replacing a file of the same name). Returns its public link."""
    from app.import_audio import public_url

    _storage(f"object/{IMAGE_BUCKET}/{urllib.parse.quote(name)}", jpeg,
             {"Content-Type": "image/jpeg", "x-upsert": "true", "cache-control": "max-age=31536000"})
    return public_url(IMAGE_BUCKET, name)


def with_network_retries(label, action, tries=4):
    """
    Run action(), trying again when the connection itself fails: a dropped or reset connection,
    a timeout, or a garbled secure connection (ssl.SSLError, e.g. "bad record mac"). These are
    all OSError. An answer from the server (HTTPError) is not retried here.
    """
    for attempt in range(1, tries + 1):
        try:
            return action()
        except OSError as err:
            if isinstance(err, urllib.error.HTTPError) or attempt == tries:
                raise
            print(f"    {label}: connection problem ({type(err).__name__}); trying again in {5 * attempt} s")
            time.sleep(5 * attempt)


class ImageMaker:
    """Draws, uploads and records the pictures for one run, skipping meanings that already have one."""

    def __init__(self, db, max_images):
        from app.models import VocabImage

        VocabImage.__table__.create(bind=db.get_bind(), checkfirst=True)  # new table on an older database
        self.db = db
        self.max_images = max_images
        self.have = {row.meaning: row.image_url for row in db.query(VocabImage)}
        self.made = self.failed = 0
        self.refused = set()  # meanings the content filter refused twice; not asked again this run
        self.errors_in_a_row = 0
        self.full = False
        self._bucket_ready = False

    def draw(self, meaning):
        """(jpeg, prompt). On a content-filter refusal, tries the shorter wording once."""
        prompt = image_prompt(meaning)
        try:
            return generate_image(prompt), prompt
        except ContentRefused:
            prompt = fallback_prompt(meaning)
            return generate_image(prompt), prompt

    def add(self, entries):
        from app.models import VocabImage

        for entry in entries:
            meaning = vocab_meaning(entry)  # the same key generate_lessons looks pictures up by
            if not meaning or meaning in self.have or meaning in self.refused:
                continue
            if self.made >= self.max_images:
                self.full = True
                return
            if not self._bucket_ready:
                ensure_image_bucket()
                self._bucket_ready = True
            try:
                jpeg, prompt = with_network_retries(meaning, lambda: self.draw(meaning))
                url = with_network_retries(meaning, lambda: upload_image(image_file_name(meaning), jpeg))
            except ContentRefused:
                # Not a real error: this word just won't have a picture. Never stops the run.
                self.refused.add(meaning)
                print(f"    no picture for '{meaning}': Cloudflare's content filter refused it twice")
                continue
            except (RuntimeError, OSError) as err:  # one bad picture shouldn't stop the run...
                self.failed += 1
                self.errors_in_a_row += 1
                print(f"    picture for '{meaning}' FAILED: {err}")
                if self.errors_in_a_row >= 5:  # ...but five in a row means something is wrong
                    raise SystemExit("5 pictures in a row failed; stopping. Fix the problem above and run again.")
                continue
            self.errors_in_a_row = 0
            self.db.add(VocabImage(meaning=meaning, image_url=url, prompt=prompt))
            self.db.commit()  # saved one by one, so an interruption keeps what was made
            self.have[meaning] = url
            self.made += 1
            print(f"    picture: {meaning}")


# ---------------------------------------------------------------- main

def get_zipf():
    try:
        from wordfreq import zipf_frequency
    except ImportError:
        raise SystemExit("This needs the frequency list package. Run:  pip install wordfreq")
    return zipf_frequency


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--books", nargs="*", help='book names, e.g. John "1 John" (default: all)')
    ap.add_argument("--langs", nargs="*", default=["fr", "es"], choices=["fr", "es"])
    ap.add_argument("--dry-run", action="store_true", help="show chosen words; no Google calls, no files written")
    ap.add_argument("--refresh", action="store_true", help="redo chapters that are already in the file")
    ap.add_argument("--min-zipf", type=float, default=DEFAULT_MIN_ZIPF, help="how common a word must be (default 3.0)")
    ap.add_argument("--per-chapter", type=int, default=10, help="words to keep per chapter (default 10)")
    ap.add_argument("--max-chars", type=int, default=150000, help="Google Translate character budget for this run")
    ap.add_argument("--images", action="store_true",
                    help="also draw a picture for each word that has none yet (Cloudflare -> Supabase)")
    ap.add_argument("--max-images", type=int, default=50, help="most pictures to draw in this run (default 50)")
    args = ap.parse_args()

    zipf = get_zipf()
    from app.database import SessionLocal
    from app.models import Book, Chapter, Verse

    db = SessionLocal()
    query = db.query(Book).order_by(Book.order)
    if args.books:
        wanted = {b.lower() for b in args.books}
        books = [b for b in query.all() if b.name.lower() in wanted]
    else:
        books = query.all()
    if not books:
        raise SystemExit("No matching books found. Did you run `python -m app.import_gospels`?")

    translator = None if args.dry_run else Translator(args.max_chars)
    images = ImageMaker(db, args.max_images) if args.images and not args.dry_run else None
    files = {lang: load_vocab(lang) for lang in args.langs}
    built = skipped = short = 0

    try:
        for book in books:
            chapters = db.query(Chapter).filter(Chapter.book_id == book.id).order_by(Chapter.chapter_number).all()
            for ch in chapters:
                all_verses = db.query(Verse).filter(Verse.chapter_id == ch.id).all()
                for lang in args.langs:
                    existing = entries_for(files[lang], book.name, ch.chapter_number)
                    if existing and not args.refresh:
                        skipped += 1
                        if images and not images.full:
                            images.add(existing)  # pictures for a chapter built in an earlier run
                        continue
                    verses = verse_triples(all_verses, lang)
                    candidates = select_candidates(lang, verses, args.per_chapter + 8, args.min_zipf, zipf)
                    label = f"{book.name} {ch.chapter_number} [{lang}]"

                    if args.dry_run:
                        shown = ", ".join(f"{w} (x{c}, z{z})" for w, c, z in candidates[:args.per_chapter])
                        print(f"  {label}: {shown or 'no common words found'}")
                        continue

                    words = [w for w, _, _ in candidates]
                    entries = usable_translations(candidates, translator.many(lang, words) if words else {}, args.per_chapter)
                    set_entries(files[lang], book.name, ch.chapter_number, entries)
                    built += 1
                    if len(entries) < 4:
                        short += 1
                        print(f"  {label}: only {len(entries)} usable words (the lesson needs at least 4 for its word questions)")
                    else:
                        print(f"  {label}: {len(entries)} words")
                    if images and not images.full:
                        images.add(entries)
            if not args.dry_run:  # save after every book so an interruption loses little
                for lang in args.langs:
                    save_vocab(lang, files[lang])
    finally:
        db.close()

    if args.dry_run:
        print("\nDry run: nothing written, no Google or Cloudflare calls made.")
        return
    print(f"\nBuilt {built} chapter word lists ({short} with fewer than 4 words), skipped {skipped} already in the files.")
    print(f"Google Translate characters used this run: {translator.used}")
    if images:
        print(f"Pictures drawn this run: {images.made} (failed: {images.failed}, refused by Cloudflare's "
              f"filter: {len(images.refused)}); {len(images.have)} words have a picture in total.")
        if images.refused:
            print("  No picture for: " + ", ".join(sorted(images.refused)))
        if images.full:
            print(f"Stopped drawing at --max-images {args.max_images}. Run the same command again for the rest.")
    print("Files are in backend/app/vocab_data/. Next: python -m app.generate_lessons --replace")


if __name__ == "__main__":
    main()
