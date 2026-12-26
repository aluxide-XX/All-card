import asyncio
import logging
import os
import random
from datetime import datetime, timezone, timedelta
from html import escape
from typing import Optional

import aiosqlite
from aiogram import Bot, Dispatcher, F
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton
)
from aiogram.client.default import DefaultBotProperties
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("9165699903:AAGe7nwqjFpwAU9ok8EWTN4cIHkgs_P3tG8").strip()
DB_PATH = os.getenv("DB_PATH", "all_card.sqlite3")
ADMIN_IDS = {
    int(x.strip()) for x in os.getenv(
        "ADMIN_IDS", "7970062874,8427700392"
    ).split(",") if x.strip().isdigit()
}

RARITIES = [
    ("common", "Обычная"),
    ("rare", "Редкая"),
    ("super_rare", "Сверхредкая"),
    ("epic", "Эпик"),
    ("mythic", "Мифическая"),
    ("legendary", "Легендарная"),
]
RARITY_LABEL = dict(RARITIES)
DEFAULT_WEIGHTS = {
    "common": 50, "rare": 30, "super_rare": 15,
    "epic": 7, "mythic": 5, "legendary": 2,
}
RARE_ANNOUNCE = {"rare", "super_rare", "epic", "mythic", "legendary"}

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("all-card")


class AddCard(StatesGroup):
    kind = State()
    photo = State()
    title = State()
    description = State()
    rarity = State()
    exclusive_for = State()


class EditCard(StatesGroup):
    choose_field = State()
    value = State()


class SetWeights(StatesGroup):
    value = State()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def admin_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="➕ Добавить карту"), KeyboardButton(text="🗂 Управление картами")],
            [KeyboardButton(text="⏱ Кулдаун"), KeyboardButton(text="🎲 Шансы редкости")],
            [KeyboardButton(text="📊 Статистика")],
        ],
        resize_keyboard=True
    )


def rarity_keyboard(prefix: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=label, callback_data=f"{prefix}:{key}")]
        for key, label in RARITIES
    ])


def cooldown_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{m} минут", callback_data=f"cooldown:{m}")]
        for m in (5, 10, 20, 30)
    ])


def add_kind_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🃏 Обычная игровая карта", callback_data="addkind:normal")],
        [InlineKeyboardButton(text="🏆 Эксклюзивная награда за коллекцию", callback_data="addkind:exclusive")],
    ])


def edit_field_keyboard(card_id: int):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Изменить название", callback_data=f"edit:{card_id}:title")],
        [InlineKeyboardButton(text="Изменить описание", callback_data=f"edit:{card_id}:description")],
        [InlineKeyboardButton(text="Изменить фото", callback_data=f"edit:{card_id}:photo")],
        [InlineKeyboardButton(text="Изменить редкость / условие", callback_data=f"edit:{card_id}:rarity")],
        [InlineKeyboardButton(text="🗑 Удалить карту", callback_data=f"delete:{card_id}")],
    ])


async def db_one(sql, args=()):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(sql, args)
        row = await cur.fetchone()
        await cur.close()
        return row


async def db_all(sql, args=()):
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute(sql, args)
        rows = await cur.fetchall()
        await cur.close()
        return rows


