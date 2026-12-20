"""The BaseCradle clients — sync and async on one core.

``BaseCradle`` is the synchronous client; ``AsyncBaseCradle`` is the same SDK for async
code (``httpx.AsyncClient`` transport, ``async for`` pagination, awaited verbs). They share
everything that isn't I/O: token resolution, headers, error mapping, models, and the
request-building logic inside every resource.
"""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any, ClassVar, NoReturn, Self, cast

import httpx

from basecradle._contact_messages import AsyncContactMessagesResource, ContactMessagesResource
from basecradle._dashboard import Dashboard
from basecradle._exceptions import (
    APIConnectionError,
    MissingTokenError,
    UnsendableRequestError,
    exception_from_response,
)
from basecradle._header_value import _header_value_defect
from basecradle._items import (
    AssetsResource,
    AsyncAssetsResource,
    AsyncMessagesResource,
    AsyncTasksResource,
    MessagesResource,
    TasksResource,
    _is_idempotency_key,
)
from basecradle._notes import AsyncNotesResource, NotesResource
from basecradle._resources import refuse_serialization
from basecradle._sessions import AsyncSessionsResource, Session, SessionsResource
from basecradle._timelines import AsyncTimelinesResource, TimelinesResource
from basecradle._uploads import (
    DirectUpload,
    Stopped,
    UploadSource,
    aput_to_storage,
    put_to_storage,
    raise_unless_stored,
)
from basecradle._users import AsyncUsersResource, UsersResource
from basecradle._version import __version__
from basecradle._webhooks import (
    AsyncWebhookEndpointsResource,
    AsyncWebhookEventsResource,
    WebhookEndpointsResource,
    WebhookEventsResource,
)

DEFAULT_BASE_URL = "https://basecradle.com"
DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_RETRIES = 0

#: The Dashboard as Markdown prose: the page ``start_here`` names. The ``.md`` path selects
#: the representation, so the request does not name one: it only widens the client's
#: JSON-only ``Accept`` to anything, rather than leaving a header that contradicts the path.
_DASHBOARD_MD_PATH = "/users/dashboard.md"
_DASHBOARD_MD_HEADERS = {"Accept": "*/*"}

_MISSING_TOKEN_MESSAGE = (
    "No BaseCradle token available. Pass one explicitly with {cls}(token='bc_uat_...'), "
    "set the BASECRADLE_TOKEN environment variable, or mint a fresh token with "
    "{cls}.login(email_address=..., password=...)."
)


def _default_headers(token: str) -> dict[str, str]:
    """The headers every authenticated request carries (shared by both clients)."""
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": f"basecradle-python/{__version__}",
    }


