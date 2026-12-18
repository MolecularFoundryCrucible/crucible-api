"""Lock the datasets before summing their file sizes, so concurrent file changes all count."""
from alembic import op

revision = "ba1d3e6ce8e1"
down_revision = "52572fc7af87"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Under READ COMMITTED an UPDATE that waits for a row lock keeps the snapshot it started with, so
    # its subquery misses files a concurrent transaction committed meanwhile. Locking first, in its own
    # statement, gives the UPDATE a snapshot taken after the lock.
    op.execute("""
        CREATE OR REPLACE FUNCTION public.refresh_dataset_size() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            changed integer[];
        BEGIN
            IF TG_OP = 'INSERT' THEN
                SELECT array_agg(DISTINCT dataset_id) INTO changed FROM new_files;
            ELSIF TG_OP = 'DELETE' THEN
                SELECT array_agg(DISTINCT dataset_id) INTO changed FROM old_files;
            ELSE
                SELECT array_agg(DISTINCT id) INTO changed FROM (
                    SELECT unnest(ARRAY[o.dataset_id, n.dataset_id]) AS id
                    FROM old_files o JOIN new_files n ON n.id = o.id
                    WHERE o.dataset_id IS DISTINCT FROM n.dataset_id OR o.size IS DISTINCT FROM n.size
                ) moved;
            END IF;
            IF changed IS NULL THEN
                RETURN NULL;
            END IF;
            PERFORM 1 FROM public.dataset WHERE id = ANY(changed) ORDER BY id FOR NO KEY UPDATE;
            UPDATE public.dataset d SET size = (SELECT sum(f.size) FROM public.associatedfile f WHERE f.dataset_id = d.id)
            WHERE d.id = ANY(changed);
            RETURN NULL;
        END
        $$
    """)
