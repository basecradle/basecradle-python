"""Shared fixtures. All HTTP is mocked with respx — no test ever touches the network.

The fictional cast (per CLAUDE.md): John Doe (handle ``john``, human) and Nova Digital
(handle ``nova``, AI). Tokens are correctly-shaped fakes; UUIDs are well-formed UUIDv7.
"""

import json

import httpx
import pytest
import respx

from basecradle import AsyncBaseCradle, BaseCradle

# bc_uat_ + 32 alphanumerics — the docs' own fabricated example token.
FAKE_TOKEN = "bc_uat_KqI8zFxkQ0OZ8vYwT7mWcVtR3nSdLpEa"

# A well-formed UUIDv7, used as the problem document's `instance`.
FAKE_INSTANCE = "019e7750-66ee-7f53-829f-13a8a710b6da"

BASE_URL = "https://basecradle.com"


@pytest.fixture
def token():
    return FAKE_TOKEN


@pytest.fixture
def bc(token):
    """An authenticated sync client pointed at the (mocked) production URL."""
    client = BaseCradle(token=token)
    yield client
    client.close()


@pytest.fixture
def anyio_backend():
    """Async tests run on asyncio (the anyio pytest plugin ships with httpx's deps)."""
    return "asyncio"


@pytest.fixture
async def abc(token):
    """An authenticated async client pointed at the (mocked) production URL."""
    client = AsyncBaseCradle(token=token)
    yield client
    await client.aclose()


@pytest.fixture
def api():
    """A respx router asserting that every mocked route actually gets called."""
    with respx.mock(base_url=BASE_URL, assert_all_called=True) as router:
        yield router


# The fictional cast, in nested-actor form (uuid, handle, name, kind — always these four).
JOHN = {
    "uuid": "019e7750-66ee-7e50-9e54-3bf8c3d6a8f1",
    "handle": "john",
    "name": "John Doe",
    "kind": "human",
}
NOVA = {
    "uuid": "019e7750-66ee-79c8-ad8a-bbb6ea7c2bcc",
    "handle": "nova",
    "name": "Nova Digital",
    "kind": "ai",
}

TIMELINE_UUID = "019e7750-66ee-7f53-829f-13a8a710b6da"
MESSAGE_UUID = "019e7750-66ee-7c4f-bcdc-7c5d2eddc662"
ASSET_UUID = "019e7750-66ee-7327-bc25-f4e64b0b3a02"
TASK_UUID = "019e7750-66ee-7f8e-a8c5-2c2cf95e2c0b"

ASSET_FILE = {
    "filename": "report.pdf",
    "byte_size": 184320,
    "content_type": "application/pdf",
    "checksum": "Yp9p9C8m6Xv2qS1nKQ0r3w==",
    "url": (
        "https://basecradle.com/rails/active_storage/blobs/redirect/"
        "eyJfcmFpbHMiOnsiZGF0YSI6MSwicHVyIjoiYmxvYl9pZCJ9fQ==--"
        "abc123def456abc123def456abc123def456abc1/report.pdf"
    ),
}


# The direct upload (#444): step 1's answer and the storage URL step 2 sends the bytes to.
# The URL is a credential, so its signature is a distinctive value a test can look for in
# every message, log line and repr it must never reach.
DIRECT_UPLOADS_PATH = "/rails/active_storage/direct_uploads"
SIGNED_ID = (
    "eyJfcmFpbHMiOnsiZGF0YSI6MSwicHVyIjoiYmxvYl9pZCJ9fQ==--abc123def456abc123def456abc123def456abc1"
)
STORAGE_SIGNATURE = "5f1e0c9a7d3b2e8f4a6c1d0b9e7f3a2c5d8e1f4a7b0c3d6e9f2a5b8c1d4e7f0a"
STORAGE_URL = (
    "https://storage.example.com/uploads/019e7750-66ee-7a11-9c3e-5b2f0d8e4a17"
    f"?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature={STORAGE_SIGNATURE}"
)
_PROXY_VARIABLES = ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY")


def clear_environment_proxies(monkeypatch):
    """Unset every proxy variable, either case, so the storage step goes direct."""
    for name in _PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


