"""Run the SQL junction contracts with GINO attribute aliases on PostgreSQL."""

import pytest

from quite_admin.adapters.gino import GinoAdapter
from tests.test_sql_junctions import (  # noqa: F401
    test_edit_preserves_retained_pairs_and_rejects_mismatched_scope,
    test_reverse_junction_respects_shared_columns_and_rolls_back_creation,
)


@pytest.fixture
async def junction_backend(db):
    class Author(db.Model):
        __tablename__ = "authors"
        team = db.Column("author_team", db.Integer, primary_key=True)
        id = db.Column("author_id", db.Integer, primary_key=True)
        name = db.Column(db.String(50))

    class Book(db.Model):
        __tablename__ = "books"
        office = db.Column("book_team", db.Integer, primary_key=True)
        id = db.Column("book_id", db.Integer, primary_key=True)
        name = db.Column(db.String(50))

    class Membership(db.Model):
        __tablename__ = "memberships"
        scope = db.Column("team_id", db.Integer, primary_key=True)
        writer = db.Column("writer_id", db.Integer, primary_key=True)
        volume = db.Column("volume_id", db.Integer, primary_key=True)
        __table_args__ = (
            db.ForeignKeyConstraint(
                ["team_id", "writer_id"], ["authors.author_team", "authors.author_id"]
            ),
            db.ForeignKeyConstraint(["team_id", "volume_id"], ["books.book_team", "books.book_id"]),
        )

    class Note(db.Model):
        __tablename__ = "notes"
        id = db.Column(db.Integer, primary_key=True)
        scope = db.Column(db.Integer)
        writer = db.Column(db.Integer)
        volume = db.Column(db.Integer)
        __table_args__ = (
            db.ForeignKeyConstraint(
                ["scope", "writer", "volume"],
                ["memberships.team_id", "memberships.writer_id", "memberships.volume_id"],
                ondelete="CASCADE",
            ),
        )

    await db.gino.create_all()
    models = [Author, Book, Membership, Note]
    return GinoAdapter(db, models=models), {model.__tablename__: model for model in models}
