# 🤖 Multi-Platform Network Automation Bot (Zinzu)

Универсальный асинхронный Telegram-бот на базе **aiogram 3.x**, предназначенный для автоматизации контента в аниме-сообществах. Бот интегрирует передовые LLM (Large Language Models) для общения и суммаризации новостей, а также работает с внешними API и RSS-лентами.

## 🚀 Основные возможности

- **Интеллектуальный AI-чат:** Реализована система Fallback для LLM. Если один провайдер (например, Groq) недоступен, бот автоматически переключается на DeepSeek или Gemini.
- **Автоматический парсинг новостей:** Бот мониторит RSS-ленты (Anime News Network, MyAnimeList), обрабатывает новые статьи через AI для создания кратких анонсов и постит их в канал.
- **Интеграция с медиа-API:** Работа с API Jikan (MyAnimeList), waifu.pics и другими для генерации развлекательного контента.
- **Умное кэширование и БД:** Использование `sqlite3` для хранения статистики, активности пользователей и истории отправленных ссылок (чтобы избежать дублей).
- **FSM (Finite State Machine):** Управление состояниями пользователя для организации диалогов и лимитов запросов.

## 🛠 Технологический стек

- **Language:** Python 3.10+
- **Framework:** `aiogram` (asynchronous Telegram Bot API)
- **Database:** `SQLite` (persistent storage), `diskcache` (LRU caching)
- **AI/LLM:** `litellm` (Groq, DeepSeek, Gemini integration)
- **Parsing:** `feedparser`, `BeautifulSoup4`, `aiohttp`
- **Reliability:** `tenacity` (retry logic for API calls)

## 📦 Установка и запуск

1. Склонируйте репозиторий:
   ```bash
   git clone [https://github.com/izu4751/network-automation-bot.git](https://github.com/izu4751/network-automation-bot.git)

2. Установите зависимости: pip install aiogram aiohttp feedparser beautifulsoup4 diskcache litellm tenacity

3. Настройте API-ключи в коде (или через переменные окружения).
4. Запустите бота: python main.py

📈 Результаты реализации
Полностью автоматизирован процесс наполнения новостного канала.

Реализована отказоустойчивая архитектура взаимодействия с нейросетями.

Внедрена система лимитов (Daily Limits), оптимизирующая расходы на API-запросы.