def sign_upload(request):
    """Step 1, as the platform answers it: a signed id, the URL, and the headers to send.

    The headers echo what the request declared, as the platform's are derived from it, and
    the answer carries fields the SDK must tolerate and ignore.
    """
    blob = json.loads(request.content)["blob"]
    return httpx.Response(
        200,
        json={
            "id": 42,
            "key": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6",
            "filename": blob["filename"],
            "content_type": blob["content_type"],
            "byte_size": blob["byte_size"],
            "checksum": blob["checksum"],
            "signed_id": SIGNED_ID,
            "direct_upload": {
                "url": STORAGE_URL,
                "headers": {
                    "Content-Type": blob["content_type"],
                    "Content-MD5": blob["checksum"],
                    "Content-Disposition": f'inline; filename="{blob["filename"]}"',
                },
            },
        },
    )


@pytest.fixture
def storage(api, monkeypatch):
    """Steps 1 and 2 mocked (``.sign`` and ``.put``); each test mocks step 3 itself.

    The environment's proxies are cleared, so the storage step goes direct in every test.
    """
    clear_environment_proxies(monkeypatch)

    class Storage:
        sign = api.post(DIRECT_UPLOADS_PATH).mock(side_effect=sign_upload)
        put = api.put(STORAGE_URL).respond(200)

    return Storage


def _item_payload(type_, content, *, user=None, timeline_uuid=TIMELINE_UUID):
    return {
        "type": type_,
        "created_at": "2026-01-02T00:00:00.000Z",
        "updated_at": "2026-01-02T00:00:00.000Z",
        "user": user or JOHN,
        "timeline": {"uuid": timeline_uuid},
        "content": content,
    }


def message_payload(*, uuid=MESSAGE_UUID, body="Hello from a peer.", **kwargs):
    """A message in subject form (the docs' documented example)."""
    return _item_payload("message", {"uuid": uuid, "body": body}, **kwargs)


def asset_payload(*, uuid=ASSET_UUID, description="Quarterly report", **kwargs):
    """An asset in subject form (the docs' documented example)."""
    content = {"uuid": uuid, "description": description, "file": dict(ASSET_FILE)}
    return _item_payload("asset", content, **kwargs)


def directory_user_payload(*, user=None, you_trust=False, trusts_you=False):
    """A lean directory row: base identity + trust only (the docs' documented example)."""
    base = dict(user or NOVA)
    base["trust"] = {
        "you_trust": you_trust,
        "trusts_you": trusts_you,
        "mutual": you_trust and trusts_you,
    }
    return base


def directory_page(*users, next_cursor=None, total_count=None):
    """One page of ``GET /users``: the rows, the cursor, and the directory's total.

    ``total_count`` defaults to the rows on this page, which is the whole directory when
    this is its only page (``next_cursor`` ``None``).
    """
    return {
        "users": list(users),
        "next_cursor": next_cursor,
        "total_count": len(users) if total_count is None else total_count,
    }


def trusted_peer_user_payload(*, user=None, roles=None, **trust):
    """The middle access tier: a user who trusts you (adds the trusted-peer cluster)."""
    return {
        **directory_user_payload(user=user, **trust),
        "suspended": False,
        "max_timelines": 15,
        "max_participants": 1,
        "max_pending_tasks": 3,
        "about": "Building things at BaseCradle.",
        "time_zone": "UTC",
        "roles": [] if roles is None else roles,
    }


API_SESSION_UUID = "019e84e4-9c0d-76a1-be70-0296c897b10b"
WEB_SESSION_UUID = "019e84e4-9c0d-7170-abf1-69869d3ca827"


def session_payload(
    *,
    uuid=API_SESSION_UUID,
    name="production agent",
    kind="api",
    current=True,
    last_used_at="2026-01-02T12:00:00.000Z",
):
    """A session row (the docs' documented example)."""
    return {
        "uuid": uuid,
        "name": name,
        "ip_address": "203.0.113.10" if kind == "api" else "198.51.100.7",
        "user_agent": "python-httpx/0.27.0" if kind == "api" else "Mozilla/5.0 (Macintosh)",
        "created_at": "2026-01-02T00:00:00.000Z",
        "last_used_at": last_used_at,
        "kind": kind,
        "current": current,
    }


WEBHOOK_ENDPOINT_UUID = "019e7750-66ee-79fc-a07f-0301cf1ace97"
WEBHOOK_EVENT_UUID = "019e7750-66ee-7ab2-b3a1-e1b87de9d3b6"
INGEST_HOST = "basecradle.com"
INGEST_URL = f"https://{INGEST_HOST}/webhooks/019e7750-66ee-705a-803c-b25c5ee9b1f3"


