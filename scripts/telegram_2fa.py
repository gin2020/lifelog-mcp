"""Submit Telegram's cloud password locally, outside MCP and chat."""

import argparse
import asyncio
import getpass
import sys
import warnings
from uuid import UUID

from app.db.database import SessionLocal
from app.db.models.user import User
from app.services.telegram_user_auth import TelegramUserAuthError, TelegramUserAuthService


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Завершить вход в Telegram через локальный терминал")
    parser.add_argument("--user-id", type=int, required=True, help="Внутренний ID пользователя LifeLog")
    parser.add_argument("--flow-id", type=UUID, required=True, help="UUID текущей попытки входа")
    args = parser.parse_args(argv)
    if not sys.stdin.isatty():
        parser.error("Требуется интерактивный терминал")
    try:
        service = TelegramUserAuthService()
        with SessionLocal() as db:
            owner = db.get(User, args.user_id)
            if owner is None or not owner.is_active:
                raise TelegramUserAuthError("Inactive or unknown owner")
        service.password_flow(args.user_id, args.flow_id)
        with warnings.catch_warnings():
            # Never fall back to a visible input prompt.
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Облачный пароль Telegram: ")
        try:
            result = asyncio.run(service.submit_2fa(args.user_id, args.flow_id, password))
        finally:
            del password
        print(f"connected (account_id={result['account_id']})")
        return 0
    except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        print("Скрытый ввод прерван или недоступен.", file=sys.stderr)
    except TelegramUserAuthError as error:
        if error.code == "password_invalid":
            message = "Неверный пароль. Повторите команду с тем же flow_id до истечения срока."
        elif error.code == "flood_wait":
            message = f"Повторите через {error.retry_after} с." if error.retry_after else "Повторите позже."
        elif error.code in {"expired", "session_invalid", "auth_restart", "qr_expired", "qr_invalid", "phone_code_expired"}:
            message = "Срок входа истёк или попытки исчерпаны. Начните вход заново."
        elif error.code in {"already_linked", "identity_changed", "label_in_use"}:
            message = "Конфликт аккаунта или метки. Проверьте подключённые аккаунты."
        else:
            message = "Проверьте пользователя, flow_id и статус password_required."
        print(message, file=sys.stderr)
    except Exception:
        print("Не удалось завершить вход. Проверьте конфигурацию и доступность сервиса.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
