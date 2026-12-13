"""Языковая модель: названия кластеров, обоснования трендов, сводка по аудитории.

Модель только переводит посчитанные кодом факты в связный текст. Если модель недоступна,
добавила в ответ числа, которых нет в фактах, или перешла на другой язык (у Qwen бывают
иероглифы), используется шаблонный текст.
"""
import hashlib
import json
import re

import requests

from . import config, db

SYSTEM = (
    "Ты аналитик Telegram-каналов. Пишешь только на русском языке, без иероглифов и слов "
    "на других языках, коротко и по делу, без вступлений, списков и markdown."
)
LABEL_SYSTEM = ("Ты размечаешь сообщения из Telegram по темам. Отвечаешь только JSON без пояснений. "
                "Названия тем пишешь точно как в списке, на русском языке.")
RETRY_NOTE = "\n\nВажно: ответ только на русском языке, без китайских иероглифов и других алфавитов."
FOREIGN_RE = re.compile(r"[\u0590-\u08ff\u0e00-\u0e7f\u1100-\u11ff\u3040-\u30ff\u3100-\u31ff"
                        r"\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef]")
TEMPLATE = "template"
NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")
THINK_RE = re.compile(r"<think>.*?</think>", re.S)

_unavailable = False


def reset():
    global _unavailable
    _unavailable = False


def enabled():
    return config.LLM_PROVIDER in ("ollama", "openai")


def model_name():
    if config.LLM_PROVIDER == "ollama":
        return config.OLLAMA_MODEL
    if config.LLM_PROVIDER == "openai":
        return config.OPENAI_MODEL
    return None


def is_foreign(text):
    """Есть ли в ответе иероглифы, корейские, арабские, тайские и подобные символы."""
    return bool(FOREIGN_RE.search(text or ""))


def purge_foreign(con):
    """Удаляет из кэша ответы с чужими символами, сохранённые прошлыми версиями."""
    bad = [r["key"] for r in con.execute("SELECT key, response FROM llm_cache") if is_foreign(r["response"])]
    con.executemany("DELETE FROM llm_cache WHERE key = ?", [(k,) for k in bad])
    return len(bad)


def ask(con, prompt, system=SYSTEM, json_mode=False):
    """Возвращает ответ модели или None. Ответы кэшируются в базе по тексту запроса.
    Ответ на чужом языке запрашивается повторно один раз, без случайности; не помогло — None."""
    global _unavailable
    if not enabled() or _unavailable:
        return None
    key = hashlib.sha256(f"{config.LLM_PROVIDER}|{model_name()}|{system}|{json_mode}|{prompt}".encode()).hexdigest()
    row = con.execute("SELECT response FROM llm_cache WHERE key = ?", (key,)).fetchone()
    if row and not is_foreign(row["response"]):
        return row["response"]
    if row:
        con.execute("DELETE FROM llm_cache WHERE key = ?", (key,))
    text = None
    for attempt in range(2):
        try:
            if config.LLM_PROVIDER == "ollama":
                text = _ollama(prompt + (RETRY_NOTE if attempt else ""), system, json_mode,
                               temperature=0.0 if attempt else None)
            else:
                text = _openai(prompt + (RETRY_NOTE if attempt else ""), system,
                               temperature=0.0 if attempt else None)
        except (requests.ConnectionError, requests.Timeout):
            _unavailable = True
            return None
        except (requests.RequestException, KeyError, IndexError, ValueError):
            return None
        text = " ".join(THINK_RE.sub("", text or "").split())
        if text and not is_foreign(text):
            break
        text = None
    if not text:
        return None
    con.execute(
        "INSERT OR REPLACE INTO llm_cache (key, response, created_at) VALUES (?, ?, ?)",
        (key, text, db.to_str(db.utcnow())),
    )
    return text


def _ollama(prompt, system, json_mode=False, temperature=None):
    if temperature is None:
        temperature = 0.1 if json_mode else 0.3
    body = {
        "model": config.OLLAMA_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "stream": False,
        "think": False,
        "options": {"temperature": temperature},
    }
    if json_mode:
        body["format"] = "json"
    resp = requests.post(f"{config.OLLAMA_URL}/api/chat", json=body, timeout=config.LLM_TIMEOUT)
    resp.raise_for_status()
    return resp.json()["message"]["content"]


