"""Deterministic presentation names for confirmed IFC-to-itemit mappings."""

FALLBACK_DISPLAY_NAME = "Unnamed mapped asset"


def _source_name(value) -> str:
    """Return a source label without altering its contents."""
    return value if isinstance(value, str) else str(value or "")


def default_display_name(ifc_name, itemit_name) -> str:
    """Choose the shortest original source name; ties prefer IFC."""
    # Source labels are persisted as supplied. We only inspect whitespace to
    # reject blank values; no trimming or colon-based filtering is applied.
    ifc = _source_name(ifc_name)
    itemit = _source_name(itemit_name)
    if ifc.strip() and itemit.strip():
        return ifc if len(ifc) <= len(itemit) else itemit
    return ifc if ifc.strip() else itemit if itemit.strip() else FALLBACK_DISPLAY_NAME


def resolved_display_name(mapping, ifc_name, itemit_name) -> str:
    """Use the saved label verbatim, falling back only when it is absent."""
    stored = _source_name(mapping.get("display_name"))
    return stored if stored.strip() else default_display_name(ifc_name, itemit_name)
