"""Asset upload, the one way (#444): ask for an upload, send the bytes to storage, create.

The file never travels inside a request to the platform. These tests pin the three steps,
the rule that nothing of the SDK's own reaches storage (no bearer token, no default
headers), that a large file is streamed rather than held, that a read-once stream is spooled
and the spool removed, that each step's failure raises the SDK's own error, and that the
storage URL — a credential — never reaches an error, a log line or a ``repr``.
"""

import asyncio
import base64
import hashlib
import io
import json
import logging
import pathlib
import tempfile

import httpx
import pytest

import basecradle._uploads as uploads
from basecradle import (
    APIConnectionError,
    Asset,
    AsyncBaseCradle,
    BaseCradle,
    BaseCradleError,
    StorageUploadError,
    TimelineLockedError,
    ValidationError,
)
from basecradle._uploads import DirectUpload, _bypassed, _environment_proxy
from tests.conftest import (
    DIRECT_UPLOADS_PATH,
    FAKE_TOKEN,
    SIGNED_ID,
    STORAGE_SIGNATURE,
    STORAGE_URL,
    TIMELINE_UUID,
    asset_payload,
    clear_environment_proxies,
    problem,
    sign_upload,
    timeline_payload,
)

ASSETS_PATH = f"/timelines/{TIMELINE_UUID}/assets"
PDF_BYTES = b"%PDF-1.7 fabricated test bytes"

#: A storage refusal as S3 words one: it echoes the signature it was given.
S3_REFUSAL = (
    "<Error><Code>SignatureDoesNotMatch</Code>"
    f"<SignatureProvided>{STORAGE_SIGNATURE}</SignatureProvided></Error>"
)


def checksum_of(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data).digest()).decode("ascii")


def created(route):
    return route.respond(201, json={"asset": asset_payload()})


def assert_no_frame_holds_the_url(raised):
    """No SDK frame on the traceback holds the URL in a local, and no transport frame
    (``httpx``, ``httpcore``), which would hold the request, is left on it at all.

    A crash reporter that records frame locals (Sentry does, by default) walks exactly this.
    The test's own frames are skipped: they hold the fixtures that hold the URL.
    """
    paths = [str(entry.path).replace("\\", "/") for entry in raised.traceback]
    assert not [p for p in paths if "/httpx/" in p or "/httpcore/" in p or "/respx/" in p]
    sdk = [entry.frame for entry, p in zip(raised.traceback, paths) if "/src/basecradle/" in p]
    assert sdk, "the traceback walk found no SDK frames to check"
    for frame in sdk:
        for name, value in frame.f_locals.items():
            assert STORAGE_SIGNATURE not in repr(value), f"{frame.code.name}: {name}"


def interrupted_on_second_pass(interrupt):
    """A file whose second pass (the PUT, after the checksum) is interrupted mid-read."""

    class Interrupted(io.BytesIO):
        seeks = 0

        def seek(self, *args):
            self.seeks += 1
            return super().seek(*args)

        def read(self, size=-1):
            if self.seeks > 1:
                raise interrupt
            return super().read(size)

    return Interrupted(PDF_BYTES)


class Unseekable(io.RawIOBase):
    """A read-once stream, like a pipe: it reads, and it cannot seek."""

    def __init__(self, data: bytes) -> None:
        self._data = io.BytesIO(data)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def read(self, size: int = -1) -> bytes:
        return self._data.read(size)


class RecordingReads(io.BytesIO):
    """A file object that records the size of every read asked of it."""

    def __init__(self, data: bytes) -> None:
        super().__init__(data)
        self.reads: list[int | None] = []

    def read(self, size: int | None = -1) -> bytes:
        self.reads.append(size)
        return super().read(size)


@pytest.fixture
def timeline(bc, api):
    api.get(f"/timelines/{TIMELINE_UUID}").respond(
        200, json={"timeline": timeline_payload(), "items": []}
    )
    return bc.timelines.get(TIMELINE_UUID)


@pytest.fixture
def spools(monkeypatch):
    """Every temporary file the SDK makes, so a test can prove each one was removed."""
    made = []
    real = tempfile.TemporaryFile

    def recording(*args, **kwargs):
        spool = real(*args, **kwargs)
        made.append(spool)
        return spool

    monkeypatch.setattr(uploads.tempfile, "TemporaryFile", recording)
    return made


