"""Очистка текста: удаление ссылок и стоп-слов, приведение слов к начальной форме.

Из каждого сообщения получаются две строки:
- clean — все значимые слова, на ней учится классификатор тем (глаголы вроде «слил» тоже важны);
- key — только существительные и прилагательные без общих слов, из неё берутся частые слова
  и фразы, автоматические темы и тренды по фразам.
"""
import hashlib
import re
from functools import lru_cache

from . import config

try:
    import pymorphy3

    _morph = pymorphy3.MorphAnalyzer()
except ImportError:
    _morph = None

URL_RE = re.compile(r"(https?://|www\.)\S+|\bt\.me/\S+")
MENTION_RE = re.compile(r"@\w+")
WORD_RE = re.compile(r"[a-zа-я]+(?:-[a-zа-я]+)*")
CYRILLIC_RE = re.compile(r"[а-я]")
KEY_POS = {"NOUN", "ADJF", "ADJS"}
STOPWORD_FILES = ("stopwords.txt", "stopwords_keywords.txt")


def _load(name):
    words = set()
    path = config.BASE_DIR / name
    if not path.exists():
        return words
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip().lower().replace("ё", "е")
        if line and not line.startswith("#"):
            words.update(line.replace(",", " ").split())
    return words


STOPWORDS = _load("stopwords.txt")
KEYWORD_STOPWORDS = _load("stopwords_keywords.txt")


def signature():
    """Меняется при правке списков стоп-слов, тогда тексты пересчитываются заново."""
    data = "".join((config.BASE_DIR / n).read_text(encoding="utf-8") if (config.BASE_DIR / n).exists() else ""
                   for n in STOPWORD_FILES)
    return hashlib.sha256(f"{data}|{_morph is not None}".encode()).hexdigest()


@lru_cache(maxsize=300_000)
def parse(word):
    """Начальная форма слова и признак «подходит для ключевых слов» (существительное или прилагательное)."""
    if _morph is None or not CYRILLIC_RE.match(word):
        return word, True
    p = _morph.parse(word)[0]
    tag = p.tag
    keep = tag.POS in KEY_POS and "Apro" not in tag and "Anum" not in tag
    return p.normal_form.replace("ё", "е"), keep


def analyze(text):
    text = text.lower().replace("ё", "е")
    text = URL_RE.sub(" ", text)
    text = MENTION_RE.sub(" ", text)
    clean, key = [], []
    for word in WORD_RE.findall(text):
        if len(word) < 2 or word in STOPWORDS:
            continue
        base, keep = parse(word)
        if len(base) < 2 or base in STOPWORDS:
            continue
        clean.append(base)
        if keep and base not in KEYWORD_STOPWORDS and word not in KEYWORD_STOPWORDS:
            key.append(base)
    return " ".join(clean), " ".join(key)


def tokens(text):
    return analyze(text)[0].split()


def clean(text):
    return analyze(text)[0]


def strip_lines(text, boilerplate):
    """Убирает из поста повторяющиеся служебные строки канала (подписи, ссылки на подписку)."""
    if not boilerplate:
        return text
    return "\n".join(line for line in text.splitlines() if line.strip().lower() not in boilerplate)