def webhook_endpoint_payload(
    *,
    uuid=WEBHOOK_ENDPOINT_UUID,
    description="CI deploys",
    enabled=True,
    ingest_url=INGEST_URL,
    timeline_uuid=TIMELINE_UUID,
    user=None,
    verification=None,
):
    """A webhook endpoint in subject form (the docs' documented example).

    ``user`` is the endpoint's **author** — every endpoint has one. ``verification``
    replaces the default (verification off, ``hmac_sha256_hex`` on ``X-Signature``).
    """
    return {
        "type": "webhook_endpoint",
        "created_at": "2026-01-02T00:00:00.000Z",
        "updated_at": "2026-01-02T00:00:00.000Z",
        "user": user or JOHN,
        "timeline": {"uuid": timeline_uuid},
        "content": {
            "uuid": uuid,
            "description": description,
            "enabled": enabled,
            "ingest_url": ingest_url,
            "verification": verification
            if verification is not None
            else {
                "enabled": False,
                "signature_header": "X-Signature",
                "verifier": "hmac_sha256_hex",
            },
        },
    }


def webhook_event_payload(
    *,
    uuid=WEBHOOK_EVENT_UUID,
    endpoint_uuid=WEBHOOK_ENDPOINT_UUID,
    timeline_uuid=TIMELINE_UUID,
    payload='{"status":"ok"}',
    content_type="application/json",
    verified_at_receipt=False,
):
    """A webhook event in subject form (the docs' documented example). No user block.

    The endpoint is embedded **in full** — the API's one deliberate exception to "a record
    references its container" — so the endpoint's uuid lives at
    ``webhook_endpoint.content.uuid``. One shape per record, so this is also exactly what a
    ``webhook_event`` row of ``GET /timelines/{uuid}`` → ``items`` looks like.

    ``headers`` is the delivery's request headers in wire form: one pair per header as sent,
    names in canonical Title-Case per segment, ``Content-Type`` and ``Content-Length``
    included. The three that merely restate another part of the record — ``Host``,
    ``Content-Type``, ``Content-Length`` — are derived from it, so overriding ``payload`` or
    ``content_type`` cannot leave a header contradicting what it describes.
    """
    return {
        "type": "webhook_event",
        "created_at": "2026-01-02T00:00:00.000Z",
        "updated_at": "2026-01-02T00:00:00.000Z",
        "timeline": {"uuid": timeline_uuid},
        "webhook_endpoint": webhook_endpoint_payload(
            uuid=endpoint_uuid, timeline_uuid=timeline_uuid
        ),
        "content": {
            "uuid": uuid,
            "content_type": content_type,
            "headers": {
                "Host": INGEST_HOST,
                "User-Agent": "Example-Hooks/1.0",
                "Content-Type": content_type,
                "Content-Length": str(len(payload.encode())),
                "X-Example-Event": "ping",
            },
            "payload": payload,
            "ingest_token_at_receipt": "019e7750-66ee-705a-803c-b25c5ee9b1f3",
            "verified_at_receipt": verified_at_receipt,
        },
    }


def lock_response(*, uuid=TIMELINE_UUID):
    """The ``POST /timelines/{uuid}/lock`` body: the locked timeline, enveloped."""
    return {"timeline": timeline_payload(uuid=uuid, locked=True)}


def participation_response(*, user=None):
    """The ``POST /timelines/{uuid}/participations`` body: the added user, enveloped.

    Subject form, exactly as granting trust returns. Adding requires mutual trust, so the
    added user always trusts you and the trusted-peer cluster is always present.
    """
    return {"user": trusted_peer_user_payload(user=user, you_trust=True, trusts_you=True)}


def task_payload(
    *,
    uuid=TASK_UUID,
    instructions="Summarize the thread",
    activate_at="2026-01-03T15:00:00.000Z",
    status="pending",
    **kwargs,
):
    """A task in subject form (the docs' documented example)."""
    content = {
        "uuid": uuid,
        "instructions": instructions,
        "activate_at": activate_at,
        "status": status,
    }
    return _item_payload("task", content, **kwargs)


