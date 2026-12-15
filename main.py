import asyncio
import logging
from decimal import Decimal, InvalidOperation

from aiogram import Bot, Dispatcher, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage

from app.config import settings
from app.db import Database

logging.basicConfig(level=logging.INFO)
router = Router()
db = Database(settings.database_path)

ADMIN_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="📦 Товары"), KeyboardButton(text="📊 Статистика")],
        [KeyboardButton(text="🔗 Подключить Playerok"), KeyboardButton(text="ℹ️ Помощь")],
    ],
    resize_keyboard=True,
)


class AddStock(StatesGroup):
    waiting_for_items = State()


def is_admin(message: Message) -> bool:
    return bool(message.from_user and message.from_user.id in settings.admin_ids)


async def deny(message: Message) -> None:
    await message.answer("Эта команда доступна только администратору.")


@router.message(CommandStart())
async def start(message: Message):
    if is_admin(message):
        await message.answer(
            "Привет! Это панель управления складом.\n\n"
            "/products — каталог\n"
            "/addproduct Название | Тип | Цена — добавить товар\n"
            "/addstock ID — добавить остатки\n"
            "/stats — статистика\n"
            "/addreply ТРИГГЕР | ТЕКСТ — шаблон ответа\n"
            "/replies — список шаблонов\n"
            "/delreply ID — удалить шаблон\n"
            "/help — помощь",
            reply_markup=ADMIN_MENU,
        )
    else:
        await message.answer("Бот работает. Панель управления доступна только владельцу.")


@router.message(lambda message: message.text == "🔗 Подключить Playerok")
async def playerok_connect_info(message: Message):
    if not is_admin(message):
        return await deny(message)
    await message.answer(
        "Подключение Playerok пока не завершено. В проекте ещё нет подтверждённого официального способа авторизации/API.\\n\\n"
        "Не отправляй сюда пароль, код из почты или Cookie. Как только будет подтверждён разрешённый способ подключения, "
        "добавим безопасную авторизацию и сохранение сессии. Сейчас аккаунт Playerok не подключён."
    )


@router.message(lambda message: message.text == "📦 Товары")
async def menu_products(message: Message):
    await products(message)


@router.message(lambda message: message.text == "📊 Статистика")
async def menu_stats(message: Message):
    await stats(message)


@router.message(lambda message: message.text == "ℹ️ Помощь")
async def menu_help(message: Message):
    await help_command(message)


@router.message(Command("help"))
async def help_command(message: Message):
    await message.answer(
        "Команды администратора:\n"
        "/addproduct Название | Тип | Цена\n"
        "Типы: account, key, file, service, other\n"
        "/addstock ID — начать добавление остатков, затем отправляй по одной позиции в сообщении.\n"
        "/done — закончить добавление\n"
        "/products — список товаров\n"
        "/stats — статистика\n"
        "/addreply ТРИГГЕР | ТЕКСТ — сохранить шаблон ответа (пока без отправки на Playerok)\n"
        "/replies — список шаблонов\n"
        "/delreply ID — удалить шаблон"
    )


@router.message(Command("addproduct"))
async def add_product(message: Message):
    if not is_admin(message):
        return await deny(message)
    raw = (message.text or "").partition(" ")[2]
    parts = [part.strip() for part in raw.split("|")]
    if len(parts) != 3 or not all(parts):
        return await message.answer("Формат: /addproduct Название | Тип | Цена")
    name, kind, price_raw = parts
    if kind not in {"account", "key", "file", "service", "other"}:
        return await message.answer("Тип должен быть: account, key, file, service или other.")
    try:
        price = Decimal(price_raw.replace(",", "."))
        if price < 0 or not price.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        return await message.answer("Цена должна быть неотрицательным числом, например 199 или 99.50.")
    product_id = await db.add_product(name, kind, str(price))
    await message.answer(f"Товар добавлен. ID: {product_id}\nДобавить остаток: /addstock {product_id}")


