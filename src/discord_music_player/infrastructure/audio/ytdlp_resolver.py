"""AudioResolver implementation using yt-dlp for URL resolution and search."""

from __future__ import annotations

import asyncio
import hashlib
import re
import threading
import time
from typing import Any, Final, cast

from pydantic import ValidationError
from yt_dlp import YoutubeDL
from yt_dlp.utils import YoutubeDLError

from ...application.interfaces.audio_resolver import AudioResolver
from ...application.interfaces.stream_probe import StreamProbe
from ...config.settings import AudioSettings
from ...domain.music.entities import PlaylistEntry, PlaylistPreview, Track
from ...domain.music.wrappers import TrackId
from ...domain.shared.constants import PlaylistConstants
from ...domain.shared.enums import YtDlpJsRuntime, YtDlpPlayerClient
from ...domain.shared.types import (
    HttpUrlStr,
    NonEmptyStr,
    PlayerClientList,
    PlaylistImportCount,
    PlaylistStartIndex,
    PositiveInt,
)
from ...utils.logging import get_logger
from .models import (
    CACHE_MAX_SIZE,
    CACHE_TTL,
    DEFAULT_SEARCH_LIMIT,
    EXTRACT_TIMEOUT,
    HASH_ID_LENGTH,
    LOG_URL_TRUNCATE,
    RESOLVE_BATCH_DELAY,
    RESOLVE_BATCH_SIZE,
    YTDLP_RESULT_ADAPTER,
    AudioFormatInfo,
    CacheEntry,
    ExtractorArgs,
    JsRuntimeConfig,
    PlaylistWindow,
    YouTubeExtractorConfig,
    YtDlpExtractResult,
    YtDlpOpts,
    YtDlpTrackInfo,
)

logger = get_logger(__name__)


# ── Module-level state and patterns ────────────────────────────────────

_EXTRACT_FLAT_IN_PLAYLIST: Final[str] = "in_playlist"

_info_cache: dict[HttpUrlStr, CacheEntry] = {}
_cache_lock = threading.Lock()

URL_PATTERNS: Final[list[re.Pattern[str]]] = [
    re.compile(r"https?://"),
    re.compile(r"www\."),
]

PLAYLIST_PATTERNS: Final[list[re.Pattern[str]]] = [
    re.compile(r"[?&]list="),
    re.compile(r"/playlist\?"),
    re.compile(r"/sets/"),
]

YOUTUBE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/)([a-zA-Z0-9_-]{11})"
)


def _generate_track_id(url: HttpUrlStr) -> str:
    match = YOUTUBE_ID_PATTERN.search(url)
    if match:
        return match.group(1)

    return hashlib.sha256(url.encode()).hexdigest()[:HASH_ID_LENGTH]


