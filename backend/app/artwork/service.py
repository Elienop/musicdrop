"""Artist-image orchestrator — the single entry point for callers.

``get_artist_image(name)`` resolution order:

1. **disabled?** -> ``None`` (no I/O at all).
2. **cache**: override -> serve; positive -> serve; unexpired negative -> ``None``.
3. **resolve** via the source, under the rate limiter (paces the first-load
   burst):
   * success -> store positive + serve;
   * confirmed no-match (``None``) -> store negative with the LONG TTL + ``None``;
   * :class:`TransientSourceError` -> store negative with the SHORT TTL + ``None``.

Splitting the TTL means a Deezer blip (429/timeout/malformed body/bad download)
only benches an artist for minutes, while a genuine no-match is honored for days.
Each artist costs at most one network resolution until its marker expires.
"""

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

import httpx
from fastapi.concurrency import run_in_threadpool

from app.activity.reasons import wrapped_reason
from app.artwork.cache import NEGATIVE, ArtistImageCache, CachedImage
from app.artwork.rate_limit import TokenBucketLimiter
from app.artwork.source import ArtistImageSource, TransientSourceError


@dataclass(frozen=True)
class ImageMiss:
    """Why :meth:`ArtistImageService.look_up` has no image. By default: nothing found."""

    #: False when a miss cached earlier was still fresh, so no source was asked. The
    #: marker does not say whether that miss was a no-match or a source error.
    asked: bool = True
    #: Set when a source did not answer, so "nothing found" is not known.
    error: str | None = None


class ArtistImageService:
    def __init__(
        self,
        *,
        source: ArtistImageSource,
        cache: ArtistImageCache,
        limiter: TokenBucketLimiter,
        is_enabled: Callable[[], bool],
        negative_ttl_seconds: float,
        transient_ttl_seconds: float,
    ) -> None:
        self._source = source
        self._cache = cache
        self._limiter = limiter
        self._is_enabled = is_enabled
        self._negative_ttl_seconds = negative_ttl_seconds
        self._transient_ttl_seconds = transient_ttl_seconds

    def is_enabled(self) -> bool:
        """Whether artist-image fetching is on right now (the image toggle OR
        the write-to-library toggle -- see main.py's composition).

        Read live, never cached: the predicate is injected and both toggles flip
        at runtime.
        """
        return self._is_enabled()

    def limiter_slot(self) -> AbstractAsyncContextManager[None]:
        """This service's OWN outbound rate/concurrency slot, for callers that
        resolve a source directly (the manual per-source fetch).

        Handing back ``self._limiter``'s slot -- rather than building a second
        limiter -- is what keeps the ceiling a ceiling: a private bucket would
        cap manual fetches on their own while doubling the real outbound rate
        against fanart.tv / Spotify / Deezer, the way the artist-art backfill
        daemon's separate instance already does.
        """
        return self._limiter.slot()

    async def get_artist_image(
        self, name: str, *, get_mbid: Callable[[], str | None] | None = None
    ) -> tuple[bytes, str] | None:
        """The image, or ``None`` for every kind of miss and when fetching is off."""
        if not self._is_enabled():
            return None
        found = await self.look_up(name, get_mbid=get_mbid)
        return None if isinstance(found, ImageMiss) else found

    async def look_up(
        self, name: str, *, get_mbid: Callable[[], str | None] | None = None
    ) -> tuple[bytes, str] | ImageMiss:
        """:meth:`get_artist_image` for a caller that reports WHY there is no image.

        Does not ask :meth:`is_enabled`: the caller has its own gate.
        """
        # The cache read is a blocking disk read (up to 10 MB); offload it so a
        # cache hit never stalls the event loop. The network resolve below stays
        # on the loop (it is already async).
        cached = await run_in_threadpool(self._cache.get, name)
        if isinstance(cached, CachedImage):
            return (cached.data, cached.content_type)
        if cached is NEGATIVE:
            return ImageMiss(asked=False)

        # Cache miss: resolve the MBID lazily (only now), then resolve under the
        # limiter. get_mbid runs a synchronous beets query, so offload it too.
        mbid = await run_in_threadpool(get_mbid) if get_mbid is not None else None
        try:
            async with self._limiter.slot():
                resolved = await self._source.resolve(name, mbid=mbid)
        except TransientSourceError as exc:
            self._cache.store_negative(name, ttl_seconds=self._transient_ttl_seconds)
            # Our own words, unless a request failed: then ``exc`` quotes the client's.
            cause = exc.__cause__
            return ImageMiss(
                error=wrapped_reason(exc, cause) if isinstance(cause, httpx.HTTPError) else str(exc)
            )

        if resolved is None:
            self._cache.store_negative(name, ttl_seconds=self._negative_ttl_seconds)
            return ImageMiss()

        self._cache.store_positive(name, resolved.data, resolved.content_type)
        return (resolved.data, resolved.content_type)
