"""Add processing status, error details, and updated_at tracking to documents.

Revision ID: 0002_admin_document_status
Revises: 0001_initial_schema
Create Date: 2026-11-28
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0002_admin_document_status"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add admin document processing status fields and backfill existing rows."""
    op.add_column(
        "documents",
        sa.Column("processing_status", sa.String(30), nullable=False, server_default="indexed"),
    )
    op.add_column(
        "documents",
        sa.Column("processing_error", sa.Text(), nullable=True),
    )
    op.add_column(
        "documents",
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("UPDATE documents SET updated_at = created_at WHERE updated_at IS NULL")
    op.alter_column("documents", "updated_at", nullable=False)
    op.create_index("ix_documents_processing_status", "documents", ["processing_status"])


def downgrade() -> None:
    """Remove admin document processing status columns."""
    op.drop_index("ix_documents_processing_status", table_name="documents")
    op.drop_column("documents", "updated_at")
    op.drop_column("documents", "processing_error")
    op.drop_column("documents", "processing_status")
