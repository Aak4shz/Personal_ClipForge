# ClipForge feature backlog

Add ideas here as they come up. Work through one feature at a time and check it off after testing it with a real video or, for Linux support, a clean install.

## Current scope

- ClipForge runs in the terminal and processes local video files.
- The current release outputs WebM with a hard cap of 4 MiB per clip.
- Preserve source resolution, orientation, and frame timing by default. Resolution or frame rate reduction requires an explicit choice.
- Focus on the footage we use, such as 1920×1080 and 1920×720. 4K is outside the current test scope.

## Backlog

- [ ] **1. Interactive terminal menu**
  - Run `clipforge` with no arguments in an interactive terminal to open a numbered menu with **Split a video** and **Resume a job**.
  - Accept a pasted video path, including filenames with spaces. Show duration, resolution, frame rate, expected clip count, and the output folder before asking for confirmation.
  - Reuse the existing split, resume, dashboard, and report behavior. Keep direct CLI commands available for scripts.
- [ ] **2. Linux install and compatibility**
  - Start with clean install and encode tests on Arch Linux, Ubuntu LTS, and Fedora. Expand the support list as more distributions are verified.
  - Run `clipforge doctor` to check FFmpeg, FFprobe, VP9, and Opus. Confirm the installed `clipforge` command opens the menu and completes a WebM encode.
- [ ] **3. Verify source resolution, orientation, and frame timing**
  - Test 1920×1080 and 1920×720, rotated phone footage, and variable frame rate footage.
  - Check that the default output preserves the source's displayed orientation, dimensions, and frame timing while respecting the 4 MiB cap.
- [ ] **4. Improve quality under the 4 MiB cap**
  - Start with the first 10 seconds of the real 10:12 smoke-test video. That run produced 62 clips within the size cap, with one clip marked `NEEDS_REVIEW` after the quality check.
  - Check whether a different encoding setting can reach SSIM 0.9500 for that clip while keeping its resolution and frame timing and staying within 4 MiB. Keep `NEEDS_REVIEW` visible when a clip misses the quality threshold.
- [ ] **5. Selectable clip output formats (future)**
  - Let users choose the output format when splitting a video.
  - Decide which formats to support first and verify that the generated clips play with compatible video and audio codecs.