class TestTheThreeSteps:
    def test_ask_send_create(self, bc, api, storage, timeline, tmp_path):
        report = tmp_path / "report.pdf"
        report.write_bytes(PDF_BYTES)
        create = created(api.post(ASSETS_PATH))

        asset = timeline.assets.create(file=report, description="Quarterly report")

        # 1. Ask: the file's name, size, MD5 and type, authenticated like any call.
        ask = storage.sign.calls.last.request
        assert ask.headers["Authorization"] == f"Bearer {FAKE_TOKEN}"
        assert json.loads(ask.content) == {
            "blob": {
                "filename": "report.pdf",
                "byte_size": len(PDF_BYTES),
                "checksum": checksum_of(PDF_BYTES),
                "content_type": "application/pdf",
            }
        }
        # 2. Send: the bytes, to the URL the platform returned.
        assert storage.put.calls.last.request.read() == PDF_BYTES
        # 3. Create: JSON naming the signed id, not a file.
        made = create.calls.last.request
        assert made.headers["Content-Type"] == "application/json"
        assert json.loads(made.content) == {
            "asset": {"file": SIGNED_ID, "description": "Quarterly report"}
        }
        assert isinstance(asset, Asset)
        assert asset.content.file.filename == "report.pdf"

    def test_the_steps_run_in_order(self, bc, api, storage, timeline):
        create = created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        order = [call.request for call in api.calls if call.request.method != "GET"]
        assert [(r.method, r.url.host) for r in order] == [
            ("POST", "basecradle.com"),
            ("PUT", "storage.example.com"),
            ("POST", "basecradle.com"),
        ]
        assert order[2] is create.calls.last.request

    def test_a_path_string_works_too(self, bc, api, storage, timeline, tmp_path):
        report = tmp_path / "report.pdf"
        report.write_bytes(PDF_BYTES)
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=str(report))

        assert storage.put.calls.last.request.read() == PDF_BYTES

    def test_no_description_sends_none(self, bc, api, storage, timeline):
        create = created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert json.loads(create.calls.last.request.content) == {"asset": {"file": SIGNED_ID}}

    def test_an_empty_file_is_still_three_steps(self, bc, api, storage, timeline):
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(b""))

        blob = json.loads(storage.sign.calls.last.request.content)["blob"]
        assert blob["byte_size"] == 0
        assert blob["checksum"] == checksum_of(b"")
        assert storage.put.calls.last.request.headers["Content-Length"] == "0"


class TestWhatTheFileIsCalled:
    @pytest.mark.parametrize(
        ("name", "filename", "content_type"),
        [
            ("notes.txt", "notes.txt", "text/plain"),
            ("/home/nova/drafts/photo.png", "photo.png", "image/png"),
            ("archive.unknownext", "archive.unknownext", "application/octet-stream"),
            (None, "file", "application/octet-stream"),
            ("backup.tar.gz", "backup.tar.gz", "application/gzip"),
            ("server.log.bz2", "server.log.bz2", "application/x-bzip2"),
            ("dump.xz", "dump.xz", "application/x-xz"),
            ("page.html.br", "page.html.br", "application/octet-stream"),
        ],
    )
    def test_name_and_type_come_from_the_filename(
        self, bc, api, storage, timeline, name, filename, content_type
    ):
        created(api.post(ASSETS_PATH))
        fileobj = io.BytesIO(PDF_BYTES)
        if name is not None:
            fileobj.name = name

        timeline.assets.create(file=fileobj)

        blob = json.loads(storage.sign.calls.last.request.content)["blob"]
        assert (blob["filename"], blob["content_type"]) == (filename, content_type)


