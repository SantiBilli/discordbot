"""Resolve song names and individual YouTube or Spotify track links."""
import asyncio
import re
import tempfile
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
        match = re.fullmatch(r"/(?:intl-[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*/)?track/([A-Za-z0-9]{22})/?", parsed.path)
        if match:
            return "spotify", f"https://open.spotify.com/track/{match[1]}"
        raise ValueError("Spotify: mandá el enlace de una canción, no un álbum o playlist.")
    video = None
    if host == "youtu.be":
        video = parsed.path.strip("/")
    elif host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
        if parsed.path == "/watch":
            video = parse_qs(parsed.query).get("v", [None])[0]
        else:
            match = re.fullmatch(r"/(?:shorts|live)/([A-Za-z0-9_-]{11})/?", parsed.path)
            video = match[1] if match else None
    if video and re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
        return "youtube", f"https://www.youtube.com/watch?v={video}"
    raise ValueError("Mandá un enlace de una canción de YouTube o open.spotify.com/track/…")


def parse_track(value: str) -> tuple[str, str]:
    value = value.strip()
    if not value:
        raise ValueError("Escribí el nombre de una canción o pegá un enlace de YouTube o Spotify.")
    candidate = value.strip("<>").strip()
    if (re.match(r"(?:[a-z][\w+.-]*://|https?:|spotify:|//)", candidate, re.I)
            or re.fullmatch(r"(?:[\w-]+\.)+[a-z]{2,}/\S*", candidate, re.I)):
        return normalize_link(candidate)
    return "search", " ".join(value.split())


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
    if kind == "spotify":
        query = await spotify_search_terms(query)
    async with asyncio.timeout(90):
        if kind == "youtube":
            return await asyncio.to_thread(extract, query)
        return await search_track(query)
