# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""Page registry (Phase 0, frozen; change requests go through the lead).

The shell (``ui/mainwindow.py``) builds the rail and the page stack from
:data:`PAGES`. Importing this module does NOT import PySide6 or any page
module: factories import their page lazily on first use.

Page module contract: each ``ui/pages/<module>.py`` defines::

    def create_page(services: Services, parent: QWidget | None = None) -> QWidget

The returned widget should set ``objectName("Page")`` and may implement
``retranslate()`` (called on language change), ``on_shown()`` /
``on_hidden()`` (start/stop timers; pause work while hidden) and
``can_leave() -> bool`` (e.g. unsaved settings).
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from radeonvi_launcher.core.services import Services

PageFactory = Callable[..., Any]  # (services, parent=None) -> QWidget

#: Rail groups, in order. ``None`` header = no section label.
GROUPS: tuple[tuple[str, str | None], ...] = (
    ("main", None),
    ("configure", "shell.nav.group.configure"),
    ("maintain", "shell.nav.group.maintain"),
    ("tools", "shell.nav.group.tools"),
    ("footer", None),
    ("hidden", None),  # not in the rail (opened programmatically)
)


@dataclass(frozen=True)
class PageSpec:
    id: str
    icon: str  # Lucide icon name (assets/lucide/<icon>.svg)
    title_key: str  # i18n key for the rail label and page title
    factory: PageFactory
    group: str = "main"
    module: str = ""  # radeonvi_launcher.ui.pages.<module>
    owner: str = ""  # agent letter owning the module (README "Ownership")
    shortcut: str = ""  # optional QKeySequence string

    def create(self, services: Services, parent: Any = None) -> Any:
        return self.factory(services, parent)


def _lazy(module: str) -> PageFactory:
    def factory(services: Services, parent: Any = None) -> Any:
        mod = importlib.import_module(f"{__name__}.{module}")
        return mod.create_page(services, parent)

    factory.__name__ = f"create_{module}_page"
    factory.__qualname__ = factory.__name__
    return factory


def _page(
    id: str,
    icon: str,
    module: str,
    group: str,
    owner: str,
    shortcut: str = "",
) -> PageSpec:
    return PageSpec(
        id=id,
        icon=icon,
        title_key=f"shell.nav.{id}",
        factory=_lazy(module),
        group=group,
        module=f"{__name__}.{module}",
        owner=owner,
        shortcut=shortcut,
    )


#: Every page, in rail order (spec 3.5). The wizard is opened from Setup.
PAGES: tuple[PageSpec, ...] = (
    _page("play", "play", "play", "main", "D", "Ctrl+1"),
    _page("settings", "sliders-horizontal", "settings", "configure", "C", "Ctrl+2"),
    _page("launch_options", "monitor-play", "launch_options", "configure", "C", "Ctrl+3"),
    _page("setup", "list-checks", "setup", "maintain", "A", "Ctrl+4"),
    _page("engine", "package", "engine", "maintain", "B", "Ctrl+5"),
    _page("caches", "database", "caches", "maintain", "E", "Ctrl+6"),
    _page("labs", "flask-conical", "labs", "tools", "E", "Ctrl+7"),
    _page("console", "terminal", "console", "tools", "E", "Ctrl+8"),
    _page("about", "info", "about", "footer", "D"),
    _page("wizard", "wand-sparkles", "wizard", "hidden", "A"),
)

PAGE_IDS: tuple[str, ...] = tuple(p.id for p in PAGES)
DEFAULT_PAGE = "play"


def page(page_id: str) -> PageSpec:
    for p in PAGES:
        if p.id == page_id:
            return p
    raise KeyError(f"unknown page: {page_id}")


def rail_pages() -> tuple[PageSpec, ...]:
    """Pages shown in the rail, in order (excludes ``hidden``)."""
    return tuple(p for p in PAGES if p.group != "hidden")


__all__ = [
    "DEFAULT_PAGE",
    "GROUPS",
    "PAGES",
    "PAGE_IDS",
    "PageFactory",
    "PageSpec",
    "page",
    "rail_pages",
]
