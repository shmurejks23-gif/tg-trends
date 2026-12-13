"""Выборки для страниц интерфейса и экспорта в CSV и Excel.

Почти все функции принимают src — фильтр источника: "all", "channels", "groups" или id источника.
"""
import io
import json
from datetime import timedelta

import pandas as pd

from . import analysis, config, db, fmt, llm, trends
from .topics import OTHER

ER_SQL = ("(COALESCE(m.reactions, 0) + COALESCE(m.forwards, 0) + COALESCE(m.replies, 0)) * 100.0 "
          "/ NULLIF(m.views, 0)")
STATUS_ORDER = "CASE status WHEN 'rise' THEN 0 WHEN 'fall' THEN 1 ELSE 2 END"
STATUS_RU = {"rise": "Ожидается рост", "stable": "Стабильно", "fall": "Спад"}
TOPIC_SOURCE = {"llm": "разметка моделью", "model": "классификатор", "dictionary": "словарь",
                "rule": "пустой текст"}
SOURCE_GROUPS = [("all", "Все источники"), ("channels", "Все каналы"), ("groups", "Все группы и комментарии")]
MESSAGES_LIMIT = 50000
TOPIC_SHEET_LIMIT = 20000


def since(days):
    return db.to_str(db.utcnow() - timedelta(days=days))


def parse_source(con, value):
    if value in ("channels", "groups"):
        return value
    if value and str(value).isdigit():
        if con.execute("SELECT 1 FROM channels WHERE id = ?", (int(value),)).fetchone():
            return int(value)
    return "all"


def source_options(con):
    rows = con.execute(
        "SELECT c.*, p.title AS parent_title FROM channels c LEFT JOIN channels p ON p.id = c.parent_id "
        "ORDER BY c.kind, c.title COLLATE NOCASE, c.username"
    ).fetchall()
    return SOURCE_GROUPS + [(str(r["id"]), fmt.source_name(r)) for r in rows]


def source_label(con, src):
    return dict((k, v) for k, v in source_options(con)).get(str(src), "Все источники")


def where(src, alias="m"):
    """SQL-условие для фильтра источника и его параметры."""
    if src == "channels":
        return f" AND {alias}.channel_id IN (SELECT id FROM channels WHERE kind = 'channel')", []
    if src == "groups":
        return f" AND {alias}.channel_id IN (SELECT id FROM channels WHERE kind = 'group')", []
    if isinstance(src, int):
        return f" AND {alias}.channel_id = ?", [src]
    return "", []


def channel_ids(con, src):
    if src == "all":
        return None
    if isinstance(src, int):
        return [src]
    kind = "channel" if src == "channels" else "group"
    return [r[0] for r in con.execute("SELECT id FROM channels WHERE kind = ?", (kind,))]


def totals(con, days, src="all"):
    w, p = where(src)
    posts = con.execute(f"SELECT COUNT(*) FROM messages m WHERE m.date >= ? {w}", [since(days)] + p).fetchone()[0]
    other = con.execute(
        f"SELECT COUNT(*) FROM messages m JOIN message_topics mt ON mt.message_id = m.id "
        f"WHERE m.date >= ? AND mt.topic = ? {w}", [since(days), OTHER] + p,
    ).fetchone()[0]
    if src == "all":
        channels = con.execute("SELECT COUNT(*) FROM channels WHERE active = 1").fetchone()[0]
    else:
        channels = len(channel_ids(con, src))
    return {"posts": posts, "other": other, "channels": channels}


def classifier(con):
    value = db.get_meta(con, "classifier")
    return json.loads(value) if value else None


def topic_stats(con, days, src="all"):
    w, p = where(src)
    total = totals(con, days, src)["posts"] or 1
    rows = con.execute(
        f"""
        SELECT mt.topic, COUNT(*) AS posts, COUNT(DISTINCT m.channel_id) AS channels,
               AVG(m.views) AS views, AVG(m.reactions) AS reactions, AVG(m.forwards) AS forwards,
               AVG(m.replies) AS replies, AVG({ER_SQL}) AS er
        FROM message_topics mt JOIN messages m ON m.id = mt.message_id
        WHERE m.date >= ? {w}
        GROUP BY mt.topic ORDER BY posts DESC
        """,
        [since(days)] + p,
    ).fetchall()
    return [dict(r) | {"share": r["posts"] / total * 100} for r in rows]


