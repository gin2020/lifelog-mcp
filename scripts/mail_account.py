"""Run interactively on the trusted server, never via an MCP tool."""

import argparse
import getpass
import sys
import warnings
from uuid import UUID

from sqlalchemy import select

from app.core.dependencies import get_default_user_id
from app.db.database import SessionLocal
from app.db.models.user import User
from app.mail.accounts import provision
from app.mail.security import MailError, cipher


def main():
    parser = argparse.ArgumentParser(description="Подключить или обновить Яндекс.Почту")
    parser.add_argument("--user-uuid", type=UUID, help="Владелец LifeLog (по умолчанию bootstrap)")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("Требуется интерактивный терминал")
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        cipher()
        with SessionLocal.begin() as db:
            owner = db.scalar(select(User.id).where(User.uuid == args.user_uuid, User.is_active.is_(True))) \
                if args.user_uuid else get_default_user_id(db)
            if owner is None:
                raise MailError("owner_not_found")
            print(f"Внутренний ID владельца LifeLog: {owner}")
            email = input("Адрес Яндекс.Почты: ")
            name = input("Метка: ")
            password = getpass.getpass("Пароль приложения Яндекс ID: ")
            account = provision(db, owner, email, name, password)
        print(f"Подключено. account_id={account.id}")
        return 0
    except MailError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
    except Exception:
        print("Подключение не выполнено. Проверьте конфигурацию, терминал и БД.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
