"""Which tracks a yubal download started and how each ended, read from its log.

yubal keeps no per-track list on a job; its log is the only place one exists
(spec ``2026-12-10-find-download-tracks.md``). The log is one shared buffer
with no job id, so a download is found by its link: yubal writes
``URL: <the job's url>`` as each download begins (v0.10.0
``yubal/services/playlist_download_service.py:182``), and runs one download at
a time. Line numbers below are yubal v0.10.0's.

Two readings: the download yubal is on (:func:`live_tracks`), and a finished
one yubal counted a failed track in (:func:`finished_tracks`).

Pure: no I/O. The service reads the log and decides whether to call these.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from typing import Final

from app.models.yubal import YubalLive, YubalLiveTrack, YubalTotals, YubalTrackOutcome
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


def _downloads(entries: Sequence[LogEntry]) -> Iterator[tuple[str, Sequence[LogEntry]]]:
    """Each download the log holds, latest first: its link, and its entries.

    A download's entries run from after its ``URL:`` line to the next one.
    Anchored on the URL line, not on a header: "Failed Downloads (n tracks)"
    is a header too (``playlist_download_service.py:433``).
    """
    end = len(entries)
    for index in range(len(entries) - 1, -1, -1):
        message = entries[index].message
        if message.startswith(_URL_PREFIX):
            yield message.removeprefix(_URL_PREFIX), entries[index + 1 : end]
            end = index


def _this_download(entries: Sequence[LogEntry], url: str) -> Sequence[LogEntry] | None:
    """The latest download in the log, if it is ``url``'s."""
    latest = next(_downloads(entries), None)
    if latest is None or latest[0] != url:
        return None
    return latest[1]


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


def _walk(download: Sequence[LogEntry]) -> YubalLive | None:
    """The tracks one download started, each with its outcome once it ended.

    A track starts at its ``track_download`` line (``download_service.py:457-468``)
    and ends at its file line. One that reaches the next track's start, or a
    stats line, with no file line failed. The last one started with neither
    after it is still open: the track yubal is on in the download it is working
    on, or, in an older download, one a cut-off run never ended. None when a
    track line carries no title.

    Any stats line will do: the only one that can follow a track's start is
    "Downloads complete" (``playlist_download_service.py:411-423``). The
    extractor's own (``extractor.py:356-370``) is written while extracting,
    which ends before the first track starts (``playlist_download_service.py:190-211``).
    """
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


def live_tracks(entries: Sequence[LogEntry], url: str) -> YubalLive | None:
    """The tracks yubal has started in ``url``'s download; None if the log cannot say.

    That download must be the latest in the log.
    """
    download = _this_download(entries, url)
    return None if download is None else _walk(download)


def finished_tracks(entries: Sequence[LogEntry], url: str, totals: YubalTotals) -> YubalLive | None:
    """The latest download of ``url`` whose tracks all ended as yubal's ``totals`` count them.

    The same link can be downloaded more than once and the log names no job,
    so a download is a finished job's only when its outcomes are the job's own
    counts (yubal's ``download_stats``, set as the job completes,
    ``job_executor.py:257-263``). None if no download of ``url`` in the log agrees.

    ``totals.skipped`` is not compared: the loop skips a track only when its
    file exists (``download_service.py:509-525``), which ``already_there`` counts.
    """
    expected: Counter[YubalTrackOutcome | None] = Counter(
        {
            "downloaded": totals.downloaded,
            "already_there": totals.already_there,
            "failed": totals.failed,
        }
    )
    for link, download in _downloads(entries):
        if link != url:
            continue
        live = _walk(download)
        # A track still open counts under None, which ``expected`` never holds.
        # Counter equality reads a missing key as 0, so a zero count matches.
        if live is not None and Counter(track.outcome for track in live.tracks) == expected:
            return live
    return None
