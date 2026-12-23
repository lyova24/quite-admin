import subprocess
import tarfile
from io import BytesIO

import pytest

from scripts.check_distributions import check_sdist_files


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