class TestNothingOfTheSdkReachesStorage:
    def test_storage_gets_exactly_its_own_headers(self, bc, api, storage, timeline):
        """Its returned headers, plus the framing HTTP needs (Host, Content-Length): no
        Authorization, no User-Agent, no Accept, nothing else of the client's."""
        created(api.post(ASSETS_PATH))
        fileobj = io.BytesIO(PDF_BYTES)
        fileobj.name = "report.pdf"

        timeline.assets.create(file=fileobj, idempotency_key="019f5e48-87c6-7d1e-9a48-7a701e8bd5bb")

        sent = storage.put.calls.last.request.headers
        assert {name.lower() for name in sent} == {
            "host",
            "content-type",
            "content-md5",
            "content-disposition",
            "content-length",
        }
        assert sent["Content-Type"] == "application/pdf"
        assert sent["Content-MD5"] == checksum_of(PDF_BYTES)
        assert sent["Content-Disposition"] == 'inline; filename="report.pdf"'
        assert sent["Content-Length"] == str(len(PDF_BYTES))

    def test_the_bearer_token_never_goes_to_storage(self, bc, api, storage, timeline):
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        put = storage.put.calls.last.request
        assert "authorization" not in put.headers
        assert FAKE_TOKEN not in str(put.headers.raw)

    def test_a_length_storage_names_is_left_alone(self, bc, api, timeline, monkeypatch):
        """Storage's own headers win; the SDK adds Content-Length only when they lack it."""
        clear_environment_proxies(monkeypatch)

        def sign(request):
            return httpx.Response(
                200,
                json={
                    "signed_id": SIGNED_ID,
                    "direct_upload": {
                        "url": STORAGE_URL,
                        "headers": {"content-length": str(len(PDF_BYTES))},
                    },
                },
            )

        api.post(DIRECT_UPLOADS_PATH).mock(side_effect=sign)
        put = api.put(STORAGE_URL).respond(200)
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert put.calls.last.request.headers.get_list("content-length") == [str(len(PDF_BYTES))]


class TestTheKeyRidesStepThreeOnly:
    def test_only_the_create_carries_the_key(self, bc, api, storage, timeline):
        create = created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(PDF_BYTES), idempotency_key="key-2")

        assert "idempotency-key" not in storage.sign.calls.last.request.headers
        assert "idempotency-key" not in storage.put.calls.last.request.headers
        assert create.calls.last.request.headers["Idempotency-Key"] == "key-2"

    def test_a_retried_create_resends_the_same_signed_id(self, api, storage, monkeypatch):
        """``max_retries`` re-sends step 3 alone: one upload, two creates, one signed id."""
        monkeypatch.setattr("basecradle._client.time.sleep", lambda seconds: None)
        create = api.post(ASSETS_PATH).mock(
            side_effect=[
                httpx.ConnectError("connection reset"),
                httpx.Response(201, json={"asset": asset_payload()}),
            ]
        )
        api.get(f"/timelines/{TIMELINE_UUID}").respond(
            200, json={"timeline": timeline_payload(), "items": []}
        )
        with BaseCradle(token=FAKE_TOKEN, max_retries=1) as bc:
            timeline = bc.timelines.get(TIMELINE_UUID)
            asset = timeline.assets.create(file=io.BytesIO(PDF_BYTES), idempotency_key="key-3")

        assert storage.sign.call_count == 1
        assert storage.put.call_count == 1
        bodies = [json.loads(call.request.content) for call in create.calls]
        assert bodies == [{"asset": {"file": SIGNED_ID}}] * 2
        assert isinstance(asset, Asset)


class TestRetryingTheSend:
    """A PUT of the same bytes is safe to repeat: re-sent after a connection error or
    timeout when ``max_retries`` is set, as a GET is; an answer from storage never is."""

    @pytest.fixture
    def retrying(self, api, monkeypatch):
        monkeypatch.setattr("basecradle._client.time.sleep", lambda seconds: None)
        api.get(f"/timelines/{TIMELINE_UUID}").respond(
            200, json={"timeline": timeline_payload(), "items": []}
        )
        with BaseCradle(token=FAKE_TOKEN, max_retries=2) as bc:
            yield bc.timelines.get(TIMELINE_UUID)

    @pytest.mark.parametrize(
        "failure", [httpx.ConnectError("reset"), httpx.WriteTimeout("stalled")], ids=str
    )
    def test_a_lost_send_is_resent_whole(self, api, storage, retrying, failure):
        storage.put.mock(side_effect=[failure, httpx.Response(200)])
        create = created(api.post(ASSETS_PATH))

        retrying.assets.create(file=io.BytesIO(PDF_BYTES))

        assert storage.sign.call_count == 1
        assert [call.request.read() for call in storage.put.calls] == [PDF_BYTES, PDF_BYTES]
        assert create.call_count == 1

    def test_it_gives_up_after_max_retries(self, api, storage, retrying):
        storage.put.mock(side_effect=httpx.ConnectError("reset"))

        with pytest.raises(StorageUploadError):
            retrying.assets.create(file=io.BytesIO(PDF_BYTES))

        assert storage.put.call_count == 3  # the first send and two retries

    def test_a_refusal_from_storage_is_not_resent(self, api, storage, retrying):
        storage.put.respond(503)

        with pytest.raises(StorageUploadError) as raised:
            retrying.assets.create(file=io.BytesIO(PDF_BYTES))

        assert raised.value.status == 503
        assert storage.put.call_count == 1

    def test_without_max_retries_nothing_is_resent(self, bc, api, storage, timeline):
        storage.put.mock(side_effect=httpx.ConnectError("reset"))

        with pytest.raises(StorageUploadError):
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert storage.put.call_count == 1


