# Trackhaul

Trackhaul downloads albums through your Telegram user session on Windows and Python 3.13.

## Install and authenticate

Open your own PowerShell terminal in this directory:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
powershell -NoProfile -ExecutionPolicy Bypass -File .\setup_credentials.ps1
.\.venv\Scripts\python.exe auth.py
```

Get your API ID and API Hash from https://my.telegram.org under API development
tools. Enter them only into the local setup script's hidden prompts. Enter your
phone number, Telegram code and optional 2FA password only in auth.py's hidden
prompts. No virtual environment activation is required. The PowerShell policy
override applies only to this script invocation; it does not change your system
execution policy.

The scripts never print credentials or account details. Telethon uses credentials
only to authenticate directly with Telegram. `.env` and `.sessions/telegram.session`
stay on your computer. A session grants account access: never upload, paste, commit,
or send either file. Use a private Windows account and keep this folder outside
shared/cloud-synced folders. Git ignore rules are included before any credentials
are created.

Run `auth.py --check` to check the saved session. Use one client at a time.

## Download an album

```powershell
.\.venv\Scripts\Activate.ps1
trackhaul --artist radiohead --album ok computer
```

You can run `.\.venv\Scripts\trackhaul.exe` directly without activating the
environment. Both flags accept multiword names with or without quotes. Use the
full artist name shown by the bot. Trackhaul matches the title and artist,
selects a unique match automatically, and prompts when several editions match.
Use `--select 1` to choose from the matching editions by number.

Each album gets its own folder in Windows Downloads, including when Downloads
is redirected. For example, `Downloads/Radiohead - OK Computer/01 - Airbag.mp3`.
MP3 filenames use their embedded title and track number when available, with
a disc prefix for later discs. Files without a tagged title keep the supplied
filename when available. The terminal keeps one progress bar and logs transfer
failures in red. Trackhaul removes its temporary resume index when the album
completes. To choose another parent folder for a run, pass `--download-dir`:

```powershell
trackhaul --artist radiohead --album ok computer --download-dir "D:\Audio"
```

Use only albums you are authorized to download. Run one request at a time in
the bot conversation.

## Download an artist's releases

Omit the `--album` flag to download every matching release the bot returns for
the exact artist. Trackhaul follows the bot's results pages, skips duplicate
listings, and downloads one release at a time. Coverage depends on which
releases the bot exposes.

For a short test, the bot returned one release with 13 tracks for Them Crooked
Vultures:

```powershell
.\.venv\Scripts\trackhaul.exe --artist them crooked vultures
```

## Delays and recovery

The app reads bot history after the selected tracklist, so it catches files
delivered while a transfer was running or the client was reconnecting. Artist
and album checks happen during search selection only. Once the album is selected,
every incoming audio document from this bot in its delivery window is downloaded.
Titles, performer tags, qualifiers, guest artists and filename spelling are never
used to reject a file. Generic documents with audio MIME types or audio filename
extensions are accepted too, even without audio tags. There is no fuzzy matcher.

Completion requires the expected number of unique Telegram document IDs to be
saved. Duplicate messages for the same document are skipped. Collection stops as
soon as that count is reached; a historical resume also stops at the next album
tracklist instead of taking files from that later request. Embedded metadata is preserved. This checks delivery completeness, not musical content;
avoid overlapping requests or interleaved manual bot activity.

A resume skips indexed files of the expected byte size. A new run can fetch
tracks again after the index has been cleared. It reuses identical files with
the same name in the album folder. Transfers run sequentially, retry up to three
times with increasing delays, and use `.part` files before an atomic rename. Interrupted partial files
restart from zero. File size checks detect incomplete transfers; they are not
cryptographic integrity checks.

The app prints a recovery ID before requesting tracks. Resume a previous request:

```powershell
trackhaul --resume 73075
```

Replace the example ID with the one from your run. Resume initially retrieves
already delivered files without pressing the button. Use the same download
directory to skip completed files. If the historical window has already ended
at another album's tracklist while files are still missing, start a fresh search.

The default idle timeout is **30 seconds** without new audio. At that point the
app re-requests missing files once. Reliable filename track numbers can identify
individual retry buttons, but never block downloading. If numbers are unavailable
or inconsistent (or no files arrived), the app presses **Get all tracks** once and
deduplicates the repeated documents. If another 30-second gap passes without completing the
album, the app removes files created by the failed run and exits with an error. Each valid delivery resets the inactivity timer; transfers,
callback responses, and Telegram flood waits can add time. Increase the wait with
`--idle-timeout 60` if needed; it applies both before and after the retry.

Each local transfer still retries up to three times, with a separate 300-second
per-attempt timeout adjustable using `--transfer-timeout 600`. Failed local
transfers can be retried again during the single missing-track recovery phase.
An incomplete single-album run exits nonzero after cleanup. Telegram flood waits
are respected in full; history polls are spaced five seconds apart. No parallel
download requests.

`--select 1` chooses a search result without prompting, useful for a known live
test. Search rankings can change; interactive selection is the default unless
`--artist` yields one match.

## Bot compatibility

The bot misreads album searches beginning with A. Trackhaul sends
`.a + Abbey Road` and retries as `.a +Abbey Road` if the first query times out.
The offline tests cover both forms.

## Offline checks

```powershell
.\.venv\Scripts\python.exe -B -m unittest -q test_app
```
