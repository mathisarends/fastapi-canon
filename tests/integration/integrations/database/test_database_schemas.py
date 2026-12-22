import asyncio

import pytest
from dishka import Scope
from fastapi import FastAPI
from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from fastapi_canon import Composition, Feature
from fastapi_canon.errors import ConfigurationError
from fastapi_canon.integrations import AppIntegrations, FeatureIntegrations
from fastapi_canon.integrations.database import Database
from fastapi_canon.integrations.database.database import installed_database


class Schema(DeclarativeBase):
    pass


class User(Schema):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)


class Product(Schema):
    __tablename__ = "products"
    __table_args__ = ({"schema": "catalog"},)

    id: Mapped[int] = mapped_column(primary_key=True)


class Order(Schema):
    __tablename__ = "orders"
    __table_args__ = ({"schema": "sales"},)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    user: Mapped[User] = relationship()


class Line(Schema):
    __tablename__ = "lines"
    __table_args__ = ({"schema": "sales"},)

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("sales.orders.id"))
    product_id: Mapped[int] = mapped_column(ForeignKey("catalog.products.id"))
    order: Mapped[Order] = relationship()
    product: Mapped[Product] = relationship()


@pytest.fixture
def features() -> list[Feature]:
    return [
        Feature(name="accounts", integrations=FeatureIntegrations(tables=[User])),
        Feature(name="inventory", integrations=FeatureIntegrations(tables=[Product])),
        Feature(
            name="checkout", integrations=FeatureIntegrations(tables=[Order, Line])
        ),
    ]


async def test_original_mappings_join_across_flattened_schemas(
    features: list[Feature],
) -> None:
    composition = Composition(
        features=features,
        integrations=AppIntegrations(database=Database.for_test(flatten_schemas=True)),
    )
    async with asyncio.timeout(10), composition.container() as container:
        engine = await container.get(AsyncEngine)
        async with engine.connect() as connection:
            names = await connection.run_sync(
                lambda sync: inspect(sync).get_table_names()
            )
            assert names == ["lines", "orders", "products", "users"]
        async with container(scope=Scope.REQUEST) as writer:
            session = await writer.get(AsyncSession)
            session.add(Line(order=Order(user=User(id=1)), product=Product(id=2)))
        async with container(scope=Scope.REQUEST) as reader:
            fresh = await reader.get(AsyncSession)
            line = await fresh.scalar(
                select(Line)
                .join(Line.order)
                .join(Order.user)
                .join(Line.product)
                .where(User.id == 1, Product.id == 2)
            )
            assert line is not None
            assert line.product_id == 2

    app = Composition(
        features=features,
        integrations=AppIntegrations(
            database=Database(url="postgresql://localhost/test")
        ),
    ).build(FastAPI())
    installed = installed_database(app)
    assert installed is not None and installed.schema is not None
    assert set(installed.schema.metadata.tables) == {
        "users",
        "sales.orders",
        "sales.lines",
        "catalog.products",
    }


@pytest.mark.parametrize(
    ("model", "keys"),
    [
        (Order, {"user_id": 99}),
        (Line, {"order_id": 99, "product_id": 1}),
        (Line, {"order_id": 1, "product_id": 99}),
    ],
    ids=["default-schema", "same-schema", "other-schema"],
)
async def test_flattened_foreign_keys_are_enforced(
    features: list[Feature], model: type[Order] | type[Line], keys: dict[str, int]
) -> None:
    composition = Composition(
        features=features,
        integrations=AppIntegrations(database=Database.for_test(flatten_schemas=True)),
    )
    async with asyncio.timeout(10), composition.container() as container:
        async with container(scope=Scope.REQUEST) as writer:
            session = await writer.get(AsyncSession)
            session.add(
                Line(id=1, order=Order(id=1, user=User(id=1)), product=Product(id=1))
            )
        with pytest.raises(IntegrityError, match="FOREIGN KEY"):
            async with container(scope=Scope.REQUEST) as invalid:
                session = await invalid.get(AsyncSession)
                session.add(model(**keys))
                await session.flush()


@pytest.mark.parametrize(
    ("schema", "name"),
    [("shipping", "orders"), (None, "orders"), ("shipping", "Orders")],
    ids=["two-schemas", "default-schema", "sqlite-case"],
)
def test_flattening_reports_both_tables_and_their_owners(
    schema: str | None, name: str
) -> None:
    other = Table(name, MetaData(), Column("id", Integer), schema=schema)
    composition = Composition(
        features=[
            Feature(name="accounts", integrations=FeatureIntegrations(tables=[User])),
            Feature(name="checkout", integrations=FeatureIntegrations(tables=[Order])),
            Feature(name="dispatch", integrations=FeatureIntegrations(tables=[other])),
        ],
        integrations=AppIntegrations(database=Database.for_test(flatten_schemas=True)),
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    message = report.issues[0].message
    assert "'sales.orders'" in message and "'checkout'" in message
    assert repr(other.key) in message and "'dispatch'" in message


def test_flattening_cannot_substitute_a_target_from_another_schema() -> None:
    other = Table("products", MetaData(), Column("id", Integer), schema="warehouse")
    composition = Composition(
        features=[
            Feature(name="accounts", integrations=FeatureIntegrations(tables=[User])),
            Feature(name="warehouse", integrations=FeatureIntegrations(tables=[other])),
            Feature(
                name="checkout", integrations=FeatureIntegrations(tables=[Order, Line])
            ),
        ],
        integrations=AppIntegrations(database=Database.for_test(flatten_schemas=True)),
    )
    report = composition.check(FastAPI())
    assert [issue.code for issue in report.issues] == ["canon.database.E001"]
    assert "catalog.products.id" in report.issues[0].message


def test_postgres_test_database_refuses_flattening() -> None:
    with pytest.raises(ConfigurationError, match="SQLite"):
        Database.for_test(url="postgresql://localhost/test", flatten_schemas=True)