class TestStreaming:
    def test_a_large_file_is_read_in_chunks_never_whole(
        self, bc, api, storage, timeline, monkeypatch
    ):
        """The checksum pass and the PUT both read a chunk at a time; nothing reads it all."""
        monkeypatch.setattr(uploads, "_CHUNK_SIZE", 1024)
        data = bytes(range(256)) * 40  # 10 KiB: ten chunks and a part
        fileobj = RecordingReads(data)
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=fileobj)

        assert fileobj.reads, "the file was never read"
        assert all(size == 1024 for size in fileobj.reads)
        blob = json.loads(storage.sign.calls.last.request.content)["blob"]
        assert blob["byte_size"] == len(data)
        assert blob["checksum"] == checksum_of(data)
        put = storage.put.calls.last.request
        assert put.read() == data
        assert put.headers["Content-Length"] == str(len(data))
        assert "transfer-encoding" not in put.headers

    def test_the_put_body_is_a_stream_not_a_buffer(self, bc, api, storage, timeline, monkeypatch):
        """The request is built over the chunk iterator, never a joined ``bytes``. (respx
        buffers what it records, so the body has to be read where the SDK builds it.)"""
        bodies = []
        build = uploads._storage_request

        def recording(upload, byte_size, content, timeout):
            bodies.append(content)
            return build(upload, byte_size, content, timeout)

        monkeypatch.setattr(uploads, "_storage_request", recording)
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert len(bodies) == 1
        assert not isinstance(bodies[0], (bytes, bytearray))
        assert iter(bodies[0]) is bodies[0]  # a one-pass iterator: read once, as it is sent

    def test_a_seekable_file_is_sent_from_its_start(self, bc, api, storage, timeline):
        created(api.post(ASSETS_PATH))
        fileobj = io.BytesIO(PDF_BYTES)
        fileobj.read()  # left at the end, as a file just written often is

        timeline.assets.create(file=fileobj)

        assert storage.put.calls.last.request.read() == PDF_BYTES

    def test_a_read_once_stream_is_spooled_and_the_spool_removed(
        self, bc, api, storage, timeline, spools
    ):
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=Unseekable(PDF_BYTES))

        blob = json.loads(storage.sign.calls.last.request.content)["blob"]
        assert blob["checksum"] == checksum_of(PDF_BYTES)
        assert storage.put.calls.last.request.read() == PDF_BYTES
        assert len(spools) == 1
        assert spools[0].closed

    def test_a_stream_with_nothing_ready_is_refused_not_truncated(self, bc, api, timeline):
        """A non-blocking stream's ``None`` is not the end of the file: reading it as the end
        would upload a truncated file whose checksum matches. Nothing is sent (no route)."""

        class NothingReadyYet(Unseekable):
            def read(self, size=-1):
                return None if self._data.tell() else super().read(4)

        with pytest.raises(ValueError, match="non-blocking"):
            timeline.assets.create(file=NothingReadyYet(PDF_BYTES))

    def test_a_seekable_file_is_not_spooled(self, bc, api, storage, timeline, spools):
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert spools == []


