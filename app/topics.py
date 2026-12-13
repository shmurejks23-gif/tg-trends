"""Темы сообщений.

Языковая модель размечает выборку реальных сообщений (понимает сленг и сокращения), на этой
разметке обучается классификатор TF-IDF (слова и части слов) + логистическая регрессия,
который размечает все сообщения. Если модель не подключена, обучающая выборка строится по
словам-подсказкам из topics.json. У каждого сообщения ровно одна тема.
"""
import hashlib
import json
from datetime import timedelta

from scipy.sparse import hstack
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score
from sklearn.model_selection import train_test_split

from . import config, db, llm, textproc

OTHER = "Общение и прочее"
OTHER_DESCRIPTION = "приветствия, бытовые разговоры, шутки, вопросы не по теме, флуд, реклама без темы"
DICTIONARY_LIMIT = 20000


def load():
    data = json.loads((config.BASE_DIR / "topics.json").read_text(encoding="utf-8"))
    topics = {}
    for name, value in data.items():
        if isinstance(value, list):
            value = {"description": "", "words": value}
        single, phrases = set(), []
        for entry in value.get("words", []):
            words = textproc.tokens(entry)
            if len(words) == 1:
                single.add(words[0])
            elif words:
                phrases.append(" ".join(words))
        topics[name] = {"description": value.get("description", ""), "words": value.get("words", []),
                        "single": single, "phrases": phrases}
    if OTHER not in topics:
        topics[OTHER] = {"description": OTHER_DESCRIPTION, "words": [], "single": set(), "phrases": []}
    return topics


def signature(topics):
    text = json.dumps([[n, t["description"]] for n, t in topics.items()], ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def dictionary_label(clean, topics):
    words = set(clean.split())
    joined = f" {clean} "
    best, best_score = None, 0
    for name, t in topics.items():
        score = len(t["single"] & words) + sum(1 for p in t["phrases"] if f" {p} " in joined)
        if score > best_score:
            best, best_score = name, score
    return best


def run(con, progress):
    topics = load()
    sig = signature(topics)
    if db.get_meta(con, "topics_signature") != sig:
        con.execute("DELETE FROM message_labels")
        db.set_meta(con, "topics_signature", sig)
    if llm.enabled():
        label_sample(con, topics, progress)
    train_and_predict(con, topics, progress)


def label_sample(con, topics, progress):
    """Отдаёт модели на разметку часть новых сообщений: половину случайно, половину из тех,
    в которых классификатор сомневался сильнее всего."""
    labeled = con.execute("SELECT COUNT(*) FROM message_labels").fetchone()[0]
    budget = min(config.LABEL_PER_RUN, config.LABEL_MAX - labeled)
    if budget <= 0:
        return
    since = db.to_str(db.utcnow() - timedelta(days=30))
    base = """
        FROM messages m
        LEFT JOIN message_labels l ON l.message_id = m.id
        LEFT JOIN message_topics t ON t.message_id = m.id
        WHERE l.message_id IS NULL AND m.clean_text != '' AND m.date >= ?
    """
    uncertain = con.execute(
        f"SELECT m.id, m.text {base} AND t.score IS NOT NULL ORDER BY t.score LIMIT ?",
        (since, budget // 2),
    ).fetchall()
    chosen = {r["id"] for r in uncertain}
    random_rows = [r for r in con.execute(
        f"SELECT m.id, m.text {base} ORDER BY RANDOM() LIMIT ?", (since, budget)
    ).fetchall() if r["id"] not in chosen][:budget - len(uncertain)]
    rows = uncertain + random_rows

    size = config.LABEL_BATCH
    batches = [rows[i:i + size] for i in range(0, len(rows), size)]
    now = db.to_str(db.utcnow())
    for n, batch in enumerate(batches, 1):
        progress(f"Разметка сообщений моделью: {n} из {len(batches)}", n - 1, len(batches))
        labels = llm.label_messages(con, topics, [r["text"] for r in batch], OTHER)
        if labels is None:
            break
        con.executemany(
            "INSERT OR REPLACE INTO message_labels (message_id, topic, labeled_at) VALUES (?, ?, ?)",
            [(r["id"], label, now) for r, label in zip(batch, labels) if label],
        )
        db.set_meta(con, "label_model", llm.model_name())
        con.commit()


def _features(docs):
    words = TfidfVectorizer(token_pattern=r"\S+", lowercase=False, ngram_range=(1, 2),
                            sublinear_tf=True, max_features=50000)
    chars = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 5), min_df=2,
                            sublinear_tf=True, max_features=100000)
    return hstack([words.fit_transform(docs), chars.fit_transform(docs)]).tocsr()


