"""add documents.processing_attempts

Revision ID: c5e90b1d4f27
Revises: a3c1f7d20b84
Create Date: 2026-12-18 00:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c5e90b1d4f27'
down_revision: Union[str, Sequence[str], None] = 'a3c1f7d20b84'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('documents', sa.Column('processing_attempts', sa.Integer(), nullable=False, server_default='0'))


def downgrade() -> None:
    op.drop_column('documents', 'processing_attempts')
