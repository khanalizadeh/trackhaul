"""Minimal interactive album downloader for authorized audio from @deezermusicbot."""
import argparse
import asyncio
from collections import Counter
from pathlib import Path
import re
from shutil import get_terminal_size
import sys
import time
import unicodedata

from colorama import just_fix_windows_console
from telethon.tl.types import InlineButtonTypeCallback
from telethon.errors import BotResponseTimeoutError, RPCError

from album_files import album_directory, clear_track_index, publish_track, safe_name, saved_tracks, store_tracks, track_name
from config import ConfigurationError, ROOT, default_download_directory
from telegram_io import BOT, connect, download_audio, limited, run


class IncompleteAlbum(ConfigurationError):
    pass


def print_failure(message):
    if sys.stdout.isatty():
        message = f"\x1b[31m{message}\x1b[0m"
    print(message, flush=True)


class AlbumProgress:
    def __init__(self, total):
        self.total = total
        self.completed = 0
        self.width = 0
        self.last_update = float("-inf")
        self.interactive = sys.stdout.isatty()

    def draw(self, fraction=0):
        if not self.interactive:
            return
        ratio = (self.completed + fraction) / self.total
        percent = min(int(ratio * 100), 99) if self.completed < self.total else 100
        label = f"{percent:3d}%  {self.completed}/{self.total} tracks"
        columns = get_terminal_size().columns
        bar_width = min(24, columns - len(label) - 5)
        bar = ""
        if bar_width >= 4:
            filled = min(bar_width, int(ratio * bar_width))
            bar = "♪ " + "▰" * filled + "▱" * (bar_width - filled) + "  "
        line_width = max(1, columns - 1)
        visible = label[:max(1, line_width - len(bar))]
        padding = " " * max(0, min(self.width, line_width) - len(bar) - len(visible))
        color_bar = f"\x1b[95m{bar}\x1b[0m" if bar else ""
        print("\r" + color_bar + visible + padding, end="", flush=True)
        self.width = len(bar) + len(visible)

    def transfer(self, current, total):
        if not total or not self.interactive:
            return
        now = time.monotonic()
        if now - self.last_update >= 0.1 or current == total:
            self.draw(min(1, current / total))
            self.last_update = now

    def clear(self):
        if self.width:
            print("\r" + " " * self.width + "\r", end="", flush=True)
            self.width = 0

    def failure(self, message):
        self.clear()
        print_failure(message)
        self.draw()

    def finish(self, folder):
        if self.interactive:
            self.draw()
            print(flush=True)
            self.width = 0
        else:
            print(f"Complete: {self.total}/{self.total} audio files saved to {folder}", flush=True)


def numbered_track_buttons(message):
    entries = []
    for row in message.buttons or []:
        for button in row:
            if isinstance(button.button.type, InlineButtonTypeCallback):
                match = re.match(r"^\s*(\d+)[.)]\s+(.+)", button.text)
                if match:
                    entries.append((match.group(2).strip(), button))
    return entries


def key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text or "").casefold() if c.isalnum())


def album_title_key(text):
    # Symbolic titles such as ( ), (), and ... are valid, not empty names.
    normalized = unicodedata.normalize("NFKC", text or "").casefold()
    return key(normalized) or "".join(normalized.split())


def album_base_title(text):
    text = text or ""
    match = re.search(r"\s*[\[(][^()[\]]+[\])]\s*$", text)
    base = text[:match.start()].strip() if match else text
    return base or text  # Never strip the entire title as if it were an edition.


def tracklist(message):
    tracks = []
    download_button = None
    for row in message.buttons or []:
        for button in row:
            if not isinstance(button.button.type, InlineButtonTypeCallback):
                continue
            match = re.match(r"^\s*(\d+)[.)]\s+(.+)", button.text)
            if match:
                tracks.append(match.group(2).strip())
            if key(button.text) in {"getalltracks", "downloadall", "downloadalltracks"}:
                download_button = button
    return tracks, download_button


