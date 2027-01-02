"""The schema library: every schema of the integration imports `vol` from here.

Home Assistant 2026.9 replaced voluptuous with probatio (same API; HA aliases
`voluptuous` to it). Before 2026.9 only voluptuous is installed.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import probatio as vol
else:
    try:
        import probatio as vol
    except ImportError:  # compat(2026.9): import probatio as vol directly
        import voluptuous as vol

__all__ = ["vol"]
