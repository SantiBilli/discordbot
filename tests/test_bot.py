import asyncio
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import bot
import yt_dlp
from media import extract, normalize_link, parse_track, resolve


class LinkTests(unittest.TestCase):
    def test_youtube(self):
        for link in ["https://youtu.be/dQw4w9WgXcQ?si=test", "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=anything"]:
            self.assertEqual(normalize_link(link), ("youtube", "https://www.youtube.com/watch?v=dQw4w9WgXcQ"))

    def test_spotify(self):
        for locale in ["intl-es", "intl-es-419", "intl-pt-BR"]:
            with self.subTest(locale=locale):
                self.assertEqual(normalize_link(f"https://open.spotify.com/{locale}/track/1234567890123456789012?si=test"),
                                 ("spotify", "https://open.spotify.com/track/1234567890123456789012"))

    def test_reject_untrusted_urls_and_playlists(self):
        for link in ["<<http://localhost>>", "https://youtube.com.evil.test/watch?v=dQw4w9WgXcQ", "<file:///etc/passwd>", "https://youtube.com/playlist?list=test", "https://open.spotify.com/album/123", "https://user@youtube.com/watch?v=dQw4w9WgXcQ"]:
            with self.subTest(link=link), self.assertRaises(ValueError):
                parse_track(link)


