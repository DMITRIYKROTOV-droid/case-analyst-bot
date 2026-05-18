# Case Analyst Bot

Telegram-бот для юридического анализа: сравнивает кейс с договором и выявляет разрывы.

## Возможности

- **Анализ разрывов** — загрузите `.docx` кейс и `.pdf` договор, бот вернёт PDF-отчёт с чек-листом несоответствий
- **Генерация кейса** — команда `/newcase`: опишите правовую проблему текстом, бот сформирует полный юридический кейс в формате `.docx` по шаблонам нормативной цепочки (A → B → C) и 11 разделам

## Установка

```bash
git clone https://github.com/DMITRIYKROTOV-droid/case-analyst-bot.git
cd case-analyst-bot
pip install -r requirements.txt
cp .env.example .env
# Отредактируйте .env
python bot.py
```

## Конфигурация (.env)

```env
TELEGRAM_BOT_TOKEN=your_token
ROUTERAI_API_KEY=your_key
LLM_MODEL=deepseek/deepseek-v4-pro   # опционально
TELEGRAM_PROXY=                       # опционально
LLM_PROXY=                            # опционально
LLM_TIMEOUT=300                       # опционально
```

## Команды бота

| Команда | Описание |
|---|---|
| `/start` | Инструкция |
| `/status` | Какие файлы уже загружены |
| `/reset` | Очистить сессию |
| `/newcase` | Сгенерировать новый кейс (.docx) |

## Как работает /newcase

1. Пользователь вводит `/newcase`
2. Бот просит описать правовую проблему свободным текстом
3. LLM заполняет шаблон нормативной цепочки (A → B → C) и 11 разделов кейса
4. Бот возвращает готовый `.docx` файл

## Структура проекта

```
bot.py               — основной бот, хендлеры
case_builder.py      — генерация кейса через LLM + сборка .docx
llm_client.py        — анализ разрывов через LLM
report_builder.py    — сборка PDF-отчёта
document_extractor.py — извлечение текста из .docx и .pdf
config.py            — настройки из .env
requirements.txt     — зависимости
```

## Зависимости

- `pyTelegramBotAPI` — Telegram Bot API
- `python-docx` — работа с .docx
- `pdfplumber` — извлечение текста из PDF
- `reportlab` — генерация PDF-отчётов
- `requests` — HTTP-клиент для LLM API