def download_directory(override):
    folder = Path(override).expanduser() if override else default_download_directory()
    if not folder.is_absolute():
        folder = ROOT / folder
    folder = folder.resolve()
    if folder == ROOT or folder in ROOT.parents:
        raise ConfigurationError("Choose a dedicated download directory, not the project directory or its parent.")
    if folder.is_relative_to(ROOT):
        relative = folder.relative_to(ROOT).as_posix()
        if any(c in relative for c in "\r\n"):
            raise ConfigurationError("Download directory cannot contain line breaks.")
        # Ignore a custom in-project directory before saving anything inside it.
        escaped = "".join("\\" + c if c in "\\*?[]#! " else c for c in relative)
        rule = f"/{escaped}/"
        ignore = ROOT / ".gitignore"
        existing = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
        if rule not in existing.splitlines():
            with ignore.open("a", encoding="utf-8") as handle:
                handle.write(f"\n{rule}\n")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


async def save_audio(client, bot, message, folder, timeout, album_files=None, progress=None):
    if album_files is None:
        album_files = set()
    document_id = str(message.document.id)
    size = message.document.size
    entries = saved_tracks(folder)
    if document_id in entries:
        existing = folder / entries[document_id]
        if not existing.is_symlink() and existing.is_file() and existing.stat().st_size == size:
            return True

    partial = folder / f".trackhaul-{document_id}.part"
    if partial.is_symlink():
        raise ConfigurationError("A partial download points to another location.")
    album_files.add(partial)
    report_failure = progress.failure if progress else print_failure
    progress_callback = progress.transfer if progress else None
    for attempt in range(1, 4):
        try:
            # Refresh the file reference before every attempt. Each retry starts
            # its .part file from zero; only verified complete files are renamed.
            fresh = await limited(lambda: client.get_messages(bot, ids=message.id), announce=False)
            if not fresh or not fresh.document or fresh.document.id != message.document.id:
                raise ValueError("Audio message changed or was removed")

            async def transfer():
                with partial.open("wb") as handle:
                    await download_audio(client, fresh, file=handle, progress_callback=progress_callback)

            await limited(lambda: asyncio.wait_for(transfer(), timeout=timeout), announce=False)
            if partial.stat().st_size != size:
                raise OSError("Incomplete transfer")
            name = track_name(message, partial)
            claimed_names = {saved.casefold() for key, saved in entries.items() if key != document_id}
            destination, created = publish_track(folder, partial, name, claimed_names)
            if created:
                album_files.add(destination)
            entries[document_id] = destination.name
            store_tracks(folder, entries)
            return True
        except Exception as exc:
            name = message.file.name or "Audio track"
            name = "".join(character for character in name if character.isprintable()) or "Audio track"
            report_failure(f"{name}: transfer failed ({type(exc).__name__}), attempt {attempt}/3.")
            if attempt < 3:
                await asyncio.sleep(2 ** attempt)
    return False


def album_query(query):
    query = query.strip().strip('"').strip()
    if not query:
        raise ConfigurationError("Enter an album search query.")
    # Live tests: a leading A is lost without a guard; quotes yield unrelated
    # results. A separate + token preserves the initial A in the bot's parser.
    if query.casefold().startswith("a"):
        query = "+ " + query
    return f".a {query}"


async def search_albums(client, bot, query, offset=""):
    request = album_query(query)
    options = {"entity": bot}
    if offset:
        options["offset"] = offset
    try:
        return await limited(lambda: client.inline_query(bot, request, **options))
    except BotResponseTimeoutError:
        if not request.startswith(".a + "):
            raise
        # Both guard formats worked in live tests, but some bot queries timed
        # out intermittently. Try the other verified format once.
        alternate = request.replace(".a + ", ".a +", 1)
        print("Bot search timed out; retrying the alternate leading-A format.", flush=True)
        await asyncio.sleep(3)
        return await limited(lambda: client.inline_query(bot, alternate, **options))


def matching_albums(results, query, artist):
    """Use actual result metadata, never fuzzy artist or substring matching."""
    title = album_title_key(query.strip().strip('"').strip())
    matches = [result for result in results if key(result.description) == key(artist)]
    exact = [result for result in matches if album_title_key(result.title) == title]
    if exact:
        return exact
    # Keep editions available if no exact title is offered for this artist.
    return [result for result in matches
            if album_title_key(album_base_title(result.title)) == title]


