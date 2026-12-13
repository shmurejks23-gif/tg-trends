"""Тестовая база для проверки интерфейса без подключения к Telegram.

Создаёт data/demo.db со сгенерированными постами за 14 дней. Запуск:
    python tools/demo_data.py
    DB_PATH=data/demo.db python run.py
"""
import json
import os
import random
import sys
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO_DB = ROOT / "data" / "demo.db"
os.environ["DB_PATH"] = str(DEMO_DB)
sys.path.insert(0, str(ROOT))

from app import analysis, db, trends

PHRASES = {
    "crypto": [
        "Биткоин снова обновил локальный максимум, крипторынок растёт третий день подряд",
        "Биржа Binance объявила листинг нового токена, объёмы торгов выросли",
        "Аналитики ждут продолжения роста биткоина после притока денег в ETF",
        "Майнинг становится дороже: сложность сети биткоин достигла рекорда",
        "Эфириум готовит обновление сети, разработчики назвали дату",
        "Стейблкоин USDT снова лидирует по объёму переводов",
        "Новый airdrop токена TON собрал тысячи участников",
        "Крипта остаётся самым волатильным активом, советуем фиксировать прибыль",
    ],
    "casino": [
        "Разбираем коэффициент на вечерний матч: где букмекер ошибается",
        "Промокод на фриспины действует до конца недели",
        "Джекпот в слоте сорвали второй раз за месяц",
        "Как сделать ставку на спорт и не потерять депозит: три правила",
        "Покер онлайн: турнир выходного дня с гарантией выигрыша",
        "Казино меняет правила бонусов, читайте условия внимательно",
    ],
    "politics": [
        "Президент провёл совещание с правительством по вопросам бюджета",
        "Госдума приняла закон о маркировке рекламы в мессенджерах",
        "Министр иностранных дел прокомментировал итоги переговоров",
        "Депутаты обсуждают новые санкции и ответные меры",
        "Саммит лидеров стран завершился подписанием совместного заявления",
        "Оппозиция требует пересмотреть итоги выборов в регионе",
    ],
    "economy": [
        "Центробанк сохранил ключевую ставку, инфляция замедляется",
        "Курс рубля к доллару укрепился на фоне роста цены на нефть",
        "Ипотека дорожает: банки повышают ставки по кредиту",
        "Акции крупнейших компаний выросли на бирже после отчётности",
        "Бюджет на следующий год предполагает рост налоговых поступлений",
        "Инфляция в октябре оказалась ниже прогноза аналитиков",
    ],
    "tech": [
        "Нейросеть научилась писать код по описанию задачи на русском языке",
        "OpenAI представила обновление ChatGPT с новым голосовым режимом",
        "Стартап из Казани привлёк инвестиции на разработку робота-курьера",
        "Новый смартфон получил процессор собственной разработки",
        "Искусственный интеллект помогает врачам находить опухоли на снимках",
        "Программист рассказал, как языковая модель ускорила его работу",
        "Приложение для заметок научилось расшифровывать голосовые сообщения",
    ],
    "sport": [
        "Сборная сыграла вничью в последнем матче отборочного турнира",
        "Хоккей: клуб из Казани вышел в финал конференции",
        "Тренер объяснил, почему не выпустил основной состав",
        "Чемпионат по теннису стартует в понедельник",
        "Футбол: гол на последней минуте принёс клубу победу в лиге",
        "Бокс: чемпион защитил титул в двенадцатираундовом бою",
    ],
    "fun": [
        "Премьера сериала собрала рекордную аудиторию за выходные",
        "Новый фильм режиссёра выходит в кино в декабре",
        "Певец объявил концерт и выпуск нового альбома",
        "Мем недели: кот, который ведёт стрим лучше блогеров",
        "Шоу талантов возвращается на экраны с новым составом жюри",
        "Игра года по версии критиков получила продолжение",
    ],
    "health": [
        "Врач объяснил, сколько сна нужно взрослому человеку",
        "Вакцина от гриппа поступила в поликлиники города",
        "Правильное питание зимой: что советуют диетологи",
        "Больница открыла новое отделение лечения сердца",
        "Вирус гриппа активнее обычного, медицина советует беречься",
    ],
    "slang": [
        "Поймал максвин на слоте, деп отбил",
        "Казик опять порезал вывод, вторые сутки жду",
        "Лудка не отпускает, третий деп за вечер",
        "Кто знает норм бонуску с низким вейджером",
        "Слил всё на экспрессе, кэф был пять",
        "Занос века, икс тысяча в бонусной игре",
        "Отыграл фриспины, вывел немного",
    ],
    "chat": [
        "Всем привет, как выходные",
        "Ахах согласен",
        "Кто-нибудь сегодня в центре будет?",
        "Спасибо, понял",
        "Скиньте ссылку пожалуйста",
        "Доброй ночи всем",
    ],
    "other": [
        "Доброе утро, друзья! Делимся главным за ночь",
        "Опрос: как вы проводите выходные",
        "Завтра в городе ожидается снег и гололёд",
        "Пробки в центре из-за ремонта дороги",
    ],
}

