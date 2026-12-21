"""Small shared helpers; never render client, session, or exception contents."""
import asyncio
import logging
import sys

from telethon import errors

from config import ConfigurationError, make_client

BOT = "deezermusicbot"
DOWNLOAD_CHUNK_KIB = 512


async def download_audio(client, message, file, progress_callback=None):
    # download_media does not expose chunk sizing. The public download_file
    # method accepts a Document and still handles file DCs and CDN redirects.
    return await client.download_file(message.document, file=file,
                                      part_size_kb=DOWNLOAD_CHUNK_KIB,
                                      file_size=message.document.size,
                                      progress_callback=progress_callback)


async def limited(operation, *, announce=True):
    while True:
        try:
            return await operation()
        except (errors.FloodWaitError, errors.FloodPremiumWaitError) as exc:
            if announce:
                kind = "Premium download limit" if isinstance(exc, errors.FloodPremiumWaitError) else "rate limit"
                print(f"Telegram {kind}: waiting {exc.seconds + 1}s.", flush=True)
            await asyncio.sleep(exc.seconds + 1)


async def connect():
    client = make_client()
    try:
        await client.connect()
        if not await client.is_user_authorized():
            raise ConfigurationError("Run auth.py manually to authenticate first.")
        return client
    except BaseException:
        await client.disconnect()
        raise


def run(main, *, report_error=print):
    logging.disable(logging.CRITICAL)
    # Windows redirected stdout may otherwise reject non-Western album titles.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Completed downloads remain on disk.")
        return 130
    except ConfigurationError as exc:
        report_error(str(exc))
        return 1
    except Exception as exc:
        report_error(f"Operation failed ({type(exc).__name__}). Sensitive error details suppressed.")
        return 1
    return 0
