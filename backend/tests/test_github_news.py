"""GitHub announcements, immutable commit replays and upgrades use isolated archives."""

import json

import pytest

from backend.app import db, news_catalog, news_parse, news_quality, news_store


def releases_page(cards, search="prerelease:false"):
    context = json.dumps({"payload": {"releasesIndexRoute": {"filterPhrase": search}}})
    return (
        '<script type="application/json" data-target="react-app.embeddedData">'
        + context
        + '</script><section aria-label="Releases results">'
        + cards
        + "</section>"
    ).encode()


def card(tag, notes="Release notes", marker="", date_label="released this"):
    return f"""<section data-release-anchor="release-{tag}"><h2>
        <a href="/acme/product/releases/tag/{tag}">Version {tag}</a></h2><span>{marker}</span>
        <p>{date_label} <relative-time datetime="2026-04-07T09:13:00Z">Apr 7</relative-time></p>
        <div data-test-selector="body-content"><p>{notes}</p></div></section>"""


def test_public_release_selection_uses_publisher_status_and_precise_dateline():
    url = "https://github.com/acme/product/releases?q=prerelease%3Afalse"
    records = news_parse.parse(
        releases_page(
            card("numbers-optional", "Fix 123")
            + card("v9", marker="Pre-release")
            + card("older", date_label="commit authored")
        ),
        "github_stable_list",
        url,
        "GitHub · 产品",
    )
    assert len(records) == 2
    assert records[0]["title"] == "产品 · Version numbers-optional"
    assert records[0]["url"] == "https://github.com/acme/product/releases/tag/numbers-optional"
    assert records[0]["summary"] == "Fix 123"
    assert records[0]["published_at"] == "2026-04-07T09:13:00+00:00"
    assert records[0]["updated_at"] is None and records[1]["published_at"] is None
    for wrong_filter in ("", "prerelease:true"):
        with pytest.raises(ValueError, match="稳定版过滤"):
            news_parse.parse(releases_page(card("v8"), wrong_filter), "github_stable_list", url, "acme")


def test_latest_is_the_github_redirected_tag_and_retains_announcement_date():
    url = "https://github.com/acme/tool/releases/tag/custom-tag"
    page = b"""<meta property="og:title" content="Release Special edition &middot; acme/tool">
      <relative-time datetime="1999-01-01T00:00:00Z">older commit</relative-time>
      somebody released this <relative-time datetime="2026-04-07T09:13:00Z"></relative-time>
      <div data-test-selector="body-content"><p>Release notes</p></div>"""
    # The publisher emits the author's link separately from the release label.
    page = page.replace(b"somebody released", b"<a>somebody</a> released")
    (item,) = news_parse.parse(page, "github_latest", url, "GitHub · Tool")
    assert item["url"] == url and item["title"] == "Tool · Special edition"
    assert news_quality.announced(item, "github_latest", "official") == "2026-04-07T09:13:00+00:00"
    assert item["summary"] == "Release notes"
    with pytest.raises(ValueError):
        news_parse.parse(page, "github_latest", "https://github.com/acme/tool/releases/latest", "Tool")


def test_commit_atom_records_update_without_inventing_publication():
    sha = "a" * 40
    url = "https://github.com/acme/model/commits.atom"
    atom = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Change model docs</title>
      <link href="https://github.com/acme/model/commit/{sha}"/>
      <updated>2026-03-04T05:06:07Z</updated><content>Explain usage</content></entry></feed>""".encode()
    (item,) = news_parse.parse(atom, "github_commits_atom", url, "GitHub · Model")
    assert item["title"] == "Model · Change model docs" and item["summary"] == "Explain usage"
    assert item["updated_at"] == "2026-03-04T05:06:07+00:00" and item["published_at"] is None
    assert news_quality.announced(item, "github_commits_atom", "official") is None


def test_upgrade_preserves_existing_ids_limits_archives_and_custom_endpoint(tmp_path):
    prior = db.DATA_DIR
    db.configure(tmp_path)
    try:
        news_store.init()
        with db.write() as c:
            original = db.one(c, "SELECT * FROM sources WHERE id=20")
            assert original["name"] == "GitHub · Claude Code"
            c.exec_driver_sql(
                """UPDATE sources SET url=?,adapter='release',enabled=0,interval_minutes=99,
                failures=4,last_error='HTTP 429',next_fetch='2099-01-01',retry_after_until='2099-01-01',
                etag='old-transport',modified='old-date' WHERE id=20""",
                ("https://api.github.com/repos/anthropics/claude-code/releases?per_page=12",),
            )
            old = db.one(c, "SELECT * FROM sources WHERE id=20")
            payload = dict(
                title="Claude Code · build",
                url="https://github.com/anthropics/claude-code/releases/tag/example",
                published_at="2026-04-07T09:13:00+00:00",
                updated_at=None,
                summary="### Old Markdown",
                content="",
                author="",
            )
            _, eid = news_store.ingest(c, old, payload)
            c.exec_driver_sql("UPDATE events SET saved=1 WHERE id=?", (eid,))
            # The user already registered the new endpoint under a different name.
            original_custom_url = c.exec_driver_sql("SELECT url FROM sources WHERE id=23").scalar()
            c.exec_driver_sql("""UPDATE sources SET url='https://api.github.com/repos/QwenLM/Qwen3/commits?per_page=12',
                adapter='commits' WHERE id=23""")
            c.exec_driver_sql(
                """INSERT INTO sources(name,url,channel,kind,interval_minutes)
                VALUES('已有自订',?,'开源项目','official',120)""",
                (original_custom_url,),
            )
            c.exec_driver_sql("DELETE FROM news_index_meta WHERE version=8")
        news_store.init()
        news_store.init()
        with db.write() as c:
            source = db.one(c, "SELECT * FROM sources WHERE id=20")
            assert (source["url"], source["adapter"]) == (original["url"], "github_stable_list")
            for key in (
                "enabled",
                "interval_minutes",
                "failures",
                "next_fetch",
                "retry_after_until",
            ):
                assert source[key] == old[key]
            assert source["last_error"].startswith(old["last_error"])
            assert source["last_error"].count("旧 GitHub REST 入口") == 1
            assert source["etag"] == source["modified"] == ""
            assert c.exec_driver_sql("SELECT adapter FROM sources WHERE id=23").scalar() == "commits"
            assert (
                c.exec_driver_sql("SELECT name FROM sources WHERE url=?", (original_custom_url,)).scalar()
                == "已有自订"
            )
            new_format = {**payload, "summary": "Old Markdown rendered"}
            for _ in range(2):
                assert news_store.ingest(c, source, new_format) == ("unchanged", eid)
            assert (
                c.exec_driver_sql("SELECT summary FROM articles WHERE event_id=?", (eid,)).scalar()
                == payload["summary"]
            )
            assert c.exec_driver_sql("SELECT saved,revision FROM events WHERE id=?", (eid,)).one() == (1, 1)
            assert news_store.ingest(
                c, source, {**new_format, "summary": "Publisher changed these release notes"}
            ) == ("updated", eid)
            assert c.exec_driver_sql("SELECT count(*) FROM sources").scalar() == len(news_catalog.CATALOG) + 1
    finally:
        db.engine.dispose()
        db.engine = None
        db.DATA_DIR = prior