def keyword_stats(con, days, src="all", n=None, limit=100, topic=None):
    w, params = where(src)
    params = [since(days)] + params
    if n:
        w += " AND k.n = ?"
        params.append(n)
    if topic:
        w += " AND EXISTS (SELECT 1 FROM message_topics mt WHERE mt.message_id = m.id AND mt.topic = ?)"
        params.append(topic)
    rows = con.execute(
        f"""
        SELECT k.phrase, k.n, SUM(mk.cnt) AS mentions, COUNT(*) AS posts,
               COUNT(DISTINCT m.channel_id) AS channels, AVG({ER_SQL}) AS er
        FROM message_keywords mk
        JOIN keywords k ON k.id = mk.keyword_id
        JOIN messages m ON m.id = mk.message_id
        WHERE m.date >= ? {w}
        GROUP BY k.id ORDER BY mentions DESC, posts DESC LIMIT ?
        """,
        params + [limit + 500],
    ).fetchall()
    hidden_sets = analysis.hidden(con)
    result = [dict(r) for r in rows if not analysis.is_hidden(r["phrase"], hidden_sets)][:limit]
    top = max((r["mentions"] for r in result), default=1)
    for r in result:
        r["bar"] = r["mentions"] / top * 100
    return result


def timeline(con, days, src="all", topic=None, author=None):
    """Число сообщений по интервалам: час для коротких периодов, 6 часов или сутки для длинных."""
    hours = 1 if days <= 3 else 6 if days <= 30 else 24
    freq = f"{hours}h"
    end = pd.Timestamp(db.utcnow()).floor(freq)
    index = pd.date_range(end - pd.Timedelta(days=days), end, freq=freq)
    w, p = where(src)
    params = [db.to_str(index[0].to_pydatetime())] + p
    if topic:
        w += " AND EXISTS (SELECT 1 FROM message_topics mt WHERE mt.message_id = m.id AND mt.topic = ?)"
        params.append(topic)
    if author:
        w += " AND m.author = ?"
        params.append(author)
    rows = con.execute(f"SELECT m.date FROM messages m WHERE m.date >= ? {w}", params).fetchall()
    dates = pd.to_datetime(pd.Series([r[0] for r in rows], dtype="object"), utc=True)
    counts = dates.dt.floor(freq).value_counts().reindex(index, fill_value=0)
    return {
        "labels": [t.strftime(db.TIME_FMT) for t in index],
        "values": [int(v) for v in counts.values],
        "hours": hours,
    }


def latest_trends(con, kind=None, name=None):
    computed_at = db.get_meta(con, "trends_at")
    if not computed_at:
        return []
    sql = "SELECT * FROM trends WHERE computed_at = ?"
    params = [computed_at]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    if name:
        sql += " AND name = ?"
        params.append(name)
    rows = con.execute(sql + f" ORDER BY {STATUS_ORDER}, probability DESC", params).fetchall()
    hidden_sets = analysis.hidden(con)
    return [dict(r) | {"series": json.loads(r["series"])} for r in rows
            if r["kind"] != "keyword" or not analysis.is_hidden(r["name"], hidden_sets)]


def hidden_list(con):
    return [dict(r) for r in con.execute("SELECT phrase, added_at FROM hidden_words ORDER BY phrase")]


def trends_for(con, src="all", kind=None, name=None):
    """Для всех источников — сохранённый прогноз последнего обновления, для выбранных — расчёт на лету."""
    if src == "all":
        return latest_trends(con, kind, name)
    results = trends.live(con, channel_ids(con, src))
    hidden_sets = analysis.hidden(con)
    return [r for r in results if (not kind or r["kind"] == kind) and (not name or r["name"] == name)
            and (r["kind"] != "keyword" or not analysis.is_hidden(r["name"], hidden_sets))]


def clusters(con, src="all"):
    w, p = where(src)
    sizes = {r[0]: r[1] for r in con.execute(
        f"SELECT m.cluster_id, COUNT(*) FROM messages m WHERE m.cluster_id IS NOT NULL {w} GROUP BY m.cluster_id", p)}
    rows = con.execute("SELECT * FROM clusters").fetchall()
    hidden_sets = analysis.hidden(con)

    def visible(terms):
        return llm.distinct_terms([t for t in terms if not analysis.is_hidden(t, hidden_sets)], 6)

    result = [dict(r) | {"size": sizes.get(r["id"], 0), "terms": visible(json.loads(r["terms"])),
                         "samples": json.loads(r["samples"])} for r in rows]
    return sorted([r for r in result if r["size"]], key=lambda r: -r["size"])


