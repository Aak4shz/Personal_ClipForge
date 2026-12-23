"""Normalize archive metadata on locally built release source distributions."""

from __future__ import annotations

import gzip
import os
import sys
import tarfile
from pathlib import Path
from tempfile import NamedTemporaryFile


def normalize(archive: Path, epoch: int) -> None:
    with NamedTemporaryFile(dir=archive.parent, prefix=".sdist-", delete=False) as output:
        staged = Path(output.name)
        try:
            with (
                tarfile.open(archive, "r:gz") as source,
                gzip.GzipFile(filename="", mode="wb", fileobj=output, mtime=epoch) as compressed,
                tarfile.open(fileobj=compressed, mode="w") as target,
            ):
                for member in sorted(source.getmembers(), key=lambda item: item.name):
                    if not (member.isdir() or member.isfile()):
                        raise ValueError(f"unexpected source archive member: {member.name}")
                    member.uid = member.gid = 0
                    member.uname = member.gname = "root"
                    member.mtime = epoch
                    member.pax_headers = {}
                    if member.isdir():
                        target.addfile(member)
                    else:
                        contents = source.extractfile(member)
                        assert contents is not None
                        with contents:
                            target.addfile(member, contents)
            output.close()
            staged.replace(archive)
        finally:
            staged.unlink(missing_ok=True)


if __name__ == "__main__":
    for path in sys.argv[1:]:
        normalize(Path(path), int(os.environ["SOURCE_DATE_EPOCH"]))
