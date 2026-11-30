"""auto_channel desktop UI (CustomTkinter).

Entry point: ``python -m auto_channel.ui``.
"""

try:
    from .app import main  # noqa: F401
except ImportError:
    # app.py may not exist yet during incremental UI construction;
    # components are still importable on their own.
    main = None  # type: ignore[assignment]

__all__ = ["main"]