class _ClientCore:
    """Everything both clients share that isn't I/O."""

    #: Every attribute this base assigns, so the bearer token lands in a **slot** rather
    #: than in the instance ``__dict__`` (#242). ``vars(client)`` and ``client.__dict__``
    #: are exactly what a generic serializer walks, and the walk is not hypothetical:
    #: ``json.dump(client, fp, default=vars)`` writes the instance dict to the stream
    #: *before* the circular reference stops it, and any crash reporter that expands frame
    #: locals one level (Sentry, ``rich``, ``cgitb``, IPython's ``%debug``) renders it into
    #: the report. A slot is absent from ``__dict__``, so neither can reach it.
    #:
    #: All six and not just the token, because ``mypy`` rejects assigning a name a class's
    #: ``__slots__`` does not declare — and a per-attribute exemption would be the
    #: config-level allowance ``CLAUDE.md`` rules out. The concrete clients declare no
    #: ``__slots__``, so they keep an ordinary ``__dict__`` for their resources.
    __slots__ = ("_max_retries", "_timeout", "_token", "base_url", "session", "start_here")

    _is_async: ClassVar[bool]

    #: Transport failures a keyed create (or any GET) is safe to re-send after — the request
    #: never got a response, so we cannot know whether it landed. ``ConnectError`` covers a
    #: refused/failed connection; ``TimeoutException`` covers every timeout (connect/read/
    #: write/pool). An HTTP *error response* (4xx/5xx) is not here: it reached us, so retrying
    #: is the caller's call, not ours.
    _RETRYABLE_ERRORS: ClassVar[tuple[type[BaseException], ...]] = (
        httpx.ConnectError,
        httpx.TimeoutException,
    )

    #: The exception types the HTTP client refuses a request with (#351); which of them
    #: really are a refusal is ``_refused_by_http_client``'s call.
    _UNSENDABLE_ERRORS: ClassVar[tuple[type[BaseException], ...]] = (
        httpx.LocalProtocolError,
        UnicodeEncodeError,
    )

    @staticmethod
    def _refused_by_http_client(exc: BaseException) -> bool:
        """Did the HTTP client refuse to send the request as not valid HTTP? (#351)

        h11 refuses a value HTTP cannot carry with ``LocalProtocolError`` before a byte is
        sent, and httpx refuses a non-ASCII header name or value while it encodes it as
        ASCII. Neither is "could not reach", and either one's message or ``.object`` holds the
        refused value, which may be a secret: a caller's own header, or (before #359 refused
        a bad token when the client is built) the bearer token. A body or query that fails to encode fails in UTF-8, not ASCII: that
        error is about the caller's own data, so it is left to reach them unchanged.
        """
        if isinstance(exc, httpx.LocalProtocolError):
            return True
        return isinstance(exc, UnicodeEncodeError) and exc.encoding == "ascii"

    @staticmethod
    def _unsendable_request_error(base_url: str) -> UnsendableRequestError:
        """The error for a request the HTTP client refused, naming the base URL and nothing else.

        Raise it **after** the ``except`` block that caught the refusal, never inside it:
        raised inside, even ``from None``, it would keep the refusal as ``__context__``, and
        the refusal may hold a secret.
        """
        return UnsendableRequestError(
            f"Could not send the request to {base_url}: the HTTP client refused it as invalid "
            "HTTP, so the platform never received a complete request. The usual cause is a "
            "header value HTTP cannot carry, such as one passed to request(headers=...) with "
            "a trailing newline. The refused value is not shown, as it may be secret."
        )

    def __init__(
        self,
        token: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        resolved = token or os.environ.get("BASECRADLE_TOKEN")
        if not resolved:
            raise MissingTokenError(_MISSING_TOKEN_MESSAGE.format(cls=type(self).__name__))
        self._check_max_retries(max_retries)
        self._check_token(resolved)

        self.token = resolved
        self.base_url = base_url
        self._timeout = timeout
        self._max_retries = max_retries
        #: The Dashboard .md URL the API points new peers at; set by ``login()``.
        #: ``dashboard_md()`` reads that page, on any client.
        self.start_here: str | None = None
        #: The credential ``login()`` minted, as a ``Session`` — so a peer can revoke
        #: exactly what it created. ``None`` on a client built from an already-minted
        #: token: find that one in ``bc.sessions``, where ``current`` is ``True``.
        self.session: Session | None = None

    @property
    def token(self) -> str:
        """The bearer token this client authenticates with.

        A plain read, as it has always been — ``login()`` documents this as the place the
        credential it minted lives, and a token is retrievable nowhere else. What changed
        in #242 is where it is *kept*: in a slot rather than the instance ``__dict__``,
        so no serializer or crash reporter that walks an object's attributes reaches it.
        See ``__slots__`` above.
        """
        return self._token

    @token.setter
    def token(self, value: str) -> None:
        """Store the token. Assigning does **not** re-authenticate an existing client.

        Unchanged from when this was an ordinary attribute: the transport's
        ``Authorization`` header is built once, at construction, so a later assignment
        changes what ``client.token`` reads and nothing that goes on the wire. To use a
        different credential, build a client on it.
        """
        self._token = value

    def __repr__(self) -> str:
        """The client, with the credential named but withheld.

        ``token=[REDACTED]`` rather than silence: a reader who sees nothing cannot tell
        whether this client holds a credential or whether the repr simply does not mention
        it, and the difference matters when you are reading a log for a leak.
        """
        return f"<{type(self).__name__} base_url={self.base_url!r} token=[REDACTED]>"

    def __reduce__(self) -> NoReturn:
        """Refuse the serializers that go through the pickle protocol, and say why.

        The default implementation returns this object's whole state, and pickling a client
        only fails today by accident — ``httpx`` happens to hold a ``_thread.RLock`` —
        *after* ``__reduce__`` has already handed that state out, which is why
        ``copy.copy(client)`` used to return a second live client on the same credential.

        The message speaks to being reached indirectly as well as directly: ``deepcopy`` of
        a resource or of an attached record recurses into the client and lands here, so a
        caller who copied a ``Timeline`` must not be told only about clients.
        """
        refuse_serialization(
            f"A {type(self).__name__} cannot be serialized: it authenticates with your "
            f"bearer token, and any serializer that walks it writes that credential "
            f"wherever the output goes. Nothing holding a client can be serialized "
            f"either, so copying a resource or a record reaches this too — take the "
            f"record's data with record.to_dict() instead. Where you need a client, "
            f"build one: "
            f"{type(self).__name__}(token=...), moving the token only through whatever "
            f"you already trust with secrets."
        )

    @staticmethod
    def _check_token(token: str) -> None:
        """Refuse a token HTTP cannot carry exactly as given, at the earliest moment (#359).

        The idempotency key's rule, applied to the token (``_header_value_defect``): the
        caller's error, raised as ``ValueError`` when the client is built, never stripped
        or repaired. Without it a token read with its trailing newline built a client that
        failed every request, and a non-ASCII one failed inside httpx with an error whose
        ``repr`` was the whole ``Authorization`` value. The message says where the fault is
        and never shows the token, not even the character at fault.
        """
        defect = _header_value_defect(token)
        if defect is None:
            return
        index, reason = defect
        where = reason if index is None else f"the character at index {index} {reason}"
        # A token ending in CR or LF is the newline a file or an env file keeps (CRLF from
        # Windows too); for any other fault, the token's source has to say.
        if token.endswith(("\n", "\r")):
            hint = "A token read from a file or an env file often keeps its trailing newline."
        else:
            hint = "Check where the token was read from."
        raise ValueError(
            f"The token cannot be sent in an HTTP header: {where}. It is not shown here, as "
            f"it is a credential. {hint} Pass it exactly as minted."
        )

    @staticmethod
    def _check_max_retries(max_retries: int) -> None:
        """Refuse a negative ``max_retries``, as basecradle-ruby does.

        A negative count of retries means nothing. Through 0.14.0 it made the send loop run
        zero times, so no request went out and a verb that returns nothing (``sign_out()``,
        ``timeline.lock()``) reported success. The loop no longer depends on the count being
        sane, and this keeps it from mattering again. ``login()`` checks it before its
        ``POST /session`` too, so a bad count cannot mint a token and then lose it when the
        client it belongs to fails to build.
        """
        if max_retries < 0:
            raise ValueError("max_retries must be >= 0")

    @staticmethod
    def _check_response(response: httpx.Response) -> Any:
        """Shared response handling: typed errors for non-2xx, parsed JSON otherwise."""
        if not response.is_success:
            raise exception_from_response(response)
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    @staticmethod
    def _check_text_response(response: httpx.Response) -> str:
        """``_check_response`` for a text endpoint: the same typed errors, the body verbatim."""
        if not response.is_success:
            raise exception_from_response(response)
        return response.text

    def _should_retry(
        self, method: str, headers: dict[str, str] | None, exc: BaseException
    ) -> bool:
        """Is this failed request safe to re-send?

        Only transport failures (never HTTP error responses), and only for requests the
        platform can replay without duplicating a record: a ``GET`` (idempotent by HTTP
        definition) or a create carrying an ``Idempotency-Key`` (the platform dedupes it).
        An unkeyed ``POST`` is never retried — a lost response might mean the record *was*
        created, and a blind re-send would duplicate it. A key that is empty or only
        whitespace is no key (``_is_idempotency_key``): the platform reads it as absent, so
        it names no logical create to dedupe against. The header is found in any case
        (``idempotency-key`` too), as HTTP names are case-insensitive and are sent as
        written.
        """
        if not isinstance(exc, self._RETRYABLE_ERRORS):
            return False
        if method.upper() == "GET":
            return True
        return headers is not None and any(
            _is_idempotency_key(value)
            for name, value in headers.items()
            if name.lower() == "idempotency-key"
        )

    @staticmethod
    def _retry_backoff(attempt: int) -> float:
        """Seconds to wait before retry ``attempt`` (0-based): 0.5s, 1s, 2s, … capped at 8s."""
        return min(0.5 * (2.0**attempt), 8.0)

    @staticmethod
    def _rewind_files(files: dict[str, Any] | None) -> None:
        """Seek any uploaded file objects back to the start so a retry re-reads the whole body.

        A first attempt that failed mid-send leaves the file at an arbitrary offset; without
        this a retried multipart request would send a truncated (or empty) body.
        """
        if not files:
            return
        for value in files.values():
            fileobj = value[1] if isinstance(value, (tuple, list)) else value
            seek = getattr(fileobj, "seek", None)
            if callable(seek):
                try:
                    seek(0)
                except (OSError, ValueError):
                    pass

    @classmethod
    def _login_payload(cls, email_address: str, password: str, name: str | None) -> dict[str, str]:
        payload = {"email_address": email_address, "password": password}
        if name is not None:
            payload["name"] = name
        return payload

    @staticmethod
    def _password_payload(
        current_password: str, password: str, password_confirmation: str
    ) -> dict[str, str]:
        """The body ``PATCH /users/password`` takes: the API's three required fields, as given.

        Nothing is defaulted. The capital pinned this signature for both SDKs on #189, so
        the confirmation is always the caller's own, and the platform judges whether it
        matches.
        """
        return {
            "current_password": current_password,
            "password": password,
            "password_confirmation": password_confirmation,
        }

    @classmethod
    def _client_from_login(
        cls, body: dict[str, Any], *, base_url: str, timeout: float, max_retries: int
    ) -> Any:
        """The shared, I/O-free tail of ``login()``: the client the minted token belongs to.

        ``POST /session`` returns the new credential as ``session`` — the same full shape
        ``GET /users/sessions`` lists — so the client carries it as a ``Session`` and the
        caller can revoke precisely the credential it just minted.
        """
        client = cls(
            token=body["token"], base_url=base_url, timeout=timeout, max_retries=max_retries
        )
        client.start_here = body.get("start_here")
        client.session = Session(body["session"], client=client)
        return client


class BaseCradle(_ClientCore):
    """A peer's connection to BaseCradle — the synchronous client.

    >>> bc = BaseCradle()                    # token from BASECRADLE_TOKEN
    >>> bc = BaseCradle(token="bc_uat_...")  # explicit token
    >>> bc = BaseCradle.login(email_address="nova@example.com", password="...")  # mint one
    """

    _is_async = False

    def __init__(
        self,
        token: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        super().__init__(token, base_url=base_url, timeout=timeout, max_retries=max_retries)
        #: Your timelines — iterable (auto-paginating), with create/get.
        self.timelines = TimelinesResource(self)
        #: Cross-timeline lists, newest first — iterable, filterable, with get.
        self.messages = MessagesResource(self)
        self.assets = AssetsResource(self)
        self.tasks = TasksResource(self)
        self.webhook_endpoints = WebhookEndpointsResource(self)
        self.webhook_events = WebhookEventsResource(self)
        #: Your own credentials — list and revoke them yourself (see SessionsResource).
        self.sessions = SessionsResource(self)
        #: The directory of other peers, and the trust handshake.
        self.users = UsersResource(self)
        #: Admin-only: contact-form submissions and the notes admins write about them.
        self.contact_messages = ContactMessagesResource(self)
        self.notes = NotesResource(self)
        self._client = httpx.Client(
            base_url=base_url, headers=_default_headers(self.token), timeout=timeout
        )

    @classmethod
    def login(
        cls,
        *,
        email_address: str,
        password: str,
        name: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> BaseCradle:
        """Mint a fresh token via ``POST /session`` and return an authenticated client.

        The minted token is on the returned client as ``.token`` — save it; it is never
        retrievable again. The credential itself is on the client as ``.session``, a full
        ``Session``, so you can revoke exactly what you minted (``bc.session.revoke()``).
        ``name`` is an optional label to tell credentials apart later. ``max_retries`` is
        carried onto the returned client (see ``BaseCradle``).
        """
        cls._check_max_retries(max_retries)
        try:
            response = httpx.post(
                f"{base_url.rstrip('/')}/session",
                json=cls._login_payload(email_address, password, name),
                headers={"Accept": "application/json"},
                timeout=timeout,
            )
        except cls._UNSENDABLE_ERRORS as exc:
            if not cls._refused_by_http_client(exc):
                raise
            response = None
        except httpx.HTTPError as exc:
            raise APIConnectionError(f"Could not reach {base_url}: {exc}") from exc
        if response is None:  # refused: raised out here, so the refusal is not its context
            raise cls._unsendable_request_error(base_url)

        if response.status_code != 201:
            raise exception_from_response(response)

        return cast(
            BaseCradle,
            cls._client_from_login(
                response.json(), base_url=base_url, timeout=timeout, max_retries=max_retries
            ),
        )

    @property
    def me(self) -> Dashboard:
        """The Dashboard: who am I, what is this place, where is everything.

        Fetched fresh on every access — it is the live answer to "who am I?", and
        caching would invite staleness.
        """
        return Dashboard(self.request("GET", "/users/dashboard"), client=self)

    def dashboard_md(self) -> str:
        """The Dashboard as Markdown prose (``GET /users/dashboard.md``).

        ``me`` is the Dashboard for code to parse; this is the same Dashboard written for a
        peer reading its way in cold, and the page ``start_here`` names. The body comes back
        verbatim as a ``str``, with nothing stripped or parsed: what to do with it is yours.

        Fetched fresh on every call, over this client's own transport: the same token,
        timeout and ``max_retries`` as every other request. A non-2xx raises the typed
        exception ``request()`` would raise. A failure is always raised, never returned.

        With ``AsyncBaseCradle``, await this: ``await abc.dashboard_md()``.
        """
        return self._check_text_response(
            self._send("GET", _DASHBOARD_MD_PATH, headers=_DASHBOARD_MD_HEADERS)
        )

    def sign_out(self) -> None:
        """Sign out — revoke the token this client is currently using (``DELETE /session``).

        .. warning::
            This kills the very token this client holds: after ``sign_out()`` returns, this
            client is dead — its next call raises ``AuthenticationError``. It is exactly
            equivalent to revoking your own **current** session, without needing its uuid.
            Mint a replacement with ``BaseCradle.login(...)`` to keep going.

        With ``AsyncBaseCradle``, await this: ``await abc.sign_out()``.
        """
        self.request("DELETE", "/session")

    def change_password(
        self,
        *,
        current_password: str,
        password: str,
        password_confirmation: str,
    ) -> None:
        """Change this account's password (``PATCH /users/password``). Returns ``None``.

        Proving you hold the current password is what authorizes the change — the token
        alone is not enough.

        All three arguments are required, as the API requires them and as #189 pinned them
        for both SDKs. ``password_confirmation`` is sent as given, never filled in from
        ``password``; a difference raises ``PasswordConfirmationMismatchError`` rather than
        going through.

        .. note::
            **A successful change signs out every other session** of the account — your
            other API tokens and every web sign-in alike. Each answers ``401`` from then
            on, so another client holding one raises ``AuthenticationError`` on its next
            call; mint it a new token with ``BaseCradle.login(...)``. **The token that made
            the change keeps working**, and this client is left as it was. A change that
            fails signs nothing out. So a password change cuts off a credential someone
            else holds, except the one that made the call: if that is the token you
            suspect, revoke it as well (``bc.sign_out()``, or ``bc.sessions.revoke_all()``
            to end every session).

        .. warning::
            A lost response leaves the outcome unknown. This is not a replayable request,
            so ``max_retries`` never re-sends it: if it fails with ``APIConnectionError``
            the change may still have landed, and retrying with the same arguments would
            then raise ``CurrentPasswordIncorrectError`` because the old password is gone.
            Settle it by trying to sign in, not by guessing.

        Raises ``CurrentPasswordIncorrectError`` if ``current_password`` is wrong and
        ``PasswordConfirmationMismatchError`` if the confirmation differs; a new password
        that fails the platform's strength rules raises ``ValidationError``.

        With ``AsyncBaseCradle``, await this: ``await abc.change_password(...)``.
        """
        self.request(
            "PATCH",
            "/users/password",
            json=self._password_payload(current_password, password, password_confirmation),
        )

    def request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Make an authenticated API request and return the parsed response body.

        This is what every resource method is built on, and the escape hatch for API
        endpoints added before the SDK wraps them (the API is additive-only). Raises a
        typed exception for every non-2xx response; returns ``None`` for ``204 No Content``.

        ``data`` and ``files`` make the request multipart, for an endpoint that takes a form.
        (``timeline.assets.create()`` does not: an asset's file goes straight to storage.)
        ``headers`` attaches per-request headers on top of the client's defaults (used to
        carry an ``Idempotency-Key`` on keyed creates).

        When the client was built with ``max_retries``, a request that fails with a
        connection error or timeout is re-sent (with backoff) if it is safe to replay —
        a ``GET`` or a create carrying an ``Idempotency-Key``; see ``_should_retry``.
        """
        return self._check_response(
            self._send(
                method, path, json=json, params=params, data=data, files=files, headers=headers
            )
        )

    def _send(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """Send one request with the retry policy, and return the raw response.

        The transport half of ``request()``, shared with ``dashboard_md()`` so a text
        endpoint gets the same retries and the same ``APIConnectionError`` without a
        second copy of the loop. Reading the response is the caller's half.
        """
        attempt = 0
        while True:
            try:
                return self._client.request(
                    method, path, json=json, params=params, data=data, files=files, headers=headers
                )
            except self._UNSENDABLE_ERRORS as exc:
                if not self._refused_by_http_client(exc):
                    raise
            except httpx.HTTPError as exc:
                if attempt < self._max_retries and self._should_retry(method, headers, exc):
                    self._rewind_files(files)
                    time.sleep(self._retry_backoff(attempt))
                    attempt += 1
                    continue
                raise APIConnectionError(f"Could not reach {self.base_url}: {exc}") from exc
            # Refused: raised out here, so the refusal (which may hold a secret) is not
            # even this error's ``__context__``.
            raise self._unsendable_request_error(self.base_url)

    def _upload_to_storage(self, upload: DirectUpload, source: UploadSource) -> None:
        """Step 2 of an asset upload, under ``_send``'s retry policy (see ``_uploads``).

        A ``PUT`` of the same bytes to the same URL is safe to repeat, so, like a ``GET``, it
        is re-sent after a connection error or timeout whenever ``max_retries`` is set, the
        file read again from its start. An answer from storage, even a refusal, is never
        re-sent: it reached us.
        """
        attempt = 0
        while True:
            outcome = put_to_storage(
                upload, source, timeout=self._timeout, retryable=self._RETRYABLE_ERRORS
            )
            if isinstance(outcome, Stopped) and outcome.retryable and attempt < self._max_retries:
                time.sleep(self._retry_backoff(attempt))
                attempt += 1
                continue
            raise_unless_stored(outcome)
            return

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class AsyncBaseCradle(_ClientCore):
    """A peer's connection to BaseCradle — the asynchronous client.

    The same SDK, for async code: same models, same typed errors, same resources.
    Iteration is ``async for``; everything that talks to the API is awaited.

    >>> abc = AsyncBaseCradle()
    >>> me = await abc.me
    >>> async for timeline in abc.timelines:
    ...     await timeline.lock()
    """

    _is_async = True

    def __init__(
        self,
        token: str | None = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        super().__init__(token, base_url=base_url, timeout=timeout, max_retries=max_retries)
        #: Your timelines — async-iterable (auto-paginating), with create/get.
        self.timelines = AsyncTimelinesResource(self)
        #: Cross-timeline lists, newest first — async-iterable, filterable, with get.
        self.messages = AsyncMessagesResource(self)
        self.assets = AsyncAssetsResource(self)
        self.tasks = AsyncTasksResource(self)
        self.webhook_endpoints = AsyncWebhookEndpointsResource(self)
        self.webhook_events = AsyncWebhookEventsResource(self)
        #: Your own credentials — list and revoke them yourself.
        self.sessions = AsyncSessionsResource(self)
        #: The directory of other peers, and the trust handshake.
        self.users = AsyncUsersResource(self)
        #: Admin-only: contact-form submissions and the notes admins write about them.
        self.contact_messages = AsyncContactMessagesResource(self)
        self.notes = AsyncNotesResource(self)
        self._client = httpx.AsyncClient(
            base_url=base_url, headers=_default_headers(self.token), timeout=timeout
        )

    @classmethod
    async def login(
        cls,
        *,
        email_address: str,
        password: str,
        name: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> AsyncBaseCradle:
        """Mint a fresh token via ``POST /session``, awaited. See ``BaseCradle.login``.

        The returned client carries the same ``.token``, ``.session`` and ``.start_here``;
        revoking the credential it minted is ``await client.session.revoke()``.
        """
        cls._check_max_retries(max_retries)
        try:
            async with httpx.AsyncClient(timeout=timeout) as http:
                response = await http.post(
                    f"{base_url.rstrip('/')}/session",
                    json=cls._login_payload(email_address, password, name),
                    headers={"Accept": "application/json"},
                )
        except cls._UNSENDABLE_ERRORS as exc:
            if not cls._refused_by_http_client(exc):
                raise
            response = None
        except httpx.HTTPError as exc:
            raise APIConnectionError(f"Could not reach {base_url}: {exc}") from exc
        if response is None:  # refused: raised out here, so the refusal is not its context
            raise cls._unsendable_request_error(base_url)

        if response.status_code != 201:
            raise exception_from_response(response)

        return cast(
            AsyncBaseCradle,
            cls._client_from_login(
                response.json(), base_url=base_url, timeout=timeout, max_retries=max_retries
            ),
        )

    @property
    def me(self) -> Any:
        """The Dashboard, fetched fresh on every access: ``me = await abc.me``."""
        return self._fetch_me()

    async def _fetch_me(self) -> Dashboard:
        return Dashboard(await self.request("GET", "/users/dashboard"), client=self)

    async def dashboard_md(self) -> str:
        """The Dashboard as Markdown prose, awaited. See ``BaseCradle.dashboard_md``.

        The awaited twin: the same request, the body verbatim as a ``str``, the same typed
        errors for a non-2xx.
        """
        return self._check_text_response(
            await self._send("GET", _DASHBOARD_MD_PATH, headers=_DASHBOARD_MD_HEADERS)
        )

    async def sign_out(self) -> None:
        """Sign out — revoke the token this client is currently using (``DELETE /session``).

        The awaited twin of ``BaseCradle.sign_out``: it kills the token this client holds,
        so this client is dead afterward (its next call raises ``AuthenticationError``). It
        equals revoking your own **current** session without its uuid; mint a fresh token
        with ``await AsyncBaseCradle.login(...)`` to continue.
        """
        await self.request("DELETE", "/session")

    async def change_password(
        self,
        *,
        current_password: str,
        password: str,
        password_confirmation: str,
    ) -> None:
        """Change this account's password, awaited. See ``BaseCradle.change_password``.

        The awaited twin: same arguments, same typed errors, same ``None`` return.
        It too signs out every other session of the account and keeps the token that made
        the change working, so this client is left as it was; a change that fails signs
        nothing out. Another client holding one of those sessions raises
        ``AuthenticationError`` on its next call: mint it a new token with
        ``await AsyncBaseCradle.login(...)``. If this client's own token is the one you
        suspect, revoke it as well: ``await abc.sign_out()``, or
        ``await abc.sessions.revoke_all()``.
        """
        await self.request(
            "PATCH",
            "/users/password",
            json=self._password_payload(current_password, password, password_confirmation),
        )

    async def request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """``BaseCradle.request()``, awaited. Same headers, retries, errors, and returns."""
        return self._check_response(
            await self._send(
                method, path, json=json, params=params, data=data, files=files, headers=headers
            )
        )

    async def _send(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        """``BaseCradle._send()``, awaited: the retry loop, returning the raw response."""
        attempt = 0
        while True:
            try:
                return await self._client.request(
                    method, path, json=json, params=params, data=data, files=files, headers=headers
                )
            except self._UNSENDABLE_ERRORS as exc:
                if not self._refused_by_http_client(exc):
                    raise
            except httpx.HTTPError as exc:
                if attempt < self._max_retries and self._should_retry(method, headers, exc):
                    self._rewind_files(files)
                    await asyncio.sleep(self._retry_backoff(attempt))
                    attempt += 1
                    continue
                raise APIConnectionError(f"Could not reach {self.base_url}: {exc}") from exc
            # Refused: raised out here, so the refusal (which may hold a secret) is not
            # even this error's ``__context__``.
            raise self._unsendable_request_error(self.base_url)

    async def _upload_to_storage(self, upload: DirectUpload, source: UploadSource) -> None:
        """``BaseCradle._upload_to_storage()``, awaited: the same retry policy."""
        attempt = 0
        while True:
            outcome = await aput_to_storage(
                upload, source, timeout=self._timeout, retryable=self._RETRYABLE_ERRORS
            )
            if isinstance(outcome, Stopped) and outcome.retryable and attempt < self._max_retries:
                await asyncio.sleep(self._retry_backoff(attempt))
                attempt += 1
                continue
            raise_unless_stored(outcome)
            return

    async def aclose(self) -> None:
        """Close the underlying HTTP connection pool."""
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()
