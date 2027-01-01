import asyncio
import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.import_jobs.fakes import FakeImportRunner
from app.import_jobs.registry import ImportJobRegistry, reset_registry
from app.import_jobs.runner import InLibraryCopyError
from app.main import app
from app.models.import_api import (
    ActiveImportStatus,
    ImportAlbumStatus,
    ImportAlbumSummary,
    ImportJobState,
    ImportPhase,
    ImportProgress,
    StartImportRequest,
    StartImportResponse,
)
from app.models.import_models import (
    AlbumChange,
    AlbumOutcome,
    AlbumOutcomeStatus,
    Candidate,
    ParkedAlbum,
    Recommendation,
)


def test_import_phase_values() -> None:
    assert [p.value for p in ImportPhase] == [
        "scanning",
        "reviewing",
        "applying",
        "done",
        "failed",
    ]


def test_album_status_values() -> None:
    assert [s.value for s in ImportAlbumStatus] == [
        "needs_review",
        "needs_dup_resolution",
        "decided",
        "applied",
        "skipped",
    ]


def test_start_request_defaults_options_to_none() -> None:
    req = StartImportRequest(path="/music/incoming")
    assert req.path == "/music/incoming"
    assert req.options is None


def test_start_request_accepts_typed_options() -> None:
    from app.models.import_models import ImportOptions

    req = StartImportRequest.model_validate(
        {"path": "/m", "options": {"operation": "move", "unattended": True}}
    )
    assert isinstance(req.options, ImportOptions)
    assert req.options.operation == "move"
    assert req.options.unattended is True


def test_start_response_carries_job_id() -> None:
    resp = StartImportResponse(job_id="abc123")
    assert resp.job_id == "abc123"


def test_job_state_round_trips() -> None:
    state = ImportJobState(
        job_id="j1",
        phase=ImportPhase.reviewing,
        progress=ImportProgress(applied=1, needs_review=1, skipped=0),
        albums=[
            ImportAlbumSummary(
                index=0,
                folder="/music/incoming/Radiohead - OK Computer",
                artist="Radiohead",
                album="OK Computer",
                recommendation=Recommendation.strong,
                confidence=99.0,
                status=ImportAlbumStatus.applied,
            ),
            ImportAlbumSummary(
                index=1,
                folder="/music/incoming/Unknown",
                artist="Radiohead",
                album="OK Computer",
                recommendation=Recommendation.medium,
                confidence=75.5,
                status=ImportAlbumStatus.needs_review,
            ),
        ],
        error=None,
        set_aside=1,
        elapsed_seconds=125,
        awaiting_decision=True,
        stopped=False,
        aborted=False,
    )
    dumped = state.model_dump(mode="json")
    assert dumped["phase"] == "reviewing"
    assert dumped["progress"] == {
        "applied": 1,
        "needs_review": 1,
        "skipped": 0,
        "not_landed": 0,
        "already_known": 0,
    }
    assert dumped["albums"][0]["did_not_land"] is False  # defaulted
    assert dumped["albums"][0]["status"] == "applied"
    assert dumped["albums"][1]["status"] == "needs_review"
    assert dumped["error"] is None
    assert dumped["origin"] == "manual"  # defaulted
    assert dumped["set_aside"] == 1
    # Required, never optional: the import page always has a number to show.
    assert dumped["elapsed_seconds"] == 125
    # Both stop flags are required too: the done panel reads them together.
    assert (dumped["stopped"], dumped["aborted"]) == (False, False)
    without_elapsed = {k: v for k, v in dumped.items() if k != "elapsed_seconds"}
    with pytest.raises(ValidationError):
        ImportJobState.model_validate(without_elapsed)
    # Required too: "is a person being waited on" has no safe default — a
    # defaulted False would silently report every job as unblocked.
    assert dumped["awaiting_decision"] is True
    without_flag = {k: v for k, v in dumped.items() if k != "awaiting_decision"}
    with pytest.raises(ValidationError):
        ImportJobState.model_validate(without_flag)


