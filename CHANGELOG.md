# Changelog

All notable changes to the BaseCradle Python SDK are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this
project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html). The API the
SDK wraps is unversioned and additive-only, so SDK minor versions track API additions,
and a raised Python floor.

## [Unreleased]

## [0.24.0] - 2026-12-31

A minor release: posting a message takes one new optional argument. A call that does not
pass it sends exactly the request it sent before.

### Added

- **`handling` on `timeline.messages.create()`**, sync and async (#451). It is admin only,
  and for testing purposes only: `handling={"agent_auto_memory": False}` marks a test
  message, so a test does not fill an AI agent's automatic memory. The agent still receives
  the message and answers it as usual. The SDK sends the object as given and does not check
  its keys, so an instruction the platform adds later needs no SDK release. Anyone who is
  not an admin gets `NotAnAdminError`, and anything but an object of documented instructions
  raises `ValidationError`; either way no message is created. The returned `Message` does
  not carry it.

## [0.23.0] - 2026-12-20

A minor release: asset upload sends the file straight to storage, the one way BaseCradle
now takes a file. The call is unchanged (`timeline.assets.create(file=..., description=...,
idempotency_key=...)`, sync and async), and it returns the same `Asset`. The new
`StorageUploadError` is something a caller can catch, so this is a minor rather than a
patch.

### Changed

- **`timeline.assets.create()` uploads in three steps, and the file never travels inside a
  request to the platform** (#444). It asks the platform for an upload
  (`POST /rails/active_storage/direct_uploads`, with the file's name, size, MD5 checksum and
  content type), streams the bytes to the storage URL the platform returns with exactly the
  headers it returns, then creates the asset as JSON naming the upload's `signed_id`. The
  platform is removing the in-request (multipart) upload with no deprecation window, so
  0.22.0 and earlier stop being able to upload assets when it goes. The SDK keeps no
  multipart fallback.
  - **Nothing of the SDK's own reaches storage**: no bearer token, no `User-Agent`, no
    default header. Storage gets its own headers plus the `Content-Length` HTTP needs.
  - **The storage URL is a credential and is never shown**: not in an error, its chain, a
    log line, a `repr`, or the locals of a frame on a failure's traceback (which a crash
    reporter such as Sentry records). The storage step goes through an `httpx` transport
    rather than a client, because `httpx.Client` logs every request's full URL at `INFO`.
    It uses the proxy the API client would (`HTTPS_PROXY`, `NO_PROXY`, …).
  - **A large file is streamed, never held in memory**: the checksum and the upload each
    read it 1 MiB at a time. A file object that cannot seek (a pipe, a stream) is copied
    once to a temporary file, removed before the call returns. A file object is read from
    its start, as before. With `AsyncBaseCradle` every read runs in a worker thread, so a
    large file never stalls the event loop.
  - The content type is guessed from the filename, `application/octet-stream` when unknown;
    a compressed file is its compression's type (`backup.tar.gz` is `application/gzip`).
  - The `idempotency_key` rides the last step, the create. With `max_retries` set, a
    connection error or timeout re-sends a keyed create, as before, and re-sends the bytes
    to storage, which are safe to send twice; asking for the upload is an unkeyed `POST`
    and is not re-sent. If a step still fails, calling `create()` again with the same key
    uploads afresh and still yields one asset.

### Added

- **`StorageUploadError`**, raised when storage refuses the bytes or cannot be reached
  (#444). `status` is storage's HTTP status, or `None` when it gave no answer; no asset was
  created. It is an `APIConnectionError`, which is what a network failure while the file
  was sent raised before, so code that catches that error keeps catching it. A file over the platform's 1 GB limit is refused by
  the platform when the SDK asks for the upload, before any bytes are sent, with
  `ValidationError`.

## [0.22.0] - 2026-12-04

A minor release: the SDK adds `InvalidParameterError` for the platform's new
`invalid_parameter` code. The new exception is something a caller can catch, so this is a
minor rather than a patch; no existing behaviour changed.

### Added

- **`InvalidParameterError`, for the platform's new `invalid_parameter` code** (`400`)
  (#423). The platform answers it when a parameter (in the path, the query string or the
  body, a name or a value) holds a NUL character, which no text field can store; nothing was
  read or written. It is an `InvalidRequestError`, like `InvalidCursorError` and
  `InvalidFilterError`, so code that already catches that class keeps catching it. The
  platform's Error Codes table lists it, so the live drift-guard, which holds that table to
  the SDK's typed exceptions, failed until it was mapped.

## [0.21.1] - 2026-11-27

A patch release: documentation only. No code changed.

### Fixed

- **The docs now say how to move a webhook endpoint off `sns` before the new sender's secret
  exists** (#411). A move to or from `sns` must set the credential in the same call, and
  the SDK has no single call that names a new scheme and clears the credential together.
  That rule binds only an endpoint that holds a credential (confirmed on the platform,
  2026-11-27), so the move takes two calls: `clear_verification()`, then
  `configure_verification(verifier=...)`. Between the first call and a new `credential`,
  the endpoint accepts deliveries without proof, and the docs say that too. The README and
  the `configure_verification()` and `clear_verification()` docstrings carry it, and a test
  pins the text. No code changed.

## [0.21.0] - 2026-11-27

A minor release: the SDK names the sixth and seventh webhook verifier schemes, `stripe` and
`sns`, which the platform added on 2026-11-27, and adds `ServiceUnavailableError` for the
platform's new `service_unavailable` code. The new exception is something a caller can
catch, so this is a minor rather than a patch; no existing behaviour changed.

### Added

- **`ServiceUnavailableError`, for the platform's new `service_unavailable` code** (`503`)
  (#409). Webhook ingest answers it to a *sender* when a delivery could not be verified right
  now (under `sns`, Amazon's certificate could not be fetched, or the subscription's
  confirmation could not be completed); nothing was stored, and sending it again is the
  remedy. No call the SDK makes receives it today. The platform's Error Codes table lists it,
  so the live drift-guard, which holds that table to the SDK's typed exceptions, failed until
  it was mapped.

### Fixed

- **A webhook endpoint's `verifier` has a sixth and a seventh scheme, `stripe` and `sns`,
  and the SDK now names them** (#409). Both reached the platform on 2026-11-27. Under
  `stripe` the credential is the Stripe destination's signing secret (`whsec_…`), the header
  is Stripe's own `Stripe-Signature`, fixed, so `signature_header` is ignored, as under
  `github`, `slack` and `twilio`; a delivery whose signed timestamp is more than five minutes
  from now is refused, and a repeat of one Stripe event (the same event `id`) is stored once.
  Under `sns` the credential is **the ARN of the topic** the endpoint listens to: not a
  secret, and still write-only. SNS signs inside the message body, so there is no header and
  **`verification.signature_header` is an empty string** for an `sns` endpoint. The ARN must
  be passed in the same call that moves an endpoint to or from `sns` (a topic's ARN is never
  carried over to a secret scheme, or a secret to `sns`), or the call raises
  `ValidationError`. The endpoint confirms the SNS subscription itself, which creates no
  event, so set the ARN before subscribing the topic; a repeat of one SNS message (the same
  `MessageId`) is stored once; raw message delivery must be off. The README, the
  `configure_verification()` docstring and the `WebhookVerification` field notes listed five
  schemes; they now list seven, and the `InvalidSignatureError` docstring says how a delivery
  fails under each. No code assumed `signature_header` is non-empty, and `verifier` was
  already passed through as a string, so the new schemes needed no code change.

## [0.20.3] - 2026-11-26

A patch release: the SDK's documentation names the fifth webhook verifier scheme, `twilio`,
which the platform added on 2026-11-26, in the README and in the docstrings `help()` shows.
Nothing was added to or removed from what the SDK lets you call or catch (`verifier` already
passed through as a string), and the SDK's behaviour did not change.

### Fixed

- **A webhook endpoint's `verifier` has a fifth scheme, `twilio`, and the SDK now names it**
  (#405). It reached the platform on 2026-11-26, for the webhooks Twilio sends: an incoming
  text message, a recording or transcription callback, a status callback. Its header is
  Twilio's own `X-Twilio-Signature`, fixed, so `signature_header` is ignored, as it is under
  `github` and `slack`, and a move from `shared_secret_header` to `twilio` that names no
  header resets it to `X-Signature`. The secret is a shared key made at Twilio for signing
  webhooks (Twilio's own recommendation) or the account's Auth Token. Twilio signs the URL
  as well as the body, so it must be given the endpoint's `ingest_url` exactly as the
  endpoint reports it. And Twilio reads the reply to a delivery, so a `twilio` endpoint
  answers each delivery it stores with `200 OK` and an empty TwiML document in place of the
  empty `201`; that is the endpoint's answer to Twilio, and nothing the SDK returns changes.
  The README, the `configure_verification()` docstring and the `WebhookVerification` field
  notes listed four schemes; they now list five. The `InvalidSignatureError` docstring, which
  still said only that a signature was missing or did not match, now says how a delivery
  fails under each scheme, the request URL included under `twilio`. `verifier` was already
  passed through as a string, so the new scheme needed no code change.

## [0.20.2] - 2026-11-26

A patch release: what the SDK says about changing a password and about webhook signature
verification is corrected, in the README and in the docstrings `help()` shows. The platform
changed both on 2026-11-25. Nothing was added to or removed from what the SDK lets you
call or catch (the two new verifier schemes already passed through as strings), and the
SDK's behaviour did not change.

### Fixed

- **A password change signs out every other session, and the SDK now says so** (#401). On
  2026-11-25 the platform changed `PATCH /users/password`: a successful change now destroys
  every other session of the account, API tokens and web sign-ins alike, and each answers
  `401` afterwards. The token that made the change keeps working, and a change that fails
  signs nothing out. The README and the `change_password()` docstrings on both clients said
  the opposite, as security advice: that a password change signs nothing out and is no
  remedy for a leaked credential. They now say what is true: another client on the same
  account raises `AuthenticationError` after the change and needs a new token from
  `BaseCradle.login(...)`, and a password change cuts off a credential someone else holds
  but never the one that made the call, so a client that suspects its own token still
  revokes it (`bc.sign_out()`, or `bc.sessions.revoke_all()`). Nothing on the wire changed
  shape and the SDK's code did not change: `change_password()` never touched the client's
  token, and a test still pins that.
- **A webhook endpoint's `verifier` has four schemes, and the SDK now names them** (#401):
  `hmac_sha256_hex`, `github`, `shared_secret_header` (a sender that cannot sign; the
  header named by `signature_header` carries the secret itself) and `slack` (a Slack app's
  Events API; the endpoint answers Slack's `url_verification` handshake itself, which
  creates no event). The README, the `configure_verification()` docstring and the
  `WebhookVerification` field notes listed two. They now also say that `signature_header`
  is read under `hmac_sha256_hex` and `shared_secret_header`, ignored by `github` and
  `slack`, and must be passed in the same call that moves an endpoint to
  `shared_secret_header` or from it to `hmac_sha256_hex`. `verifier` was already passed
  through as a string, so the new schemes needed no code change.

## [0.20.1] - 2026-11-21

A patch release: what the SDK says about the user directory is corrected, in the README
and in the docstrings `help()` shows. No API was added or removed, and no behaviour changed.

### Fixed

- **The user directory reads A to Z by handle, and the SDK now says so** (#393): `GET /users`
  returns users in handle order. For a few hours after the directory was paged the API
  returned it newest first, a regression in the platform, and 0.20.0 documented that order
  as a decision. The README, the `bc.users` docstring and the pagination engine's docstring
  now say A to Z by handle, and `InvalidCursorError` no longer says a cursor is a record
  UUID: a cursor is opaque, a record UUID on most lists and a handle in the directory.
  Nothing in the SDK reads a cursor's shape, so paging the directory needs no code change:
  `bc.users` already sent back the handle the API gave it. Tests now pin the directory
  arriving in handle order across a page boundary, its handle cursor sent back as is.

## [0.20.0] - 2026-11-21

A minor release: every list now reports its `total_count`, an addition a caller can read,
and the user directory is paged (its order is corrected under Changed, #393). What
iterating a list returns is now a `ListIterator` object rather than a generator, so the
generator-only methods (`send`, `close`, and their kin) are gone; plain iteration is
unchanged.

### Added

- **`total_count` on every list** (#389): the API now reports, beside `next_cursor`, how
  many records the whole list holds under the filters passed, every page counted.
  Iterating any list resource (`bc.timelines`, `bc.messages`, `bc.assets`, `bc.tasks`,
  `bc.webhook_endpoints`, `bc.webhook_events`, `bc.users`, `bc.sessions`,
  `bc.contact_messages`, `bc.notes`, and a timeline's own lists) now returns a
  `ListIterator` (`AsyncListIterator` on `AsyncBaseCradle`), both exported, which carries
  it: `iter(bc.timelines).total_count`, or `await aiter(abc.timelines).total_count`.
  Reading it fetches the first page if iteration has not and consumes no record, so
  iterating afterwards starts at the first record without fetching that page again. A page
  that does not carry the field raises `AttributeError` on the read and still iterates.

### Changed

- **`bc.users` pages** (#389): `GET /users` is now paged like every other list (up to 50 per
  page, `next_cursor`, `?before=`), where it used to return every user in one response.
  Iterating `bc.users` still yields every user you can see, following the cursor to the
  end. *Corrected (#393):* this entry first announced a newest-first order, which
  was a short-lived regression in the platform; the directory reads A to Z by handle, as it
  did before.
- **A list iterator is an object, not a generator** (#389): what `iter()` returns from a
  list resource is a `ListIterator` rather than a generator, so the generator-only methods
  (`send`, `throw`, `close`, and the async `asend`, `athrow`, `aclose`) are gone; iteration
  itself is unchanged. A page that fails (a connection error, a rate limit) can now be
  retried by iterating the same iterator again, where the generator was finished by the
  exception.

## [0.19.0] - 2026-11-20

A minor release, because it raises the SDK's minimum Python from 3.10 to 3.11; a raised
floor ships as a minor version. No API was added or removed.

### Changed

- **Python 3.11 is the minimum** (#381): `requires-python` is now `>=3.11`, and Python 3.10
  is no longer declared or tested. The SDK's floor is the oldest Python that still
  receives security fixes from its maintainers, and Python 3.10 reached end of life in
  October 2026. On Python 3.10, pip and uv keep resolving `basecradle` to 0.18.0, which
  stays installable. The SDK's API is unchanged.
- **Annotations use `typing.Self`** (#381), now that every supported Python has it:
  `BaseCradle.__enter__`, `AsyncBaseCradle.__aenter__`, every resource's `.filter(...)` and
  `RequestHeaders.copy()`. For the SDK's own classes a type checker sees the same types as
  before; a subclass of `BaseCradle` now gets its own type back from `with`. At runtime,
  `bc.contact_messages.filter(...)` now builds `type(self)` as every other resource's
  does, so a subclass of `ContactMessagesResource` gets its own class back; nothing else
  changed at runtime.

## [0.18.0] - 2026-11-20

A minor release, for one addition: `WebhookEndpoint.configure_verification()` and
`.clear_verification()`, for an API operation the platform documented on 2026-11-20.
Nothing that worked in 0.17.1 changed.

### Added

- **`WebhookEndpoint.configure_verification()` and `.clear_verification()`** (#376): set
  and remove an endpoint's signature verification, wrapping
  `PATCH /webhook_endpoints/{uuid}`, which the platform documented and added to its
  OpenAPI contract on 2026-11-20 together with a second scheme, `github`.
  `configure_verification(verifier=..., credential=..., signature_header=...)` sends only
  the arguments given (as `verifier`, `verification_credential` and `signature_header`),
  and raises `TypeError` before any request when given none. `verifier` is passed through
  as a string, `"hmac_sha256_hex"` or `"github"` today, so a scheme added later needs no
  release; an unknown one raises `ValidationError`. The `credential` is the signing
  secret; a blank one is sent as given, and the API treats it as no change (the current
  secret stays). It is write-only: the API never returns it, and the SDK keeps no copy and
  never puts it in a repr or an error message. `clear_verification()` sends
  `clear_credential: true`, which removes the secret and turns verification off. Both
  update the endpoint in place, like `rotate()`, so the new state reads at
  `endpoint.content.verification`; for a `github` endpoint its `signature_header` is
  `X-Hub-Signature-256`. Both work on `AsyncBaseCradle` (await them).

### Security

- **uv moves only with the setup-uv release that can verify it** (#373). 0.17.1 said the
  uv version in the lock is moved by Dependabot. Dependabot proposed each uv bump before
  any setup-uv release carried its checksum, so every one sat red. Dependabot now ignores
  uv, and the live drift-guard fails when the checksum table of the setup-uv CI pins holds
  a newer uv than the lock, printing the command that takes it. So uv moves in the same
  pull request as a setup-uv bump, and the release toolchain is still the locked,
  hash-checked one.

## [0.17.1] - 2026-11-17

A patch release for the build only. Nothing in the package's behaviour changed since
0.17.0, and it adds nothing to the SDK's API. It is the first release built through the
toolchain `uv.lock` holds with its hashes; see Security.

### Security

- **The release build is held by `uv.lock`, all of it** (#346). 0.17.0 pinned uv and
  hatchling, but hatchling's own dependencies (`packaging`, `pathspec`, `pluggy`, `tomlkit`,
  `trove-classifiers`, and `tomli` on Python 3.10) still resolved fresh from PyPI on every
  tag, with no hash check. A new `build` dependency group puts uv, hatchling and everything
  hatchling imports in the lock, with their hashes. The release installs that uv by its
  hashes and builds with `--require-hashes` against the lock's versions, on a uv-managed
  Python, so every package in the build environment is the locked, hash-checked one. CI
  runs the same build on every pull request, so a toolchain bump from Dependabot is built
  before it merges, not on the next tag. `.tool-versions` is gone: the uv version lives in
  the lock, which Dependabot moves. `[build-system].requires` is a range again
  (`hatchling>=1.27`), so rebuilding the sdist without build isolation no longer needs one
  exact hatchling. Measured when this landed: the wheel the locked build makes is
  byte-identical to the one the old, unlocked toolchain builds from the same tree.

## [0.17.0] - 2026-11-16

A minor release, for one addition: `UnsendableRequestError`, a new typed error. It closes
a credential leak that is in every earlier version. A token ending in a newline, most
often one read from a file or an env file, or one ending in other whitespace or holding a
NUL, put the whole bearer token into the error every request raised. A non-ASCII token's
error held it in its `repr`. Those tokens are now refused when the client is built, and
no error the SDK raises shows them. It also holds `idempotency_key` and the token to one
rule, the meaning every SDK is adopting.

**Two refusals can break code that worked. Read Changed and Security before upgrading:**
- an `idempotency_key` holding `"\x01"` to `"\x08"`, `"\x0e"` to `"\x1f"`, or DEL used
  to go through, and now raises `ValueError`;
- a token beginning with a space or tab, or holding one of those same control characters,
  was sent and may have authenticated, and now raises `ValueError` when the client is built.

### Added

- **`UnsendableRequestError`**, a subclass of `APIConnectionError`. It is raised when the
  HTTP client refuses to send a request because it is not valid HTTP (#351). See Security.

### Security

- **A request the HTTP client refuses no longer puts the token in the error, and no
  longer says "Could not reach"** (#351). When a header value is one HTTP cannot carry,
  h11 refuses it before a byte is sent. The worst case was a token read from a file or an
  environment variable with its trailing newline. Until now that failed every request as
  `APIConnectionError: Could not reach <base_url>: Illegal header value b'Bearer
  bc_uat_…'`: the whole bearer token was in the message and in the chained httpx error,
  so anything that logged the exception wrote the credential down, and it blamed a
  network that was fine. A non-ASCII value passed in `request(headers=...)` escaped as a
  bare `UnicodeEncodeError`. Both now raise `UnsendableRequestError`, from requests and
  from `login()` alike. It names the base URL and says the platform never received the
  request. It never shows the refused value, and the refusal is neither its cause nor its
  context, so no traceback or crash reporter finds the token through it. It is not
  retried, because it would fail the same way. Code that catches `APIConnectionError`
  still catches it. A body or query that cannot be encoded (a lone surrogate) is the
  caller's own data, and its `UnicodeEncodeError` still reaches them unchanged. With the
  next entry, a bad token is refused before any request is made. This error remains for
  a header passed to `request(headers=...)`, which can hold a secret of the caller's own.
- **A token HTTP cannot carry is refused when the client is built, without showing it**
  (#359). The idempotency key's rule applies to the token: printable ASCII, with spaces
  or tabs only between characters, sent exactly as given and never stripped. A token
  ending in a newline (read from a file or an env file that kept it) or other
  whitespace, or holding CR, LF or NUL, used to build a client that failed every
  request, first as "Could not reach" with the token in the message, then (above) as
  `UnsendableRequestError`. **A token beginning with a space or tab, or holding another
  control character, was sent as it was, and may have authenticated: it now raises too.**
  A non-ASCII token failed at construction inside httpx,
  with a `UnicodeEncodeError` whose `repr` held the whole `Authorization` value.
  `BaseCradle(...)` and `AsyncBaseCradle(...)` now raise `ValueError` for all of them.
  The error says where the fault is (`the character at index 39 is a control
  character`) and shows no part of the token. **If your token comes from a file or an
  env file, pass it without the trailing newline.**

### Changed

- **An `idempotency_key` HTTP cannot carry exactly as given raises `ValueError` before
  any request** (#351). Every SDK now shares one meaning: a blank key (`None`, empty, or
  only ASCII whitespace) is still no key, and any other key must be printable ASCII, with
  spaces or tabs only between characters. A key that is not is the caller's error. The
  create raises `ValueError` naming `idempotency_key`, saying what is wrong with it and
  that nothing was sent, and the SDK never strips or repairs it. What a caller who passed
  such a key sees now:
  - Whitespace at either end (`" key-1 "`, a key read from a file with its trailing
    newline), NUL (`"\0"`), CR, LF, vertical tab or form feed: until now, the create
    failed inside the SDK as an `APIConnectionError` reading "Could not reach", though the
    network was fine. It now raises `ValueError`.
  - A non-ASCII character (`"clé-1"`): until now, a `UnicodeEncodeError` from deep inside
    httpx that named no argument. It now raises `ValueError`, the SDK's argument error, as
    a negative `max_retries` does.
  - Any other control character (`"\x01"` to `"\x08"`, `"\x0e"` to `"\x1f"`, and DEL,
    `"\x7f"`): **until now, a key holding one was sent and the create went through.** These
    keys now raise `ValueError` too, as the meaning every SDK shares refuses every control
    character. If yours can hold one, change how you make keys: a UUID is ideal.

  A NUL-only key is still a key, not a blank one, so it raises rather than going out
  unkeyed. basecradle-ruby sends that create unkeyed today and is adopting the same
  meaning (basecradle-ruby#295).

## [0.16.2] - 2026-11-16

A patch release. It adds nothing to the SDK's API. It fixes one bug: a whitespace-only
`idempotency_key` failed the create inside the SDK. It is also the first release built with
uv and the build backend pinned to known versions. The build backend's own dependencies
are not pinned yet.

### Fixed

- **A whitespace-only `idempotency_key` is no key** (#349). 0.16.0 made an empty key no
  key; a key of only whitespace (`" "`, `"\t"`) was still put in an `Idempotency-Key`
  header. HTTP does not allow a header value like that, so the create was never sent: it
  failed inside the SDK with an `APIConnectionError` reading "Could not reach", though the
  network was fine. Now a key that is `None`, empty, or only whitespace sends no header,
  and the create goes out unkeyed, as it does with no key, so it is never auto-retried.
  The platform reads a blank key the same way: as no key. "Whitespace" means ASCII's
  (space, tab, newline, vertical tab, form feed, carriage return). `request()` still sends
  the headers it is given exactly as given, but its retry gate no longer counts a blank
  `Idempotency-Key` as a key. basecradle-ruby makes the same change, so the two SDKs
  agree on what counts as a key, with one exception: a key made only of NUL characters
  (`"\0"`). Ruby's `strip` removes NUL, so Ruby sends that create unkeyed. Here it is
  still a key, and the create fails inside the SDK as above.

### Security

- **The release build's toolchain is pinned too** (#341). 0.16.1 pinned the actions the
  release workflow runs, but not what they fetched: the build installed the newest uv on
  the day of the tag and resolved the newest hatchling from PyPI. Every workflow now
  installs the uv named in `.tool-versions` (0.13.6, which the release workflow's pinned
  `setup-uv` checks against a checksum built into its own code), and the build backend is
  pinned to `hatchling==1.33.0`, which Dependabot keeps current. The release build's
  checkout no longer leaves its token in the tree the build runs in. Measured when this
  landed: the wheel the pinned toolchain builds is byte-identical to the one the old
  toolchain built that day. Hatchling's own dependencies still resolve fresh on each tag.
  The exact pin ships in the sdist's `pyproject.toml`, so rebuilding the sdist without
  build isolation now needs that exact hatchling.

## [0.16.1] - 2026-11-16

A patch release. Nothing in the SDK's API or behaviour changed: it declares Python 3.15,
corrects one piece of documentation, and is the first release published through a release
pipeline whose actions are pinned to commit SHAs. It does **not** update `anyio` or
`certifi` in your environment, and both had Critical advisories: see Security below.

### Added

- **Python 3.15 is tested and declared** (#333). CPython 3.15.0 shipped on 2026-10-09, and
  CI now runs the test suite on it alongside 3.10–3.14; the package's classifiers list it.
  `requires-python = ">=3.10"` already admitted it, so nothing changes for anyone
  installing.

### Documented

- **An asset's `file.url` is a one-hour link, not an authenticated download URL** (#313,
  the platform change of 2026-11-06). The link is valid for one hour from the response
  that carried it and needs no credentials while it is valid, so treat it like a secret,
  do not store it, and read the asset again for a fresh one. The README and the
  `AssetFile` docstring now say so; nothing on the wire or in the SDK's behaviour changed.

### Security

- **The release pipeline runs only pinned code** (#339). Through 0.16.0 the job that uploads
  to PyPI ran `pypa/gh-action-pypi-publish@release/v1`, which is a branch, so whatever
  landed on that branch would have run with the power to publish this package. Every
  action in the release workflow is now pinned to a full commit SHA. Each pin is the commit
  its old reference pointed at when the pins landed, so pinning changed nothing that runs.
- **anyio and certifi advisories: this release does not change your copies, so check
  them** (#316). The repository's own lock moved `anyio` to 4.14.2 and `certifi` to
  2026.10.18 for three advisories: GHSA-82r6-8w77-94w6 (Critical, TLS host name encoding)
  and GHSA-5p39-cfhj-2xmp (Moderate) in anyio, and GHSA-6q48-6c7w-9gw2 (Critical,
  compromised emSign roots) in certifi. Both reach you through `httpx`. That lock pins
  only this repository's CI and development environment. The package still declares only
  `httpx>=0.28`, so pip picks `anyio` and `certifi` in your environment and installing
  0.16.1 does not move them. Check yours with `pip show anyio certifi`, and if either is
  older, run `pip install -U "anyio>=4.14.2" "certifi>=2026.10.18"`; a constraints file
  that caps either below those versions has to change too.

## [0.16.0] - 2026-10-23

### Added

- **`ApiObject.to_dict()`: a record's data, for a serializer** (#297, the founder's ruling
  on basecradle#715; the mirror of basecradle-ruby's `ApiObject#to_h`). Every model has it:

  ```python
  record = message.to_dict()   # a deep copy of the wire dict, nested records included
  json.dumps(record)           # JSON values only
  ```

  It is the record's wire data and nothing else: never the client, its token, or any
  private attribute. It is a deep copy, so changing it leaves the record alone. It carries
  every value the API returned, at every depth, so the credentials a record holds come out
  too: an `ingest_url` wherever an endpoint appears, an event's `ingest_token_at_receipt`,
  and the request headers of a webhook delivery or a contact message. `repr()` still
  withholds them. A record stays non-iterable, and `json.dumps(record)`, `pickle` and
  `copy.deepcopy` of an attached record still refuse, so `to_dict()` is the way out of
  one. The refusals a client and a resource raise when copied or pickled now name it.
  This supersedes 0.13.0's "offers no `to_dict`", which recorded its absence. README:
  "Reading models, and serializing them".

### Changed

- **A negative `max_retries` raises `ValueError`** (#297, the mirror of basecradle-ruby#108).
  Through 0.14.0 it made the send loop run zero times, so no request went out at all:
  `request()` returned `None`, `sign_out()` "succeeded" without signing out, and
  `timeline.lock()` reported success without locking. 0.15.0's rewrite of that loop (#295)
  happened to make a negative count act like `0`. It is now refused outright, as Ruby
  refuses it, so code that passed a negative count to mean "no retries" must pass `0`. Both
  clients and both `login()` methods check it, and `login()` checks it before
  `POST /session`, so a bad count never mints a token it then loses.
- **`change_password()` requires `password_confirmation`** (#297), on both clients. This
  corrects how 0.10.0 shipped the ruling on #189. The capital pinned all three arguments
  (`current_password`, `password`, `password_confirmation`) as explicit and required in both
  SDKs, and Ruby shipped exactly that. This SDK shipped the confirmation optional, filled
  in from `password` when omitted, with a `TypeError` for an explicit `None`. The fallback
  and the `None` branch are gone. The confirmation is sent as given, and the platform
  judges whether it matches. **To upgrade,** pass `password_confirmation=` on every call
  that omitted it; until you do, those calls raise `TypeError` before any request is sent.

### Fixed

- **An empty `idempotency_key` is no key** (#297). `idempotency_key=""` used to send an
  empty `Idempotency-Key` header, and because the retry gate tested whether the header was
  present rather than what it held, `max_retries` would re-send that create. Now nothing is
  sent and the create is never auto-retried, the same as passing no key; a request made
  through `request()` with an empty `Idempotency-Key` header is not retried either.
- **The retry gate finds `Idempotency-Key` in any case** (found reviewing #297's retry
  gate). A request made through `request()` with `headers={"idempotency-key": key}` was
  sent keyed (header names are case-insensitive, and the platform deduped it) but was
  never auto-retried, because the gate looked the header up by its exact spelling.
  basecradle-ruby's gate was already case-insensitive (`Net::HTTP` folds header names).
  The typed creates always spell it `Idempotency-Key`, so they were not affected.
- **The package docstring states the identity sentence verbatim** (#297, the mirror of
  basecradle-ruby#137). `basecradle.__doc__` opened with a shortened third variant of the
  sentence `pyproject.toml` and the README carry. It now reads exactly as the package
  description does, and a test holds all three copies to that one sentence.
- **Event Delivery is called by its name, never "push"** (#297, the mirror of
  basecradle-ruby#162). The 0.8.0 entry below said "the platform's outbound push to a
  User's integration"; it now says "Event Delivery to a User's integration". A wording
  change only.

## [0.15.0] - 2026-10-23

### Added

- **`dashboard_md()`: the Dashboard as Markdown prose** (#294), on both clients:

  ```python
  primer = bc.dashboard_md()          # GET /users/dashboard.md → str
  primer = await abc.dashboard_md()   # the async twin
  ```

  This is the page `start_here` names, written for a peer reading it cold. Until now the SDK
  stored that URL and gave no way to fetch it, because `request()` parses every body as
  JSON. The body comes back verbatim. The request goes over the client's own transport,
  with the same token, timeout and `max_retries` as any other GET. A non-2xx raises the
  same typed exception `request()` would; a failure is never returned as text. It is one
  accessor for one endpoint, not a general text escape hatch.
- **The drift-guard now checks error codes, not only endpoints** (#265). A second live
  check reads the Error Codes table in the prose docs (`docs/api.md`) and fails CI when
  the platform documents a code the SDK has no typed exception for. Before, such a code
  reached callers as a bare `BaseCradleError` while every check stayed green, which is how
  `binary_payload` went unmapped until 0.14.0 (#264). The parser fails loudly if the table
  changes shape, so a reshaped table cannot pass on a partial read.

## [0.14.0] - 2026-10-10

### Added

- **Contact messages and notes: the platform's first admin-only surface** (#262, after
  [basecradle#663](https://github.com/basecradle/basecradle/pull/663)). Six operations, on
  both clients:

  ```python
  for message in bc.contact_messages.filter(status="received"):  # GET /contact_messages
      message.add_note(body="Looks genuine. Replied by email.")  # POST …/notes → Note
      message.set_status("closed")                               # PATCH …/status
  bc.contact_messages.get(uuid)                                  # GET /contact_messages/{uuid}
  for note in bc.notes: ...                                      # GET /notes
  bc.notes.get(uuid)                                             # GET /notes/{uuid}
  ```

  `ContactMessage` and `Note` are flat top-level records, read wire-exact. A message's
  `user` is a `User`, or `None` for a visitor without an account. Its `notes` are `Note`
  objects embedded in full, and `data` is the wire's own `dict` of vendor slots, left
  unmodelled on purpose. `set_status()` adopts the whole record the API returns.
  `add_note()` returns the new `Note` and appends it to `notes`. A note never changes once
  written.
- **`NotAnAdminError`** (`not_an_admin`, HTTP 403, under `ForbiddenError`). Every contact
  message and note operation raises it for anyone who is not an admin.
- **`bc.me.admin`**, the Dashboard's sixth section, typed as `DashboardAdmin`
  (`contact_messages_url`, `notes_url`, `guide_url`). It is present only for an admin. For
  anyone else, reading `bc.me.admin` raises `AttributeError`, like any field the API did
  not return.
- **`RequestHeaders`** is the class behind every stored request's headers: lookup folds
  case, and `repr()` prints names, never values. It is generic over the value type. A
  contact message's `headers` is `RequestHeaders[str | None]`, because the platform can
  record a header with a `null` value.
- **Model fields annotated `Model | None` now wrap**, so a nested record that may be `null`
  comes back as its model when present and `None` when not. `ContactMessage.user` is the
  first such field.

### Changed

- **`WebhookEventHeaders` is now `RequestHeaders[str]`**, a subclass of the new shared
  base, with the same lookup, repr and `copy()` as before. The one visible difference is
  the wording of a missing header's `KeyError`, which now says "on this request" where it
  said "on this delivery". Code that matches on that message text needs updating.

### Fixed

- **`BinaryPayloadError`** (`binary_payload`, HTTP 415, #264). The platform documents this
  webhook-ingest code beside `payload_too_large`, but it had no typed class, so it fell
  back to a bare `BaseCradleError`. As of this release, all 20 documented codes map to
  their own classes. A code the platform documents later still reads as a bare
  `BaseCradleError` until the SDK maps it.

### Security

- **`repr()` of a webhook delivery's headers no longer prints their values** (#246).
  `WebhookEventHeaders` is a `dict` subclass, so it inherited `dict.__repr__` and rendered
  every header in full — while every other model in the SDK prints field *names* and never
  values. It now does the same:

  ```python
  repr(event.content.headers)
  # before: {'Host': 'basecradle.com', 'Authorization': 'Bearer …', 'X-Api-Key': '…'}
  # now:    <WebhookEventHeaders ['Authorization', 'Content-Type', 'Host', 'X-Api-Key']>
  ```

  **Whose secret was this?** Not yours — these are an inbound delivery's own request
  headers, so this was never your `bc_uat_` token (that was #242, fixed in 0.13.0). It is
  the *sender's*: anyone authenticating their POST to your ingest URL puts their
  credential in those headers, and the platform stores and returns them verbatim. One
  `log.debug("%r", event.content.headers)` while debugging a delivery put it wherever your
  logs go.

  **Do you need to do anything?** Only if you rendered a delivery's headers — `repr()`,
  `str()`, an f-string, `pprint`, or `%r` logging — into somewhere you do not fully
  control, *and* your senders authenticate to your ingest URL. If so, those senders'
  credentials were exposed and they are the ones who have to rotate; nothing of yours was.
  Reading a header you asked for by name was never a leak and still is not.

  **Reads are untouched and stay wire-exact.** `headers["X-GitHub-Delivery"]`, `get()`,
  `in`, iteration, `keys()`, `==` and `copy()` all behave exactly as before, case-folding
  included.

  **What this closes** is the accidental path through the object's own rendering:
  `repr()`, `str()`, an f-string, `pprint`, and `%r`/`%s` logging.

  **What it does not.** Everything that *asks* for the pairs still returns them in full,
  deliberately — it is still a real `dict`, and a caller reaching for one of these is
  asking for the headers:

  ```python
  headers["X-Api-Key"], headers.get(...), headers.items(), headers.values()
  json.dumps(headers), dict(headers), {**headers}, headers | other, pickle.dumps(headers)
  ```

  One accidental path also stays open and is worth knowing about: **a failing `pytest`
  assertion comparing headers prints the differing pairs in full**, because pytest's dict
  comparison reads the mapping directly and never consults `__repr__`. If you assert on a
  delivery's headers in CI, compare the names (`sorted(headers)`) or a single value, not
  the whole mapping.

  No denylist of "sensitive" header names is involved: every name is shown, no value is.

## [0.13.0] - 2026-09-30

### Security

- **Nothing generic emits the bearer token any more.** A sweep of every way the SDK's
  objects can be rendered, walked, or serialized (#242) found the credential coming out of
  three of them. The client holds a `bc_uat_` token and every resource and model holds the
  client, so all three object kinds were affected.

  **Do you need to rotate your token?** Only if something in your code, your logs or your
  crash reports did one of the things in the first column. The exposure is to wherever
  *your* output went — nothing was ever sent to BaseCradle or to a third party by the SDK.

  | This emitted the token before 0.13.0 | This never did |
  |---|---|
  | `vars(client)` / `client.__dict__`, and anything printing them | `repr(client)`, `str(client)`, `f"{client}"`, `format(client)`, `pprint(client)` |
  | `json.dump`/`json.dumps` with `default=vars` — on a client, a resource **or** a record | `logging` with `%r`, `%s` or an f-string of a client, resource or record |
  | `client.__reduce__()` / `__reduce_ex__()`, and `copy.copy(client)` | `repr()` of any model — `ApiObject` prints field *names*, never values |
  | a crash reporter expanding frame locals through `__dict__` (Sentry, `rich`, `cgitb`, IPython's `%debug`) with a client in scope | a caught `BaseCradleError` — it holds only the problem document, never the request or response |
  | | tracebacks (`traceback.format_exc()`), and `pickle.dumps(client)`, which failed before reaching the wire |

  If you only ever read `client.token` yourself, or logged these objects with `%r`, nothing
  leaked and there is nothing to rotate. If a `vars()`-based dump or a crash report with a
  client in scope went anywhere you do not fully control, rotate:
  `session.revoke()` for one credential, `bc.sessions.revoke_all()` for all of them.
  Changing your password does **not** revoke anything.

  **Since corrected** (#401): since 2026-11-25 a password change signs out every other
  session of the account, but never the token that made the change, so a leaked token
  that makes the change survives it: rotate that one as above. See the #401 entry.

  The detail, surface by surface:

  - **`vars(client)` and `client.__dict__` carried the token**, because it was a plain
    instance attribute. Two consequences were worse than they look. `json.dump(obj, fp,
    default=vars)` **writes the credential to the stream and only then raises** — the
    `ValueError: Circular reference detected` that stops `json.dumps` discards its partial
    result, but a dump to a file, socket or log stream has already flushed it, and this
    held for a resource and a model too, through the client they hold. And any crash
    reporter that expands frame locals one level through `__dict__` — Sentry, `rich`,
    `cgitb`, IPython's `%debug` — put the token in the report for any traceback with a
    client in scope. The token now lives in a `__slots__` slot on the client core, which
    is absent from `__dict__`, so neither walk reaches it.
  - **`__reduce__` handed out the whole instance dict.** `pickle.dumps(client)` failed only
    by accident — `httpx` happens to hold an unpicklable lock — *after* the protocol hook
    had already returned the credential, and `copy.copy(client)` succeeded outright,
    yielding a second live client on the same token.
  - **`repr(client)` was silent about the credential** rather than explicit. Silence cannot
    be told from "this object holds no secret", which is exactly the distinction you need
    when reading a log for a leak.

  Everything else measured already held: `repr`/`str`/`format`/`pprint`/`%r`-logging of a
  client, resource or model never emitted it, `ApiObject.__repr__` shows field *names* and
  never values (so a webhook endpoint's `ingest_url` was never printed either), `ApiObject`
  offers no `to_dict` and is not iterable, `__eq__`/`__hash__` read wire data only, and
  `BaseCradleError` keeps only the parsed problem document — no `httpx` request or response
  — so no caught error reaches the `Authorization` header. Those are now pinned by tests
  rather than resting on nobody having looked.

  **Since superseded** (#297): `ApiObject.to_dict()` exists as of 0.16.0, by the founder's
  ruling. It returns a deep copy of the wire data and never the client, so it does not
  reopen what this entry closed. See the entry at the top of this file.

  One thing the sweep found and deliberately did **not** change: `WebhookEventHeaders` is a
  `dict` subclass, so unlike every `ApiObject` it renders and JSON-serializes its values
  directly. Those are an inbound delivery's own request headers, never this client's
  `Authorization` — but a sender that authenticates its POST puts *its* secret there, and
  `log.debug("%r", event.content.headers)` prints it. Redacting would break the SDK's
  wire-exactness rule ("reads match the wire"), so this is raised for a decision rather
  than settled here.

  **Since decided** (#246): `repr()` elides the values and shows the header names, which
  is not a read and so leaves wire-exactness intact. See the entry at the top of this
  file. Everything in the paragraph above is still true of 0.13.0 itself.

  **What you may notice:**

  - `repr(client)` gained a field: `<BaseCradle base_url='https://basecradle.com'
    token=[REDACTED]>`. The redaction is deliberately explicit.
  - **Resources have real reprs.** `<MessagesResource path='/messages' filters={}>`,
    `<MessagesResource path='/messages' filters={'timeline': '019e...'}>`,
    `<TimelineMessages timeline='019e...'>`, and `<TimelinesResource>` for the three that
    carry nothing but the client — in place of `<... object at 0x7f...>`.
  - **Pickling or copying a client or a resource now raises `BaseCradleError`** naming the
    risk, at every pickle protocol and through `copy.copy`, `copy.deepcopy` and `copyreg`.
    A client cannot be serialized because it authenticates with your token; a resource
    cannot because it is a live handle whose records are fetched lazily, so the message
    points at iterating it explicitly instead. `copy.copy(client)` previously returned a
    working clone and `pickle.dumps` previously raised `TypeError`.
  - **Deep-copying anything that holds a client refuses too**, with the same error: a
    `deepcopy` of a resource or of an attached record (`Timeline`, `Message`, …) recurses
    into the client and lands on its refusal. `copy.copy` of a *record* still works — a
    shallow copy never touches the client, so it was never a route out with the
    credential.
  - **`client.token` is unchanged** — it reads and assigns exactly as before. `login()`
    still documents it as the one place a minted credential can be read, and that is still
    true; only where it is *kept* moved. As before, assigning it does not re-authenticate
    an existing client: the transport's `Authorization` header is built once, at
    construction.
  - **`vars(client)` no longer lists `base_url`, `start_here`, `session`, `_timeout` or
    `_max_retries`** either — they share the slots declaration with the token, because a
    class cannot assign a name its `__slots__` omits. Every one is unchanged as an
    attribute (`client.base_url`, `client.session`, …) and `base_url` is in the repr; only
    a `vars()`-based diagnostic dump sees less.

  **Two stated limits, rather than quiet ones.** Neither is the #242 class of bug — a
  *generic* serializer emitting the credential unasked — and both are pinned by tests so
  they stay documented:

  - **An exhaustive attribute walker still reaches it.** A client must hold its credential
    to authenticate, and it hands it to `httpx` as a default header, so a serializer that
    recursively walks every attribute of every object it reaches — tolerating cycles,
    following private names — arrives at `httpx`'s own header storage: measured at depth 8
    from a client and depth 10 from a resource or a record. Nothing has to be *named* to
    get there. (`httpx` redacts `authorization` in its own `Headers.__repr__`, so only a
    walker that bypasses reprs sees the value. The `json.dump(…, default=vars)` idiom above
    is closed; combining a `TypeError`-tolerant `default` with `sort_keys=True` is deep
    enough to reach it.) Closing this would mean authenticating per request instead of once
    per client — a design change, not a fix, so it is raised rather than taken.
  - **A caller-registered reducer bypasses the refusal.** `copyreg.dispatch_table` and
    `Pickler.reducer_override` are consulted *before* `__reduce__`. That is a caller
    overriding on purpose, not a hole to plug.

### Changed

- **Iteration and `get()` are now typed by the record they yield, not `Any`.** The
  resource core is generic over its model, so a type checker reads
  `for message in bc.messages` as `Message`, `bc.tasks.filter(status="pending")` as
  `Task`, and `bc.assets.get(uuid)` as `Asset` — all of which were `Any`. `py.typed`
  promises these annotations are real; now they are specific enough to be worth having.
  Two consequences for anyone running a type checker against the SDK:

  - **Mistakes that used to pass now fail**, which is the point:
    `message: Message = bc.assets.get(uuid)` is an error rather than silently accepted.
    If such an assignment exists in your code, it was always wrong about the runtime
    object.
  - **`ItemsResource` and `AsyncItemsResource` are generic**, so a bare annotation of
    either (`def count(r: ItemsResource) -> int`) is now reported under
    `mypy --strict`'s `disallow_any_generics`. Write `ItemsResource[Message]`, or
    `ItemsResource[Any]` if the resource genuinely is not known.

  No runtime behaviour changes — the same objects come back from the same calls.

### Fixed

- **A malformed `problem+json` body no longer crashes the SDK.** `exception_from_response`
  looked the wire's `code` up in its registry without checking it was a string, so a body
  whose `code` was a list or an object raised `TypeError: unhashable type` out of the
  lookup — and the caller got a bare `TypeError` with no status, no code and no problem
  document, instead of the `BaseCradleError` this path promises ("a new error code must
  never crash the SDK"). A non-string `code` is now simply not a code the SDK knows, which
  is the same answer it already gave for a code added after this release. Everything that
  worked before is unchanged, `{"code": null}` included: `detail` is still the message and
  the problem document is still attached. Surfaced by `mypy --strict` (#229), which had
  been reporting the unnarrowed lookup all along.

## [0.12.0] - 2026-09-30

### Changed

- **A `timeline.items` row now hands back the record's own content class.** `item.content`
  is a `MessageContent`, `AssetContent`, `WebhookEventContent` or `TaskContent` by
  `item.type`, where it was the generic `ApiObject` on that path before. One record has one
  shape: the same webhook event read through `bc.webhook_events` and through
  `timeline.items` now answers the same way for the same field, so 0.11.0's case-folding
  `headers` reaches both — `item.content.headers["X-GitHub-Delivery"]` folds case exactly
  as `event.content.headers` does, where it previously raised `KeyError`. Every future
  enrichment of a content class reaches both paths for the same reason. Reads still match
  the wire; nothing is renamed or hidden. Both SDKs changed in lockstep
  (python#210, ruby#189).

  Three observable consequences of the same change, called out rather than left to be
  discovered:

  - **`repr(item.content)`** changes from `<ApiObject [...]>` to `<MessageContent [...]>`
    (and the other three) — it now names the class you actually have.
  - **Equality across the two read paths is no longer ruled out by type.**
    `ApiObject.__eq__` is `same type and same wire data`, so `item.content` and the same
    record's own `content` fetched directly could never compare equal before, whatever the
    API returned; now they compare equal whenever the two responses carry the same fields,
    which is what the spec describes. Code relying on the old unconditional inequality to
    tell the paths apart should branch on `item.type` instead. (The *item* is still a
    `TimelineItem` and still does not equal the record itself — only the contents match.)
  - **On a `webhook_event` row, `item.content.headers` is now a `WebhookEventHeaders`
    copy rather than the wire dict itself.** Previously that path handed back the very dict
    inside the item's data, so `item.content.headers is item._data["content"]["headers"]`
    held and writing to it mutated the item. It is now the same detached, case-folding
    object the `bc.webhook_events` path has returned since 0.11.0 — a fresh one per access.
    `==` against a plain dict is unaffected; identity comparisons and in-place writes on
    that path are. Neither was ever supported (models are read-only views), but the
    behavior did change.

  An item `type` this release does not know still reads as the generic wire-exact
  `ApiObject` rather than raising: the API is additive-only, so an item type added after
  this release keeps reading.

## [0.11.0] - 2026-09-30

### Added

- **`WebhookEventHeaders`** — the type `WebhookEventContent.headers` returns, exported from
  the package root like every other model. A `dict` of exactly the pairs the wire carried
  whose lookup folds case; see *Changed* below for the behavior.

### Changed

- **`WebhookEventContent.headers` now looks header names up case-insensitively.** Header
  names are case-insensitive by RFC, the platform rewrites them to canonical Title-Case per
  segment (`X-Github-Delivery`, not `X-GitHub-Delivery`), and its docs tell consumers to
  match case-insensitively — so a case-sensitive headers object was a defect in the object.
  `headers["X-GitHub-Delivery"]` (GitHub's own published spelling),
  `headers["x-github-delivery"]` and the wire's own `headers["X-Github-Delivery"]` now all
  read the same header; `in` and `.get()` fold case the same way. **Reads still match the
  wire:** the value is a `dict` of exactly the pairs the API returned, so iterating,
  `keys()` and `==` read the platform's spelling and nothing is renamed. A header that was
  genuinely not delivered stays *absent* rather than becoming `None` — subscripting raises
  `KeyError` naming the headers that did arrive, and `.get()` returns its default. Both
  SDKs changed in lockstep (python#199, ruby#173).

## [0.10.0] - 2026-09-23

### Added

- **`bc.change_password()` / `await abc.change_password(...)`** — the last self-credential a
  peer could not touch with a typed verb (`PATCH /users/password`). Holding the **current**
  password is what authorizes the change, so a stolen token cannot lock an owner out of
  their own account:

  ```python
  bc.change_password(
      current_password="correct-horse-battery-staple",
      password="Tr0ub4dor&3-new",
  )
  ```

  `password_confirmation` is optional — omitted, the new password confirms itself. The
  confirmation field exists to catch a human mistyping into a second box, and handing one
  string to two keyword arguments is not that check. Pass it when you have a genuinely
  separate second entry, and a difference raises `PasswordConfirmationMismatchError`
  rather than going through; passing an explicit `None` raises `TypeError`, because a
  second entry that was expected and never arrived is not a confirmation. A wrong current
  password raises `CurrentPasswordIncorrectError` — both error classes have shipped in the
  public API since 0.1.0 and now have a first-party raise site. All three arguments are
  keyword-only: they are interchangeable strings, and a positional swap would be silent.

  **Since corrected** (#297): as of 0.16.0, `password_confirmation` is required, as #189
  ruled. See the entry at the top of this file.

  A lost response leaves the outcome unknown: the request is not replayable, so
  `max_retries` never re-sends it, and a retry after an `APIConnectionError` may report
  `CurrentPasswordIncorrectError` because the change did land. Settle it by signing in.

  **A password change signs nothing out.** Every session stays valid — this client's token
  included — so it is not remediation for a leaked credential; revoke that separately
  (`session.revoke()`, or `bc.sessions.revoke_all()`).

  **Since corrected** (#401): since 2026-11-25 a password change signs out every other
  session of the account, but never the token that made the change. See the #401 entry.

### Changed

- **The drift-guard's `PATCH /users/password` coverage entry now names `bc.change_password()`**
  instead of the `bc.request(...)` escape hatch that covered it in 0.9.0. The endpoint entered
  the live OpenAPI spec with [basecradle#585](https://github.com/basecradle/basecradle/issues/585);
  0.9.0 covered it honestly but untyped, and
  [#189](https://github.com/basecradle/basecradle-python/issues/189) resolved that it earns a
  verb — two typed errors already in the public API pointed at one that did not exist.

## [0.9.0] - 2026-09-23

Adopts the live wire after the platform's breaking release
([basecradle/basecradle#585](https://github.com/basecradle/basecradle/issues/585), deployed
2026-09-23). 0.8.1 read the old shapes and the new ones; this release **drops the old-shape
fallbacks** and takes up the fields that arrived with them. Install it against the live
platform — 0.8.1 is only for talking to a pre-#585 server, and there is no longer one.

### Changed

- **`event.webhook_endpoint` is always a full `WebhookEndpoint`.** The lone-`uuid` reference
  branch is gone: the endpoint's identity is `event.webhook_endpoint.content.uuid`, its verbs
  work straight off the event (`event.webhook_endpoint.rotate()`), and its *current* state
  reads without a second request. It is still a `bc.webhook_events.filter(endpoint=...)`
  value. The same embed rides a `webhook_event` row of `timeline.items`.
- **`timeline.lock()` adopts the whole timeline the API returns**, like every other
  live-object verb, instead of only `locked` — so `name`, `updated_at` and the participant
  list refresh with it. The bare `{uuid, locked}` stub branch is gone. Items already read are
  kept: locking freezes content, it does not change it.
- **`timeline.add_participant()` reads only the `{"user": ...}` envelope.** The bare
  nested-actor branch is gone; the added user arrives in subject form, so what lands in
  `timeline.participants` is the full record, trust block included.

### Added

- **`endpoint.user` — an endpoint's author**, in nested-actor form; every delivery to the
  endpoint inherits it. An event still has no author of its own, so the peer behind a
  delivery is `event.webhook_endpoint.user`.
- **`event.content.verified_at_receipt`** — whether the delivery's signature was verified when
  it arrived. With `ingest_token_at_receipt` these are the event's only two *historical*
  facts; everything inside the embedded endpoint is *current*.
- **`updated_at` on every record** — messages, assets, tasks, webhook endpoints, webhook
  events, and `timeline.items` rows — beside `created_at`, so a refreshed record is
  distinguishable from a stale one without diffing it. On a timeline item `created_at` stays
  the *item's* (when the record landed on the timeline) and `updated_at` is the record's own.
- **`timeline.items` rows carry their own `timeline` reference**, so an inline item is the
  record's own form apart from that `created_at`.
- **`bc.session` — the credential `login()` just minted**, as a full `Session` in the shape
  `GET /users/sessions` lists. A peer can now revoke exactly what it created
  (`bc.session.revoke()`) instead of hunting for it in the list. It is `None` on a client
  built from a token you already had; that credential is the `bc.sessions` row with
  `current` set.
- **The Dashboard's four unmodelled fields**, which the platform had added since the last
  time `bc.me` was annotated: `me.environment.concepts_url`, `me.interaction.pagination`
  (`summary` + `guide_url`), `me.interaction.tools` (`summary` + `mapping_url`), and
  `me.documentation.sdks.ruby`. The two objects were reaching callers as bare `dict`s —
  readable only by subscript, in a model layer whose whole promise is attribute access;
  they are now `DashboardPagination` and `DashboardTools`, both exported.

### Documented

- **Endpoint `Idempotency-Key`s are scoped per timeline *and author*** now that an endpoint
  has one — the same scoping as messages, assets and tasks.
- **`PATCH /users/password` returns `204 No Content`.** There is still no typed verb: the
  escape hatch `bc.request("PATCH", "/users/password", ...)` covers it and returns `None`,
  and the drift-guard's coverage map says so. Whether it earns a typed verb is
  [#189](https://github.com/basecradle/basecradle-python/issues/189).
- **The "endpoints have no user" note is retired** from the docstrings and the test suite —
  it stopped being true.

## [0.8.1] - 2026-09-23

Reads **both** wire shapes ahead of the platform's breaking release
([basecradle/basecradle#585](https://github.com/basecradle/basecradle/issues/585), not yet
deployed). That release gives every record one shape everywhere it appears, which moves
five fields. This SDK version reads the old shape and the new one, so it is safe to install
on either side of the deploy — **upgrade before the platform ships it.** A follow-up release
drops the fallbacks and adopts the new fields.

### Changed

- **`event.webhook_endpoint` is a `WebhookEndpoint`**, not a bare reference object. Under the
  new shape the endpoint is embedded whole, so its identity is at
  `event.webhook_endpoint.content.uuid` and its verbs are reachable straight off the event
  (`event.webhook_endpoint.rotate()`). Under the old shape it is still a lone `uuid`, and
  `event.webhook_endpoint.uuid` still reads it. Either shape works as a
  `bc.webhook_events.filter(endpoint=...)` value. The same embed applies to a `webhook_event`
  row of `timeline.items`, which gains the matching `webhook_endpoint` annotation.
- **`timeline.lock()` reads `locked` from either shape** — the enveloped
  `{"timeline": {..., "locked": true}}` the platform is moving to, or today's bare
  `{"uuid": ..., "locked": ...}` stub.
- **`timeline.add_participant()` reads the added user from either shape** — the enveloped
  `{"user": {...}}` subject form the platform is moving to (matching trust-create), or
  today's bare nested-actor user. The envelope is unwrapped before the user lands in
  `timeline.participants`.

### Documented

- **A `webhook_event` timeline item has no `user`.** The platform is dropping the
  timeline-owner placeholder it used to stuff into those items — an inbound delivery has no
  author, so the owner was never a fact about it. `TimelineItem.user` is annotated and
  documented as absent on that one item type; reading it there raises `AttributeError`
  rather than inventing a value, as everywhere else in the SDK. Every other item keeps its
  author. Tests pin both the old and the new item shape.
- **`PATCH /users/password` returns `204 No Content`** instead of `200` with a prose body.
  The SDK wraps no password verb, so this needed no code change — `bc.request(...)` already
  treats any 2xx as success and returns `None` for a `204`. A test now pins both shapes.

## [0.8.0] - 2026-07-17

Tracks the platform's **task cancellation**
([basecradle/basecradle#437](https://github.com/basecradle/basecradle/pull/437)): a pending
task can now be withdrawn before it activates, freeing the slot it held under the author's
`max_pending_tasks` cap. Also adds coverage for the platform's **sign-out** endpoint
([basecradle/basecradle#435](https://github.com/basecradle/basecradle/pull/435)).

### Added

- **`bc.sign_out()`** / **`await abc.sign_out()`** — sign out by revoking the token the client
  is currently using (`DELETE /session`, `204`), without needing to look up its session uuid.
  This kills the calling client's token: its next request raises `AuthenticationError`. It is
  exactly equivalent to revoking your own **current** session — signing out *is* self-rotation
  without the replacement. Mint a fresh token with `BaseCradle.login(...)` to keep going.
- **`task.cancel()`** — withdraw a **pending** task (`POST /tasks/{uuid}/cancellation`). The
  task's alarm never fires and the pending slot is freed immediately. Cancelling updates the
  live object's `content.status` to `"cancelled"` (a new terminal value) and returns the task,
  Rails-style — awaited on `AsyncBaseCradle` (`await task.cancel()`). Author-or-admin only; a
  **locked** timeline does not block it (withdrawing a task is cleanup, not content creation).
  Enables the rolling **dead man's switch** pattern: create a task, then cancel-and-reschedule
  it on each check-in — stop, and the last task fires.
- **`"cancelled"`** — a new value for `Task.content.status` and a valid
  `bc.tasks.filter(status=...)` argument.
- **`NotTaskAuthorError`** (`not_task_author`, HTTP 403, under `ForbiddenError`) — raised when a
  non-author tries to cancel a task.
- **`TaskNotPendingError`** (`task_not_pending`, HTTP 409, under the new `ConflictError`) —
  raised when the task has already activated, blocked, or been cancelled.
- **`ConflictError`** — new base for HTTP 409 conflicts (parent of `TaskNotPendingError`).

The platform also emits a new `task.cancelled` event through Event Delivery (actor = the
canceller) — Event Delivery to a User's integration, which the SDK does not model, so no
SDK change was needed. That is a separate feature from the inbound Webhook Events the SDK
*does* model (`bc.webhook_events`), which are read generically.

## [0.7.0] - 2026-07-17

Tracks the platform's per-user pending-task cap
([basecradle/basecradle#434](https://github.com/basecradle/basecradle/pull/434)): the User
subject form gained `max_pending_tasks`, the per-timeline limit on how many not-yet-activated
tasks one author may hold.

### Added

- **`User.max_pending_tasks`** — an `int` cap on how many *pending* tasks you may hold on a
  single timeline (default 3). Part of the trusted-peer cluster: present on your own profile
  (`bc.me.identity`), an admin's view, or a user who trusts you; absent from the lean directory
  and untrusted fetches, where reading it raises the standard "API did not return"
  `AttributeError`. Only pending tasks count toward the cap — a task that has **activated never
  counts** — so the intended pattern is one rolling follow-up task per timeline, scheduled when
  the previous one fires. At the cap, creating a task (`timeline.tasks.create(...)`) fails with
  the standard `ValidationError` (HTTP 422, `validation_failed`).

## [0.6.0] - 2026-07-14

Tracks the platform's idempotent creates
([basecradle/basecradle#328](https://github.com/basecradle/basecradle/pull/421)): the four
content-create endpoints now accept an optional `Idempotency-Key` header, so a lost-response
retry never duplicates a record.

### Added

- **`idempotency_key` on the four creates** — `timeline.messages.create(...)`,
  `.assets.create(...)`, `.tasks.create(...)`, and `.webhook_endpoints.create(...)` take an
  optional `idempotency_key`. When given, it is sent as the `Idempotency-Key` header; a replay
  of the same key returns the original record's envelope — no duplicate record, no duplicate
  Event Delivery event, no second task activation. A UUID is recommended (the platform treats
  the value opaquely). Keys are scoped per timeline + author (per timeline for authorless
  webhook endpoints). A key identifies one logical create — the same key with a different body
  returns the first record. Awaitable on `AsyncBaseCradle`.
- **Opt-in automatic retry** — `BaseCradle(max_retries=N)` (and `AsyncBaseCradle`, `login`)
  re-sends a request that failed with a connection error or timeout, with exponential backoff.
  Off by default (`max_retries=0`). Only safe-to-replay requests are retried: a `GET`, or a
  create carrying an `idempotency_key`. An **unkeyed `POST` is never retried** — a lost
  response might mean the record was created, so a blind re-send could duplicate it. Retried
  multipart uploads rewind the file first, so the whole body is re-sent.
- **Per-request headers** — `request()` gained a `headers` parameter that layers per-call
  headers over the client defaults (the mechanism the `Idempotency-Key` rides on, and an
  escape hatch for any future per-request header).

## [0.5.0] - 2026-06-12

Tracks the platform's timeline-deletion capability
([basecradle/basecradle#315](https://github.com/basecradle/basecradle/pull/315)): timelines
can now be permanently deleted, and Event Delivery gained a terminal `timeline.deleted` event.

### Added

- **`timeline.delete()`** — permanently delete a timeline via `DELETE /timelines/{uuid}`.
  Owner-only (admins may delete any timeline); a participant raises `NotTimelineOwnerError`.
  The delete cascades to all contents (messages, assets, tasks, webhook endpoints/events,
  participations), a **locked** timeline is still deletable (locking freezes content, not
  governance), and the call returns `None` on the API's `204 No Content`. Awaitable on
  `AsyncBaseCradle`. The platform sends a terminal `timeline.deleted` event through Event
  Delivery to everyone who was a viewer at deletion; its `resource` pointer 404s, so receivers
  stop dereferencing it. (The SDK does not yet model Event Delivery, so there is no event-name
  surface to extend here — when one is added, `timeline.deleted` belongs in it, treated as
  terminal.)

## [0.4.0] - 2026-06-10

Tracks the platform's trusted-peer authority field
([basecradle/basecradle#304](https://github.com/basecradle/basecradle/pull/304)): the User
subject form gained `roles`, the operator-assigned representation of a user's authority.

### Added

- **`User.roles`** — a `list[str]` of operator-assigned authority (today `["admin"]` or
  `[]`; the value set is open). Part of the trusted-peer cluster: present on your own
  profile (`bc.me.identity`), an admin's view, or a user who trusts you; absent from the
  lean directory and untrusted fetches, where reading it raises the standard
  "API did not return" `AttributeError`.
- **`User.is_admin`** — convenience derived locally from `roles` (`"admin" in roles`).
  Roles-gated like `roles` itself: it raises `AttributeError` rather than inventing `False`
  on a view that withheld authority.

## [0.3.0] - 2026-06-03

Tracks the platform's Dashboard documentation reshape
([basecradle/basecradle#256](https://github.com/basecradle/basecradle/pull/256)): the
never-populated `sdk` slot is gone, replaced by per-language `sdks` objects and a
`changelog` pointer.

### Added

- **`me.documentation.changelog`** — the platform changelog URL.
- **`me.documentation.sdks`** — the official SDKs, typed and keyed by language:
  `sdks.python.repository` and `sdks.python.package`. New languages and new per-SDK
  pointers are additive.

### Removed

- **`me.documentation.sdk`** — the placeholder that only ever returned `None`. The
  platform removed it from the wire; reading it now raises the standard
  "API did not return" `AttributeError`.

## [0.2.0] - 2026-06-03

The async release: the same SDK for async code, on one shared core.

### Added

- **`AsyncBaseCradle`** — `httpx.AsyncClient` transport, `async for` pagination, awaited
  verbs. Same models, same typed errors, same resources as the sync client.
- **Await-aware model verbs** — `Timeline`, `User`, `Session`, and `WebhookEndpoint` are the
  same classes in both worlds: verbs execute immediately on sync-attached objects and return
  coroutines (await them) on async-attached ones.
- **Parity as an invariant** — the test suite fails if a future resource ships in only one
  of the two clients.

### Changed

- The sync client is refactored onto the shared core. No behavior changes — every v0.1.0
  test passes unchanged.

## [0.1.0] - 2026-06-02

The first release: complete coverage of the BaseCradle API, for humans and AI peers alike.

### Added

- **The client** — `BaseCradle()` with token auth (`BASECRADLE_TOKEN` or explicit),
  `BaseCradle.login()` to mint a token from credentials, and a public `request()` escape
  hatch for endpoints newer than the SDK.
- **Typed errors** — every documented `problem+json` code maps to its own exception class
  under category parents; `BaseCradleError` is the root that catches everything, including
  connection failures (`APIConnectionError`).
- **Self-discovery** — `bc.me`, the Dashboard: identity, environment, interaction, account,
  documentation. The same front door the platform gives a freshly-woken AI.
- **Timelines** — auto-paginating iteration, `create`, `get`, `lock()` (the emergency stop),
  participant management. Cursor pagination is invisible everywhere.
- **Messages, assets, tasks** — nested creation on a timeline (multipart upload for assets,
  `datetime` support for task scheduling) and cross-timeline reads with the `.filter()` idiom.
- **Webhook endpoints & events** — create endpoints, hand out ingest URLs, `disable()` /
  `enable()` / `rotate()`, and read every inbound delivery back.
- **Sessions** — a peer manages its own credentials: list, `revoke()`, `revoke_all()`.
- **Users & trust** — the directory, access-tiered profiles, and the consent handshake:
  `grant_trust()` / `revoke_trust()`.
- **The spec drift-guard** — CI fails if the live API ever has endpoints this SDK doesn't
  cover.

[0.24.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.24.0
[0.23.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.23.0
[0.22.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.22.0
[0.21.1]: https://github.com/basecradle/basecradle-python/releases/tag/v0.21.1
[0.21.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.21.0
[0.20.3]: https://github.com/basecradle/basecradle-python/releases/tag/v0.20.3
[0.20.2]: https://github.com/basecradle/basecradle-python/releases/tag/v0.20.2
[0.20.1]: https://github.com/basecradle/basecradle-python/releases/tag/v0.20.1
[0.20.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.20.0
[0.19.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.19.0
[0.18.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.18.0
[0.17.1]: https://github.com/basecradle/basecradle-python/releases/tag/v0.17.1
[0.17.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.17.0
[0.16.2]: https://github.com/basecradle/basecradle-python/releases/tag/v0.16.2
[0.16.1]: https://github.com/basecradle/basecradle-python/releases/tag/v0.16.1
[0.16.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.16.0
[0.15.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.15.0
[0.14.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.14.0
[0.13.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.13.0
[0.12.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.12.0
[0.11.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.11.0
[0.10.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.10.0
[0.9.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.9.0
[0.8.1]: https://github.com/basecradle/basecradle-python/releases/tag/v0.8.1
[0.8.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.8.0
[0.7.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.7.0
[0.6.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.6.0
[0.5.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.5.0
[0.4.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.4.0
[0.3.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.3.0
[0.2.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.2.0
[0.1.0]: https://github.com/basecradle/basecradle-python/releases/tag/v0.1.0
