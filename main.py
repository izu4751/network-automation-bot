# -*- coding: utf-8 -*-
import asyncio
import logging
import random
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import aiohttp
import feedparser
from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.types import (
    Message,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    ReplyKeyboardMarkup,
    KeyboardButton,
    FSInputFile,
    InputMediaPhoto,
)
from aiogram.enums import ChatAction, ParseMode
from aiogram.utils.chat_action import ChatActionSender
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from bs4 import BeautifulSoup
from diskcache import Cache

# ────────────────────────────────────────────────
# НОВЫЕ ИМПОРТЫ ДЛЯ FALLBACK ИИ
# ────────────────────────────────────────────────
from litellm import completion
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from litellm.exceptions import RateLimitError, APIError, BadRequestError, AuthenticationError

# ────────────────────────────────────────────────
# НАСТРОЙКИ
# ────────────────────────────────────────────────

TOKEN = "8502645E"
CHAT_ID = -1001
ADMIN_IDS = [8]

GROQ_API_KEY     = "gsk_gDUxt"
DEEPSEEK_API_KEY = "sk-..."     # ← ВСТАВЬ СВОЙ КЛЮЧ DeepSeek здесь
GEMINI_API_KEY   = "AIza..."    # ← ВСТАВЬ СВОЙ КЛЮЧ Gemini здесь

JIKAN_BASE = "https://api.jikan.moe/v4"
JIKAN_CACHE = Cache("jikan_cache", eviction_policy="least-recently-used")

RSS_TABLE = "rss_feeds"
SENT_LINKS_TABLE = "sent_links"

CHECK_INTERVAL_MIN = 110
CHECK_INTERVAL_MAX = 130

DB_FILE = Path("anime_bot.db")
START_ANIMATION_PATH = "start_kawaii.gif"

DAILY_AI_LIMIT = 50

# ────────────────────────────────────────────────
# ИИ с fallback
# ────────────────────────────────────────────────

LLM_PROVIDERS = [
    {"name": "Groq",     "model": "groq/llama-3.3-70b-versatile",     "api_key": GROQ_API_KEY},
    {"name": "DeepSeek", "model": "deepseek/deepseek-chat",           "api_key": DEEPSEEK_API_KEY},
    {"name": "Gemini",   "model": "gemini/gemini-1.5-flash",          "api_key": GEMINI_API_KEY},
]

@retry(
    retry=retry_if_exception_type((RateLimitError, APIError, AuthenticationError)),
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=1, min=3, max=45),
    reraise=True
)
def call_llm(messages: list, temperature: float = 0.84, max_tokens: int = 680):
    for provider in LLM_PROVIDERS:
        try:
            model = provider["model"]
            api_key = provider["api_key"]
            name = provider["name"]

            if not api_key or api_key in ["sk-...", "AIza...", ""]:
                logger.warning(f"{name} пропущен — нет API-ключа")
                continue

            logger.info(f"Пробуем {name} ({model})...")

            response = completion(
                model=model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                api_key=api_key,
                stream=False
            )

            content = response.choices[0].message.content.strip()
            logger.info(f"Успех на {name}")
            return content, name

        except (RateLimitError, APIError, AuthenticationError) as e:
            logger.warning(f"{name} ошибка: {str(e)}. Переходим дальше...")
            continue
        except Exception as e:
            logger.error(f"Критическая ошибка {name}: {e}")
            continue

    raise RuntimeError("Все ИИ-провайдеры недоступны")

async def smart_ai_call(messages: list, temperature=0.84, max_tokens=680):
    try:
        answer, used_provider = call_llm(messages, temperature, max_tokens)
        return answer, used_provider
    except Exception as e:
        logger.critical(f"Все LLM провалились: {e}")
        return None, None

# ────────────────────────────────────────────────
# Логи + БД
# ────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.FileHandler("bot.log", encoding="utf-8"), logging.StreamHandler()]
)
logger = logging.getLogger(__name__)

conn = sqlite3.connect(DB_FILE, check_same_thread=False)
cursor = conn.cursor()