def test_active_status_defaults_origin_manual() -> None:
    # origin + needs_review_count must be optional/defaulted so the FE
    # {active:false} fallback (no job) type-checks against the same model.
    s = ActiveImportStatus(active=False)
    assert s.origin == "manual"
    assert s.needs_review_count == 0


def test_job_state_exposes_origin_and_set_aside() -> None:
    # Drive the REAL drain path: a job whose bridge holds one needs_review and
    # one needs_dup_resolution outcome -> set_aside counts both (2). origin is
    # carried off the job (defaults manual).
    from app.beets.import_session import ImportBridge
    from app.import_jobs.registry import ImportJob, ImportJobRegistry

    reg = ImportJobRegistry()
    job = ImportJob(id="set-aside-job", bridge=ImportBridge())
    reg._job = job  # white-box: install the job in the single slot for state()
    job.bridge.note_outcome(
        AlbumOutcome(
            album_index=0,
            folder="/in/0",
            artist="A",
            album="X",
            recommendation=Recommendation.medium,
            confidence=50.0,
            status=AlbumOutcomeStatus.needs_review,
        )
    )
    job.bridge.note_outcome(
        AlbumOutcome(
            album_index=1,
            folder="/in/1",
            artist="A",
            album="Y",
            recommendation=Recommendation.strong,
            confidence=0.0,
            status=AlbumOutcomeStatus.needs_dup_resolution,
        )
    )

    state = reg.state("set-aside-job")
    assert state.origin == "manual"
    assert state.set_aside == 2  # needs_review + needs_dup_resolution


def test_import_options_sweep_defaults_false_and_parses() -> None:
    from app.models.import_models import ImportOptions

    assert ImportOptions().sweep is False
    req = StartImportRequest.model_validate({"path": "/library", "options": {"sweep": True}})
    assert req.options is not None
    assert req.options.sweep is True
    assert req.options.unattended is False  # the session ORs sweep in; no contract mutation


def test_sweep_status_defaults() -> None:
    from app.models.import_api import SweepStatus

    s = SweepStatus()
    assert (s.processed, s.auto_applied, s.banked, s.skipped_known) == (0, 0, 0, 0)
    assert s.current_folder is None
    assert s.stopped is False


def test_job_state_sweep_block_round_trips() -> None:
    from app.models.import_api import SweepStatus

    state = ImportJobState(
        job_id="s1",
        phase=ImportPhase.done,
        progress=ImportProgress(applied=0, needs_review=0, skipped=0),
        albums=[],
        error=None,
        origin="sweep",
        set_aside=0,
        elapsed_seconds=0,
        awaiting_decision=False,
        stopped=False,
        aborted=False,
        sweep=SweepStatus(processed=3, auto_applied=2, banked=1, current_folder="/library/x"),
    )
    dumped = state.model_dump(mode="json")
    assert dumped["origin"] == "sweep"
    assert dumped["sweep"]["processed"] == 3
    assert dumped["sweep"]["stopped"] is False
    # Non-sweep jobs default the block to None (existing constructors unchanged).
    assert (
        ImportJobState.model_validate({**dumped, "origin": "manual", "sweep": None}).sweep is None
    )


def test_active_status_sweep_block_defaults_none() -> None:
    assert ActiveImportStatus(active=False).sweep is None


def test_start_import_blank_path_is_422() -> None:
    # An all-whitespace path fails validation (strip + min_length=1) -> 422.
    resp = TestClient(app).post("/api/import", json={"path": "   "})
    assert resp.status_code in (400, 422)


