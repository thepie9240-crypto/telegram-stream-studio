# Third-party source and assets

- The native publishers include or depend on [gotgcall](https://github.com/annihilatorrrr/gotgcall), with local H.264 packetization, timing, audio and control changes. Preserve the GPL-3.0 `LICENSE` in each publisher/fork and each publisher's `THIRD_PARTY_NOTICES.txt`.
- Go module dependencies are pinned in each `go.mod`/`go.sum`; the license texts and notices shipped with those dependencies continue to apply.
- `assets/NotoSansSinhala-Regular.ttf` and `assets/NotoSansSinhala-Bold.ttf` are Noto Sinhala fonts. See `assets/NOTO_LICENSE.txt` for the SIL Open Font License and package notices. Keep these with redistributed fonts.
- Python dependencies and FFmpeg are installed separately under their own licenses. They are not bundled as executable environments in this repository.
- Prebuilt native publishers, production sessions, live environment files, media, thumbnails, captions and historical deployment/test logs are intentionally excluded. All native publisher source required for building this project is included.
