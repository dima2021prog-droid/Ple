import asyncio
import logging
from decimal import Decimal, InvalidOperation

from aiogram import Bot, Dispatcher, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.filters import StateFilter
from PlayerokAPI import Account
from PlayerokAPI.updater.events import EventType, MessageEvent
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage

from app.config import settings
from app.db import Database

logging.basicConfig(level=logging.INFO)
router = Router()
db = Database(settings.database_path)
playerok_account = None
pending_playerok_account = None
playerok_listener_task = None
autoreplies_enabled = True


async def start_playerok_listener(account: Account):
    """Запускает обработку новых сообщений Playerok."""
    global playerok_listener_task
    await account.get_me()  # Загружаем ID владельца для фильтрации собственных сообщений.
    if playerok_listener_task and not playerok_listener_task.done():
        return
    listener = account.listener(events=[EventType.NEW_MESSAGE])

    @listener.on(EventType.NEW_MESSAGE)
    async def on_playerok_message(event: MessageEvent):
        if not autoreplies_enabled or not event.message or not event.message.chat_id:
            return
        incoming = event.message
        if incoming.is_system or incoming.author_id == account.id:
            return
        text = (incoming.text or "").strip()
        if not text:
            return
        templates = await db.list_replies()
        normalized = text.casefold()
        for template in templates:
            if not template.get("enabled", 1):
                continue
            trigger = str(template.get("trigger", "")).strip().casefold()
            response = str(template.get("response", "")).strip()
            if trigger and response and trigger in normalized:
                await account.chats.send(incoming.chat_id, response, reply_to=incoming.id)
                logging.info("Auto-reply sent for trigger #%s", template["id"])
                break

    async def run_listener():
        try:
            logging.info("Playerok auto-reply listener starting")
            await listener.run()
        except asyncio.CancelledError:
            raise
        except Exception:
            logging.exception("Playerok message listener stopped")

    playerok_listener_task = asyncio.create_task(run_listener())


class PlayerokLogin(StatesGroup):
    waiting_email = State()
    waiting_email_code = State()
    waiting_2fa_code = State()

ADMIN_MENU = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="🎅 Автоответ"), KeyboardButton(text="🎁 Автовыдача и прайс")],
        [KeyboardButton(text="🦌 Автоподнятие товаров")],
        [KeyboardButton(text="💬 Сообщения"), KeyboardButton(text="🤝 Сделки")],
        [KeyboardButton(text="🛍 Товары"), KeyboardButton(text="📈 Статистика")],
        [KeyboardButton(text="❄️ Подписка"), KeyboardButton(text="💰 Вывод средств")],
        [KeyboardButton(text="📊 Профиль"), KeyboardButton(text="⚙️ Настройки")],
        [KeyboardButton(text="🎄 Пригласить друга"), KeyboardButton(text="🆘 Поддержка")],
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
        result = await db.stats()
        account_name = "подключён" if playerok_account is not None else "—"
        auto_status = "включён" if autoreplies_enabled else "выключен"
        reply_count = len(await db.list_replies())
        await message.answer(
            "🎄 **PlayerOK Helper** · панель управления ❄️\n\n"
            f"👤 Аккаунт: {account_name}\n"
            f"🤖 Автоответ: {auto_status} · шаблонов: {reply_count}\n"
            "💎 Подписка: не подключена\n\n"
            f"🛍 Товаров в базе: {result['products']}\n"
            f"📦 Позиций на складе: {result['stock']}\n"
            f"✅ Выдано: {result['delivered']}\n\n"
            "👇 Выберите нужный раздел в меню",
            reply_markup=ADMIN_MENU,
            parse_mode="Markdown",
        )
    else:
        await message.answer("Бот работает. Панель управления доступна только владельцу.")

@router.message(lambda message: message.text == "🔗 Подключить Playerok")
async def playerok_connect_info(message: Message, state: FSMContext):
    if not is_admin(message):
        return await deny(message)
    await state.set_state(PlayerokLogin.waiting_email)
    await message.answer(
        "Введи почту, привязанную к Playerok.\n"
        "Используется неофициальная библиотека, не одобренная Playerok; продолжай, только если принимаешь этот риск.\n"
        "Отправь /cancel для отмены."
    )


