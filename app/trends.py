"""Прогноз трендов по темам и ключевым словам.

Время делится на окна по TREND_WINDOW_HOURS часов. Последнее окно сравнивается со средним
за TREND_BASELINE_WINDOWS предыдущих окон по трём сигналам: число упоминаний, активность
крупных каналов и вовлечённость (реакции, репосты и комментарии на 100 просмотров).
"""
import json
import math
from datetime import timedelta

import numpy as np
import pandas as pd

from . import config, db, fmt, llm
from .topics import OTHER

STATUS_TEXT = {"rise": "ожидается рост", "stable": "стабильно", "fall": "спад"}
LLM_LIMIT = 15


def load_frame(con, since, channel_ids=None):
    extra, params = "", [db.to_str(since)]
    if channel_ids is not None:
        extra = f" AND m.channel_id IN ({','.join('?' * len(channel_ids))})" if channel_ids else " AND 0"
        params += list(channel_ids)
    df = pd.read_sql_query(
        f"""
        SELECT m.id, m.channel_id, m.date, m.views, m.forwards, m.replies, m.reactions,
               COALESCE(c.title, '@' || c.username) AS title
        FROM messages m JOIN channels c ON c.id = m.channel_id
        WHERE m.date >= ? {extra}
        """,
        con, params=params,
    )
    df["date"] = pd.to_datetime(df["date"], utc=True)
    interactions = df[["reactions", "forwards", "replies"]].fillna(0).sum(axis=1)
    df["er"] = interactions / df["views"].where(df["views"] > 0) * 100
    return df


def influencer_ids(con):
    """Крупные каналы: от INFLUENCER_MIN_SUBSCRIBERS подписчиков, а если порог не задан — верхние 20%."""
    rows = con.execute(
        "SELECT id, subscribers FROM channels WHERE subscribers IS NOT NULL AND kind = 'channel'"
    ).fetchall()
    if not rows:
        return set()
    if config.INFLUENCER_MIN_SUBSCRIBERS > 0:
        threshold = config.INFLUENCER_MIN_SUBSCRIBERS
    else:
        threshold = float(np.percentile([r["subscribers"] for r in rows], 80))
    return {r["id"] for r in rows if r["subscribers"] >= threshold}


def _entities(con, df, baseline, since):
    recent_sql = "message_id IN (SELECT id FROM messages WHERE date >= ?)"
    topics = pd.read_sql_query(f"SELECT message_id, topic FROM message_topics WHERE topic != ? AND {recent_sql}",
                               con, params=(OTHER, db.to_str(since)))
    topics = topics[topics["message_id"].isin(df["id"])]
    for topic, ids in topics.groupby("topic")["message_id"]:
        yield "topic", topic, set(ids)

    keywords = pd.read_sql_query(
        "SELECT mk.message_id, k.phrase FROM message_keywords mk JOIN keywords k ON k.id = mk.keyword_id "
        f"WHERE mk.{recent_sql}",
        con, params=(db.to_str(since),),
    )
    keywords = keywords[keywords["message_id"].isin(df["id"])]
    recent = set(df.loc[df["w"] <= baseline, "id"])
    current = set(df.loc[df["w"] == 0, "id"])
    by_recent = keywords[keywords["message_id"].isin(recent)]["phrase"].value_counts()
    by_current = keywords[keywords["message_id"].isin(current)]["phrase"].value_counts()
    chosen = list(dict.fromkeys(list(by_recent.index[:config.TREND_KEYWORDS])
                                + list(by_current.index[:config.TREND_KEYWORDS])))
    groups = keywords[keywords["phrase"].isin(chosen)].groupby("phrase")["message_id"]
    for phrase, ids in groups:
        yield "keyword", phrase, set(ids)


def evaluate(sub, n_windows, baseline):
    counts = sub.groupby("w").size().reindex(range(n_windows), fill_value=0)
    cur = int(counts.iloc[0])
    base = float(counts.iloc[1:baseline + 1].mean())
    growth = (cur - base) / base * 100 if base > 0 else None

    now_part = sub[sub["w"] == 0]
    base_part = sub[(sub["w"] >= 1) & (sub["w"] <= baseline)]
    er_cur, er_base = now_part["er"].mean(), base_part["er"].mean()
    er_known = not (math.isnan(er_cur) or math.isnan(er_base))
    er_growth = (er_cur - er_base) / er_base * 100 if er_known and er_base > 0 else None

    infl_cur = int(now_part.loc[now_part["infl"], "channel_id"].nunique())
    infl_base = float(base_part[base_part["infl"]].groupby("w")["channel_id"].nunique()
                      .reindex(range(1, baseline + 1), fill_value=0).mean())

    ratio = (cur + 1) / (base + 1)
    er_ratio = (er_cur + 0.5) / (er_base + 0.5) if er_known else 1.0
    z = (-1.8 + 2.0 * math.log(ratio) + 1.0 * math.log(er_ratio)
         + 0.5 * (infl_cur - infl_base) + 0.35 * math.log(1 + cur))
    probability = round(100 / (1 + math.exp(-z)))

    if (cur >= config.TREND_MIN_MENTIONS and (growth is None or growth >= config.TREND_GROWTH_PCT)
            and probability >= config.TREND_PROBABILITY):
        status = "rise"
    elif base >= config.TREND_MIN_MENTIONS and growth is not None and growth <= -config.TREND_DROP_PCT:
        status = "fall"
    else:
        status = "stable"

    return {
        "status": status, "probability": probability, "mentions": cur, "base_mentions": base,
        "mention_growth": growth, "er": None if math.isnan(er_cur) else er_cur,
        "base_er": None if math.isnan(er_base) else er_base, "er_growth": er_growth,
        "influencers": infl_cur, "base_influencers": infl_base,
        "influencer_titles": list(now_part.loc[now_part["infl"], "title"].unique()[:3]),
        "series": counts.iloc[::-1].tolist(),
    }