CHANNELS = [
    ("crypto_daily", "Крипта каждый день", "channel", 120_000, {"crypto": 7, "economy": 2, "tech": 1}),
    ("bets_pro", "Ставки и прогнозы", "channel", 45_000, {"casino": 8, "sport": 2}),
    ("polit_now", "Политика сейчас", "channel", 310_000, {"politics": 8, "economy": 2}),
    ("money_news", "Деньги и рынки", "channel", 180_000, {"economy": 6, "crypto": 2, "politics": 2}),
    ("tech_brief", "Техно-бриф", "channel", 95_000, {"tech": 8, "crypto": 2}),
    ("sport_live", "Спорт онлайн", "channel", 70_000, {"sport": 8, "casino": 2}),
    ("kino_vecher", "Кино на вечер", "channel", 30_000, {"fun": 9, "tech": 1}),
    ("zdorovo_info", "Здоровье без мифов", "channel", 22_000, {"health": 9, "other": 1}),
    ("crypto_chat", "Чат криптотрейдеров", "group", 8_000, {"crypto": 6, "economy": 2, "chat": 3}),
    ("city_talk", "Городской чат", "group", 15_000, {"fun": 3, "politics": 2, "health": 2, "sport": 2, "chat": 5}),
    ("~1987654321", "Лудочат", "group", 3_000, {"slang": 6, "casino": 1, "chat": 4}),
    ("~1876543210", "Закрытый клуб инвесторов", "channel", 12_000, {"economy": 6, "crypto": 4}),
    ("~1765432109", "Обсуждение: Крипта каждый день", "group", 900, {"crypto": 5, "chat": 4, "economy": 1}),
]
COMMENTS = {"~1765432109": "crypto_daily"}

NAMES = ["Иван Петров", "Мария", "Алексей К.", "Ольга Смирнова", "Дмитрий", "Анна", "Сергей Волков", "Катя"]


REACTION_WEIGHTS = {"👍": 30, "❤": 20, "🔥": 15, "😁": 10, "🤔": 6, "😢": 4, "👏": 5, "🤡": 4,
                    "custom:5001": 3, "custom:5002": 2, "paid": 1}
TOPIC_REACTIONS = {"slang": {"😁": 25, "🤡": 15, "🔥": 10}, "casino": {"😁": 10, "🤡": 8},
                   "politics": {"🤔": 15, "😢": 8, "🤬": 6}, "crypto": {"🔥": 15, "custom:5001": 5}}


def split_reactions(total, topic):
    weights = dict(REACTION_WEIGHTS)
    for key, extra in TOPIC_REACTIONS.get(topic, {}).items():
        weights[key] = weights.get(key, 0) + extra
    detail = {}
    for key in random.choices(list(weights), list(weights.values()), k=total):
        detail[key] = detail.get(key, 0) + 1
    return detail


def save_reactions(con, message_id, detail):
    con.execute("UPDATE messages SET reactions_detail = ? WHERE id = ?",
                (json.dumps(detail, ensure_ascii=False) if detail else None, message_id))
    con.executemany("INSERT INTO message_reactions (message_id, reaction, cnt) VALUES (?, ?, ?)",
                    [(message_id, k, v) for k, v in detail.items()])