def test_start_import_409_while_library_op_holds_swap_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A held beets_swap_lock (config Apply / duplicate resolve in flight) refuses
    a new import — closing the import-start direction of the strictly-serial
    invariant so two threads never mutate beets at once.
    """
    reset_registry(runner=FakeImportRunner(parked=[]))

    class _LockedLock:
        def locked(self) -> bool:
            return True

    monkeypatch.setattr(app.state, "beets_swap_lock", _LockedLock(), raising=False)
    resp = TestClient(app).post("/api/import", json={"path": "/music/incoming"})
    assert resp.status_code == 409
    assert "library operation" in resp.json()["detail"].lower()


def test_start_import_in_library_copy_is_422() -> None:
    runner = FakeImportRunner()
    runner.validate_error = InLibraryCopyError(
        "This folder is inside your music library; a copy-import would "
        "duplicate its files. Choose move instead."
    )
    reset_registry(runner=runner)
    response = TestClient(app).post(
        "/api/import",
        json={"path": "/library/Artist", "options": {"operation": "copy"}},
    )
    assert response.status_code == 422
    assert "inside your music library" in response.json()["detail"]


def test_get_unknown_job_is_404() -> None:
    resp = TestClient(app).get("/api/import/does-not-exist")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Import job not found"


def _api_candidate(rec: Recommendation, *, confidence: float = 75.5) -> Candidate:
    after = AlbumChange(
        artist="Radiohead",
        album="OK Computer",
        year=1997,
        label="Parlophone",
        country="GB",
        media="CD",
    )
    before = AlbumChange(
        artist="Radiohead", album="OK Computr", year=None, label=None, country=None, media=None
    )
    return Candidate(
        confidence=confidence,
        recommendation=rec,
        data_source="MusicBrainz",
        data_url="https://mb/a1",
        cover_after_url="https://coverartarchive.org/release/a1/front-500",
        has_current_art=False,
        changed_fields=["album"],
        album_before=before,
        album_after=after,
        tracks=[],
        missing=[],
        unmatched=[],
        options=[],
    )


def _api_parked(index: int, rec: Recommendation, *, confidence: float = 75.5) -> ParkedAlbum:
    return ParkedAlbum(
        album_index=index,
        folder=f"/music/incoming/album{index}",
        candidate=_api_candidate(rec, confidence=confidence),
    )


def _api_applied(index: int) -> AlbumOutcome:
    return AlbumOutcome(
        album_index=index,
        folder=f"/music/incoming/album{index}",
        artist="Radiohead",
        album="OK Computer",
        recommendation=Recommendation.strong,
        confidence=99.0,
        status=AlbumOutcomeStatus.applied,
    )


def _client_with_fake(
    parked: list[ParkedAlbum] | None = None,
    applied: list[AlbumOutcome] | None = None,
    fail_with: str | None = None,
) -> TestClient:
    reset_registry(runner=FakeImportRunner(parked=parked, applied=applied, fail_with=fail_with))
    return TestClient(app)


def _poll(client: TestClient, job_id: str, predicate, attempts: int = 200):  # type: ignore[no-untyped-def]  # test-local poll: predicate is an inline lambda
    for _ in range(attempts):
        state = client.get(f"/api/import/{job_id}").json()
        if predicate(state):
            return state
        time.sleep(0.01)
    return client.get(f"/api/import/{job_id}").json()


def _poll_candidate(client: TestClient, job_id: str, index: int, attempts: int = 200):  # type: ignore[no-untyped-def]  # test-local poll
    """Wait for the parked candidate at ``index`` to be retrievable (HTTP 200).

    The ``needs_review`` outcome is drained onto the feed slightly before the
    candidate itself is parked (``registry._drain_locked`` drains outcomes, then
    parked albums), so polling the feed for the album's presence does NOT
    guarantee the candidate endpoint is ready — there is a sub-millisecond window
    where the feed shows the album but ``row.parked`` is still ``None`` (-> 404).
    Poll the actual endpoint to remove that race.
    """
    url = f"/api/import/{job_id}/albums/{index}"
    for _ in range(attempts):
        resp = client.get(url)
        if resp.status_code == 200:
            return resp
        time.sleep(0.01)
    return client.get(url)


def test_parked_candidate_bypassing_the_clamp_500s_not_invalid_json() -> None:
    """A non-finite confidence reaching the WIRE must fail loud, via the REAL path.

    The guard is the reverse-direction pin: the app names a
    ``default_response_class`` (SurrogateSafeJSONResponse), so Starlette renders
    with ``allow_nan=False`` and a NaN candidate 500s rather than writing a bare
    NaN token (stock FastAPI would null the value and false-pass a test that
    only checks the model dump). Therefore the clamp belongs at the producer
    (``_confidence``) and the read heal in the bank store — never at a
    permissive sink. ``raise_server_exceptions=False`` keeps the failure as the
    500 the wire would see under uvicorn.
    """
    nan_parked = _api_parked(0, Recommendation.medium, confidence=float("nan"))
    reset_registry(runner=FakeImportRunner(parked=[nan_parked]))
    client = TestClient(app, raise_server_exceptions=False)
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    url = f"/api/import/{job_id}/albums/0"
    resp = None
    for _ in range(200):
        resp = client.get(url)  # 404 = not parked yet; 500 = parked, render refused
        if resp.status_code != 404:
            break
        time.sleep(0.01)
    assert resp is not None
    assert resp.status_code == 500
    assert "NaN" not in resp.text


def test_clamped_zero_confidence_renders_over_the_real_response_path() -> None:
    """The producer's clamp value (0.0) renders cleanly through the same path."""
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium, confidence=0.0)])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    resp = _poll_candidate(client, job_id, 0)
    assert resp.status_code == 200
    assert resp.json()["confidence"] == 0.0


