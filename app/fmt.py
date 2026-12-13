"""Форматирование чисел, дат и окончаний для русского интерфейса."""
from datetime import datetime, timedelta

from . import config, db

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
MONTHS_SHORT = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]
NBSP = " "


def num(value, digits=0):
    if value is None:
        return "—"
    text = f"{value:,.{digits}f}".replace(",", NBSP).replace(".", ",")
    return text


def signed_pct(value):
    if value is None:
        return "—"
    sign = "+" if value > 0 else "−" if value < 0 else ""
    return f"{sign}{num(abs(value))}%"


def plural(n, one, few, many):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def local(value):
    if value is None:
        return None
    dt = db.from_str(value) if isinstance(value, str) else value
    return dt.astimezone(config.TZ)


def when(value):
    """«сегодня в 21:40», «вчера в 09:10», «12 ноября в 14:05»."""
    dt = local(value)
    if dt is None:
        return "—"
    today = datetime.now(config.TZ).date()
    if dt.date() == today:
        day = "сегодня"
    elif dt.date() == today - timedelta(days=1):
        day = "вчера"
    else:
        day = f"{dt.day} {MONTHS[dt.month - 1]}"
    return f"{day} в {dt:%H:%M}"


def day(value):
    """«15 ноября» или «15 ноября 2025», если год не текущий."""
    dt = local(value)
    if dt is None:
        return "—"
    year = "" if dt.year == datetime.now(config.TZ).year else f" {dt.year}"
    return f"{dt.day} {MONTHS[dt.month - 1]}{year}"


def short_date(value):
    dt = local(value)
    return f"{dt.day} {MONTHS_SHORT[dt.month - 1]}, {dt:%H:%M}" if dt else "—"


PERIODS = [(1, "24 часа"), (3, "3 дня"), (7, "7 дней"), (14, "14 дней"), (30, "30 дней"),
           (90, "90 дней"), (365, "Год")]

HISTORY_OPTIONS = [(30, "30 дней"), (90, "90 дней"), (180, "полгода"), (365, "год"),
                   (3650, "всю доступную историю")]


def period_text(days):
    return {1: "за 24 часа", 3: "за 3 дня", 7: "за 7 дней", 14: "за 14 дней", 30: "за 30 дней",
            90: "за 90 дней", 365: "за год"}.get(days, "")


def history_text(days):
    return dict(HISTORY_OPTIONS).get(days) or f"{days} {plural(days, 'день', 'дня', 'дней')}"


ANONYMOUS = "Анонимный администратор"
DELETED = "Удалённый аккаунт"


def author_label(username, name):
    """«@ivan», «username скрыт (Иван Петров)» или «username скрыт»."""
    if username:
        return f"@{username}"
    if name in (ANONYMOUS, DELETED):
        return name
    if name:
        return f"username скрыт ({name})"
    return "username скрыт"


def source_name(channel):
    if channel["title"]:
        return channel["title"]
    return "закрытый источник" if channel["private"] else f"@{channel['username']}"


def _get(row, key):
    try:
        return row[key]
    except (KeyError, IndexError):
        return None


def source_kind(channel):
    if _get(channel, "parent_id") or _get(channel, "parent_title"):
        return "Комментарии"
    return {"channel": "Канал", "group": "Группа"}.get(channel["kind"], "—")


def source_handle(channel):
    parent = _get(channel, "parent_title")
    if parent:
        return f"комментарии к «{parent}»"
    if not channel["private"]:
        return f"@{channel['username']}"
    return "закрытый канал" if channel["kind"] == "channel" else "закрытая группа"


def source_url(channel):
    if not channel["private"]:
        return f"https://t.me/{channel['username']}"
    return None


def post_url(row):
    """Ссылка на пост. Для закрытых каналов вида t.me/c/..., у старых маленьких групп ссылок нет."""
    if not row["private"]:
        return f"https://t.me/{row['username']}/{row['msg_id']}"
    if row["peer"] == "channel" and row["tg_id"]:
        return f"https://t.me/c/{row['tg_id']}/{row['msg_id']}"
    return None


