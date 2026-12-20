"""Asset upload, the one way: the file goes straight to storage (#444).

``timeline.assets.create()`` takes three steps, and the file never travels inside a request
to the platform:

1. **Ask for an upload.** ``POST /rails/active_storage/direct_uploads`` with the file's name,
   size, MD5 checksum and content type. The platform answers with a ``signed_id`` and a
   ``direct_upload``: a storage URL and the exact headers to send it.
2. **Send the bytes to storage.** ``PUT`` the file to that URL with exactly those headers —
   never the bearer token, never the SDK's default headers.
3. **Create the asset.** ``POST /timelines/{uuid}/assets`` as JSON, naming the ``signed_id``.

Steps 1 and 3 are ordinary API calls on the client, and so is step 2's retry loop, which
sits beside ``_send``. Everything else both clients share is here: reading the file (twice,
in chunks, so a large file is never held in memory), the request bodies, one attempt at the
``PUT``, and the errors.

**The upload URL is a credential**: whoever holds it may write the blob until it expires.
It never appears in an error message, a log line, a ``repr``, or the locals of a frame on a
failure's traceback (which a crash reporter such as Sentry records by default). Three
choices keep it so:

- Step 2 goes through an ``httpx`` transport, not an ``httpx.Client``: the client logs every
  request's full URL at ``INFO`` (``HTTP Request: PUT https://…``), and the transport does
  not. Calling the transport is ``httpx``'s documented low-level interface
  (``BaseTransport.handle_request`` carries a worked example of exactly this). The client's
  other duty that matters here, honouring the environment's proxy, is kept by
  ``_environment_proxy``.
- ``put_to_storage`` returns an outcome rather than raising, and catches every failure, so
  no frame left on a traceback holds the request, whose ``repr`` is the URL; a cancellation
  is raised again from a frame that does not hold it. Step 1's answer, which holds the URL
  too, is read the same way (``DirectUpload``).
- The error is raised outside any ``except``, so the caught failure, which keeps the request
  too, is not its ``__context__``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import mimetypes
import os
import tempfile
import urllib.request
from collections.abc import AsyncIterator, Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import IO, Any, NamedTuple

import httpx

from basecradle._exceptions import BaseCradleError, StorageUploadError

#: Step 1's endpoint: the platform's own direct-upload route, authenticated like any call.
DIRECT_UPLOADS_PATH = "/rails/active_storage/direct_uploads"

#: How much of the file is read at a time, for the checksum and for the ``PUT``.
_CHUNK_SIZE = 1024 * 1024


class UploadSource:
    """The file to upload, readable twice: once for its checksum, once for the ``PUT``.

    A path is opened here, read-only. A file object that can seek is read where it is, from
    its start. One that cannot (a pipe, a socket, a stream) is copied once into an anonymous
    temporary file by ``prepare()``, and that copy is read instead. ``close()`` closes what
    this opened — the path's handle or the temporary copy, which removes it — and never the
    caller's own file object.

    Building one does no reading, so it is safe on an event loop; ``prepare()`` reads the
    whole file, so the async client runs it in a worker thread. Whatever is opened is opened
    here, on the caller's thread, so a ``close()`` after a cancelled ``prepare()`` still
    closes all of it.
    """

    __slots__ = (
        "_fileobj",
        "_opened",
        "_source",
        "byte_size",
        "checksum",
        "content_type",
        "filename",
    )

    def __init__(self, file: str | Path | IO[bytes]) -> None:
        #: What this opened, and so what ``close()`` closes: never the caller's file object.
        self._opened = ExitStack()
        #: A read-once stream still to be copied into ``_fileobj``, or ``None``.
        self._source: IO[bytes] | None = None
        self.byte_size = 0
        self.checksum = ""
        if isinstance(file, (str, Path)):
            path = Path(file)
            self.filename = path.name
            self._fileobj: IO[bytes] = self._opened.enter_context(path.open("rb"))
        else:
            name = getattr(file, "name", None)
            self.filename = os.path.basename(name) if isinstance(name, str) else "file"
            self._fileobj = file
            if not _seekable(file):
                # The copy outlives this method, so no ``with`` can hold it: the stack closes
                # it in ``close()``, and closing removes it. Ruff does not read
                # ``enter_context`` as the context manager it is.
                spool = tempfile.TemporaryFile()  # noqa: SIM115
                self._fileobj = self._opened.enter_context(spool)
                self._source = file
        self.content_type = _content_type(self.filename)

    def __repr__(self) -> str:
        return f"<UploadSource filename={self.filename!r} byte_size={self.byte_size}>"

    def prepare(self) -> None:
        """Copy a read-once stream to its temporary file, then take the size and checksum."""
        if self._source is not None:
            while chunk := _read(self._source):
                self._fileobj.write(chunk)
        digest = hashlib.md5(usedforsecurity=False)
        size = 0
        for chunk in self.chunks():
            digest.update(chunk)
            size += len(chunk)
        self.byte_size = size
        self.checksum = base64.b64encode(digest.digest()).decode("ascii")

    def chunks(self) -> Iterator[bytes]:
        """The whole file, from its start, one chunk at a time."""
        self._fileobj.seek(0)
        while chunk := _read(self._fileobj):
            yield chunk

    async def achunks(self) -> AsyncIterator[bytes]:
        """``chunks()`` for the async transport, each read in a worker thread."""
        await asyncio.to_thread(self._fileobj.seek, 0)
        while chunk := await asyncio.to_thread(_read, self._fileobj):
            yield chunk

    def blob_payload(self) -> dict[str, Any]:
        """Step 1's body: what the platform needs to sign an upload for this file."""
        return {
            "blob": {
                "filename": self.filename,
                "byte_size": self.byte_size,
                "checksum": self.checksum,
                "content_type": self.content_type,
            }
        }

    def close(self) -> None:
        self._opened.close()


