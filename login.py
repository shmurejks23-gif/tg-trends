"""Однократный вход в Telegram. Создаёт файл сессии data/telegram.session."""
import asyncio

from telethon import TelegramClient

from app import config


async def main():
    if not config.TG_API_ID or not config.TG_API_HASH:
        print("Заполните TG_API_ID и TG_API_HASH в файле .env (ключи выдаются на my.telegram.org)")
        return
    client = TelegramClient(config.TG_SESSION, config.TG_API_ID, config.TG_API_HASH)
    await client.start()
    me = await client.get_me()
    print(f"Вход выполнен: {me.first_name}. Теперь запустите приложение: python run.py")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
