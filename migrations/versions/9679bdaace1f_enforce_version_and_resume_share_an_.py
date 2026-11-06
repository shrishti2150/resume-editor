"""enforce version and resume share an owner

A version's (resume_id, user_id) must match its resume's (id, user_id), so the
database itself rejects a version pointing at another user's resume.

Revision ID: 9679bdaace1f
Revises: 8edee662ebc4
Create Date: 2026-11-06 14:18:48.827324

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = '9679bdaace1f'
down_revision: Union[str, Sequence[str], None] = '8edee662ebc4'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# The single-column FK from 8edee662ebc4 was created without a name. In SQLite batch
# mode a naming convention lets us address it; Postgres names it automatically.
_SQLITE_FK_CONVENTION = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}
_OLD_FK_SQLITE = "fk_version_resume_id_resume"
_OLD_FK_DEFAULT = "version_resume_id_fkey"


def _old_fk_name() -> str:
    return _OLD_FK_SQLITE if op.get_bind().dialect.name == "sqlite" else _OLD_FK_DEFAULT


def upgrade() -> None:
    with op.batch_alter_table('resume', schema=None) as batch_op:
        batch_op.create_unique_constraint('uq_resume_id_user_id', ['id', 'user_id'])

    with op.batch_alter_table(
        'version', schema=None, naming_convention=_SQLITE_FK_CONVENTION
    ) as batch_op:
        batch_op.drop_constraint(_old_fk_name(), type_='foreignkey')
        batch_op.create_foreign_key(
            'fk_version_resume_same_user',
            'resume',
            ['resume_id', 'user_id'],
            ['id', 'user_id'],
            ondelete='CASCADE',
        )


def downgrade() -> None:
    with op.batch_alter_table('version', schema=None) as batch_op:
        batch_op.drop_constraint('fk_version_resume_same_user', type_='foreignkey')
        batch_op.create_foreign_key(
            _old_fk_name(), 'resume', ['resume_id'], ['id'], ondelete='CASCADE'
        )

    with op.batch_alter_table('resume', schema=None) as batch_op:
        batch_op.drop_constraint('uq_resume_id_user_id', type_='unique')