class DirectUpload:
    """Step 1's answer: the ``signed_id`` for step 3, and where and how to send the bytes.

    Only these three are read; the rest of the answer is tolerated and ignored, as the
    platform will shrink it. The ``repr`` withholds the URL, which is a credential. An
    answer without the three raises ``BaseCradleError``, from a frame that no longer holds
    the answer, since its ``repr`` would show the URL.
    """

    __slots__ = ("headers", "signed_id", "url")

    def __init__(self, body: Any) -> None:
        fields = _direct_upload_fields(body)
        del body
        if fields is None:
            raise BaseCradleError(
                "The platform's answer to the upload request (step 1 of 3) did not carry a "
                "signed_id and a direct_upload with a url and headers, so the file could not "
                "be sent. The asset was not created. The answer is not shown, as it holds "
                "a credential."
            )
        self.signed_id, self.url, self.headers = fields

    def __repr__(self) -> str:
        # Read defensively: a crash reporter renders ``self`` from a failed ``__init__`` too,
        # before any field is set, and a repr that raises loses the report.
        return f"<DirectUpload signed_id={getattr(self, 'signed_id', None)!r} url=[REDACTED]>"


def _direct_upload_fields(body: Any) -> tuple[str, str, dict[str, str]] | None:
    """The three fields step 1's answer must carry, or ``None`` if any is missing or mistyped."""
    try:
        signed_id = body["signed_id"]
        url = body["direct_upload"]["url"]
        headers = dict(body["direct_upload"]["headers"])
    except (KeyError, TypeError, ValueError):
        return None
    if not isinstance(signed_id, str) or not isinstance(url, str):
        return None
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in headers.items()):
        return None
    return signed_id, url, headers


class Stopped(NamedTuple):
    """One ``PUT`` that got no answer from storage: what stopped it, and may it be re-sent.

    ``failure`` is the class name of the exception and nothing more, because an exception's
    message, and the request it keeps, may carry the URL.
    """

    failure: str
    retryable: bool


def asset_payload(signed_id: str, description: str | None) -> dict[str, Any]:
    """Step 3's body: the asset, naming the uploaded file by its ``signed_id``."""
    asset: dict[str, Any] = {"file": signed_id}
    if description is not None:
        asset["description"] = description
    return {"asset": asset}


