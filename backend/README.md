# BibleLingo backend

This is the API behind the app, plus the scripts that fill its database. It's written in Python
with FastAPI, and the data lives in PostgreSQL on Supabase. The Bible text is the whole New
Testament in English, Spanish and French, all public-domain translations.

## The one rule: use the virtual environment

Run every command from inside the `backend` folder, with the virtual environment turned on.
If you don't, Python can't find the project's packages and you'll get errors like
`No module named 'pydantic_settings'` or `No module named uvicorn`.

In PowerShell:

```powershell
cd backend
venv\Scripts\Activate.ps1
```

Your prompt should now start with `(venv)`. You need to do this again in every new terminal.
If PowerShell refuses to run the script, you can skip activating and call the venv's Python
directly instead: `venv\Scripts\python.exe -m app.import_gospels` works the same as
`python -m app.import_gospels` with the venv on.

In Git Bash it's `source venv/Scripts/activate`, and on macOS or Linux `source venv/bin/activate`.

## What's in here

```
backend/
├── app/
│   ├── main.py                    starts the API and plugs in the routers
│   ├── config.py                  reads your settings from .env
│   ├── database.py                the database connection
│   ├── models.py                  the tables: books, chapters, verses, lessons, users, pictures...
│   ├── schemas.py                 the shape of each request and response
│   ├── auth.py                    checks Google sign-in and makes our own login tokens
│   ├── routers/                   the API endpoints (see "The API" below)
│   ├── services/                  logic the routers and scripts share
│   │
│   ├── import_gospels.py          script: download the Bible text and save the verses
│   ├── build_vocab.py             script: pick each chapter's key words (and draw their pictures)
│   ├── generate_lessons.py        script: build every chapter's lesson
│   ├── grammar_es.py, _fr, _en    the grammar rules the lessons teach
│   ├── fetch_bible_brain_audio.py script: copy the French recordings into Supabase
│   ├── import_audio.py            script: link each chapter to its recording
│   ├── seed.py                    script: load the old hand-written John 1 lessons
│   └── vocab_data/                each chapter's key words, one file per language
├── requirements.txt
├── env.example                    a template for your .env
├── .env                           your own keys and passwords (never commit this)
└── gcp-service-account.json       your Google key file (never commit this either)
```

## First-time setup

### 1. Make the virtual environment

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

You only install once, and again whenever `requirements.txt` changes.

### 2. Make the database on Supabase

1. On supabase.com, create a project and pick a database password. Use only letters and numbers:
   characters like `@ : / ? # %` break the connection string.
2. Open the project, click **Connect** at the top, and copy the **Transaction pooler** string.
   Its host ends in `pooler.supabase.com` and its port is `6543`.
3. Put your real password into that string where the placeholder is. Leave out the square
   brackets; they're part of the placeholder, not the password.

Use the pooler string, not the "direct connection" one. The direct one fails on networks without
IPv6, and the pooler is the better fit for a server that opens a connection per request.

### 3. Write your `.env`

```powershell
copy env.example .env
```

Then open `.env` and fill it in. Every line has a comment saying what it's for. The ones you need
on day one are `DATABASE_URL` (the pooler string) and `JWT_SECRET_KEY` (any long random string).
The rest are only needed for the feature they mention: Google sign-in, the translate button,
the audio scripts, or the vocabulary pictures.

To check which database you're connected to (this prints the host, never the password):

```powershell
python -c "from app.config import settings; print(settings.database_url.split('@')[-1])"
```

You should see a host ending in `pooler.supabase.com:6543/postgres`. If you get an error saying
`database_url` is missing, Python didn't find your `.env`: make sure you're in the `backend`
folder and the file is called exactly `.env`.

### 4. Google Translate (for the translate button)

1. In Google Cloud Console, pick a project and turn on the **Cloud Translation API**. It needs a
   billing account, but the first 500,000 characters each month are free.
2. Create a **service account** with the role **Cloud Translation API User**, then make a
   **JSON key** for it.
3. Save the key as `backend/gcp-service-account.json`.