class YtDlpResolver(AudioResolver):
    def __init__(
        self, settings: AudioSettings | None = None, probe: StreamProbe | None = None
    ) -> None:
        self._settings = settings or AudioSettings()
        self._probe = probe
        self._player_clients: PlayerClientList = list(self._settings.player_client)
        self._format = (
            self._settings.ytdlp_format or "251/140/bestaudio[protocol^=http]/bestaudio/best"
        )

        self._extractor_args = ExtractorArgs(
            youtube=YouTubeExtractorConfig(
                pot_server_url=self._settings.pot_server_url,
                player_client=self._settings.player_client,
            )
        )

        self._base_opts = YtDlpOpts(
            format=self._format,
            extractor_args=self._extractor_args,
            js_runtimes={YtDlpJsRuntime.NODE: JsRuntimeConfig(path=self._settings.js_runtime_path)},
        )

        logger.info(
            "bgutil-ytdlp-pot-provider configured (server=%s)",
            self._settings.pot_server_url,
        )

    def _get_playlist_opts(self, window: PlaylistWindow) -> YtDlpOpts:
        return self._base_opts.model_copy(
            update={
                "noplaylist": False,
                "extract_flat": _EXTRACT_FLAT_IN_PLAYLIST,
                "playlist_items": window.playlist_items,
            }
        )

    def _opts_for_client(self, client: YtDlpPlayerClient) -> YtDlpOpts:
        """Base opts forced to a single player_client, used for 403 fallback resolution."""
        single = ExtractorArgs(
            youtube=YouTubeExtractorConfig(
                pot_server_url=self._settings.pot_server_url,
                player_client=[client],
            )
        )
        return self._base_opts.model_copy(update={"extractor_args": single})

    async def _ensure_playable(self, track: Track | None, query: NonEmptyStr) -> Track | None:
        """Re-resolve through each configured client until one yields a non-403 URL.

        No-op when no probe is injected (preserves resolve() behaviour in tests).
        """
        if track is None or self._probe is None or not track.stream_url:
            return track
        if await self._probe.is_playable(track.stream_url, track.stream_headers):
            return track

        webpage = track.webpage_url or query
        for client in self._player_clients:
            try:
                info = await asyncio.to_thread(
                    self._extract_info_sync, webpage, self._opts_for_client(client)
                )
            except Exception:
                logger.exception("Fallback extract failed for client %s", client)
                continue
            candidate = self._info_to_track(info) if info else None
            if (
                candidate
                and candidate.stream_url
                and await self._probe.is_playable(candidate.stream_url, candidate.stream_headers)
            ):
                logger.info(
                    "Stream fallback: client %s produced a playable URL for %r", client, track.title
                )
                return candidate

        logger.warning(
            "No player_client produced a playable stream for %r; using best-effort URL", track.title
        )
        return track

    def _info_to_track(self, info: YtDlpTrackInfo) -> Track | None:
        try:
            url = self._extract_webpage_url(info)
            if not url:
                logger.warning("No URL found in info dict")
                return None

            title = info.title
            stream_url = self._extract_stream_url(info)

            if not stream_url:
                logger.warning("No stream URL found for %s", title)
                return None

            track_id = _generate_track_id(url)

            artist = info.artist or info.creator
            uploader = info.uploader or info.channel

            return Track(
                id=TrackId(value=track_id),
                title=title,
                webpage_url=url,
                stream_url=stream_url,
                stream_headers=info.http_headers,
                duration_seconds=info.duration,
                thumbnail_url=info.thumbnail,
                artist=artist,
                uploader=uploader,
                like_count=info.like_count,
                view_count=info.view_count,
            )
        except ValidationError as e:
            logger.warning("Failed to convert info to track: %s", e)
            return None

    def _extract_webpage_url(self, info: YtDlpTrackInfo) -> str | None:
        return info.webpage_url or info.url

    def _extract_stream_url(self, info: YtDlpTrackInfo) -> str | None:
        if info.url:
            return info.url
        return self._extract_stream_from_formats(info.formats)

    @staticmethod
    def _extract_stream_from_formats(formats: list[AudioFormatInfo]) -> str | None:
        if not formats:
            return None
        audio_formats = [f for f in formats if f.acodec != "none" and f.url]
        if audio_formats:
            return audio_formats[-1].url
        return None

    @staticmethod
    def _parse_single_result(data: Any) -> YtDlpTrackInfo | None:
        """Parse a raw yt-dlp result into a single video.

        The discriminated union distinguishes a ``video`` from a ``playlist`` by
        ``_type``; a playlist (e.g. a playlist URL passed to /play) is reduced to
        its first entry. Returns None on invalid data.
        """
        try:
            result = YTDLP_RESULT_ADAPTER.validate_python(data)
        except ValidationError:
            return None
        match result:
            case YtDlpExtractResult():
                return result.entries[0] if result.entries else None
            case _:
                return result

    def _extract_info_sync(
        self, url: HttpUrlStr, opts: YtDlpOpts | None = None
    ) -> YtDlpTrackInfo | None:
        now = time.time()
        use_cache = opts is None
        if use_cache:
            with _cache_lock:
                cached = _info_cache.get(url)
                if cached is not None:
                    if now - cached.cached_at < CACHE_TTL:
                        logger.debug("Cache hit for URL: %s", url[:LOG_URL_TRUNCATE])
                        return cached.info
                    _info_cache.pop(url, None)

        try:
            with YoutubeDL(params=cast(Any, (opts or self._base_opts).model_dump())) as ydl:
                data = ydl.extract_info(url, download=False)
                result = self._parse_single_result(data)

                if result is not None and use_cache:
                    with _cache_lock:
                        _info_cache[url] = CacheEntry(info=result, cached_at=now)
                        self._evict_cache(now)

                return result
        except YoutubeDLError as e:
            logger.warning("Failed to extract info from %s: %s", url, e)
            return None

    @staticmethod
    def _evict_cache(now: float) -> None:
        """Remove expired or oldest entries when the cache exceeds its size limit.

        Must be called while holding ``_cache_lock``.
        """
        if len(_info_cache) <= CACHE_MAX_SIZE:
            return

        expired = [k for k, entry in _info_cache.items() if now - entry.cached_at >= CACHE_TTL]
        if expired:
            for k in expired:
                _info_cache.pop(k, None)
            logger.debug("Cleaned %d expired cache entries", len(expired))
        else:
            # All entries are fresh — evict oldest
            oldest_key = min(_info_cache, key=lambda k: _info_cache[k].cached_at)
            _info_cache.pop(oldest_key, None)

    @staticmethod
    def _parse_extract_result(data: Any) -> YtDlpExtractResult:
        """Parse a raw yt-dlp multi-entry result into a typed model."""
        if not isinstance(data, dict):
            return YtDlpExtractResult()
        return YtDlpExtractResult.model_validate(data)

    def _search_sync(self, query: NonEmptyStr, limit: PositiveInt = 1) -> list[YtDlpTrackInfo]:
        try:
            search_query = f"ytsearch{limit}:{query}"
            opts = self._base_opts.model_copy(update={"playlist_items": f"1:{limit}"})
            with YoutubeDL(params=cast(Any, opts.model_dump())) as ydl:
                data = ydl.extract_info(search_query, download=False)
                return self._parse_extract_result(data).entries
        except YoutubeDLError as e:
            logger.warning("Failed to search for %r: %s", query, e)
            return []

    def _extract_playlist_sync(
        self,
        url: HttpUrlStr,
        *,
        start: PlaylistStartIndex = 1,
        count: PlaylistImportCount = PlaylistConstants.EXTERNAL_PLAYLIST_DEFAULT_COUNT,
    ) -> YtDlpExtractResult:
        try:
            opts = self._get_playlist_opts(PlaylistWindow(start=start, count=count))
            with YoutubeDL(params=cast(Any, opts.model_dump())) as ydl:
                data = ydl.extract_info(url, download=False)
                return self._parse_extract_result(data)
        except YoutubeDLError as e:
            logger.warning("Failed to extract playlist from %s: %s", url, e)
            return YtDlpExtractResult(entries=[], title=None)

    async def resolve(self, query: NonEmptyStr) -> Track | None:
        try:
            async with asyncio.timeout(EXTRACT_TIMEOUT):
                if self.is_url(query):
                    info = await asyncio.to_thread(self._extract_info_sync, query)
                else:
                    results = await asyncio.to_thread(self._search_sync, query, 1)
                    info = results[0] if results else None

            if not info:
                return None

            return await self._ensure_playable(self._info_to_track(info), query)
        except TimeoutError:
            logger.error("yt-dlp extraction timed out after %ds for %r", EXTRACT_TIMEOUT, query)
            return None
        except Exception:
            logger.exception("Failed to resolve %r", query)
            return None

    async def resolve_many(self, queries: list[NonEmptyStr]) -> list[Track]:
        tracks: list[Track] = []

        # Process in batches to avoid overwhelming yt-dlp
        for i in range(0, len(queries), RESOLVE_BATCH_SIZE):
            batch = queries[i : i + RESOLVE_BATCH_SIZE]

            try:
                async with asyncio.TaskGroup() as tg:
                    batch_tasks = [tg.create_task(self.resolve(q)) for q in batch]

                for task in batch_tasks:
                    try:
                        result = task.result()
                        if result is not None:
                            tracks.append(result)
                    except Exception as e:
                        logger.warning("Resolution failed: %s", e)
            except* Exception as eg:
                for exc in eg.exceptions:
                    logger.warning("Resolution failed: %s", exc)

            if i + RESOLVE_BATCH_SIZE < len(queries):
                await asyncio.sleep(RESOLVE_BATCH_DELAY)

        return tracks

    async def search(
        self, query: NonEmptyStr, limit: PositiveInt = DEFAULT_SEARCH_LIMIT
    ) -> list[Track]:
        try:
            async with asyncio.timeout(EXTRACT_TIMEOUT):
                results = await asyncio.to_thread(self._search_sync, query, limit)

            tracks: list[Track] = []
            for info in results:
                track = self._info_to_track(info)
                if track:
                    tracks.append(track)

            return tracks
        except TimeoutError:
            logger.error("yt-dlp search timed out after %ds for %r", EXTRACT_TIMEOUT, query)
            return []
        except Exception:
            logger.exception("Search failed for %r", query)
            return []

    async def extract_playlist(
        self,
        url: HttpUrlStr,
        *,
        start: PlaylistStartIndex = 1,
        count: PlaylistImportCount = PlaylistConstants.EXTERNAL_PLAYLIST_DEFAULT_COUNT,
    ) -> list[Track]:
        try:
            async with asyncio.timeout(EXTRACT_TIMEOUT):
                extract = await asyncio.to_thread(
                    self._extract_playlist_sync, url, start=start, count=count
                )

            # Flat extraction returns metadata only, so resolve each entry individually
            tracks: list[Track] = []
            for entry in extract.entries:
                entry_url = entry.url or entry.webpage_url
                if not entry_url:
                    continue
                track = await self.resolve(entry_url)
                if track:
                    tracks.append(track)

            return tracks
        except TimeoutError:
            logger.error(
                "yt-dlp playlist extraction timed out after %ds for %s", EXTRACT_TIMEOUT, url
            )
            return []
        except Exception:
            logger.exception("Playlist extraction failed for %s", url)
            return []

    async def preview_playlist(
        self,
        url: HttpUrlStr,
        *,
        start: PlaylistStartIndex = 1,
        count: PlaylistImportCount = PlaylistConstants.EXTERNAL_PLAYLIST_DEFAULT_COUNT,
    ) -> PlaylistPreview:
        try:
            async with asyncio.timeout(EXTRACT_TIMEOUT):
                extract = await asyncio.to_thread(
                    self._extract_playlist_sync, url, start=start, count=count
                )

            entries: list[PlaylistEntry] = []
            for entry in extract.entries:
                entry_url = entry.url or entry.webpage_url
                if not entry_url:
                    continue
                entries.append(
                    PlaylistEntry(
                        title=entry.title,
                        url=entry_url,
                        duration_seconds=entry.duration,
                    )
                )
            title = (extract.title or "").strip() or None
            return PlaylistPreview(entries=entries, title=title)
        except TimeoutError:
            logger.error("yt-dlp playlist preview timed out after %ds for %s", EXTRACT_TIMEOUT, url)
            return PlaylistPreview(entries=[], title=None)
        except Exception:
            logger.exception("Playlist preview failed for %s", url)
            return PlaylistPreview(entries=[], title=None)

    def is_url(self, query: NonEmptyStr) -> bool:
        return any(pattern.search(query) for pattern in URL_PATTERNS)

    def is_playlist(self, url: HttpUrlStr) -> bool:
        return any(pattern.search(url) for pattern in PLAYLIST_PATTERNS)
