"""Fixed identifiers. V2 has exactly one organization (docs/v2-architecture.md §4.1)."""

import uuid

# Must match migration a1c4e2f9b7d3.
DEFAULT_ORG_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