def train_and_predict(con, topics, progress):
    progress("Обучение классификатора тем")
    rows = con.execute(
        "SELECT m.id, m.clean_text, l.topic AS label FROM messages m "
        "LEFT JOIN message_labels l ON l.message_id = m.id"
    ).fetchall()
    con.execute("DELETE FROM message_topics")
    if not rows:
        return

    texts = [r for r in rows if r["clean_text"]]
    empty = [r for r in rows if not r["clean_text"]]
    result = {r["id"]: (OTHER, 1.0, "rule") for r in empty}
    llm_labels = {r["id"]: r["label"] for r in texts if r["label"] in topics}
    dictionary = {r["id"]: dictionary_label(r["clean_text"], topics) for r in texts}

    use_llm = len(llm_labels) >= config.LABEL_MIN and len(set(llm_labels.values())) >= 2
    if use_llm:
        train = [(i, r) for i, r in enumerate(texts) if r["id"] in llm_labels]
        y = [llm_labels[r["id"]] for _, r in train]
    else:
        train = [(i, r) for i, r in enumerate(texts)][:DICTIONARY_LIMIT]
        y = [dictionary[r["id"]] or OTHER for _, r in train]

    meta = {"mode": "llm" if use_llm else "dictionary", "train": len(train),
            "llm_labels": len(llm_labels), "accuracy": None, "f1": None, "test": None}

    if len(set(y)) < 2:
        for r in texts:
            result[r["id"]] = (dictionary[r["id"]] or OTHER, 1.0, "dictionary")
    else:
        X = _features([r["clean_text"] for r in texts])
        rows_idx = [i for i, _ in train]
        model = LogisticRegression(max_iter=2000, C=4.0, class_weight="balanced")
        if use_llm and len(train) >= 60:
            counts = {label: y.count(label) for label in set(y)}
            stratify = y if min(counts.values()) >= 2 else None
            tr, te = train_test_split(range(len(train)), test_size=0.2, random_state=42, stratify=stratify)
            model.fit(X[[rows_idx[i] for i in tr]], [y[i] for i in tr])
            predicted = model.predict(X[[rows_idx[i] for i in te]])
            truth = [y[i] for i in te]
            meta.update(accuracy=accuracy_score(truth, predicted),
                        f1=f1_score(truth, predicted, average="macro"), test=len(te))
        model.fit(X[rows_idx], y)
        proba = model.predict_proba(X)
        classes = list(model.classes_)
        for i, r in enumerate(texts):
            best = int(proba[i].argmax())
            topic, score = classes[best], float(proba[i][best])
            if r["id"] in llm_labels:
                result[r["id"]] = (llm_labels[r["id"]], 1.0, "llm")
            elif not use_llm and dictionary[r["id"]]:
                result[r["id"]] = (dictionary[r["id"]], max(score, 0.5), "dictionary")
            elif not use_llm and topic != OTHER and score < 0.5:
                result[r["id"]] = (OTHER, 1 - score, "model")
            else:
                result[r["id"]] = (topic, score, "model")

    con.executemany(
        "INSERT INTO message_topics (message_id, topic, score, source) VALUES (?, ?, ?, ?)",
        [(mid, topic, score, source) for mid, (topic, score, source) in result.items()],
    )
    meta["model"] = (db.get_meta(con, "label_model") or llm.model_name()) if use_llm else None
    meta["at"] = db.to_str(db.utcnow())
    db.set_meta(con, "classifier", json.dumps(meta))