async def db_exec(sql, args=()):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(sql, args)
        await db.commit()


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            last_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cards (
            card_id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            photo_file_id TEXT NOT NULL,
            rarity TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'normal',
            exclusive_for TEXT,
            active INTEGER NOT NULL DEFAULT 1,
            created_by INTEGER,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS inventory (
            user_id INTEGER NOT NULL,
            card_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(user_id, card_id)
        );
        CREATE TABLE IF NOT EXISTS drops (
            user_id INTEGER PRIMARY KEY,
            last_drop TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS awards (
            user_id INTEGER NOT NULL,
            rarity TEXT NOT NULL,
            card_id INTEGER NOT NULL,
            awarded_at TEXT NOT NULL,
            PRIMARY KEY(user_id, rarity)
        );
        CREATE TABLE IF NOT EXISTS trades (
            trade_id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user INTEGER NOT NULL,
            to_user INTEGER NOT NULL,
            card_id INTEGER NOT NULL,
            requested_card_id INTEGER,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_users_username ON users(username);
        CREATE INDEX IF NOT EXISTS idx_inventory_user ON inventory(user_id);
        """)
        # Migrate databases created by the first ALL CARD draft.
        cols = await (await db.execute("PRAGMA table_info(cards)")).fetchall()
        names = {c[1] for c in cols}
        if "kind" not in names:
            await db.execute("ALTER TABLE cards ADD COLUMN kind TEXT NOT NULL DEFAULT 'normal'")
        if "exclusive_for" not in names:
            await db.execute("ALTER TABLE cards ADD COLUMN exclusive_for TEXT")
        trade_cols = await (await db.execute("PRAGMA table_info(trades)")).fetchall()
        trade_names = {c[1] for c in trade_cols}
        if "requested_card_id" not in trade_names:
            await db.execute("ALTER TABLE trades ADD COLUMN requested_card_id INTEGER")
        for key, value in [("cooldown_minutes", "10")]:
            await db.execute(
                "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (key, value)
            )
        for rarity, weight in DEFAULT_WEIGHTS.items():
            await db.execute(
                "INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)",
                (f"weight_{rarity}", str(weight))
            )
        await db.commit()


async def remember_user(user):
    if user is None:
        return
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO users(user_id,username,first_name,last_seen)
            VALUES(?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                first_name=excluded.first_name,
                last_seen=excluded.last_seen
        """, (
            user.id, user.username, user.first_name or "",
            datetime.now(timezone.utc).isoformat()
        ))
        await db.commit()


async def get_setting(key, default):
    row = await db_one("SELECT value FROM settings WHERE key=?", (key,))
    return row[0] if row else default


async def set_setting(key, value):
    await db_exec("""
        INSERT INTO settings(key,value) VALUES(?,?)
        ON CONFLICT(key) DO UPDATE SET value=excluded.value
    """, (key, str(value)))


async def get_weights():
    weights = {}
    for key, _ in RARITIES:
        try:
            weights[key] = max(0.0, float(await get_setting(
                f"weight_{key}", str(DEFAULT_WEIGHTS[key])
            )))
        except ValueError:
            weights[key] = float(DEFAULT_WEIGHTS[key])
    return weights


async def choose_card_and_record_drop(user_id: int):
    """Atomically checks global cooldown, chooses a card and records the drop."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute(
            "SELECT last_drop FROM drops WHERE user_id=?", (user_id,)
        )
        last_row = await cur.fetchone()
        cooldown = int((await (await db.execute(
            "SELECT value FROM settings WHERE key='cooldown_minutes'"
        )).fetchone())[0])
        now = datetime.now(timezone.utc)
        if last_row:
            last = datetime.fromisoformat(last_row[0])
            remaining = int((last + timedelta(minutes=cooldown) - now).total_seconds())
            if remaining > 0:
                await db.rollback()
                return None, remaining, None

        cur = await db.execute("""
            SELECT card_id,title,description,photo_file_id,rarity
            FROM cards WHERE active=1 AND kind='normal'
        """)
        cards = await cur.fetchall()
        if not cards:
            await db.rollback()
            return None, 0, "empty"

        weights = {}
        for rarity, _ in RARITIES:
            cur = await db.execute(
                "SELECT value FROM settings WHERE key=?", (f"weight_{rarity}",)
            )
            row = await cur.fetchone()
            try:
                weights[rarity] = max(0.0, float(row[0])) if row else float(DEFAULT_WEIGHTS[rarity])
            except (ValueError, TypeError):
                weights[rarity] = float(DEFAULT_WEIGHTS[rarity])

        by_rarity = {
            rarity: [c for c in cards if c[4] == rarity]
            for rarity, _ in RARITIES
        }
        available = [
            (rarity, weights[rarity])
            for rarity, _ in RARITIES
            if by_rarity[rarity] and weights[rarity] > 0
        ]
        if not available:
            available = [
                (rarity, 1.0) for rarity, _ in RARITIES if by_rarity[rarity]
            ]
        chosen_rarity = random.choices(
            [x[0] for x in available], weights=[x[1] for x in available], k=1
        )[0]
        card = random.choice(by_rarity[chosen_rarity])

        await db.execute("""
            INSERT INTO drops(user_id,last_drop) VALUES(?,?)
            ON CONFLICT(user_id) DO UPDATE SET last_drop=excluded.last_drop
        """, (user_id, now.isoformat()))
        await db.execute("""
            INSERT INTO inventory(user_id,card_id,quantity) VALUES(?,?,1)
            ON CONFLICT(user_id,card_id) DO UPDATE SET quantity=quantity+1
        """, (user_id, card[0]))
        await db.commit()
        return card, 0, None


async def check_collection_rewards(user_id: int):
    """Give configured exclusive card once when every active normal card of a rarity is owned."""
    awarded = []
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        for rarity, label in RARITIES:
            cur = await db.execute("""
                SELECT card_id FROM cards
                WHERE active=1 AND kind='normal' AND rarity=?
            """, (rarity,))
            rarity_cards = [r[0] for r in await cur.fetchall()]
            if not rarity_cards:
                continue
            cur = await db.execute(
                "SELECT card_id FROM inventory WHERE user_id=? AND quantity>0",
                (user_id,)
            )
            owned = {r[0] for r in await cur.fetchall()}
            if not all(cid in owned for cid in rarity_cards):
                continue
            cur = await db.execute(
                "SELECT 1 FROM awards WHERE user_id=? AND rarity=?",
                (user_id, rarity)
            )
            if await cur.fetchone():
                continue
            cur = await db.execute("""
                SELECT card_id,title FROM cards
                WHERE active=1 AND kind='exclusive' AND exclusive_for=?
                ORDER BY card_id LIMIT 1
            """, (rarity,))
            reward = await cur.fetchone()
            if not reward:
                continue
            reward_id, reward_title = reward
            await db.execute("""
                INSERT INTO inventory(user_id,card_id,quantity) VALUES(?,?,1)
                ON CONFLICT(user_id,card_id) DO UPDATE SET quantity=quantity+1
            """, (user_id, reward_id))
            await db.execute(
                "INSERT INTO awards(user_id,rarity,card_id,awarded_at) VALUES(?,?,?,?)",
                (user_id, rarity, reward_id, datetime.now(timezone.utc).isoformat())
            )
            awarded.append((label, reward_id, reward_title))
        await db.commit()
    return awarded


async def display_name(user_id: int):
    row = await db_one("SELECT username,first_name FROM users WHERE user_id=?", (user_id,))
    if not row:
        return f"ID {user_id}"
    username, first = row
    return f"@{escape(username)}" if username else escape(first or str(user_id))


async def collection_text(user_id: int):
    rows = await db_all("""
        SELECT c.card_id,c.title,c.rarity,c.kind,i.quantity
        FROM inventory i JOIN cards c ON c.card_id=i.card_id
        WHERE i.user_id=? AND i.quantity>0 AND c.active=1
        ORDER BY c.kind,c.rarity,c.card_id
    """, (user_id,))
    if not rows:
        return "Коллекция пока пуста. Используй /drop в группе, чтобы получить первую карту."
    lines = ["<b>🗃 Коллекция</b>"]
    for rarity, label in RARITIES:
        group = [r for r in rows if r[2] == rarity and r[3] == "normal"]
        if group:
            lines.append(f"\n<b>{label}</b>")
            for cid, title, _, _, qty in group:
                lines.append(f"• CARD-{cid:04d} — {escape(title)} ×{qty}")
    exclusive = [r for r in rows if r[3] == "exclusive"]
    if exclusive:
        lines.append("\n<b>🏆 Эксклюзивные карты</b>")
        for cid, title, rarity, _, qty in exclusive:
            lines.append(
                f"• CARD-{cid:04d} — {escape(title)} "
                f"(за коллекцию: {RARITY_LABEL.get(rarity, rarity)}) ×{qty}"
            )
    return "\n".join(lines)


async def profile_text(user_id: int):
    user = await db_one(
        "SELECT username,first_name FROM users WHERE user_id=?", (user_id,)
    )
    if not user:
        return "Игрок ещё не пользовался ботом."
    total = (await db_one(
        "SELECT COALESCE(SUM(quantity),0) FROM inventory WHERE user_id=?", (user_id,)
    ))[0]
    unique = (await db_one(
        "SELECT COUNT(*) FROM inventory WHERE user_id=? AND quantity>0", (user_id,)
    ))[0]
    rewards = (await db_one(
        "SELECT COUNT(*) FROM awards WHERE user_id=?", (user_id,)
    ))[0]
    lines = [
        f"<b>👤 Профиль {await display_name(user_id)}</b>",
        f"Уникальных карт: <b>{unique}</b>",
        f"Всего карт с дубликатами: <b>{total}</b>",
        f"Собрано полных коллекций: <b>{rewards}</b>",
    ]
    for rarity, label in RARITIES:
        have = (await db_one("""
            SELECT COUNT(*) FROM inventory i JOIN cards c ON c.card_id=i.card_id
            WHERE i.user_id=? AND i.quantity>0 AND c.kind='normal'
              AND c.active=1 AND c.rarity=?
        """, (user_id, rarity)))[0]
        all_count = (await db_one("""
            SELECT COUNT(*) FROM cards WHERE active=1 AND kind='normal' AND rarity=?
        """, (rarity,)))[0]
        lines.append(f"{label}: {have}/{all_count}")
    return "\n".join(lines)


async def resolve_username(username: str) -> Optional[int]:
    username = username.lstrip("@").lower()
    row = await db_one(
        "SELECT user_id FROM users WHERE lower(username)=?", (username,)
    )
    return row[0] if row else None


async def cards_admin_list():
    rows = await db_all("""
        SELECT card_id,title,rarity,kind,exclusive_for
        FROM cards WHERE active=1 ORDER BY card_id DESC LIMIT 50
    """)
    if not rows:
        return "Карт пока нет. Добавь первую карту через «Добавить карту»."
    lines = ["<b>Активные карты</b>"]
    for cid, title, rarity, kind, target in rows:
        if kind == "exclusive":
            detail = f"эксклюзив за {RARITY_LABEL.get(target, target)}"
        else:
            detail = RARITY_LABEL.get(rarity, rarity)
        lines.append(f"• CARD-{cid:04d} — {escape(title)} ({detail})")
    lines.append("\nДля управления отправь /card ID, например /card 12.")
    return "\n".join(lines)


bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()


@dp.message(CommandStart())
async def start(message: Message):
    await remember_user(message.from_user)
    if is_admin(message.from_user.id) and message.chat.type == "private":
        await message.answer(
            "<b>ALL CARD — панель администратора</b>\n"
            "Карты добавляются здесь после запуска бота.",
            reply_markup=admin_menu()
        )
    else:
        await message.answer(
            "Привет! Я <b>ALL CARD</b> — бот для коллекционирования карт.\n\n"
            "Добавь меня в группу и используй /drop.\n"
            "Для личной коллекции, профиля и обменов открой мой личный чат и нажми Start.\n"
            "Команды: /help"
        )


@dp.message(Command("help"))
async def help_cmd(message: Message):
    await remember_user(message.from_user)
    await message.answer(
        "<b>🃏 ALL CARD — команды</b>\n\n"
        "/drop — получить случайную карту в группе.\n"
        "/mycart — посмотреть свою коллекцию.\n"
        "/myprofile — посмотреть профиль и прогресс коллекций.\n"
        "/profile @username — посмотреть профиль и коллекцию игрока.\n"
        "/top — таблица лидеров.\n"
        "/trade @username CARD-ID — предложить карту для взаимного обмена.\n"
        "/offer TRADE-ID CARD-ID — выбрать ответную карту.\n"
        "/trades — входящие предложения обмена.\n\n"
        "Кулдаун индивидуальный и общий для всех групп. Дубликаты разрешены.\n"
        "Вероятности задаются весами 50/30/15/7/5/2 и нормализуются, "
        "поскольку их сумма равна 109."
    )


@dp.message(Command("drop"))
async def drop_cmd(message: Message):
    await remember_user(message.from_user)
    if message.chat.type not in ("group", "supergroup"):
        await message.answer("/drop работает в группах и супергруппах.")
        return
    card, remaining, error = await choose_card_and_record_drop(message.from_user.id)
    if error == "empty":
        await message.reply("Пока нет игровых карт. Администратор может добавить их в личном чате с ботом.")
        return
    if remaining > 0:
        mins, secs = divmod(remaining, 60)
        await message.reply(f"⏳ Следующую карту можно получить через {mins} мин. {secs} сек.")
        return
    cid, title, description, photo, rarity = card
    caption = (
        f"<b>🃏 Выпала карта!</b>\n\n"
        f"<b>{escape(title)}</b>\n"
        f"Редкость: <b>{RARITY_LABEL.get(rarity, rarity)}</b>\n"
        f"ID: <code>CARD-{cid:04d}</code>\n\n{escape(description)}"
    )
    try:
        await message.reply_photo(photo=photo, caption=caption)
    except Exception:
        log.exception("Could not send card photo")
        await message.reply(
            f"Карта сохранена, но Telegram не смог показать фото.\n"
            f"{escape(title)} — {RARITY_LABEL.get(rarity, rarity)} (CARD-{cid:04d})"
        )
    if rarity in RARE_ANNOUNCE:
        await message.answer(
            f"✨ <b>Редкая находка!</b>\n{await display_name(message.from_user.id)} "
            f"получил карту <b>{escape(title)}</b> — {RARITY_LABEL[rarity]}!"
        )
    rewards = await check_collection_rewards(message.from_user.id)
    for label, reward_id, reward_title in rewards:
        reward = await db_one(
            "SELECT photo_file_id,description FROM cards WHERE card_id=?", (reward_id,)
        )
        text = (
            f"🏆 <b>Коллекция собрана!</b>\n"
            f"{await display_name(message.from_user.id)} собрал все активные карты редкости "
            f"<b>{label}</b> и получил эксклюзивную карту "
            f"<b>{escape(reward_title)}</b> (CARD-{reward_id:04d})!"
        )
        if reward:
            try:
                await message.answer_photo(
                    reward[0], caption=text + "\n\n" + escape(reward[1])
                )
            except Exception:
                await message.answer(text)
        else:
            await message.answer(text)


@dp.message(Command("mycart"))
async def mycart(message: Message):
    await remember_user(message.from_user)
    await message.answer(await collection_text(message.from_user.id))


@dp.message(Command("myprofile"))
async def myprofile(message: Message):
    await remember_user(message.from_user)
    await message.answer(await profile_text(message.from_user.id))


@dp.message(Command("profile"))
async def profile(message: Message):
    await remember_user(message.from_user)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2:
        await message.answer("Использование: /profile @username")
        return
    target = await resolve_username(parts[1])
    if not target:
        await message.answer(
            "Игрок не найден. Он должен хотя бы раз запустить бота или написать в группе, где он есть."
        )
        return
    await message.answer(await profile_text(target))
    await message.answer(await collection_text(target))


@dp.message(Command("top"))
async def top(message: Message):
    await remember_user(message.from_user)
    rows = await db_all("""
        SELECT u.user_id,u.username,u.first_name,
            COUNT(DISTINCT CASE WHEN i.quantity>0 THEN i.card_id END) AS unique_cards,
            COALESCE(SUM(i.quantity),0) AS total,
            (SELECT COUNT(*) FROM awards a WHERE a.user_id=u.user_id) AS rewards
        FROM users u LEFT JOIN inventory i ON i.user_id=u.user_id
        GROUP BY u.user_id
        ORDER BY unique_cards DESC,total DESC
        LIMIT 10
    """)
    if not rows:
        await message.answer("Рейтинг пока пуст.")
        return
    lines = ["<b>🏆 ALL CARD — таблица лидеров</b>"]
    for pos, (uid, username, first, unique, total, rewards) in enumerate(rows, 1):
        name = f"@{escape(username)}" if username else escape(first or str(uid))
        lines.append(
            f"{pos}. {name} — уникальных: <b>{unique}</b>, "
            f"всего: {total}, коллекций: {rewards}"
        )
    await message.answer("\n".join(lines))


@dp.message(Command("trade"))
async def trade(message: Message):
    await remember_user(message.from_user)
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer(
            "Использование: /trade @username CARD-ID\n"
            "Пример: /trade @player CARD-0012\n\n"
            "Ты предлагаешь свою карту. Получатель выбирает одну из своих карт "
            "для ответного обмена."
        )
        return
    target = await resolve_username(parts[1])
    if not target:
        await message.answer("Игрок не найден. Он должен сначала открыть личный чат с ботом и нажать Start.")
        return
    if target == message.from_user.id:
        await message.answer("Нельзя обмениваться с самим собой.")
        return
    raw = parts[2].upper().replace("CARD-", "").lstrip("#")
    if not raw.isdigit():
        await message.answer("Неверный ID. Пример: CARD-0012")
        return
    card_id = int(raw)
    card = await db_one(
        "SELECT title,rarity,kind,active FROM cards WHERE card_id=?", (card_id,)
    )
    owned = await db_one(
        "SELECT quantity FROM inventory WHERE user_id=? AND card_id=?",
        (message.from_user.id, card_id)
    )
    if not card or not card[3] or card[2] != "normal" or not owned or owned[0] < 1:
        await message.answer("У тебя нет этой доступной для обмена игровой карты.")
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO trades(from_user,to_user,card_id,requested_card_id,status,created_at)
            VALUES(?,?,?,NULL,'pending',?)
        """, (
            message.from_user.id, target, card_id,
            datetime.now(timezone.utc).isoformat()
        ))
        trade_id = cur.lastrowid
        await db.commit()
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Рассмотреть обмен", callback_data=f"tradeaccept:{trade_id}"),
        InlineKeyboardButton(text="❌ Отклонить", callback_data=f"tradereject:{trade_id}")
    ]])
    try:
        await bot.send_message(
            target,
            f"🔄 <b>Предложение обмена #{trade_id}</b>\n"
            f"Игрок {await display_name(message.from_user.id)} предлагает свою карту "
            f"<b>{escape(card[0])}</b> ({RARITY_LABEL.get(card[1], card[1])}, "
            f"CARD-{card_id:04d}).\n\n"
            "Если хочешь обменяться, нажми «Рассмотреть обмен», затем отправь "
            f"<code>/offer {trade_id} CARD-ID</code> с ID своей карты. "
            "После этого отправителю придёт запрос на подтверждение."
            ,
            reply_markup=kb
        )
        await message.answer(f"Предложение обмена #{trade_id} отправлено.")
    except Exception:
        await db_exec("UPDATE trades SET status='failed' WHERE trade_id=?", (trade_id,))
        await message.answer("Не удалось написать получателю. Он должен открыть личный чат с ботом и нажать Start.")


