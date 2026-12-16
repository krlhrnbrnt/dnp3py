"""Browser GUI for exploratory testing of one outstation with dnp3py's master.

Run it with ``python -m dnp3.web``. It needs the ``web`` extra, which keeps the
core package free of runtime dependencies.
"""

from __future__ import annotations

MISSING_EXTRA_MESSAGE = "dnp3.web needs the web extra: pip install 'dnp3py[web]'"

try:
    import aiohttp  # noqa: F401
except ImportError as exc:
    raise ImportError(MISSING_EXTRA_MESSAGE) from exc

__all__ = ["MISSING_EXTRA_MESSAGE"]