cursor.executescript("""
CREATE TABLE IF NOT EXISTS stats (
    key TEXT PRIMARY KEY,
    value INTEGER
);

INSERT OR IGNORE INTO stats (key, value) VALUES ('news_sent', 0);
INSERT OR IGNORE INTO stats (key, value) VALUES ('messages', 0);
INSERT OR IGNORE INTO stats (key, value) VALUES ('users', 0);
INSERT OR IGNORE INTO stats (key, value) VALUES ('ai_queries', 0);

CREATE TABLE IF NOT EXISTS rss_feeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE NOT NULL,
    added_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sent_links (
    link TEXT PRIMARY KEY,
    added_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_activity (
    user_id INTEGER PRIMARY KEY,
    last_seen DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ai_usage (
    user_id INTEGER,
    date TEXT,
    queries INTEGER DEFAULT 0,
    PRIMARY KEY (user_id, date)
);
""")
conn.commit()

logger.info("Все таблицы проверены/созданы")

# ────────────────────────────────────────────────
# Инициализация бота
# ────────────────────────────────────────────────

bot = Bot(token=TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)
router = Router()
dp.include_router(router)

sent_links = set()
cursor.execute(f"SELECT link FROM {SENT_LINKS_TABLE}")
sent_links.update(row[0] for row in cursor.fetchall())

logger.info(f"Бот запущен | Загружено {len(sent_links)} ссылок")

# ────────────────────────────────────────────────
# Экранирование md v2
# ────────────────────────────────────────────────

def escape_md_v2(text: str) -> str:
    if not text:
        return ""
    chars = r'_*[]()~`>#+-=|{}.!'
    return ''.join(r'\%s' % c if c in chars else c for c in text)

# ────────────────────────────────────────────────
# Вспомогательные функции
# ────────────────────────────────────────────────

def get_rss_feeds() -> list:
    cursor.execute(f"SELECT url FROM {RSS_TABLE}")
    return [row[0] for row in cursor.fetchall()]

async def is_bot_admin_in_chat(chat_id: int) -> bool:
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id, me.id)
        return member.status in ("administrator", "creator")
    except:
        return False

def increment_stat(key: str):
    cursor.execute("UPDATE stats SET value = value + 1 WHERE key = ?", (key,))
    conn.commit()

def register_user(user_id: int):
    cursor.execute("""
    INSERT OR REPLACE INTO user_activity (user_id, last_seen)
    VALUES (?, CURRENT_TIMESTAMP)
    """, (user_id,))
    conn.commit()
    increment_stat('users')

# ────────────────────────────────────────────────
# Клавиатуры
# ────────────────────────────────────────────────

def get_start_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="🚀 Начать ♡")]],
        resize_keyboard=True,
        one_time_keyboard=True,
        input_field_placeholder="Нажми, чтобы начать~"
    )

def get_main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🌸 Новинки"), KeyboardButton(text="🔥 Топ сезона")],
            [KeyboardButton(text="💖 Вайфу дня"), KeyboardButton(text="❓ Спросить ИИ")],
            [KeyboardButton(text="🎲 Рандом аниме"), KeyboardButton(text="📊 Статистика")],
            [KeyboardButton(text="ℹ️ О боте")]
        ],
        resize_keyboard=True,
        input_field_placeholder="Сенпай~ что желаешь? ♡"
    )

# ────────────────────────────────────────────────
# Первый запуск /start + большая кнопка
# ────────────────────────────────────────────────

@router.message(CommandStart())
@router.message(F.text == "🚀 Начать ♡")
async def cmd_start(m: Message):
    user_id = m.from_user.id
    register_user(user_id)

    await m.answer(
        "Привеет~ ♡\nЯ Zinzu — твой аниме-помощник 💜\nВыбирай, что хочешь!",
        reply_markup=get_main_menu()
    )

# ────────────────────────────────────────────────
# Лимит ИИ-запросов (50 в день)
# ────────────────────────────────────────────────

def get_daily_ai_queries(user_id: int) -> int:
    today = datetime.now().strftime("%Y-%m-%d")
    cursor.execute(
        "SELECT queries FROM ai_usage WHERE user_id = ? AND date = ?",
        (user_id, today)
    )
    row = cursor.fetchone()
    return row[0] if row else 0

def increment_ai_query(user_id: int):
    today = datetime.now().strftime("%Y-%m-%d")
    cursor.execute("""
        INSERT INTO ai_usage (user_id, date, queries)
        VALUES (?, ?, 1)
        ON CONFLICT(user_id, date) DO UPDATE SET queries = queries + 1
    """, (user_id, today))
    conn.commit()

# ────────────────────────────────────────────────
# ИИ-чат с лимитом
# ────────────────────────────────────────────────

class AIChatStates(StatesGroup):
    chatting = State()
    showed_limit_msg = State()  # флаг показа сообщения о лимите

