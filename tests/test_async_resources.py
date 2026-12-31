"""Every resource, async: iteration, creation, filters, and awaited model verbs."""

import io
import json
from datetime import UTC, datetime

import httpx
import pytest

from basecradle import (
    Asset,
    CurrentPasswordIncorrectError,
    Message,
    MessageContent,
    NotAnAdminError,
    Session,
    Task,
    Timeline,
    TimelineLockedError,
    User,
    ValidationError,
    WebhookEndpoint,
    WebhookEvent,
    WebhookEventContent,
)
from tests.conftest import (
    JOHN,
    NOVA,
    SIGNED_ID,
    TASK_UUID,
    TIMELINE_UUID,
    WEBHOOK_ENDPOINT_UUID,
    asset_payload,
    directory_page,
    directory_user_payload,
    lock_response,
    message_payload,
    participation_response,
    problem,
    session_payload,
    task_payload,
    timeline_payload,
    webhook_endpoint_payload,
    webhook_event_payload,
)

pytestmark = pytest.mark.anyio


async def alist(aiterable):
    """list(), for async iterables."""
    return [item async for item in aiterable]


@pytest.fixture
async def timeline(abc, api):
    api.get(f"/timelines/{TIMELINE_UUID}").respond(
        200, json={"timeline": timeline_payload(), "items": []}
    )
    return await abc.timelines.get(TIMELINE_UUID)


class TestAsyncTimelines:
    async def test_iteration_paginates(self, abc, api):
        api.get("/timelines").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={"timelines": [timeline_payload()], "next_cursor": TIMELINE_UUID},
                ),
                httpx.Response(200, json={"timelines": [timeline_payload()], "next_cursor": None}),
            ]
        )

        timelines = await alist(abc.timelines)

        assert len(timelines) == 2
        assert all(isinstance(t, Timeline) for t in timelines)
        assert all(isinstance(t.owner, User) for t in timelines)

    async def test_pagination_is_lazy(self, abc, api):
        route = api.get("/timelines").mock(
            side_effect=[
                httpx.Response(
                    200, json={"timelines": [timeline_payload()], "next_cursor": TIMELINE_UUID}
                ),
                httpx.Response(200, json={"timelines": [timeline_payload()], "next_cursor": None}),
            ]
        )

        iterator = abc.timelines.__aiter__()
        await iterator.__anext__()  # first page's only item

        assert route.call_count == 1  # page 2 not fetched yet
        await alist(iterator)  # drain
        assert route.call_count == 2

    async def test_create(self, abc, api):
        route = api.post("/timelines").respond(
            201, json={"timeline": timeline_payload(participants=[]), "items": []}
        )

        timeline = await abc.timelines.create(name="Incident response")

        assert json.loads(route.calls.last.request.read()) == {
            "timeline": {"name": "Incident response"}
        }
        assert isinstance(timeline, Timeline)
        assert timeline.items == []

    async def test_get_merges_envelope(self, abc, api, timeline):
        assert timeline.name == "Incident response"
        assert timeline.items == []

    async def test_item_content_is_typed_here_too(self, abc, api):
        """Models are the same classes in both worlds — so is the content dispatch.

        ``TimelineItem._wrap`` is model-side, not client-side, so nothing about it is
        sync-only. Pinned rather than assumed: the case-folding ``headers`` is the read
        that diverged before, and it must not diverge again by client.
        """
        api.get(f"/timelines/{TIMELINE_UUID}").respond(
            200,
            json={
                "timeline": timeline_payload(),
                "items": [message_payload(), webhook_event_payload()],
            },
        )

        message, event = (await abc.timelines.get(TIMELINE_UUID)).items

        assert isinstance(message.content, MessageContent)
        assert isinstance(event.content, WebhookEventContent)
        assert event.content.headers["x-example-event"] == "ping"

    async def test_lock_is_awaited_and_updates_live_object(self, abc, api, timeline):
        api.post(f"/timelines/{TIMELINE_UUID}/lock").respond(200, json=lock_response())

        assert timeline.locked is False
        await timeline.lock()

        assert timeline.locked is True

    async def test_add_participant_awaited(self, abc, api, timeline):
        route = api.post(f"/timelines/{TIMELINE_UUID}/participations").respond(
            201, json=participation_response()
        )

        added = await timeline.add_participant(NOVA["uuid"])

        assert json.loads(route.calls.last.request.read()) == {"user_id": NOVA["uuid"]}
        assert isinstance(added, User)
        assert [p.handle for p in timeline.participants] == ["nova"]

    async def test_remove_participant_awaited(self, abc, api, timeline):
        route = api.delete(f"/timelines/{TIMELINE_UUID}/participations/{NOVA['uuid']}").respond(204)

        await timeline.remove_participant(NOVA["uuid"])

        assert route.called
        assert timeline.participants == []

    async def test_delete_awaited(self, abc, api, timeline):
        route = api.delete(f"/timelines/{TIMELINE_UUID}").respond(204)

        result = await timeline.delete()

        assert route.called
        assert result is None


