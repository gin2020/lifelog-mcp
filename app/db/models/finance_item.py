"""ORM-модель позиции финансового события."""

from decimal import Decimal
from enum import Enum

from sqlalchemy import (
    BigInteger,
    Enum as SqlEnum,
    ForeignKey,
    Identity,
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.database import Base
from app.db.types import PrimaryKeyInteger


class FinanceCategory(str, Enum):
    """Категория товара, услуги или дохода.

    taxi_income — доход водителя от заказов такси, taxi_commission — пополнение
    баланса агрегатора, taxi_tax — фактически уплаченный НПД, taxi_fuel —
    топливо для работы в такси. Поездки пассажира относятся к transport.
    """

    DAIRY = "dairy"
    MEAT = "meat"
    VEGETABLES = "vegetables"
    FRUITS = "fruits"
    GROCERY = "grocery"
    DRINKS = "drinks"
    ALCOHOL = "alcohol"
    TOBACCO = "tobacco"
    HOUSEHOLD = "household"
    MEDICINE = "medicine"
    TRANSPORT = "transport"
    ONLINE_PAYMENTS = "online_payments"
    HOME = "home"
    SALARY = "salary"
    PART_TIME = "part_time"
    GIFT = "gift"
    OTHER = "other"
    TAXI_INCOME = "taxi_income"
    TAXI_COMMISSION = "taxi_commission"
    TAXI_TAX = "taxi_tax"
    TAXI_FUEL = "taxi_fuel"


class FinanceItem(Base):
    """Позиция финансового события."""

    __tablename__ = "finance_items"

    id: Mapped[int] = mapped_column(
        PrimaryKeyInteger,
        Identity(),
        primary_key=True,
    )

    event_id: Mapped[int] = mapped_column(
        ForeignKey(
            "finance_events.id",
            ondelete="CASCADE",
        )
    )

    name: Mapped[str] = mapped_column(
        String(255)
    )

    category: Mapped[FinanceCategory] = mapped_column(
        SqlEnum(FinanceCategory),
        default=FinanceCategory.OTHER,
    )

    quantity: Mapped[Decimal] = mapped_column(
        Numeric(10, 3)
    )

    unit: Mapped[str] = mapped_column(
        String(32)
    )

    total_price: Mapped[Decimal] = mapped_column(
        Numeric(12, 2)
    )

    event: Mapped["FinanceEvent"] = relationship(
        back_populates="items",
    )
