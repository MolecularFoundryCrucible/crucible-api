"""Keep each dataset's size equal to the total size of its files, and index files by dataset."""
from alembic import op

revision = "52572fc7af87"
down_revision = "7b3e91d4c2a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_associatedfile_dataset_id", "associatedfile", ["dataset_id"])
    op.execute("""
        CREATE FUNCTION public.refresh_dataset_size() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                UPDATE public.dataset d SET size = (SELECT sum(f.size) FROM public.associatedfile f WHERE f.dataset_id = d.id)
                WHERE d.id IN (SELECT dataset_id FROM new_files);
            ELSIF TG_OP = 'DELETE' THEN
                UPDATE public.dataset d SET size = (SELECT sum(f.size) FROM public.associatedfile f WHERE f.dataset_id = d.id)
                WHERE d.id IN (SELECT dataset_id FROM old_files);
            ELSE
                UPDATE public.dataset d SET size = (SELECT sum(f.size) FROM public.associatedfile f WHERE f.dataset_id = d.id)
                WHERE d.id IN (
                    SELECT unnest(ARRAY[o.dataset_id, n.dataset_id])
                    FROM old_files o JOIN new_files n ON n.id = o.id
                    WHERE o.dataset_id IS DISTINCT FROM n.dataset_id OR o.size IS DISTINCT FROM n.size
                );
            END IF;
            RETURN NULL;
        END
        $$
    """)
    op.execute("CREATE TRIGGER dataset_size_after_insert AFTER INSERT ON public.associatedfile REFERENCING NEW TABLE AS new_files FOR EACH STATEMENT EXECUTE FUNCTION public.refresh_dataset_size()")
    op.execute("CREATE TRIGGER dataset_size_after_update AFTER UPDATE ON public.associatedfile REFERENCING OLD TABLE AS old_files NEW TABLE AS new_files FOR EACH STATEMENT EXECUTE FUNCTION public.refresh_dataset_size()")
    op.execute("CREATE TRIGGER dataset_size_after_delete AFTER DELETE ON public.associatedfile REFERENCING OLD TABLE AS old_files FOR EACH STATEMENT EXECUTE FUNCTION public.refresh_dataset_size()")