def put_to_storage(
    upload: DirectUpload,
    source: UploadSource,
    *,
    timeout: float,
    retryable: tuple[type[BaseException], ...],
) -> int | Stopped:
    """One attempt at step 2: storage's HTTP status, or what stopped it getting one.

    Every failure is caught, not only the network's: one that escaped (the caller's file
    failing mid-read, say) would carry the sending frames on its traceback, ours and the
    transport's, each holding the request. A cancellation or an interrupt is not a failure,
    so the very same exception is raised again, outside the ``except`` and detached from
    where it came from (``_detached``): its traceback then starts here, where no local
    holds the URL, and code that knows it by identity still knows it. ``retryable`` is the
    client's own list of failures safe to re-send after; a ``PUT`` of the same bytes to the
    same URL is safe to repeat.
    """
    try:
        return _put(upload, source, timeout)
    except Exception as exc:  # noqa: BLE001 - every failure, so none leaves the URL behind
        return Stopped(type(exc).__name__, isinstance(exc, retryable))
    except BaseException as exc:  # noqa: BLE001 - raised again below, outside the except
        interrupt = _detached(exc)
    raise interrupt


async def aput_to_storage(
    upload: DirectUpload,
    source: UploadSource,
    *,
    timeout: float,
    retryable: tuple[type[BaseException], ...],
) -> int | Stopped:
    """``put_to_storage``, awaited: a cancellation is raised again the same way."""
    try:
        return await _aput(upload, source, timeout)
    except Exception as exc:  # noqa: BLE001 - every failure, so none leaves the URL behind
        return Stopped(type(exc).__name__, isinstance(exc, retryable))
    except BaseException as exc:  # noqa: BLE001 - raised again below, outside the except
        interrupt = _detached(exc)
    raise interrupt


def _detached(interrupt: BaseException) -> BaseException:
    """The interrupt, with the traceback and chained exceptions that may hold the request.

    Its frames are the sending ones, and an exception it interrupted (a transport error,
    say) keeps the request. The object itself is kept: ``gevent.Timeout`` and others
    recognise their own by identity.
    """
    interrupt.__context__ = None
    interrupt.__cause__ = None
    return interrupt.with_traceback(None)


def _put(upload: DirectUpload, source: UploadSource, timeout: float) -> int:
    """Send the ``PUT`` and read storage's answer. Its frame holds the request: see above."""
    request = _storage_request(upload, source.byte_size, source.chunks(), timeout)
    with httpx.HTTPTransport(proxy=_environment_proxy(request.url)) as transport:
        response = transport.handle_request(request)
        try:
            response.read()
        finally:
            response.close()
    return response.status_code


async def _aput(upload: DirectUpload, source: UploadSource, timeout: float) -> int:
    """``_put``, awaited."""
    request = _storage_request(upload, source.byte_size, source.achunks(), timeout)
    async with httpx.AsyncHTTPTransport(proxy=_environment_proxy(request.url)) as transport:
        response = await transport.handle_async_request(request)
        try:
            await response.aread()
        finally:
            await response.aclose()
    return response.status_code


def raise_unless_stored(outcome: int | Stopped) -> None:
    """Raise ``StorageUploadError`` for any outcome but a 2xx from storage."""
    if isinstance(outcome, Stopped):
        raise StorageUploadError(
            f"Uploading the file to storage (step 2 of 3) failed: it stopped before storage "
            f"answered ({outcome.failure}). The asset was not created. {_WITHHELD}"
        )
    if not 200 <= outcome < 300:
        raise StorageUploadError(
            f"Uploading the file to storage (step 2 of 3) failed: storage answered HTTP "
            f"{outcome}. The asset was not created. {_WITHHELD}",
            status=outcome,
        )


_WITHHELD = "The upload URL and storage's reply are not shown, as they may hold a credential."


