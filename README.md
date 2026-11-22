# BibleLingo

Learn Spanish or French by reading the New Testament. Each chapter starts with a short lesson
(the chapter's key words, with pictures, and one grammar rule), and then you read the chapter
itself, with a recording to listen to and a translation for any phrase you tap.

**[Try the live demo](https://YOUR-DEMO-LINK)**. It runs in any browser and needs no account.
It's best on a phone.

<!-- TODO: record a 10–15 second GIF (path screen → a lesson → the reader with audio playing)
     and save it as docs/demo.gif. ScreenToGif (Windows) or the Expo web build in Chrome works well. -->
![BibleLingo demo](docs/demo.gif)

> The server is on a free plan and falls asleep when nobody is using it. If you're the first
> visitor in a while, you'll see "Waking up the server…" for up to a minute.

## What you can do in it

The path runs through all 27 books of the New Testament. Every book is a unit and every chapter
is a stop on the path with two steps:

1. **Words and grammar.** First you meet the chapter's key words. Some questions show four
   pictures and ask which one means "light"; others show a word and ask what it means. Then the
   lesson teaches one grammar rule using verses from the chapter.
2. **Read and listen.** The whole chapter in the language you're learning. Tap one word and then
   another to select a phrase and see it translated. Spanish and French chapters play a real
   recording; anything without one is read aloud by the phone instead.

The lesson is optional. Reading a chapter is what opens the next one.

There are also streaks, a listening-speed button, and Google sign-in so your progress follows
you between your phone and the website. English is available too, taught in Spanish or French.

## How it works

```mermaid
flowchart LR
    App["Expo / React Native app<br/>(Android, iOS, web)"] -- JSON --> API["FastAPI backend<br/>(Render)"]
    API --> DB[("PostgreSQL<br/>on Supabase")]
    API -- tapped phrases --> GT["Google Cloud<br/>Translation"]
    App -- MP3s and pictures --> ST[("Supabase Storage")]
    Scripts["Import scripts<br/>(run by hand)"] --> DB
    Scripts --> ST
```

| Part | Built with |
|---|---|
| App | Expo SDK 57, React Native, `expo-audio`, `expo-speech`, AsyncStorage |
| API | Python, FastAPI, SQLAlchemy, Pydantic |
| Data | PostgreSQL and Storage on Supabase |
| Outside services | Google Cloud Translation, Cloudflare Workers AI (pictures), Bible Brain (French audio) |
| Hosting | Render for the API, <!-- TODO: Vercel / Netlify --> for the web app |

Nothing in the lessons is written by hand. A handful of scripts in `backend/app/` build them from
the Bible text, and each one is safe to run again:

1. `import_gospels.py` downloads the New Testament in three public-domain translations (World
   English Bible, Reina-Valera 1909, Louis Segond 1910) and saves every verse.
2. `build_vocab.py` picks each chapter's key words and translates them once. With `--images` it
   also draws a picture for each word with Cloudflare Workers AI and stores it in Supabase.
3. `generate_lessons.py` turns the verses, words and pictures into lessons.
4. `fetch_bible_brain_audio.py` copies the French recordings into Supabase Storage, and
   `import_audio.py` links every chapter to its recording.

`backend/README.md` explains each step, with every option and what to do when something fails.

## Choices I made, and why

- **Only public-domain translations.** That way the whole text can be stored, shown and reused
  without asking anyone.
- **Lessons are generated, not written.** It's the only realistic way to cover 260 chapters in
  three languages. The generator is made of plain functions, so it can be tested without a database.
- **Everyday words first.** The key words are the ones that are also common outside the Bible, so
  people learn *casa* before rare words they'll never use again.
- **One picture per meaning.** "lumière" and "luz" share the same drawing of light, which halves
  the number of pictures to make and store.
- **Audio and pictures come straight from Supabase Storage.** The API only hands out links, so big
  files never pass through the small free server.
- **Limits on anything that costs money.** Translations are cached, each visitor gets 30 every
  10 minutes, and there's a daily cap for everyone together, so a public demo can't run up a
  Google bill. The app also keeps retrying while the free server wakes up instead of failing.

## What I'd do next

- **Check answers on the server.** Right now the app grades exercises itself, so a lesson's
  answers are sent along with it. `POST /exercises/{id}/submit` is there for moving this.
- **Highlight each verse while the recording plays.** The `verses` table already has
  `audio_start` and `audio_end` columns for the timings.
- **Spaced repetition** for the key words, so words you missed come back later.
- **Alembic migrations** instead of `create_all`, which can't add a column to a table that exists.

## Run it on your computer

You'll need Python 3.11 or newer, Node 20 or newer, a free Supabase project, and a Google Cloud
key if you want the translate button to work.

Backend, in PowerShell:

```powershell
cd backend
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy env.example .env
python -m app.import_gospels
python -m uvicorn app.main:app --reload --host 0.0.0.0
```

Fill in `.env` before the import (the file explains each line). After activating, your prompt
starts with `(venv)`, and you need to activate again in every new terminal. On macOS or Linux,
use `source venv/bin/activate` and `cp` instead.

The app, in a second terminal:

```powershell
cd bible-lang-app
npm install
npx expo start
```

Press `w` to open it in the browser, or scan the QR code with Expo Go.

## Putting it online

**The API on Render.** Set the root directory to `backend`, the build command to
`pip install -r requirements.txt`, and the start command to
`uvicorn app.main:app --host 0.0.0.0 --port $PORT`. Add the variables from `env.example`, with
`ALLOWED_ORIGINS` set to your web app's address.

**The web app** on Vercel, Netlify or any static host. In `bible-lang-app`, make a `.env` from
`.env.example` with your API's address (and `EXPO_PUBLIC_DEMO_MODE=true` for a demo), run
`npx expo export --platform web`, and publish the `dist/` folder.

**Keeping it awake.** Free Render servers sleep when idle. A scheduled job that calls `/health`
every 10 minutes keeps both the server and the Supabase database awake. There isn't one in this
repository yet; a GitHub Actions workflow with a `schedule` trigger is the easiest way to add it.

## Credits

- Bible text: World English Bible, Reina-Valera 1909 and Louis Segond 1910 (all public domain),
  from [bible.helloao.org](https://bible.helloao.org).
- Spanish audio: Reina-Valera 1909 recordings from <!-- TODO: name the source and its license -->.
- French audio: Louis Segond 1910 recordings, used by permission of
  [Trésor sonore](https://www.tresorsonore.com), through
  [Bible Brain](https://www.faithcomesbyhearing.com/bible-brain).

Built by <!-- TODO: your name --> · [GitHub](https://github.com/sjean149) · <!-- TODO: LinkedIn / portfolio -->