REACTION_NAMES = {
    "👍": "Нравится", "👎": "Не нравится", "❤": "Сердце", "🔥": "Огонь", "🥰": "Влюблённость",
    "👏": "Аплодисменты", "😁": "Смех", "🤔": "Задумался", "🤯": "Взрыв мозга", "😱": "Шок",
    "🤬": "Злость", "😢": "Грусть", "🎉": "Праздник", "🤩": "Восторг", "🤮": "Отвращение",
    "💩": "Фу", "🙏": "Спасибо", "👌": "Окей", "🕊": "Голубь", "🤡": "Клоун", "🥱": "Скука",
    "🥴": "Растерянность", "😍": "Обожаю", "🐳": "Кит", "❤‍🔥": "Горящее сердце", "🌚": "Луна",
    "🌭": "Хот-дог", "💯": "Сто процентов", "🤣": "Смех до слёз", "⚡": "Молния", "🍌": "Банан",
    "🏆": "Кубок", "💔": "Разбитое сердце", "🤨": "Сомнение", "😐": "Без эмоций", "🍓": "Клубника",
    "🍾": "Шампанское", "💋": "Поцелуй", "🖕": "Неприличный жест", "😈": "Дьявольская улыбка",
    "😴": "Сон", "😭": "Рыдание", "🤓": "Умник", "👻": "Призрак", "👨‍💻": "Программист",
    "👀": "Глаза", "🎃": "Тыква", "🙈": "Не вижу", "😇": "Ангел", "😨": "Испуг", "🤝": "Рукопожатие",
    "✍": "Пишу", "🤗": "Объятия", "🫡": "Есть", "🎅": "Дед Мороз", "🎄": "Ёлка", "☃": "Снеговик",
    "💅": "Маникюр", "🤪": "Дурачусь", "🗿": "Моаи", "🆒": "Круто", "💘": "Сердце со стрелой",
    "🙉": "Не слышу", "🦄": "Единорог", "😘": "Воздушный поцелуй", "💊": "Таблетка", "🙊": "Молчу",
    "😎": "Крутой", "👾": "Пришелец", "🤷‍♂": "Пожимаю плечами", "🤷": "Пожимаю плечами",
    "🤷‍♀": "Пожимаю плечами", "😡": "Гнев", "😂": "Смех до слёз", "🙂": "Улыбка", "😊": "Улыбка",
    "😀": "Улыбка", "😃": "Улыбка", "😄": "Смех", "😆": "Смех", "🥲": "Улыбка сквозь слёзы",
    "😮": "Удивление", "😳": "Смущение", "🤑": "Деньги", "💰": "Деньги", "🚀": "Ракета",
    "✅": "Галочка", "❌": "Крестик", "⭐": "Звезда",
}


def _base_emoji(value):
    return value.replace("️", "") if value else value


def reaction_name(key, alts=None):
    """Название реакции словами: «Смех», «Кастомная: Сердце», «Платная (звёзды)»."""
    if key == "paid":
        return "Платная (звёзды)"
    if key.startswith("custom"):
        alt = (alts or {}).get(key[7:]) if ":" in key else None
        return f"Кастомная: {reaction_name(alt)}" if alt else "Кастомная"
    emoji = _base_emoji(key)
    return REACTION_NAMES.get(emoji) or REACTION_NAMES.get(emoji[:1]) or f"Другая ({key})"


def reactions_text(packed, alts=None, limit=None):
    """«Смех 5, Сердце 3» из строки вида «😁=5|❤=3», одинаковые названия складываются."""
    if not packed:
        return ""
    totals = {}
    for part in packed.split("|"):
        key, _, count = part.rpartition("=")
        name = reaction_name(key, alts)
        totals[name] = totals.get(name, 0) + int(count)
    items = sorted(totals.items(), key=lambda kv: -kv[1])
    shown = items[:limit] if limit else items
    text = ", ".join(f"{name} {num(count)}" for name, count in shown)
    if limit and len(items) > limit:
        text += f" и ещё {len(items) - limit}"
    return text