MESSAGE_FIELDS = f"""
    m.id, m.msg_id, m.date, m.text, m.views, m.reactions, m.forwards, m.replies, {ER_SQL} AS er,
    (SELECT GROUP_CONCAT(r.reaction || '=' || r.cnt, '|') FROM message_reactions r
     WHERE r.message_id = m.id) AS reaction_list,
    m.author, m.author_username, m.author_name, mt.topic, mt.source AS topic_source,
    c.id AS channel_id, c.username, c.private, c.peer, c.tg_id, c.kind, c.title
"""


def messages(con, days, src="all", topic=None, author=None, order="new", limit=50, offset=0):
    """Сообщения с темой, автором и источником. Возвращает (строки, общее число)."""
    w, params = where(src)
    params = [since(days)] + params
    if topic:
        w += " AND mt.topic = ?"
        params.append(topic)
    if author:
        w += " AND m.author = ?"
        params.append(author)
    base = f"""
        FROM messages m
        JOIN channels c ON c.id = m.channel_id
        LEFT JOIN message_topics mt ON mt.message_id = m.id
        WHERE m.date >= ? {w}
    """
    total = con.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
    sort = ("COALESCE(m.views, 0) DESC, COALESCE(m.reactions, 0) DESC, m.date DESC"
            if order == "views" else "m.date DESC")
    rows = con.execute(f"SELECT {MESSAGE_FIELDS} {base} ORDER BY {sort} LIMIT ? OFFSET ?",
                       params + [limit, offset]).fetchall()
    alts = custom_alts(con)
    return [dict(r) | {"reactions_text": fmt.reactions_text(r["reaction_list"], alts)} for r in rows], total


def custom_alts(con):
    return {r[0]: r[1] for r in con.execute("SELECT document_id, alt FROM custom_emoji WHERE alt IS NOT NULL")}


def reaction_stats(con, days, src="all", topic=None, author=None):
    """Реакции по типам, отдельно на посты каналов, сообщения в группах и комментарии."""
    w, params = where(src)
    params = [since(days)] + params
    if topic:
        w += " AND EXISTS (SELECT 1 FROM message_topics mt WHERE mt.message_id = m.id AND mt.topic = ?)"
        params.append(topic)
    if author:
        w += " AND m.author = ?"
        params.append(author)
    rows = con.execute(
        f"""
        SELECT r.reaction, SUM(r.cnt) AS total,
               SUM(CASE WHEN c.kind = 'channel' THEN r.cnt ELSE 0 END) AS posts,
               SUM(CASE WHEN c.kind = 'group' AND c.parent_id IS NULL THEN r.cnt ELSE 0 END) AS groups,
               SUM(CASE WHEN c.parent_id IS NOT NULL THEN r.cnt ELSE 0 END) AS comments
        FROM message_reactions r
        JOIN messages m ON m.id = r.message_id
        JOIN channels c ON c.id = m.channel_id
        WHERE m.date >= ? {w}
        GROUP BY r.reaction
        """,
        params,
    ).fetchall()
    alts = custom_alts(con)
    merged = {}
    for r in rows:
        name = fmt.reaction_name(r["reaction"], alts)
        item = merged.setdefault(name, {"name": name, "total": 0, "posts": 0, "groups": 0, "comments": 0,
                                        "custom": r["reaction"].startswith("custom") or r["reaction"] == "paid"})
        for key in ("total", "posts", "groups", "comments"):
            item[key] += r[key]
    result = sorted(merged.values(), key=lambda x: -x["total"])
    all_total = sum(x["total"] for x in result) or 1
    top = result[0]["total"] if result else 1
    for x in result:
        x["share"] = x["total"] / all_total * 100
        x["bar"] = x["total"] / top * 100
    return result


def reaction_topics(con, days, src="all", per_topic=5):
    """Самые частые реакции внутри каждой темы."""
    result = []
    for t in sorted(topic_stats(con, days, src), key=lambda t: t["topic"] == OTHER):
        stats = reaction_stats(con, days, src, topic=t["topic"])
        total = sum(x["total"] for x in stats) or 1
        for x in stats[:per_topic]:
            result.append({"topic": t["topic"], "name": x["name"], "total": x["total"],
                           "share": x["total"] / total * 100})
    return result


