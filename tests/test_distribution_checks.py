import subprocess
import tarfile
from io import BytesIO
from zipfile import ZipFile

import pytest

from scripts.check_distributions import check_native_wheels, check_sdist_files


def sdist(*names):
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name in ("PKG-INFO", *names):
            archive.addfile(tarfile.TarInfo(f"quite_admin-1.2.3/{name}"))
    stream.seek(0)
    return tarfile.open(fileobj=stream)


@pytest.mark.parametrize("separate_git_dir", [False, True])
def test_sdist_permits_only_tracked_files_and_generated_metadata(tmp_path, separate_git_dir):
    root = tmp_path / "checkout"
    root.mkdir()
    options = ["--separate-git-dir", str(tmp_path / "metadata")] if separate_git_dir else []
    subprocess.run(["git", "init", "-q", *options], cwd=root, check=True)
    tracked = "docs/guide with spaces — пример.md"
    (root / "docs").mkdir()
    (root / tracked).touch()
    subprocess.run(["git", "add", "--", tracked], cwd=root, check=True)
    with sdist(tracked) as archive:
        check_sdist_files(root, archive, "1.2.3")
    for unexpected in ("local.txt", "docs/draft.md", "docs/PKG-INFO", "../PKG-INFO"):
        with sdist(tracked, unexpected) as archive, pytest.raises(SystemExit, match="Untracked"):
            check_sdist_files(root, archive, "1.2.3")


def test_sdist_check_allows_extracted_source_archives_without_git(tmp_path):
    with sdist("README.md") as archive:
        check_sdist_files(tmp_path, archive, "1.2.3")


def test_release_requires_all_platforms_with_matching_abi_and_binary(tmp_path):
    def write_wheel(platform, suffix=".abi3.so"):
        filename = tmp_path / f"quite_admin-1.2.3-cp311-abi3-{platform}.whl"
        with ZipFile(filename, "w") as archive:
            archive.writestr(
                "quite_admin-1.2.3.dist-info/METADATA",
                "Name: quite-admin\nVersion: 1.2.3\nMetadata-Version: 2.4\n",
            )
            tags = "".join(f"Tag: cp311-abi3-{tag}\n" for tag in platform.split("."))
            archive.writestr("quite_admin-1.2.3.dist-info/WHEEL", "Root-Is-Purelib: false\n" + tags)
            if suffix:
                archive.writestr("quite_admin/_speedups" + suffix, b"extension")

    write_wheel("manylinux_2_17_x86_64.manylinux2014_x86_64")
    write_wheel("manylinux_2_28_aarch64")
    with pytest.raises(SystemExit, match="Missing native wheels.*win_amd64"):
        check_native_wheels(tmp_path, "1.2.3", include_macos=False)
    for suffix in ("", ".abi3.so"):
        write_wheel("win_amd64", suffix)
        with pytest.raises(SystemExit, match="Invalid native wheel"):
            check_native_wheels(tmp_path, "1.2.3")
    write_wheel("win_amd64", ".pyd")
    check_native_wheels(tmp_path, "1.2.3", include_macos=False)
    with pytest.raises(SystemExit, match="Missing native wheels.*macosx_arm64.*macosx_x86_64"):
        check_native_wheels(tmp_path, "1.2.3")
    write_wheel("macosx_10_13_x86_64")
    with pytest.raises(SystemExit, match="Unexpected or duplicate wheel target"):
        check_native_wheels(tmp_path, "1.2.3", include_macos=False)
    with pytest.raises(SystemExit, match="Missing native wheels.*macosx_arm64"):
        check_native_wheels(tmp_path, "1.2.3")
    write_wheel("macosx_11_0_arm64", ".pyd")
    with pytest.raises(SystemExit, match="Invalid native wheel"):
        check_native_wheels(tmp_path, "1.2.3")
    write_wheel("macosx_11_0_arm64")
    check_native_wheels(tmp_path, "1.2.3")
    write_wheel("macosx_12_0_arm64")
    with pytest.raises(SystemExit, match="duplicate wheel target"):
        check_native_wheels(tmp_path, "1.2.3")