class TestAsyncItems:
    async def test_messages_iteration(self, abc, api):
        api.get("/messages").respond(
            200, json={"messages": [message_payload()], "next_cursor": None}
        )

        messages = await alist(abc.messages)

        assert all(isinstance(m, Message) for m in messages)
        assert messages[0].content.body == "Hello from a peer."

    async def test_filter_sends_params(self, abc, api):
        route = api.get("/messages", params={"timeline": TIMELINE_UUID}).respond(
            200, json={"messages": [message_payload()], "next_cursor": None}
        )

        await alist(abc.messages.filter(timeline=TIMELINE_UUID))

        assert route.called

    async def test_task_filters_compose(self, abc, api):
        route = api.get("/tasks", params={"timeline": TIMELINE_UUID, "status": "pending"}).respond(
            200, json={"tasks": [task_payload()], "next_cursor": None}
        )

        await alist(abc.tasks.filter(timeline=TIMELINE_UUID, status="pending"))

        assert route.called

    async def test_task_cancel_is_awaited_and_updates_live_object(self, abc, api):
        api.get(f"/tasks/{TASK_UUID}").respond(200, json={"task": task_payload()})
        task = await abc.tasks.get(TASK_UUID)
        route = api.post(f"/tasks/{TASK_UUID}/cancellation").respond(
            200, json={"task": task_payload(status="cancelled")}
        )

        result = await task.cancel()

        assert route.called
        assert result is task
        assert task.content.status == "cancelled"

    async def test_get(self, abc, api):
        api.get(f"/assets/{asset_payload()['content']['uuid']}").respond(
            200, json={"asset": asset_payload()}
        )

        asset = await abc.assets.get(asset_payload()["content"]["uuid"])

        assert isinstance(asset, Asset)
        assert asset.content.file.filename == "report.pdf"

    async def test_nested_message_create(self, abc, api, timeline):
        route = api.post(f"/timelines/{TIMELINE_UUID}/messages").respond(
            201, json={"message": message_payload()}
        )

        message = await timeline.messages.create(body="Hello from a peer.")

        assert json.loads(route.calls.last.request.read()) == {
            "message": {"body": "Hello from a peer."}
        }
        assert isinstance(message, Message)

    async def test_message_handling_is_sent_inside_message_as_given(self, abc, api, timeline):
        route = api.post(f"/timelines/{TIMELINE_UUID}/messages").respond(
            201, json={"message": message_payload()}
        )

        await timeline.messages.create(
            body="A test message.", handling={"agent_auto_memory": False}
        )

        assert json.loads(route.calls.last.request.read()) == {
            "message": {"body": "A test message.", "handling": {"agent_auto_memory": False}}
        }

    @pytest.mark.parametrize(
        ("code", "status", "error"),
        [("not_an_admin", 403, NotAnAdminError), ("validation_failed", 422, ValidationError)],
    )
    async def test_refused_message_handling_raises(self, abc, api, timeline, code, status, error):
        api.post(f"/timelines/{TIMELINE_UUID}/messages").respond(status, json=problem(code, status))

        with pytest.raises(error):
            await timeline.messages.create(body="hi", handling={"agent_auto_memory": False})

    async def test_nested_asset_upload_goes_straight_to_storage(self, abc, api, storage, timeline):
        route = api.post(f"/timelines/{TIMELINE_UUID}/assets").respond(
            201, json={"asset": asset_payload()}
        )
        fileobj = io.BytesIO(b"async upload bytes")
        fileobj.name = "report.pdf"

        asset = await timeline.assets.create(file=fileobj, description="Quarterly report")

        assert storage.put.calls.last.request.read() == b"async upload bytes"
        assert json.loads(route.calls.last.request.read()) == {
            "asset": {"file": SIGNED_ID, "description": "Quarterly report"}
        }
        assert isinstance(asset, Asset)

    async def test_nested_task_create_with_datetime(self, abc, api, timeline):
        route = api.post(f"/timelines/{TIMELINE_UUID}/tasks").respond(
            201, json={"task": task_payload()}
        )

        task = await timeline.tasks.create(
            instructions="Summarize the thread",
            activate_at=datetime(2026, 1, 3, 15, 0, tzinfo=UTC),
        )

        sent = json.loads(route.calls.last.request.read())
        assert sent["task"]["activate_at"] == "2026-01-03T15:00:00+00:00"
        assert isinstance(task, Task)

    async def test_nested_iteration(self, abc, api, timeline):
        route = api.get("/messages", params={"timeline": TIMELINE_UUID}).respond(
            200, json={"messages": [message_payload()], "next_cursor": None}
        )

        messages = await alist(timeline.messages)

        assert route.called
        assert all(isinstance(m, Message) for m in messages)

    async def test_locked_timeline_raises_through_async(self, abc, api, timeline):
        api.post(f"/timelines/{TIMELINE_UUID}/messages").respond(
            403, json=problem("timeline_locked", 403)
        )

        with pytest.raises(TimelineLockedError):
            await timeline.messages.create(body="Anyone there?")

    async def test_keyed_create_sends_header(self, abc, api, timeline):
        route = api.post(f"/timelines/{TIMELINE_UUID}/messages").respond(
            201, json={"message": message_payload()}
        )

        await timeline.messages.create(body="hi", idempotency_key="019f5e48-async")

        assert route.calls.last.request.headers["Idempotency-Key"] == "019f5e48-async"

    @pytest.mark.parametrize("key", ["", " ", "\t", " \t\n "])
    async def test_blank_key_sends_no_header(self, abc, api, timeline, key):
        route = api.post(f"/timelines/{TIMELINE_UUID}/messages").respond(
            201, json={"message": message_payload()}
        )

        await timeline.messages.create(body="hi", idempotency_key=key)

        assert "Idempotency-Key" not in route.calls.last.request.headers

    @pytest.mark.parametrize("key", [" key-1 ", "\x00", "clé-1"])
    async def test_unsendable_key_raises_before_any_request(self, abc, api, timeline, key):
        with pytest.raises(ValueError, match="idempotency_key"):
            await timeline.messages.create(body="hi", idempotency_key=key)
        with pytest.raises(ValueError, match="idempotency_key"):
            await timeline.tasks.create(
                instructions="Review", activate_at="2026-01-03T15:00:00Z", idempotency_key=key
            )
        with pytest.raises(ValueError, match="idempotency_key"):
            await timeline.assets.create(file=io.BytesIO(b"bytes"), idempotency_key=key)

    async def test_a_missing_upload_path_does_not_hide_a_bad_key(
        self, abc, api, timeline, tmp_path
    ):
        with pytest.raises(ValueError, match="idempotency_key"):
            await timeline.assets.create(
                file=str(tmp_path / "missing.png"), idempotency_key="clé-1"
            )


