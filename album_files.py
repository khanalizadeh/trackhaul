from filecmp import cmp
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from mutagen.id3 import ID3
from mutagen import MutagenError

from config import ConfigurationError


def safe_name(text, fallback):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text).strip(" .")
    # Keep path components short even when a tag contains non-BMP characters.
    name = name.encode("utf-16-le")[:200].decode("utf-16-le", errors="ignore").rstrip(" .")
    name = name or fallback
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", name.split(".")[0].rstrip().upper()):
        name = "_" + name
    return name


def album_directory(root, header, suffix="", *, resume=False):
    artist, separator, title = header.partition(" – ")
    if not separator:
        artist, separator, title = header.partition(" - ")
    if not separator or not artist.strip() or not title.strip():
        raise ConfigurationError("The bot tracklist does not identify an artist and album.")
    name = safe_name(f"{artist.strip()} - {title.strip()}", "Album")
    if resume and re.fullmatch(re.escape(name) + r"(?: \(release \d+\))?", root.name, re.IGNORECASE):
        return root
    folder = root / (name + suffix)
    if folder.resolve() != folder:
        raise ConfigurationError("The album folder points to another location.")
    folder.mkdir(exist_ok=True)
    return folder


def track_name(message, partial):
    source = Path(message.file.name or "")
    extension = source.suffix or message.file.ext or ".bin"
    if not re.fullmatch(r"\.[a-zA-Z0-9]{1,8}", extension):
        extension = ".bin"
    tags = None
    if extension.lower() == ".mp3" or getattr(message.document, "mime_type", None) == "audio/mpeg":
        extension = ".mp3"
        try:
            tags = ID3(partial)
        except MutagenError:
            pass
    if tags is not None:
        title = str(tags.get("TIT2", "")).strip()
        if title:
            track = re.match(r"[1-9]\d{0,2}(?=/|$)", str(tags.get("TRCK", "")).strip().lstrip("0"))
            disc = re.match(r"[1-9]\d?(?=/|$)", str(tags.get("TPOS", "")).strip().lstrip("0"))
            if track:
                number = f"{int(track[0]):02d}"
                if disc and int(disc[0]) > 1:
                    number = f"{int(disc[0]):02d}-{number}"
                title = f"{number} - {title}"
            return safe_name(title, "Track") + ".mp3"
    return safe_name(source.stem or getattr(message.file, "title", None) or "", "Track") + extension.lower()


def saved_tracks(folder):
    index = folder / ".trackhaul.json"
    if index.is_symlink():
        raise ConfigurationError("The Trackhaul index points to another location.")
    try:
        entries = json.loads(index.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ConfigurationError("Cannot read the Trackhaul album index.") from None
    if not isinstance(entries, dict):
        raise ConfigurationError("Invalid Trackhaul album index.")
    return {key: name for key, name in entries.items()
            if isinstance(name, str) and name and name not in {".", ".."} and Path(name).name == name and not Path(name).anchor}


def store_tracks(folder, entries):
    temp = None
    try:
        with NamedTemporaryFile(dir=folder, suffix=".part", mode="w", encoding="utf-8", delete=False) as handle:
            temp = Path(handle.name)
            json.dump(entries, handle, ensure_ascii=False)
        temp.replace(folder / ".trackhaul.json")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def clear_track_index(folder):
    try:
        (folder / ".trackhaul.json").unlink(missing_ok=True)
    except OSError:
        raise ConfigurationError("The album is saved, but Trackhaul could not remove its temporary index.") from None


def publish_track(folder, partial, name, claimed_names):
    destination = folder / name
    version = 1
    while os.path.lexists(destination):
        if (destination.name.casefold() not in claimed_names and not destination.is_symlink()
                and destination.is_file() and cmp(partial, destination, shallow=False)):
            partial.unlink()
            return destination, False
        version += 1
        stem, suffix = Path(name).stem, Path(name).suffix
        destination = folder / f"{stem} ({version}){suffix}"
    partial.rename(destination)
    return destination, True