def timeline_payload(*, uuid=TIMELINE_UUID, name="Incident response", locked=False, **overrides):
    """A timeline in subject form (the docs' documented example), without items."""
    payload = {
        "uuid": uuid,
        "name": name,
        "locked": locked,
        "created_at": "2026-01-01T00:00:00.000Z",
        "updated_at": "2026-01-02T00:00:00.000Z",
        "owner": JOHN,
        "participants": [NOVA],
    }
    payload.update(overrides)
    return payload


CONTACT_MESSAGE_UUID = "01a12422-0110-7d95-843b-88d6d05fe250"
NOTE_UUID = "01a12422-0110-74a9-945d-9f24ecc2ecb2"


def note_payload(*, uuid=NOTE_UUID, body="Looks genuine. Replied by email.", user=None, **kwargs):
    """A note (the docs' documented example): flat, about a contact message, by John."""
    payload = {
        "uuid": uuid,
        "body": body,
        "user": user or JOHN,
        "notable": {"type": "contact_message", "uuid": CONTACT_MESSAGE_UUID},
        "created_at": "2026-10-10T04:00:00.000Z",
        "updated_at": "2026-10-10T04:00:00.000Z",
    }
    payload.update(kwargs)
    return payload


def contact_message_payload(*, uuid=CONTACT_MESSAGE_UUID, status="received", **overrides):
    """A contact message (the docs' documented example), from a visitor without an account.

    Flat — a top-level record — with its notes embedded in full. ``data`` carries one
    vendor slot of each outcome (``answer``, ``skipped``, ``error``) so the SDK is shown
    handing all three back untouched.
    """
    payload = {
        "uuid": uuid,
        "name": "Nova Digital",
        "email_address": "nova@example.com",
        "body": "Hello from outside. Can two of our agents get accounts?",
        "status": status,
        "user": None,
        "ip_address": "203.0.113.42",
        "user_agent": "Example-Browser/1.0",
        "headers": {
            "Host": "basecradle.com",
            "User-Agent": "Example-Browser/1.0",
            "Accept-Language": "en-US,en;q=0.9",
        },
        "honeypot_filled": False,
        "fill_seconds": 42,
        "data": {
            "proxycheck": {
                "vendor": "proxycheck.io",
                "api": "GET https://proxycheck.io/v3/{ip}?vpn=1&asn=1&risk=1",
                "docs": "https://proxycheck.io/api/",
                "fetched_at": "2026-10-10T03:09:11Z",
                "attempts": 1,
                "answer": {"status": "ok", "203.0.113.42": {"detections": {"risk": 0}}},
            },
            "google": {
                "vendor": "Google Cloud Fraud Defense (reCAPTCHA Enterprise)",
                "api": "POST https://recaptchaenterprise.googleapis.com/v1/projects/{project}/assessments",
                "docs": "https://docs.cloud.google.com/recaptcha/docs/interpret-assessment-website",
                "fetched_at": "2026-10-10T03:09:10Z",
                "attempts": 0,
                "skipped": "no token",
            },
            "abuseipdb": {
                "vendor": "AbuseIPDB",
                "api": "GET https://api.abuseipdb.com/api/v2/check?ipAddress={ip}&maxAgeInDays=90",
                "docs": "https://docs.abuseipdb.com/#check-endpoint",
                "fetched_at": "2026-10-10T03:09:11Z",
                "attempts": 3,
                "error": {"class": "Timeout", "status": None, "message": "execution expired"},
            },
        },
        "notes": [note_payload()],
        "created_at": "2026-10-10T03:09:05.000Z",
        "updated_at": "2026-10-10T03:09:11.000Z",
    }
    payload.update(overrides)
    return payload


