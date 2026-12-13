"""Веб-интерфейс на Flask: страницы, кнопка обновления, экспорт."""
import json
import re

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template, request,
                   url_for)

from . import collector, config, db, fmt, llm, reports
from . import topics as topics_module
from .topics import OTHER

NAV = [
    ("overview", "Обзор"),
    ("trends_page", "Тренды"),
    ("topics_page", "Темы"),
    ("keywords_page", "Слова и фразы"),
    ("audience_page", "Аудитория"),
    ("channels_page", "Каналы"),
]


def create_app(updater):
    app = Flask(__name__)
    app.secret_key = config.SECRET_KEY
    app.jinja_env.globals.update(
        num=fmt.num, pct=fmt.signed_pct, plural=fmt.plural, when=fmt.when, day=fmt.day, short_date=fmt.short_date,
        PERIODS=fmt.PERIODS, period_text=fmt.period_text, NAV=NAV, config=config,
        STATUS_RU=reports.STATUS_RU, source_text=source_text,
        HISTORY_OPTIONS=fmt.HISTORY_OPTIONS, history_text=fmt.history_text,
        author_label=fmt.author_label, source_name=fmt.source_name, source_handle=fmt.source_handle,
        source_url=fmt.source_url, post_url=fmt.post_url, source_kind=fmt.source_kind, OTHER=OTHER,
        TOPIC_SOURCE=reports.TOPIC_SOURCE, u=link,
    )

    @app.before_request
    def open_db():
        g.con = db.connect()
        try:
            g.days = int(request.args.get("days", 7))
        except ValueError:
            g.days = 7
        if g.days not in dict(fmt.PERIODS):
            g.days = 7
        g.src = reports.parse_source(g.con, request.args.get("source"))

    @app.teardown_request
    def close_db(exc):
        con = g.pop("con", None)
        if con is not None:
            con.close()

    @app.context_processor
    def common():
        return {"days": g.days, "src": g.src, "src_param": src_param(), "status": status_payload(updater),
                "same_page": same_page, "source_options": reports.source_options(g.con),
                "source_label": reports.source_label(g.con, g.src)}

    @app.get("/")
    def overview():
        topics = [t for t in reports.topic_stats(g.con, g.days, g.src) if t["topic"] != OTHER]
        rising = [t["name"] for t in reports.trends_for(g.con, g.src, kind="topic") if t["status"] == "rise"]
        return render_template(
            "overview.html", title="Обзор", show_period=True,
            totals=reports.totals(g.con, g.days, g.src), topics=topics[:8], rising=rising,
            keywords=reports.keyword_stats(g.con, g.days, g.src, limit=12),
            timeline=reports.timeline(g.con, g.days, g.src),
            reactions=reports.reaction_stats(g.con, g.days, g.src)[:8],
            summary=db.get_meta(g.con, "summary") if g.src == "all" else None,
            summary_source=db.get_meta(g.con, "summary_source"),
        )

    @app.get("/trends")
    def trends_page():
        kind = "keyword" if request.args.get("kind") == "keyword" else "topic"
        return render_template(
            "trends.html", title="Тренды", kind=kind, show_source=True,
            trends=reports.trends_for(g.con, g.src, kind=kind),
            computed_at=db.get_meta(g.con, "trends_at"),
        )

    @app.get("/topics")
    def topics_page():
        stats = reports.topic_stats(g.con, g.days, g.src)
        stats.sort(key=lambda t: t["topic"] == OTHER)
        return render_template(
            "topics.html", title="Темы", show_period=True,
            topics=stats, totals=reports.totals(g.con, g.days, g.src),
            clusters=reports.clusters(g.con, g.src), classifier=reports.classifier(g.con),
        )

    @app.get("/topics/<path:name>")
    def topic_page(name):
        stats = next((t for t in reports.topic_stats(g.con, g.days, g.src) if t["topic"] == name), None)
        trend = next(iter(reports.trends_for(g.con, g.src, kind="topic", name=name)), None)
        if stats is None and trend is None and name not in topics_module.load():
            abort(404)
        order, page = list_params()
        rows, total = reports.messages(g.con, g.days, g.src, topic=name, order=order,
                                       limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
        return render_template(
            "topic.html", title=name, show_period=True, name=name, stats=stats, trend=trend,
            timeline=reports.timeline(g.con, g.days, g.src, topic=name),
            keywords=reports.keyword_stats(g.con, g.days, g.src, limit=15, topic=name),
            channels=reports.topic_channels(g.con, g.days, name, g.src),
            reactions=reports.reaction_stats(g.con, g.days, g.src, topic=name)[:10],
            rows=rows, total=total, page=page, order=order, pages=max(1, -(-total // PAGE_SIZE)),
        )

    @app.get("/keywords")
    def keywords_page():
        try:
            n = int(request.args.get("n", 0))
        except ValueError:
            n = 0
        n = n if n in (1, 2, 3) else 0
        return render_template(
            "keywords.html", title="Слова и фразы", show_period=True, n=n,
            keywords=reports.keyword_stats(g.con, g.days, g.src, n=n or None, limit=100),
            hidden=reports.hidden_list(g.con),
        )

    @app.post("/keywords/hide")
    def keyword_hide():
        phrase = " ".join(request.form.get("phrase", "").lower().split())
        if phrase:
            g.con.execute("INSERT OR IGNORE INTO hidden_words (phrase, added_at) VALUES (?, ?)",
                          (phrase, db.to_str(db.utcnow())))
            g.con.commit()
            scope = "и все фразы с ним" if " " not in phrase else ""
            flash(f"«{phrase}» скрыто {scope}. Вернуть можно внизу страницы «Слова и фразы».".replace("  ", " "))
        return redirect(safe_back(url_for("keywords_page")))

    @app.post("/keywords/unhide")
    def keyword_unhide():
        phrase = request.form.get("phrase", "")
        g.con.execute("DELETE FROM hidden_words WHERE phrase = ?", (phrase,))
        g.con.commit()
        flash(f"«{phrase}» снова показывается. В трендах и автоматических темах оно появится после обновления данных.")
        return redirect(safe_back(url_for("keywords_page")))

    @app.get("/audience")
    def audience_page():
        topics = [t for t in reports.topic_stats(g.con, g.days, g.src)
                  if t["er"] is not None and t["posts"] >= 5 and t["topic"] != OTHER]
        topics.sort(key=lambda t: t["er"], reverse=True)
        return render_template(
            "audience.html", title="Аудитория", show_period=True,
            hours=reports.by_hour(g.con, g.days, g.src), topics=topics,
            reactions=reports.reaction_stats(g.con, g.days, g.src),
            profiles=reports.profiles(g.con, g.days, g.src, limit=100),
        )

    @app.get("/users/<author>")
    def user_page(author):
        profile = next(iter(reports.profiles(g.con, g.days, g.src, author=author)), None)
        if profile is None:
            everywhere = next(iter(reports.profiles(g.con, 3650, "all", author=author)), None)
            if everywhere is None:
                abort(404)
        order, page = list_params()
        rows, total = reports.messages(g.con, g.days, g.src, author=author, order=order,
                                       limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE)
        names = reports._names(g.con, [author]).get(author, (None, None))
        return render_template(
            "user.html", title=fmt.author_label(*names), show_period=True, author=author,
            label=fmt.author_label(*names), username=names[0], name=names[1], profile=profile,
            timeline=reports.timeline(g.con, g.days, g.src, author=author),
            reactions=reports.reaction_stats(g.con, g.days, g.src, author=author)[:10],
            rows=rows, total=total, page=page, order=order, pages=max(1, -(-total // PAGE_SIZE)),
        )

    @app.get("/api/chart/timeline")
    def api_timeline():
        src = reports.parse_source(g.con, request.args.get("source"))
        return jsonify(reports.timeline(g.con, g.days, src, topic=request.args.get("topic") or None,
                                        author=request.args.get("author") or None))

    @app.get("/api/chart/hours")
    def api_hours():
        src = reports.parse_source(g.con, request.args.get("source"))
        data = reports.by_hour(g.con, g.days, src)
        metric = "er" if request.args.get("metric") == "er" else "posts"
        return jsonify({"labels": data["labels"], "values": data[metric]})

    @app.get("/channels")
    def channels_page():
        return render_template("channels.html", title="Каналы", channels=reports.channels(g.con),
                               depth=history_depth(g.con))

    @app.get("/channels/mine")
    def my_chats():
        dialogs = g.con.execute(
            """
            SELECT d.*, c.id AS added
            FROM dialogs d
            LEFT JOIN channels c ON c.tg_id = d.tg_id OR (d.username IS NOT NULL AND c.username = lower(d.username))
            ORDER BY d.username IS NOT NULL, d.kind, d.title COLLATE NOCASE
            """
        ).fetchall()
        updated = g.con.execute("SELECT MAX(updated_at) FROM dialogs").fetchone()[0]
        return render_template("mine.html", title="Мои чаты", dialogs=dialogs, updated=updated)

    @app.post("/channels/mine/refresh")
    def my_chats_refresh():
        try:
            n = collector.refresh_dialogs()
            flash(f"Список обновлён: {n} {fmt.plural(n, 'канал или группа', 'канала или группы', 'каналов или групп')}.")
        except collector.CollectorError as exc:
            flash(str(exc))
        except Exception as exc:
            flash(f"Не удалось получить список чатов: {type(exc).__name__}: {exc}")
        return redirect(url_for("my_chats"))

    @app.post("/channels/mine/add")
    def my_chats_add():
        ids = [int(v) for v in request.form.getlist("tg_id") if v.lstrip("-").isdigit()]
        if not ids:
            flash("Отметьте хотя бы один чат.")
            return redirect(url_for("my_chats"))
        marks = ",".join("?" * len(ids))
        dialogs = g.con.execute(f"SELECT * FROM dialogs WHERE tg_id IN ({marks})", ids).fetchall()
        now, depth, added = db.to_str(db.utcnow()), history_depth(g.con), 0
        for d in dialogs:
            private = 0 if d["username"] else 1
            key = d["username"].lower() if d["username"] else collector.private_key(d["tg_id"])
            cur = g.con.execute(
                "INSERT OR IGNORE INTO channels (username, tg_id, title, kind, private, peer, added_at, history_days) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (key, d["tg_id"], d["title"], d["kind"], private, d["peer"], now, depth),
            )
            added += cur.rowcount
        g.con.commit()
        if added:
            flash(f"Добавлено источников: {added}. Сбор запущен, посты появятся после обновления.")
            updater.trigger()
        else:
            flash("Выбранные чаты уже есть в списке.")
        return redirect(url_for("channels_page"))

    @app.post("/channels/history")
    def channel_history():
        try:
            depth = int(request.form.get("days", 0))
        except ValueError:
            depth = 0
        if depth not in dict(fmt.HISTORY_OPTIONS):
            abort(400)
        db.set_meta(g.con, "history_days", str(depth))
        cur = g.con.execute(
            "UPDATE channels SET history_days = ? WHERE active = 1 AND COALESCE(history_loaded, 0) < ?",
            (depth, depth),
        )
        g.con.commit()
        if cur.rowcount:
            flash(f"Догружаем посты за {fmt.history_text(depth)} для "
                  f"{cur.rowcount} {fmt.plural(cur.rowcount, 'источника', 'источников', 'источников')}. "
                  "Ход загрузки виден в левой колонке.")
            updater.trigger()
        else:
            flash(f"История за {fmt.history_text(depth)} уже загружена для всех активных источников.")
        return redirect(url_for("channels_page"))

    @app.post("/channels/add")
    def channel_add():
        raw = [p for p in re.split(r"[\s,;]+", request.form.get("usernames", "")) if p]
        added, skipped, bad = [], [], []
        for item in raw:
            username = collector.normalize_username(item)
            if not username:
                bad.append(item)
                continue
            cur = g.con.execute(
                "INSERT OR IGNORE INTO channels (username, added_at, history_days) VALUES (?, ?, ?)",
                (username, db.to_str(db.utcnow()), history_depth(g.con)),
            )
            (added if cur.rowcount else skipped).append(f"@{username}")
        g.con.commit()
        if added:
            flash(f"Добавлено: {', '.join(added)}. Сбор запущен, посты появятся после обновления.")
            updater.trigger()
        if skipped:
            flash(f"Уже в списке: {', '.join(skipped)}.")
        if bad:
            flash(f"Не удалось распознать: {', '.join(bad)}. Укажите @имя или ссылку вида https://t.me/имя.")
        return redirect(url_for("channels_page"))

    @app.post("/channels/<int:channel_id>/toggle")
    def channel_toggle(channel_id):
        g.con.execute("UPDATE channels SET active = 1 - active WHERE id = ?", (channel_id,))
        g.con.commit()
        return redirect(url_for("channels_page"))

    @app.post("/channels/<int:channel_id>/delete")
    def channel_delete(channel_id):
        row = g.con.execute("SELECT * FROM channels WHERE id = ?", (channel_id,)).fetchone()
        if row and row["parent_id"] and row["tg_id"]:
            ignored = set(json.loads(db.get_meta(g.con, "ignored_comments") or "[]")) | {row["tg_id"]}
            db.set_meta(g.con, "ignored_comments", json.dumps(sorted(ignored)))
        g.con.execute("DELETE FROM channels WHERE id = ?", (channel_id,))
        g.con.commit()
        if row:
            flash(f"Источник «{fmt.source_name(row)}» удалён вместе с собранными постами.")
        return redirect(url_for("channels_page"))

    @app.post("/api/update")
    def api_update():
        started = updater.trigger()
        payload = status_payload(updater)
        payload["running"] = payload["running"] or started
        return jsonify({"started": started, **payload})

    @app.get("/api/status")
    def api_status():
        return jsonify(status_payload(updater))

    @app.get("/export/<name>.csv")
    def export_csv(name):
        if name not in reports.EXPORTS:
            abort(404)
        topic = request.args.get("topic") or None
        author = request.args.get("author") or None
        df = reports.frame(g.con, name, g.days, g.src, topic=topic, author=author)
        suffix = "_topic" if topic else "_user" if author else ""
        return Response(reports.to_csv(df), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}{suffix}_{g.days}d.csv"})

    @app.get("/export/report.xlsx")
    def export_xlsx():
        data = reports.to_xlsx(g.con, g.days, g.src)
        return Response(
            data, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename=report_{g.days}d.xlsx"},
        )

    return app


PAGE_SIZE = 50


def safe_back(default):
    """Возврат на страницу, с которой нажали кнопку; только внутренние адреса."""
    back = request.form.get("back") or ""
    return back if back.startswith("/") and not back.startswith("//") else default


def list_params():
    order = "views" if request.args.get("order") == "views" else "new"
    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    return order, page


def src_param():
    return None if g.src == "all" else str(g.src)


def link(endpoint, **values):
    """url_for, сохраняющий выбранные период и источник."""
    values.setdefault("days", g.days)
    if src_param():
        values.setdefault("source", src_param())
    return url_for(endpoint, **values)


def history_depth(con):
    """Глубина истории для новых каналов: последняя выбранная на странице «Каналы»."""
    value = db.get_meta(con, "history_days")
    return int(value) if value else config.HISTORY_DAYS


def same_page(**changes):
    """Ссылка на текущую страницу с изменёнными параметрами (период, фильтр)."""
    args = request.args.to_dict() | {k: v for k, v in changes.items() if v is not None}
    for key in [k for k, v in changes.items() if v is None]:
        args.pop(key, None)
    return url_for(request.endpoint, **(request.view_args or {}), **args)


def status_payload(updater):
    s = dict(updater.state)
    s["finished_text"] = fmt.when(s["finished_at"]) if s["finished_at"] else None
    s["next_text"] = f"в {fmt.local(s['next_at']):%H:%M}" if s["next_at"] else None
    s["interval_min"] = config.UPDATE_INTERVAL_MIN
    return s


def source_text(source):
    if not source:
        return ""
    if source == llm.TEMPLATE:
        return "Текст собран по шаблону из рассчитанных показателей"
    return f"Текст сформулирован языковой моделью {source} по рассчитанным показателям"