@router.message(Command("cancel"), StateFilter(PlayerokLogin))
async def cancel_playerok_login(message: Message, state: FSMContext):
    global pending_playerok_account
    if not is_admin(message):
        return await deny(message)
    if pending_playerok_account is not None:
        try:
            await pending_playerok_account.aclose()
        except Exception:
            pass
        pending_playerok_account = None
    await state.clear()
    await message.answer("Подключение отменено.")


@router.message(PlayerokLogin.waiting_email)
async def playerok_receive_email(message: Message, state: FSMContext):
    global pending_playerok_account
    if not is_admin(message):
        return await deny(message)
    email = (message.text or "").strip()
    if "@" not in email or len(email) > 254 or " " in email:
        return await message.answer("Похоже, это некорректная почта. Введи адрес ещё раз или /cancel.")
    account = Account()
    try:
        await account.auth_service.send_otp(email)
        pending_playerok_account = account
        await state.update_data(email=email)
        await state.set_state(PlayerokLogin.waiting_email_code)
        await message.answer("Запрос кода отправлен. Проверь почту Playerok и введи одноразовый код сюда. Код не сохраняется в базе и не выводится в логи.")
    except Exception:
        try:
            await account.aclose()
        except Exception:
            pass
        await state.clear()
        await message.answer("Не удалось запросить код. Возможно, Playerok отклонил запрос или потребовал дополнительную проверку. CAPTCHA и другие защиты не обходятся; попробуй позже.")


@router.message(PlayerokLogin.waiting_email_code)
async def playerok_receive_email_code(message: Message, state: FSMContext):
    global playerok_account, pending_playerok_account
    if not is_admin(message):
        return await deny(message)
    code = (message.text or "").strip()
    if not code or len(code) > 32 or len(code.split()) != 1:
        return await message.answer("Введи только одноразовый код из письма или /cancel.")
    data = await state.get_data()
    try:
        result = await pending_playerok_account.auth_service.confirm_otp(data["email"], code)
        if result.requires_two_factor:
            await state.update_data(otp_result=result)
            await state.set_state(PlayerokLogin.waiting_2fa_code)
            return await message.answer("Playerok запросил дополнительный код 2FA из приложения-аутентификатора. Введи его сюда или /cancel.")
        me = await pending_playerok_account.auth_service.me()
        playerok_account = pending_playerok_account
        pending_playerok_account = None
        await start_playerok_listener(playerok_account)
        await state.clear()
        await message.answer(f"Вход выполнен. Аккаунт Playerok: {me.username}.\nАвтоответы запущены. Сессия хранится только в памяти и исчезнет при перезапуске FadeHost.")
    except Exception:
        if pending_playerok_account is not None:
            try:
                await pending_playerok_account.aclose()
            except Exception:
                pass
        pending_playerok_account = None
        await state.clear()
        await message.answer("Не удалось подтвердить код. Проверь его и начни подключение заново.")


@router.message(PlayerokLogin.waiting_2fa_code)
async def playerok_receive_2fa_code(message: Message, state: FSMContext):
    global playerok_account, pending_playerok_account
    if not is_admin(message):
        return await deny(message)
    code = (message.text or "").strip()
    if not code or len(code) > 32 or len(code.split()) != 1:
        return await message.answer("Введи код из приложения-аутентификатора или /cancel.")
    data = await state.get_data()
    try:
        await pending_playerok_account.auth_service.confirm_second_factor(data["otp_result"], code)
        me = await pending_playerok_account.auth_service.me()
        playerok_account = pending_playerok_account
        pending_playerok_account = None
        await start_playerok_listener(playerok_account)
        await state.clear()
        await message.answer(f"Вход выполнен. Аккаунт Playerok: {me.username}.\nАвтоответы запущены. Сессия хранится только в памяти и исчезнет при перезапуске FadeHost.")
    except Exception:
        if pending_playerok_account is not None:
            try:
                await pending_playerok_account.aclose()
            except Exception:
                pass
        pending_playerok_account = None
        await state.clear()
        await message.answer("Не удалось подтвердить 2FA. Начни подключение заново.")