def _openai(prompt, system, temperature=None):
    resp = requests.post(
        f"{config.OPENAI_BASE_URL}/chat/completions",
        headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
        json={
            "model": config.OPENAI_MODEL,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "temperature": 0.3 if temperature is None else temperature,
        },
        timeout=config.LLM_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"]


def _numbers(text):
    result = set()
    for n in NUMBER_RE.findall(text.replace(" ", "").replace(" ", "")):
        n = n.replace(",", ".")
        if "." in n:
            n = n.rstrip("0").rstrip(".")
        result.add(n)
    return result


def _only_known_numbers(answer, facts):
    return _numbers(answer) <= _numbers(facts)


def name_cluster(con, terms, samples):
    prompt = (
        "Ниже ключевые слова и примеры постов из одной группы похожих сообщений Telegram.\n"
        f"Ключевые слова: {', '.join(terms)}\n"
        "Примеры:\n" + "\n".join(f"- {s}" for s in samples) + "\n\n"
        "Назови общую тему этих постов в 2–4 словах. Ответь только названием, без кавычек и точки."
    )
    answer = ask(con, prompt)
    if answer:
        label = answer.splitlines()[0].strip(" «»\"'.:").split(":")[-1].strip()
        if 2 <= len(label) <= 60:
            return label[0].upper() + label[1:], model_name()
    return ", ".join(distinct_terms(terms, 3)).capitalize(), TEMPLATE


def distinct_terms(terms, limit):
    """Термины без повторов слов: из «фиксировать» и «фиксировать прибыль» остаётся один."""
    chosen, used = [], set()
    for term in terms:
        words = set(term.split())
        if not words & used:
            chosen.append(term)
            used |= words
        if len(chosen) == limit:
            break
    return chosen


def justify(con, name, status_text, probability, facts):
    facts_text = "\n".join(f"- {f}" for f in facts)
    prompt = (
        f"Тема: {name}\nПрогноз на ближайшие 24 часа: {status_text}, вероятность роста {probability}%.\n"
        f"Факты:\n{facts_text}\n\n"
        "Напиши обоснование прогноза в 2–3 предложениях. Используй только эти факты и эти числа, "
        "ничего не добавляй и не округляй."
    )
    answer = ask(con, prompt)
    if answer and _only_known_numbers(answer, facts_text + f" {probability} 24"):
        return answer[:700], model_name()
    return template_text(facts), TEMPLATE


def summarize(con, facts):
    facts_text = "\n".join(f"- {f}" for f in facts)
    prompt = (
        "Факты об аудитории набора Telegram-каналов за период:\n"
        f"{facts_text}\n\n"
        "Сформулируй 3–4 предложения: что интересует аудиторию, на что она активнее реагирует "
        "и что меняется прямо сейчас. Используй только эти факты и эти числа."
    )
    answer = ask(con, prompt)
    if answer and _only_known_numbers(answer, facts_text):
        return answer[:1200], model_name()
    return template_text(facts), TEMPLATE


def label_messages(con, topics, texts, other):
    """Размечает сообщения темами из списка. Возвращает список названий (None, если тема не распознана)
    или None, если модель недоступна."""
    names = list(topics)
    topic_lines = "\n".join(f"- {n}: {t['description'] or n}" for n, t in topics.items())
    message_lines = "\n".join(f"{i}. {' '.join(t.split())[:300]}" for i, t in enumerate(texts, 1))
    prompt = (
        f"Темы:\n{topic_lines}\n\nСообщения из Telegram:\n{message_lines}\n\n"
        "Для каждого сообщения выбери одну тему из списка. Учитывай сленг, сокращения и опечатки. "
        f"Если сообщение не относится ни к одной теме, выбирай «{other}». "
        'Ответь только JSON-объектом вида {"1": "название темы", "2": "название темы"}.'
    )
    answer = ask(con, prompt, system=LABEL_SYSTEM, json_mode=True)
    if answer is None:
        return None
    try:
        data = json.loads(answer[answer.index("{"):answer.rindex("}") + 1])
    except ValueError:
        return [None] * len(texts)
    lower = {n.lower(): n for n in names}
    result = []
    for i in range(1, len(texts) + 1):
        value = str(data.get(str(i), "")).strip(" «»\"'.").lower()
        match = lower.get(value) or next((n for low, n in lower.items() if value and low.startswith(value)), None)
        result.append(match)
    return result


def template_text(facts):
    sentences = [f[0].upper() + f[1:] for f in facts if f]
    return ". ".join(s.rstrip(".") for s in sentences) + "." if sentences else ""
