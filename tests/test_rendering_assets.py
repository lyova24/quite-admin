"""Asset reuse must preserve CSP hashes and refresh them when built-in files change."""

import base64
import hashlib
import os
import shutil
from collections import Counter
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from litestar import Litestar

from quite_admin import Admin
from quite_admin._admin import rendering
from quite_admin._admin.assets import BUILTIN_SCRIPTS, script_names

from .helpers import login


def test_script_dependencies_keep_order_and_reject_unknown_assets():
    assert script_names(("forms.js", "history.js", "datetime.js", "forms.js")) == (
        "datetime.js",
        "forms.js",
        "history.js",
    )
    with pytest.raises(ValueError, match="Unknown built-in script"):
        script_names(("../custom.js",))


async def test_repeated_pages_reuse_hashes_and_refresh_after_an_equal_size_asset_edit(
    auth, monkeypatch, tmp_path
):
    assets = tmp_path / "assets"
    assets.mkdir()
    for name in BUILTIN_SCRIPTS:
        shutil.copyfile(rendering.STATIC_DIR / name, assets / name)
    monkeypatch.setattr(rendering, "STATIC_DIR", assets)
    monkeypatch.setattr("quite_admin.admin.STATIC_DIR", assets)
    web_admin = Admin(auth=auth, secret_key="s" * 32, secure_cookies=False)
    (assets / "custom.js").write_bytes(b"// custom file")
    reads = Counter()
    read_bytes = Path.read_bytes

    def counted_read(path):
        if path.parent == assets:
            reads[path.name] += 1
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", counted_read)
    host = FastAPI()
    web_admin.mount_fastapi(host)
    async with AsyncClient(transport=ASGITransport(app=host), base_url="http://test") as client:
        await login(client)
        first = await client.get("/admin/")
        second = await client.get("/admin/")
        other = await client.get("/admin/assets/custom.js")
        assert other.status_code == 200 and other.headers["cache-control"] == "no-store"
        url = "/admin/assets/navigation.js"
        initial_asset = await client.get(url)
        assert initial_asset.headers["etag"].strip('"') in first.headers["content-security-policy"]
        assert first.status_code == second.status_code == 200
        assert first.headers["content-security-policy"] == second.headers["content-security-policy"]
        assert reads == {"table-navigation.js": 1, "navigation.js": 1, "dashboard.js": 1}

        script = assets / "navigation.js"
        original = script.stat()
        body = read_bytes(script)
        # Equal length and the same mtime must still invalidate the content hash.
        edited = b" " + body[1:]
        assert edited != body
        script.write_bytes(edited)
        os.utime(script, ns=(original.st_atime_ns, original.st_mtime_ns))
        changed = await client.get("/admin/")
        expected = "sha256-" + base64.b64encode(hashlib.sha256(edited).digest()).decode()
        updated = await client.get(
            url,
            headers={
                "If-None-Match": initial_asset.headers["etag"],
                "If-Modified-Since": initial_asset.headers["last-modified"],
            },
        )
        assert updated.status_code == 200 and updated.content == edited
        assert updated.headers["etag"] == f'"{expected}"'
        assert expected in changed.headers["content-security-policy"]
        assert f'integrity="{expected}"' in changed.text
        assert reads == {"table-navigation.js": 1, "navigation.js": 2, "dashboard.js": 1}
        assert (
            changed.headers["content-security-policy"] != first.headers["content-security-policy"]
        )


@pytest.mark.parametrize("framework", ["fastapi", "litestar"])
async def test_only_builtin_assets_allow_private_revalidation(web_admin, framework):
    host = FastAPI() if framework == "fastapi" else Litestar()
    getattr(web_admin, "mount_" + framework)(host, "/control")
    prefix = "/proxy/control"
    async with AsyncClient(
        transport=ASGITransport(app=host, root_path="/proxy"), base_url="http://test"
    ) as client:
        await login(client, prefix)
        for name in ("navigation.js", "logo.svg", "admin.css"):
            url = f"{prefix}/assets/{name}"
            asset = await client.get(url)
            assert asset.status_code == 200
            etag = asset.headers["etag"]
            cached = await client.get(url, headers={"If-None-Match": etag})
            assert cached.status_code == 304 and not cached.content
            for response in (asset, cached):
                assert response.headers["etag"] == etag
                assert response.headers["cache-control"] == "private, no-cache"
                assert "set-cookie" not in response.headers
                assert response.headers["x-content-type-options"] == "nosniff"
                assert "script-src 'none'" in response.headers["content-security-policy"]

            # Standard file validators and byte ranges still work under a proxy mount.
            for headers in (
                {"If-Modified-Since": asset.headers["last-modified"]},
                {"If-None-Match": f'"old", W/{etag}'},
                {"If-None-Match": "*"},
            ):
                head = await client.head(url, headers=headers)
                assert head.status_code == 304 and not head.content
                assert "set-cookie" not in head.headers
            partial = await client.get(url, headers={"Range": "bytes=0-9", "If-Range": etag})
            assert partial.status_code == 206 and partial.content == asset.content[:10]
            assert partial.headers["cache-control"] == "private, no-cache"
            assert "set-cookie" not in partial.headers

        for path, status in (
            ("/", 200),
            ("/models/items/", 200),
            ("/theme.css", 200),
            ("/assets/missing.js", 404),
        ):
            response = await client.get(prefix + path)
            assert response.status_code == status
            assert response.headers["cache-control"] == "no-store"
        invalid_range = await client.get(
            prefix + "/assets/admin.css", headers={"Range": "bytes=99999999-"}
        )
        assert invalid_range.status_code == 416
        assert invalid_range.headers["cache-control"] == "no-store"