@router.message(F.text == "❓ Спросить ИИ")
async def start_ai_chat(m: Message, state: FSMContext):
    user_id = m.from_user.id
    register_user(user_id)
    increment_stat('ai_queries')

    daily = get_daily_ai_queries(user_id)

    if daily >= DAILY_AI_LIMIT:
        await m.answer(
            f"Сегодня ты уже использовал {DAILY_AI_LIMIT} вопросов к ИИ ♡\n"
            "Лимит обновится завтра в 00:00\n"
            "Пока можно вайфу, новинки или топ сезона~ 💕"
        )
        return

    await state.set_state(AIChatStates.chatting)
    await state.update_data(history=[], showed_limit_msg=False)

    await m.answer(
        "Привет~ теперь только ты и я 💜\n"
        "Пиши всё, что хочешь\n"
        f"(сегодня осталось {DAILY_AI_LIMIT - daily} вопросов)\n"
        "Закончить — <code>стоп</code> / <code>выход</code> / <code>хватит</code>"
    )

@router.message(AIChatStates.chatting)
async def ai_chat_process(m: Message, state: FSMContext):
    user_id = m.from_user.id
    txt = m.text.strip().lower()

    if txt in {"выход", "стоп", "хватит", "пока", "до свидания", "exit"}:
        await m.answer("Было очень приятно~ ♡ Заходи ещё!")
        await state.clear()
        return

    daily = get_daily_ai_queries(user_id)

    if daily >= DAILY_AI_LIMIT:
        data = await state.get_data()
        if not data.get("showed_limit_msg", False):
            await m.answer(
                f"Лимит {DAILY_AI_LIMIT} сообщений на сегодня исчерпан 😿\n"
                "Завтра снова можно будет болтать~ ♡"
            )
            await state.update_data(showed_limit_msg=True)
        return

    increment_ai_query(user_id)

    data = await state.get_data()
    history = data.get("history", [])
    history.append({"role": "user", "content": m.text})

    async with ChatActionSender(bot=bot, chat_id=m.chat.id, action=ChatAction.TYPING):
        answer, provider = await smart_ai_call(
            messages=[
                {"role": "system", "content": "Ты — ультра-кавайная аниме-девочка. Отвечай ярко, эмоционально, с эмодзи и отаку-сленгом. Только на русском. Максимум 380 символов."},
                *history[-10:]
            ],
            temperature=0.82,
            max_tokens=520
        )

        if not answer:
            await m.answer("Мои нейронки сейчас заняты 😿 Попробуй позже~")
            return

        history.append({"role": "assistant", "content": answer})
        await state.update_data(history=history)

        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🚪 Завершить", callback_data="ai_stop")]
        ])

        note = f" ({provider})" if provider and provider != "Groq" else ""
        await m.answer(answer + note, reply_markup=kb)

@router.callback_query(F.data == "ai_stop")
async def stop_ai_chat(cq, state: FSMContext):
    await cq.message.edit_text("Чатик завершён~ ♡ Возвращайся!")
    await state.clear()
    await cq.answer()

# ────────────────────────────────────────────────
# Вайфу дня (без изменений)
# ────────────────────────────────────────────────

WAIFU_CATEGORIES = ["waifu", "neko", "kitsune", "maid", "shinobu"]
WAIFU_SOURCES = [
    {"name": "waifu.pics", "base": "https://api.waifu.pics/sfw/", "extract": lambda d: d.get("url")},
    {"name": "nekos.best", "base": "https://nekos.best/api/v2/", "extract": lambda d: d["results"][0]["url"] if d.get("results") else None},
    {"name": "waifu.im",   "base": "https://api.waifu.im/search/?included_tags=", "extract": lambda d: d["images"][0]["url"] if d.get("images") else None},
]

@router.message(F.text == "💖 Вайфу дня")
async def waifu_day(m: Message):
    category = random.choice(WAIFU_CATEGORIES)
    src = random.choice(WAIFU_SOURCES)
    url = f"{src['base']}{category}" if src["name"] != "waifu.im" else f"{src['base']}{category}&is_nsfw=false"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=8) as r:
                data = await r.json()
                img_url = src["extract"](data)
                if img_url:
                    await m.answer_photo(photo=img_url, caption=f"{category.title()} от {src['name']} 💕")
                    return
    except Exception as e:
        logger.warning(f"Waifu error {src['name']} {category}: {e}")
    await m.answer("Не получилось... Попробуй ещё разок ♡")

# ────────────────────────────────────────────────
# Суммаризация новостей (без изменений)
# ────────────────────────────────────────────────