def _storage_request(
    upload: DirectUpload,
    byte_size: int,
    content: Iterator[bytes] | AsyncIterator[bytes],
    timeout: float,
) -> httpx.Request:
    """The ``PUT``: storage's own headers and nothing of the SDK's, the body streamed.

    A request built directly carries only the headers given to it (plus ``Host``), never a
    client's defaults, so no ``Authorization`` and no ``User-Agent`` can reach storage. The
    one header added is ``Content-Length``, when storage did not name it: a streamed body
    would otherwise go chunked, which S3-style presigned uploads refuse.
    """
    headers = httpx.Headers(upload.headers)
    if "content-length" not in headers:
        headers["Content-Length"] = str(byte_size)
    return httpx.Request(
        "PUT",
        upload.url,
        headers=headers,
        content=content,
        extensions={"timeout": httpx.Timeout(timeout).as_dict()},
    )


def _environment_proxy(url: httpx.URL) -> str | None:
    """The proxy the API client would use for this URL, chosen the way ``httpx`` chooses.

    ``httpx.Client`` takes its proxies from ``urllib.request.getproxies()`` (the
    environment, or the system's settings on macOS and Windows) and its exclusions from the
    ``no`` entry that returns; a bare transport does neither. So this asks the same function
    and applies the same exclusions (``_bypassed``), so the storage step goes where every
    other request goes.
    """
    proxies = urllib.request.getproxies()
    proxy = proxies.get(url.scheme) or proxies.get("all")
    if not proxy or _bypassed(url.host, proxies.get("no", "")):
        return None
    return proxy if "://" in proxy else f"http://{proxy}"


def _bypassed(host: str, no_proxy: str) -> bool:
    """Does ``NO_PROXY`` exclude this host? ``httpx``'s rules, which are curl's.

    ``*`` excludes every host. ``.example.com`` excludes its subdomains only; ``example.com``
    excludes itself and its subdomains, never ``notexample.com``. An address or ``localhost``
    excludes that host exactly, which the same comparison does. An entry written as a URL
    is read for its host.
    """
    host = host.lower()
    for raw in no_proxy.split(","):
        entry = raw.strip().lower()
        if "://" in entry:
            entry = entry.split("://", 1)[1].split("/", 1)[0]
        if entry == "*":
            return True
        if not entry:
            continue
        if entry.startswith("."):
            if host.endswith(entry):
                return True
        elif host == entry.strip("[]") or host.endswith(f".{entry}"):
            return True
    return False


#: The media type of a compressed file, by the encoding ``mimetypes`` names for its suffix.
#: The bytes sent are the compressed ones, so ``backup.tar.gz`` is ``application/gzip``, not
#: the ``application/x-tar`` of what is inside it.
_ENCODING_TYPES = {
    "gzip": "application/gzip",
    "bzip2": "application/x-bzip2",
    "xz": "application/x-xz",
    "compress": "application/x-compress",
}


def _content_type(filename: str) -> str:
    """The file's media type from its name, ``application/octet-stream`` when unknown."""
    guessed, encoding = mimetypes.guess_type(filename)
    if encoding is not None:
        return _ENCODING_TYPES.get(encoding, "application/octet-stream")
    return guessed or "application/octet-stream"


def _read(fileobj: IO[bytes]) -> bytes:
    """The next chunk, ``b""`` only at the end of the file.

    A stream in non-blocking mode answers ``None`` when it has nothing ready yet. Reading
    that as the end would upload a truncated file whose checksum matches, so nothing
    downstream could notice: it is refused instead.
    """
    chunk = fileobj.read(_CHUNK_SIZE)
    if chunk is None:
        raise ValueError(
            "The file object returned no data without reaching its end, as a stream in "
            "non-blocking mode does. Pass a blocking stream, or a path. Nothing was uploaded."
        )
    return chunk


def _seekable(fileobj: Any) -> bool:
    """Can this file object be read twice? Only if it says it can seek."""
    seekable = getattr(fileobj, "seekable", None)
    if not callable(seekable):
        return False
    try:
        return bool(seekable())
    except (OSError, ValueError):
        return False
