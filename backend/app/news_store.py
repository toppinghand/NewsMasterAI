"""Article archive, revision-aware clustering, independent-source attribution and FTS."""

import json
import re
from datetime import datetime, timedelta, timezone

from . import db, reviewed_translation
from .news_catalog import CATALOG, LEGACY_GITHUB_ROUTES
from .news_disasters import incident
from .news_language import (
    RUMOR,
    classify,
    conflicting_details,
    feature,
    fingerprint,
    region,
    score_for,
    similarity,
    words,
)
from .news_parse import agency
from . import news_quality, news_edits, news_health
from . import news_facts, news_lexical

UTC = timezone.utc
DDL = [
    "CREATE TABLE IF NOT EXISTS news_index_meta(version INTEGER PRIMARY KEY)",
    """CREATE TABLE IF NOT EXISTS sources(
      id INTEGER PRIMARY KEY,name TEXT NOT NULL,url TEXT UNIQUE NOT NULL,channel TEXT NOT NULL,kind TEXT NOT NULL,
      interval_minutes INTEGER NOT NULL,adapter TEXT NOT NULL DEFAULT 'rss',fallback TEXT NOT NULL DEFAULT '',
      enabled INTEGER NOT NULL DEFAULT 1,last_success TEXT,last_attempt TEXT,last_error TEXT NOT NULL DEFAULT '',
      last_count INTEGER NOT NULL DEFAULT 0,failures INTEGER NOT NULL DEFAULT 0,next_fetch TEXT NOT NULL DEFAULT '',
      etag TEXT NOT NULL DEFAULT '',modified TEXT NOT NULL DEFAULT '',lease_until TEXT,lease_key TEXT)""",
    """CREATE TABLE IF NOT EXISTS events(
      id INTEGER PRIMARY KEY,title TEXT NOT NULL,summary TEXT NOT NULL,channel TEXT NOT NULL,region TEXT NOT NULL,
      topic TEXT NOT NULL,score INTEGER NOT NULL,confidence TEXT NOT NULL,score_reasons TEXT NOT NULL DEFAULT '{}',
      entities TEXT NOT NULL,features TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
      occurred_at TEXT,published_at TEXT,revision INTEGER NOT NULL DEFAULT 1,source_count INTEGER NOT NULL DEFAULT 1,
      independent_count INTEGER NOT NULL DEFAULT 1,source_name TEXT NOT NULL,origin_url TEXT NOT NULL,
      saved INTEGER NOT NULL DEFAULT 0,feedback TEXT NOT NULL DEFAULT '',read_at TEXT,tags TEXT NOT NULL DEFAULT '[]')""",
    """CREATE TABLE IF NOT EXISTS event_aliases(old_id INTEGER PRIMARY KEY,target_id INTEGER NOT NULL
       REFERENCES events(id) ON DELETE CASCADE)""",
    """CREATE TABLE IF NOT EXISTS articles(
      id INTEGER PRIMARY KEY,event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
      source_id INTEGER NOT NULL REFERENCES sources(id),title TEXT NOT NULL,url TEXT NOT NULL UNIQUE,summary TEXT NOT NULL,
      content TEXT NOT NULL DEFAULT '',agency TEXT NOT NULL,author TEXT NOT NULL DEFAULT '',title_fp TEXT NOT NULL,
      body_fp TEXT NOT NULL,published_at TEXT,updated_at TEXT,collected_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS article_feeds(article_id INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
       source_id INTEGER NOT NULL REFERENCES sources(id),first_seen TEXT NOT NULL,PRIMARY KEY(article_id,source_id))""",
    """CREATE TABLE IF NOT EXISTS event_timeline(
      id INTEGER PRIMARY KEY,event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
      article_id INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,revision INTEGER NOT NULL,
      at TEXT NOT NULL,title TEXT NOT NULL,summary TEXT NOT NULL,UNIQUE(event_id,revision))""",
    """CREATE TABLE IF NOT EXISTS event_keys(
      event_id INTEGER REFERENCES events(id) ON DELETE CASCADE,token TEXT NOT NULL,PRIMARY KEY(event_id,token))""",
    "CREATE INDEX IF NOT EXISTS event_keys_token ON event_keys(token,event_id)",
    "CREATE INDEX IF NOT EXISTS event_date ON events(updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS event_publication ON events(published_at)",
    "CREATE INDEX IF NOT EXISTS event_score ON events(score DESC,updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS event_channel ON events(channel,updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS event_engaged ON events(channel) WHERE saved OR feedback='like'",
    "CREATE INDEX IF NOT EXISTS article_event ON articles(event_id)",
    "CREATE INDEX IF NOT EXISTS article_collection_event ON articles(collected_at,event_id)",
    "CREATE INDEX IF NOT EXISTS article_hash ON articles(body_fp)",
    "CREATE INDEX IF NOT EXISTS article_title ON articles(title_fp)",
    "CREATE INDEX IF NOT EXISTS source_due ON sources(enabled,next_fetch)",
    "CREATE INDEX IF NOT EXISTS article_source_dates ON articles(source_id,published_at DESC)",
    """CREATE VIRTUAL TABLE IF NOT EXISTS article_fts USING fts5(
      title,summary,content,tokenize='trigram')""",
    """CREATE TRIGGER IF NOT EXISTS article_index AFTER INSERT ON articles BEGIN
      INSERT INTO article_fts(rowid,title,summary,content) VALUES(new.id,new.title,new.summary,new.content); END""",
    """CREATE TRIGGER IF NOT EXISTS article_reindex AFTER UPDATE OF title,summary,content ON articles BEGIN
      DELETE FROM article_fts WHERE rowid=old.id;
      INSERT INTO article_fts(rowid,title,summary,content) VALUES(new.id,new.title,new.summary,new.content); END""",
    """CREATE TRIGGER IF NOT EXISTS article_unindex AFTER DELETE ON articles BEGIN
      DELETE FROM article_fts WHERE rowid=old.id; END""",
]


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _migrate_github_sources(conn):
    for name, url, _, _, _, adapter, _ in CATALOG:
        if name not in LEGACY_GITHUB_ROUTES:
            continue
        repo = "/".join(url.removeprefix("https://github.com/").split("/")[:2])
        for path in LEGACY_GITHUB_ROUTES[name]:
            previous = f"https://api.github.com/repos/{repo}/{path}"
            legacy_adapter = "commits" if path.startswith("commits") else "release"
            changed = conn.exec_driver_sql(
                """UPDATE sources SET url=?,adapter=?,etag='',modified='',lease_key=NULL,lease_until=NULL,
                last_error=CASE WHEN last_error LIKE 'HTTP 429%' OR last_error LIKE 'HTTP 403%'
                  THEN last_error || '（旧 GitHub REST 入口；新订阅待退避结束后复核）' ELSE last_error END
                WHERE name=? AND url=? AND adapter=? AND NOT EXISTS(SELECT 1 FROM sources WHERE url=?)
                RETURNING id""", (url, adapter, name, previous, legacy_adapter, url),
            ).scalar()
            if changed and legacy_adapter == "release":
                # Markdown and rendered notes describe the same previously archived release.
                conn.exec_driver_sql("UPDATE articles SET github_notes_baseline='' WHERE source_id=?", (changed,))


