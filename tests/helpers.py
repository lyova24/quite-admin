import asyncio
import html
import re

BACKENDS = ("sqlalchemy", "sqlalchemy_async", "sql", "sql_async", "peewee", "tortoise")


def csrf(response) -> str:
    token = re.search(r'name="__csrf" value="([^"]+)"', response.text)
    assert token is not None, response.text
    return html.unescape(token.group(1))


async def login(client, prefix="/admin"):
    form = await client.get(prefix + "/login")
    assert form.status_code == 200, form.text
    result = await client.post(
        prefix + "/login",
        data={
            "__csrf": csrf(form),
            "username": "admin",
            "password": "correct horse battery staple",
        },
    )
    assert result.status_code == 303, result.text
    assert result.headers["location"] == prefix + "/"
    return result


def revision(response) -> str:
    token = re.search(r'name="__revision" value="([^"]+)"', response.text)
    return html.unescape(token.group(1)) if token else ""


def confirmation(response) -> str:
    token = re.search(r'name="__confirmation" value="([^"]+)"', response.text)
    assert token is not None, response.text
    return html.unescape(token.group(1))


async def confirm_import(client, page, *, path=None, **extra):
    fields = {"__csrf": csrf(page), "__confirmation": confirmation(page), **extra}
    return await client.post(path or page.request.url, data=fields)


async def apply_import(client, page):
    """Confirm a preview and fetch the report once the background worker finishes."""
    accepted = await confirm_import(client, page)
    assert accepted.status_code == 303
    location = accepted.headers["location"]
    base = page.request.url.path.removesuffix("/actions/import")
    assert location.startswith(base + "/jobs/")
    async with asyncio.timeout(30):
        while True:
            progress = await client.get(location, headers={"X-Quite-Admin-Job": "1"})
            assert progress.status_code == 200
            job = progress.json()
            if job["status"] == "completed":
                break
            assert job["status"] in {"preparing", "running"}
            await asyncio.sleep(0.01)

    assert job["succeeded"] + job["failed"] == job["total"]
    report = await client.get(location + "/results")
    assert report.status_code == 200 and "Import results" in report.text
    assert f"Succeeded: {job['succeeded']}" in report.text
    assert f"Failed: {job['failed']}" in report.text
    return report