def topic_channels(con, days, topic, src="all"):
    w, p = where(src)
    rows = con.execute(
        f"""
        SELECT c.id, c.title, c.username, c.private, c.kind, p.title AS parent_title, COUNT(*) AS posts
        FROM messages m
        JOIN message_topics mt ON mt.message_id = m.id
        JOIN channels c ON c.id = m.channel_id
        LEFT JOIN channels p ON p.id = c.parent_id
        WHERE mt.topic = ? AND m.date >= ? {w}
        GROUP BY c.id ORDER BY posts DESC
        """,
        [topic, since(days)] + p,
    ).fetchall()
    return [dict(r) for r in rows]


def by_hour(con, days, src="all"):
    w, p = where(src)
    df = pd.read_sql_query(f"SELECT m.date, {ER_SQL} AS er FROM messages m WHERE m.date >= ? {w}",
                           con, params=[since(days)] + p)
    hours = list(range(24))
    if df.empty:
        return {"labels": hours, "posts": [0] * 24, "er": [0] * 24}
    df["hour"] = pd.to_datetime(df["date"], utc=True).dt.tz_convert(config.TZ).dt.hour
    grouped = df.groupby("hour")
    posts = grouped.size().reindex(hours, fill_value=0)
    er = grouped["er"].mean().reindex(hours).fillna(0)
    return {"labels": hours, "posts": [int(v) for v in posts], "er": [round(float(v), 2) for v in er]}


def _names(con, keys):
    """Последние известные username и имя для каждого автора."""
    marks = ",".join("?" * len(keys))
    names = {}
    for r in con.execute(
        f"SELECT author, author_username, author_name FROM messages WHERE author IN ({marks}) ORDER BY date",
        keys,
    ):
        old_username, old_name = names.get(r["author"], (None, None))
        names[r["author"]] = (r["author_username"] or old_username, r["author_name"] or old_name)
    return names


def profiles(con, days, src="all", limit=40, author=None):
    """Участники групп и комментаторы: сколько и где пишут, доли тем в их сообщениях."""
    w, p = where(src)
    params = [since(days)] + p
    if author:
        w += " AND m.author = ?"
        params.append(author)
    authors = con.execute(
        f"""
        SELECT m.author, COUNT(*) AS messages, COUNT(DISTINCT m.channel_id) AS groups,
               MIN(m.date) AS first_date, MAX(m.date) AS last_date
        FROM messages m WHERE m.author IS NOT NULL AND m.date >= ? {w}
        GROUP BY m.author ORDER BY messages DESC LIMIT ?
        """,
        params + [limit],
    ).fetchall()
    if not authors:
        return []
    keys = [a["author"] for a in authors]
    marks = ",".join("?" * len(keys))
    names = _names(con, keys)
    interests, places = {}, {}
    for r in con.execute(
        f"""
        SELECT m.author, mt.topic, COUNT(*) AS n
        FROM messages m JOIN message_topics mt ON mt.message_id = m.id
        WHERE m.date >= ? AND m.author IN ({marks}) {where(src)[0]}
        GROUP BY m.author, mt.topic ORDER BY n DESC
        """,
        [since(days)] + keys + p,
    ):
        interests.setdefault(r["author"], []).append((r["topic"], r["n"]))
    for r in con.execute(
        f"""
        SELECT m.author, c.id, c.title, c.username, c.private, c.kind, pc.title AS parent_title, COUNT(*) AS n
        FROM messages m
        JOIN channels c ON c.id = m.channel_id
        LEFT JOIN channels pc ON pc.id = c.parent_id
        WHERE m.date >= ? AND m.author IN ({marks}) {where(src)[0]}
        GROUP BY m.author, c.id ORDER BY n DESC
        """,
        [since(days)] + keys + p,
    ):
        places.setdefault(r["author"], []).append(dict(r))
    result = []
    for a in authors:
        username, name = names.get(a["author"], (None, None))
        result.append(dict(a) | {
            "username": username, "name": name, "label": fmt.author_label(username, name),
            "interests": [(t, n / a["messages"] * 100) for t, n in interests.get(a["author"], [])],
            "places": places.get(a["author"], []),
        })
    return result


def channels(con):
    rows = con.execute(
        """
        SELECT c.*, p.title AS parent_title, COUNT(m.id) AS posts, MIN(m.date) AS first_post,
               MAX(m.date) AS last_post
        FROM channels c
        LEFT JOIN channels p ON p.id = c.parent_id
        LEFT JOIN messages m ON m.channel_id = c.id
        GROUP BY c.id ORDER BY COALESCE(c.parent_id, c.id), c.parent_id IS NOT NULL, c.id
        """
    ).fetchall()
    return [dict(r) for r in rows]


