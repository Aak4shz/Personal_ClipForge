#!/usr/bin/env bash
# Generate local deterministic test media fixtures for ClipForge (RULE-35).
# Generated media stays out of git (see .gitignore).

set -euo pipefail

OUT_DIR="${1:-tests/fixtures}"
INCLUDE_10M="${2:-}"

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "error: ffmpeg is required to generate fixtures" >&2
    exit 3
fi

mkdir -p "$OUT_DIR"

gen_av() {
    local name="$1"
    local vsrc="$2"
    local dur="$3"
    local extra_args="${4:-}"
    local ac="${5:-2}"
    # shellcheck disable=SC2086
    ffmpeg -y -nostdin -loglevel error \
        -f lavfi -i "$vsrc" \
        -f lavfi -i "anoisesrc=d=$dur:c=pink:r=48000" \
        -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
        -ac "$ac" -c:a aac -b:a 96k -shortest \
        $extra_args \
        "$OUT_DIR/$name"
}

echo "Generating Phase 14 fixture matrix in $OUT_DIR..."

# 1. Standard 10s 1080p30
gen_av "10s_1080p30.mp4" "testsrc2=size=1920x1080:rate=30:duration=10" 10

# 2. 60fps 1080p60
gen_av "60fps_1080p60.mp4" "testsrc2=size=1920x1080:rate=60:duration=6" 6

# 3. 4K UHD (3840x2160)
gen_av "4k_uhd.mp4" "testsrc2=size=3840x2160:rate=24:duration=4" 4

# 4. VFR (mixed timestamps via setpts)
ffmpeg -y -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=640x360:rate=30:duration=6" \
    -vf "setpts='if(lt(N,90),N/30/TB,3+(N-90)/15/TB)'" \
    -fps_mode vfr -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
    "$OUT_DIR/vfr_variable.mkv"

# 5. High-motion noisy clip
gen_av "high_motion.mp4" "mandelbrot=size=1280x720:rate=30:maxiter=40" 6 "-t 6"

# 6. Low-light dark frame sequence
gen_av "low_light.mp4" "color=c=#080810:size=640x360:rate=24:duration=4" 4

# 7. HDR 10-bit (bt2020 + smpte2084 metadata)
ffmpeg -y -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=640x360:rate=24:duration=4" \
    -c:v libx264 -preset ultrafast -pix_fmt yuv420p10le \
    -color_primaries bt2020 -color_trc smpte2084 -colorspace bt2020nc \
    "$OUT_DIR/hdr_10bit.mp4"

# 8. Rotated 90 degrees
ffmpeg -y -nostdin -loglevel error \
    -display_rotation 90 -f lavfi -i "testsrc2=size=640x360:rate=24:duration=4" \
    -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
    "$OUT_DIR/rotated_90.mp4"

# 9. Non-square SAR (4:3 pixel aspect ratio)
ffmpeg -y -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=640x480:rate=24:duration=4" \
    -vf "setsar=4/3" \
    -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
    "$OUT_DIR/nonsquare_sar.mp4"

# 10. Audio layout variants: none, mono, stereo, 5.1, 7.1
ffmpeg -y -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=640x360:rate=24:duration=4" \
    -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
    "$OUT_DIR/audio_none.mp4"

gen_av "audio_mono.mp4" "testsrc2=size=640x360:rate=24:duration=4" 4 "" 1
gen_av "audio_stereo.mp4" "testsrc2=size=640x360:rate=24:duration=4" 4 "" 2

ffmpeg -y -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=320x240:rate=24:duration=4" \
    -f lavfi -i "sine=frequency=440:sample_rate=48000:duration=4" \
    -filter_complex "[1:a]pan=5.1|FL=c0|FR=c0|FC=c0|LFE=c0|BL=c0|BR=c0[aout]" \
    -map 0:v -map "[aout]" -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
    -c:a flac -shortest "$OUT_DIR/audio_51.mkv"

ffmpeg -y -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=320x240:rate=24:duration=4" \
    -f lavfi -i "sine=frequency=440:sample_rate=48000:duration=4" \
    -filter_complex "[1:a]pan=7.1|FL=c0|FR=c0|FC=c0|LFE=c0|BL=c0|BR=c0|SL=c0|SR=c0[aout]" \
    -map 0:v -map "[aout]" -c:v libx264 -preset ultrafast -pix_fmt yuv420p \
    -c:a flac -shortest "$OUT_DIR/audio_71.mkv"

# 11. Truncated file (unreadable moov/tail)
cp "$OUT_DIR/audio_stereo.mp4" "$OUT_DIR/truncated.mp4"
truncate -s 2048 "$OUT_DIR/truncated.mp4"

# 12. Weird filename (spaces, brackets, ampersand, parens)
cp "$OUT_DIR/audio_stereo.mp4" "$OUT_DIR/weird name [1] (test) & more.mp4"

# 13. Mid-corrupt MPEG-TS (middle region damaged, edges intact)
ffmpeg -y -nostdin -loglevel error \
    -f lavfi -i "testsrc2=size=320x240:rate=24:duration=9" \
    -c:v libx264 -preset ultrafast -pix_fmt yuv420p -g 24 \
    -f mpegts "$OUT_DIR/mid_corrupt.ts"
python3 -c '
from pathlib import Path
p = Path("'"$OUT_DIR"'/mid_corrupt.ts")
data = bytearray(p.read_bytes())
mid = len(data) // 2
span = max(188 * 20, len(data) // 6)
data[mid - span // 2 : mid + span // 2] = b"\xff" * span
p.write_bytes(bytes(data))
'

# 14. Optional 10-minute 1080p30 fixture (SM-4)
if [ "$INCLUDE_10M" = "--standard-10m" ]; then
    echo "Generating 10-minute 1080p30 fixture (SM-4)..."
    gen_av "standard_10m_1080p30.mp4" "testsrc2=size=1920x1080:rate=30:duration=600" 600
fi

echo "Fixtures ready in $OUT_DIR."
