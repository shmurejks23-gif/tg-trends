"""Сбор сообщений и метрик из Telegram через Telethon (клиент от имени пользователя).

Поддерживаются публичные каналы и группы (по @имени) и закрытые, в которых состоит аккаунт
(выбираются из списка чатов).
"""
import asyncio
import hashlib
import importlib.util
import json
import re
import threading
from datetime import timedelta

from . import config, db, fmt

USERNAME_RE = re.compile(r"[A-Za-z0-9_]{4,32}")
LINK_RE = re.compile(r"^(https?://)?(www\.)?(t|telegram)\.me/", re.I)

_lock = threading.Lock()


class CollectorError(Exception):
    """Сбор невозможен целиком (нет ключей, нет входа в Telegram, нет библиотеки)."""


class Busy(CollectorError):
    """Telegram-клиент уже занят фоновым обновлением."""


def normalize_username(raw):
    value = LINK_RE.sub("", raw.strip()).lstrip("@")
    if value.startswith("s/"):
        value = value[2:]
    value = value.split("/")[0].split("?")[0]
    return value.lower() if USERNAME_RE.fullmatch(value) else None


def private_key(tg_id):
    """Ключ закрытого источника в колонке username: «~» не встречается в настоящих именах."""
    return f"~{tg_id}"


def author_hash(sender_id):
    return hashlib.sha256(f"{config.USER_HASH_SALT}:{sender_id}".encode()).hexdigest()[:10]


def _check():
    if not config.TG_API_ID or not config.TG_API_HASH:
        raise CollectorError("Telegram не подключён: заполните TG_API_ID и TG_API_HASH в файле .env")
    if importlib.util.find_spec("telethon") is None:
        raise CollectorError("Не установлена библиотека telethon: pip install -r requirements.txt")


def collect(progress):
    """Собирает новые сообщения со всех активных источников. Возвращает число обработанных постов."""
    _check()
    with _lock:
        return asyncio.run(_with_client(_collect_all, progress))


def refresh_dialogs(timeout=5):
    """Перечитывает список каналов и групп, в которых состоит аккаунт."""
    _check()
    if not _lock.acquire(timeout=timeout):
        raise Busy("Сейчас идёт обновление данных. Обновите список чатов, когда оно закончится.")
    try:
        return asyncio.run(_with_client(_dialogs))
    finally:
        _lock.release()


async def _with_client(func, *args):
    from telethon import TelegramClient

    client = TelegramClient(config.TG_SESSION, config.TG_API_ID, config.TG_API_HASH)
    client.flood_sleep_threshold = 120
    await client.connect()
    con = db.connect()
    try:
        if not await client.is_user_authorized():
            raise CollectorError("Вход в Telegram не выполнен: запустите в терминале python login.py")
        return await func(client, con, *args)
    finally:
        con.close()
        await client.disconnect()


def _username(entity):
    if getattr(entity, "username", None):
        return entity.username
    for item in getattr(entity, "usernames", None) or []:
        if getattr(item, "active", True):
            return item.username
    return None