class TestWhatIsClosed:
    def test_the_callers_file_object_stays_open(self, bc, api, storage, timeline):
        created(api.post(ASSETS_PATH))
        fileobj = io.BytesIO(PDF_BYTES)

        timeline.assets.create(file=fileobj)

        assert not fileobj.closed

    @pytest.mark.parametrize("fails_at", [None, "ask", "send", "create"])
    def test_a_path_the_sdk_opened_is_closed_whatever_happens(
        self, bc, api, timeline, tmp_path, monkeypatch, fails_at
    ):
        clear_environment_proxies(monkeypatch)
        report = tmp_path / "report.pdf"
        report.write_bytes(PDF_BYTES)
        opened = []
        real_open = pathlib.Path.open

        def recording_open(self, *args, **kwargs):
            handle = real_open(self, *args, **kwargs)
            opened.append(handle)
            return handle

        monkeypatch.setattr(pathlib.Path, "open", recording_open)
        if fails_at == "ask":
            api.post(DIRECT_UPLOADS_PATH).respond(500)
        else:
            api.post(DIRECT_UPLOADS_PATH).mock(side_effect=sign_upload)
            api.put(STORAGE_URL).respond(500 if fails_at == "send" else 200)
            if fails_at == "create":
                api.post(ASSETS_PATH).respond(500)
            elif fails_at is None:
                created(api.post(ASSETS_PATH))

        if fails_at is None:
            timeline.assets.create(file=report)
        else:
            with pytest.raises(BaseCradleError):
                timeline.assets.create(file=report)

        assert len(opened) == 1
        assert opened[0].closed


class TestEachFailure:
    def test_a_refused_ask_raises_the_platforms_error_and_sends_nothing(self, bc, api, timeline):
        """Too large, say: 422 at step 1, and no bytes leave (no PUT route is mocked)."""
        api.post(DIRECT_UPLOADS_PATH).respond(
            422,
            json=problem("validation_failed", 422, errors={"file": ["is too large"]}),
        )

        with pytest.raises(ValidationError):
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

    def test_a_refused_send_raises_storage_upload_error_and_creates_nothing(
        self, bc, api, storage, timeline
    ):
        storage.put.respond(403, text=S3_REFUSAL)

        with pytest.raises(StorageUploadError) as raised:
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        error = raised.value
        assert error.status == 403
        assert error.code is None
        assert "step 2 of 3" in str(error)
        assert "HTTP 403" in str(error)
        assert "storage" in str(error)

    def test_an_unreachable_storage_raises_storage_upload_error(self, bc, api, storage, timeline):
        storage.put.mock(side_effect=httpx.ConnectError("connection refused"))

        with pytest.raises(StorageUploadError) as raised:
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert raised.value.status is None
        assert "step 2 of 3" in str(raised.value)
        assert "ConnectError" in str(raised.value)

    def test_a_refused_create_raises_the_platforms_error(self, bc, api, storage, timeline):
        api.post(ASSETS_PATH).respond(403, json=problem("timeline_locked", 403))

        with pytest.raises(TimelineLockedError):
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

    def test_storage_upload_error_is_a_connection_error(self):
        """Code that caught a network failure around ``create()`` as ``APIConnectionError``
        while the file rode the request keeps catching it now the file goes to storage."""
        assert issubclass(StorageUploadError, APIConnectionError)
        assert issubclass(StorageUploadError, BaseCradleError)

    def test_a_file_that_fails_mid_send_raises_storage_upload_error(
        self, bc, api, timeline, monkeypatch
    ):
        """Every failure in step 2 is caught, the caller's file too: one that escaped would
        carry frames holding the request, and so the URL, on its traceback."""

        class FailsOnSecondPass(io.BytesIO):
            passes = 0

            def seek(self, *args):
                FailsOnSecondPass.passes += 1
                return super().seek(*args)

            def read(self, size=-1):
                if FailsOnSecondPass.passes > 1:
                    raise OSError("I/O error on the network filesystem")
                return super().read(size)

        clear_environment_proxies(monkeypatch)
        api.post(DIRECT_UPLOADS_PATH).mock(side_effect=sign_upload)  # the PUT never lands

        with pytest.raises(StorageUploadError) as raised:
            timeline.assets.create(file=FailsOnSecondPass(PDF_BYTES))

        assert "OSError" in str(raised.value)
        assert raised.value.__context__ is None
        assert_no_frame_holds_the_url(raised)