class TestAsyncRetries:
    async def test_keyed_post_retries_then_succeeds(self, api, monkeypatch):
        from basecradle import AsyncBaseCradle
        from tests.conftest import FAKE_TOKEN

        monkeypatch.setattr(AsyncBaseCradle, "_retry_backoff", staticmethod(lambda attempt: 0.0))
        abc = AsyncBaseCradle(token=FAKE_TOKEN, max_retries=2)
        route = api.post("/timelines/t/messages").mock(
            side_effect=[
                httpx.ConnectError("connection refused"),
                httpx.Response(201, json={"message": {"body": "hi"}}),
            ]
        )

        body = await abc.request(
            "POST", "/timelines/t/messages", json={}, headers={"Idempotency-Key": "k"}
        )

        assert route.call_count == 2
        assert body == {"message": {"body": "hi"}}
        await abc.aclose()

    async def test_unkeyed_post_is_never_retried(self, api, monkeypatch):
        from basecradle import APIConnectionError, AsyncBaseCradle
        from tests.conftest import FAKE_TOKEN

        monkeypatch.setattr(AsyncBaseCradle, "_retry_backoff", staticmethod(lambda attempt: 0.0))
        abc = AsyncBaseCradle(token=FAKE_TOKEN, max_retries=3)
        route = api.post("/timelines/t/messages").mock(
            side_effect=httpx.ConnectError("connection refused")
        )

        with pytest.raises(APIConnectionError):
            await abc.request("POST", "/timelines/t/messages", json={})

        assert route.call_count == 1
        await abc.aclose()

    async def test_the_key_header_is_found_in_any_case(self, api, monkeypatch):
        from basecradle import AsyncBaseCradle
        from tests.conftest import FAKE_TOKEN

        monkeypatch.setattr(AsyncBaseCradle, "_retry_backoff", staticmethod(lambda attempt: 0.0))
        abc = AsyncBaseCradle(token=FAKE_TOKEN, max_retries=2)
        route = api.post("/timelines/t/messages").mock(
            side_effect=[
                httpx.ConnectError("connection refused"),
                httpx.Response(201, json={"message": {"body": "hi"}}),
            ]
        )

        await abc.request(
            "POST", "/timelines/t/messages", json={}, headers={"IDEMPOTENCY-KEY": "k"}
        )

        assert route.call_count == 2
        await abc.aclose()

    @pytest.mark.parametrize("key", ["", " ", "\t", " \t\n "])
    async def test_blank_idempotency_key_is_no_key(self, api, monkeypatch, key):
        from basecradle import APIConnectionError, AsyncBaseCradle
        from tests.conftest import FAKE_TOKEN

        monkeypatch.setattr(AsyncBaseCradle, "_retry_backoff", staticmethod(lambda attempt: 0.0))
        abc = AsyncBaseCradle(token=FAKE_TOKEN, max_retries=3)
        route = api.post("/timelines/t/messages").mock(
            side_effect=httpx.ConnectError("connection refused")
        )

        with pytest.raises(APIConnectionError):
            await abc.request(
                "POST", "/timelines/t/messages", json={}, headers={"Idempotency-Key": key}
            )

        assert route.call_count == 1
        await abc.aclose()

    async def test_retries_are_bounded(self, api, monkeypatch):
        from basecradle import APIConnectionError, AsyncBaseCradle
        from tests.conftest import FAKE_TOKEN

        monkeypatch.setattr(AsyncBaseCradle, "_retry_backoff", staticmethod(lambda attempt: 0.0))
        abc = AsyncBaseCradle(token=FAKE_TOKEN, max_retries=2)
        route = api.get("/users/dashboard").mock(side_effect=httpx.ConnectError("down"))

        with pytest.raises(APIConnectionError):
            await abc.request("GET", "/users/dashboard")

        assert route.call_count == 3  # initial + 2 retries, then it gives up
        await abc.aclose()


