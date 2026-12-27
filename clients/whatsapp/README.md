# AstrWeave WhatsApp

An independent Rust desktop client with a local stdio adapter for AstrBot. The native UI, message model, history index, attachment handling and process protocol live in this crate. The MIT-licensed [whatsapp-rust](https://github.com/oxidezap/whatsapp-rust) library supplies the linked-device protocol, transport, session store and cryptography.

## Desktop

Build with Rust 1.95 or later and a C compiler. On Windows a Visual Studio developer shell provides the SDK resource compiler for the icon. On Linux, provide OpenGL, X11 or Wayland, xkbcommon, a desktop portal for the file picker and a CJK font such as Noto Sans CJK for Chinese.

```sh
cargo run --locked --release
cargo run --locked --release -- --profile second
cargo run --locked --release -- --offline
```

Pair through WhatsApp's **Linked devices** screen on the phone. Click the account status to view a replacement QR code or reconnect. Select an existing conversation, sync groups or start a chat with an international phone number. Drag a file onto the conversation or use the file picker. Enter sends, Shift+Enter inserts a newline, and Ctrl+F focuses search. Drafts stay in memory when switching chats. The message menu offers copying, starring and reactions. Read receipts are explicit and use the account privacy setting. Pinning, archiving and starring are local changes.

Use a separate profile for each account and running process. The default location is the platform's application data directory. An explicit `--data-dir DIR` overrides the profile. Protect the entire directory. The SQLite database holds device credentials, the redb index contains readable chat history and original message data, and the media directory holds downloaded files. The client never launches received files automatically.

When the last QR code expires, choose **Reconnect** to request a fresh series. After the phone explicitly removes a linked device, the client remembers the unlink even across restarts. Choose **Reconnect** to link the same account again. The new device uses another SQLite file. Earlier credentials and the account's local history stay in the profile. A normal connection outage reuses the original credentials. For a different phone number, choose a different profile.

## Local adapter

The headless build bundles SQLite and omits GUI dependencies.

```sh
cargo build --release --locked --no-default-features
target/release/astrweave-whatsapp --headless --profile service
```

Use private process pipes and keep profiles outside the checkout and build context. Only trusted local code may send commands because an attachment path grants access to files the process can read. Keep stdout out of logs. It contains messages, identifiers and short-lived QR payloads.

Each request occupies a single UTF-8 JSON line of up to 1 MiB with a unique string `id` and an `op`. Responses contain the same `id`, `ok` and either `data` or `error`. Events can arrive between responses. Omit unused fields. Times are Unix seconds.

| Operation | Input and behavior |
| --- | --- |
| `status` | Returns `state`, `generation`, `me`, `lid`, `qr`, `error`, `expires_at` and, once online, `epoch`. Discard an expired QR even if no replacement has arrived. |
| `chats` | Returns `data.chats` with previews, unread counts and flags. Omit `limit` for the full list. An explicit limit is capped at 100. |
| `messages` | Requires `chat`. Optional `query`, `starred` and `limit` (1–2000). Returns recent matches in chronological order. |
| `send` | Requires `chat` and `text` or an absolute `path`. Accepts `reply_to`, an array of JIDs in `mentions`, a document display `filename` and `kind` of image, video, audio or document. Include all source message IDs in `origins` on each reply part, even without a quote. Each is checked immediately before send. Returns `data.message_id`. Send captioned audio as a document. |
| `download` | Requires `chat` and `message_id`. Returns `data.path` under the profile. Uploads and downloads are limited to 64 MiB each. |
| `reaction` | Requires `chat`, `message_id` and `text`. An empty string removes the reaction. |
| `read` | Requires `chat`. Targets `message_id` or the next 100 unread messages. Only acknowledged incoming messages reduce the local unread count. |
| `groups`, `members` | Refresh the group list or get membership for a group `chat`. |
| `pin`, `archive`, `star`, `typing` | Require `chat` and a boolean `enabled`. Star also requires `message_id`. |
| `reconnect`, `stop` | Restart transport or close gracefully. Wait for process exit before reusing the profile. EOF, SIGINT and Unix SIGTERM also close the client. |

Use numeric JIDs ending in `@s.whatsapp.net`, linked identities ending in `@lid`, or groups ending in `@g.us`. Only route live `message` events into the assistant and skip `from_me`. Messages include `chat`, `sender`, `name`, `is_group`, `message_id`, `timestamp`, `kind`, `text`, `filename`, `mime`, `mentions`, `mentioned_me`, `reply_to`, `reply_sender` and `reply_to_me`. Separate events report status, history progress, changes, reactions, typing and receipts. Verify delivery before retrying a timed-out send.

Each child starts at generation 1. An explicit reconnect advances `generation`. Each online transition within it advances `epoch`. Discard pending work on disconnect or process change. Pass the original message's `me` as `expected_me` and copy its `generation` and `epoch` into account requests. Set `deadline_ms` to the absolute Unix time in milliseconds to expire work while queued. A timeout does not cancel a message the server already accepted.

After an unlink, wait for an explicit `reconnect` request. If the connection recovered, or the original generation has changed, the client reports `skipped`. Otherwise wait for a new `qr` or `online` event before proceeding.

The `recall` event reports verified removals learned through catch-up or history sync. Use `me`, `generation`, `epoch`, `chat` and `reply_to` to invalidate matching local memory. Never prompt a model or send a reply for these events.

## Verification and limits

```sh
cargo fmt --check
cargo clippy --locked --all-targets -- -D warnings
cargo test --locked
cargo test --locked --no-default-features
```

Offline mode opens the history index without starting a network client or initializing device credentials. Historical transfers and offline catch-up do not generate live bot messages. View-once and disappearing messages are excluded. Calls, status feeds, channels, polls, message editing and initiating remote deletion are currently unsupported. Incoming author revocations replace the local body with a tombstone, scrub cached quotes and emit a live message with kind `revoke` and the original ID in `reply_to`. Revocations require a matching stored sender and timestamp. Cross-author admin revocations are skipped. Group receipts and reactions summarize activity. This unofficial client still needs interoperability testing with an explicitly authorized account.