class TestTheUploadUrlIsNeverShown:
    """The URL is a credential: not in a message, a log line, a repr or an error's chain."""

    @pytest.mark.parametrize(
        "failure",
        [
            lambda put: put.respond(403, text=S3_REFUSAL),
            lambda put: put.mock(side_effect=httpx.ConnectError(f"no route to {STORAGE_URL}")),
            lambda put: put.mock(side_effect=httpx.ReadTimeout(f"timed out on {STORAGE_URL}")),
        ],
        ids=["refused", "unreachable", "timeout"],
    )
    def test_not_in_a_failure(self, bc, api, storage, timeline, failure):
        failure(storage.put)

        with pytest.raises(StorageUploadError) as raised:
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        error = raised.value
        for rendering in (str(error), repr(error), repr(error.args)):
            assert STORAGE_SIGNATURE not in rendering
            assert "storage.example.com" not in rendering
        assert error.__cause__ is None
        assert error.__context__ is None

    @pytest.mark.parametrize(
        "failure",
        [
            lambda put: put.respond(403, text=S3_REFUSAL),
            lambda put: put.mock(side_effect=httpx.ConnectError("connection refused")),
        ],
        ids=["refused", "unreachable"],
    )
    def test_not_in_a_failures_frame_locals(self, bc, api, storage, timeline, failure):
        """A crash reporter that records frame locals (Sentry, by default) walks the
        traceback; no SDK frame on it may hold the URL, in any local's repr."""
        failure(storage.put)

        with pytest.raises(StorageUploadError) as raised:
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert_no_frame_holds_the_url(raised)

    @pytest.mark.parametrize("interrupt", [KeyboardInterrupt, SystemExit])
    def test_not_in_an_interrupted_sends_frame_locals(
        self, bc, api, timeline, monkeypatch, interrupt
    ):
        """Ctrl-C mid-PUT still interrupts, and is still the same exception type, but from a
        frame holding nothing of the URL, so no crash report can carry it."""
        clear_environment_proxies(monkeypatch)
        api.post(DIRECT_UPLOADS_PATH).mock(side_effect=sign_upload)  # the PUT never lands

        the_interrupt = interrupt()

        with pytest.raises(interrupt) as raised:
            timeline.assets.create(file=interrupted_on_second_pass(the_interrupt))

        assert raised.value is the_interrupt  # the same object: identity is how some know it
        assert raised.value.__context__ is None
        assert_no_frame_holds_the_url(raised)

    @pytest.mark.parametrize(
        "answer",
        [
            {"signed_id": SIGNED_ID, "direct_upload": {"url": STORAGE_URL}},
            {"direct_upload": {"url": STORAGE_URL, "headers": {}}},
            {"signed_id": SIGNED_ID, "direct_upload": {"url": STORAGE_URL, "headers": None}},
            {"signed_id": SIGNED_ID, "direct_upload": {"url": STORAGE_URL, "headers": {"A": 1}}},
            {"signed_id": 7, "direct_upload": {"url": STORAGE_URL, "headers": {}}},
            {"signed_id": SIGNED_ID, "direct_upload": STORAGE_URL},
            [STORAGE_URL],
        ],
        ids=[
            "no-headers",
            "no-signed-id",
            "null-headers",
            "non-string-header",
            "non-string-signed-id",
            "direct-upload-not-an-object",
            "not-an-object",
        ],
    )
    def test_not_in_a_malformed_answer_to_step_one(self, bc, api, timeline, answer):
        """An answer the SDK cannot read raises its own error, from no frame holding it."""
        api.post(DIRECT_UPLOADS_PATH).respond(200, json=answer)

        with pytest.raises(BaseCradleError) as raised:
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert type(raised.value) is BaseCradleError
        assert "step 1 of 3" in str(raised.value)
        assert STORAGE_SIGNATURE not in str(raised.value)
        assert raised.value.__context__ is None
        assert_no_frame_holds_the_url(raised)

    def test_an_empty_answer_to_step_one_raises_the_sdks_error(self, bc, api, timeline):
        api.post(DIRECT_UPLOADS_PATH).respond(204)

        with pytest.raises(BaseCradleError, match="step 1 of 3"):
            timeline.assets.create(file=io.BytesIO(PDF_BYTES))

    def test_not_in_any_log_line(self, bc, api, storage, timeline, caplog):
        """``httpx.Client`` logs each request's full URL at INFO; the storage step must not
        go through one."""
        caplog.set_level(logging.DEBUG)
        created(api.post(ASSETS_PATH))

        timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert caplog.records, "nothing was logged, so this test proves nothing"
        for record in caplog.records:
            assert STORAGE_SIGNATURE not in record.getMessage()

    def test_not_in_the_direct_uploads_repr(self):
        upload = DirectUpload(
            {"signed_id": SIGNED_ID, "direct_upload": {"url": STORAGE_URL, "headers": {}}}
        )

        assert STORAGE_SIGNATURE not in repr(upload)
        assert "[REDACTED]" in repr(upload)


