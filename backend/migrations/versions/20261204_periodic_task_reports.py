"""Periodic personal task weekly & monthly report snapshots and delivery batches."""

import sqlalchemy as sa
from alembic import op

revision = "20261204_periodic_task_reports"
down_revision = "20261110_custom_roles"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "periodic_task_report_batches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("push_date", sa.Date(), nullable=False),
        sa.Column("batch_kind", sa.String(24), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cutoff_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cutoff_is_actual", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("generation_state", sa.String(24), nullable=False, server_default="ready"),
        sa.Column("generation_error", sa.Text(), nullable=True),
        sa.Column("notification_state", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("notification_error", sa.Text(), nullable=True),
        sa.Column("outbox_event_id", sa.String(36), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("message_title", sa.String(120), nullable=False, server_default=""),
        sa.Column("message_content", sa.Text(), nullable=False, server_default=""),
        sa.UniqueConstraint("push_date", "user_id", name="uq_periodic_report_batch_date_user"),
    )
    op.create_index("ix_periodic_report_batch_user", "periodic_task_report_batches", ["user_id", "push_date"])
    op.create_index("ix_periodic_report_batch_state", "periodic_task_report_batches", ["push_date", "notification_state"])

    op.create_table(
        "periodic_task_reports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "batch_id",
            sa.String(36),
            sa.ForeignKey("periodic_task_report_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("user_name", sa.String(120), nullable=False),
        sa.Column("push_date", sa.Date(), nullable=False),
        sa.Column("report_kind", sa.String(24), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("period_start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cutoff_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cutoff_is_actual", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("total_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("incomplete_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("not_due_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("excluded_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("closed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("assessed_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completion_rate", sa.Float(), nullable=True),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.UniqueConstraint("batch_id", "report_kind", name="uq_periodic_report_batch_kind"),
    )
    op.create_index("ix_periodic_report_user_date", "periodic_task_reports", ["user_id", "push_date"])


def downgrade():
    op.drop_index("ix_periodic_report_user_date", table_name="periodic_task_reports")
    op.drop_table("periodic_task_reports")
    op.drop_index("ix_periodic_report_batch_state", table_name="periodic_task_report_batches")
    op.drop_index("ix_periodic_report_batch_user", table_name="periodic_task_report_batches")
    op.drop_table("periodic_task_report_batches")
