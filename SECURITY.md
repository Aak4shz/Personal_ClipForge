# Security policy

Use GitHub's private vulnerability reporting for this repository. Include the
ClipForge version or commit, Python and FFmpeg versions, and enough detail to
reproduce the issue. Redact local paths and credentials from any attachments.
For a media-specific issue, describe the input first and share a minimal sample
privately if requested.

[Report a vulnerability privately](https://github.com/Aak4shz/Personal_ClipForge/security/advisories/new)

If the private form is unavailable, contact the maintainer through their GitHub profile to arrange a private channel.

[Maintainer profile](https://github.com/Aak4shz)

Security fixes target the latest release. ClipForge runs FFmpeg on the local
machine. Keep FFmpeg and its codecs updated through your distribution. Use
OS-level isolation with limited filesystem access for untrusted media.

Use a job folder that other users cannot write to. ClipForge verifies media and
metadata from those folders, and its process limits reduce resource use. The
decoder subprocess still runs with your account's permissions.

The dependency audit currently reports Pillow 13.0.0 under CVE-2026-137940.
The affected ImageMath arithmetic has no call site in ClipForge. The export
validator uses Pillow to decode GIF and WebP only. Keep the audit enabled and
use an official patched release when available.
[Official advisory](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9)

Reports and job records can include paths. Use **Jobs → Report** for a redacted
copy suitable for sharing.