@dp.message(Command("trades"))
async def trades(message: Message):
    await remember_user(message.from_user)
    rows = await db_all("""
        SELECT t.trade_id,t.from_user,t.card_id,c.title,c.rarity
        FROM trades t JOIN cards c ON c.card_id=t.card_id
        WHERE t.to_user=? AND t.status='pending'
        ORDER BY t.trade_id DESC LIMIT 10
    """, (message.from_user.id,))
    if not rows:
        await message.answer("Нет ожидающих предложений обмена.")
        return
    for tid, sender, cid, title, rarity in rows:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Принять", callback_data=f"tradeaccept:{tid}"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"tradereject:{tid}")
        ]])
        await message.answer(
            f"Предложение #{tid} от {await display_name(sender)}: "
            f"<b>{escape(title)}</b> ({RARITY_LABEL.get(rarity, rarity)}, CARD-{cid:04d})",
            reply_markup=kb
        )


@dp.callback_query(F.data.startswith("tradeaccept:"))
async def trade_accept(call: CallbackQuery):
    trade_id = int(call.data.split(":")[1])
    row = await db_one(
        "SELECT to_user,status,from_user,card_id FROM trades WHERE trade_id=?",
        (trade_id,)
    )
    if not row or row[1] != "pending":
        await call.answer("Предложение уже недействительно.", show_alert=True)
        return
    if call.from_user.id != row[0]:
        await call.answer("Это предложение адресовано другому игроку.", show_alert=True)
        return
    await db_exec(
        "UPDATE trades SET status='awaiting_offer' WHERE trade_id=? AND status='pending'",
        (trade_id,)
    )
    await call.message.edit_text(
        f"Ты рассматриваешь обмен #{trade_id}.\n"
        "Теперь отправь в личном чате с ботом:\n"
        f"<code>/offer {trade_id} CARD-ID</code>\n"
        "Укажи ID карты, которую предлагаешь взамен. Эксклюзивные карты обменивать нельзя."
    )
    await call.answer("Ждём твою карту для обмена.")


