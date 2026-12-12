# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
"""RadeonVI Ember widget set (owner D).

Pages are built only from these widgets plus :mod:`radeonvi_launcher.ui.theme`
tokens (no colour literals in pages). Importing this package does NOT import
PySide6; import the widget modules directly::

    from radeonvi_launcher.ui.widgets.card import Card
    from radeonvi_launcher.ui.widgets.rows import Row, RowsCard

Module map:

=================  ==========================================================
``base``           label()/button() helpers, property setters, motion prefs,
                   NoWheel mixin, colour lerp
``models``         Qt-free view models (banners, PLAY decision, chips, ...)
``backdrop``       key-art / fallback parallax backdrop with pause rules
``playbutton``     PLAY <-> STOP morphing button with glow and spinner
``rail``           left navigation rail (header, groups, badges, footer)
``statusbar``      28 px mono status bar with dot segments
``dock``           84 px launch dock (readiness, chips, PLAY, progress line)
``pill``           status pills (Ready / Needs action / ...)
``chips``          chips, key tags and chip rows
``card``           cards with eyebrow/title header and actions
``rows``           settings/readiness rows and the rows card
``segmented``      segmented control (tabs / presets)
``toggle``         animated switch
``combo``          combo box with descriptions and no-wheel behaviour
``slider``         slider with gradient fill and value readout
``searchbox``      search field with icon, clear button and Ctrl+F
``toast``          toasts and the bottom-right toast host
``banner``         banners and the single-slot banner area
``dialog``         themed dialogs (confirm, command preview, destructive)
``logview``        coloured log view with gutter, follow and 20k-line cap
``progress``       progress line (dock), progress bar, spinner
``ring``           progress ring ("10/13 ready") and spinning emblem ring
``chart``          FPS / frame-time line chart (QPainter)
``unsavedbar``     sticky "N unsaved changes" bar
``gallery``        ``--widget-gallery`` debug window
=================  ==========================================================
"""
