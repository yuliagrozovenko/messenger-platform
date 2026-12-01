"""Recipient-bound one-use invitations, isolated by workspace RLS."""
import re
from alembic import op, context
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade():
    role = context.config.get_main_option('runtime_role', 'messenger_runtime')
    if not re.fullmatch(r'[a-z_][a-z0-9_]*', role):
        raise ValueError('unsafe role')
    op.create_table('workspace_invitations',
        sa.Column('id', sa.UUID, primary_key=True),
        sa.Column('tenant_id', sa.UUID, sa.ForeignKey('workspaces.id'), nullable=False),
        sa.Column('email', sa.Text, nullable=False), sa.Column('verifier', sa.String(64), nullable=False),
        sa.Column('role', sa.Text, nullable=False), sa.Column('all_accounts', sa.Boolean, nullable=False),
        sa.Column('account_ids', sa.ARRAY(sa.UUID), nullable=False),
        sa.Column('invited_by_user_id', sa.UUID, nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True)), sa.Column('revoked_at', sa.DateTime(timezone=True)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))
    op.execute('ALTER TABLE workspace_invitations ENABLE ROW LEVEL SECURITY')
    op.execute('ALTER TABLE workspace_invitations FORCE ROW LEVEL SECURITY')
    predicate = "tenant_id=NULLIF(current_setting('app.tenant_id',true),'')::uuid"
    op.execute(f'CREATE POLICY tenant_isolation ON workspace_invitations USING ({predicate}) WITH CHECK ({predicate})')
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON workspace_invitations TO "{role}"')


def downgrade():
    raise RuntimeError('Destructive downgrade disabled')