@router.message(Command("addstock"))
async def add_stock(message: Message, state: FSMContext):
    if not is_admin(message):
        return await deny(message)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        return await message.answer("Формат: /addstock ID")
    product_id = int(parts[1])
    product = await db.get_product(product_id)
    if not product:
        return await message.answer("Товар с таким ID не найден.")
    await state.set_state(AddStock.waiting_for_items)
    await state.update_data(product_id=product_id, added=0)
    await message.answer(
        f"Добавляем остатки для «{product['name']}».\n"
        "Отправляй каждую позицию отдельным сообщением.\n"
        "Команда /done завершит ввод. Не отправляй сюда секреты, если бот размещён в публичном чате."
    )


@router.message(Command("done"))
async def finish_stock(message: Message, state: FSMContext):
    if not is_admin(message):
        return await deny(message)
    data = await state.get_data()
    if not data.get("product_id"):
        return await message.answer("Сейчас нет активного добавления остатков.")
    await state.clear()
    await message.answer(f"Готово. Добавлено позиций: {data.get('added', 0)}.")


@router.message(AddStock.waiting_for_items)
async def receive_stock(message: Message, state: FSMContext):
    if not is_admin(message):
        return await deny(message)
    value = (message.text or "").strip()
    if not value:
        return await message.answer("Пришли текстовую позицию или /done.")
    if value.startswith("/"):
        return await message.answer("Для завершения используй /done.")
    data = await state.get_data()
    product_id = data.get("product_id")
    if not product_id:
        await state.clear()
        return await message.answer("Сессия добавления сброшена. Начни заново: /addstock ID")
    await db.add_stock(product_id, value)
    added = int(data.get("added", 0)) + 1
    await state.update_data(added=added)
    await message.answer(f"Добавлено: {added}. Продолжай или отправь /done.")


@router.message(Command("products"))
async def products(message: Message):
    if not is_admin(message):
        return await deny(message)
    rows = await db.list_products()
    if not rows:
        return await message.answer("Каталог пуст. Добавь товар командой /addproduct.")
    lines = ["Товары:"]
    for item in rows:
        lines.append(
            f"#{item['id']} {item['name']} — {item['price']} "
            f"[{item['kind']}] | остаток: {item['stock_count']}"
        )
    await message.answer("\n".join(lines))


@router.message(Command("addreply"))
async def add_reply(message: Message):
    if not is_admin(message):
        return await deny(message)
    raw = (message.text or "").partition(" ")[2]
    parts = [part.strip() for part in raw.split("|", 1)]
    if len(parts) != 2 or not all(parts):
        return await message.answer("Формат: /addreply ТРИГГЕР | ТЕКСТ ОТВЕТА")
    if len(parts[0]) > 100 or len(parts[1]) > 1500:
        return await message.answer("Триггер — до 100 символов, ответ — до 1500 символов.")
    reply_id = await db.add_reply(parts[0], parts[1])
    await message.answer(f"Шаблон сохранён. ID: {reply_id}.\nПока он хранится в панели и не отправляется на Playerok автоматически.")


@router.message(Command("replies"))
async def replies(message: Message):
    if not is_admin(message):
        return await deny(message)
    rows = await db.list_replies()
    if not rows:
        return await message.answer("Шаблонов пока нет. Добавь: /addreply ТРИГГЕР | ТЕКСТ")
    lines = ["Шаблоны ответов:"]
    for item in rows:
        preview = item["response"].replace("\n", " ")[:120]
        lines.append(f"#{item['id']} [{item['trigger']}] — {preview}")
    await message.answer("\n".join(lines))


@router.message(Command("delreply"))
async def delete_reply(message: Message):
    if not is_admin(message):
        return await deny(message)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        return await message.answer("Формат: /delreply ID")
    deleted = await db.delete_reply(int(parts[1]))
    await message.answer("Шаблон удалён." if deleted else "Шаблон с таким ID не найден.")


@router.message(Command("stats"))
async def stats(message: Message):
    if not is_admin(message):
        return await deny(message)
    result = await db.stats()
    await message.answer(
        f"Товаров: {result['products']}\n"
        f"Позиций в остатках: {result['stock']}\n"
        f"Выдано: {result['delivered']}"
    )


async def main():
    if not settings.bot_token:
        raise RuntimeError("Не задан BOT_TOKEN. Создай .env по образцу .env.example.")
    await db.initialize()
    bot = Bot(token=settings.bot_token)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    try:
        logging.info("Bot started")
        await dp.start_polling(bot)
    finally:
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