The server keeps its own limits so a public demo can't run up a bill: 30 translations per visitor
every 10 minutes, and 16,000 characters a day for everyone together (`TRANSLATE_DAILY_CHAR_CAP`).
Both reset when the server restarts.

## Filling the database

Run these in order. You only need to do it once per database, and every script is safe to run
again: it skips or updates what's already there. Most have a way to try them first without
writing anything (`--sample`, `--check` or `--dry-run`).

### The Bible text

```powershell
python -m app.import_gospels --sample
python -m app.import_gospels
```

The first command prints Matthew 1 in all three languages and saves nothing, so you can see that
the text looks right. The second saves all 27 books (about 800 downloads; they're cached in
`.bible_cache/`, so a second run is quick). Add `--books John Mark` to load only some books.
The tables are created on the first run.

### The key words and their pictures

```powershell
python -m app.build_vocab --dry-run --books John
python -m app.build_vocab
python -m app.build_vocab --images
```

`build_vocab` picks about ten useful words per chapter and translates them once with Google
Translate. It writes them to `app/vocab_data/vocab_fr.json` and `vocab_es.json`, which you can
edit by hand; a later run won't overwrite chapters that are already there (unless you add
`--refresh`).

`--images` also draws a picture for each word. Cloudflare Workers AI does the drawing, the picture
goes into a public Supabase Storage bucket called `vocab_images`, and its link is saved in the
`vocab_images` table. Words share pictures by meaning, so French "lumière" and Spanish "luz" use
the same one. One run draws at most 50 (change it with `--max-images`); run it again for the rest.
It needs `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`, `SUPABASE_URL` and
`SUPABASE_SERVICE_KEY` in `.env`.

Abstract words ("the one", "replied") don't make good pictures. Have a look at them in the
Supabase bucket, and delete the row in `vocab_images` for any you don't like. That word then
shows without a picture, or gets redrawn the next time you run `--images`.

### The lessons

```powershell
python -m app.generate_lessons --dry-run --books John
python -m app.generate_lessons --replace
```

Every chapter gets one lesson in each language. It opens with the chapter's key words (a card
listing them, picture questions, and word questions) and then teaches a grammar rule with verses
from the chapter. English lessons are taught in Spanish or French and use the same words the
other way round.

Without `--replace`, chapters that already have a lesson are left alone. Use `--replace` after
you've changed the words or added pictures. It also deletes the old "Key Words" lessons from
before the key words moved into the main lesson.

### The audio

The app plays a real recording when a chapter has one, and reads the text aloud when it doesn't.

