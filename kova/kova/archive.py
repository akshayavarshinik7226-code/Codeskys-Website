"""Safe extraction of uploaded ZIP archives.

Every entry is checked *before* anything is written, and sizes are enforced again
while writing because ZIP headers can lie:

* no absolute paths, drive letters, ``..`` segments, NUL bytes or over-long names
* no symbolic links, device files or other non-regular entries
* no encrypted entries
* limits on entry count, total size, single-file size and compression ratio
  (decompression bombs), counted from the bytes actually written
* duplicate names (case-insensitively, so Windows and macOS uploads behave) refused

Nothing extracted is ever executed: archives only become static files.
"""
from __future__ import annotations

import hashlib
import os
import posixpath
import shutil
import stat
import zipfile
from dataclasses import dataclass


class ArchiveError(ValueError):
    """The archive is unsafe or too large. The message is safe to show to the uploader."""


@dataclass(frozen=True)
class Limits:
    max_entries: int = 5000
    max_total_bytes: int = 200 * 1024 * 1024
    max_file_bytes: int = 50 * 1024 * 1024
    max_ratio: int = 200              # uncompressed / compressed, per entry
    max_depth: int = 24
    max_name: int = 400


def digest(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _clean_name(raw: str, limits: Limits) -> str | None:
    """Normalised relative path, None for directory entries. Raises on anything unsafe."""
    if "\x00" in raw or len(raw) > limits.max_name:
        raise ArchiveError("The archive contains a file name that is not allowed.")
    name = raw.replace("\\", "/")
    if name.endswith("/"):
        return None
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise ArchiveError("The archive contains an absolute path.")
    parts = name.split("/")
    if any(p == ".." for p in parts):
        raise ArchiveError("The archive contains a path that leaves its folder (..).")
    norm = posixpath.normpath(name)
    if norm in (".", "") or norm.startswith("../"):
        raise ArchiveError("The archive contains a path that leaves its folder (..).")
    if norm.count("/") > limits.max_depth:
        raise ArchiveError("The archive is nested too deeply.")
    return norm


def inspect(zip_path: str, limits: Limits = Limits()) -> list:
    """Validate every entry; return ``[(ZipInfo, clean_name)]`` for regular files."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise ArchiveError("This file is not a valid ZIP archive.") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > limits.max_entries:
            raise ArchiveError(f"The archive has more than {limits.max_entries} entries.")
        seen, out, total = set(), [], 0
        for info in infos:
            name = _clean_name(info.filename, limits)
            mode = (info.external_attr >> 16) & 0xFFFF
            if info.flag_bits & 0x1:
                raise ArchiveError("Encrypted archives are not supported.")
            kind = stat.S_IFMT(mode)          # 0 when the archiver stored permissions only
            if kind and stat.S_ISLNK(mode):
                raise ArchiveError("The archive contains a symbolic link, which is not allowed.")
            if kind and not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise ArchiveError("The archive contains a special file, which is not allowed.")
            if name is None or info.is_dir():
                continue
            key = name.lower()
            if key in seen:
                raise ArchiveError(f"The archive contains {name} twice.")
            seen.add(key)
            if info.file_size > limits.max_file_bytes:
                raise ArchiveError(f"{name} is larger than {limits.max_file_bytes // (1024 * 1024)} MB.")
            if info.compress_size and info.file_size / max(info.compress_size, 1) > limits.max_ratio \
                    and info.file_size > 1024 * 1024:
                raise ArchiveError("The archive is compressed suspiciously well (possible ZIP bomb).")
            total += info.file_size
            if total > limits.max_total_bytes:
                raise ArchiveError(f"The archive expands to more than {limits.max_total_bytes // (1024 * 1024)} MB.")
            out.append((info, name))
        if not out:
            raise ArchiveError("The archive is empty.")
        # Folder clashes: "a" as a file and "a/b" as another file.
        files = {n.lower() for _, n in out}
        for n in files:
            parent = n.rsplit("/", 1)[0] if "/" in n else ""
            while parent:
                if parent in files:
                    raise ArchiveError(f"The archive uses {parent} as both a file and a folder.")
                parent = parent.rsplit("/", 1)[0] if "/" in parent else ""
        return out


def common_prefix(names) -> str:
    """The single top-level folder every entry sits in ("site-main/"), or "". GitHub ZIPs have one."""
    tops = {n.split("/", 1)[0] for n in names}
    if len(tops) == 1 and all("/" in n for n in names):
        return tops.pop() + "/"
    return ""


def extract(zip_path: str, dest: str, limits: Limits = Limits(), strip_prefix: bool = True) -> list:
    """Extract into an *empty or new* ``dest``. Returns the relative paths written."""
    entries = inspect(zip_path, limits)
    prefix = common_prefix([n for _, n in entries]) if strip_prefix else ""
    os.makedirs(dest, exist_ok=True)
    if os.listdir(dest):
        raise ArchiveError("Internal error: extraction target is not empty.")
    root = os.path.realpath(dest)
    written, total = [], 0
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for info, name in entries:
                rel = name[len(prefix):] if prefix else name
                if not rel:
                    continue
                target = os.path.realpath(os.path.join(root, *rel.split("/")))
                if os.path.commonpath([root, target]) != root:
                    raise ArchiveError("The archive contains a path that leaves its folder.")
                os.makedirs(os.path.dirname(target), exist_ok=True)
                size = 0
                with zf.open(info) as src, open(target, "xb") as out:
                    while True:
                        chunk = src.read(1 << 16)
                        if not chunk:
                            break
                        size += len(chunk)
                        total += len(chunk)
                        if size > limits.max_file_bytes or total > limits.max_total_bytes:
                            raise ArchiveError("The archive expands to more than its declared size.")
                        out.write(chunk)
                os.chmod(target, 0o644)
                written.append(rel)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, RuntimeError, EOFError) as exc:
        shutil.rmtree(dest, ignore_errors=True)
        if isinstance(exc, FileExistsError):
            raise ArchiveError("The archive contains a file twice.") from None
        raise ArchiveError("The archive could not be read (it may be corrupt).") from None
    except ArchiveError:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return written
