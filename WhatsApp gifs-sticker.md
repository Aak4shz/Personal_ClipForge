# From video clips to WhatsApp GIFs and stickers

Split the source videos first. Open the finished job, pick the clips worth sharing, and export each one as a GIF, an animated WhatsApp sticker, or both. **Saved clip** uses the verified WebM. Select **Source: Original (HQ)** to encode the same time range directly from the original video. Review shows the original path before conversion. New jobs record a SHA-256 digest of the entire source. Older jobs can use a sampled fingerprint. If the original is unavailable or changed, select **Saved clip** to export the verified WebM.

## How it works in the terminal

1. Open ClipForge, choose one or more videos, and split them into clips. Start with the usual 10-second duration. People who already have a finished job can start from **Jobs**.
2. Open the job and choose **GIF / Stickers**. Select finished clips with Space. The list shows where each clip starts in the original, and the Start and End fields are relative to each clip.
3. Choose **GIF**, **WhatsApp Sticker**, or **Both**, then review and confirm. For stickers, select at most 10 seconds.
4. The result shows the file path, source mode, decoded dimensions, average FPS, duration, byte size, and palette or WebP quality setting. Use **Retry unsuccessful** to rerun a failed or stopped export. When retrying Original (HQ) or Replace, review and confirm the saved choices.

```mermaid
flowchart TD

    A ["Choose source videos"] --> B["Split and verify the video clips"]
    B --> C["Open Jobs and select finished clips"]
    C --> D["Choose an export format"]
    D -->|"GIF or Both"| E["Encode a silent GIF"]
    D -->|"WhatsApp Sticker or Both"| F["Encode a silent animated WebP"]
    E --> G["Check and save in gifs/"]
    F --> H["Check sticker limits and save in stickers/"]
    H --> I["Import through the phone's sticker pack workflow"]
```

## What each format produces

| Setting | GIF | WhatsApp sticker |
|---|---|---|
| File | Looping `.gif` | Animated `.webp` |
| Audio | Silent | Silent |
| Frame | Keeps the clip's proportions at the chosen output size | Fits the whole frame on a 512 × 512 transparent canvas |
| Duration | Uses the selected clip range | A maximum of 10 seconds |
| File size | Show the actual size after export | A maximum of 500 KB |
| What the user gets | A file to open or share | A sticker asset to add through a compatible pack importer |

WhatsApp's sample pack validator puts the byte limit at 512,000, requires at least two frames, and checks that every frame lasts at least 8 ms. Use those checks on the final WebP. The current 4 MiB cap applies to split video files. Stickers keep their own limit even if ClipForge later adds an unlimited video export. [WhatsApp sticker requirements](https://github.com/WhatsApp/stickers/blob/main/Android/README.md#sticker-art-and-app-requirements) · [WhatsApp Android sample validator](https://github.com/WhatsApp/stickers/blob/main/Android/app/src/main/java/com/example/samplestickerapp/StickerPackValidator.java)

## Framing the sticker

The export fits the whole picture in the square. A 1920 × 1080 frame scales to 512 × 288, leaving 112 pixels of transparent padding above and below. Portrait clips get padding at the sides. FFmpeg applies display orientation and the pixel aspect ratio so phone footage stays upright and anamorphic footage keeps its proportions.

![A landscape frame fitted to a square canvas, with a 288-pixel image centered between two 112-pixel transparent bands.](docs/assets/whatsapp-sticker-framing.png)

## Fitting real footage into 500 KB

A quiet shot can fit at settings that are too expensive for ten seconds of gameplay or handheld footage. Sticker export starts at up to 15 FPS and WebP quality 90. It tries lower frame rates and compression settings when needed, holding quality at or above **Sticker quality floor** (60 by default). The selected duration stays fixed within the format’s timing precision. On busy footage, a 2–3-second selection gives each frame more of the 500 KB budget.

