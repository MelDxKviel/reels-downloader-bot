"""Bot handlers."""

from aiogram import Router

from .admin import router as admin_router
from .admin_cookies import router as admin_cookies_router
from .batch import router as batch_router
from .common import router as common_router
from .download import router as download_router
from .download_cmd import router as download_cmd_router
from .gif import router as gif_router
from .inline import router as inline_router
from .language import router as language_router
from .mp3 import router as mp3_router
from .round import router as round_router
from .trim import router as trim_router
from .voice import router as voice_router


def get_main_router() -> Router:
    """Создает и возвращает главный роутер со всеми обработчиками."""
    main_router = Router()

    # Подключаем роутеры в порядке приоритета
    main_router.include_router(admin_router)  # Админ-команды первые
    main_router.include_router(admin_cookies_router)
    main_router.include_router(language_router)  # /language и его callback
    main_router.include_router(common_router)  # Общие команды
    main_router.include_router(batch_router)  # /batch — до обработчиков ожидания ввода
    main_router.include_router(download_cmd_router)  # /download — до FSM-обработчиков gif/round/mp3
    main_router.include_router(trim_router)  # /trim — до обработчиков ожидания конвертаций
    main_router.include_router(mp3_router)  # /mp3 — до FSM-обработчиков gif/round/voice
    main_router.include_router(voice_router)  # /voice — до FSM-обработчиков gif/round
    main_router.include_router(gif_router)  # /gif — до FSM-обработчиков round
    main_router.include_router(round_router)  # /round — до общего обработчика URL
    main_router.include_router(download_router)  # Обработка URL последняя
    main_router.include_router(inline_router)  # Inline-режим (inline_query/chosen_inline_result)

    return main_router