def pick(weights, hours_ago):
    weights = dict(weights)
    if hours_ago < 6:
        if "crypto" in weights or random.random() < 0.35:
            weights["crypto"] = weights.get("crypto", 0) + 8
        if "sport" in weights:
            weights["sport"] *= 0.2
    keys = list(weights)
    return random.choices(keys, [weights[k] for k in keys])[0]


def text_for(topic, username, kind):
    if kind == "group":
        return random.choice(PHRASES[topic])
    parts = random.sample(PHRASES[topic], k=min(2, len(PHRASES[topic])))
    text = ". ".join(parts) + "."
    if kind == "channel" and not username.startswith("~") and random.random() < 0.6:
        text += f"\n\nПодписаться на канал: @{username}"
    return text


def main():
    random.seed(7)
    if DEMO_DB.exists():
        DEMO_DB.unlink()
    db.init()
    con = db.connect()
    now = db.utcnow()
    users = []
    for i in range(60):
        username = f"user_{i}" if i % 3 else None
        name = random.choice(NAMES) if i % 5 else None
        users.append((f"{i:010x}", username, name))
    users.append(("anon000000", None, "Анонимный администратор"))
    for username, title, kind, subs, weights in CHANNELS:
        private = username.startswith("~")
        channel_id = con.execute(
            "INSERT INTO channels (username, title, kind, subscribers, added_at, collected_at, history_days, "
            "history_loaded, private, peer, tg_id) VALUES (?, ?, ?, ?, ?, ?, 14, 14, ?, ?, ?)",
            (username, title, kind, subs, db.to_str(now - timedelta(days=15)), db.to_str(now),
             int(private), "channel" if private else None, int(username[1:]) if private else None),
        ).lastrowid
        per_day = 40 if kind == "group" else random.randint(7, 11)
        hours = 14 * 24
        msg_id = 1000
        for h in range(hours, 0, -1):
            rate = per_day / 24 * (1.6 if h < 6 and "crypto" in weights else 1)
            for _ in range(sum(random.random() < rate / 3 for _ in range(3))):
                age = h - random.random()
                date = now - timedelta(hours=age)
                topic = pick(weights, age)
                msg_id += 1
                text = text_for(topic, username, kind)
                if kind == "group":
                    author, author_username, author_name = random.choice(users)
                    total = random.choice([0, 0, 1, 2, 3, 5])
                    message_id = con.execute(
                        "INSERT INTO messages (channel_id, msg_id, date, text, author, author_username, author_name, "
                        "reactions, replies) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (channel_id, msg_id, db.to_str(date), text, author, author_username, author_name,
                         total, random.randint(0, 3)),
                    ).lastrowid
                    save_reactions(con, message_id, split_reactions(total, topic))
                    continue
                views = int(subs * random.uniform(0.08, 0.3) * (1 - 2.718 ** (-age / 8)))
                boost = 1.7 if topic == "crypto" and age < 6 else 1.0
                reactions = int(views * random.uniform(0.006, 0.02) * boost)
                forwards = int(views * random.uniform(0.001, 0.006) * boost)
                replies = int(views * random.uniform(0.0, 0.002))
                row = con.execute(
                    "INSERT INTO messages (channel_id, msg_id, date, text, views, forwards, replies, reactions) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
                    (channel_id, msg_id, db.to_str(date), text, views, forwards, replies, reactions),
                ).fetchone()
                con.execute(
                    "INSERT INTO snapshots (message_id, taken_at, views, forwards, replies, reactions) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (row["id"], db.to_str(now), views, forwards, replies, reactions),
                )
                save_reactions(con, row["id"], split_reactions(reactions, topic))
    con.executemany("INSERT INTO custom_emoji (document_id, alt) VALUES (?, ?)", [("5001", "😂"), ("5002", "❤")])
    for child, parent in COMMENTS.items():
        con.execute("UPDATE channels SET parent_id = (SELECT id FROM channels WHERE username = ?) WHERE username = ?",
                    (parent, child))
    con.commit()

    def progress(stage, done=None, total=None):
        print(stage)

    analysis.run(con, progress)
    trends.run(con, progress)
    db.set_meta(con, "last_update", db.to_str(db.utcnow()))
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    print(f"Готово: {total} сообщений в {DEMO_DB}")
    print("Запуск интерфейса на этих данных: DB_PATH=data/demo.db python run.py")


if __name__ == "__main__":
    main()
