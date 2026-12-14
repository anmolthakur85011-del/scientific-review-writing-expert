"""Create or reconcile the application schema, including research job tracking.

For existing MVP databases, SQLAlchemy create_all is check-first and preserves
existing tables/data while adding newly introduced tables. Subsequent schema
changes should use explicit Alembic revisions.
"""
from alembic import op
from app.database import Base
from app import models  # noqa: F401
revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)

def downgrade():
    # Intentionally non-destructive: this baseline may be applied to an existing
    # user's database. Use explicit table-specific revisions for future downgrades.
    pass