@dp.message(Command("offer"))
async def trade_offer_card(message: Message):
    await remember_user(message.from_user)
    parts = (message.text or "").split()
    if len(parts) != 3 or not parts[1].isdigit():
        await message.answer("Использование: /offer НОМЕР_ОБМЕНА CARD-ID")
        return
    trade_id = int(parts[1])
    raw = parts[2].upper().replace("CARD-", "").lstrip("#")
    if not raw.isdigit():
        await message.answer("Неверный ID карты. Пример: /offer 15 CARD-0021")
        return
    requested_card_id = int(raw)
    trade_row = await db_one(
        "SELECT from_user,to_user,card_id,status FROM trades WHERE trade_id=?",
        (trade_id,)
    )
    if not trade_row or trade_row[1] != message.from_user.id or trade_row[3] != "awaiting_offer":
        await message.answer("Не найдено ожидающее предложение, для которого ты можешь выбрать ответную карту.")
        return
    sender, receiver, offered_card_id, _ = trade_row
    if requested_card_id == offered_card_id:
        await message.answer("Для обмена нужно выбрать другую карту.")
        return
    offered = await db_one(
        "SELECT quantity FROM inventory WHERE user_id=? AND card_id=?",
        (receiver, requested_card_id)
    )
    card = await db_one(
        "SELECT title,rarity,kind,active FROM cards WHERE card_id=?",
        (requested_card_id,)
    )
    if not offered or offered[0] < 1 or not card or not card[3] or card[2] != "normal":
        await message.answer("У тебя нет этой активной обычной карты. Эксклюзивные карты обменивать нельзя.")
        return
    await db_exec(
        "UPDATE trades SET requested_card_id=?,status='awaiting_sender' WHERE trade_id=? AND status='awaiting_offer'",
        (requested_card_id, trade_id)
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Подтвердить обмен", callback_data=f"tradeconfirm:{trade_id}"),
        InlineKeyboardButton(text="❌ Отменить", callback_data=f"tradecancel:{trade_id}")
    ]])
    try:
        await bot.send_message(
            sender,
            f"🔁 <b>Ответная карта для обмена #{trade_id}</b>\n"
            f"{await display_name(receiver)} предлагает взамен карту "
            f"<b>{escape(card[0])}</b> ({RARITY_LABEL.get(card[1], card[1])}, "
            f"CARD-{requested_card_id:04d}).\n\nПодтвердить взаимный обмен?",
            reply_markup=kb
        )
        await message.answer("Ответная карта отправлена отправителю. Обмен завершится после его подтверждения.")
    except Exception:
        await db_exec("UPDATE trades SET status='failed' WHERE trade_id=?", (trade_id,))
        await message.answer("Не удалось уведомить отправителя. Возможно, он не открывал личный чат с ботом.")


