"""Soulseek through slskd: the connection, search, a folder, downloading, the downloads list.

A folder ``path`` and a file ``name`` are slskd's own text, split at the last
backslash of the peer's full filename; a download sends ``folder + "\\" + name``
back (just ``name`` when the folder is empty), which is that filename exactly.
"""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, Field, StringConstraints

from app.models.find import MAX_QUERY_LENGTH

#: The longest username, folder and file name a request may carry. Roomy caps,
#: not Soulseek's own limits (none is documented).
MAX_USERNAME_LENGTH: Final = 100
MAX_FOLDER_LENGTH: Final = 1024
MAX_NAME_LENGTH: Final = 512
#: The most files one download request may queue.
MAX_DOWNLOAD_FILES: Final = 1000

#: Whether slskd is logged in to Soulseek. ``connecting`` covers both a
#: transition and a connection that is not logged in yet.
SoulseekConnectionStatus = Literal["connected", "connecting", "disconnected"]

#: A transfer's state, worded from slskd's flags. ``queued`` is also every state
#: a newer slskd adds; ``failed`` is any finished state but success or cancel.
SoulseekTransferState = Literal["queued", "downloading", "done", "failed", "cancelled"]

Username = Annotated[str, StringConstraints(min_length=1, max_length=MAX_USERNAME_LENGTH)]
FolderPath = Annotated[str, StringConstraints(max_length=MAX_FOLDER_LENGTH)]


class SoulseekConnection(BaseModel):
    """GET /slskd/connection: whether slskd is connected to Soulseek."""

    status: SoulseekConnectionStatus


class SoulseekFile(BaseModel):
    """One file a person shares. ``length`` is seconds; ``bit_rate`` is kbps.

    Lossless files carry ``bit_depth`` and ``sample_rate``, lossy ones
    ``bit_rate``; each is null when the person's client did not send it.
    """

    name: str
    size: int
    length: int | None
    bit_rate: int | None
    bit_depth: int | None
    sample_rate: int | None
    is_variable_bit_rate: bool | None


class SoulseekFolder(BaseModel):
    """One folder's files, in slskd's order. ``path`` is empty for files outside any folder."""

    path: str
    files: list[SoulseekFile]


class SoulseekPerson(BaseModel):
    """One person who answered, with their files that can be downloaded.

    ``upload_speed`` is bytes per second; ``free_slot`` is whether they can start
    an upload now; ``queue_length`` is how many uploads wait ahead.
    """

    username: str
    upload_speed: int
    free_slot: bool
    queue_length: int
    folders: list[SoulseekFolder]


class SoulseekSearchRequest(BaseModel):
    """POST /find/soulseek body: what to search for, 1 to 200 characters once trimmed.

    A POST, not a GET, so the cross-origin write guard covers it: a search sets
    slskd asking the Soulseek network.
    """

    q: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_QUERY_LENGTH)
    ]


class SoulseekResults(BaseModel):
    """POST /find/soulseek: everyone who answered, in slskd's order.

    Only what Download can send back is listed: a locked file, a negative size,
    and a username, folder or name past the download request's caps are left
    out, and so is anyone left with no files.
    """

    people: list[SoulseekPerson]


class SoulseekFolderRequest(BaseModel):
    """POST /find/soulseek/folder body: whose folder, and which, as a result's ``path``."""

    username: Username
    folder: FolderPath


class SoulseekDownloadFile(BaseModel):
    """One file to download: its folder's ``path``, its ``name`` and ``size`` as listed."""

    folder: FolderPath
    name: Annotated[str, StringConstraints(min_length=1, max_length=MAX_NAME_LENGTH)]
    size: Annotated[int, Field(ge=0)]


class SoulseekDownloadRequest(BaseModel):
    """POST /find/soulseek/downloads body: one person's files, 1 to 1000."""

    username: Username
    files: Annotated[list[SoulseekDownloadFile], Field(min_length=1, max_length=MAX_DOWNLOAD_FILES)]


class SoulseekQueued(BaseModel):
    """POST /find/soulseek/downloads: how many files slskd queued, and how many it did not."""

    queued: int
    failed: int


class SoulseekTransfer(BaseModel):
    """One download. ``percent`` is 0 to 100; ``speed`` is bytes per second.

    ``ended_at`` is when slskd says it ended: an ISO 8601 UTC time with 0 to 7
    fractional digits, so compare it as a time, not as text. Null until slskd
    sets it. ``state`` says whether it is finished: a ``queued`` download waiting
    to be retried keeps the time its last attempt ended.
    """

    id: str
    name: str
    size: int
    state: SoulseekTransferState
    percent: float
    speed: float
    ended_at: str | None


class SoulseekTransferFolder(BaseModel):
    """The downloads from one of a person's folders."""

    path: str
    files: list[SoulseekTransfer]


class SoulseekTransferPerson(BaseModel):
    """The downloads from one person."""

    username: str
    folders: list[SoulseekTransferFolder]


class SoulseekDownloads(BaseModel):
    """GET /find/soulseek/downloads: slskd's downloads, in its order.

    ``active`` is true while any file is ``queued`` or ``downloading``; the page
    asks again only while it is.
    """

    people: list[SoulseekTransferPerson]
    active: bool