EXPORTS = {
    "params": "Параметры отчёта",
    "topics": "Темы",
    "classifier": "Классификатор тем",
    "keywords": "Ключевые слова",
    "trends": "Тренды",
    "clusters": "Кластеры",
    "reactions": "Реакции",
    "reaction_topics": "Реакции по темам",
    "audience": "Участники",
    "messages": "Сообщения",
    "channels": "Каналы",
}


def _message_rows(rows, with_topic=True):
    result = []
    for r in rows:
        row = {
            "Дата": f"{fmt.local(r['date']):%Y-%m-%d %H:%M}",
            "Источник": fmt.source_name(r),
            "Автор": fmt.author_label(r["author_username"], r["author_name"]) if r["author"] else "",
        }
        if with_topic:
            row["Тема"] = r["topic"] or ""
        row.update({
            "Как определена тема": TOPIC_SOURCE.get(r["topic_source"], ""),
            "Просмотры": r["views"], "Реакции": r["reactions"], "Реакции по типам": r["reactions_text"],
            "Репосты": r["forwards"], "Комментарии": r["replies"], "Текст": r["text"][:2000],
            "Ссылка": fmt.post_url(r) or "",
        })
        result.append(row)
    return pd.DataFrame(result)


def frame(con, name, days, src="all", topic=None, author=None):
    if name == "params":
        return pd.DataFrame([
            ("Период", fmt.period_text(days)),
            ("Источник", source_label(con, src)),
            ("Сформирован", fmt.short_date(db.utcnow())),
        ], columns=["Параметр", "Значение"])
    if name == "topics":
        return pd.DataFrame([{
            "Тема": r["topic"], "Сообщений": r["posts"], "Доля, %": round(r["share"], 1),
            "Источников": r["channels"], "Ср. просмотры": _round(r["views"]),
            "Ср. реакции": _round(r["reactions"], 1), "Ср. репосты": _round(r["forwards"], 1),
            "Вовлечённость на 100 просмотров": _round(r["er"], 2),
        } for r in topic_stats(con, days, src)])
    if name == "classifier":
        meta = classifier(con) or {}
        mode = (f"разметка языковой моделью {meta.get('model')}" if meta.get("mode") == "llm"
                else "слова-подсказки из topics.json")
        accuracy = meta.get("accuracy")
        f1 = meta.get("f1")
        return pd.DataFrame([
            ("Обучающая выборка", mode),
            ("Сообщений в обучающей выборке", meta.get("train")),
            ("Размечено моделью всего", meta.get("llm_labels")),
            ("Точность на отложенной выборке, %", _round(accuracy * 100, 1) if accuracy is not None else "не считается"),
            ("Macro F1, %", _round(f1 * 100, 1) if f1 is not None else "не считается"),
            ("Размер отложенной выборки", meta.get("test")),
            ("Обучен", fmt.short_date(meta["at"]) if meta.get("at") else None),
        ], columns=["Показатель", "Значение"])
    if name == "keywords":
        return pd.DataFrame([{
            "Слово или фраза": r["phrase"], "Слов": r["n"], "Упоминаний": r["mentions"],
            "Сообщений": r["posts"], "Источников": r["channels"],
            "Вовлечённость на 100 просмотров": _round(r["er"], 2),
        } for r in keyword_stats(con, days, src, limit=500)])
    if name == "trends":
        return pd.DataFrame([{
            "Тип": "Тема" if r["kind"] == "topic" else "Слово или фраза", "Название": r["name"],
            "Прогноз": STATUS_RU[r["status"]], "Вероятность роста, %": r["probability"],
            "Упоминаний в последнем окне": r["mentions"], "Среднее в предыдущих окнах": round(r["base_mentions"], 1),
            "Прирост упоминаний, %": _round(r["mention_growth"]),
            "Крупных каналов сейчас": r["influencers"], "Крупных каналов раньше": round(r["base_influencers"], 1),
            "Вовлечённость сейчас": _round(r["er"], 2), "Вовлечённость раньше": _round(r["base_er"], 2),
            "Обоснование": r["justification"], "Источник текста": r["source"],
        } for r in trends_for(con, src)])
    if name == "clusters":
        return pd.DataFrame([{
            "Название": r["label"], "Сообщений": r["size"], "Ключевые слова": ", ".join(r["terms"]),
            "Название дано": r["label_source"], "Пример": r["samples"][0] if r["samples"] else "",
        } for r in clusters(con, src)])
    if name == "reactions":
        return pd.DataFrame([{
            "Реакция": r["name"], "Всего": r["total"], "Доля, %": round(r["share"], 1),
            "На посты каналов": r["posts"], "На сообщения в группах": r["groups"],
            "На комментарии": r["comments"],
        } for r in reaction_stats(con, days, src)])
    if name == "reaction_topics":
        return pd.DataFrame([{
            "Тема": r["topic"], "Реакция": r["name"], "Количество": r["total"],
            "Доля среди реакций темы, %": round(r["share"], 1),
        } for r in reaction_topics(con, days, src)])
    if name == "audience":
        return pd.DataFrame([{
            "Участник": r["label"], "Username": f"@{r['username']}" if r["username"] else "скрыт",
            "Отображаемое имя": r["name"] or "", "Сообщений": r["messages"],
            "Где пишет": ", ".join(f"{fmt.source_name(pl)} ({pl['n']})" for pl in r["places"]),
            "Интересы": ", ".join(f"{t} {round(p)}%" for t, p in r["interests"][:3]),
            "Первое сообщение": fmt.short_date(r["first_date"]), "Последнее сообщение": fmt.short_date(r["last_date"]),
        } for r in profiles(con, days, src, limit=5000)])
    if name == "messages":
        rows, _ = messages(con, days, src, topic=topic, author=author, limit=MESSAGES_LIMIT)
        return _message_rows(rows, with_topic=topic is None)
    if name == "channels":
        return pd.DataFrame([{
            "Источник": fmt.source_handle(r), "Название": r["title"],
            "Доступ": "закрытый" if r["private"] else "публичный",
            "Тип": fmt.source_kind(r),
            "Подписчиков": r["subscribers"], "Сообщений собрано": r["posts"],
            "Первое сообщение": fmt.short_date(r["first_post"]) if r["first_post"] else "",
            "Последнее сообщение": fmt.short_date(r["last_post"]) if r["last_post"] else "",
            "Собирается": "да" if r["active"] else "нет", "Ошибка": r["error"] or "",
        } for r in channels(con)])
    raise KeyError(name)