@dp.callback_query(F.data.startswith("tradeconfirm:"))
async def trade_confirm(call: CallbackQuery):
    trade_id = int(call.data.split(":")[1])
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        cur = await db.execute("""
            SELECT from_user,to_user,card_id,requested_card_id,status
            FROM trades WHERE trade_id=?
        """, (trade_id,))
        row = await cur.fetchone()
        if not row or row[4] != "awaiting_sender":
            await db.rollback()
            await call.answer("Обмен уже недействителен.", show_alert=True)
            return
        sender, receiver, sender_card, receiver_card, _ = row
        if call.from_user.id != sender:
            await db.rollback()
            await call.answer("Подтвердить обмен может только его инициатор.", show_alert=True)
            return
        cur = await db.execute("""
            UPDATE inventory SET quantity=quantity-1
            WHERE user_id=? AND card_id=? AND quantity>0
        """, (sender, sender_card))
        if cur.rowcount != 1:
            await db.execute("UPDATE trades SET status='failed' WHERE trade_id=?", (trade_id,))
            await db.commit()
            await call.answer("У тебя больше нет предложенной карты.", show_alert=True)
            return
        cur = await db.execute("""
            UPDATE inventory SET quantity=quantity-1
            WHERE user_id=? AND card_id=? AND quantity>0
        """, (receiver, receiver_card))
        if cur.rowcount != 1:
            await db.rollback()
            await call.answer("У второго игрока больше нет ответной карты. Обмен не выполнен.", show_alert=True)
            return
        for owner, card_id in ((receiver, sender_card), (sender, receiver_card)):
            await db.execute("""
                INSERT INTO inventory(user_id,card_id,quantity) VALUES(?,?,1)
                ON CONFLICT(user_id,card_id) DO UPDATE SET quantity=quantity+1
            """, (owner, card_id))
        await db.execute(
            "UPDATE trades SET status='accepted' WHERE trade_id=?", (trade_id,)
        )
        await db.commit()
    sender_rewards = await check_collection_rewards(sender)
    receiver_rewards = await check_collection_rewards(receiver)
    await call.message.edit_text("✅ Взаимный обмен завершён. Обе карты переданы новым владельцам.")
    await call.answer("Обмен выполнен!")
    for uid, rewards in ((sender, sender_rewards), (receiver, receiver_rewards)):
        for label, reward_id, reward_title in rewards:
            try:
                await bot.send_message(
                    uid,
                    f"🏆 Ты собрал полную коллекцию редкости {label} и получил "
                    f"эксклюзивную карту <b>{escape(reward_title)}</b> (CARD-{reward_id:04d})!"
                )
            except Exception:
                pass
    try:
        await bot.send_message(receiver, "✅ Второй игрок подтвердил обмен. Карта добавлена в твою коллекцию.")
    except Exception:
        pass


