"""Run interactively in your own PowerShell window; credentials stay private."""
import argparse
import asyncio
import getpass
import logging
import warnings

from telethon import errors

from config import ConfigurationError, make_client


def private_input(prompt):
    # Refuse getpass's visible-input fallback if no real terminal is available.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt).strip()


async def authenticate(check=False):
    client = make_client()
    try:
        await client.connect()
        if await client.is_user_authorized():
            print("Session is authenticated and ready. No account details displayed.")
            return
        if check:
            raise ConfigurationError("No authenticated session. Run auth.py manually in PowerShell.")
        phone = private_input("Phone number, with country code (hidden): ")
        await client.send_code_request(phone)
        for attempt in range(3):
            code = private_input("Telegram verification code (hidden): ")
            try:
                await client.sign_in(phone=phone, code=code)
                break
            except errors.SessionPasswordNeededError:
                await client.sign_in(password=private_input("Telegram 2FA password (hidden): "))
                break
            except errors.PhoneCodeInvalidError:
                print("Invalid code. Try again.")
        else:
            raise ConfigurationError("Too many invalid codes. Run auth.py again later.")
        print("Authentication complete. Local session saved; no secrets displayed.")
    finally:
        await client.disconnect()


def main():
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check saved session without requesting credentials")
    args = parser.parse_args()
    try:
        asyncio.run(authenticate(args.check))
    except (KeyboardInterrupt, EOFError):
        print("Authentication cancelled.")
        return 1
    except errors.FloodWaitError as exc:
        print(f"Telegram requested a wait of {exc.seconds} seconds. Retry later.")
        return 1
    except Exception as exc:
        # Exception messages and tracebacks may contain request parameters.
        if isinstance(exc, ConfigurationError):
            print(str(exc))
        else:
            print(f"Authentication failed ({type(exc).__name__}). No sensitive details logged.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
