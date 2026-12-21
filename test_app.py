"""Offline failure/recovery checks. No credentials or Telegram connection used."""
import asyncio
from contextlib import redirect_stdout
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from mutagen.id3 import ID3, TIT2, TRCK, TPOS
from telethon.errors import BotResponseTimeoutError, FloodWaitError, FloodPremiumWaitError
from telethon.tl.types import InlineButtonTypeCallback

import app
from telegram_io import limited


def audio(message_id=11, document_id=123, title="First", name="track.mp3", performer=None):
    return NS(id=message_id, out=False, sender_id=42, audio=True, voice=None,
              document=NS(id=document_id, size=4),
              file=NS(name=name, title=title, performer=performer, ext=".mp3"))


def album():
    def button(text):
        return NS(text=text, button=NS(type=InlineButtonTypeCallback(data=b"test")), click=AsyncMock())
    return NS(id=10, buttons=[[button("1. First")], [button("2. Second")],
                             [button("Get all tracks")]])


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_cli_passes_unquoted_multiword_artist_and_title(self):
        client = NS(get_entity=AsyncMock(), disconnect=AsyncMock())
        selected = album()
        argv = ["trackhaul", "--artist", "electric", "light", "orchestra", "--album", "out", "of", "the", "blue"]
        with TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve() / "Downloads"
            with (
                patch("sys.argv", argv),
                patch.object(app, "connect", AsyncMock(return_value=client)),
                patch.object(app, "default_download_directory", return_value=folder),
                patch.object(app, "choose_album", AsyncMock(return_value=selected)) as choose,
                patch.object(app, "download_selected_album", AsyncMock()) as download,
            ):
                await app.main()
            choose.assert_awaited_once_with(client, client.get_entity.return_value,
                                           "out of the blue", None, 30, "electric light orchestra")
            download.assert_awaited_once_with(client, client.get_entity.return_value, selected,
                                             folder, 30, 300, already_requested=False)
            self.assertTrue(folder.is_dir())
            client.disconnect.assert_awaited_once()

    async def test_artist_only_downloads_each_exact_release_once_in_page_order(self):
        def release(album_id, title, artist):
            return NS(title=title, description=artist,
                      result=NS(id=f"https://www.deezer.com/album/{album_id}"))

        class Page(list):
            def __init__(self, results, next_offset):
                super().__init__(results)
                self.next_offset = next_offset

        first = release(101, "First", "An Artist")
        second = release(102, "Second", "An Artist")
        same_title_edition = release(103, "Second", "An Artist")
        other = release(201, "First", "Another Artist")
        pages = {
            "": Page([first, other], "next"),
            "next": Page([first, second, same_title_edition], "done"),
        }

        async def search(client, bot, query, offset):
            self.assertEqual(query, "an artist")
            return pages[offset]

        client = NS(get_entity=AsyncMock(), disconnect=AsyncMock())
        bot = client.get_entity.return_value
        first_album, second_album = album(), album()
        with (
            patch("sys.argv", ["trackhaul", "--artist", "an", "artist"]),
            patch.object(app, "connect", AsyncMock(return_value=client)),
            patch.object(app, "download_directory", return_value=Path("unused")),
            patch.object(app, "search_albums", AsyncMock(side_effect=search)) as fetch,
            patch.object(app.asyncio, "sleep", AsyncMock()),
            patch.object(app, "select_release", AsyncMock(side_effect=[
                first_album, app.ConfigurationError("Test failure"), second_album
            ])) as select,
            patch.object(app, "download_selected_album", AsyncMock()) as download,
            redirect_stdout(StringIO()) as output,
            self.assertRaisesRegex(app.ConfigurationError, "1/3 releases failed"),
        ):
            await app.main()

        self.assertIn("Found 3 release(s)", output.getvalue())
        self.assertIn("Second: Test failure", output.getvalue())
        self.assertEqual([call.args[3] for call in fetch.await_args_list],
                         ["", "next", "", "next", "next"])
        self.assertEqual([call.args[2] for call in select.await_args_list],
                         [first, second, same_title_edition])
        first_call, second_call = download.await_args_list
        self.assertEqual(first_call.args[:3], (client, bot, first_album))
        self.assertEqual(first_call.kwargs, {"release_label": "1/3", "folder_suffix": ""})
        self.assertEqual(second_call.args[:3], (client, bot, second_album))
        self.assertEqual(second_call.kwargs, {"release_label": "3/3", "folder_suffix": " (release 103)"})
        client.disconnect.assert_awaited_once()

    async def test_cli_requires_artist_for_album_and_album_for_selection(self):
        for args in (["--album", "ok", "computer"], ["--artist", "radiohead", "--select", "1"]):
            with self.subTest(args=args):
                with (
                    patch("sys.argv", ["trackhaul", *args]),
                    patch.object(app, "connect", AsyncMock()) as connect,
                    patch("sys.stderr", StringIO()),
                    self.assertRaises(SystemExit) as failure,
                ):
                    await app.main()
                self.assertEqual(failure.exception.code, 2)
                connect.assert_not_awaited()

    def test_symbolic_album_titles_remain_distinct_and_keep_their_edition_base(self):
        wanted = NS(title="( )", description="Sigur Rós")
        remaster = NS(title="( ) (2022 Remaster)", description="Sigur Rós")
        wrong = NS(title="[]", description="Sigur Rós")
        self.assertEqual(app.matching_albums([wrong, remaster, wanted], "()", "Sigur Rós"), [wanted])
        self.assertEqual(app.matching_albums([wrong, remaster], "( )", "Sigur Rós"), [remaster])
        self.assertEqual(app.matching_albums([wrong], "( )", "Sigur Rós"), [])

    async def test_symbolic_title_selection_rejects_another_album_by_same_artist(self):
        wanted = NS(title="( )", description="Sigur Rós", click=AsyncMock(return_value=NS(id=9)))
        correct = album()
        correct.raw_text = "Sigur Rós – ( )"
        wrong = album()
        wrong.raw_text = "Sigur Rós – []"
        client = NS(inline_query=AsyncMock(return_value=[wanted]),
                    get_messages=AsyncMock(return_value=[correct, wrong]))
        with redirect_stdout(StringIO()):
            self.assertIs(await app.choose_album(client, NS(id=42), "( )", None, 5, "Sigur Rós"), correct)

    async def test_zero_delivery_requests_album_once_then_reports_missing_count(self):
        selected = album()
        clock = NS(value=0)

        async def sleep(seconds):
            clock.value += seconds

        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            with patch.object(app, "time", NS(monotonic=lambda: clock.value)):
                with patch.object(app.asyncio, "sleep", side_effect=sleep):
                    with self.assertRaisesRegex(app.IncompleteAlbum, "2 audio file"):
                        await app.receive_album(NS(get_messages=AsyncMock(return_value=[])), NS(id=42),
                                                selected, Path(temporary), 10, 300)
        selected.buttons[2][0].click.assert_awaited_once()
        selected.buttons[0][0].click.assert_not_awaited()
        self.assertEqual(clock.value, 20)

    async def test_audio_is_collected_even_when_all_metadata_is_wrong_or_missing(self):
        selected = album()
        selected.raw_text = "Miles Davis – Kind of Blue"
        first = audio(title="Unrelated title", performer="Miles Davis; John Coltrane; Bill Evans", name="bad tags.mp3")
        second = audio(message_id=12, document_id=456, title=None, performer=None, name=None)
        second.audio = None
        second.document.mime_type = "audio/mpeg"
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            with patch.object(app, "save_audio", new_callable=AsyncMock, return_value=True) as save:
                await app.receive_album(NS(get_messages=AsyncMock(return_value=[first, second])), NS(id=42),
                                        selected, Path(temporary), 30, 300)
            self.assertEqual(save.await_count, 2)
        for row in selected.buttons:
            row[0].click.assert_not_awaited()

    async def test_resume_stops_at_next_tracklist_without_collecting_other_album(self):
        selected = album()
        next_album = album()
        next_album.id = 12
        first = audio()
        other = audio(message_id=13, document_id=456)
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            folder = Path(temporary)
            other_path = folder / "another-album.mp3"
            other_path.write_bytes(b"keep")
            with patch.object(app, "save_audio", new_callable=AsyncMock, return_value=True) as save:
                with self.assertRaisesRegex(app.IncompleteAlbum, "before the next album"):
                    await app.receive_album(NS(get_messages=AsyncMock(return_value=[first, next_album, other])),
                                            NS(id=42), selected, folder, 30, 300)
            save.assert_awaited_once()
            self.assertEqual(other_path.read_bytes(), b"keep")

    async def test_missing_numbers_retry_all_once_and_skip_existing_document_ids(self):
        selected = album()
        first = audio()
        second = audio(message_id=13, document_id=456, title=None, performer=None)
        clock = NS(value=0)
        sent = False

        async def messages(*args, **kwargs):
            nonlocal sent
            if not sent:
                sent = True
                return [first]
            if selected.buttons[2][0].click.await_count:
                return [audio(message_id=12), second]
            return []

        async def sleep(seconds):
            clock.value += seconds

        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            with patch.object(app, "time", NS(monotonic=lambda: clock.value)):
                with patch.object(app.asyncio, "sleep", side_effect=sleep):
                    with patch.object(app, "save_audio", new_callable=AsyncMock, return_value=True) as save:
                        await app.receive_album(NS(get_messages=AsyncMock(side_effect=messages)), NS(id=42),
                                                selected, Path(temporary), 10, 300)
                        self.assertEqual(save.await_count, 2)
        selected.buttons[2][0].click.assert_awaited_once()
        selected.buttons[0][0].click.assert_not_awaited()
        selected.buttons[1][0].click.assert_not_awaited()

    async def test_nevermind_suffix_does_not_gate_audio_collection(self):
        selected = album()
        selected.raw_text = "Nirvana – Nevermind (Remastered)"
        selected.buttons = [selected.buttons[0], selected.buttons[2]]
        selected.buttons[0][0].text = "2. In Bloom"
        message = audio(title="In Bloom (Nevermind Version)", performer="Nirvana",
                        name="02 Nirvana - In Bloom (Nevermind Version).mp3")
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            with patch.object(app, "save_audio", new_callable=AsyncMock, return_value=True) as save:
                await app.receive_album(NS(get_messages=AsyncMock(return_value=[message])), NS(id=42),
                                        selected, Path(temporary), 30, 300)
            save.assert_awaited_once()
        selected.buttons[0][0].click.assert_not_awaited()

    async def test_gojira_typo_does_not_gate_audio_collection(self):
        selected = album()
        selected.raw_text = "Gojira – From Mars to Sirius"
        selected.buttons = [selected.buttons[0], selected.buttons[2]]
        selected.buttons[0][0].text = "6. The Heaviest Matter of the Universe"
        message = audio(title="The haviest matter of the universe", performer="Gojira",
                        name="06 Gojira - The haviest matter of the universe.mp3")
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()) as output:
            folder = Path(temporary)
            path = folder / "06 Gojira - The haviest matter of the universe.mp3"
            path.write_bytes(b"done")
            with patch.object(app, "save_audio", new_callable=AsyncMock, return_value=True) as save:
                await app.receive_album(NS(get_messages=AsyncMock(return_value=[message])), NS(id=42),
                                        selected, folder, 30, 300)
            save.assert_awaited_once()
            self.assertTrue(path.exists())
            self.assertIn("Complete: 1/1 audio files", output.getvalue())
        selected.buttons[0][0].click.assert_not_awaited()

    async def test_missing_track_arrives_after_one_targeted_retry(self):
        selected = album()
        first, second = audio(name="01 track.mp3"), audio(message_id=12, document_id=456, title="Second", name="02 track.mp3")
        clock = NS(value=0)
        sent_first = False
        sent_second = False

        async def messages(*args, **kwargs):
            nonlocal sent_first, sent_second
            if not sent_first:
                sent_first = True
                return [first]
            if selected.buttons[1][0].click.await_count and not sent_second:
                sent_second = True
                return [second]
            return []

        async def sleep(seconds):
            clock.value += seconds

        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            folder = Path(temporary)
            completed = folder / "01 track.mp3"
            completed.write_bytes(b"done")
            with patch.object(app, "time", NS(monotonic=lambda: clock.value)):
                with patch.object(app.asyncio, "sleep", side_effect=sleep):
                    with patch.object(app, "save_audio", new_callable=AsyncMock, return_value=True):
                        await app.receive_album(NS(get_messages=AsyncMock(side_effect=messages)), NS(id=42),
                                                selected, folder, 10, 300)
            self.assertTrue(completed.exists())
        selected.buttons[0][0].click.assert_not_awaited()
        selected.buttons[1][0].click.assert_awaited_once()
        selected.buttons[2][0].click.assert_not_awaited()

    async def test_unavailable_track_retries_once_then_removes_only_incomplete_album_files(self):
        selected = album()
        first = audio(name="01 track.mp3")
        clock = NS(value=0)
        sent = False

        async def messages(*args, **kwargs):
            nonlocal sent
            if not sent:
                sent = True
                return [first]
            return []

        async def sleep(seconds):
            clock.value += seconds

        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            folder = Path(temporary)
            completed = folder / "01 track.mp3"
            partial = folder / ".trackhaul-123.part"
            unrelated = folder / "other-album.mp3"
            unrelated.write_bytes(b"keep")

            async def save(client, bot, message, folder, timeout, album_files, progress):
                for path in (completed, partial):
                    path.write_bytes(b"done")
                album_files.update((completed, partial))
                return True
            with patch.object(app, "time", NS(monotonic=lambda: clock.value)):
                with patch.object(app.asyncio, "sleep", side_effect=sleep):
                    with patch.object(app, "save_audio", side_effect=save):
                        with self.assertRaisesRegex(app.IncompleteAlbum, "2. Second"):
                            await app.receive_album(NS(get_messages=AsyncMock(side_effect=messages)), NS(id=42),
                                                    selected, folder, 10, 300)
            self.assertFalse(completed.exists())
            self.assertFalse(partial.exists())
            self.assertTrue(unrelated.exists())
            self.assertEqual(clock.value, 20)
        selected.buttons[1][0].click.assert_awaited_once()

    def test_cleanup_refuses_files_outside_download_directory(self):
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            folder = Path(temporary) / "downloads"
            folder.mkdir()
            outside = Path(temporary) / "keep.mp3"
            outside.write_bytes(b"keep")
            errors = app.remove_incomplete_files(folder, {outside})
            self.assertTrue(errors)
            self.assertEqual(outside.read_bytes(), b"keep")

    async def test_artist_selects_correct_same_named_album_and_checks_tracklist(self):
        wrong = NS(title="Discovery", description="Daft Punk", click=AsyncMock())
        right = NS(title="Discovery", description="Electric Light Orchestra",
                   click=AsyncMock(return_value=NS(id=9)))
        wrong_album = album()
        wrong_album.raw_text = "Daft Punk – Discovery"
        right_album = album()
        right_album.raw_text = "Electric Light Orchestra – Discovery"
        client = NS(inline_query=AsyncMock(return_value=[wrong, right]),
                    get_messages=AsyncMock(return_value=[right_album, wrong_album]))
        with redirect_stdout(StringIO()):
            with patch("builtins.input", side_effect=AssertionError("Unique artist match should not prompt")):
                selected = await app.choose_album(client, NS(id=42), "Discovery", None, 5,
                                                  artist="electric light orchestra")
        self.assertIs(selected, right_album)
        wrong.click.assert_not_awaited()
        right.click.assert_awaited_once()

    async def test_artist_mismatch_never_selects_another_artist_even_with_select(self):
        wrong = NS(title="Discovery", description="Daft Punk", click=AsyncMock())
        client = NS(inline_query=AsyncMock(return_value=[wrong]))
        with redirect_stdout(StringIO()):
            with self.assertRaises(app.ConfigurationError):
                await app.choose_album(client, NS(id=42), "Discovery", 1, 5,
                                       artist="Electric Light Orchestra")
        wrong.click.assert_not_awaited()

    async def test_artist_search_follows_next_page_if_needed(self):
        class Results(list):
            next_offset = "next-page"
        first_page = Results([NS(title="Discovery", description="Daft Punk")])
        wanted = NS(title="Discovery", description="Electric Light Orchestra")
        client = NS(inline_query=AsyncMock(side_effect=[first_page, [wanted]]))
        with redirect_stdout(StringIO()):
            with patch.object(app.asyncio, "sleep", new_callable=AsyncMock):
                results = await app.album_results(client, NS(id=42), "Discovery", "Electric Light Orchestra")
        self.assertEqual(results, [wanted])
        self.assertEqual(client.inline_query.await_args_list[1].kwargs["offset"], "next-page")

    async def test_artist_with_multiple_editions_requires_selection(self):
        editions = [NS(title="Discovery (Deluxe)", description="Electric Light Orchestra", click=AsyncMock()),
                    NS(title="Discovery (Remastered)", description="Electric Light Orchestra", click=AsyncMock())]
        client = NS(inline_query=AsyncMock(return_value=editions))
        with redirect_stdout(StringIO()):
            with patch("builtins.input", return_value="q") as prompt:
                with self.assertRaises(app.ConfigurationError):
                    await app.choose_album(client, NS(id=42), "Discovery", None, 5,
                                           artist="Electric Light Orchestra")
        prompt.assert_called_once()
        for result in editions:
            result.click.assert_not_awaited()

    async def test_leading_a_search_tries_alternate_format_after_bot_timeout(self):
        results = [NS(title="A Moon Shaped Pool")]
        client = NS(inline_query=AsyncMock(side_effect=[BotResponseTimeoutError(request=None), results]))
        bot = NS(id=42)
        with redirect_stdout(StringIO()):
            with patch.object(app.asyncio, "sleep", new_callable=AsyncMock):
                self.assertIs(await app.search_albums(client, bot, "A Moon Shaped Pool"), results)
        self.assertEqual([call.args[1] for call in client.inline_query.await_args_list],
                         [".a + A Moon Shaped Pool", ".a +A Moon Shaped Pool"])

    async def test_album_search_protects_initial_a_without_changing_other_searches(self):
        for query, request in [("Abbey Road", ".a + Abbey Road"),
                               (' "amnesiac" ', ".a + amnesiac"),
                               ("A Moon Shaped Pool", ".a + A Moon Shaped Pool"),
                               ("in rainbows", ".a in rainbows")]:
            with self.subTest(query=query):
                result = NS(title=query, description="Artist", click=AsyncMock(return_value=NS(id=9)))
                expected_album = album()
                expected_album.raw_text = f"Artist – {query.strip().strip(chr(34))}"
                client = NS(inline_query=AsyncMock(return_value=[result]),
                            get_messages=AsyncMock(return_value=[expected_album]))
                bot = NS(id=42)
                with redirect_stdout(StringIO()):
                    selected = await app.choose_album(client, bot, query, 1, 5, "Artist")
                self.assertIs(selected, expected_album)
                client.inline_query.assert_awaited_once_with(bot, request, entity=bot)

    async def test_failed_transfer_restarts_partial_and_existing_file_is_skipped(self):
        message = audio(name="../unsafe:track.mp3")
        client = NS(get_messages=AsyncMock(return_value=message))
        calls = 0

        async def transfer(document, file, progress_callback, part_size_kb, file_size):
            nonlocal calls
            calls += 1
            file.write(b"xx" if calls == 1 else b"done")
            if calls == 1:
                raise OSError("simulated interrupted transfer")

        client.download_file = AsyncMock(side_effect=transfer)
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            folder = Path(temporary)
            with patch.object(app.asyncio, "sleep", new_callable=AsyncMock):
                self.assertTrue(await app.save_audio(client, NS(), message, folder, 5))
            destination, = folder.glob("*.mp3")
            self.assertEqual(destination.parent, folder)
            self.assertEqual(destination.read_bytes(), b"done")
            self.assertEqual(list(folder.glob("*.part")), [])
            self.assertTrue(await app.save_audio(client, NS(), message, folder, 5))
            self.assertEqual(client.download_file.await_count, 2)
            self.assertEqual(client.download_file.await_args.kwargs["part_size_kb"], 512)
            self.assertEqual(client.download_file.await_args.kwargs["file_size"], message.document.size)

    async def test_album_folder_and_mp3_names_use_tracklist_and_id3(self):
        selected = album()
        selected.raw_text = "Radiohead – OK Computer"
        selected.buttons = [selected.buttons[0], selected.buttons[-1]]
        message = audio(name="misleading.mp3", title="Wrong title")
        tags = ID3()
        tags.add(TIT2(encoding=3, text=["Airbag / Live"]))
        tags.add(TRCK(encoding=3, text=["01/12"]))
        tags.add(TPOS(encoding=3, text=["2/2"]))
        payload = BytesIO()
        tags.save(payload)
        data = payload.getvalue()
        message.document.size = len(data)

        async def transfer(document, file, **kwargs):
            file.write(data)

        async def get_messages(bot, ids=None, **kwargs):
            return message if ids is not None else [message]

        client = NS(get_messages=AsyncMock(side_effect=get_messages),
                    download_file=AsyncMock(side_effect=transfer))
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            root = Path(temporary).resolve()
            await app.download_selected_album(client, NS(id=42), selected, root, 30, 5)
            folder = root / "Radiohead - OK Computer"
            destination, = folder.glob("*.mp3")
            self.assertEqual(destination.name, "02-01 - Airbag _ Live.mp3")
            self.assertEqual(destination.read_bytes(), data)
            self.assertEqual(list(folder.glob("*.part")), [])
            self.assertFalse((folder / ".trackhaul.json").exists())
            await app.download_selected_album(client, NS(id=42), selected, root, 30, 5,
                                              already_requested=True)
            self.assertEqual(list(folder.glob("*.mp3")), [destination])
            self.assertFalse((folder / ".trackhaul.json").exists())

    def test_interactive_progress_reuses_line_and_prints_red_failures(self):
        class Terminal(StringIO):
            def isatty(self):
                return True

        with redirect_stdout(Terminal()) as output:
            progress = app.AlbumProgress(2)
            progress.draw()
            progress.transfer(50, 100)
            progress.failure("Transfer failed")
            progress.completed = 1
            progress.draw()
            progress.completed = 2
            progress.finish(Path("unused"))

        terminal_output = output.getvalue()
        self.assertIn("\x1b[31mTransfer failed\x1b[0m\n", terminal_output)
        self.assertIn("100%  2/2 tracks", terminal_output)
        self.assertIn("♪ ▰", terminal_output)
        self.assertEqual(terminal_output.count("\n"), 2)

    async def test_incomplete_files_fail_after_three_attempts(self):
        message = audio()

        async def short_transfer(document, file, progress_callback, part_size_kb, file_size):
            file.write(b"x")

        client = NS(get_messages=AsyncMock(return_value=message),
                    download_file=AsyncMock(side_effect=short_transfer))
        with TemporaryDirectory() as temporary, redirect_stdout(StringIO()):
            with patch.object(app.asyncio, "sleep", new_callable=AsyncMock):
                self.assertFalse(await app.save_audio(client, NS(), message, Path(temporary), 5))
            self.assertEqual(list(Path(temporary).glob("*.mp3")), [])
            self.assertEqual(client.download_file.await_count, 3)

    async def test_duplicate_delivery_and_other_senders_are_not_counted(self):
        first = audio()
        duplicate = audio(message_id=12)
        unrelated = audio(message_id=13, document_id=456, title="Other album")
        unrelated.sender_id = 99
        second = audio(message_id=14, document_id=789, title="Second")
        client = NS(get_messages=AsyncMock(side_effect=[[first, duplicate, unrelated], [], [second]]))
        with redirect_stdout(StringIO()):
            with patch.object(app, "save_audio", new_callable=AsyncMock, return_value=True) as save:
                with patch.object(app.asyncio, "sleep", new_callable=AsyncMock):
                    await app.receive_album(client, NS(id=42), album(), Path("unused"), 30, 5)
                self.assertEqual(save.await_count, 2)
                self.assertEqual([call.args[2].id for call in save.await_args_list], [11, 14])

    async def test_flood_wait_honors_server_delay(self):
        operation = AsyncMock(side_effect=[FloodWaitError(request=None, capture=2), "ok"])
        with redirect_stdout(StringIO()):
            with patch("telegram_io.asyncio.sleep", new_callable=AsyncMock) as sleep:
                self.assertEqual(await limited(operation), "ok")
                sleep.assert_awaited_once_with(3)

    async def test_premium_download_wait_is_also_respected(self):
        operation = AsyncMock(side_effect=[FloodPremiumWaitError(request=None, capture=4), "ok"])
        with redirect_stdout(StringIO()) as output:
            with patch("telegram_io.asyncio.sleep", new_callable=AsyncMock) as sleep:
                self.assertEqual(await limited(operation), "ok")
                sleep.assert_awaited_once_with(5)
        self.assertIn("Premium download limit", output.getvalue())


if __name__ == "__main__":
    unittest.main()