async def _dialogs(client, con):
    from telethon.tl.types import Channel, Chat

    now = db.to_str(db.utcnow())
    rows = []
    async for dialog in client.iter_dialogs():
        entity = dialog.entity
        if isinstance(entity, Channel):
            kind, peer = ("channel" if entity.broadcast else "group"), "channel"
        elif isinstance(entity, Chat) and not getattr(entity, "deactivated", False):
            kind, peer = "group", "chat"
        else:
            continue
        rows.append((entity.id, entity.title, _username(entity), kind, peer,
                     getattr(entity, "participants_count", None), now))
    con.execute("DELETE FROM dialogs")
    con.executemany(
        "INSERT INTO dialogs (tg_id, title, username, kind, peer, members, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    con.commit()
    return len(rows)


async def _collect_all(client, con, progress):
    progress("Обновление списка чатов")
    try:
        await _dialogs(client, con)
    except Exception:
        pass
    query = "SELECT * FROM channels WHERE active = 1 ORDER BY id"
    channels = con.execute(query).fetchall()
    done, total, i = set(), 0, 0
    while channels:
        for channel in channels:
            i += 1
            count = len(done) + len(channels)
            progress(f"Сбор: {fmt.source_name(channel)}, {i} из {count}", i - 1, count)
            error = None
            try:
                total += await _collect_channel(client, con, channel, progress, (i - 1, count))
            except Exception as exc:
                error = _explain(exc)
            con.execute("UPDATE channels SET error = ? WHERE id = ?", (error, channel["id"]))
            con.commit()
            done.add(channel["id"])
        channels = [c for c in con.execute(query).fetchall() if c["id"] not in done]
    progress("Названия кастомных реакций", i, i)
    try:
        await _resolve_custom_emoji(client, con)
    except Exception:
        pass
    progress("Сбор завершён", i, i)
    return total


def _add_comments_source(con, channel, entity, full):
    """Связанная с каналом группа обсуждения добавляется отдельным источником «комментарии»."""
    linked = getattr(full.full_chat, "linked_chat_id", None)
    if not linked or not config.COLLECT_COMMENTS:
        return
    if linked in json.loads(db.get_meta(con, "ignored_comments") or "[]"):
        return
    existing = con.execute("SELECT id, parent_id FROM channels WHERE tg_id = ?", (linked,)).fetchone()
    if existing:
        if existing["parent_id"] is None and existing["id"] != channel["id"]:
            con.execute("UPDATE channels SET parent_id = ? WHERE id = ?", (channel["id"], existing["id"]))
        return
    chat = next((c for c in getattr(full, "chats", []) if c.id == linked), None)
    username = _username(chat) if chat else None
    con.execute(
        "INSERT OR IGNORE INTO channels (username, tg_id, title, kind, private, peer, added_at, "
        "history_days, parent_id) VALUES (?, ?, ?, 'group', ?, 'channel', ?, ?, ?)",
        (username.lower() if username else private_key(linked), linked,
         getattr(chat, "title", None) or f"Обсуждение «{entity.title}»", 0 if username else 1,
         db.to_str(db.utcnow()), channel["history_days"] or config.HISTORY_DAYS, channel["id"]),
    )


def _explain(exc):
    from telethon import errors

    if isinstance(exc, errors.FloodWaitError):
        return f"Telegram ограничил частоту запросов, повтор через {exc.seconds} с"
    if isinstance(exc, (errors.ChannelPrivateError, errors.ChannelInvalidError)):
        return "Нет доступа: канал закрыт или аккаунт из него вышел"
    if isinstance(exc, (errors.UsernameNotOccupiedError, errors.UsernameInvalidError)):
        return "Канал с таким именем не найден"
    if isinstance(exc, ValueError):
        return str(exc) if str(exc).startswith("Это") else "Канал не найден или аккаунт в нём не состоит"
    return f"{type(exc).__name__}: {exc}"


async def _resolve(client, channel):
    if not channel["private"]:
        return await client.get_entity(channel["username"])
    from telethon.tl.types import PeerChannel, PeerChat

    peer = PeerChat(channel["tg_id"]) if channel["peer"] == "chat" else PeerChannel(channel["tg_id"])
    try:
        return await client.get_entity(peer)
    except ValueError:
        await client.get_dialogs()
        return await client.get_entity(peer)


async def _collect_channel(client, con, channel, progress, position):
    """Сначала новые посты (с последнего собранного или за REFRESH_HOURS), затем догрузка старых
    постов назад до глубины history_days. Флаг reread один раз перечитывает всю глубину."""
    from telethon.tl.functions.channels import GetFullChannelRequest

    entity = await _resolve(client, channel)
    if not hasattr(entity, "title"):
        raise ValueError("Это личный аккаунт, а не канал или группа")
    kind = "channel" if getattr(entity, "broadcast", False) else "group"

    subscribers = getattr(entity, "participants_count", None) or channel["subscribers"]
    try:
        full = await client(GetFullChannelRequest(entity))
        subscribers = full.full_chat.participants_count
        if kind == "channel":
            _add_comments_source(con, channel, entity, full)
    except Exception:
        pass

    skip_sender = None
    if channel["parent_id"]:
        skip_sender = con.execute("SELECT tg_id FROM channels WHERE id = ?", (channel["parent_id"],)).fetchone()[0]

    con.execute(
        "UPDATE channels SET tg_id = ?, title = ?, kind = ?, subscribers = ? WHERE id = ?",
        (entity.id, entity.title, kind, subscribers, channel["id"]),
    )

    now = db.utcnow()
    depth = channel["history_days"] or config.HISTORY_DAYS
    last_date = con.execute(
        "SELECT MAX(date) FROM messages WHERE channel_id = ?", (channel["id"],)
    ).fetchone()[0]
    since = now - timedelta(hours=config.REFRESH_HOURS)
    if last_date:
        since = min(since, db.from_str(last_date))
    if channel["reread"]:
        since = min(since, now - timedelta(days=depth))

    count = 0
    async for msg in client.iter_messages(entity, offset_date=since, reverse=True):
        count += _save(con, channel["id"], entity, kind, msg, now, skip_sender)
        if count % 200 == 0:
            con.commit()
            if channel["reread"]:
                progress(f"Перечитываем {fmt.source_name(channel)}: {count} постов", *position)
    con.execute("UPDATE channels SET collected_at = ?, reread = 0 WHERE id = ?",
                (db.to_str(now), channel["id"]))
    con.commit()

    if (channel["history_loaded"] or 0) < depth:
        target = now - timedelta(days=depth)
        first_id = con.execute(
            "SELECT MIN(msg_id) FROM messages WHERE channel_id = ?", (channel["id"],)
        ).fetchone()[0] or 0
        loaded = 0
        async for msg in client.iter_messages(entity, offset_id=first_id):
            if msg.date < target:
                break
            loaded += _save(con, channel["id"], entity, kind, msg, now, skip_sender)
            if loaded % 200 == 0:
                con.commit()
                progress(f"История {fmt.source_name(channel)}: загружено {loaded} старых постов", *position)
        con.execute("UPDATE channels SET history_loaded = ? WHERE id = ?", (depth, channel["id"]))
        con.commit()
        count += loaded
    return count


def _author(msg, entity, kind):
    """Хеш автора, его @username и отображаемое имя (только для групп)."""
    if kind != "group" or not msg.sender_id:
        return None, None, None
    from telethon.tl.types import Channel, User

    key = author_hash(msg.sender_id)
    sender = getattr(msg, "sender", None)
    if isinstance(sender, Channel):
        if sender.id == entity.id:
            return key, None, fmt.ANONYMOUS
        return key, _username(sender), sender.title
    if isinstance(sender, User):
        if sender.deleted:
            return key, None, fmt.DELETED
        name = " ".join(p for p in (sender.first_name, sender.last_name) if p) or None
        return key, _username(sender), name
    return key, None, None


def _save(con, channel_id, entity, kind, msg, now, skip_sender=None):
    """Сохраняет пост и снимок его метрик. Возвращает 1, если пост сохранён, и 0 для постов без текста
    и для копий постов канала в его группе обсуждения."""
    text = (msg.message or "").strip()
    if not text:
        return 0
    sender = getattr(msg, "sender", None)
    if skip_sender and getattr(sender, "id", None) == skip_sender and getattr(sender, "broadcast", False):
        return 0
    reactions, detail = _reactions(msg)
    author, username, name = _author(msg, entity, kind)
    replies = msg.replies.replies if msg.replies else None
    row = con.execute(
        """
        INSERT INTO messages (channel_id, msg_id, date, text, author, author_username, author_name,
                              views, forwards, replies, reactions, reactions_detail)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (channel_id, msg_id) DO UPDATE SET
            clean_text = CASE WHEN messages.text = excluded.text THEN messages.clean_text END,
            text = excluded.text,
            author = COALESCE(excluded.author, messages.author),
            author_username = COALESCE(excluded.author_username, messages.author_username),
            author_name = COALESCE(excluded.author_name, messages.author_name),
            views = excluded.views,
            forwards = excluded.forwards,
            replies = excluded.replies,
            reactions = excluded.reactions,
            reactions_detail = excluded.reactions_detail
        RETURNING id
        """,
        (channel_id, msg.id, db.to_str(msg.date), text, author, username, name, msg.views,
         msg.forwards, replies, reactions, detail),
    ).fetchone()
    con.execute(
        "INSERT INTO snapshots (message_id, taken_at, views, forwards, replies, reactions) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (row["id"], db.to_str(now), msg.views, msg.forwards, replies, reactions),
    )
    con.execute("DELETE FROM message_reactions WHERE message_id = ?", (row["id"],))
    if detail:
        con.executemany(
            "INSERT INTO message_reactions (message_id, reaction, cnt) VALUES (?, ?, ?)",
            [(row["id"], key, count) for key, count in json.loads(detail).items()],
        )
    return 1


def _reactions(msg):
    """Реакции по типам: эмодзи, «custom:<id>» для кастомных и «paid» для платных (звёзды)."""
    data = getattr(msg, "reactions", None)
    if not data or not data.results:
        return 0, None
    detail = {}
    for item in data.results:
        reaction = item.reaction
        key = getattr(reaction, "emoticon", None)
        if key is None:
            document_id = getattr(reaction, "document_id", None)
            key = f"custom:{document_id}" if document_id else "paid"
        detail[key] = detail.get(key, 0) + item.count
    return sum(detail.values()), json.dumps(detail, ensure_ascii=False)


async def _resolve_custom_emoji(client, con):
    """Для кастомных реакций запрашивает базовый эмодзи (alt), чтобы назвать их словами."""
    from telethon.tl.functions.messages import GetCustomEmojiDocumentsRequest

    ids = [r[0][7:] for r in con.execute(
        "SELECT DISTINCT reaction FROM message_reactions WHERE reaction LIKE 'custom:%' "
        "AND substr(reaction, 8) NOT IN (SELECT document_id FROM custom_emoji)"
    )]
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        documents = await client(GetCustomEmojiDocumentsRequest(document_id=[int(x) for x in chunk]))
        found = {}
        for doc in documents:
            for attr in getattr(doc, "attributes", []):
                if getattr(attr, "alt", None):
                    found[str(doc.id)] = attr.alt
        con.executemany("INSERT OR REPLACE INTO custom_emoji (document_id, alt) VALUES (?, ?)",
                        [(x, found.get(x)) for x in chunk])
        con.commit()
