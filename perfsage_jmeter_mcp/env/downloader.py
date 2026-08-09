from __future__ import annotations

import hashlib
import sys
import tarfile
import zipfile
from collections.abc import Callable
from pathlib import Path

import httpx

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.env.detect import HostPlatform

Fetcher = Callable[[str, Path], None]


def _default_fetcher(url: str, destination: Path) -> None:
    part = destination.with_suffix(destination.suffix + ".part")
    try:
        with httpx.stream("GET", url, follow_redirects=True, timeout=120) as response:
            if response.status_code >= 400:
                raise errors.ProvisioningError(
                    attempted=f"download {url}",
                    failure="HTTP error response",
                    values={"status": response.status_code, "url": url},
                )
            with part.open("wb") as fh:
                for chunk in response.iter_bytes():
                    fh.write(chunk)
        part.rename(destination)
    except errors.ProvisioningError:
        if part.exists():
            part.unlink()
        raise
    except Exception as exc:
        if part.exists():
            part.unlink()
        raise errors.ProvisioningError(
            attempted=f"download {url}",
            failure="network error",
            values={"error": str(exc)},
        ) from exc


def download(url: str, destination: Path, fetcher: Fetcher | None = None) -> Path:
    """Download *url* to *destination*, skipping the fetch when the file already exists."""
    if destination.exists() and destination.stat().st_size > 0:
        return destination
    effective: Fetcher = fetcher if fetcher is not None else _default_fetcher
    effective(url, destination)
    return destination


def sha512(path: Path) -> str:
    """Return the lowercase hex SHA-512 digest of *path*."""
    digest = hashlib.sha512()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_checksum(path: Path, expected: str) -> None:
    """Verify *path* against *expected*, accepting ASF-style ``<hash>  <filename>`` strings.

    Raises ``ProvisioningError`` on mismatch.
    """
    expected_hash = expected.strip().split()[0].lower()
    actual = sha512(path)
    if actual != expected_hash:
        raise errors.ProvisioningError(
            attempted="verify checksum",
            failure="checksum mismatch",
            values={"expected": expected_hash, "actual": actual},
        )


def _top_level_dir(names: list[str]) -> str:
    """Return the single common top-level path component, or raise ``ProvisioningError``."""
    tops: set[str] = set()
    for name in names:
        parts = Path(name).parts
        if parts:
            tops.add(parts[0])
    if len(tops) != 1:
        raise errors.ProvisioningError(
            attempted="extract archive",
            failure="archive has no single top-level directory",
            values={"top_levels": str(tops)},
        )
    return next(iter(tops))


def _extractall_tar(tar: tarfile.TarFile, destination: Path) -> None:
    """Call extractall with the 'data' filter on Python 3.12+ to suppress DeprecationWarning."""
    if sys.version_info >= (3, 12):
        tar.extractall(destination, filter="data")  # type: ignore[call-arg]
    else:
        tar.extractall(destination)


def extract(archive: Path, destination: Path) -> Path:
    """Extract *archive* (.zip / .tar.gz / .tgz) into *destination*.

    Returns the single top-level directory that was extracted.
    Raises ``ProvisioningError`` when any entry would escape *destination*.
    """
    destination.mkdir(parents=True, exist_ok=True)
    dest_resolved = destination.resolve()

    if archive.name.endswith(".zip"):
        return _extract_zip(archive, destination, dest_resolved)
    return _extract_tar(archive, destination, dest_resolved)


def _extract_tar(archive: Path, destination: Path, dest_resolved: Path) -> Path:
    with tarfile.open(archive, "r:*") as tar:
        names: list[str] = []
        for member in tar.getmembers():
            target = (destination / member.name).resolve()
            if not target.is_relative_to(dest_resolved):
                raise errors.ProvisioningError(
                    attempted="extract archive",
                    failure="archive entry escapes the destination directory",
                    values={"entry": member.name},
                )
            if member.issym():
                # Symlink target is resolved relative to the symlink's own directory.
                link_resolved = (target.parent / member.linkname).resolve()
                if not link_resolved.is_relative_to(dest_resolved):
                    raise errors.ProvisioningError(
                        attempted="extract archive",
                        failure="archive symlink target escapes the destination directory",
                        values={"entry": member.name, "linkname": member.linkname},
                    )
            elif member.islnk():
                # Hardlink target is resolved relative to the extraction root.
                link_resolved = (destination / member.linkname).resolve()
                if not link_resolved.is_relative_to(dest_resolved):
                    raise errors.ProvisioningError(
                        attempted="extract archive",
                        failure="archive hardlink target escapes the destination directory",
                        values={"entry": member.name, "linkname": member.linkname},
                    )
            names.append(member.name)
        _extractall_tar(tar, destination)
    top = _top_level_dir(names)
    return destination / top


def _extract_zip(archive: Path, destination: Path, dest_resolved: Path) -> Path:
    with zipfile.ZipFile(archive) as zf:
        names: list[str] = []
        for entry in zf.infolist():
            target = (destination / entry.filename).resolve()
            if not target.is_relative_to(dest_resolved):
                raise errors.ProvisioningError(
                    attempted="extract archive",
                    failure="archive entry escapes the destination directory",
                    values={"entry": entry.filename},
                )
            names.append(entry.filename)
        zf.extractall(destination)
    top = _top_level_dir(names)
    return destination / top


def jmeter_archive_url(version: str) -> str:
    return f"https://archive.apache.org/dist/jmeter/binaries/apache-jmeter-{version}.tgz"


def jmeter_checksum_url(version: str) -> str:
    return f"https://archive.apache.org/dist/jmeter/binaries/apache-jmeter-{version}.tgz.sha512"


def temurin_url(platform: HostPlatform, feature_version: int) -> str:
    """Return the Adoptium Temurin binary download URL for *platform* and *feature_version*."""
    os_name = "mac" if platform.system == "darwin" else platform.system
    return (
        f"https://api.adoptium.net/v3/binary/latest/{feature_version}/ga"
        f"/{os_name}/{platform.arch}/jdk/hotspot/normal/eclipse"
    )


def java_home_of(extracted: Path) -> Path:
    """Return the actual JDK home inside *extracted*.

    macOS Temurin archives unpack to ``<root>/Contents/Home``; on other platforms
    the root itself is the JDK home.
    """
    contents_home = extracted / "Contents" / "Home"
    if contents_home.is_dir():
        return contents_home
    return extracted
