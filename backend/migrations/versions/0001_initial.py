"""Initial schema: 9 tables, constraints, indexes.

Revision ID: 0001_initial
Revises:
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # btree_gist lets one GiST index combine "=" on room_id with "&&" on a time range.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("password_hash", sa.String(100), nullable=False),
        sa.Column("full_name", sa.String(120), nullable=False),
        sa.Column("role", sa.String(10), nullable=False, server_default="user"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("role IN ('user', 'admin')", name="ck_users_role"),
    )
    # Case-insensitive uniqueness: Alice@x.kz and alice@x.kz are the same account.
    op.create_index("uq_users_email_lower", "users", [sa.text("lower(email)")], unique=True)

    op.create_table(
        "buildings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("code", sa.String(10), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("address", sa.String(200)),
    )

    op.create_table(
        "rooms",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("building_id", sa.Integer, sa.ForeignKey("buildings.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("number", sa.String(20), nullable=False),
        sa.Column("capacity", sa.SmallInteger, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("building_id", "number", name="uq_rooms_building_number"),
        sa.CheckConstraint("capacity BETWEEN 1 AND 1000", name="ck_rooms_capacity"),
    )
    op.create_index("ix_rooms_capacity", "rooms", ["capacity"], postgresql_where=sa.text("is_active"))

    op.create_table(
        "equipment",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("code", sa.String(30), nullable=False, unique=True),
        sa.Column("name", sa.String(80), nullable=False),
    )

    op.create_table(
        "room_equipment",
        sa.Column("room_id", sa.Integer, sa.ForeignKey("rooms.id", ondelete="CASCADE"), primary_key=True),
        sa.Column(
            "equipment_id", sa.Integer, sa.ForeignKey("equipment.id", ondelete="RESTRICT"), primary_key=True
        ),
        sa.Column("quantity", sa.SmallInteger, nullable=False, server_default="1"),
        sa.CheckConstraint("quantity > 0", name="ck_room_equipment_qty"),
    )
    # Reverse lookup "which rooms have a projector" uses this index (PK covers room_id first).
    op.create_index("ix_room_equipment_equipment", "room_equipment", ["equipment_id"])

    op.create_table(
        "bookings",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("room_id", sa.Integer, sa.ForeignKey("rooms.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("kind", sa.String(12), nullable=False, server_default="regular"),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("attendees", sa.SmallInteger, nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="confirmed"),
        sa.Column("checked_in_at", sa.DateTime(timezone=True)),
        sa.Column("cancelled_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("ends_at > starts_at", name="ck_bookings_period"),
        sa.CheckConstraint("attendees > 0", name="ck_bookings_attendees"),
        sa.CheckConstraint(
            "status IN ('confirmed', 'checked_in', 'cancelled', 'no_show')", name="ck_bookings_status"
        ),
        sa.CheckConstraint("kind IN ('regular', 'maintenance')", name="ck_bookings_kind"),
    )
    # THE double-booking guard. Two active bookings of the same room can never overlap,
    # no matter how many backend replicas race. Enforced by PostgreSQL itself (SQLSTATE 23P01).
    # Half-open range '[)' lets 10:00-11:00 and 11:00-12:00 coexist.
    op.execute(
        """
        ALTER TABLE bookings ADD CONSTRAINT ex_bookings_no_overlap
        EXCLUDE USING gist (
            room_id WITH =,
            tstzrange(starts_at, ends_at, '[)') WITH &&
        ) WHERE (status IN ('confirmed', 'checked_in'))
        """
    )
    # "My bookings" and the per-user quota count.
    op.create_index("ix_bookings_user_starts", "bookings", ["user_id", "starts_at"])
    # Worker scan for no-shows: only confirmed rows, ordered by start.
    op.create_index(
        "ix_bookings_confirmed_starts",
        "bookings",
        ["starts_at"],
        postgresql_where=sa.text("status = 'confirmed'"),
    )

    op.create_table(
        "booking_events",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column(
            "booking_id", sa.BigInteger, sa.ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("actor_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("from_status", sa.String(12)),
        sa.Column("to_status", sa.String(12), nullable=False),
        sa.Column("reason", sa.String(200)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_booking_events_booking", "booking_events", ["booking_id"])

    op.create_table(
        "idempotency_keys",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("endpoint", sa.String(120), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status_code", sa.SmallInteger),
        sa.Column("response_body", postgresql.JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "key", name="uq_idempotency_user_key"),
    )
    op.create_index("ix_idempotency_created", "idempotency_keys", ["created_at"])

    op.create_table(
        "notifications",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("booking_id", sa.BigInteger, sa.ForeignKey("bookings.id", ondelete="CASCADE")),
        sa.Column("type", sa.String(40), nullable=False),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("status", sa.String(10), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.SmallInteger, nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('pending', 'sent', 'failed')", name="ck_notifications_status"),
    )
    op.create_index("ix_notifications_user", "notifications", ["user_id", "created_at"])
    op.create_index(
        "ix_notifications_pending",
        "notifications",
        ["created_at"],
        postgresql_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    for table in (
        "notifications",
        "idempotency_keys",
        "booking_events",
        "bookings",
        "room_equipment",
        "equipment",
        "rooms",
        "buildings",
        "users",
    ):
        op.drop_table(table)