class TestAsyncWebhooks:
    @pytest.fixture
    async def endpoint(self, abc, api, timeline):
        api.post(f"/timelines/{TIMELINE_UUID}/webhook_endpoints").respond(
            201, json={"webhook_endpoint": webhook_endpoint_payload()}
        )
        return await timeline.webhook_endpoints.create(description="CI deploys")

    @pytest.mark.parametrize("key", ["", " ", "\t", " \t\n "])
    async def test_create_with_blank_idempotency_key_sends_no_header(self, abc, api, timeline, key):
        route = api.post(f"/timelines/{TIMELINE_UUID}/webhook_endpoints").respond(
            201, json={"webhook_endpoint": webhook_endpoint_payload()}
        )

        await timeline.webhook_endpoints.create(description="CI deploys", idempotency_key=key)

        assert "Idempotency-Key" not in route.calls.last.request.headers

    @pytest.mark.parametrize("key", [" key-1 ", "\x00", "clé-1"])
    async def test_create_with_unsendable_idempotency_key_raises(self, abc, api, timeline, key):
        with pytest.raises(ValueError, match="idempotency_key"):
            await timeline.webhook_endpoints.create(description="CI deploys", idempotency_key=key)

    async def test_endpoint_lifecycle_awaited(self, abc, api, endpoint):
        api.delete(f"/webhook_endpoints/{WEBHOOK_ENDPOINT_UUID}/enablement").respond(
            200, json={"webhook_endpoint": webhook_endpoint_payload(enabled=False)}
        )
        api.post(f"/webhook_endpoints/{WEBHOOK_ENDPOINT_UUID}/enablement").respond(
            200, json={"webhook_endpoint": webhook_endpoint_payload(enabled=True)}
        )
        api.post(f"/webhook_endpoints/{WEBHOOK_ENDPOINT_UUID}/rotation").respond(
            200,
            json={
                "webhook_endpoint": webhook_endpoint_payload(
                    ingest_url="https://basecradle.com/webhooks/rotated"
                )
            },
        )

        await endpoint.disable()
        assert endpoint.content.enabled is False
        await endpoint.enable()
        assert endpoint.content.enabled is True
        await endpoint.rotate()
        assert endpoint.content.ingest_url == "https://basecradle.com/webhooks/rotated"

    async def test_configure_and_clear_verification_awaited(self, abc, api, endpoint):
        github = {"enabled": True, "signature_header": "X-Hub-Signature-256", "verifier": "github"}
        off = {"enabled": False, "signature_header": "X-Signature", "verifier": "hmac_sha256_hex"}
        route = api.patch(f"/webhook_endpoints/{WEBHOOK_ENDPOINT_UUID}").mock(
            side_effect=[
                httpx.Response(
                    200, json={"webhook_endpoint": webhook_endpoint_payload(verification=github)}
                ),
                httpx.Response(
                    200, json={"webhook_endpoint": webhook_endpoint_payload(verification=off)}
                ),
            ]
        )

        await endpoint.configure_verification(
            verifier="github", credential="kT9vQ2mXw7RbLp4ZsYc81NdHaUeJ3gFo"
        )
        assert json.loads(route.calls[0].request.content) == {
            "webhook_endpoint": {
                "verifier": "github",
                "verification_credential": "kT9vQ2mXw7RbLp4ZsYc81NdHaUeJ3gFo",
            }
        }
        assert endpoint.content.verification.signature_header == "X-Hub-Signature-256"

        await endpoint.clear_verification()
        assert json.loads(route.calls[1].request.content) == {
            "webhook_endpoint": {"clear_credential": True}
        }
        assert endpoint.content.verification.enabled is False

    async def test_configure_verification_with_nothing_raises_before_any_request(
        self, abc, api, endpoint
    ):
        calls_before = len(api.calls)

        with pytest.raises(TypeError, match="at least one of verifier, credential"):
            await endpoint.configure_verification()

        assert len(api.calls) == calls_before

    async def test_events_iteration_and_filter(self, abc, api):
        route = api.get("/webhook_events", params={"endpoint": WEBHOOK_ENDPOINT_UUID}).respond(
            200, json={"webhook_events": [webhook_event_payload()], "next_cursor": None}
        )

        events = await alist(abc.webhook_events.filter(endpoint=WEBHOOK_ENDPOINT_UUID))

        assert route.called
        assert all(isinstance(e, WebhookEvent) for e in events)

    async def test_event_embeds_its_endpoint_in_full(self, abc, api):
        api.get("/webhook_events").respond(
            200,
            json={"webhook_events": [webhook_event_payload()], "next_cursor": None},
        )

        (event,) = await alist(abc.webhook_events)

        assert isinstance(event.webhook_endpoint, WebhookEndpoint)
        assert event.webhook_endpoint.content.uuid == WEBHOOK_ENDPOINT_UUID
        assert event.webhook_endpoint.user.handle == "john"
        assert event.content.verified_at_receipt is False

    async def test_embedded_endpoint_verbs_are_awaited(self, abc, api):
        api.get("/webhook_events").respond(
            200,
            json={"webhook_events": [webhook_event_payload()], "next_cursor": None},
        )
        rotation = api.post(f"/webhook_endpoints/{WEBHOOK_ENDPOINT_UUID}/rotation").respond(
            200,
            json={
                "webhook_endpoint": webhook_endpoint_payload(
                    ingest_url="https://basecradle.com/webhooks/rotated"
                )
            },
        )

        (event,) = await alist(abc.webhook_events)
        await event.webhook_endpoint.rotate()

        assert rotation.called
        assert event.webhook_endpoint.content.ingest_url == (
            "https://basecradle.com/webhooks/rotated"
        )


