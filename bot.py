"""Telegram bot: accepts a .docx legal case and a .pdf contract,
asks an LLM to find gaps between them, and returns a PDF checklist report.
Also generates a legal case .docx from a text description via /newcase.
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import requests
import telebot
from telebot import apihelper, types

from config import Settings, load_settings
from document_extractor import extract_docx_text, extract_pdf_text, truncate
from llm_client import analyze_gaps
from report_builder import build_report
from case_builder import generate_case_data, build_case_docx

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("case_analyst_bot")


@dataclass
class UserSession:
    """In-memory state for a single chat."""
    case_path: Optional[str] = None
    case_filename: Optional[str] = None
    contract_path: Optional[str] = None
    contract_filename: Optional[str] = None
    work_dir: Optional[str] = None
    # State for /newcase flow
    awaiting_case_description: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def cleanup(self) -> None:
        for p in (self.case_path, self.contract_path):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        if self.work_dir and os.path.isdir(self.work_dir):
            try:
                os.rmdir(self.work_dir)
            except OSError:
                pass
        self.case_path = None
        self.case_filename = None
        self.contract_path = None
        self.contract_filename = None
        self.work_dir = None


_sessions: dict[int, UserSession] = {}
_sessions_lock = threading.Lock()


def get_session(chat_id: int) -> UserSession:
    with _sessions_lock:
        session = _sessions.get(chat_id)
        if session is None:
            session = UserSession()
            _sessions[chat_id] = session
        return session


def _ensure_workdir(session: UserSession) -> str:
    if not session.work_dir or not os.path.isdir(session.work_dir):
        session.work_dir = tempfile.mkdtemp(prefix="case_analyst_")
    return session.work_dir


def _status_text(session: UserSession) -> str:
    case_ok = "✅" if session.case_path else "⬜"
    contract_ok = "✅" if session.contract_path else "⬜"
    return (
        f"{case_ok} Кейс (.docx): "
        f"{session.case_filename or 'не загружен'}\n"
        f"{contract_ok} Договор (.pdf): "
        f"{session.contract_filename or 'не загружен'}"
    )


def _help_text() -> str:
    return (
        "👋 Это бот-аналитик юридических кейсов.\n\n"
        "📥 <b>Анализ договора:</b>\n"
        "1. Пришлите <b>кейс в формате .docx</b> (как документ).\n"
        "2. Пришлите <b>договор в формате .pdf</b> (как документ).\n"
        "3. Я верну PDF-отчёт — чек-лист разрывов между договором и кейсом.\n\n"
        "✍️ <b>Генерация кейса:</b>\n"
        "Используйте /newcase — я попрошу описать правовую проблему и "
        "сформирую готовый юридический кейс в формате .docx.\n\n"
        "Команды:\n"
        "/start — показать это сообщение\n"
        "/status — показать, какие файлы уже загружены\n"
        "/reset — удалить загруженные файлы и начать заново\n"
        "/newcase — сгенерировать новый юридический кейс (.docx)"
    )


def build_bot(settings: Settings) -> telebot.TeleBot:
    bot = telebot.TeleBot(settings.telegram_token, parse_mode="HTML")

    @bot.message_handler(commands=["start", "help"])
    def cmd_start(message: types.Message) -> None:
        bot.send_message(message.chat.id, _help_text())
        bot.send_message(message.chat.id, _status_text(get_session(message.chat.id)))

    @bot.message_handler(commands=["status"])
    def cmd_status(message: types.Message) -> None:
        bot.send_message(message.chat.id, _status_text(get_session(message.chat.id)))

    @bot.message_handler(commands=["reset"])
    def cmd_reset(message: types.Message) -> None:
        session = get_session(message.chat.id)
        with session.lock:
            session.cleanup()
            session.awaiting_case_description = False
        bot.send_message(message.chat.id, "🧹 Состояние очищено. Пришлите новый кейс (.docx) и договор (.pdf).")

    @bot.message_handler(commands=["newcase"])
    def cmd_newcase(message: types.Message) -> None:
        session = get_session(message.chat.id)
        with session.lock:
            session.awaiting_case_description = True
        bot.send_message(
            message.chat.id,
            "✍️ Опишите правовую проблему в свободной форме.\n\n"
            "Например: <i>«Страховщик при расчёте выплаты применил коэффициент "
            "износа, хотя при заключении договора использовал рыночную стоимость. "
            "Страхователь — физическое лицо, объект — автомобиль КАСКО.»</i>\n\n"
            "Я сформирую юридический кейс по шаблонам нормативной цепочки (A→B→C) "
            "и верну готовый .docx файл.",
        )

    @bot.message_handler(content_types=["document"])
    def on_document(message: types.Message) -> None:
        session = get_session(message.chat.id)
        document = message.document
        if document is None:
            return

        filename = document.file_name or ""
        lower = filename.lower()
        is_docx = lower.endswith(".docx")
        is_pdf = lower.endswith(".pdf")

        if not (is_docx or is_pdf):
            bot.reply_to(
                message,
                "❗ Поддерживаются только файлы <b>.docx</b> (кейс) и <b>.pdf</b> (договор).",
            )
            return

        try:
            file_info = bot.get_file(document.file_id)
            file_bytes = bot.download_file(file_info.file_path)
        except Exception as exc:
            logger.exception("Failed to download document")
            bot.reply_to(message, f"❌ Не удалось скачать файл: {exc}")
            return

        with session.lock:
            work_dir = _ensure_workdir(session)
            safe_name = Path(filename).name or ("case.docx" if is_docx else "contract.pdf")
            local_path = os.path.join(work_dir, safe_name)
            with open(local_path, "wb") as f:
                f.write(file_bytes)

            if is_docx:
                if session.case_path and os.path.exists(session.case_path) and session.case_path != local_path:
                    try:
                        os.remove(session.case_path)
                    except OSError:
                        pass
                session.case_path = local_path
                session.case_filename = safe_name
                bot.reply_to(message, f"📄 Кейс принят: <b>{safe_name}</b>")
            else:
                if session.contract_path and os.path.exists(session.contract_path) and session.contract_path != local_path:
                    try:
                        os.remove(session.contract_path)
                    except OSError:
                        pass
                session.contract_path = local_path
                session.contract_filename = safe_name
                bot.reply_to(message, f"📄 Договор принят: <b>{safe_name}</b>")

            ready = bool(session.case_path and session.contract_path)

        bot.send_message(message.chat.id, _status_text(session))

        if ready:
            threading.Thread(
                target=_run_analysis,
                args=(bot, settings, message.chat.id),
                daemon=True,
            ).start()

    @bot.message_handler(func=lambda m: True, content_types=["text"])
    def on_text(message: types.Message) -> None:
        session = get_session(message.chat.id)

        with session.lock:
            waiting = session.awaiting_case_description
            if waiting:
                session.awaiting_case_description = False

        if waiting:
            problem_text = message.text.strip()
            if len(problem_text) < 20:
                bot.reply_to(
                    message,
                    "❗ Описание слишком короткое. Попробуйте ещё раз — опишите проблему подробнее, "
                    "затем отправьте /newcase снова.",
                )
                return
            threading.Thread(
                target=_run_case_generation,
                args=(bot, settings, message.chat.id, problem_text),
                daemon=True,
            ).start()
        else:
            bot.reply_to(
                message,
                "Отправьте, пожалуйста, <b>кейс .docx</b> и <b>договор .pdf</b> как документы, "
                "или используйте /newcase для генерации нового кейса.\n"
                "Наберите /help, чтобы увидеть инструкцию.",
            )

    return bot


def _run_analysis(bot: telebot.TeleBot, settings: Settings, chat_id: int) -> None:
    session = get_session(chat_id)
    with session.lock:
        case_path = session.case_path
        case_filename = session.case_filename or ""
        contract_path = session.contract_path
        contract_filename = session.contract_filename or ""
        work_dir = session.work_dir

    if not (case_path and contract_path and work_dir):
        return

    status_msg = None
    try:
        status_msg = bot.send_message(chat_id, "⏳ Извлекаю текст из документов…")

        case_text = extract_docx_text(case_path)
        contract_text = extract_pdf_text(contract_path)

        if not case_text:
            bot.send_message(chat_id, "❌ Не удалось извлечь текст из кейса (.docx). Пришлите другой файл.")
            return
        if not contract_text:
            bot.send_message(chat_id, "❌ Не удалось извлечь текст из договора (.pdf). Возможно, это скан без OCR.")
            return

        case_text = truncate(case_text, settings.max_doc_chars)
        contract_text = truncate(contract_text, settings.max_doc_chars)

        bot.edit_message_text(
            "🤖 Отправляю документы в LLM и жду анализа… Это может занять 30–120 секунд.",
            chat_id=chat_id,
            message_id=status_msg.message_id,
        )

        analysis = analyze_gaps(case_text, contract_text, settings)

        bot.edit_message_text(
            "📝 Формирую PDF-отчёт…",
            chat_id=chat_id,
            message_id=status_msg.message_id,
        )

        output_path = os.path.join(work_dir, "gap_report.pdf")
        build_report(
            analysis,
            output_path,
            case_filename=case_filename,
            contract_filename=contract_filename,
        )

        with open(output_path, "rb") as f:
            bot.send_document(
                chat_id,
                f,
                visible_file_name="gap_report.pdf",
                caption="✅ Готово. Отчёт о разрывах между договором и кейсом.",
            )

        try:
            bot.delete_message(chat_id, status_msg.message_id)
        except Exception:
            pass

    except Exception as exc:
        logger.error("Analysis failed: %s\n%s", exc, traceback.format_exc())
        try:
            bot.send_message(chat_id, f"❌ Ошибка при анализе: {exc}")
        except Exception:
            pass
    finally:
        with session.lock:
            session.cleanup()


def _run_case_generation(
    bot: telebot.TeleBot,
    settings: Settings,
    chat_id: int,
    problem: str,
) -> None:
    """Generate a legal case .docx from a problem description and send it."""
    session = get_session(chat_id)
    status_msg = None
    work_dir = None
    try:
        work_dir = tempfile.mkdtemp(prefix="case_gen_")
        status_msg = bot.send_message(
            chat_id,
            "⏳ Генерирую юридический кейс… Это может занять 30–90 секунд.",
        )

        data = generate_case_data(problem, settings)

        bot.edit_message_text(
            "📝 Формирую .docx файл…",
            chat_id=chat_id,
            message_id=status_msg.message_id,
        )

        case_name = data.get("case_name", "юридический_кейс")
        safe_name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in case_name)
        safe_name = safe_name.strip()[:60] or "case"
        output_path = os.path.join(work_dir, f"{safe_name}.docx")

        build_case_docx(data, output_path)

        with open(output_path, "rb") as f:
            bot.send_document(
                chat_id,
                f,
                visible_file_name=f"{safe_name}.docx",
                caption=(
                    f"✅ Готово! Юридический кейс <b>{data.get('case_name', '')}</b> сформирован.\n"
                    f"Сфера: {data.get('regulation_area', '—')}"
                ),
            )

        try:
            bot.delete_message(chat_id, status_msg.message_id)
        except Exception:
            pass

    except Exception as exc:
        logger.error("Case generation failed: %s\n%s", exc, traceback.format_exc())
        try:
            bot.send_message(chat_id, f"❌ Ошибка при генерации кейса: {exc}")
        except Exception:
            pass
    finally:
        # Cleanup temp dir
        if work_dir and os.path.isdir(work_dir):
            import shutil
            try:
                shutil.rmtree(work_dir, ignore_errors=True)
            except Exception:
                pass


def _configure_network(settings: Settings) -> None:
    """Apply proxy settings and tuned timeouts for Telegram API calls."""
    if settings.telegram_proxy:
        apihelper.proxy = {
            "http": settings.telegram_proxy,
            "https": settings.telegram_proxy,
        }
        logger.info("Telegram proxy configured: %s", settings.telegram_proxy)

    apihelper.CONNECT_TIMEOUT = 20
    apihelper.READ_TIMEOUT = 60
    apihelper.RETRY_ON_ERROR = True


def _ensure_single_instance(bot: telebot.TeleBot) -> None:
    """Drop webhook and any pending updates so only one poller is active."""
    for attempt in range(3):
        try:
            bot.remove_webhook()
            try:
                bot.delete_webhook(drop_pending_updates=True)
            except TypeError:
                bot.delete_webhook()
            return
        except Exception as exc:
            logger.warning("remove_webhook attempt %d failed: %s", attempt + 1, exc)
            time.sleep(2 * (attempt + 1))


def main() -> None:
    settings = load_settings()
    _configure_network(settings)

    bot = build_bot(settings)
    _ensure_single_instance(bot)

    logger.info("Bot is starting. Model=%s", settings.llm_model)

    backoff = 5
    while True:
        try:
            bot.infinity_polling(
                skip_pending=True,
                timeout=60,
                long_polling_timeout=30,
                logger_level=logging.ERROR,
            )
            break
        except (requests.exceptions.RequestException, ConnectionError) as exc:
            logger.error("Polling network error: %s. Reconnecting in %ds…", exc, backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
        except KeyboardInterrupt:
            logger.info("Interrupted by user, shutting down.")
            break
        except Exception as exc:
            logger.exception("Unexpected polling error: %s. Reconnecting in %ds…", exc, backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
        else:
            backoff = 5


if __name__ == "__main__":
    main()