def test_start_returns_202_and_job_id() -> None:
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium)])
    resp = client.post("/api/import", json={"path": "/music/incoming"})
    assert resp.status_code == 202
    assert resp.json()["job_id"]


def test_active_probe_false_when_no_job() -> None:
    # Fresh registry with no started job: inactive, and no resume target.
    reset_registry(runner=FakeImportRunner(parked=[]))
    client = TestClient(app)
    resp = client.get("/api/imports/active")
    assert resp.status_code == 200
    # Idle: defaulted origin/needs_review_count keep the {active:false} shape stable.
    assert resp.json() == {
        "active": False,
        "job_id": None,
        "origin": "manual",
        "needs_review_count": 0,
        "sweep": None,
        "last_sweep": None,
    }


def test_active_probe_true_while_import_runs() -> None:
    # An import parked at index 0 (reviewing phase) is active per the registry's
    # _ACTIVE_PHASES set — the Apply button must be gated until it ends, and the
    # probe must carry the job_id so the import Start screen can offer Resume.
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium)])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    resp = client.get("/api/imports/active")
    assert resp.status_code == 200
    body = resp.json()
    assert body["active"] is True
    assert body["job_id"] == job_id
    assert body["origin"] == "manual"
    # needs_review_count is the live set-aside tally; present + non-negative (its
    # exact value races the worker thread emitting the parked album's outcome).
    assert body["needs_review_count"] >= 0


def test_second_concurrent_import_is_409() -> None:
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium)])
    first = client.post("/api/import", json={"path": "/music/incoming"})
    assert first.status_code == 202
    second = client.post("/api/import", json={"path": "/music/other"})
    assert second.status_code == 409


def test_feed_shows_applied_then_the_current_needs_review() -> None:
    # Index 0 auto-applies and its landing id arrives (it lands -> imported);
    # index 1 is parked for review.
    client = _client_with_fake(
        applied=[_api_applied(0), _api_applied(0).model_copy(update={"album_id": 5})],
        parked=[_api_parked(1, Recommendation.medium)],
    )
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    state = _poll(client, job_id, lambda s: len(s["albums"]) == 2)
    assert state["phase"] == "reviewing"
    by_index = {a["index"]: a for a in state["albums"]}
    assert by_index[0]["status"] == "applied"
    assert by_index[1]["status"] == "needs_review"
    assert by_index[1]["album"] == "OK Computer"
    assert state["progress"] == {
        "applied": 1,
        "needs_review": 1,
        "skipped": 0,
        "not_landed": 0,
        "already_known": 0,
    }