async def album_results(client, bot, query, artist):
    if not key(artist):
        raise ConfigurationError("Enter a nonempty artist name.")
    results = await search_albums(client, bot, query)
    candidates = list(results)
    matches = matching_albums(candidates, query, artist)
    offsets = set()
    # The bot returns five results per page. Follow available pages if the
    # requested artist is absent, with a bounded search and spaced requests.
    for _ in range(9):
        offset = getattr(results, "next_offset", None)
        if matches or not offset or offset in offsets:
            break
        offsets.add(offset)
        await asyncio.sleep(2)
        results = await search_albums(client, bot, query, offset=offset)
        candidates.extend(results)
        matches = matching_albums(candidates, query, artist)
    print(f"Artist filter: {artist}; {len(matches)} matching album result(s).", flush=True)
    if not matches:
        raise ConfigurationError("No album matched both the title and exact artist name. Check spelling or refine the album title; no album was selected.")
    return matches


async def choose_album(client, bot, query, selection, wait, artist):
    results = await album_results(client, bot, query, artist)
    for index, result in enumerate(results, 1):
        print(f"{index}. {result.title or '(untitled)'} — {result.description or ''}", flush=True)
    if len(results) == 1 and selection is None:
        selection = 1
    if selection is None:
        while True:
            answer = input(f"Select album [1-{len(results)}], or q to cancel: ").strip()
            if answer.lower() == "q":
                raise ConfigurationError("Cancelled.")
            if answer.isdigit() and 1 <= int(answer) <= len(results):
                selection = int(answer)
                break
            print("Enter a listed album number.")
    if not 1 <= selection <= len(results):
        raise ConfigurationError("Album selection is out of range.")
    chosen = results[selection - 1]
    print(f"Selected: {chosen.title} — {chosen.description}", flush=True)
    return await select_release(client, bot, chosen, wait)


async def select_release(client, bot, chosen, wait):
    sent = await limited(lambda: chosen.click(entity=bot))
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        messages = await limited(lambda: client.get_messages(bot, min_id=sent.id - 1, limit=100))
        for message in reversed(messages):
            tracks, button = tracklist(message)
            if tracks and button:
                header_text = (message.raw_text or "").split("\n", 1)[0]
                if not key(chosen.title):
                    name, separator, title = header_text.partition(" – ")
                    if not separator or key(name) != key(chosen.description) or album_title_key(title) != album_title_key(chosen.title):
                        continue
                elif not key(header_text).startswith(key(f"{chosen.description} {chosen.title}")):
                    continue
                return message
        await asyncio.sleep(3)
    raise ConfigurationError("Timed out waiting for a tracklist with a download-all callback.")


def release_id(result):
    # The bot uses the Deezer album URL as the inline result ID across searches.
    match = re.fullmatch(r"https://www\.deezer\.com/album/(\d+)", result.result.id)
    return match[1] if match else None


async def artist_releases(client, bot, artist):
    releases = {}
    seen_offsets = set()
    offset = ""
    artist_key = key(artist)
    while True:
        results = await search_albums(client, bot, artist, offset)
        for result in results:
            if key(result.description) != artist_key or not result.title:
                continue
            album_id = release_id(result)
            if album_id:
                releases.setdefault(album_id, (offset, result))
        next_offset = results.next_offset
        if not next_offset or next_offset == "done":
            break
        if next_offset in seen_offsets:
            raise ConfigurationError("The bot repeated a release page before finishing the artist search.")
        seen_offsets.add(next_offset)
        offset = next_offset
        await asyncio.sleep(2)
    if not releases:
        raise ConfigurationError(f"The bot returned no releases for {artist}. Check the exact artist name.")
    return releases


async def download_artist(client, bot, artist, folder, idle_timeout, transfer_timeout):
    releases = await artist_releases(client, bot, artist)
    folder_names = Counter(safe_name(f"{result.description} - {result.title}", "Album").casefold()
                           for _, result in releases.values())
    print(f"Found {len(releases)} release(s) for {artist}.", flush=True)
    failed = 0
    for index, (album_id, (offset, release)) in enumerate(releases.items(), 1):
        try:
            # Inline results expire while earlier releases are downloading.
            page = await search_albums(client, bot, artist, offset)
            match = next((result for result in page if release_id(result) == album_id), None)
            if match is None or key(match.description) != key(artist):
                raise ConfigurationError("The release is no longer on the bot's results page.")
            album = await select_release(client, bot, match, idle_timeout)
            name = safe_name(f"{release.description} - {release.title}", "Album").casefold()
            suffix = f" (release {album_id})" if folder_names[name] > 1 else ""
            await download_selected_album(client, bot, album, folder, idle_timeout, transfer_timeout,
                                          release_label=f"{index}/{len(releases)}", folder_suffix=suffix)
        except (ConfigurationError, RPCError, OSError) as exc:
            detail = str(exc) if isinstance(exc, ConfigurationError) else type(exc).__name__
            print_failure(f"{release.title}: {detail}")
            failed += 1
        if index < len(releases):
            await asyncio.sleep(2)
    if failed:
        raise ConfigurationError(f"{failed}/{len(releases)} releases failed.")


