"""rename removable_media enum value to media

Revision ID: 5c1e8b3f7a20
Revises: 932bd017edaf
Create Date: 2027-01-01 11:20:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '5c1e8b3f7a20'
down_revision: Union[str, Sequence[str], None] = '932bd017edaf'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("ALTER TYPE assettype RENAME VALUE 'removable_media' TO 'media'")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("ALTER TYPE assettype RENAME VALUE 'media' TO 'removable_media'")