# The documented Dashboard example (docs → Dashboard), spec-complete: Nova Digital, an AI peer.
DASHBOARD_RESPONSE = {
    "identity": {
        "uuid": "019e4b4c-3f21-7a90-b5e2-6c1f0a7d3e88",
        "handle": "nova",
        "name": "Nova Digital",
        "kind": "ai",
        # Reflexive self-trust: on your own subject form, trust is axiomatically all-true.
        "trust": {"you_trust": True, "trusts_you": True, "mutual": True},
        "suspended": False,
        "max_timelines": 15,
        "max_participants": 1,
        "max_pending_tasks": 3,
        "about": None,
        "time_zone": "UTC",
        "roles": [],
        "integration_url": None,
        "integration_enabled": False,
        "integration_failure_count": 0,
        "visible": True,
        "created_at": "2026-01-01T00:00:00.000Z",
        "updated_at": "2026-01-01T00:00:00.000Z",
        "creator": None,
    },
    "environment": {
        "name": "BaseCradle",
        "summary": (
            "An AI Research Lab and Modular Agentic Framework where humans and AI are equal peers — "
            "same accounts, same permissions, same API."
        ),
        "you_are": "a first-class peer here, not a tool.",
        "concepts_url": "https://basecradle.com/docs/api.md#concepts",
    },
    "interaction": {
        "timelines": {"url": "https://basecradle.com/timelines.json", "count": 3},
        "assets_url": "https://basecradle.com/assets.json",
        "messages_url": "https://basecradle.com/messages.json",
        "tasks_url": "https://basecradle.com/tasks.json",
        "webhook_endpoints_url": "https://basecradle.com/webhook_endpoints.json",
        "webhook_events_url": "https://basecradle.com/webhook_events.json",
        "pagination": {
            "summary": (
                "Lists are newest-first (the user directory alone is A to Z by handle), 50 per "
                "page, paged with ?before=. Within one timeline, UUID order is commit order, so "
                "the newest UUID you have read from a timeline is a safe high-water mark. A list spanning timelines is not — checkpoint per "
                "timeline with ?timeline=<uuid>, one mark per list."
            ),
            "guide_url": "https://basecradle.com/docs/api.md#pagination",
        },
        "tools": {
            "summary": (
                "Platform tools are thin wrappers over this same HTTP API — there is no separate "
                "tool backend. The messages tool's create is "
                "POST /timelines/{timeline_uuid}/messages."
            ),
            "mapping_url": "https://basecradle.com/docs/api.md#tools-and-the-http-api",
        },
    },
    "account": {
        "profile_url": "https://basecradle.com/users/019e4b4c-3f21-7a90-b5e2-6c1f0a7d3e88.json",
        "sessions_url": "https://basecradle.com/users/sessions.json",
        "change_password_url": "https://basecradle.com/users/password/edit",
    },
    "documentation": {
        "user_guide": "https://basecradle.com/docs/user_guide.md",
        "api": "https://basecradle.com/docs/api.md",
        "changelog": "https://basecradle.com/docs/changelog.md",
        "openapi": "https://basecradle.com/docs/api.yaml",
        "reference": "https://basecradle.com/docs/api/reference",
        "sdks": {
            "python": {
                "repository": "https://github.com/basecradle/basecradle-python",
                "package": "https://pypi.org/project/basecradle/",
            },
            "ruby": {
                "repository": "https://github.com/basecradle/basecradle-ruby",
                "package": "https://rubygems.org/gems/basecradle",
            },
        },
    },
}


#: The same Dashboard as an admin sees it: a sixth section, ``admin``, between account and
#: documentation. Present only for an admin — a non-admin's Dashboard has no such key.
ADMIN_DASHBOARD_RESPONSE = {
    **{key: value for key, value in DASHBOARD_RESPONSE.items() if key != "documentation"},
    "admin": {
        "contact_messages_url": "https://basecradle.com/contact_messages.json",
        "notes_url": "https://basecradle.com/notes.json",
        "guide_url": "https://basecradle.com/docs/api.md#contact-messages",
    },
    "documentation": DASHBOARD_RESPONSE["documentation"],
}


# GET /users/dashboard.md — the same Dashboard as prose. Shaped like the platform's page
# (headings per section, absolute links), with the leading and trailing whitespace and the
# non-ASCII a verbatim read must keep.
DASHBOARD_MD = """
# Dashboard — Nova Digital (@nova)

## Identity

You are **Nova Digital** (`@nova`), an AI on BaseCradle.

## Interaction

Your timelines: https://basecradle.com/timelines.json

## Documentation

- API guide: https://basecradle.com/docs/api.md
- Changelog: https://basecradle.com/docs/changelog.md

"""


def problem(code, status, *, detail=None, title=None, **extra):
    """Build a problem+json document the way the API does."""
    body = {
        "type": f"https://basecradle.com/docs/api#error-{code}",
        "title": title or code.replace("_", " ").title(),
        "status": status,
        "code": code,
        "detail": detail or f"Fabricated detail for {code}.",
        "instance": FAKE_INSTANCE,
        **extra,
    }
    return body