class TrackResolutionTests(unittest.IsolatedAsyncioTestCase):
    def test_selects_a_playable_alternate_format(self):
        formats = [{"format_id": str(rate), "url": f"https://example.test/{rate}.m4a",
                    "abr": rate, "vcodec": "none", "acodec": "aac"} for rate in (96, 192)]

        def extract_fixture(ydl, query, *, download):
            return ydl.process_ie_result({"id": "song", "title": "Song", "formats": formats,
                                          "extractor": "fixture", "extractor_key": "Fixture"}, download=False)

        with patch.object(yt_dlp.YoutubeDL, "extract_info", new=extract_fixture), \
                patch.object(yt_dlp.YoutubeDL, "dl", side_effect=lambda path, f, test: (f["abr"] == 96, True)):
            self.assertEqual(extract("fixture")["format_id"], "96")

    async def test_searches_song_names_as_text(self):
        for title, encoded in [(" De música ligera ", "De+m%C3%BAsica+ligera"),
                               ("AC/DC - Back In Black", "AC%2FDC+-+Back+In+Black"),
                               ("www.memory Alan Jackson", "www.memory+Alan+Jackson"),
                               ("Mr.Kitty/After Dark", "Mr.Kitty%2FAfter+Dark"),
                               ("Sweet Dreams (Are Made of This)", "Sweet+Dreams+%28Are+Made+of+This%29"),
                               ("Love & Hate #1", "Love+%26+Hate+%231")]:
            with self.subTest(title=title), patch("media.extract") as extract:
                self.assertIs(await resolve(title), extract.return_value)
                extract.assert_called_once_with(f"https://music.youtube.com/search?q={encoded}#songs")

    async def test_falls_back_when_music_search_has_no_result(self):
        track = {"url": "audio"}
        with patch("media.extract", side_effect=[ValueError("no result"), track]) as extract:
            self.assertEqual(await resolve("Billie Jean"), track)
            self.assertEqual(extract.call_args_list, [call("https://music.youtube.com/search?q=Billie+Jean#songs"),
                                                     call("ytsearch1:Billie Jean audio")])

    async def test_plays_exact_youtube_video(self):
        with patch("media.extract") as extract:
            await resolve("< https://youtu.be/dQw4w9WgXcQ?si=test >")
            extract.assert_called_once_with("https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    async def test_cancelled_music_lookup_does_not_start_fallback(self):
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        started = asyncio.Event()
        release = threading.Event()

        def extract(query):
            if query.startswith("ytsearch1:"):
                return {"url": "audio"}
            loop.call_soon_threadsafe(started.set)
            release.wait(timeout=3)
            raise ValueError("no match")

        with patch("media.extract", side_effect=extract) as lookup:
            task = asyncio.create_task(resolve("Billie Jean"))
            try:
                await asyncio.wait_for(started.wait(), 2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                release.set()
            # The single worker must finish the discarded search before this runs.
            await asyncio.to_thread(lambda: None)
            lookup.assert_called_once()

    async def test_spotify_search_includes_credited_artists(self):
        page = '<meta property="og:title" content="Hello"><meta content="Adele" name="music:musician_description">'
        url = "https://open.spotify.com/track/1234567890123456789012"
        with patch("media.aiohttp.ClientSession") as session, patch("media.search_track") as search:
            get = session.return_value.__aenter__.return_value.get = MagicMock()
            response = get.return_value.__aenter__.return_value = MagicMock()
            response.text = AsyncMock(return_value=page)
            await resolve(url + "?si=test")
            get.assert_called_once_with(url)
            search.assert_called_once_with("Hello Adele")

    async def test_searches_spotify_page_title_when_artist_is_missing(self):
        url = "https://open.spotify.com/track/1234567890123456789012"
        with patch("media.aiohttp.ClientSession") as session, patch("media.search_track") as search:
            get = session.return_value.__aenter__.return_value.get = MagicMock()
            response = get.return_value.__aenter__.return_value = MagicMock()
            response.text = AsyncMock(return_value='<meta property="og:title" content="Billie Jean">')
            await resolve(url)
            get.assert_called_once_with(url)
            search.assert_called_once_with("Billie Jean")

    async def test_uses_spotify_oembed_when_page_metadata_is_missing(self):
        url = "https://open.spotify.com/track/1234567890123456789012"
        with patch("media.aiohttp.ClientSession") as session, patch("media.search_track") as search:
            get = session.return_value.__aenter__.return_value.get = MagicMock()
            response = get.return_value.__aenter__.return_value = MagicMock()
            response.text = AsyncMock(return_value="<html></html>")
            response.json = AsyncMock(return_value={"title": "Billie Jean"})
            await resolve(url)
            get.assert_called_with("https://open.spotify.com/oembed", params={"url": url})
            search.assert_called_once_with("Billie Jean")


class PlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.nickname_patch = patch.object(bot, "nicknames", MagicMock())
        self.nickname_patch.start()
        self.guild = SimpleNamespace(id=123)
        bot.locks[123] = asyncio.Lock()
        self.voice = MagicMock()
        self.voice.disconnect = AsyncMock()
        self.channel = SimpleNamespace(send=AsyncMock())
        self.player = bot.Player(self.guild, self.voice)
        bot.players[123] = self.player

    async def asyncTearDown(self):
        await self.player.close()
        bot.players.clear()
        bot.locks.clear()
        self.nickname_patch.stop()

    async def wait_for(self, predicate):
        async with asyncio.timeout(2):
            while not predicate():
                await asyncio.sleep(0.001)

    async def test_play_alias_passes_the_full_song_name_to_the_worker(self):
        ctx = SimpleNamespace(guild=self.guild, channel=self.channel, send=AsyncMock())
        with patch.object(bot, "author_channel"), patch.object(bot, "resolve", new_callable=AsyncMock) as resolver, \
                patch.object(self.player, "audio", new_callable=AsyncMock) as audio:
            await bot.bot.get_command("play").callback(ctx, query="De música ligera")
            await asyncio.wait_for(self.player.queue.join(), 2)
            resolver.assert_awaited_once_with("De música ligera")
            audio.assert_awaited_once_with(resolver.return_value, self.channel)

    async def test_skip_during_resolution_advances_queue(self):
        calls = []

        async def fake_resolve(link):
            calls.append(link)
            await asyncio.Event().wait()

        with patch.object(bot, "resolve", side_effect=fake_resolve):
            self.player.queue.put_nowait(("first", self.channel))
            self.player.queue.put_nowait(("second", self.channel))
            await self.wait_for(lambda: calls == ["first"])
            self.player.current.cancel()
            await self.wait_for(lambda: calls == ["first", "second"])

    async def test_stop_cancels_resolution_and_disconnects(self):
        started = asyncio.Event()

        async def fake_resolve(link):
            started.set()
            await asyncio.Event().wait()

        with patch.object(bot, "resolve", side_effect=fake_resolve):
            self.player.queue.put_nowait(("first", self.channel))
            self.player.queue.put_nowait(("second", self.channel))
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.wait_for(self.player.close(), 2)
            self.assertTrue(self.player.worker.done())
            self.voice.disconnect.assert_awaited()
            self.voice.play.assert_not_called()

    async def test_failed_track_does_not_block_next(self):
        with patch.object(bot, "resolve", side_effect=ValueError("unavailable")) as resolver:
            self.player.queue.put_nowait(("first", self.channel))
            self.player.queue.put_nowait(("second", self.channel))
            await asyncio.wait_for(self.player.queue.join(), 2)
            self.assertEqual(resolver.await_count, 2)

    async def test_completion_advances_and_cleans_audio(self):
        info = {"title": "Song", "url": "https://example.test/audio"}
        self.voice.play.side_effect = lambda source, after: after(None)
        with patch.object(bot, "resolve", new=AsyncMock(return_value=info)), patch.object(bot, "SongAudio") as audio:
            self.player.queue.put_nowait(("first", self.channel))
            self.player.queue.put_nowait(("second", self.channel))
            await asyncio.wait_for(self.player.queue.join(), 2)
            self.assertEqual(self.voice.play.call_count, 2)
            self.assertEqual(audio.return_value.cleanup.call_count, 2)

    async def test_empty_audio_does_not_announce_playback(self):
        info = {"title": "Song", "url": "https://example.test/audio"}
        self.voice.play.side_effect = lambda source, after: after(None)
        with patch.object(bot, "resolve", new=AsyncMock(return_value=info)), \
                patch.object(bot.discord.FFmpegPCMAudio, "_spawn_process"), \
                patch.object(bot.discord.FFmpegPCMAudio, "read", return_value=b""):
            self.player.enqueue("song", self.channel)
            await asyncio.wait_for(self.player.queue.join(), 2)
            self.voice.play.assert_not_called()
            self.assertIn("No pude reproducir", self.channel.send.await_args.args[0])

    def test_first_decoded_frame_reaches_discord_exactly_once(self):
        with patch.object(bot.discord.FFmpegPCMAudio, "_spawn_process"), \
                patch.object(bot.discord.FFmpegPCMAudio, "read", side_effect=[b"first", b"second"]):
            source = bot.SongAudio("song")
            source.prepare()
            self.assertEqual(source.read(), b"first")
            self.assertEqual(source.read(), b"second")


if __name__ == "__main__":
    unittest.main()