If the file still exceeds the limit at a usable quality, ask the user to pick a shorter section and show the chosen range before encoding. Preview the first frame too, since WhatsApp returns to it when the animation finishes looping. Report an export as complete only after decoding it and checking its dimensions, frame timings, total duration, and file size. [WhatsApp animation guidance](https://github.com/WhatsApp/stickers/blob/main/Android/README.md#sticker-art-and-app-requirements)

GIF uses a maximum width of 960 pixels by default, adjustable up to 1920, and caps the frame rate at 20 FPS. The balanced default caps each GIF at 8 MiB (8,388,608 bytes). If a candidate exceeds this limit, ClipForge retries with lower FPS and an adaptive canvas width while preserving the selected duration, then fully decodes and verifies the accepted output. The size field can be changed from 1 to 256 MiB, or set to 0 for HQ with the original 256 MiB safety limit. If it cannot fit at the balanced floor (up to six attempts, no automatic crop or trim), choose a shorter range or a larger limit. Choose Copy or Replace to regenerate a large existing GIF. Smaller sources keep their resolution, and slower sources keep their cadence where the timing permits. Lanczos scaling and a dithered, optimized palette help preserve detail within GIF’s 256-color limit. Two FFmpeg passes build and apply the palette with separate frame streams, which avoids buffering the full selection. Tagged PQ or HLG footage is tone-mapped to SDR with FFmpeg’s `zscale` and `tonemap` filters. [FFmpeg GIF palette filters](https://ffmpeg.org/ffmpeg-filters.html#palettegen) · [FFmpeg WebP codec documentation](https://ffmpeg.org/ffmpeg-codecs.html#libwebp)

## Saving files and handling failures

Keep conversion outputs beside the finished clips. When testing new settings against an old export, choose Copy or Replace rather than Keep (which deliberately retains the old file). Giving each export the same clip number makes it easy to find the video later.

```text
family-video/
├── clip_0001.webm
├── clip_0002.webm
├── manifest.json
├── report.json
├── gifs/
│   └── clip_0002.gif
└── stickers/
    └── clip_0002.webp
```

Use the saved job's clip records to populate the selection screen. If a finished clip has been moved, removed, or changed on disk, show that next to its row before starting an export. Previous jobs should be available for conversion without a new split.

Write each result to a temporary file and move it into place only after validation. If the target name already exists, offer to keep it, replace it, or save another copy. A failed replacement should leave the previous export available. **Stop** should end the active conversion and leave earlier exports where they are. If a GIF succeeds and its sticker fails, show both results so **Retry** can run just the failed export. Keep conversion errors out of the split job's clip counts.

## Getting the files into WhatsApp

Test the GIF by moving the exported file to a phone and sharing it through the intended WhatsApp client. Check whether the recipient sees an inline animation or receives a file attachment. WhatsApp's help page describes its built-in GIF picker. An external GIF needs its own sharing test. [WhatsApp Help Center on GIFs](https://faq.whatsapp.com/674208810641277/)

For a sticker, import the WebP with a compatible phone app or sticker pack workflow, then send it in a chat. WhatsApp's official third-party integration uses packs of 3 to 30 stickers. A pack contains either animated or static stickers, and the user adds it themselves. ClipForge can export one WebP at a time. To test the official pack route, select **WhatsApp Sticker** for at least three clips and put the results in an animated pack. An **Add to WhatsApp** button would need a phone-side integration. [WhatsApp sticker pack integration](https://github.com/WhatsApp/stickers/blob/main/Android/README.md#sticker-art-and-app-requirements)

## First build and live checks

Start with the clip list and export one clip as **Both**. Once that works, let users select more clips and run them one at a time using the same conversion worker. Sequential conversion makes it easier to stop a job and see which file failed. Measure the time per format on actual clips before adding parallel exports.

| Check | Pass condition |
|---|---|
| Export both formats from a saved 10-second clip | Both files animate silently. The saved video and its job record stay intact. |
| Use landscape and portrait footage | The sticker is upright, fits within 512 × 512, and keeps the full picture. |
| Use a busy clip that exceeds the sticker budget | The exporter either produces a valid WebP or asks for a shorter selection. |
| Stop during a batch, then retry | Finished exports are still available. The interrupted item can be exported later. |
| Share on a phone | Record how the GIF appears in chat. Confirm that the imported sticker animates for the recipient. |