def _round(value, digits=0):
    if value is None or pd.isna(value):
        return None
    return round(float(value), digits) if digits else round(float(value))


def to_csv(df):
    return df.to_csv(index=False, sep=";").encode("utf-8-sig")


def _sheet_name(title, used):
    name = "".join(ch for ch in title if ch not in '[]:*?/\\')[:31] or "Лист"
    base, i = name, 2
    while name in used:
        suffix = f" {i}"
        name = base[:31 - len(suffix)] + suffix
        i += 1
    used.add(name)
    return name


def to_xlsx(con, days, src="all"):
    """Отчёт Excel: сводные листы, лист на каждую тему с её сообщениями и список источников."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Font

    def clean(value):
        return ILLEGAL_CHARACTERS_RE.sub("", value) if isinstance(value, str) else value

    sheets = [(title, frame(con, key, days, src)) for key, title in EXPORTS.items() if key != "channels"]
    for t in sorted(topic_stats(con, days, src), key=lambda t: t["topic"] == OTHER):
        rows, _ = messages(con, days, src, topic=t["topic"], limit=TOPIC_SHEET_LIMIT)
        sheets.append((t["topic"], _message_rows(rows, with_topic=False)))
    sheets.append((EXPORTS["channels"], frame(con, "channels", days, src)))

    buffer = io.BytesIO()
    used = set()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        for title, df in sheets:
            name = _sheet_name(title, used)
            df = df.map(clean) if not df.empty else df
            df.to_excel(writer, sheet_name=name, index=False)
            sheet = writer.sheets[name]
            sheet.freeze_panes = "A2"
            if not df.empty:
                sheet.auto_filter.ref = sheet.dimensions
            for cell in sheet[1]:
                cell.font = Font(bold=True)
            for i, column in enumerate(df.columns, 1):
                width = max([len(str(column))] + [len(str(v)) for v in df[column].head(200)]) + 2
                letter = sheet.cell(1, i).column_letter
                sheet.column_dimensions[letter].width = min(width, 70)
                if width > 70:
                    for cell in sheet[letter][1:]:
                        cell.alignment = Alignment(wrap_text=True, vertical="top")
    return buffer.getvalue()
