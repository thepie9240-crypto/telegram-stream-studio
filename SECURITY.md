# Security and private configuration

Never commit `.env`, `data/`, `logs/`, StringSessions, SSH keys, media files, or a generated `connect_colab.py`. The supplied `.gitignore` excludes these, and `scripts/check_public_tree.py` checks the publishable tree without printing suspected values. Automated checks are an extra safeguard, not a complete privacy review.

Only the paired owner may configure accounts and choose permitted group admins. A streaming StringSession may belong to another account; it grants access to that Telegram account. Prefer a dedicated account and review active sessions in Telegram Settings → Devices. Revoking a StringSession requires revoking the corresponding Telegram authorization, not merely removing it from bot settings.

The notebook receives temporary restricted SSH forwarding access and a bot authorization for direct media download. Treat the generated script, notebook and runtime as sensitive. Clear code/output before sharing notebooks. Do not publish even an expired connection payload.

The bridge must stay bound to `127.0.0.1:8768`. The dedicated SSH identity only permits local forwarding there, no interactive shell. The bootstrap pins the VPS host key. Do not disable host-key checking to solve a connection failure.

Keep the encryption key with private backups. Do not upload PM2 JSON dumps, raw Telegram updates or full environment output in issues. If you discover a vulnerability, report a minimal redacted reproduction through a private maintainer channel. Never include a real token, session, private key, phone number or chat history.

If a credential was exposed, revoke/rotate it at its issuer and replace your private local configuration. Deleting a public file or commit alone does not revoke a credential.