@dp.callback_query(F.data.startswith("tradecancel:"))
async def trade_cancel(call: CallbackQuery):
    trade_id = int(call.data.split(":")[1])
    row = await db_one(
        "SELECT from_user,status FROM trades WHERE trade_id=?", (trade_id,)
    )
    if not row or row[1] != "awaiting_sender":
        await call.answer("Обмен уже недействителен.", show_alert=True)
        return
    if call.from_user.id != row[0]:
        await call.answer("Отменить обмен может только его инициатор.", show_alert=True)
        return
    await db_exec(
        "UPDATE trades SET status='cancelled' WHERE trade_id=? AND status='awaiting_sender'",
        (trade_id,)
    )
    await call.message.edit_text("❌ Обмен отменён. Карты остались у прежних владельцев.")
    await call.answer()


@dp.callback_query(F.data.startswith("tradereject:"))
async def trade_reject(call: CallbackQuery):
    trade_id = int(call.data.split(":")[1])
    row = await db_one(
        "SELECT to_user,status FROM trades WHERE trade_id=?", (trade_id,)
    )
    if not row or row[1] != "pending":
        await call.answer("Предложение уже недействительно.", show_alert=True)
        return
    if call.from_user.id != row[0]:
        await call.answer("Это предложение адресовано другому игроку.", show_alert=True)
        return
    await db_exec(
        "UPDATE trades SET status='rejected' WHERE trade_id=? AND status='pending'",
        (trade_id,)
    )
    await call.message.edit_text("❌ Предложение обмена отклонено.")
    await call.answer()


# -------------------- ADMIN PANEL --------------------

