"""Resolve song requests and enumerate YouTube playlist entries."""
import asyncio
import re
import tempfile
import threading
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlparse

import aiohttp
import yt_dlp


def normalize_link(value: str) -> tuple[str, str]:
    parsed = urlparse(value.strip().strip("<>").strip())
    if parsed.scheme != "https":
        raise ValueError("Usá un enlace HTTPS de YouTube o Spotify.")
    # Match the whole authority so credentials and explicit ports are rejected.
    host = parsed.netloc.lower()
    if host == "open.spotify.com":
        match = re.fullmatch(r"/(?:intl-[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*/)?(track|playlist)/([A-Za-z0-9]{22})/?", parsed.path)
        if match:
            if match[1] == "playlist":
                raise ValueError("Para escuchar esa playlist de Spotify, transferila a YouTube Music y pegá su enlace con !p. También podés pedir una canción de Spotify.")
            return "spotify", f"https://open.spotify.com/track/{match[2]}"
        raise ValueError("Para Spotify, mandá el enlace de una canción.")
    video = None
    if host == "youtu.be":
        video = parsed.path.strip("/")
    elif host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
        if parsed.path.rstrip("/") == "/playlist":
            playlist = parse_qs(parsed.query).get("list", [""])[0]
            if playlist.startswith("RD"):
                raise ValueError("Ese enlace es un Mix automático. Pasame una playlist de YouTube o el enlace de un video.")
            if re.fullmatch(r"[A-Za-z0-9_-]{10,100}", playlist):
                return "playlist", f"https://www.youtube.com/playlist?list={playlist}"
        elif parsed.path == "/watch":
            video = parse_qs(parsed.query).get("v", [None])[0]
        else:
            match = re.fullmatch(r"/(?:shorts|live)/([A-Za-z0-9_-]{11})/?", parsed.path)
            video = match[1] if match else None
    if video and re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        return "youtube", f"https://www.youtube.com/watch?v={video}"
    raise ValueError("Mandá el enlace de un video o playlist de YouTube, o de una canción de Spotify.")


def parse_track(value: str) -> tuple[str, str]:
    value = value.strip()
    if not value:
        raise ValueError("Escribí el nombre de una canción o pegá un enlace de YouTube o Spotify.")
    candidate = value.strip("<>").strip()
    if (re.match(r"(?:[a-z][\w+.-]*://|https?:|spotify:|//)", candidate, re.I)
            or re.fullmatch(r"(?:[\w-]+\.)+[a-z]{2,}/\S*", candidate, re.I)):
        return normalize_link(candidate)
    return "search", " ".join(value.split())


@dataclass
class PlaylistBatch:
    tracks: list[str]
    unavailable: int = 0
    # None means YouTube did not give a total and more entries remain.
    remaining: int | None = 0


def read_playlist(url: str, limit: int, stopped: threading.Event) -> PlaylistBatch:
    batch = PlaylistBatch([])
    options = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
               "socket_timeout": 12, "retries": 1, "extractor_retries": 1}
    with yt_dlp.YoutubeDL(options) as ydl:
        # Keep the extractor's lazy entries so a large playlist is not expanded in full.
        info = ydl.extract_info(url, download=False, process=False)
        if not info or info.get("_type") != "playlist":
            raise ValueError("No pude leer esa playlist de YouTube.")
        for index, entry in enumerate(info["entries"], start=1):
            if stopped.is_set():
                break
            video = (entry or {}).get("id") or ""
            if (not re.fullmatch(r"[A-Za-z0-9_-]{11}", video)
                    or entry.get("title") in {"[Private video]", "[Deleted video]"}
                    or entry.get("availability") in {"private", "premium_only", "subscriber_only", "needs_auth"}
                    or entry.get("is_live") or entry.get("live_status") in {"is_live", "is_upcoming"}):
                batch.unavailable += 1
                continue
            if len(batch.tracks) == limit:
                total = info.get("playlist_count")
                batch.remaining = max(1, total - index + 1) if isinstance(total, int) else None
                break
            batch.tracks.append(f"https://www.youtube.com/watch?v={video}")
    return batch


async def load_playlist(url: str, limit: int) -> PlaylistBatch:
    stopped = threading.Event()
    try:
        async with asyncio.timeout(60):
            return await asyncio.to_thread(read_playlist, url, limit, stopped)
    except (yt_dlp.utils.DownloadError, TimeoutError) as error:
        raise ValueError("No pude leer esa playlist. Comprobá que se pueda abrir con el enlace e intentá de nuevo.") from error
    finally:
        stopped.set()


class SpotifyTrackMetadata(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ""
        self.artists = []

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        attributes = dict(attrs)
        key = attributes.get("property") or attributes.get("name")
        content = (attributes.get("content") or "").strip()
        if key == "og:title":
            self.title = content
        elif key == "music:musician_description" and content:
            self.artists.append(content)


async def spotify_search_terms(url: str) -> str:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        # The public track page credits the artists. oEmbed only guarantees a title.
        try:
            async with session.get(url) as response:
                response.raise_for_status()
                metadata = SpotifyTrackMetadata()
                metadata.feed(await response.text())
                if metadata.title:
                    return " ".join([metadata.title, *metadata.artists])
        except (aiohttp.ClientError, TimeoutError, UnicodeError):
            pass
        async with session.get("https://open.spotify.com/oembed", params={"url": url}) as response:
            response.raise_for_status()
            title = (await response.json()).get("title")
        if not title:
            raise ValueError("Spotify no devolvió el nombre de esa canción.")
        return title


def extract(query: str) -> dict:
    options = {
        "format": "bestaudio/best", "check_formats": "selected",
        "paths": {"temp": tempfile.gettempdir()}, "noplaylist": True, "playlist_items": "1",
        "quiet": True, "no_warnings": True, "socket_timeout": 15,
        "retries": 2, "extractor_retries": 2,
        "js_runtimes": {"deno": {}},
    }
    with yt_dlp.YoutubeDL(options) as ydl:
        info = ydl.extract_info(query, download=False)
    if info and "entries" in info:
        info = next((entry for entry in info["entries"] if entry), None)
    if not info or not info.get("url"):
        raise ValueError("No encontré audio disponible para esa canción.")
    if info.get("is_live"):
        raise ValueError("Por ahora solo reproduzco canciones, no transmisiones en vivo.")
    return info


async def search_track(terms: str) -> dict:
    query = urlencode({"q": terms})
    try:
        return await asyncio.to_thread(extract, f"https://music.youtube.com/search?{query}#songs")
    except (ValueError, yt_dlp.utils.DownloadError):
        return await asyncio.to_thread(extract, f"ytsearch1:{terms} audio")


async def resolve(value: str) -> dict:
    kind, query = parse_track(value)
    if kind == "playlist":
        raise ValueError("La playlist debe agregarse a la cola antes de reproducirla.")
    if kind == "spotify":
        query = await spotify_search_terms(query)
    async with asyncio.timeout(90):
        if kind == "youtube":
            return await asyncio.to_thread(extract, query)
        return await search_track(query)
