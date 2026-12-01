"""Complete migration metadata; identity query metadata remains independently scoped."""
import sqlalchemy as sa

from .models import metadata as tenant_metadata
from . import inbox_models  # noqa: F401 -- register the connector receipt tables
from . import connection_models  # noqa: F401 -- register durable MAX identities/connections
from . import dispatch_models  # noqa: F401 -- register MAX ownership/rate state
from . import max_ingress_models  # noqa: F401 -- register authenticated raw receipts
from . import conversation_models  # noqa: F401 -- register shared inbox identity/control journal
from . import inbox_collaboration_models  # noqa: F401 -- register private collaboration and retained resource bounds
from . import inbox_realtime_models  # noqa: F401 -- register metadata refresh streams and expiring UI leases
from . import inbox_storage_models  # noqa: F401 -- register protected storage measurement and charge evidence
from . import media_storage_models  # noqa: F401 -- register sealed quarantine reservations, blobs and controls
from . import media_process_models  # noqa: F401 -- register protected process ownership and receive bindings
from . import billing_models  # noqa: F401 -- register synthetic periods/allocations/catalog
from . import billing_payment_models  # noqa: F401 -- register isolated fake payment truth and invoice evidence
from . import billing_refund_models  # noqa: F401 -- register synthetic refunds, disputes and invoice financial holds
from .identity_models import metadata as identity_metadata

metadata = sa.MetaData()
for table in tenant_metadata.sorted_tables:
    table.to_metadata(metadata)
for table in identity_metadata.sorted_tables:
    if table.name != 'users':  # Identity's users reference contains only its FK column.
        table.to_metadata(metadata)