def test_get_album_returns_full_candidate() -> None:
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium)])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    _poll(client, job_id, lambda s: len(s["albums"]) == 1)
    resp = _poll_candidate(client, job_id, 0)  # wait for the parked candidate, not feed presence
    assert resp.status_code == 200
    body = resp.json()
    assert body["album_after"]["album"] == "OK Computer"
    assert body["album_before"]["album"] == "OK Computr"
    assert body["data_url"] == "https://mb/a1"
    assert body["changed_fields"] == ["album"]


def test_get_album_unknown_index_is_404() -> None:
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium)])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    _poll(client, job_id, lambda s: len(s["albums"]) == 1)
    assert client.get(f"/api/import/{job_id}/albums/99").status_code == 404


def test_choice_apply_drives_job_to_done_with_truthful_counts() -> None:
    # Index 0 auto-applies and lands (its follow-up id arrives -> imported);
    # index 1 is decided apply but no landing id ever comes (the fake models a
    # decision beets never task.add'd) -> it did not land.
    client = _client_with_fake(
        applied=[_api_applied(0), _api_applied(0).model_copy(update={"album_id": 4})],
        parked=[_api_parked(1, Recommendation.medium)],
    )
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    _poll(client, job_id, lambda s: len(s["albums"]) == 2)
    _poll_candidate(client, job_id, 1)

    resp = client.post(
        f"/api/import/{job_id}/albums/1/choice", json={"action": "apply", "candidate_index": None}
    )
    assert resp.status_code == 204

    state = _poll(client, job_id, lambda s: s["phase"] == "done")
    assert state["phase"] == "done"
    by_index = {a["index"]: a for a in state["albums"]}
    assert by_index[0]["status"] == "applied"
    assert by_index[0]["did_not_land"] is False
    assert by_index[1]["status"] == "decided"
    assert by_index[1]["did_not_land"] is True
    assert state["progress"]["applied"] == 1
    assert state["progress"]["skipped"] == 0
    assert state["progress"]["not_landed"] == 1


def test_choice_unknown_index_is_404() -> None:
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium)])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    _poll(client, job_id, lambda s: len(s["albums"]) == 1)
    resp = client.post(f"/api/import/{job_id}/albums/99/choice", json={"action": "skip"})
    assert resp.status_code == 404


