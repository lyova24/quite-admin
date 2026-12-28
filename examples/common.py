"""Local demo only. Production applications supply their own models and DB lifespan."""

from __future__ import annotations

import os
import secrets
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Table,
    Text,
    Time,
    create_engine,
    func,
    select,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, sessionmaker

from examples.base import Base
from examples.showcase import configure_showcase, seed_showcase
from examples.tour import DemoAdmin
from quite_admin import FieldOptions, ModelOptions, PasswordAuth, RecordAction
from quite_admin.adapters.sqlalchemy import SQLAlchemyAdapter

product_tags = Table(
    "product_tags",
    Base.metadata,
    Column("product_id", ForeignKey("products.id"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id"), primary_key=True),
)


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(180), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC))
    orders: Mapped[list[Order]] = relationship(back_populates="customer")
    profile: Mapped[CustomerProfile | None] = relationship(back_populates="customer")


class CustomerProfile(Base):
    __tablename__ = "customer_profiles"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int | None] = mapped_column(ForeignKey("customers.id"), unique=True)
    address: Mapped[str] = mapped_column(String(200))
    customer: Mapped[Customer | None] = relationship(back_populates="profile")


class Tag(Base):
    __tablename__ = "tags"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60), unique=True)
    products: Mapped[list[Product]] = relationship(secondary=product_tags, back_populates="tags")


class Product(Base):
    __tablename__ = "products"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    category: Mapped[str] = mapped_column(String(80))
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    stock: Mapped[int] = mapped_column(default=0)
    active: Mapped[bool] = mapped_column(default=True)
    attributes: Mapped[dict] = mapped_column(JSON, default=dict)
    tags: Mapped[list[Tag]] = relationship(secondary=product_tags, back_populates="products")


class ProductValues(BaseModel):
    # Other model fields still use their regular form parsers and permissions.
    model_config = ConfigDict(extra="allow")
    price: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    stock: int | None = Field(default=None, ge=0, le=2_147_483_647)


class OrderValues(BaseModel):
    model_config = ConfigDict(extra="allow")
    total: Decimal | None = Field(default=None, max_digits=10, decimal_places=2)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    status: Mapped[str] = mapped_column(String(40), default="pending")
    total: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=lambda: datetime.now(UTC))
    customer: Mapped[Customer] = relationship(back_populates="orders")


class Note(Base):
    __tablename__ = "notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    pinned: Mapped[bool] = mapped_column(default=False)


class Schedule(Base):
    __tablename__ = "schedules"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    day: Mapped[date] = mapped_column(Date)
    starts_at: Mapped[datetime] = mapped_column(DateTime)
    reminder_at: Mapped[time | None] = mapped_column(Time, nullable=True)
    approved: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    settings: Mapped[dict] = mapped_column(JSON, default=dict)


def make_demo():
    engine = create_engine(os.getenv("QUITE_ADMIN_DEMO_DB", "sqlite:///quite-admin-demo.db"))
    sessions = sessionmaker(engine)
    adapter = SQLAlchemyAdapter(sessions, base=Base)
    password = os.environ["QUITE_ADMIN_PASSWORD"]
    admin = DemoAdmin(
        auth=PasswordAuth.single_user("admin", password),
        secret_key=os.getenv("QUITE_ADMIN_SECRET", secrets.token_urlsafe(48)),
        adapters=[adapter],
        templates_dir=Path(__file__).parent / "templates",
        title=os.getenv("QUITE_ADMIN_TITLE", "Quite Admin"),
        language=os.getenv("QUITE_ADMIN_LANGUAGE", "en"),
        history_level="audit",
        secure_cookies=False,  # This example runs over localhost HTTP.
    )
    admin.register(Customer, options=ModelOptions(group="Sales", readonly_fields=("joined_at",)))
    admin.register(CustomerProfile, options=ModelOptions(group="Sales"))
    admin.register(
        Order,
        options=ModelOptions(
            group="Sales",
            record_label="id",
            readonly_fields=("created_at",),
            pagination="cursor",
            import_fields=("status", "total"),
            aggregate_fields=("total",),
            group_by_fields=("status",),
            create_schema=OrderValues,
            update_schema=OrderValues,
            import_relations={"customer": ("name", "email")},
        ),
    )
    admin.register(Tag, options=ModelOptions(group="Catalog"))

    async def deactivate_product(operation):
        return await adapter.update(operation.model, operation.key, {"active": False})

    admin.register(
        Product,
        options=ModelOptions(
            group="Catalog",
            list_fields=("id", "name", "category", "price", "stock", "active"),
            import_fields=("name", "category", "price", "stock", "active"),
            aggregate_fields=("price", "stock"),
            group_by_fields=("category", "active"),
            create_schema=ProductValues,
            update_schema=ProductValues,
            fields={"stock": FieldOptions(help_text="Available units in the warehouse.")},
            bulk_all=True,
            bulk_actions=(RecordAction("deactivate", "Deactivate products", deactivate_product),),
        ),
    )
    admin.register(Note, options=ModelOptions(group="Workspace"))
    admin.register(
        Schedule,
        options=ModelOptions(
            group="Workspace",
            list_fields=("id", "title", "day", "starts_at", "reminder_at", "approved"),
            fields={
                "day": FieldOptions(label="Дата" if admin.language == "ru" else "Date"),
                "starts_at": FieldOptions(
                    label="Дата и время" if admin.language == "ru" else "Date and time",
                    help_text="Naive local time; microseconds are preserved.",
                ),
                "reminder_at": FieldOptions(label="Время" if admin.language == "ru" else "Time"),
                "approved": FieldOptions(help_text="None means this event is awaiting review."),
            },
        ),
    )
    configure_showcase(admin, adapter)

    return admin, engine, sessions


