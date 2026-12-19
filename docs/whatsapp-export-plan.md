# WhatsApp Export Implementation Plan

Goal: implement docs/whatsapp-export-design.md.
Architecture: separate exporter with atomic results; a TUI clip modal reuses saved manifests.
Tech stack: Python, FFmpeg, Textual, Pillow for full animated WebP decoding.

- [x] Export engine: load and hash-check saved clips, validate ranges, bounded encoding retries, full-frame decoding, atomic outputs, persistent results, cancellation and job lock. Test limits, corrupt files, changed input and failed replacement.
- [x] TUI: Jobs/Clips navigation, multi-selection, format toggle, range and width inputs, collision policy, preview, Stop and Retry. Test the controls and worker lifecycle.
- [x] Real encoding and regression verification; document phone-side import limitation.

Review focus: symlink paths, changed clips, interrupted replacements, partial Both success, reopening retry records.