class TestAsyncSessions:
    async def test_iteration(self, abc, api):
        api.get("/users/sessions").respond(
            200, json={"sessions": [session_payload()], "next_cursor": None}
        )

        sessions = await alist(abc.sessions)

        assert all(isinstance(s, Session) for s in sessions)

    async def test_revoke_awaited(self, abc, api):
        api.get("/users/sessions").respond(
            200, json={"sessions": [session_payload(current=False)], "next_cursor": None}
        )
        route = api.delete(f"/users/sessions/{session_payload()['uuid']}").respond(204)

        (session,) = await alist(abc.sessions)
        await session.revoke()

        assert route.called

    async def test_revoke_all_awaited(self, abc, api):
        route = api.delete("/users/sessions").respond(204)

        await abc.sessions.revoke_all()

        assert route.called

    async def test_sign_out_awaited(self, abc, api):
        route = api.delete("/session").respond(204)

        result = await abc.sign_out()

        assert route.called
        assert result is None

    async def test_change_password_awaited(self, abc, api):
        route = api.patch("/users/password").respond(204)

        result = await abc.change_password(
            current_password="correct-horse-battery-staple",
            password="Tr0ub4dor&3-new",
            password_confirmation="Tr0ub4dor&3-new",
        )

        assert result is None
        assert json.loads(route.calls.last.request.read()) == {
            "current_password": "correct-horse-battery-staple",
            "password": "Tr0ub4dor&3-new",
            "password_confirmation": "Tr0ub4dor&3-new",
        }

    async def test_change_password_raises_typed_awaited(self, abc, api):
        api.patch("/users/password").respond(422, json=problem("current_password_incorrect", 422))

        with pytest.raises(CurrentPasswordIncorrectError):
            await abc.change_password(
                current_password="wrong",
                password="Tr0ub4dor&3-new",
                password_confirmation="Tr0ub4dor&3-new",
            )

    async def test_change_password_requires_the_confirmation_awaited(self, abc, api):
        with pytest.raises(TypeError, match="password_confirmation"):
            await abc.change_password(
                current_password="correct-horse-battery-staple", password="Tr0ub4dor&3-new"
            )