def seed(engine, sessions):
    Base.metadata.create_all(engine)
    with sessions.begin() as session:
        seed_showcase(session)
        if not session.scalar(select(func.count()).select_from(Schedule)):
            today = datetime.now(UTC).date()
            for index, title in enumerate(
                (
                    "Catalog launch",
                    "Stock review",
                    "Customer workshop",
                    "Shipping window",
                    "Team demo",
                    "Follow-up",
                )
            ):
                day = today + timedelta(days=index - 1)
                session.add(
                    Schedule(
                        title=title,
                        day=day,
                        starts_at=datetime.combine(day, time(10 + index, 30, 0, 123456)),
                        reminder_at=time(9, 15, 0, 654321) if index % 2 == 0 else None,
                        approved=(None, True, False)[index % 3],
                        description="Review the checklist.\nShare the outcome with the team.",
                        settings={"room": "Studio", "capacity": 12, "remote": True},
                    )
                )
        if session.scalar(select(func.count()).select_from(Product)):
            _seed_relationships(session)
            return
        session.add_all(
            [
                Customer(name="Alex Morgan", email="alex@example.com"),
                Customer(name="Jamie Park", email="jamie@example.com"),
                Customer(name="Sam Rivera", email="sam@example.com", active=False),
                Customer(name="Robin Chen", email="robin@example.com"),
                Customer(name="Taylor Reed", email="taylor@example.com"),
                Customer(name="Jordan Ellis", email="jordan@example.com"),
            ]
        )
        session.add_all(
            [
                Product(
                    name="Everyday notebook",
                    category="Stationery",
                    price=Decimal("18.00"),
                    stock=124,
                ),
                Product(
                    name="Ceramic pour-over", category="Kitchen", price=Decimal("42.00"), stock=38
                ),
                Product(
                    name="Linen tote", category="Accessories", price=Decimal("24.00"), stock=86
                ),
                Product(
                    name="Desk organizer", category="Workspace", price=Decimal("36.00"), stock=52
                ),
                Product(name="Morning blend", category="Coffee", price=Decimal("16.50"), stock=210),
                Product(
                    name="Brass bookmark",
                    category="Stationery",
                    price=Decimal("12.00"),
                    stock=0,
                    active=False,
                ),
                Product(name="Glass carafe", category="Kitchen", price=Decimal("28.00"), stock=67),
                Product(
                    name="Weekly planner", category="Stationery", price=Decimal("22.00"), stock=95
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                Order(
                    customer_id=index % 6 + 1,
                    total=Decimal("42.00"),
                    status="completed" if index % 2 else "pending",
                )
                for index in range(8)
            ]
        )
        session.add(
            Note(title="Welcome to Quite Admin", body="Make yourself at home.", pinned=True)
        )
        _seed_relationships(session)


def _seed_relationships(session):
    if not session.scalar(select(func.count()).select_from(Tag)):
        tags = [Tag(name=name) for name in ("Popular", "New", "Gift", "Sale")]
        session.add_all(tags)
        for index, product in enumerate(session.scalars(select(Product).order_by(Product.id))):
            product.tags = tags[index % len(tags) : index % len(tags) + 2]
    if not session.scalar(select(func.count()).select_from(CustomerProfile)):
        for index, customer in enumerate(
            session.scalars(select(Customer).order_by(Customer.id).limit(3))
        ):
            session.add(CustomerProfile(customer=customer, address=f"Example street {index + 1}"))