@router.message(lambda message: message.text == "🎅 Автоответ")
async def menu_autoreply(message: Message):
    if not is_admin(message):
        return await deny(message)
    count = len(await db.list_replies())
    status = "включён" if autoreplies_enabled else "выключен"
    await message.answer(
        f"🤖 Автоответ {status}.\nШаблонов: {count}\n\n"
        "Команды:\n/addreply ТРИГГЕР | ОТВЕТ\n/replies — список\n"
        "/autoreplies on — включить\n/autoreplies off — выключить"
    )


@router.message(lambda message: message.text == "🛍 Товары")
async def menu_products_button(message: Message):
    await products(message)


@router.message(lambda message: message.text == "📈 Статистика")
async def menu_stats_button(message: Message):
    await stats(message)


@router.message(lambda message: message.text == "⚙️ Настройки")
async def menu_settings_button(message: Message):
    if not is_admin(message):
        return await deny(message)
    await message.answer(
        "⚙️ Настройки\nПодключение Playerok: "
        + ("выполнено" if playerok_account is not None else "не выполнено")
        + "\nДля подключения нажми «🔗 Подключить Playerok»."
    )


@router.message(lambda message: message.text in {
    "🎁 Автовыдача и прайс", "🦌 Автоподнятие товаров", "💬 Сообщения",
    "🤝 Сделки", "❄️ Подписка", "💰 Вывод средств", "📊 Профиль",
    "🎄 Пригласить друга", "🆘 Поддержка"
})
async def menu_coming_soon(message: Message):
    if not is_admin(message):
        return await deny(message)
    await message.answer("Этот раздел пока не подключён. Сейчас доступны автоответ, товары и статистика.")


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
        "/delreply ID — удалить шаблон\n"
        "/autoreplies on|off — управление автоответами"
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
    if playerok_account is None:
        return await message.answer(
            "Playerok пока не подключён. Нажми «🔗 Подключить Playerok» и войди заново."
        )
    try:
        me = await playerok_account.get_me()
        page = await playerok_account.items.search(user_id=me.id, first=50)
        items = page.items
        if not items:
            return await message.answer("В твоём магазине Playerok пока не найдено товаров.")
        lines = ["🛍 ТОВАРЫ ИЗ PLAYEROK"]
        for item in items:
            status = getattr(item.status, "value", item.status) or "Неизвестно"
            status_names = {
                "APPROVED": "✅ Активен",
                "DRAFT": "📝 Черновик",
                "PENDING_MODERATION": "🕒 На модерации",
                "PENDING_APPROVAL": "🕒 Ожидает проверки",
                "PENDING_STATUS_PAYMENT": "💳 Ожидает оплаты продвижения",
                "DECLINED": "❌ Отклонён",
                "BLOCKED": "⛔ Заблокирован",
                "EXPIRED": "⌛ Истёк",
                "SOLD": "💰 Продан",
                "DISCONTINUED": "⏸ Снят с продажи",
                "REMOVED": "🗑 Удалён",
            }
            status_text = status_names.get(str(status), str(status))
            price = f"{item.price:g} ₽"
            lines.append(
                f"\n{item.name or 'Без названия'}\n"
                f"Цена: {price}\n"
                f"Статус: {status_text}\n"
                f"{item.url}"
            )
        if page.has_next_page:
            lines.append("\nПоказаны первые 50 товаров.")
        await message.answer("\n".join(lines), disable_web_page_preview=True)
    except Exception:
        logging.exception("Не удалось получить товары Playerok")
        await message.answer(
            "Не получилось загрузить товары из Playerok. Возможно, сессия истекла. "
            "Попробуй подключить аккаунт заново."
        )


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


@router.message(Command("autoreplies"))
async def autoreplies_command(message: Message):
    global autoreplies_enabled
    if not is_admin(message):
        return await deny(message)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) == 1 or parts[1].lower() == "status":
        status = "включены" if autoreplies_enabled else "выключены"
        return await message.answer(f"Автоответы {status}.\nВключить: /autoreplies on\nВыключить: /autoreplies off")
    value = parts[1].lower()
    if value == "on":
        autoreplies_enabled = True
        await message.answer("Автоответы включены.")
    elif value == "off":
        autoreplies_enabled = False
        await message.answer("Автоответы выключены.")
    else:
        await message.answer("Используй: /autoreplies on или /autoreplies off")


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