French recordings come from Bible Brain. You need a free key from
[4.dbt.io](https://4.dbt.io/api_key/request) in `BIBLE_BRAIN_API_KEY`:

```powershell
python -m app.fetch_bible_brain_audio --list
python -m app.fetch_bible_brain_audio --check
python -m app.fetch_bible_brain_audio
python -m app.import_audio --lang fr --check
python -m app.import_audio --lang fr
```

1. `--list` shows which recordings your key is allowed to copy. The script uses `FRNTLSN2DA`
   (the whole New Testament, several voices), so that one needs to be on the list.
2. `--check` asks about every chapter and tells you what's missing and how much storage the copy
   will take. It copies nothing. The free Supabase plan has 1 GB for all files together, and the
   script won't go past that; copy a few books at a time with `--books` if it doesn't fit.
3. The plain command downloads each chapter and uploads it to the `LSG1910_NT_audio` bucket.
   If a chapter fails, the others carry on, and running the command again retries just the
   failed ones.
4. `import_audio` saves each chapter's link in the database. Run it with `--check` first and open
   one of the links it prints to make sure it plays.

Spanish works the same way with `python -m app.import_audio` (Spanish is the default), using the
files already in the `RVA1909_NT_audio` bucket.

### Changing a table

Tables are made with `create_all`, and that never changes a table that already exists. If you add
a column to `models.py`, you have to add it in Supabase yourself, in the SQL Editor
(`ALTER TABLE ... ADD COLUMN ...`). The scripts handle the columns and tables they need on their
own. Moving to Alembic migrations would fix this properly.

## Running the server

```powershell
python -m uvicorn app.main:app --reload
```

Open http://localhost:8000/docs to try every endpoint in the browser. `Ctrl+C` stops it.

To use it from your phone on the same Wi-Fi, add `--host 0.0.0.0`. The app runs separately
(`npx expo start` in `bible-lang-app`), so you'll have two terminals going.

## The API

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | `{"status": "ok"}`, or a 503 if the database can't be reached |
| GET | `/journey?lang=fr` | Every book and chapter for the path screen, with each chapter's lesson |
| GET | `/books` | The books that have been loaded |
| GET | `/books/{book_id}/chapters?lang=fr` | One book's chapters, with their lessons |
| GET | `/chapters/{chapter_id}/verses?lang=fr` | A chapter's verses |
| GET | `/chapters/{chapter_id}/audio?lang=fr` | A chapter's recording: `{"audio_url": ...}` or `null` |
| GET | `/lessons/{lesson_id}` | A lesson and all its questions |
| POST | `/translate` | Translate a phrase: `{"text": "...", "source_lang": "fr", "target_lang": "en"}` |
| POST | `/auth/google` | Swap a Google sign-in token for our own login token |
| GET | `/auth/me` | The signed-in user |
| DELETE | `/auth/me` | Delete the signed-in user's account and progress |
| GET / PUT | `/progress` | Read or save the signed-in user's progress |
| POST | `/exercises/{id}/submit` | Check an answer on the server (not used by the app yet) |

A quick test that everything's connected: `/journey?lang=fr` should list books with chapters in
them, and `/chapters/1/verses?lang=fr` should return verses.

## When something goes wrong

| What you see | What's going on |
|---|---|
| `No module named 'pydantic_settings'`, `uvicorn` or `sqlalchemy` | The venv isn't on. Run `venv\Scripts\Activate.ps1`, or use `venv\Scripts\python.exe` instead of `python`. |
| `No module named app` | You're not in the `backend` folder, or you ran a file directly. Use `python -m app.something`. |
| An error that `database_url` is missing | Python didn't find `.env`. Check you're in `backend` and the file is named `.env`. |
| `password authentication failed` | Wrong password, square brackets left in, or special characters in the password. |
| `could not translate host name`, or a timeout | Use the pooler string (port 6543), not the direct one. |
| `/journey` shows every book as "coming soon" | Nothing is loaded in this database yet. Run `import_gospels`. |
| A chapter has no lesson | Run `build_vocab` and then `generate_lessons --replace` for that book. |
| `Translation failed: ...` (502) | Google's own message is included. Usually the key file path, the API not turned on, billing, or the role. |
| `Daily translation limit reached` (429) | The daily cap was reached. It resets tomorrow, or when the server restarts. |
| Cloudflare refused the token (401 or 403) | Check `CLOUDFLARE_API_TOKEN`; it needs Workers AI access. |
| Bible Brain refused the key (401) | Check `BIBLE_BRAIN_API_KEY`. |
| "Bible Brain gave no recording for any of the chapters" | That recording isn't on your key's download list. Run `--list`. |
| A script prints `FAILED` for some chapters | Run the same command again; it retries only those. |

## Putting it online (Render)

- Root directory: `backend`
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Environment variables: the ones in `env.example` you use, with `ALLOWED_ORIGINS` set to your web
  app's address.
- The Google key file can't go in git. Upload it with Render's "Secret Files" feature and point
  `GOOGLE_APPLICATION_CREDENTIALS` at it.

The data is already in Supabase, so deploying doesn't mean re-running the scripts. Two things to
know about free plans: Supabase pauses a project that hasn't been used for a while (unpause it
from the dashboard), and Render puts the server to sleep when it's idle, so the first request
after a break is slow.

## Known gaps

- The app checks answers itself, so lessons are sent with their answers. The fix is to grade with
  `POST /exercises/{id}/submit` and leave the answers out of `/lessons/{id}`.
- Spaced repetition for the key words isn't built yet.
- No migrations yet (see "Changing a table").