def facts(r):
    h = config.TREND_WINDOW_HOURS
    b = config.TREND_BASELINE_WINDOWS * h
    cur, base = r["mentions"], r["base_mentions"]
    if r["kind"] == "topic":
        subject, it, met = "тема", "её", "встречалась"
    elif " " in r["name"]:
        subject, it, met = f"фраза «{r['name']}»", "её", "встречалась"
    else:
        subject, it, met = f"слово «{r['name']}»", "его", "встречалось"
    result = []
    if cur and base > 0:
        result.append(f"за последние {h} ч {subject} {met} в {cur} {fmt.plural(cur, 'посте', 'постах', 'постах')} "
                      f"против {fmt.num(base, 1)} в среднем за предыдущие окна такой же длины "
                      f"({fmt.signed_pct(r['mention_growth'])})")
    elif cur:
        result.append(f"за последние {h} ч {subject} {met} в {cur} {fmt.plural(cur, 'посте', 'постах', 'постах')}, "
                      f"а за предыдущие {b} ч почти не {met}")
    else:
        result.append(f"за последние {h} ч упоминаний нет, раньше в среднем {fmt.num(base, 1)} за {h} ч")
    if r["influencers"]:
        n = r["influencers"]
        verb = "подхватил" if n == 1 else "подхватили"
        before = (f"раньше в среднем {fmt.num(r['base_influencers'], 1)} за окно" if r["base_influencers"] >= 0.05
                  else "раньше крупные каналы об этом не писали")
        result.append(f"{it} {verb} {n} {fmt.plural(n, 'крупный канал', 'крупных канала', 'крупных каналов')}: "
                      f"{', '.join(r['influencer_titles'])} ({before})")
    if r["er_growth"] is not None:
        verb = "выросла" if r["er_growth"] > 0 else "снизилась"
        result.append(f"вовлечённость {verb} до {fmt.num(r['er'], 1)} реакций, репостов и комментариев "
                      f"на 100 просмотров против {fmt.num(r['base_er'], 1)} ({fmt.signed_pct(r['er_growth'])})")
    return result


def _duplicate(ids, kept):
    """Фраза дублирует уже выбранную, если встречается почти в тех же постах (это одна и та же новость)."""
    for other_ids in kept:
        union = len(ids | other_ids)
        if union and len(ids & other_ids) / union >= 0.8:
            return True
    return False


def compute(con, now, channel_ids=None):
    """Тренды по темам и частым фразам. channel_ids ограничивает расчёт выбранными источниками."""
    window = timedelta(hours=config.TREND_WINDOW_HOURS)
    baseline = config.TREND_BASELINE_WINDOWS
    n_windows = max(baseline + 1, int(7 * 24 / config.TREND_WINDOW_HOURS))
    since = now - window * n_windows
    df = load_frame(con, since, channel_ids)
    results = []
    if not df.empty:
        df["w"] = ((pd.Timestamp(now) - df["date"]) / window).astype(int)
        df = df[(df["w"] >= 0) & (df["w"] < n_windows)]
        df["infl"] = df["channel_id"].isin(influencer_ids(con))
        recent = set(df.loc[df["w"] <= baseline, "id"])
        candidates = []
        for kind, name, ids in _entities(con, df, baseline, since):
            sub = df[df["id"].isin(ids)]
            if not sub.empty:
                candidates.append((kind, name, ids & recent, sub))
        candidates.sort(key=lambda c: (c[0] != "topic", -len(c[2]), -len(c[1].split())))
        kept = []
        for kind, name, recent_ids, sub in candidates:
            if kind == "keyword":
                if _duplicate(recent_ids, kept):
                    continue
                kept.append(recent_ids)
            results.append({"kind": kind, "name": name, **evaluate(sub, n_windows, baseline)})
    order = {"rise": 0, "fall": 1, "stable": 2}
    results.sort(key=lambda r: (r["kind"] != "topic", order[r["status"]], -r["probability"]))
    for r in results:
        r["facts"] = facts(r)
    return results


def live(con, channel_ids):
    """Расчёт на лету для выбранных источников: без обращения к модели, обоснование по шаблону."""
    results = compute(con, db.utcnow(), channel_ids)
    for r in results:
        r["justification"], r["source"] = llm.template_text(r["facts"]), llm.TEMPLATE
    return results


