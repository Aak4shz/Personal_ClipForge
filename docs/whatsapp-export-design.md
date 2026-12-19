# WhatsApp exports

Implement the workflow in `WhatsApp gifs-sticker.md` using saved, verified clips.

## Approach

Extend the existing Jobs flow with a Clips screen and a GIF / WhatsApp Sticker / Both format selector. Conversion runs sequentially in a cancellable worker. Reuse job records, subprocess lifecycle handling, and atomic file publication. A global split-mode switch would obscure which saved clips are converted; a separate application would duplicate job browsing.

## User flow

- Load a job, open Clips, preview a clip externally, and select one or more available clips.
- Show source range, duration, and missing or modified file status. Reject unavailable or changed clips before conversion.
- Choose GIF, WhatsApp Sticker, or Both. Offer output width for GIFs and explicit start/end selection for stickers longer than ten seconds. Show the selected range before conversion.
- Choose keep, replace, or another copy for existing outputs. Display per-format progress, errors, duration, size, and final paths. Stop terminates the active process; Retry selects only unsuccessful items.

## Encoding and persistence

Generate silent looping palette-based GIFs and silent animated WebP stickers. Fit oriented footage into a transparent 512-square canvas. Check encoder availability before allowing sticker exports. Try a bounded sequence of frame rates and quality levels without silently shortening the selection.

Validate decoded outputs before atomic publication. Sticker checks include dimensions, animation frame count, frame durations, total duration, and the specification's 512,000-byte cap. Exhausted retries request a shorter range. Preserve previous outputs on failure.

Store export results separately from split counters, with per-format states and selected ranges, so reopening the job supports retry. Validate all persisted paths and ranges before use. Original clips and split metadata remain intact.

## Scope and verification

Changes reach TUI navigation and controls, clip loading, conversion commands and cancellation, export result persistence, validation, and unit/integration tests. No phone application or automatic WhatsApp upload is included.

Test real GIF/WebP conversion, portrait/landscape framing, oversize retries, invalid ranges, missing or changed clips, existing targets, partial success, cancellation, retry, and TUI selection. Phone sharing and sticker import require a separate manual check.