class TestTheEnvironmentsProxy:
    """The storage step honours a proxy the environment names, as the API client does."""

    @pytest.fixture(autouse=True)
    def clean(self, monkeypatch):
        clear_environment_proxies(monkeypatch)

    def test_none_named_goes_direct(self):
        assert _environment_proxy(httpx.URL(STORAGE_URL)) is None

    def test_the_schemes_proxy_is_used(self, monkeypatch):
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com:3128")

        assert _environment_proxy(httpx.URL(STORAGE_URL)) == "http://proxy.example.com:3128"

    def test_a_bare_host_proxy_gets_a_scheme(self, monkeypatch):
        monkeypatch.setenv("HTTPS_PROXY", "proxy.example.com:3128")

        assert _environment_proxy(httpx.URL(STORAGE_URL)) == "http://proxy.example.com:3128"

    @pytest.mark.parametrize(
        ("host", "no_proxy", "bypassed"),
        [
            ("storage.example.com", "*", True),
            ("storage.example.com", "example.com", True),
            ("example.com", "example.com", True),
            ("notexample.com", "example.com", False),
            ("storage.example.com", ".example.com", True),
            ("example.com", ".example.com", False),
            ("storage.example.com", "other.example.org, storage.example.com", True),
            ("STORAGE.example.com", "storage.EXAMPLE.com", True),
            ("127.0.0.1", "127.0.0.1", True),
            ("::1", "::1", True),
            ("::1", "[::1]", True),
            ("localhost", "localhost", True),
            ("storage.example.com", "https://storage.example.com", True),
            ("storage.example.com", "", False),
            ("storage.example.com", " , ", False),
        ],
    )
    def test_no_proxy_follows_httpxs_rules(self, host, no_proxy, bypassed):
        assert _bypassed(host, no_proxy) is bypassed

    def test_no_proxy_bypasses_it(self, monkeypatch):
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.com:3128")
        monkeypatch.setenv("NO_PROXY", "storage.example.com")

        assert _environment_proxy(httpx.URL(STORAGE_URL)) is None


