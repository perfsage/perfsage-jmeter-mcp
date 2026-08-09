from __future__ import annotations

import hashlib
import tarfile
import zipfile
from pathlib import Path

import pytest

from perfsage_jmeter_mcp import errors
from perfsage_jmeter_mcp.env import detect, downloader


def test_download_writes_the_file_using_the_injected_fetcher(tmp_path: Path) -> None:
    target = tmp_path / "artifact.bin"

    def fetcher(url: str, destination: Path) -> None:
        destination.write_bytes(b"payload")

    result = downloader.download("https://example.test/artifact.bin", target, fetcher=fetcher)

    assert result == target
    assert target.read_bytes() == b"payload"


def test_download_skips_when_the_artifact_is_already_cached(tmp_path: Path) -> None:
    target = tmp_path / "artifact.bin"
    target.write_bytes(b"cached")
    calls: list[str] = []

    def fetcher(url: str, destination: Path) -> None:
        calls.append(url)

    downloader.download("https://example.test/artifact.bin", target, fetcher=fetcher)

    assert calls == []
    assert target.read_bytes() == b"cached"


def test_verify_checksum_accepts_the_asf_hash_and_filename_format(tmp_path: Path) -> None:
    artifact = tmp_path / "apache-jmeter-5.6.3.tgz"
    artifact.write_bytes(b"jmeter")
    digest = hashlib.sha512(b"jmeter").hexdigest()

    downloader.verify_checksum(artifact, f"{digest.upper()}  apache-jmeter-5.6.3.tgz")


def test_verify_checksum_raises_with_both_hashes_on_mismatch(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact.tgz"
    artifact.write_bytes(b"jmeter")

    with pytest.raises(errors.ProvisioningError) as excinfo:
        downloader.verify_checksum(artifact, "0" * 128)

    assert "expected" in str(excinfo.value)
    assert hashlib.sha512(b"jmeter").hexdigest() in str(excinfo.value)


def test_extract_tar_gz_returns_the_top_level_directory(tmp_path: Path) -> None:
    payload_dir = tmp_path / "apache-jmeter-5.6.3"
    (payload_dir / "bin").mkdir(parents=True)
    (payload_dir / "bin" / "jmeter").write_text("#!/bin/sh\n")
    archive = tmp_path / "jmeter.tgz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(payload_dir, arcname="apache-jmeter-5.6.3")
    destination = tmp_path / "out"

    extracted = downloader.extract(archive, destination)

    assert extracted == destination / "apache-jmeter-5.6.3"
    assert (extracted / "bin" / "jmeter").is_file()


def test_extract_zip_returns_the_top_level_directory(tmp_path: Path) -> None:
    archive = tmp_path / "jdk.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("jdk-21/bin/java", "#!/bin/sh\n")
    destination = tmp_path / "out"

    extracted = downloader.extract(archive, destination)

    assert extracted == destination / "jdk-21"


def test_extract_rejects_path_traversal_entries(tmp_path: Path) -> None:
    archive = tmp_path / "evil.tgz"
    victim = tmp_path / "payload"
    victim.write_text("x")
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(victim, arcname="../escaped")

    with pytest.raises(errors.ProvisioningError):
        downloader.extract(archive, tmp_path / "out")


def test_jmeter_urls_point_at_the_pinned_version() -> None:
    assert downloader.jmeter_archive_url("5.6.3").endswith("apache-jmeter-5.6.3.tgz")
    assert downloader.jmeter_checksum_url("5.6.3").endswith("apache-jmeter-5.6.3.tgz.sha512")


@pytest.mark.parametrize(
    ("system", "arch", "expected_os", "expected_arch"),
    [
        ("darwin", "aarch64", "mac", "aarch64"),
        ("darwin", "x64", "mac", "x64"),
        ("linux", "x64", "linux", "x64"),
        ("windows", "x64", "windows", "x64"),
    ],
)
def test_temurin_url_maps_platform_to_adoptium_naming(
    system: str, arch: str, expected_os: str, expected_arch: str
) -> None:
    url = downloader.temurin_url(detect.HostPlatform(system=system, arch=arch), 21)

    assert f"/21/ga/{expected_os}/{expected_arch}/jdk/hotspot/normal/eclipse" in url


def test_java_home_of_returns_contents_home_when_present(tmp_path: Path) -> None:
    contents_home = tmp_path / "Contents" / "Home"
    contents_home.mkdir(parents=True)

    result = downloader.java_home_of(tmp_path)

    assert result == contents_home


def test_java_home_of_returns_extracted_root_when_no_contents_home(tmp_path: Path) -> None:
    (tmp_path / "bin").mkdir()

    result = downloader.java_home_of(tmp_path)

    assert result == tmp_path