async def receive_album(client, bot, album, folder, idle_timeout, transfer_timeout):
    album_files = set()
    tracks, _ = tracklist(album)
    progress = AlbumProgress(len(tracks))
    progress.draw()
    try:
        try:
            await receive_album_files(client, bot, album, folder, idle_timeout,
                                      transfer_timeout, album_files, progress)
        except Exception as exc:
            cleanup_errors = remove_incomplete_files(folder, album_files)
            if cleanup_errors:
                reason = str(exc) if isinstance(exc, ConfigurationError) else type(exc).__name__
                raise IncompleteAlbum(reason + ". Cleanup errors: " + "; ".join(cleanup_errors)) from None
            raise
        # A completed album needs no resume state. An index removal error must
        # leave the downloaded tracks in place.
        clear_track_index(folder)
        progress.finish(folder)
    finally:
        progress.clear()


def is_audio_message(message):
    document = getattr(message, "document", None)
    if not document or getattr(message, "voice", None):
        return False
    name = getattr(getattr(message, "file", None), "name", "") or ""
    return bool(getattr(message, "audio", None)
                or (getattr(document, "mime_type", "") or "").startswith("audio/")
                or Path(name).suffix.lower() in {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav"})


async def receive_album_files(client, bot, album, folder, idle_timeout, transfer_timeout, album_files, progress):
    tracks, all_button = tracklist(album)
    entries = numbered_track_buttons(album)
    expected = len(tracks)
    completed = set()
    seen_documents = set()
    failed_documents = set()
    numbers = {}
    retried = False
    cursor = album.id
    last_delivery = time.monotonic()
    boundary = None

    def missing_buttons():
        # Numbers help choose a retry, but never decide whether to save a file.
        if not completed:
            return None
        delivered = [numbers.get(document_id) for document_id in completed]
        if any(number is None for number in delivered) or len(set(delivered)) != len(delivered):
            return None
        return [button for _, button in entries
                if int(re.match(r"^\s*(\d+)", button.text).group(1)) not in delivered]

    while len(completed) < expected:
        messages = await limited(lambda: client.get_messages(bot, min_id=cursor, reverse=True, limit=100), announce=False)
        for message in messages:
            cursor = max(cursor, message.id)
            if getattr(message, "buttons", None) and all(tracklist(message)):
                boundary = message.id
                break  # Historical resume must never collect the next album.
            if message.out or message.sender_id != bot.id or not is_audio_message(message):
                continue
            document_id = message.document.id
            if document_id in seen_documents:
                continue
            seen_documents.add(document_id)
            number = re.match(r"^\s*(\d{1,3})[ ._-]+", message.file.name or "")
            value = int(number.group(1)) if number else None
            numbers[document_id] = value if value is not None and 1 <= value <= expected else None
            last_delivery = time.monotonic()
            if await save_audio(client, bot, message, folder, transfer_timeout, album_files, progress):
                completed.add(document_id)
                failed_documents.discard(document_id)
            else:
                failed_documents.add(document_id)
            last_delivery = time.monotonic()
            progress.completed = len(completed)
            progress.draw()
            if len(completed) >= expected:
                break
        if len(completed) >= expected:
            break
        if boundary is not None:
            raise IncompleteAlbum(f"Only {len(completed)}/{expected} audio files before the next album request. "
                                  "Start a fresh search to retry this album.")
        now = time.monotonic()
        if now - last_delivery >= idle_timeout:
            missing = missing_buttons()
            if not retried:
                retried = True
                buttons = missing or [all_button]
                for index, button in enumerate(buttons):
                    try:
                        await limited(lambda: button.click(), announce=False)
                    except Exception as exc:
                        progress.failure(f"Track re-request failed ({type(exc).__name__}).")
                    if index + 1 < len(buttons):
                        await asyncio.sleep(1)
                if failed_documents:
                    seen_documents.difference_update(failed_documents)
                    failed_documents.clear()
                    cursor = album.id
                last_delivery = time.monotonic()
                continue
            detail = ", ".join(button.text for button in missing) if missing else "track numbers unavailable"
            raise IncompleteAlbum(f"{expected - len(completed)} audio file(s) still missing after one re-request: {detail}")
        await asyncio.sleep(5)


def remove_incomplete_files(folder, paths):
    """Delete only explicitly tracked files directly inside this download folder."""
    root = folder.resolve()
    errors = []
    for path in sorted(paths):
        # Check both lexical and resolved parents; never follow an outside link,
        # recurse, or delete using an artist-name wildcard.
        if path.parent.resolve() != root or path.resolve().parent != root:
            errors.append(f"Refused path outside download directory: {path.name}")
            continue
        try:
            if path.exists():
                path.unlink()
        except OSError as exc:
            errors.append(f"{path.name} ({type(exc).__name__})")
    return errors


async def download_selected_album(client, bot, album, folder, idle_timeout,
                                  transfer_timeout, already_requested=False, *, release_label=None, folder_suffix=""):
    tracks, button = tracklist(album)
    header = (album.raw_text or "").split("\n", 1)[0]
    folder = album_directory(folder, header, folder_suffix, resume=already_requested)
    label = f"Release {release_label}" if release_label else "Album"
    recovery = f"trackhaul --resume {album.id}"
    if folder_suffix:
        quoted_folder = str(folder).replace("'", "''")
        recovery += f" --download-dir '{quoted_folder}'"
    print(f"{label}: {header} ({len(tracks)} tracks)\nSaving to: {folder}\nResume: {recovery}", flush=True)
    if not already_requested:
        await limited(lambda: button.click(), announce=False)
    await receive_album(client, bot, album, folder, idle_timeout, transfer_timeout)


def cli():
    just_fix_windows_console()
    return run(main, report_error=print_failure)


async def main():
    parser = argparse.ArgumentParser(prog="trackhaul", description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--album", nargs="+", metavar="TITLE", help="Download one album title; omit to download the artist catalog returned by the bot")
    mode.add_argument("--resume", type=int, metavar="TRACKLIST_MESSAGE_ID", help="Recover already requested audio")
    parser.add_argument("--artist", nargs="+", metavar="NAME", help="Exact artist name (required for downloads)")
    parser.add_argument("--select", type=int, help="Use a result number instead of prompting")
    parser.add_argument("--download-dir", help="Save to this directory instead of the system Downloads folder")
    parser.add_argument("--idle-timeout", type=int, default=30, help="Seconds without matching audio before re-requesting missing tracks once; same wait after retry (default: 30)")
    parser.add_argument("--transfer-timeout", type=int, default=300, help="Maximum seconds per transfer attempt (default: 300)")
    args = parser.parse_args()
    resuming = args.resume is not None
    if resuming and (args.artist is not None or args.select is not None):
        parser.error("--artist and --select apply to new album searches")
    if not resuming:
        title = " ".join(args.album).strip() if args.album is not None else None
        artist = " ".join(args.artist or []).strip()
        if not key(artist):
            parser.error("Provide --artist NAME, or use --resume MESSAGE_ID")
        if title == "":
            parser.error("--album requires a nonempty title")
        if title is None and args.select is not None:
            parser.error("--select requires --album")
    if args.idle_timeout <= 0 or args.transfer_timeout <= 0:
        parser.error("Timeouts must be positive")

    client = await connect()
    try:
        folder = download_directory(args.download_dir)
        bot = await limited(lambda: client.get_entity(BOT))
        if resuming:
            album = await limited(lambda: client.get_messages(bot, ids=args.resume))
            if not album or not all(tracklist(album)):
                raise ConfigurationError("That bot message is not a supported album tracklist.")
        elif title is None:
            await download_artist(client, bot, artist, folder, args.idle_timeout, args.transfer_timeout)
            return
        else:
            album = await choose_album(client, bot, title, args.select, args.idle_timeout, artist)
        await download_selected_album(client, bot, album, folder, args.idle_timeout,
                                      args.transfer_timeout, already_requested=resuming)
    finally:
        await client.disconnect()


if __name__ == "__main__":
    raise SystemExit(cli())
