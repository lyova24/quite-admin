"""Validate release files and smoke-test both compiler-free installation paths."""

import argparse
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

SMOKE = r"""
import asyncio
import html
import re
import sys
from importlib import metadata, resources
from pathlib import Path

import quite_admin
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine

from quite_admin import Admin, PasswordAuth, exports
from quite_admin.adapters.sql import SQLAdapter

assert quite_admin.__version__ == sys.argv[1] == metadata.version("quite-admin")
assert Path(quite_admin.__file__).is_relative_to(Path(sys.prefix))
assert exports._encode_xlsx_rows is exports._encode_xlsx_rows_python
assert exports._write_csv_rows is None
root = resources.files("quite_admin")
for name in ("py.typed", "templates/quite_admin/list.html", "templates/quite_admin/_icons.html",
             "static/admin.css", "static/logo.svg", "static/filters.js",
             "static/forms.js", "static/inline.js", "static/list-navigation.js",
             "templates/quite_admin/_list_fragment.html"):
    assert root.joinpath(name).is_file(), name
engine = create_engine("sqlite:///smoke.db")
schema = MetaData()
table = Table("items", schema, Column("id", Integer, primary_key=True), Column("name", String(80)))
schema.create_all(engine)
with engine.begin() as connection:
    connection.execute(table.insert(), {"name": "Packaged record"})

async def check():
    for host, mount in ((FastAPI(), "mount_fastapi"), (Litestar(), "mount_litestar")):
        admin = Admin(auth=PasswordAuth.single_user("smoke", "artifact-smoke-password"),
                      secret_key="artifact-fixture-only-" * 3, secure_cookies=False,
                      adapters=[SQLAdapter(engine)])
        getattr(admin, mount)(host)
        async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
            login = await client.get("/admin/login")
            token = html.unescape(re.search(r'name="__csrf" value="([^"]+)"', login.text)[1])
            response = await client.post("/admin/login", data={"__csrf":token, "username":"smoke",
                                                              "password":"artifact-smoke-password"})
            assert response.status_code == 303, response.text
            page = await client.get("/admin/models/items/", params={"f.name.icontains":"packaged"})
            assert page.status_code == 200 and "Packaged record" in page.text
            assert "unsafe-inline" not in page.headers["content-security-policy"]
            for asset in ("admin.css", "logo.svg", "filters.js", "forms.js", "list-navigation.js"):
                assert (await client.get("/admin/assets/" + asset)).status_code == 200
            result = await client.get(
                "/admin/models/items/", params={"export":"csv", "columns":"name"}
            )
            assert result.status_code == 200 and "Packaged record" in result.text
            result = await client.get(
                "/admin/models/items/", params={"export":"xlsx", "columns":"name"}
            )
            assert result.status_code == 200 and result.content.startswith(b"PK")

asyncio.run(check())
engine.dispose()
"""


def check_sdist_files(root: Path, archive: tarfile.TarFile, version: str) -> None:
    """In a checkout, only the generated top-level PKG-INFO may be outside the index."""
    if not (root / ".git").exists():
        return
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root)
    prefix = f"quite_admin-{version}/"
    allowed = {prefix + os.fsdecode(name) for name in tracked.split(b"\0") if name}
    allowed.add(prefix + "PKG-INFO")
    for member in archive:
        if member.isdir():
            continue
        if not member.isfile() or member.name not in allowed:
            raise SystemExit(f"Untracked or unsupported file in sdist: {member.name!r}")


def check_native_wheels(directory: Path, version: str, *, include_macos: bool = True) -> None:
    """Require the exact set built and tested by the selected CI matrix."""
    expected = {"manylinux_x86_64", "manylinux_aarch64", "win_amd64"}
    if include_macos:
        expected.update(("macosx_arm64", "macosx_x86_64"))
    prefix = f"quite_admin-{version}-cp311-abi3-"
    for path in directory.glob("*.whl"):
        if path.name == f"quite_admin-{version}-py3-none-any.whl":
            continue
        if not path.name.startswith(prefix):
            raise SystemExit(f"Unexpected wheel: {path.name}")
        # auditwheel can attach several compatible manylinux tags to the same file.
        platforms = path.stem.removeprefix(prefix).split(".")
        targets = {re.sub(r"^(manylinux|macosx)[0-9_]+_", r"\1_", tag) for tag in platforms}
        if len(targets) != 1 or not targets <= expected:
            raise SystemExit(f"Unexpected or duplicate wheel target: {path.name}")
        expected -= targets
        extension = "_speedups.pyd" if "win_amd64" in targets else "_speedups.abi3.so"
        with ZipFile(path) as archive:
            info = f"quite_admin-{version}.dist-info"
            metadata = BytesParser().parsebytes(archive.read(f"{info}/METADATA"))
            wheel = BytesParser().parsebytes(archive.read(f"{info}/WHEEL"))
            if (
                metadata["Name"] != "quite-admin"
                or metadata["Version"] != version
                or metadata["Metadata-Version"] != "2.4"
                or wheel["Root-Is-Purelib"] != "false"
                or set(wheel.get_all("Tag", [])) != {f"cp311-abi3-{tag}" for tag in platforms}
                or f"quite_admin/{extension}" not in archive.namelist()
            ):
                raise SystemExit(f"Invalid native wheel: {path.name}")
    if expected:
        raise SystemExit(f"Missing native wheels: {sorted(expected)}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--require-native", nargs="?", const="all", choices=("all", "linux-windows")
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    artifacts = [
        root / "dist" / f"quite_admin-{version}{suffix}"
        for suffix in ("-py3-none-any.whl", ".tar.gz")
    ]
    if any(not path.is_file() for path in artifacts):
        raise SystemExit("Build the current wheel and sdist before running the installation check.")
    if args.require_native:
        check_native_wheels(root / "dist", version, include_macos=args.require_native == "all")
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv must be installed to create clean artifact environments.")
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    wheel, sdist = artifacts
    with tarfile.open(sdist) as archive:
        check_sdist_files(root, archive, version)
        sdist_metadata = archive.extractfile(f"quite_admin-{version}/PKG-INFO").read()
    with ZipFile(wheel) as archive:
        wheel_metadata = archive.read(f"quite_admin-{version}.dist-info/METADATA")
    for artifact, raw_metadata in ((wheel, wheel_metadata), (sdist, sdist_metadata)):
        metadata = BytesParser().parsebytes(raw_metadata)
        if metadata["Metadata-Version"] != "2.4":
            raise SystemExit(f"{artifact.name} must use compatible core metadata 2.4.")
        with TemporaryDirectory(prefix="quite-admin-artifact-") as temporary:
            workspace = Path(temporary)
            virtualenv = workspace / "venv"
            subprocess.run(
                [uv, "venv", "--python", sys.executable, str(virtualenv)],
                check=True,
                env=environment,
            )
            python = virtualenv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            subprocess.run(
                [
                    uv,
                    "pip",
                    "install",
                    "--python",
                    str(python),
                    f"{artifact}[fastapi,litestar,sqlalchemy]",
                    "httpx>=0.27,<1",
                ],
                cwd=workspace,
                check=True,
                env=environment,
            )
            subprocess.run(
                [str(python), "-I", "-c", SMOKE, version],
                cwd=workspace,
                check=True,
                env=environment,
            )
            print(f"Installed and verified {artifact.name}", flush=True)


if __name__ == "__main__":
    main()