def test_second_choice_after_advance_is_404() -> None:
    # Once the worker consumes the first reply, ImportBridge.park POPS the slot,
    # so a second push_choice for that index raises KeyError -> 404. (A true 409
    # needs two pushes RACING the same unconsumed slot — not reachable over
    # sequential HTTP; the 409 mapping is unit-tested in the registry.)
    client = _client_with_fake(
        parked=[_api_parked(0, Recommendation.medium), _api_parked(1, Recommendation.low)]
    )
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    _poll(client, job_id, lambda s: any(a["index"] == 0 for a in s["albums"]))
    _poll_candidate(client, job_id, 0)
    first = client.post(f"/api/import/{job_id}/albums/0/choice", json={"action": "skip"})
    assert first.status_code == 204
    _poll(client, job_id, lambda s: any(a["index"] == 1 for a in s["albums"]))
    second = client.post(f"/api/import/{job_id}/albums/0/choice", json={"action": "skip"})
    assert second.status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "action", "not_found", "taken"),
    [
        (
            "record_choice",
            "choice",
            "skip",
            "Import album not found",
            "A choice was already submitted",
        ),
        (
            "record_duplicate_decision",
            "duplicate",
            "skip_new",
            "No duplicate to resolve",
            "A decision was already submitted",
        ),
    ],
)
def test_an_answer_is_recorded_off_the_event_loop(
    method: str,
    path: str,
    action: str,
    not_found: str,
    taken: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It writes to the activity history, and a slow disk would hold up every route.

    Asked of the recorded call itself: a loop runs in its thread, or none does.
    """
    on_loop: list[bool] = []
    raises: list[Exception] = []

    def record(_registry: ImportJobRegistry, job_id: str, index: int, _answer: object) -> None:
        assert (job_id, index) == ("a-job", 3)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)
        if raises:
            raise raises[0]

    monkeypatch.setattr(ImportJobRegistry, method, record)
    client = _client_with_fake()

    def answer() -> tuple[int, object]:
        sent = client.post(f"/api/import/a-job/albums/3/{path}", json={"action": action})
        return sent.status_code, sent.json() if sent.content else None

    assert answer() == (204, None)
    raises[:] = [KeyError(3)]
    assert answer() == (404, {"detail": not_found})
    raises[:] = [RuntimeError("choice already submitted")]
    assert answer() == (409, {"detail": taken})
    assert on_loop == [False, False, False]


def test_worker_crash_marks_failed_never_500() -> None:
    client = _client_with_fake(fail_with="lookup exploded")
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    state = _poll(client, job_id, lambda s: s["phase"] == "failed")
    assert state["phase"] == "failed"
    assert state["error"] == "lookup exploded"


def test_feed_row_carries_album_id_when_present() -> None:
    follow_up = _api_applied(0).model_copy(update={"album_id": 7})
    client = _client_with_fake(applied=[_api_applied(0), follow_up])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    state = _poll(client, job_id, lambda s: s["phase"] == "done")
    assert state["albums"][0]["album_id"] == 7


def test_feed_row_album_id_defaults_to_null() -> None:
    client = _client_with_fake(applied=[_api_applied(0)])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    state = _poll(client, job_id, lambda s: s["phase"] == "done")
    assert state["albums"][0]["album_id"] is None


def test_stop_unknown_job_is_404() -> None:
    reset_registry(runner=FakeImportRunner())
    resp = TestClient(app).post("/api/import/does-not-exist/stop")
    assert resp.status_code == 404


def test_stop_ends_a_manual_run_parked_on_a_question() -> None:
    """The owner's case over the wire: a manual run parked on the match question
    is ended by one POST. Its predecessor refused every job that was not a sweep.
    """
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium)])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    live = _poll(client, job_id, lambda s: s["awaiting_decision"] is True)
    # The control for the two stop flags below, on the same wire read.
    assert (live["stopped"], live["aborted"]) == (False, False)

    assert client.post(f"/api/import/{job_id}/stop").status_code == 204

    state = _poll(client, job_id, lambda s: s["phase"] in ("done", "failed"))
    # done, not failed: a stop is beets' clean abort. (_poll returns the last
    # state it saw rather than raising, so the phase is asserted here.)
    assert (state["phase"], state["error"]) == ("done", None)
    # Accepted AND delivered: this stop reached a parked worker, so the done
    # panel may say the rest stayed in the folder.
    assert (state["stopped"], state["aborted"]) == (True, True)
    assert state["awaiting_decision"] is False
    assert state["albums"][0]["status"] == "needs_review"  # not decided, not imported
    assert state["set_aside"] == 1
    assert client.get("/api/imports/active").json()["active"] is False
    # A choice submitted from a tab that had not noticed reads as "already over".
    late = client.post(f"/api/import/{job_id}/albums/0/choice", json={"action": "skip"})
    assert late.status_code == 404


def test_repeating_a_stop_on_an_active_job_is_204() -> None:
    # White-box: an active job with no worker racing it to done, so the second
    # call is observably made while the job is still active.
    from app.beets.import_session import ImportBridge
    from app.import_jobs.registry import ImportJob

    reg = reset_registry(runner=FakeImportRunner())
    reg._job = ImportJob(id="live", bridge=ImportBridge(), phase=ImportPhase.reviewing)
    client = TestClient(app)
    assert client.post("/api/import/live/stop").status_code == 204
    assert client.post("/api/import/live/stop").status_code == 204


def test_stop_on_a_finished_job_is_409() -> None:
    reset_registry(runner=FakeImportRunner())  # nothing canned: finishes at once
    client = TestClient(app)
    job_id = client.post(
        "/api/import", json={"path": "/library", "options": {"sweep": True}}
    ).json()["job_id"]
    _poll(client, job_id, lambda s: s["phase"] == "done")
    resp = client.post(f"/api/import/{job_id}/stop")
    assert resp.status_code == 409
    # The fixed literal the responses= block declares, not str(exc): the pattern
    # would publish whatever the next raise under request_stop says.
    assert resp.json()["detail"] == "That import is no longer running."


def test_sweep_start_stop_and_finish_flow() -> None:
    # The fake parks its album, which keeps the worker blocked - a stable
    # window to observe the active sweep before it is stopped. A real sweep
    # banks instead of parking, so only the fake has a worker here for the stop
    # to release; the wire shape either way is the one asserted below.
    runner = FakeImportRunner(parked=[_api_parked(0, Recommendation.medium)])
    reset_registry(runner=runner)
    client = TestClient(app)

    resp = client.post("/api/import", json={"path": "/library", "options": {"sweep": True}})
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    assert runner.received_options is not None
    assert runner.received_options.sweep is True

    state = _poll(client, job_id, lambda s: (s.get("sweep") or {}).get("banked", 0) >= 1)
    assert state["origin"] == "sweep"
    assert state["albums"] == []  # counters, never the O(n) feed
    assert state["sweep"]["processed"] == 1

    probe = client.get("/api/imports/active").json()
    assert probe["active"] is True
    assert probe["origin"] == "sweep"
    assert probe["sweep"] is not None

    assert client.post(f"/api/import/{job_id}/stop").status_code == 204

    state = _poll(client, job_id, lambda s: s["phase"] == "done")
    # The stop survives the finish, and the structured field is the only place
    # it is carried: the wire once repeated it in a summary string, which the UI
    # then rendered under a heading that already said it.
    assert state["sweep"]["stopped"] is True
    assert state["stopped"] is True
    assert "summary" not in state


def test_active_status_last_sweep_defaults_none() -> None:
    assert ActiveImportStatus(active=False).last_sweep is None


def test_active_status_carries_last_sweep_recap_when_done() -> None:
    # A DONE sweep still holds the single slot — the idle probe carries its
    # recap so the Review page can show "Sweep finished" after the live
    # banner dies. stopped passes through (a paused sweep ends phase=done).
    from app.beets.import_session import ImportBridge
    from app.import_jobs.registry import ImportJob, ImportJobRegistry
    from app.models.import_api import SweepStatus

    reg = ImportJobRegistry()
    reg._job = ImportJob(
        id="s-done",
        bridge=ImportBridge(),
        phase=ImportPhase.done,
        origin="sweep",
        sweep=SweepStatus(processed=12, auto_applied=9, banked=3, skipped_known=2, stopped=True),
    )
    s = reg.active_status()
    assert s.active is False
    assert s.job_id is None
    assert s.last_sweep is not None
    assert s.last_sweep.job_id == "s-done"
    assert (
        s.last_sweep.processed,
        s.last_sweep.auto_applied,
        s.last_sweep.banked,
        s.last_sweep.skipped_known,
        s.last_sweep.stopped,
    ) == (12, 9, 3, 2, True)


def test_active_status_last_sweep_none_while_sweep_runs() -> None:
    from app.beets.import_session import ImportBridge
    from app.import_jobs.registry import ImportJob, ImportJobRegistry
    from app.models.import_api import SweepStatus

    reg = ImportJobRegistry()
    reg._job = ImportJob(
        id="s-run",
        bridge=ImportBridge(),
        phase=ImportPhase.scanning,
        origin="sweep",
        sweep=SweepStatus(),
    )
    s = reg.active_status()
    assert s.active is True
    assert s.last_sweep is None


def test_active_status_last_sweep_none_for_manual_done_and_failed_sweep() -> None:
    from app.beets.import_session import ImportBridge
    from app.import_jobs.registry import ImportJob, ImportJobRegistry
    from app.models.import_api import SweepStatus

    reg = ImportJobRegistry()
    # A finished MANUAL job leaves no sweep recap…
    reg._job = ImportJob(id="m1", bridge=ImportBridge(), phase=ImportPhase.done, origin="manual")
    assert reg.active_status().last_sweep is None
    # …and a FAILED sweep surfaces nothing (spec: done only).
    reg._job = ImportJob(
        id="s-fail",
        bridge=ImportBridge(),
        phase=ImportPhase.failed,
        origin="sweep",
        sweep=SweepStatus(processed=2),
    )
    assert reg.active_status().last_sweep is None


# --- the per-run incremental override on the wire ----------------------------


def test_sweep_plus_incremental_is_refused_as_a_422() -> None:
    """A sweep sets both of beets' history keys itself (incremental on,
    incremental_skip_later off), so a request carrying its own ``incremental``
    is asking for two different things at once. Refused by the request model,
    before a job slot is claimed."""
    client = _client_with_fake()
    resp = client.post(
        "/api/import", json={"path": "/library", "options": {"sweep": True, "incremental": False}}
    )
    assert resp.status_code == 422
    assert "sweep" in resp.text.lower()


def test_sweep_alone_and_incremental_alone_are_both_accepted() -> None:
    """The control for the refusal above: neither field is refused on its own,
    and the override reaches the runner."""
    runner = FakeImportRunner()
    reset_registry(runner=runner)
    client = TestClient(app)

    sweep_only = client.post("/api/import", json={"path": "/library", "options": {"sweep": True}})
    assert sweep_only.status_code == 202
    assert runner.received_options is not None
    assert runner.received_options.incremental is None  # the sweep decides for itself

    runner = FakeImportRunner()
    reset_registry(runner=runner)
    client = TestClient(app)
    override_only = client.post(
        "/api/import", json={"path": "/library", "options": {"incremental": False}}
    )
    assert override_only.status_code == 202
    assert runner.received_options is not None
    assert runner.received_options.incremental is False


def test_import_options_incremental_defaults_to_none() -> None:
    """None is not False: it means "no per-run opinion", which is what lets the
    worker decide from the resolved file operation."""
    from app.models.import_models import ImportOptions

    assert ImportOptions().incremental is None
    req = StartImportRequest.model_validate({"path": "/library", "options": {"incremental": False}})
    assert req.options is not None
    assert req.options.incremental is False


def test_incremental_true_is_refused_as_a_422() -> None:
    """The field admits ``false`` and ``null`` only.

    ``true`` would preempt the hardlink arm and turn beets' history on WITHOUT
    the ``incremental_skip_later`` guard that arm installs — weaker than sending
    nothing, which is what a caller with no opinion sends.
    """
    client = _client_with_fake()
    resp = client.post("/api/import", json={"path": "/library", "options": {"incremental": True}})
    assert resp.status_code == 422


def test_the_job_state_carries_the_posted_folder_and_the_known_count() -> None:
    """Both new fields end to end over the route the Import page polls."""
    client = _client_with_fake(parked=[_api_parked(0, Recommendation.medium)])
    job_id = client.post("/api/import", json={"path": "/music/incoming"}).json()["job_id"]
    state = _poll(client, job_id, lambda s: len(s["albums"]) == 1)
    assert state["path"] == "/music/incoming"
    assert state["progress"]["already_known"] == 0