async def ai_summarize(title: str, desc: str, is_release: bool) -> str:
    prompt = f"""Ты пишешь ультра-короткие анонсы для аниме-канала.
Максимум 60–75 слов. Идеально — 1–2 предложения.
Без воды, восклицаний, "ждём", "круто", "ура", "интересно".
Только факты. Деловой, но живой стиль.

Заголовок: {title}

Описание: {desc[:1000]}

Краткая суть на русском:"""
    
    messages = [{"role": "system", "content": prompt}]
    answer, _ = await smart_ai_call(messages, temperature=0.60, max_tokens=160)
    text = (answer or "—").strip()
    if len(text) > 220:
        text = text[:217] + "..."
    return text

# ────────────────────────────────────────────────
# Отправка новостей (без изменений)
# ────────────────────────────────────────────────

async def check_and_post_news():
    while True:
        try:
            feeds = get_rss_feeds() or [
                "https://www.animenewsnetwork.com/all/rss.xml?ann-edition=us",
                "https://myanimelist.net/rss/news.xml",
            ]

            new_posts = []

            for url in feeds:
                try:
                    feed = feedparser.parse(url)
                    if feed.bozo:
                        continue
                    for entry in feed.entries[:8]:
                        link = entry.get("link")
                        if not link or link in sent_links:
                            continue
                        title = entry.title or "Без заголовка"
                        desc = entry.get("summary") or entry.get("description") or ""
                        text_lower = (title + " " + desc).lower()

                        if not any(kw in text_lower for kw in ["anime", "manga", "release", "season", "premiere", "adaptation", "episode"]):
                            continue

                        is_release = any(w in text_lower for w in ["release", "episode", "premiere", "season", "airing", "new episode"])

                        new_posts.append({
                            "title": title, "desc": desc, "link": link,
                            "pub_date": entry.get("published_parsed") or entry.get("updated_parsed"),
                            "is_release": is_release
                        })
                except Exception as e:
                    logger.error(f"RSS {url}: {e}")

            if new_posts:
                new_posts.sort(key=lambda x: x["pub_date"] or time.time(), reverse=True)
                for post in new_posts[:2]:
                    try:
                        summary_ru = await ai_summarize(post["title"], post["desc"], post["is_release"])
                        emoji = "🚨" if post["is_release"] else random.choice(["🌸", "✨", "🎬", "💿"])

                        esc_title = escape_md_v2(post["title"].strip())
                        esc_summary = escape_md_v2(summary_ru.strip())

                        caption = f"{emoji} **{esc_title}**\n\n{esc_summary}"
                        if len(caption) > 1024:
                            caption = caption[:1010] + escape_md_v2("…")

                        kb = InlineKeyboardMarkup(inline_keyboard=[
                            [InlineKeyboardButton(text="→ Читать", url=post["link"])]
                        ])

                        await bot.send_message(
                            chat_id=CHAT_ID,
                            text=caption,
                            parse_mode=ParseMode.MARKDOWN_V2,
                            reply_markup=kb,
                            disable_notification=not post["is_release"]
                        )

                        cursor.execute(f"INSERT OR IGNORE INTO {SENT_LINKS_TABLE} (link) VALUES (?)", (post["link"],))
                        conn.commit()
                        sent_links.add(post["link"])
                        increment_stat('news_sent')

                        await asyncio.sleep(random.uniform(6, 14))
                    except Exception as e:
                        logger.error(f"Отправка новости: {e}")

        except Exception as e:
            logger.critical(f"check_and_post_news error: {e}")

        await asyncio.sleep(random.randint(CHECK_INTERVAL_MIN * 60, CHECK_INTERVAL_MAX * 60))

# ────────────────────────────────────────────────
# Запуск / остановка
# ────────────────────────────────────────────────

async def on_startup():
    logger.info("🌸 Zinzu-бот готов!")
    if await is_bot_admin_in_chat(CHAT_ID):
        await bot.send_message(CHAT_ID, "🟢 Онлайн ♡")
    asyncio.create_task(check_and_post_news())

async def on_shutdown():
    logger.info("💤 Бот засыпает...")
    JIKAN_CACHE.close()
    await bot.session.close()
    conn.close()

async def main():
    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    try:
        await dp.start_polling(
            bot,
            drop_pending_updates=True,
            allowed_updates=dp.resolve_used_update_types()
        )
    except Exception as e:
        logger.critical(f"Критическая ошибка: {e}")

if __name__ == "__main__":
    asyncio.run(main())