class TestAsyncParity:
    """``AsyncBaseCradle`` takes the same three steps, under the same rules."""

    pytestmark = pytest.mark.anyio

    @pytest.fixture
    async def atimeline(self, abc, api):
        api.get(f"/timelines/{TIMELINE_UUID}").respond(
            200, json={"timeline": timeline_payload(), "items": []}
        )
        return await abc.timelines.get(TIMELINE_UUID)

    async def test_ask_send_create(self, abc, api, storage, atimeline):
        create = created(api.post(ASSETS_PATH))
        fileobj = io.BytesIO(PDF_BYTES)
        fileobj.name = "report.pdf"

        asset = await atimeline.assets.create(
            file=fileobj, description="Quarterly report", idempotency_key="key-4"
        )

        ask = storage.sign.calls.last.request
        assert ask.headers["Authorization"] == f"Bearer {FAKE_TOKEN}"
        assert json.loads(ask.content)["blob"] == {
            "filename": "report.pdf",
            "byte_size": len(PDF_BYTES),
            "checksum": checksum_of(PDF_BYTES),
            "content_type": "application/pdf",
        }
        put = storage.put.calls.last.request
        assert put.read() == PDF_BYTES
        assert {name.lower() for name in put.headers} == {
            "host",
            "content-type",
            "content-md5",
            "content-disposition",
            "content-length",
        }
        made = create.calls.last.request
        assert json.loads(made.content) == {
            "asset": {"file": SIGNED_ID, "description": "Quarterly report"}
        }
        assert "idempotency-key" not in ask.headers
        assert made.headers["Idempotency-Key"] == "key-4"
        assert isinstance(asset, Asset)

    async def test_a_large_file_is_read_in_chunks(self, abc, api, storage, atimeline, monkeypatch):
        monkeypatch.setattr(uploads, "_CHUNK_SIZE", 1024)
        data = bytes(range(256)) * 40
        fileobj = RecordingReads(data)
        created(api.post(ASSETS_PATH))

        await atimeline.assets.create(file=fileobj)

        assert all(size == 1024 for size in fileobj.reads)
        assert storage.put.calls.last.request.read() == data
        assert "transfer-encoding" not in storage.put.calls.last.request.headers

    async def test_the_file_is_read_off_the_event_loop(
        self, abc, api, storage, atimeline, monkeypatch
    ):
        """The checksum pass and every chunk of the PUT read in a worker thread, so a large
        file, or a slow pipe, never stalls the loop."""
        offloaded = []
        real = asyncio.to_thread

        async def recording(func, *args, **kwargs):
            offloaded.append(getattr(func, "__name__", repr(func)))
            return await real(func, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", recording)
        created(api.post(ASSETS_PATH))

        await atimeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert "prepare" in offloaded
        assert offloaded.count("_read") >= 2  # the chunk, then the empty read that ends it

    async def test_a_lost_send_is_resent(self, api, storage, monkeypatch):
        async def no_wait(seconds):
            return None

        monkeypatch.setattr("basecradle._client.asyncio.sleep", no_wait)
        storage.put.mock(side_effect=[httpx.ConnectError("reset"), httpx.Response(200)])
        api.get(f"/timelines/{TIMELINE_UUID}").respond(
            200, json={"timeline": timeline_payload(), "items": []}
        )
        created(api.post(ASSETS_PATH))
        async with AsyncBaseCradle(token=FAKE_TOKEN, max_retries=1) as abc:
            timeline = await abc.timelines.get(TIMELINE_UUID)
            await timeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert [call.request.read() for call in storage.put.calls] == [PDF_BYTES, PDF_BYTES]

    async def test_a_read_once_stream_is_spooled_and_removed(
        self, abc, api, storage, atimeline, spools
    ):
        created(api.post(ASSETS_PATH))

        await atimeline.assets.create(file=Unseekable(PDF_BYTES))

        assert storage.put.calls.last.request.read() == PDF_BYTES
        assert len(spools) == 1
        assert spools[0].closed

    @pytest.mark.parametrize(
        ("failure", "status"),
        [
            (lambda put: put.respond(403, text=S3_REFUSAL), 403),
            (
                lambda put: put.mock(side_effect=httpx.ConnectError(f"no route to {STORAGE_URL}")),
                None,
            ),
        ],
        ids=["refused", "unreachable"],
    )
    async def test_a_failed_send_raises_without_showing_the_url(
        self, abc, api, storage, atimeline, failure, status
    ):
        failure(storage.put)

        with pytest.raises(StorageUploadError) as raised:
            await atimeline.assets.create(file=io.BytesIO(PDF_BYTES))

        error = raised.value
        assert error.status == status
        assert "step 2 of 3" in str(error)
        assert STORAGE_SIGNATURE not in str(error)
        assert STORAGE_SIGNATURE not in repr(error)
        assert error.__cause__ is None
        assert error.__context__ is None

    async def test_a_cancelled_send_is_still_cancelled_without_the_url(
        self, abc, api, atimeline, monkeypatch
    ):
        """A cancellation mid-PUT (``asyncio.timeout`` firing, say) still cancels, from a
        frame holding nothing of the URL."""
        clear_environment_proxies(monkeypatch)
        api.post(DIRECT_UPLOADS_PATH).mock(side_effect=sign_upload)  # the PUT never lands

        the_cancellation = asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError) as raised:
            await atimeline.assets.create(file=interrupted_on_second_pass(the_cancellation))

        assert raised.value is the_cancellation
        assert raised.value.__context__ is None
        assert_no_frame_holds_the_url(raised)

    async def test_the_url_is_not_in_any_log_line(self, abc, api, storage, atimeline, caplog):
        caplog.set_level(logging.DEBUG)
        created(api.post(ASSETS_PATH))

        await atimeline.assets.create(file=io.BytesIO(PDF_BYTES))

        assert caplog.records, "nothing was logged, so this test proves nothing"
        for record in caplog.records:
            assert STORAGE_SIGNATURE not in record.getMessage()
