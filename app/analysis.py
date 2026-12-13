"""Анализ текста: очистка, темы по словарю, ключевые слова и фразы (n-граммы), кластеры."""
import json
from collections import Counter
from datetime import timedelta

import numpy as np
from sklearn.cluster import KMeans
from sklearn.feature_extraction.text import CountVectorizer, TfidfVectorizer

from . import config, db, llm, textproc, topics

KEYWORD_LIMITS = {1: 300, 2: 150, 3: 60}


def run(con, progress):
    progress("Очистка текста")
    sig = textproc.signature()
    if db.get_meta(con, "text_signature") != sig:
        con.execute("UPDATE messages SET clean_text = NULL, key_text = NULL")
        db.set_meta(con, "text_signature", sig)
    clean_new(con)
    topics.run(con, progress)
    progress("Поиск ключевых слов и фраз")
    extract_keywords(con)
    progress("Кластеризация сообщений")
    build_clusters(con, progress)


def boilerplate(con, channel_id):
    """Строки, которые повторяются минимум в 20% последних постов канала, считаются подписью."""
    rows = con.execute(
        "SELECT text FROM messages WHERE channel_id = ? ORDER BY date DESC LIMIT 200", (channel_id,)
    ).fetchall()
    if len(rows) < 10:
        return set()
    counter = Counter()
    for row in rows:
        counter.update({line.strip().lower() for line in row["text"].splitlines() if line.strip()})
    limit = max(5, len(rows) * 0.2)
    return {line for line, count in counter.items() if count >= limit}


def clean_new(con):
    pending = "clean_text IS NULL OR key_text IS NULL"
    channel_ids = [r["channel_id"] for r in con.execute(
        f"SELECT DISTINCT channel_id FROM messages WHERE {pending}")]
    for channel_id in channel_ids:
        lines = boilerplate(con, channel_id)
        rows = con.execute(
            f"SELECT id, text FROM messages WHERE channel_id = ? AND ({pending})", (channel_id,)
        ).fetchall()
        con.executemany(
            "UPDATE messages SET clean_text = ?, key_text = ? WHERE id = ?",
            [(*textproc.analyze(textproc.strip_lines(r["text"], lines)), r["id"]) for r in rows],
        )


def hidden(con):
    """Слова и фразы, скрытые пользователем: (отдельные слова, фразы целиком)."""
    phrases = {r[0] for r in con.execute("SELECT phrase FROM hidden_words")}
    return {p for p in phrases if " " not in p}, phrases


def is_hidden(phrase, hidden_sets):
    words, phrases = hidden_sets
    return phrase in phrases or bool(words & set(phrase.split()))


def _ngrams(n, hidden_sets):
    def analyzer(doc):
        words = doc.split()
        grams = []
        for i in range(len(words) - n + 1):
            part = words[i:i + n]
            gram = " ".join(part)
            if len(set(part)) == n and not is_hidden(gram, hidden_sets):
                grams.append(gram)
        return grams
    return analyzer


def extract_keywords(con):
    con.execute("DELETE FROM message_keywords")
    con.execute("DELETE FROM keywords")
    rows = con.execute("SELECT id, key_text FROM messages WHERE key_text != ''").fetchall()
    if len(rows) < 10:
        return
    hidden_sets = hidden(con)
    ids = [r["id"] for r in rows]
    docs = [r["key_text"] for r in rows]
    for n, limit in KEYWORD_LIMITS.items():
        vectorizer = CountVectorizer(analyzer=_ngrams(n, hidden_sets), min_df=3,
                                     max_df=0.5 if n == 1 else 1.0, max_features=limit)
        try:
            matrix = vectorizer.fit_transform(docs).tocoo()
        except ValueError:
            continue
        keyword_ids = {}
        for j, phrase in enumerate(vectorizer.get_feature_names_out()):
            keyword_ids[j] = con.execute(
                "INSERT INTO keywords (phrase, n) VALUES (?, ?)", (phrase, n)).lastrowid
        con.executemany(
            "INSERT INTO message_keywords (message_id, keyword_id, cnt) VALUES (?, ?, ?)",
            [(ids[i], keyword_ids[j], int(c)) for i, j, c in zip(matrix.row, matrix.col, matrix.data)],
        )


def excerpt(text, limit=280):
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + "…"


def build_clusters(con, progress):
    """TF-IDF + KMeans по постам за последние дни. Название каждому кластеру даёт языковая модель."""
    con.execute("UPDATE messages SET cluster_id = NULL WHERE cluster_id IS NOT NULL")
    con.execute("DELETE FROM clusters")
    since = db.to_str(db.utcnow() - timedelta(days=config.CLUSTER_DAYS))
    words, _ = hidden(con)
    docs, rows = [], []
    for r in con.execute("SELECT id, text, key_text FROM messages WHERE date >= ? AND key_text != ''", (since,)):
        doc = " ".join(w for w in r["key_text"].split() if w not in words)
        if len(doc.split()) >= 3:
            docs.append(doc)
            rows.append(r)
    if len(rows) < 50:
        return
    vectorizer = TfidfVectorizer(token_pattern=r"\S+", lowercase=False, ngram_range=(1, 2),
                                 min_df=3, max_df=0.5, sublinear_tf=True, max_features=20000)
    try:
        matrix = vectorizer.fit_transform(docs)
    except ValueError:
        return
    k = max(2, min(config.CLUSTERS, len(rows) // 40))
    model = KMeans(n_clusters=k, n_init=10, random_state=42)
    labels = model.fit_predict(matrix)
    distances = model.transform(matrix)
    terms = vectorizer.get_feature_names_out()

    for c in range(k):
        members = np.where(labels == c)[0]
        if len(members) == 0:
            continue
        top = llm.distinct_terms([str(terms[i]) for i in model.cluster_centers_[c].argsort()[::-1][:24]], 8)
        nearest = members[np.argsort(distances[members, c])[:4]]
        samples = [excerpt(rows[i]["text"]) for i in nearest]
        progress(f"Названия кластеров: {c + 1} из {k}", c, k)
        label, source = llm.name_cluster(con, top, samples)
        cluster_id = con.execute(
            "INSERT INTO clusters (label, label_source, terms, size, samples) VALUES (?, ?, ?, ?, ?)",
            (label, source, json.dumps(top, ensure_ascii=False), len(members),
             json.dumps(samples, ensure_ascii=False)),
        ).lastrowid
        con.executemany("UPDATE messages SET cluster_id = ? WHERE id = ?",
                        [(cluster_id, rows[i]["id"]) for i in members])