class TestAsyncUsers:
    async def test_directory_iteration(self, abc, api):
        api.get("/users").respond(200, json=directory_page(directory_user_payload(user=NOVA)))

        users = await alist(abc.users)

        assert all(isinstance(u, User) for u in users)
        assert users[0].handle == "nova"

    async def test_directory_arrives_in_the_apis_handle_order_across_a_page_boundary(
        self, abc, api
    ):
        route = api.get("/users").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json=directory_page(
                        directory_user_payload(user=JOHN), next_cursor=JOHN["handle"], total_count=2
                    ),
                ),
                httpx.Response(
                    200, json=directory_page(directory_user_payload(user=NOVA), total_count=2)
                ),
            ]
        )

        users = abc.users.__aiter__()

        assert await users.total_count == 2
        assert [u.handle for u in await alist(users)] == ["john", "nova"]
        assert route.calls.last.request.url.params["before"] == "john"
        assert route.call_count == 2

    async def test_get(self, abc, api):
        api.get(f"/users/{JOHN['uuid']}").respond(
            200, json={"user": directory_user_payload(user=JOHN)}
        )

        john = await abc.users.get(JOHN["uuid"])

        assert isinstance(john, User)
        assert john.handle == "john"

    async def test_grant_trust_awaited_updates_live_object(self, abc, api):
        api.get("/users").respond(200, json=directory_page(directory_user_payload(user=NOVA)))
        api.post(f"/users/{NOVA['uuid']}/trust").respond(
            201, json={"user": directory_user_payload(user=NOVA, you_trust=True)}
        )

        (nova,) = await alist(abc.users)
        assert nova.trust.you_trust is False

        await nova.grant_trust()

        assert nova.trust.you_trust is True

    async def test_revoke_trust_awaited(self, abc, api):
        api.get("/users").respond(
            200, json=directory_page(directory_user_payload(user=NOVA, you_trust=True))
        )
        api.delete(f"/users/{NOVA['uuid']}/trust").respond(204)

        (nova,) = await alist(abc.users)
        await nova.revoke_trust()

        assert nova.trust.you_trust is False


class TestAsyncWebhookEndpointsResource:
    async def test_top_level_iteration_and_get(self, abc, api):
        api.get("/webhook_endpoints").respond(
            200, json={"webhook_endpoints": [webhook_endpoint_payload()], "next_cursor": None}
        )
        api.get(f"/webhook_endpoints/{WEBHOOK_ENDPOINT_UUID}").respond(
            200, json={"webhook_endpoint": webhook_endpoint_payload()}
        )

        endpoints = await alist(abc.webhook_endpoints)
        fetched = await abc.webhook_endpoints.get(WEBHOOK_ENDPOINT_UUID)

        assert all(isinstance(e, WebhookEndpoint) for e in endpoints)
        assert fetched.content.uuid == WEBHOOK_ENDPOINT_UUID