def init():
    with db.write() as conn:
        for sql in (*DDL, *reviewed_translation.DDL):
            conn.exec_driver_sql(sql)
        for sql in news_health.DDL:
            conn.exec_driver_sql(sql)
        if "retry_after_until" not in {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(sources)")}:
            conn.exec_driver_sql("ALTER TABLE sources ADD COLUMN retry_after_until TEXT")
            # Earlier versions stored a server hold only in next_fetch; an edit must not shorten it.
            conn.exec_driver_sql("""UPDATE sources SET retry_after_until=next_fetch WHERE next_fetch!=''
               AND (last_error LIKE 'HTTP 429%' OR last_error LIKE 'HTTP 403%' OR last_error LIKE '%限流%'
               OR last_error='HTTP 503')""")
        conn.exec_driver_sql(news_quality.DDL)
        for sql in news_edits.DDL:
            conn.exec_driver_sql(sql)
        conn.exec_driver_sql("""INSERT OR IGNORE INTO article_feeds(article_id,source_id,first_seen)
           SELECT a.id,a.source_id,a.collected_at FROM articles a WHERE NOT EXISTS
           (SELECT 1 FROM article_feeds f WHERE f.article_id=a.id AND f.source_id=a.source_id)""")
        for tab in ("articles", "events"):
            existing = {r[1] for r in conn.exec_driver_sql("PRAGMA table_info(" + tab + ")")}
            if tab == "articles" and "github_notes_baseline" not in existing:
                conn.exec_driver_sql("ALTER TABLE articles ADD COLUMN github_notes_baseline TEXT")
            if tab == "articles" and "occurred_at" not in existing:
                conn.exec_driver_sql("ALTER TABLE articles ADD COLUMN occurred_at TEXT")
                conn.exec_driver_sql("""UPDATE articles SET occurred_at=(SELECT e.occurred_at FROM events e WHERE e.origin_url=articles.url)
                   WHERE url IN (SELECT origin_url FROM events WHERE occurred_at IS NOT NULL)""")
            if "published_precision" not in existing:
                conn.exec_driver_sql(
                    "ALTER TABLE " + tab + " ADD COLUMN published_precision TEXT NOT NULL DEFAULT 'instant'"
                )
        if not conn.exec_driver_sql("SELECT 1 FROM news_index_meta WHERE version=8").scalar():
            _migrate_github_sources(conn)
            conn.exec_driver_sql("INSERT INTO news_index_meta VALUES(8)")
        conn.exec_driver_sql(
            """INSERT OR IGNORE INTO sources(name,url,channel,kind,interval_minutes,adapter,fallback)
                              VALUES(?,?,?,?,?,?,?)""",
            CATALOG,
        )
        if not conn.exec_driver_sql("SELECT 1 FROM news_index_meta WHERE version=6").scalar():
            conn.exec_driver_sql(
                "UPDATE sources SET fallback=? WHERE name=? AND fallback=?",
                [
                    ("Hacker News · Algolia", "Hacker News", "IT之家"),
                    ("Hacker News · Algolia", "Reddit · 本地大模型", "Hacker News"),
                    ("CNA · 综合", "CNA · 亚洲", "中新网 · 国际"),
                ],
            )
            conn.exec_driver_sql("INSERT INTO news_index_meta(version) VALUES(6)")
        if not conn.exec_driver_sql("SELECT 1 FROM news_index_meta WHERE version=2").scalar():
            _refresh_existing(conn)
            conn.exec_driver_sql("INSERT OR IGNORE INTO news_index_meta(version) VALUES(1),(2),(3)")
        elif not conn.exec_driver_sql("SELECT 1 FROM news_index_meta WHERE version=3").scalar():
            # Older archives need only the precise disruption keys, with all user state and grouping preserved.
            for event_id, title in conn.exec_driver_sql("SELECT id,title FROM events"):
                disruption = incident(title)
                if disruption:
                    conn.exec_driver_sql(
                        "UPDATE events SET features=json_set(features,'$.disruption',json(?)) WHERE id=?",
                        (dump(disruption), event_id),
                    )
                    conn.exec_driver_sql(
                        "INSERT OR IGNORE INTO event_keys VALUES(?,?)", (event_id, "d:" + disruption["key"])
                    )
            conn.exec_driver_sql("INSERT INTO news_index_meta(version) VALUES(3)")
        if not conn.exec_driver_sql("SELECT 1 FROM news_index_meta WHERE version=4").scalar():
            for eid, title, summary in conn.exec_driver_sql("SELECT id,title,summary FROM events"):
                facts = news_facts.bilingual_facts(title, summary)
                if facts:
                    conn.exec_driver_sql(
                        "UPDATE events SET features=json_set(features,'$.bilingual_facts',json(?)) WHERE id=?",
                        (dump(facts), eid),
                    )
                    conn.exec_driver_sql(
                        "INSERT OR IGNORE INTO event_keys VALUES(?,?)",
                        [(eid, "f:" + s) for s in facts["subject"]],
                    )
            conn.exec_driver_sql("INSERT INTO news_index_meta VALUES(4)")
        if not conn.exec_driver_sql("SELECT 1 FROM news_index_meta WHERE version=7").scalar():
            conn.exec_driver_sql("DELETE FROM event_keys WHERE token GLOB 'x:*'")
            for eid, title, summary in conn.exec_driver_sql("SELECT id,title,summary FROM events"):
                lex = news_lexical.signature(title, summary)
                conn.exec_driver_sql(
                    "UPDATE events SET features=json_set(features,'$.lexical',json(?)) WHERE id=?",
                    (dump(lex), eid),
                )
                terms = lexical_keys(lex)
                if terms:
                    conn.exec_driver_sql(
                        "INSERT OR IGNORE INTO event_keys VALUES(?,?)", [(eid, k) for k in terms]
                    )
            conn.exec_driver_sql("INSERT OR IGNORE INTO news_index_meta VALUES(5),(7)")


def confidence(kind, origins, title):
    if kind in ("community", "aggregator") or RUMOR.search(title):
        return "未经证实"
    if kind == "research":
        return "研究预印本"
    if kind == "official":
        return "官方发布"
    return "多来源报道" if origins >= 2 else "媒体报道"


def lexical_keys(lex):
    return ["x:" + t for t in sorted(lex["head"], key=lambda t: (-len(t), t))[:18]]


def keys(f):
    high = ["e:" + x for x in f["entities"]] + ["p:" + x for x in f["products"]]
    if f.get("disruption"):
        high.append("d:" + f["disruption"]["key"])
    if f.get("bilingual_facts"):
        high.extend("f:" + s for s in f["bilingual_facts"]["subject"])
    if f.get("lexical"):
        high.extend(lexical_keys(f["lexical"]))
    return high + ["t:" + x for x in sorted(f["tokens"], key=lambda x: (-len(x), x))[:25]]


def _refresh_existing(conn):
    # Rebuild only derived fields when upgrading an earlier archive. Article IDs,
    # user feedback, notifications and event revisions remain stable.
    corrected = {
        row[0]
        for row in conn.exec_driver_sql(
            """SELECT DISTINCT event_id FROM articles WHERE agency<>'新华社' AND
               (ltrim(summary) LIKE '新华社快讯：%' OR ltrim(summary) LIKE '新华社快讯:%')"""
        )
    }
    if corrected:
        conn.exec_driver_sql("""UPDATE articles SET agency='新华社' WHERE agency<>'新华社' AND
                             (ltrim(summary) LIKE '新华社快讯：%' OR ltrim(summary) LIKE '新华社快讯:%')""")
        for event_id in corrected:
            kinds = db.rows(
                conn,
                """SELECT a.agency,s.kind FROM articles a JOIN sources s ON s.id=a.source_id
                                     WHERE a.event_id=?""",
                (event_id,),
            )
            origins = {r["agency"] for r in kinds if r["kind"] in ("official", "media", "wire")}
            genres = {r["kind"] for r in kinds}
            highest = next(
                k for k in ("official", "wire", "media", "research", "community", "aggregator") if k in genres
            )
            title = conn.exec_driver_sql("SELECT title FROM events WHERE id=?", (event_id,)).scalar()
            conn.exec_driver_sql(
                "UPDATE events SET independent_count=?,confidence=? WHERE id=?",
                (len(origins), confidence(highest, len(origins), title), event_id),
            )
    entries = db.rows(
        conn,
        """SELECT e.*,s.kind,s.channel AS source_channel FROM events e JOIN articles a ON a.url=e.origin_url
        JOIN sources s ON s.id=a.source_id ORDER BY e.id""",
    )
    for e in entries:
        f = feature(e["title"], e["summary"])
        channel, topic = classify(e["title"], e["summary"], e["source_channel"])
        stamp = e["updated_at"] if e["published_at"] else None
        score, reasons = score_for(
            f, channel, e["kind"], stamp, e["independent_count"], e["revision"], e["title"]
        )
        conn.exec_driver_sql(
            """UPDATE events SET features=?,entities=?,region=?,channel=?,topic=?,score=?,score_reasons=? WHERE id=?""",
            (
                dump(f),
                dump(sorted(set(f["entities"]) | set(json.loads(e["entities"])))),
                region(f),
                channel,
                topic,
                score,
                dump(reasons),
                e["id"],
            ),
        )
        terms = keys(f)
        if terms:
            conn.exec_driver_sql(
                "INSERT OR IGNORE INTO event_keys VALUES(?,?)", [(e["id"], term) for term in terms]
            )


def find_event(conn, a, f, stamp):
    # Commit IDs represent distinct changes even when a maintainer reuses a message.
    if re.search(r"/commit/[0-9a-f]{7,64}(?:/|$)", a["url"]):
        return None
    new_tag = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/releases/tag/(.+)", a["url"], re.I)

    def other_release(url):
        return (
            new_tag
            and url.startswith("https://github.com/" + new_tag[1] + "/releases/tag/")
            and url != a["url"]
        )

    if f.get("disruption"):
        # Publication instants (not collection or revision times) bound the match.
        # If multiple events fit, keep the new account separate.
        if not a["published_at"] or a.get("published_precision") == "day":
            return None
        info = f["disruption"]
        when = datetime.fromisoformat(a["published_at"])
        candidates = conn.exec_driver_sql(
            """SELECT e.id FROM event_keys k JOIN events e ON e.id=k.event_id JOIN articles p ON p.url=e.origin_url
               WHERE k.token=? AND json_extract(e.features,'$.disruption.key')=? AND p.published_precision='instant'
               AND julianday(p.published_at) BETWEEN julianday(?) AND julianday(?) AND (? IS NULL OR json_extract(e.features,'$.disruption.country') IS NULL
                    OR json_extract(e.features,'$.disruption.country')=?) LIMIT 2""",
            (
                "d:" + info["key"],
                info["key"],
                (when - timedelta(hours=24)).isoformat(timespec="seconds"),
                (when + timedelta(hours=24)).isoformat(timespec="seconds"),
                info["country"],
                info["country"],
            ),
        ).all()
        return candidates[0][0] if len(candidates) == 1 else None
    if len(a["summary"]) >= 68:
        matches = db.rows(
            conn,
            """SELECT event_id,title,url,coalesce(updated_at,published_at) AS dated
                     FROM articles WHERE body_fp=? ORDER BY id DESC LIMIT 12""",
            (fingerprint(a["summary"]),),
        )
        for match in matches:
            if incident(match["title"]) or other_release(match["url"]):
                continue
            if match["dated"] and abs(
                datetime.fromisoformat(stamp) - datetime.fromisoformat(match["dated"])
            ) > timedelta(days=4):
                continue
            if conflicting_details(f, feature(match["title"])):
                continue
            a_words, b_words = words(a["title"]), words(match["title"])
            if (
                len(a_words & b_words) >= 2
                and len(a_words & b_words) / max(1, len(a_words | b_words)) >= 0.23
            ):
                return match["event_id"]
    # A title collision alone cannot merge "Daily briefing" pages from separate days.
    if not (a["published_at"] or a["updated_at"]):
        return None
    when = datetime.fromisoformat(stamp)
    terms = keys(f)
    if not terms:
        return None
    interval = (
        (when - timedelta(days=4)).isoformat(timespec="seconds"),
        (when + timedelta(days=4)).isoformat(timespec="seconds"),
    )
    slots = ",".join("?" for _ in terms)
    candidates = db.rows(
        conn,
        f"""SELECT e.id,e.features,e.title,e.summary,e.updated_at,e.origin_url,e.published_at,count(*) AS shared FROM event_keys k
      JOIN events e ON e.id=k.event_id WHERE k.token IN ({slots}) AND e.updated_at BETWEEN ? AND ?
      GROUP BY e.id ORDER BY shared DESC,e.updated_at DESC LIMIT 32""",
        (*terms, *interval),
    )
    best = (0, None)
    fact_matches = []
    lexical_matches = []
    for c in candidates:
        previous = json.loads(c["features"])
        if previous.get("disruption") or other_release(c["origin_url"]):
            continue
        if c["title"].casefold() == a["title"].casefold():
            if (
                re.search(
                    r"daily briefing|weekly digest|daily roundup|每日简报|每日早报|每日晚报", a["title"], re.I
                )
                and stamp[:10] != c["updated_at"][:10]
            ):
                continue
            if not a["summary"] and not c["summary"] and not (f["entities"] or f["products"]):
                continue
            if len(f["tokens"]) < 4:
                continue
            if a["summary"] and c["summary"]:
                both = words(a["summary"][:300]) & words(c["summary"][:300])
                if len(both) < 2 and len(f["tokens"]) < 8:
                    continue
        if "interview with " in a["title"].casefold() and "interview with " in c["title"].casefold():
            if (
                a["title"].casefold().split("interview with ")[-1]
                != c["title"].casefold().split("interview with ")[-1]
            ):
                continue
        if (
            a["published_at"]
            and c["published_at"]
            and abs(datetime.fromisoformat(a["published_at"]) - datetime.fromisoformat(c["published_at"]))
            <= timedelta(hours=36)
            and not conflicting_details(f, previous)
        ):
            if news_facts.compatible(f.get("bilingual_facts"), previous.get("bilingual_facts")):
                fact_matches.append(c["id"])
            strength = news_lexical.agreement(f.get("lexical"), previous.get("lexical"))
            if strength:
                lexical_matches.append((strength, c["id"]))
        sim = similarity(f, previous)
        if sim > best[0]:
            best = (sim, c["id"])
    if best[1] or fact_matches:
        return best[1] or (fact_matches[0] if len(fact_matches) == 1 else None)
    lexical_matches.sort(reverse=True)
    if lexical_matches and (
        len(lexical_matches) == 1 or lexical_matches[0][0] - lexical_matches[1][0] >= 0.12
    ):
        return lexical_matches[0][1]
    return None


def substantive(a, prev, equivalent=False):
    if equivalent or not a["summary"]:
        return False
    nt = words(a["summary"][:900])
    ot = words(prev["summary"][:900])
    novel = nt - ot
    extra_numbers = set(re.findall(r"\d+(?:\.\d+)?", a["summary"])) - set(
        re.findall(r"\d+(?:\.\d+)?", prev["summary"])
    )
    return bool(
        (extra_numbers and len(novel) >= 2) or (len(novel) >= 8 and len(novel) / max(1, len(nt)) > 0.43)
    )


def ingest(conn, source, a, collected=None):
    collected = collected or db.now()
    old = db.one(conn, "SELECT * FROM articles WHERE url=?", (a["url"],))
    if old and a.get("occurred_at"):
        conn.exec_driver_sql(
            "UPDATE articles SET occurred_at=coalesce(occurred_at,?) WHERE id=?",
            (a["occurred_at"], old["id"]),
        )
        conn.exec_driver_sql(
            "UPDATE events SET occurred_at=coalesce(occurred_at,?) WHERE id=?",
            (a["occurred_at"], old["event_id"]),
        )
    if old and old["source_id"] != source["id"]:
        conn.exec_driver_sql(
            "INSERT OR IGNORE INTO article_feeds VALUES(?,?,?)", (old["id"], source["id"], collected)
        )
        return "unchanged", old["event_id"]
    if old and source["adapter"] == "github_commits_atom":
        # A commit URL is immutable. Keep the archived REST commit date on a replay.
        return "unchanged", old["event_id"]
    if old and old["github_notes_baseline"] is not None and source["adapter"] in {"github_stable_list", "github_latest"}:
        signature = fingerprint(a["title"] + "\n" + a["summary"])
        previous = old["github_notes_baseline"]
        if previous == "":
            conn.exec_driver_sql("UPDATE articles SET github_notes_baseline=? WHERE id=?", (signature, old["id"]))
        if previous in ("", signature):
            return "unchanged", old["event_id"]
        # An actual change since the first HTML observation can now produce a normal revision.
        conn.exec_driver_sql("UPDATE articles SET github_notes_baseline=NULL WHERE id=?", (old["id"],))
    # An undated or older replay must not roll back a revision explicitly dated by the publisher.
    if (
        old
        and old["updated_at"]
        and (
            (a["updated_at"] and a["updated_at"] < old["updated_at"])
            or (not a["updated_at"] and (a["published_at"] or "") <= old["updated_at"])
        )
    ):
        return "unchanged", old["event_id"]
    body_fp = fingerprint(a["summary"])
    title_fp = fingerprint(a["title"])
    if (
        old
        and old["published_at"] == a["published_at"]
        and old["updated_at"] == a["updated_at"]
        and old["body_fp"] == body_fp
        and old["title_fp"] == title_fp
        and (old["content"] or "") == a.get("content", "")
    ):
        return "unchanged", old["event_id"]
    f = feature(a["title"], a["summary"])
    channel, topic = classify(a["title"], a["summary"], source["channel"])
    # Bare index links are dated by first observation and get zero recency points.
    stamp = min(
        max(x for x in (a["updated_at"], a["published_at"], "") if x is not None) or collected, collected
    )
    event_id = old["event_id"] if old else find_event(conn, a, f, stamp)
    e = db.one(conn, "SELECT * FROM events WHERE id=?", (event_id,)) if event_id else None
    origin = agency(source, a)
    sources_before = (
        db.rows(
            conn,
            """SELECT a.agency,a.summary,a.body_fp,s.kind FROM articles a
      JOIN sources s ON s.id=a.source_id WHERE a.event_id=?""",
            (event_id,),
        )
        if e
        else []
    )
    if not e:
        initial_conf = confidence(source["kind"], 1, a["title"])
        initial_score, reasons = score_for(
            f, channel, source["kind"], a["updated_at"] or a["published_at"], 1, 1, a["title"]
        )
        event_id = conn.exec_driver_sql(
            """INSERT INTO events(id,title,summary,channel,region,topic,score,confidence,
          score_reasons,entities,features,created_at,updated_at,published_at,source_name,origin_url)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                news_edits.allocate(conn),
                a["title"],
                a["summary"],
                channel,
                region(f),
                topic,
                initial_score,
                initial_conf,
                dump(reasons),
                dump(f["entities"]),
                dump(f),
                collected,
                stamp,
                a["published_at"],
                source["name"],
                a["url"],
            ),
        ).lastrowid
    # An identical dispatch republished under another domain gets the original reporting lineage.
    duplicate_origin = next(
        (r["agency"] for r in sources_before if len(a["summary"]) >= 68 and r["body_fp"] == body_fp), None
    )
    origin = duplicate_origin or origin
    if old:
        article_id = old["id"]
        conn.exec_driver_sql(
            """UPDATE articles SET title=?,summary=?,content=?,title_fp=?,body_fp=?,
          published_at=COALESCE(?,published_at),updated_at=COALESCE(?,updated_at) WHERE id=?""",
            (
                a["title"],
                a["summary"],
                a.get("content", ""),
                title_fp,
                body_fp,
                a["published_at"],
                a["updated_at"],
                article_id,
            ),
        )
    else:
        article_id = conn.exec_driver_sql(
            """INSERT INTO articles(event_id,source_id,title,url,summary,content,agency,author,
          title_fp,body_fp,published_at,updated_at,collected_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                event_id,
                source["id"],
                a["title"],
                a["url"],
                a["summary"],
                a.get("content", ""),
                origin,
                a.get("author", ""),
                title_fp,
                body_fp,
                a["published_at"],
                a["updated_at"],
                collected,
            ),
        ).lastrowid
    conn.exec_driver_sql(
        "INSERT OR IGNORE INTO article_feeds VALUES(?,?,?)", (article_id, source["id"], collected)
    )
    rev = e["revision"] if e else 1
    material = not e
    if e:
        origins = {
            r["agency"] for r in sources_before if r["kind"] not in ("community", "research", "aggregator")
        }
        trusted = source["kind"] not in ("community", "research", "aggregator")
        if trusted:
            origins.add(origin)
        kinds = {r["kind"] for r in sources_before} | {source["kind"]}
        highest = next(
            k for k in ("official", "wire", "media", "research", "community", "aggregator") if k in kinds
        )
        was_confirmed = e["confidence"] == "官方发布"
        independent_update = trusted and len(origins) >= 2 and len(origins) > e["independent_count"]
        if old:
            material = substantive(a, old)
        else:
            same_script = bool(re.search(r"[\u3400-\u9fff]", e["title"])) == bool(
                re.search(r"[\u3400-\u9fff]", a["title"])
            )
            material = bool(
                (source["kind"] == "official" and not was_confirmed)
                or (
                    not duplicate_origin
                    and (independent_update or (trusted and same_script and substantive(a, e)))
                )
            )
        if material:
            rev += 1
        # Preserve the newest event revision and show a Chinese rendition when equally authoritative.
        primary = bool(
            (old and a["url"] == e["origin_url"])
            or (material and not old and stamp >= e["updated_at"] and source["name"] == e["source_name"])
            or (source["kind"] == "official" and not was_confirmed)
            or (
                re.search(r"[\u3400-\u9fff]", a["title"])
                and not re.search(r"[\u3400-\u9fff]", e["title"])
                and (not was_confirmed or source["kind"] == "official")
            )
        )
        evt_title = a["title"] if primary else e["title"]
        evt_channel = channel if primary else e["channel"]
        final_conf = confidence(highest, len(origins), evt_title)
        old_features = json.loads(e["features"])
        primary_feat = f if primary else old_features
        if primary_feat.get("disruption") and not primary_feat["disruption"]["country"]:
            primary_feat["disruption"]["country"] = (f.get("disruption") or {}).get("country") or (
                old_features.get("disruption") or {}
            ).get("country")
        score, reasons = score_for(
            primary_feat,
            evt_channel,
            highest,
            max(stamp, e["updated_at"])
            if e["published_at"] or a["published_at"] or a["updated_at"]
            else None,
            len(origins),
            rev,
            evt_title,
        )
        cnt = conn.exec_driver_sql(
            "SELECT count(DISTINCT source_id) FROM articles WHERE event_id=?", (event_id,)
        ).scalar()
        conn.exec_driver_sql(
            """UPDATE events SET revision=?,source_count=?,independent_count=?,confidence=?,score=?,score_reasons=?,
          updated_at=?,title=?,summary=?,source_name=?,origin_url=?,features=?,entities=?,published_at=?,
          channel=?,topic=?,region=? WHERE id=?""",
            (
                rev,
                cnt,
                len(origins),
                final_conf,
                score,
                dump(reasons),
                max(e["updated_at"], stamp) if material else e["updated_at"],
                evt_title,
                a["summary"] if primary else e["summary"],
                source["name"] if primary else e["source_name"],
                a["url"] if primary else e["origin_url"],
                dump(primary_feat),
                dump(sorted(set(f["entities"]) | set(json.loads(e["entities"])))),
                e["published_at"] or a["published_at"],
                evt_channel,
                topic if primary else e["topic"],
                region(primary_feat),
                event_id,
            ),
        )
    elif source["kind"] in ("community", "research", "aggregator"):
        conn.exec_driver_sql("UPDATE events SET independent_count=0 WHERE id=?", (event_id,))
    if a.get("occurred_at"):
        conn.exec_driver_sql(
            "UPDATE articles SET occurred_at=coalesce(occurred_at,?) WHERE id=?",
            (a["occurred_at"], article_id),
        )
        conn.exec_driver_sql(
            "UPDATE events SET occurred_at=coalesce(occurred_at,?) WHERE id=?", (a["occurred_at"], event_id)
        )
    if a.get("published_precision") == "day":
        conn.exec_driver_sql("UPDATE articles SET published_precision='day' WHERE id=?", (article_id,))
        conn.exec_driver_sql(
            "UPDATE events SET published_precision='day' WHERE id=? AND origin_url=?", (event_id, a["url"])
        )
    if old and e and not e["published_at"] and a["published_at"] and a["url"] == e["origin_url"]:
        conn.exec_driver_sql("UPDATE events SET updated_at=? WHERE id=?", (stamp, event_id))
        conn.exec_driver_sql(
            "UPDATE event_timeline SET at=? WHERE event_id=? AND revision=1 AND article_id=?",
            (stamp, event_id, article_id),
        )
    if material:
        conn.exec_driver_sql(
            "INSERT INTO event_timeline(event_id,article_id,revision,at,title,summary) VALUES(?,?,?,?,?,?)",
            (event_id, article_id, rev, stamp, a["title"], a["summary"]),
        )
    if keys(f):
        conn.exec_driver_sql(
            "INSERT OR IGNORE INTO event_keys(event_id,token) VALUES(?,?)", [(event_id, k) for k in keys(f)]
        )
    return "updated" if old else "added", event_id
