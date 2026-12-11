"""Which tracks yubal has started in the download it is on, read from its log.

yubal keeps no per-track list on a job; its log is the only place one exists
(spec ``2026-12-10-find-download-tracks.md``). The log is one shared buffer
with no job id, so a download is found by its link: yubal writes
``URL: <the job's url>`` as each download begins (v0.10.0
``yubal/services/playlist_download_service.py:182``), and runs one download at
a time. Line numbers below are yubal v0.10.0's.

Pure: no I/O. The service reads the log and decides whether to call this.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from app.models.yubal import YubalLive, YubalLiveTrack, YubalTrackOutcome
from app.yubal.client import LogEntry

_URL_PREFIX: Final = "URL: "

#: The ``status`` of the line yubal writes when a track's file is on disk:
#: ``success`` after a download (``yubal/services/download_service.py:536-540``),
#: ``skipped`` when the file was already there (``:511-516``). A track that
#: failed writes no such line (``:500-506``, ``:548-555``).
_FILE_OUTCOMES: Final[dict[str, YubalTrackOutcome]] = {
    "success": "downloaded",
    "skipped": "already_there",
}


def _this_download(entries: Sequence[LogEntry], url: str) -> Sequence[LogEntry] | None:
    """The entries after the last ``URL:`` line, if that line is ``url``'s.

    Anchored on the URL line, not on a header: "Failed Downloads (n tracks)"
    is a header too (``playlist_download_service.py:433``).
    """
    for index in range(len(entries) - 1, -1, -1):
        message = entries[index].message
        if message.startswith(_URL_PREFIX):
            return entries[index + 1 :] if message == _URL_PREFIX + url else None
    return None


def _end_open_track(tracks: list[YubalLiveTrack], outcome: YubalTrackOutcome) -> None:
    if tracks and tracks[-1].outcome is None:
        tracks[-1].outcome = outcome


def _file_outcome(entry: LogEntry) -> YubalTrackOutcome | None:
    # A cover or m3u line has a path but no status (``services/artifacts.py:194-198,
    # 271-275``), so the lookup on its missing status drops it. The closing
    # "Album download complete" is a status with no path
    # (``playlist_download_service.py:242``).
    if entry.file_path is None:
        return None
    return _FILE_OUTCOMES.get(entry.status or "")


def live_tracks(entries: Sequence[LogEntry], url: str) -> YubalLive | None:
    """The tracks yubal has started for ``url``'s download; None if the log cannot say.

    A track starts at its ``track_download`` line (``download_service.py:457-468``)
    and ends at its file line. One that reaches the next track's start, or a
    stats line, with no file line failed. The last one started with neither
    after it is the one yubal is on.

    Any stats line will do: the only one that can follow a track's start is
    "Downloads complete" (``playlist_download_service.py:411-423``). The
    extractor's own (``extractor.py:356-370``) is written while extracting,
    which ends before the first track starts (``playlist_download_service.py:190-211``).
    """
    download = _this_download(entries, url)
    if download is None:
        return None
    total: int | None = None
    tracks: list[YubalLiveTrack] = []
    for entry in download:
        if entry.event_type == "track_download":
            if entry.track_title is None:
                # yubal always names the track; without it the walk cannot be trusted.
                return None
            _end_open_track(tracks, "failed")
            tracks.append(
                YubalLiveTrack(title=entry.track_title, artist=entry.track_artist, outcome=None)
            )
            total = entry.total
        elif entry.entry_type == "stats":
            _end_open_track(tracks, "failed")
        elif (outcome := _file_outcome(entry)) is not None:
            _end_open_track(tracks, outcome)
    return YubalLive(total=total, tracks=tracks)
