"""Timeline items — messages, assets, and tasks. Three resources, one pattern, two clients.

Every item shares one envelope shape: ``type``, ``created_at``, ``updated_at``, ``user``
(nested-actor form), ``timeline`` (reference form — just a uuid to dereference), and a
type-specific ``content``. Each has a nested creator (``timeline.messages.create(...)``)
and a top-level, cross-timeline list + get (``bc.messages``, ``bc.messages.get(uuid)``).

Filterable lists use ``.filter(...)`` — the one idiom, everywhere: it returns a new lazy
iterable resource; filters compose; values may be model objects or uuid strings.

Sync and async resources share everything except the I/O: the bindings (paths, envelopes,
models), the filter logic, the payload builders, and the response handlers are written once.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import IO, Any, Generic, Self, TypeGuard, TypeVar, cast

from basecradle._header_value import _header_value_defect
from basecradle._models import ApiObject
from basecradle._pagination import AsyncListIterator, ListIterator, apaginate, paginate
from basecradle._resources import Resource
from basecradle._uploads import DIRECT_UPLOADS_PATH, DirectUpload, UploadSource, asset_payload
from basecradle._users import User

__all__ = [
    "Asset",
    "AssetContent",
    "AssetFile",
    "AssetsResource",
    "AsyncAssetsResource",
    "AsyncItemsResource",
    "AsyncMessagesResource",
    "AsyncTasksResource",
    "AsyncTimelineAssets",
    "AsyncTimelineMessages",
    "AsyncTimelineTasks",
    "Item",
    "ItemsResource",
    "Message",
    "MessageContent",
    "MessagesResource",
    "Task",
    "TaskContent",
    "TasksResource",
    "TimelineAssets",
    "TimelineMessages",
    "TimelineTasks",
]


# --- models (shared by both clients) ------------------------------------------------------


class Item(ApiObject):
    """The envelope shape every timeline item shares.

    ``timeline`` is in reference form (just a uuid) — dereference it with
    ``bc.timelines.get(item.timeline.uuid)`` when you need the detail. ``created_at`` is
    when the record was made; ``updated_at`` moves when it changes (a task's status, say),
    so you can tell a refreshed record from a stale one without diffing it.
    """

    type: str  # "message" | "asset" | "task"
    created_at: str
    updated_at: str
    user: User
    timeline: ApiObject


class MessageContent(ApiObject):
    """A message's content: its uuid and body."""

    uuid: str
    body: str


class Message(Item):
    """A text post on a timeline."""

    content: MessageContent


class AssetFile(ApiObject):
    """An asset's attached file: metadata plus a download link.

    The link (``url``) is valid for one hour from the response that carried it and
    needs no credentials while it is valid, so treat it like a secret, do not store
    it, and read the asset again for a fresh one.
    """

    filename: str
    byte_size: int
    content_type: str
    checksum: str  # base64 MD5 of the blob
    url: str


class AssetContent(ApiObject):
    """An asset's content: description and the attached file."""

    uuid: str
    description: str
    file: AssetFile


class Asset(Item):
    """A file (with optional description) posted to a timeline."""

    content: AssetContent


class TaskContent(ApiObject):
    """A task's content: instructions, schedule, and status."""

    uuid: str
    instructions: str
    activate_at: str
    status: str  # "pending" | "activated" | "blocked_timeline_locked" | "cancelled"


class Task(Item):
    """An instruction with a scheduled activation time — and the verb to withdraw it.

    With ``AsyncBaseCradle``, verbs return coroutines — await them: ``await task.cancel()``.
    """

    content: TaskContent

    def cancel(self) -> Any:
        """Withdraw this **pending** task before it activates.

        The task's alarm never fires and the slot it held under your
        ``max_pending_tasks`` cap is freed immediately, so the intended pattern is a
        rolling **dead man's switch**: schedule a task, then cancel-and-reschedule it
        each time you check in — if you ever stop, the last task activates. Cancelling
        updates this object's ``content.status`` to ``"cancelled"`` (a terminal state)
        and returns it.

        Author-or-admin only: a non-author gets ``403`` (``NotTaskAuthorError``). Only a
        *pending* task can be cancelled — one that has already activated, blocked, or been
        cancelled gets ``409`` (``TaskNotPendingError``). A **locked** timeline does not
        block cancellation: withdrawing a task is cleanup, not content creation.

        With ``AsyncBaseCradle``, await this: ``await task.cancel()``.
        """
        return self._verb("POST", f"/tasks/{self.content.uuid}/cancellation", self._apply_cancel)

    def _apply_cancel(self, response: dict[str, Any]) -> Task:
        self._data["content"]["status"] = response["task"]["content"]["status"]
        return self


# --- the shared resource core -------------------------------------------------------------


#: The record type a resource yields. Parameterizing the core on it makes the *element
#: type* of `__iter__` / `__aiter__` / `get` a checked claim rather than `Any`: wire
#: `AsyncTimelineMessages.__aiter__` to the assets resource and it is now a type error,
#: where before it type-checked clean (#237).
#:
#: It says nothing about the envelope keys beside it -- `_plural` and `_singular` are
#: plain strings, so a binding that pairs the right model with the wrong `_singular`
#: still fails at runtime (a `KeyError` from `_wrap_subject`) and not here. Tying those
#: to the binding too is the next step, not this one.
_M = TypeVar("_M", bound=ApiObject)


class _ItemsResourceCore(Resource, Generic[_M]):
    """What sync and async resources share: bindings, construction, filter logic."""

    _path: str
    _plural: str
    _singular: str
    _model: type[_M]

    def __init__(self, client: Any, filters: dict[str, str] | None = None) -> None:
        self._client = client
        self._filters = filters or {}

    def _repr_fields(self) -> dict[str, Any]:
        """The endpoint this resource lists and the filters narrowing it — its whole state.

        Filters are shown even when empty: ``filters={}`` is the difference between a
        resource that will list everything you can see and one a ``filter(...)`` already
        narrowed, which is the first thing you want from a repr of a lazy list.

        ``_path`` is read defensively because ``ItemsResource`` and ``AsyncItemsResource``
        are exported unbound — there ``_path`` is a bare annotation and only the
        per-resource bindings supply a value — and a repr that raises takes the whole
        ``logging`` record down with it.
        """
        path = getattr(self, "_path", None)
        if path is None:
            return {"filters": self._filters}
        return {"path": path, "filters": self._filters}

    # Each `filter` accepts only its own class as `self`, so `_TasksBinding.filter(
    # bc.messages, status=...)` is a type error rather than a `status` filter posted at
    # `/messages`, which the API rejects. Keep it so: never widen `self` with a TypeVar
    # bound shared across resources, or with `Any`.
    def filter(self, *, timeline: Any | None = None) -> Self:
        """A new lazy resource narrowed to one timeline (a ``Timeline`` or a uuid)."""
        return type(self)(self._client, filters=self._merge_filters(timeline=timeline))

    def _merge_filters(self, **values: Any) -> dict[str, str]:
        merged = dict(self._filters)
        for key, value in values.items():
            if value is not None:
                merged[key] = _uuid_of(value)
        return merged

    def _wrap_subject(self, response: dict[str, Any]) -> _M:
        return self._model(response[self._singular], client=self._client)


class ItemsResource(_ItemsResourceCore[_M]):
    """The sync cross-timeline list + get pattern."""

    def __iter__(self) -> ListIterator[_M]:
        return paginate(
            self._client,
            self._path,
            envelope_key=self._plural,
            model=self._model,
            params=self._filters,
        )

    def get(self, uuid: str) -> _M:
        """Fetch one item by its own uuid (you must be a viewer of its timeline)."""
        return self._wrap_subject(self._client.request("GET", f"{self._path}/{uuid}"))


class AsyncItemsResource(_ItemsResourceCore[_M]):
    """The async cross-timeline list + get pattern: ``async for`` / ``await .get()``."""

    def __aiter__(self) -> AsyncListIterator[_M]:
        return apaginate(
            self._client,
            self._path,
            envelope_key=self._plural,
            model=self._model,
            params=self._filters,
        )

    async def get(self, uuid: str) -> _M:
        """Fetch one item by its own uuid (you must be a viewer of its timeline)."""
        return self._wrap_subject(await self._client.request("GET", f"{self._path}/{uuid}"))


# --- per-resource bindings (declared once, used by both sync and async) --------------------


class _MessagesBinding(_ItemsResourceCore[Message]):
    """Messages from every timeline you can view, newest first."""

    _path = "/messages"
    _plural = "messages"
    _singular = "message"
    _model = Message


class _AssetsBinding(_ItemsResourceCore[Asset]):
    """Assets from every timeline you can view, newest first."""

    _path = "/assets"
    _plural = "assets"
    _singular = "asset"
    _model = Asset


class _TasksBinding(_ItemsResourceCore[Task]):
    """Tasks from every timeline you can view, newest first."""

    _path = "/tasks"
    _plural = "tasks"
    _singular = "task"
    _model = Task

    def filter(self, *, timeline: Any | None = None, status: str | None = None) -> Self:
        """A new lazy resource narrowed by timeline and/or status.

        ``status`` is one of ``pending``, ``activated``, ``blocked_timeline_locked``,
        ``cancelled``.
        """
        filters = self._merge_filters(timeline=timeline)
        if status is not None:
            filters["status"] = status
        return type(self)(self._client, filters=filters)


class MessagesResource(_MessagesBinding, ItemsResource[Message]): ...


class AsyncMessagesResource(_MessagesBinding, AsyncItemsResource[Message]): ...


class AssetsResource(_AssetsBinding, ItemsResource[Asset]): ...


class AsyncAssetsResource(_AssetsBinding, AsyncItemsResource[Asset]): ...


class TasksResource(_TasksBinding, ItemsResource[Task]): ...


class AsyncTasksResource(_TasksBinding, AsyncItemsResource[Task]): ...


# --- nested creators: timeline.messages / .assets / .tasks --------------------------------
#
# The payload builders and response handlers are shared; the sync and async creator classes
# are the thin I/O layers over them.


class _NestedCreatorCore(Resource):
    def __init__(self, client: Any, timeline_uuid: str) -> None:
        self._client = client
        self._timeline_uuid = timeline_uuid

    def _repr_fields(self) -> dict[str, Any]:
        return {"timeline": self._timeline_uuid}


#: The whitespace a blank key is made of: ASCII's six, as the one meaning names them (#351).
#: Unicode whitespace is not blank (Rails' ``blank?`` counts it, but HTTP cannot carry it).
#: NUL is not whitespace, though Ruby's ``strip`` drops it, and neither are ``\x1c``-``\x1f``,
#: though bare ``str.strip()`` drops them. A key made of those is not blank. It is a key
#: HTTP cannot carry, refused by ``_header_value_defect``.
_KEY_WHITESPACE = " \t\n\v\f\r"


def _is_idempotency_key(value: str | None) -> TypeGuard[str]:
    """Does ``value`` name a create the platform can dedupe? The one meaning of "a key".

    ``None``, an empty string, or a string of only whitespace is no key. The platform reads
    the header with Rails' ``presence``, which treats a blank value as absent, so a create
    keyed with one could not be deduplicated. Every SDK shares this meaning (#351). Both
    places that read a key ask it here: the header builder (``_idempotency_headers``) and
    the retry gate (``_should_retry``). A key is not always a key HTTP can carry; that is
    the second question, ``_unsendable_key_reason``.
    """
    return value is not None and value.strip(_KEY_WHITESPACE) != ""


def _unsendable_key_reason(key: str) -> str | None:
    """Why HTTP cannot carry this key exactly as given (``_header_value_defect``), or ``None``.

    The second half of the one meaning every SDK shares (#351). A key is not a secret, so
    the reason shows the character at fault.
    """
    defect = _header_value_defect(key)
    if defect is None:
        return None
    index, reason = defect
    return reason if index is None else f"{key[index]!r} at index {index} {reason}"


def _idempotency_headers(idempotency_key: str | None) -> dict[str, str] | None:
    """The per-request header for a keyed create, or ``None`` when no key was given.

    Shared by every create method (here and in ``_webhooks``) so the header name lives in
    exactly one place. The platform treats the value opaquely (a UUID is recommended); a
    replay of the same key returns the original record rather than creating a duplicate.
    A key that is empty or only whitespace is no key (``_is_idempotency_key``), so it sends
    no header and the create stays unkeyed. Any other key HTTP cannot carry exactly as
    given (``_unsendable_key_reason``) raises ``ValueError`` here, before any request is
    built: the caller's error, never stripped or repaired.
    """
    if not _is_idempotency_key(idempotency_key):
        return None
    reason = _unsendable_key_reason(idempotency_key)
    if reason is not None:
        raise ValueError(
            f"idempotency_key cannot be sent as an HTTP header: {reason}. A key must be "
            "printable ASCII, with spaces or tabs only between characters. Nothing was sent."
        )
    return {"Idempotency-Key": idempotency_key}


def _message_request(
    timeline_uuid: str, body: str, handling: dict[str, Any] | None
) -> tuple[str, str, dict[str, Any]]:
    message: dict[str, Any] = {"body": body}
    if handling is not None:
        message["handling"] = handling  # as given: the platform is the one judge of it
    return "POST", f"/timelines/{timeline_uuid}/messages", {"message": message}


def _message_from(response: dict[str, Any], client: Any) -> Message:
    return Message(response["message"], client=client)


def _task_request(
    timeline_uuid: str, instructions: str, activate_at: datetime | str
) -> tuple[str, str, dict[str, Any]]:
    if isinstance(activate_at, datetime):
        activate_at = activate_at.isoformat()
    payload = {"task": {"instructions": instructions, "activate_at": activate_at}}
    return "POST", f"/timelines/{timeline_uuid}/tasks", payload


def _task_from(response: dict[str, Any], client: Any) -> Task:
    return Task(response["task"], client=client)


def _asset_request(
    timeline_uuid: str, signed_id: str, description: str | None
) -> tuple[str, str, dict[str, Any]]:
    """Step 3 of the upload: create the asset, naming the file storage already holds."""
    return "POST", f"/timelines/{timeline_uuid}/assets", asset_payload(signed_id, description)


def _asset_from(response: dict[str, Any], client: Any) -> Asset:
    return Asset(response["asset"], client=client)


class TimelineMessages(_NestedCreatorCore):
    """One timeline's messages: create here, or iterate (newest first)."""

    def create(
        self,
        *,
        body: str,
        handling: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Message:
        """Post a message to this timeline (you must be a viewer; timeline must be unlocked).

        ``handling`` is **admin only, and for testing purposes only**:
        ``{"agent_auto_memory": False}`` marks a test message, so a test does not fill an AI
        agent's automatic memory. The agent still receives the message and answers it as
        usual::

            timeline.messages.create(
                body="A test message.", handling={"agent_auto_memory": False}
            )

        It is sent as given, and the platform judges it: from anyone who is not an admin it
        raises ``NotAnAdminError``, and anything but an object of documented instructions
        raises ``ValidationError``. Either way no message is created. The returned message
        does not carry it.

        Pass ``idempotency_key`` (a UUID is ideal) to make the create safe to retry: a replay
        of the same key returns the original message, never a duplicate. See the client's
        ``max_retries`` for opt-in automatic retry of keyed creates.
        """
        method, path, payload = _message_request(self._timeline_uuid, body, handling)
        response = self._client.request(
            method, path, json=payload, headers=_idempotency_headers(idempotency_key)
        )
        return _message_from(response, self._client)

    def __iter__(self) -> ListIterator[Message]:
        return iter(MessagesResource(self._client).filter(timeline=self._timeline_uuid))


class AsyncTimelineMessages(_NestedCreatorCore):
    """One timeline's messages, async: ``await .create(...)`` or ``async for``."""

    async def create(
        self,
        *,
        body: str,
        handling: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Message:
        """Post a message to this timeline. See ``TimelineMessages.create`` for semantics.

        ``handling`` is **admin only, and for testing purposes only**:
        ``{"agent_auto_memory": False}`` marks a test message, so a test does not fill an AI
        agent's automatic memory.
        """
        method, path, payload = _message_request(self._timeline_uuid, body, handling)
        response = await self._client.request(
            method, path, json=payload, headers=_idempotency_headers(idempotency_key)
        )
        return _message_from(response, self._client)

    def __aiter__(self) -> AsyncListIterator[Message]:
        return AsyncMessagesResource(self._client).filter(timeline=self._timeline_uuid).__aiter__()


class TimelineAssets(_NestedCreatorCore):
    """One timeline's assets: upload here (straight to storage), or iterate (newest first)."""

    def create(
        self,
        *,
        file: str | Path | IO[bytes],
        description: str | None = None,
        idempotency_key: str | None = None,
    ) -> Asset:
        """Upload a file to this timeline. ``file`` is a path or a binary file object.

        The file goes straight to storage and never travels inside a request to the platform.
        Three steps, all taken here: ask the platform for an upload, stream the bytes to the
        storage URL it returns, then create the asset. The bearer token never goes to storage,
        and the storage URL, which is a credential, is never shown in an error or a ``repr``.

        A file object is read from its start; one that cannot seek (a pipe, a stream) is first
        copied to a temporary file, removed before this returns. A file is read in chunks and
        never held in memory whole. Its content type is guessed from its name
        (``application/octet-stream`` when unknown). The platform's limit is 1 GB: it refuses
        a larger file when asked for the upload, before any bytes are sent, and that raises
        ``ValidationError``. If storage refuses the bytes or cannot be reached,
        ``StorageUploadError`` (an ``APIConnectionError``) is raised, naming storage's status,
        and no asset is created.

        Pass ``idempotency_key`` (a UUID is ideal) to make the upload safe to retry: a replay
        of the same key returns the original asset, never a duplicate. The key rides the
        last step, the create. With the client's ``max_retries`` set, a connection error or
        timeout re-sends the bytes to storage (the same bytes to the same URL are safe to
        send twice) and re-sends a keyed create; asking for the upload is an unkeyed
        ``POST``, so it is not re-sent. If any step still fails, call ``create()`` again with
        the same key: it uploads the file afresh and still yields one asset.
        """
        headers = _idempotency_headers(idempotency_key)  # a bad key raises before the open
        source = UploadSource(file)
        try:
            source.prepare()
            upload = DirectUpload(
                self._client.request("POST", DIRECT_UPLOADS_PATH, json=source.blob_payload())
            )
            self._client._upload_to_storage(upload, source)
        finally:
            source.close()
        method, path, payload = _asset_request(self._timeline_uuid, upload.signed_id, description)
        response = self._client.request(method, path, json=payload, headers=headers)
        return _asset_from(response, self._client)

    def __iter__(self) -> ListIterator[Asset]:
        return iter(AssetsResource(self._client).filter(timeline=self._timeline_uuid))


class AsyncTimelineAssets(_NestedCreatorCore):
    """One timeline's assets, async: ``await .create(...)`` or ``async for``."""

    async def create(
        self,
        *,
        file: str | Path | IO[bytes],
        description: str | None = None,
        idempotency_key: str | None = None,
    ) -> Asset:
        """Upload a file to this timeline, awaited. See ``TimelineAssets.create``.

        The same three steps: ask for an upload, stream the bytes to storage, create the asset.
        """
        headers = _idempotency_headers(idempotency_key)  # a bad key raises before the open
        source = UploadSource(file)
        try:
            await asyncio.to_thread(source.prepare)  # reads the whole file: off the loop
            upload = DirectUpload(
                await self._client.request("POST", DIRECT_UPLOADS_PATH, json=source.blob_payload())
            )
            await self._client._upload_to_storage(upload, source)
        finally:
            source.close()
        method, path, payload = _asset_request(self._timeline_uuid, upload.signed_id, description)
        response = await self._client.request(method, path, json=payload, headers=headers)
        return _asset_from(response, self._client)

    def __aiter__(self) -> AsyncListIterator[Asset]:
        return AsyncAssetsResource(self._client).filter(timeline=self._timeline_uuid).__aiter__()


class TimelineTasks(_NestedCreatorCore):
    """One timeline's tasks: create here, or iterate (newest first)."""

    def create(
        self,
        *,
        instructions: str,
        activate_at: datetime | str,
        idempotency_key: str | None = None,
    ) -> Task:
        """Schedule a task on this timeline.

        ``activate_at`` accepts a ``datetime`` (serialized to ISO 8601 — make it
        timezone-aware to be unambiguous; a naive value is interpreted in your account's
        time zone) or an ISO 8601 string.

        Pass ``idempotency_key`` (a UUID is ideal) to make the create safe to retry: a replay
        of the same key returns the original task — no duplicate, and no second activation.
        See the client's ``max_retries`` for opt-in automatic retry of keyed creates.
        """
        method, path, payload = _task_request(self._timeline_uuid, instructions, activate_at)
        response = self._client.request(
            method, path, json=payload, headers=_idempotency_headers(idempotency_key)
        )
        return _task_from(response, self._client)

    def __iter__(self) -> ListIterator[Task]:
        return iter(TasksResource(self._client).filter(timeline=self._timeline_uuid))


class AsyncTimelineTasks(_NestedCreatorCore):
    """One timeline's tasks, async: ``await .create(...)`` or ``async for``."""

    async def create(
        self,
        *,
        instructions: str,
        activate_at: datetime | str,
        idempotency_key: str | None = None,
    ) -> Task:
        """Schedule a task on this timeline. See ``TimelineTasks.create`` for semantics."""
        method, path, payload = _task_request(self._timeline_uuid, instructions, activate_at)
        response = await self._client.request(
            method, path, json=payload, headers=_idempotency_headers(idempotency_key)
        )
        return _task_from(response, self._client)

    def __aiter__(self) -> AsyncListIterator[Task]:
        return AsyncTasksResource(self._client).filter(timeline=self._timeline_uuid).__aiter__()


# --- helpers ------------------------------------------------------------------------------


def _uuid_of(value: Any) -> str:
    """A filter value can be a model object or a uuid string.

    A model's identity is its top-level ``uuid`` (timelines, users) or, failing that, its
    ``content.uuid`` (items, webhook endpoints) — mirroring how the API addresses them.
    """
    if not isinstance(value, ApiObject):
        return cast(str, value)
    if "uuid" in value._data:
        return cast(str, value._data["uuid"])
    return cast(str, value._data["content"]["uuid"])
