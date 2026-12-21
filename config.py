"""Local configuration. Never log the environment or client/session objects."""
from pathlib import Path
import os
from uuid import UUID

from dotenv import load_dotenv
from telethon import TelegramClient

ROOT = Path(__file__).resolve().parent


class ConfigurationError(Exception):
    pass


def default_download_directory():
    if os.name != "nt":
        return Path.home() / "Downloads"

    from ctypes import POINTER, byref, cast, c_long, c_ubyte, c_void_p, c_wchar_p, windll
    from ctypes.wintypes import DWORD, HANDLE

    # FOLDERID_Downloads is a Windows GUID with little-endian prefix fields.
    guid = (c_ubyte * 16).from_buffer_copy(UUID("374DE290-123F-4565-9164-39C4925E467B").bytes_le)
    get_folder = windll.shell32.SHGetKnownFolderPath
    get_folder.argtypes = (c_void_p, DWORD, HANDLE, POINTER(c_wchar_p))
    get_folder.restype = c_long
    free = windll.ole32.CoTaskMemFree
    free.argtypes = (c_void_p,)
    free.restype = None

    path = c_wchar_p()
    try:
        # KF_FLAG_DONT_VERIFY also returns configured folders that do not exist yet.
        if get_folder(byref(guid), 0x4000, None, byref(path)) != 0 or not path.value:
            raise ConfigurationError("Cannot locate the Windows Downloads folder. Use --download-dir to choose a destination.")
        return Path(path.value)
    finally:
        free(cast(path, c_void_p))


def make_client():
    load_dotenv(ROOT / ".env", override=True)
    try:
        api_id = int(os.environ.get("TELEGRAM_API_ID", ""))
        api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
        if api_id <= 0 or len(api_hash) != 32 or any(c not in "0123456789abcdefABCDEF" for c in api_hash):
            raise ValueError
    except ValueError:
        raise ConfigurationError("Configure API ID and API Hash with setup_credentials.ps1 first.") from None
    session_dir = ROOT / ".sessions"
    session_dir.mkdir(exist_ok=True)
    return TelegramClient(str(session_dir / "telegram"), api_id, api_hash,
                          flood_sleep_threshold=0, request_retries=3,
                          connection_retries=3)