def run(con, progress):
    now = db.utcnow()
    computed_at = db.to_str(now)
    progress("Поиск трендов")
    results = compute(con, now)
    llm_calls = 0
    for i, r in enumerate(results):
        wants_llm = r["status"] == "rise" or (r["kind"] == "topic" and r["status"] == "fall")
        if wants_llm and llm_calls < LLM_LIMIT and llm.enabled():
            progress(f"Обоснования трендов: {llm_calls + 1}", i, len(results))
            r["justification"], r["source"] = llm.justify(
                con, r["name"], STATUS_TEXT[r["status"]], r["probability"], r["facts"])
            llm_calls += 1
        else:
            r["justification"], r["source"] = llm.template_text(r["facts"]), llm.TEMPLATE

    con.executemany(
        """
        INSERT INTO trends (computed_at, kind, name, status, probability, mentions, base_mentions,
                            mention_growth, er, base_er, er_growth, influencers, base_influencers,
                            series, justification, source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [(computed_at, r["kind"], r["name"], r["status"], r["probability"], r["mentions"],
          r["base_mentions"], r["mention_growth"], r["er"], r["base_er"], r["er_growth"],
          r["influencers"], r["base_influencers"], json.dumps(r["series"]), r["justification"],
          r["source"]) for r in results],
    )
    con.execute("DELETE FROM trends WHERE computed_at < ?", (db.to_str(now - timedelta(days=30)),))
    db.set_meta(con, "trends_at", computed_at)

    progress("Сводка по аудитории")
    summary_facts = audience_facts(con, results)
    text, source = llm.summarize(con, summary_facts) if summary_facts else ("", llm.TEMPLATE)
    db.set_meta(con, "summary", text)
    db.set_meta(con, "summary_source", source)


def audience_facts(con, results):
    since = db.to_str(db.utcnow() - timedelta(days=7))
    total = con.execute("SELECT COUNT(*) FROM messages WHERE date >= ?", (since,)).fetchone()[0]
    if not total:
        return []
    result = []
    top = con.execute(
        """SELECT mt.topic, COUNT(*) AS n FROM message_topics mt JOIN messages m ON m.id = mt.message_id
           WHERE m.date >= ? AND mt.topic != ? GROUP BY mt.topic ORDER BY n DESC LIMIT 3""",
        (since, OTHER)).fetchall()
    if top:
        parts = ", ".join(f"{r['topic']} ({fmt.num(r['n'] / total * 100)}% постов)" for r in top)
        result.append(f"за 7 дней чаще всего писали о темах: {parts}")

    er = con.execute(
        """SELECT mt.topic, AVG((COALESCE(m.reactions,0) + COALESCE(m.forwards,0) + COALESCE(m.replies,0))
                  * 100.0 / m.views) AS er, COUNT(*) AS n
           FROM message_topics mt JOIN messages m ON m.id = mt.message_id
           WHERE m.date >= ? AND m.views > 0 AND mt.topic != ?
           GROUP BY mt.topic HAVING n >= 10 ORDER BY er DESC""",
        (since, OTHER)).fetchall()
    overall = con.execute(
        """SELECT AVG((COALESCE(reactions,0) + COALESCE(forwards,0) + COALESCE(replies,0)) * 100.0 / views)
           FROM messages WHERE date >= ? AND views > 0""", (since,)).fetchone()[0]
    if er and overall:
        result.append(f"активнее всего аудитория реагирует на посты о теме «{er[0]['topic']}»: "
                      f"{fmt.num(er[0]['er'], 1)} реакции, репоста или комментария на 100 просмотров "
                      f"при среднем {fmt.num(overall, 1)}")

    dates = pd.to_datetime(pd.Series([r[0] for r in con.execute(
        "SELECT date FROM messages WHERE date >= ?", (since,))]), utc=True).dt.tz_convert(config.TZ)
    peak = int(dates.dt.hour.value_counts().idxmax())
    result.append(f"больше всего постов выходит с {peak}:00 до {(peak + 1) % 24}:00")

    rising = [r["name"] for r in results if r["kind"] == "topic" and r["status"] == "rise"]
    falling = [r["name"] for r in results if r["kind"] == "topic" and r["status"] == "fall"]
    if rising:
        result.append("сейчас растёт интерес к темам: " + ", ".join(rising))
    if falling:
        result.append("снижается интерес к темам: " + ", ".join(falling))
    if not rising and not falling:
        result.append("резких изменений интереса к темам сейчас нет")

    authors = con.execute(
        "SELECT COUNT(DISTINCT author) FROM messages WHERE date >= ? AND author IS NOT NULL", (since,)
    ).fetchone()[0]
    if authors:
        result.append(f"в группах писали {authors} {fmt.plural(authors, 'участник', 'участника', 'участников')}")
    other = con.execute(
        "SELECT COUNT(*) FROM message_topics mt JOIN messages m ON m.id = mt.message_id "
        "WHERE m.date >= ? AND mt.topic = ?", (since, OTHER)).fetchone()[0]
    if other:
        result.append(f"{fmt.num(other / total * 100)}% сообщений относятся к общению без конкретной темы")
    return result
