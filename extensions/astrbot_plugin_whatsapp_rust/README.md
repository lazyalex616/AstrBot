# WhatsApp for AstrBot

This platform plugin works independently of AstrWeave Assistant. It uses a [local Rust linked-device client](../../clients/whatsapp/README.md) over private standard input and output. Each platform instance has its own process and data directory.

1. Build the client with `cargo build --release --locked --no-default-features` in `clients/whatsapp`. Install its `astrweave-whatsapp` executable on the AstrBot service PATH.
2. Copy this directory as `data/plugins/astrbot_plugin_whatsapp_rust` under AstrBot 4.30.5. Use AstrBot's plugin reload action. Ensure the runtime has qrcode and Pillow.
3. Set AstrBot's default model and reply policy before enabling a device. Under **Platforms**, add **WhatsApp** with a unique ID such as `whatsapp`. Use the regular AstrBot routing policy for standalone deployments. The bundle reserves `aw_whatsapp` for assistant-managed pairing. Keep existing device IDs unchanged to retain their linked profiles.
4. As the WebUI owner open **Extensions → WhatsApp**. On the phone open **Linked devices → Link a device** and scan the current code. Wait for the connected state. If the code expires use Reconnect. After a phone unlink, explicitly link the original account again. Use a new instance ID for a different account. Keep pairing codes private.
5. The owner page reads `GET /api/v1/plugins/extensions/astrbot_plugin_whatsapp_rust/status` via the host bridge. API keys cannot access pairing codes.

The adapter forwards new private and group messages, quotes, mentions, attachments and available author recalls. It suppresses self messages, broadcast and history events. Standalone sessions resolve incoming attachments before dispatch. Assistant-managed sessions defer the media download until a rule admits the sender. The Rust client keeps its own local chat index in both modes. Protect `data/astrweave/whatsapp` and keep the desktop and service profiles separate.

Update the Rust executable with the plugin to get the matching connection and deadline checks. Treat a send timeout as an unknown outcome. Inspect the destination before repeating it. This unofficial integration has offline contract tests and requires real-device interoperability validation.
