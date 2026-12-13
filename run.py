"""Точка входа: веб-интерфейс и фоновое обновление данных."""
from app import config, db
from app.updater import Updater
from app.web import create_app

db.init()
updater = Updater()
updater.start()
app = create_app(updater)

if __name__ == "__main__":
    print(f"Интерфейс: http://{config.HOST}:{config.PORT}")
    app.run(host=config.HOST, port=config.PORT, debug=False, use_reloader=False, threaded=True)