@dp.message(F.chat.type == "private", F.text == "➕ Добавить карту")
async def admin_add_start(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.set_state(AddCard.kind)
    await message.answer("Что добавляем?", reply_markup=add_kind_keyboard())


@dp.message(Command("addcard"))
async def addcard_cmd(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id) or message.chat.type != "private":
        await message.answer("Команда доступна только администраторам в личном чате с ботом.")
        return
    await state.set_state(AddCard.kind)
    await message.answer("Что добавляем?", reply_markup=add_kind_keyboard())


@dp.callback_query(F.data.startswith("addkind:"))
async def add_kind(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа.", show_alert=True)
        return
    kind = call.data.split(":")[1]
    await state.update_data(kind=kind)
    await state.set_state(AddCard.photo)
    if kind == "exclusive":
        await call.message.answer(
            "Добавляем эксклюзивную награду.\n"
            "Сначала отправь фотографию. После названия и описания выберешь, "
            "за полную коллекцию какой редкости она будет выдаваться."
        )
    else:
        await call.message.answer("Отправь фотографию обычной игровой карты.")
    await call.answer()


@dp.message(AddCard.photo, F.photo)
async def add_photo(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.update_data(photo_file_id=message.photo[-1].file_id)
    await state.set_state(AddCard.title)
    await message.answer("Фото получено. Теперь отправь название карты.")


@dp.message(AddCard.photo)
async def add_photo_invalid(message: Message):
    await message.answer("Отправь именно фотографию как фото, не текст и не документ.")


@dp.message(AddCard.title)
async def add_title(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    title = (message.text or "").strip()
    if not title:
        await message.answer("Название не должно быть пустым. Отправь название карты.")
        return
    await state.update_data(title=title[:100])
    await state.set_state(AddCard.description)
    await message.answer("Теперь отправь описание карты (до 900 символов).")


@dp.message(AddCard.description)
async def add_description(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    description = (message.text or "").strip()
    if not description:
        await message.answer("Описание не должно быть пустым. Отправь описание карты.")
        return
    await state.update_data(description=description[:900])
    data = await state.get_data()
    if data["kind"] == "normal":
        await state.set_state(AddCard.rarity)
        await message.answer("Выбери редкость:", reply_markup=rarity_keyboard("newrarity"))
    else:
        await state.set_state(AddCard.exclusive_for)
        await message.answer(
            "За сбор всех карт какой редкости выдавать эту эксклюзивную карту?",
            reply_markup=rarity_keyboard("rewardfor")
        )


async def save_card_from_state(call: CallbackQuery, state: FSMContext, rarity: str, kind: str, exclusive_for=None):
    data = await state.get_data()
    if not data.get("photo_file_id") or not data.get("title") or not data.get("description"):
        await call.answer("Не хватает данных. Начни добавление заново.", show_alert=True)
        await state.clear()
        return
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO cards(
                title,description,photo_file_id,rarity,kind,exclusive_for,
                active,created_by,created_at
            ) VALUES(?,?,?,?,?,?,1,?,?)
        """, (
            data["title"], data["description"], data["photo_file_id"],
            rarity, kind, exclusive_for, call.from_user.id,
            datetime.now(timezone.utc).isoformat()
        ))
        card_id = cur.lastrowid
        await db.commit()
    await state.clear()
    if kind == "exclusive":
        detail = f"Эксклюзивная награда за полную коллекцию: {RARITY_LABEL[exclusive_for]}"
    else:
        detail = f"Редкость: {RARITY_LABEL[rarity]}"
    await call.message.answer(
        f"✅ Карта сохранена в базе данных!\n"
        f"ID: <code>CARD-{card_id:04d}</code>\n"
        f"Название: <b>{escape(data['title'])}</b>\n{detail}\n\n"
        "Фото и описание сохранены. Карта готова к использованию."
    )
    await call.answer("Карта добавлена!")


@dp.callback_query(F.data.startswith("newrarity:"))
async def add_normal_rarity(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа.", show_alert=True)
        return
    rarity = call.data.split(":")[1]
    await save_card_from_state(call, state, rarity, "normal")


@dp.callback_query(F.data.startswith("rewardfor:"))
async def add_exclusive_target(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа.", show_alert=True)
        return
    target = call.data.split(":")[1]
    await save_card_from_state(call, state, target, "exclusive", target)


@dp.message(F.chat.type == "private", F.text == "🗂 Управление картами")
async def manage_cards(message: Message):
    if not is_admin(message.from_user.id):
        return
    await message.answer(await cards_admin_list())


@dp.message(Command("card"))
async def admin_card(message: Message):
    if not is_admin(message.from_user.id) or message.chat.type != "private":
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) != 2 or not parts[1].isdigit():
        await message.answer("Использование: /card ID, например /card 12")
        return
    cid = int(parts[1])
    row = await db_one("""
        SELECT title,description,photo_file_id,rarity,kind,exclusive_for,active
        FROM cards WHERE card_id=?
    """, (cid,))
    if not row or not row[6]:
        await message.answer("Активная карта не найдена.")
        return
    title, desc, photo, rarity, kind, target, _ = row
    detail = (
        f"Эксклюзив за {RARITY_LABEL.get(target, target)}"
        if kind == "exclusive" else RARITY_LABEL.get(rarity, rarity)
    )
    await message.answer_photo(
        photo,
        caption=f"<b>{escape(title)}</b>\n{detail}\nID: CARD-{cid:04d}\n\n{escape(desc)}",
        reply_markup=edit_field_keyboard(cid)
    )


@dp.callback_query(F.data.startswith("edit:"))
async def edit_card_start(call: CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа.", show_alert=True)
        return
    _, cid, field = call.data.split(":")
    await state.update_data(edit_card_id=int(cid), edit_field=field)
    if field == "rarity":
        await call.message.answer(
            "Выбери новую редкость / условие коллекции:",
            reply_markup=rarity_keyboard(f"editrarity:{cid}")
        )
        await call.answer()
        return
    await state.set_state(EditCard.value)
    prompts = {
        "title": "Отправь новое название карты.",
        "description": "Отправь новое описание карты.",
        "photo": "Отправь новую фотографию карты.",
    }
    await call.message.answer(prompts[field])
    await call.answer()


@dp.message(EditCard.value)
async def edit_card_value(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    data = await state.get_data()
    cid, field = data["edit_card_id"], data["edit_field"]
    if field == "photo":
        if not message.photo:
            await message.answer("Нужно отправить фотографию.")
            return
        value = message.photo[-1].file_id
        column = "photo_file_id"
    else:
        value = (message.text or "").strip()
        if not value:
            await message.answer("Значение не должно быть пустым.")
            return
        value = value[:100] if field == "title" else value[:900]
        column = field
    await db_exec(f"UPDATE cards SET {column}=? WHERE card_id=? AND active=1", (value, cid))
    await state.clear()
    await message.answer(f"✅ Карта CARD-{cid:04d} обновлена.")


@dp.callback_query(F.data.startswith("editrarity:"))
async def edit_card_rarity(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа.", show_alert=True)
        return
    _, cid, rarity = call.data.split(":")
    row = await db_one("SELECT kind FROM cards WHERE card_id=? AND active=1", (int(cid),))
    if not row:
        await call.answer("Карта не найдена.", show_alert=True)
        return
    if row[0] == "exclusive":
        await db_exec(
            "UPDATE cards SET rarity=?,exclusive_for=? WHERE card_id=?",
            (rarity, rarity, int(cid))
        )
        msg = f"Условие эксклюзивной карты CARD-{int(cid):04d} изменено."
    else:
        await db_exec("UPDATE cards SET rarity=? WHERE card_id=?", (rarity, int(cid)))
        msg = f"Редкость карты CARD-{int(cid):04d} изменена."
    await call.message.answer("✅ " + msg)
    await call.answer()


@dp.callback_query(F.data.startswith("delete:"))
async def delete_card(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа.", show_alert=True)
        return
    cid = int(call.data.split(":")[1])
    await db_exec("UPDATE cards SET active=0 WHERE card_id=?", (cid,))
    await call.message.edit_caption(caption="🗑 Карта отключена. Она больше не выпадает и не участвует в новых проверках коллекций.")
    await call.answer("Карта отключена.")


@dp.message(F.chat.type == "private", F.text == "⏱ Кулдаун")
async def cooldown_menu(message: Message):
    if not is_admin(message.from_user.id):
        return
    current = await get_setting("cooldown_minutes", "10")
    await message.answer(
        f"Текущий кулдаун: {current} минут.\nВыбери новое значение:",
        reply_markup=cooldown_keyboard()
    )


@dp.callback_query(F.data.startswith("cooldown:"))
async def cooldown_set(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа.", show_alert=True)
        return
    minutes = int(call.data.split(":")[1])
    if minutes not in (5, 10, 20, 30):
        await call.answer("Недопустимое значение.", show_alert=True)
        return
    await set_setting("cooldown_minutes", minutes)
    await call.message.edit_text(f"✅ Кулдаун установлен: {minutes} минут.")
    await call.answer()


@dp.message(F.chat.type == "private", F.text == "🎲 Шансы редкости")
async def weights_menu(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    weights = await get_weights()
    current = "\n".join(
        f"{label}: {weights[key]:g}" for key, label in RARITIES
    )
    await state.set_state(SetWeights.value)
    await message.answer(
        f"<b>Текущие веса выпадения</b>\n{current}\n\n"
        "Отправь 6 неотрицательных чисел через пробел в порядке редкостей.\n"
        "Пример: 50 30 15 7 5 2.\n"
        "Это веса, а не проценты: сумма может быть любой, бот нормализует значения."
    )


@dp.message(SetWeights.value)
async def weights_save(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    try:
        values = [float(x.replace(",", ".")) for x in (message.text or "").split()]
        if len(values) != 6 or any(v < 0 for v in values) or sum(values) <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Отправь ровно 6 неотрицательных чисел, сумма должна быть больше нуля.")
        return
    for (rarity, _), value in zip(RARITIES, values):
        await set_setting(f"weight_{rarity}", value)
    await state.clear()
    await message.answer("✅ Веса выпадения сохранены.", reply_markup=admin_menu())


@dp.message(F.chat.type == "private", F.text == "📊 Статистика")
async def admin_stats(message: Message):
    if not is_admin(message.from_user.id):
        return
    users = (await db_one("SELECT COUNT(*) FROM users"))[0]
    active_cards = (await db_one("SELECT COUNT(*) FROM cards WHERE active=1"))[0]
    normal_cards = (await db_one(
        "SELECT COUNT(*) FROM cards WHERE active=1 AND kind='normal'"
    ))[0]
    exclusive_cards = (await db_one(
        "SELECT COUNT(*) FROM cards WHERE active=1 AND kind='exclusive'"
    ))[0]
    await message.answer(
        f"<b>Статистика ALL CARD</b>\n"
        f"Игроков: {users}\nВсего активных карт: {active_cards}\n"
        f"Игровых карт: {normal_cards}\nЭксклюзивных наград: {exclusive_cards}"
    )


async def main():
    if not TOKEN or TOKEN == "PASTE_YOUR_TELEGRAM_BOT_TOKEN_HERE":
        raise RuntimeError(
            "Не указан BOT_TOKEN. Скопируй .env.example в .env и вставь токен от BotFather."
        )
    await init_db()
    log.info("ALL CARD v2 started")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
