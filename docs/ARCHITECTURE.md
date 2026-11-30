# Architecture

```text
Telegram bot PM (VPS) ---- metadata/job ----> interactive T4 notebook
Telegram file CDN/MTProto ----------------> notebook download
                                            |
                               optional subtitles + GPU H.264
                               AAC + Opus per source language
                                            |
VPS library <----- verified MKV / private SSH-forwarded WebSocket
    |
    +-- RTMP: H.264 + selected AAC --> Telegram broadcast
    +-- Watch: H.264 + selected Opus --> Telegram group-call screen share
```

`bot.py` owns routing, pairing, settings and task coordination. `studio_bridge.py` serves a checked runtime bundle and finite preparation jobs over localhost WebSocket. `studio_bootstrap.py` is a template: connection data is generated at runtime from your own private VPS configuration. It verifies the SSH host key and downloaded runtime SHA-256.

The notebook (`studio_client.py`, `unified_media.py`, `subtitle_tools.py`, `encode_profiles.py`) uses a temporary bot MTProto authorization to download a forwarded document. This is separate from the VPS update handler; the notebook does not run another polling bot. Your streaming user's StringSession stays on the VPS. Treat the generated notebook connection script and its runtime as private: it receives temporary transfer access and bot download authorization.

`unified-publisher` sends prepared H.264/Opus with a common RTP/RTCP timing reference and bounded asynchronous queues. `rtmp_player.py` selects prepared AAC for FFmpeg remux/copy. `direct-publisher`, `hd-publisher` and `watch_worker.py` retain the experimental/legacy paths. Modified gotgcall forks are included for source builds.

The main MKV contains one H.264 video stream followed by AAC tracks and matching Opus tracks, retaining language/title labels. This is a multi-track container, not two separately encoded video files. Telegram receives one selected language per stream; a local player can select any stored audio track.

`video_library.py` caps entries at 15. `library_store.py` journals deletion before moving assets, restores uncommitted deletions after a crash and removes known scratch/partial files at startup. `service_health.py` atomically writes current task state and enforces a Linux singleton lock. `service_guard.py` checks the actual process PID/heartbeat, never historical pause log messages.

There are separate live, preparation and export tasks. Preparation/export progress does not overwrite playback position or pause state. Settings are Fernet encrypted under `CONFIG_KEY` and atomically saved; credentials are not shipped in this repository.
