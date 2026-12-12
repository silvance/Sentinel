"""The Sentinel main window: section list on the left, page on the right, status bar at the bottom."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from zoneinfo import ZoneInfo

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QKeySequence
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QStackedWidget, QTabWidget,
                               QToolButton, QVBoxLayout, QWidget)

from ... import __version__
from ...config import AppConfig
from .. import textfmt as tf
from ..ledger_view import recording_since, snapshot
from ..prefs import load_appearance, load_pref, save_appearance, save_pref
from ..theme import pick_palette
from ..viewmodel import (DashboardView, HeartbeatWatch, ReadKind, StatusRead, Tone, build_dashboard,
                         read_status_robust, recorder_stopped)
from . import style
from .base import Ctx, Page
from . import elevation
from .elevation import EXIT_RELOCKED, is_admin, relaunch_elevated, uac_elevated
from .procs import Task

REFRESH_MS = 3000
WATCH_EVERY_MS = 5000          # after a settings change: check every 5 s ...
USER_GUIDE = "Sentinel User Guide.pdf"   # at the top of the program folder (packaging/userguide.py makes it)
WATCH_LIMIT_S = 180.0          # ... for up to 3 minutes ...
WATCH_PASSES = 3               # ... until it passes 3 times in a row (not a passing moment while starting)
# Administrator mode ends by itself (hardening 2026-12-11; review 2026-12-10: it never ended, so the next person
# at the laptop had every administrator control). Not a setting: a fixed, documented time.
ADMIN_IDLE_S = 15 * 60         # no key, click or wheel in the window for this long ...
ADMIN_IDLE_WARN_S = 60         # ... with a warning in the status bar this long before
IDLE_TICK_MS = 5000
CHILD_TICK_MS = 1000           # the hidden read-only window looks this often whether the administrator one ended
WM_WTSSESSION_CHANGE = 0x02B1
# WTS_CONSOLE_DISCONNECT, WTS_REMOTE_DISCONNECT, WTS_SESSION_LOCK: Windows locked or another user switched to
SESSION_ENDS_ADMIN = (0x2, 0x4, 0x7)

# Where an alert is dealt with (first letter of the code; some codes individually).
CODE_PAGES = {"P-001": "schedule", "P-003": "motion", "W-001": "motion", "W-003": "motion", "W-002": "camera",
              "P-002": "camera",
              "S-001": "export", "R": "camera",
              "C": "system", "S": "system", "T": "system", "H": "system", "X": "system", "V": "system",
              "A": "drives", "M": "drives", "L": "drives", "E": "export", "Z": "camera", "N": "camera"}


def page_for_code(code: str) -> str:
    return CODE_PAGES.get(code) or CODE_PAGES.get(code[:1], "status")


def admin_config_problem(cfg_path: Path, cfg: AppConfig) -> str:
    """Why this configuration must not be used with administrator rights ("" = it may)."""
    try:
        from ...install_check import location_problems

        problems = location_problems(cfg_path, cfg)
    except Exception as exc:  # noqa: BLE001 - cannot check: do not act as administrator
        return f"the configuration file could not be checked ({exc})"
    if problems:
        return ("this configuration file or its folders can be changed by non-administrators, so it is "
                "not used for administrator actions: " + "; ".join(problems[:2]))
    return ""


TONE_NAME = {Tone.OK: "ok", Tone.INFO: "muted", Tone.WARNING: "warning", Tone.CRITICAL: "critical",
             Tone.NEUTRAL: "muted"}


class SettingsHost(Page):
    """The five settings pages as tabs of one Settings section (GUI simplification 2026-11-13: ten sections in
    three groups were too many for the person running the laptop). Each tab is still saved on its own."""

    key = "settings"
    title = "Settings"
    description = "Each tab is saved on its own; saving restarts the recorder."
    scrolls = False

    def __init__(self, ctx: Ctx, pages: list[Page], parent: QWidget | None = None) -> None:
        super().__init__(ctx, parent)
        self.sub = pages
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        for p in pages:
            p.title_label.hide()
            p.layout().setContentsMargins(0, 8, 0, 0)
            self.tabs.addTab(p, p.title)
        self.body.addWidget(self.tabs, 1)
        self._active = False
        self._cur: Page | None = None
        self.tabs.currentChanged.connect(self._changed)

    def current(self) -> Page:
        w = self.tabs.currentWidget()
        assert isinstance(w, Page)
        return w

    def select(self, key: str) -> None:
        for i, p in enumerate(self.sub):
            if p.key == key:
                self.tabs.setCurrentIndex(i)

    def _changed(self, _i: int) -> None:
        if not self._active:
            return
        new = self.current()
        if self._cur is not None and self._cur is not new:
            self._cur.on_hide()
        self._cur = new
        new.on_show()
        new.on_status(self.ctx.read)
        win = self.window()
        if hasattr(win, "prefs_path"):
            save_pref("last_section", new.key, win.prefs_path)

    def on_show(self) -> None:
        self._active = True
        self._cur = self.current()
        self._cur.on_show()

    def on_hide(self) -> None:
        self._active = False
        if self._cur is not None:
            self._cur.on_hide()

    def on_status(self, read) -> None:  # noqa: ANN001
        self.current().on_status(read)


class _UseWatch(QObject):
    """Notices the person using any window of this program (key, click, wheel, touch, a real mouse move)."""

    USE = {QEvent.Type.KeyPress, QEvent.Type.MouseButtonPress, QEvent.Type.Wheel, QEvent.Type.TouchBegin,
           QEvent.Type.MouseMove}

    def __init__(self, used: Callable[[], None], parent: QObject) -> None:
        super().__init__(parent)
        self.used = used

    def eventFilter(self, obj: QObject, ev: QEvent) -> bool:  # noqa: N802
        t = ev.type()
        # A mouse move Qt makes up itself (a widget appearing under a still cursor) is not use.
        if t in self.USE and (t != QEvent.Type.MouseMove or ev.spontaneous()):
            self.used()
        return False


class _SessionWatch(QAbstractNativeEventFilter):
    """Windows tells the registered window when the session is locked or switched (WM_WTSSESSION_CHANGE)."""

    def __init__(self, ended: Callable[[], None]) -> None:
        super().__init__()
        self.ended = ended

    def nativeEventFilter(self, event_type, message):  # noqa: ANN001, ANN201, N802
        try:
            kind = event_type.data() if hasattr(event_type, "data") else bytes(event_type)
            if kind == b"windows_generic_MSG":
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_WTSSESSION_CHANGE and int(msg.wParam) in SESSION_ENDS_ADMIN:
                    QTimer.singleShot(0, self.ended)
        except (TypeError, ValueError, OSError):
            pass
        return False, 0


class AppWindow(QMainWindow):
    def __init__(self, cfg: AppConfig | None, cfg_path: Path | None, *, admin: bool | None = None,
                 appearance: str | None = None, auto_refresh: bool = True,
                 clock: Callable[[], float] = time.time, prefs_path: Path | None = None,
                 on_configured: Callable[[AppConfig, Path], str | None] | None = None,
                 setup_target: Path | None = None, idle_clock: Callable[[], float] = time.monotonic,
                 relock_exits: bool | None = None) -> None:
        super().__init__()
        self.clock = clock
        self.prefs_path = prefs_path
        self.appearance = appearance or load_appearance(prefs_path)
        self.on_configured = on_configured
        admin = is_admin() if admin is None else admin
        # This process has administrator rights (also when the window is read-only because the configuration may
        # not be used for administrator actions). Hardening 2026-12-11: such a window does not stay open
        # unattended; see end_admin().
        self.elevated = bool(admin)
        # Ending administrator mode ends this process when a read-only window waits for it (Unlock settings) or
        # Windows elevated it through UAC; otherwise (an account that is always administrator) the window turns
        # read-only in place.
        self.relock_exits = (elevation.returns_to_window or uac_elevated()) if relock_exits is None else relock_exits
        self.idle_clock = idle_clock
        self._exit_app: Callable[[int], None] = QApplication.exit
        self._relocking: str | None = None
        self._closing_for_relock = False
        self._elevated_child = None
        self.setup_target = setup_target
        self.admin_refused = ""
        if admin and cfg is not None and cfg_path is not None:
            # Administrator actions run tools named in this file: only a file that only
            # administrators can change may be used (review 2026-11-10: an operator's own file
            # passed through Unlock ran its tools as administrator).
            self.admin_refused = admin_config_problem(Path(cfg_path), cfg)
            if self.admin_refused:
                admin = False
        tz = ZoneInfo(cfg.recording.display_timezone) if cfg else ZoneInfo("UTC")
        self.ctx = Ctx(cfg=cfg, cfg_path=Path(cfg_path) if cfg_path else None, admin=admin,
                       palette=pick_palette(self.appearance), tz=tz, navigate=self.navigate,
                       unlock=self.unlock, config_changed=self._config_changed, clock=clock,
                       restart=self.restart_recorder, start=self.start_recorder,
                       after_change=self.watch_after_change)
        self.view: DashboardView | None = None
        self.pages: dict[str, Page] = {}
        self._tasks: list[Task] = []
        self._restart_task: Task | None = None
        self._restart_again = False
        self._restart_callbacks: list[Callable[[str], None]] = []
        self._cfg_mtime = self._mtime()
        # A heartbeat that stops changing is X-001 whatever the wall clock says (review 2026-12-10: the docstring
        # of read_status_robust said so, but nothing used it).
        self._heartbeat = HeartbeatWatch(60.0)
        self._watch: dict | None = None            # check after a settings change (see watch_after_change)
        self.watch_timer = QTimer(self)
        self.watch_timer.setInterval(WATCH_EVERY_MS)
        self.watch_timer.timeout.connect(self._watch_tick)
        self.setMinimumSize(980, 620)
        self._build()
        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.refresh)
        self.refresh()
        if auto_refresh and cfg is not None:
            self.timer.start()
        self._closing_for_update = False
        if auto_refresh:
            QTimer.singleShot(500, self.show_update_result)
        self._last_use = self.idle_clock()
        self._idle_warned = False
        self.idle_timer = QTimer(self)
        self.idle_timer.setInterval(IDLE_TICK_MS)
        self.idle_timer.timeout.connect(self._idle_tick)
        self._use_watch: _UseWatch | None = None
        self._session_events = False
        self._session_watch = _SessionWatch(lambda: self.end_admin("Windows was locked or the user was switched"))
        if self.elevated:
            self._guard_admin_mode()

    # ------------------------------------------------------------------ layout
    def _sections(self) -> list[type[Page]]:
        if self.ctx.cfg is None:
            from .setup_page import SetupPage

            return [SetupPage]
        from .drive_pages import DrivesPage, ExportPage
        from .notes_page import NotesPage
        from .settings_pages import CameraPage, GeneralPage, MotionPage, SchedulePage, StoragePage
        from .status_pages import RecordingsPage, StatusPage, SystemPage

        return [StatusPage, RecordingsPage, GeneralPage, CameraPage, SchedulePage, MotionPage, StoragePage,
                DrivesPage, NotesPage, ExportPage, SystemPage]

    # GUI simplification 2026-11-13: six sections, the daily ones first; the settings pages are tabs of Settings.
    # 0.3.27 (owner's request 2026-11-20): Notes, for the people at the recorder, after the pages they use daily.
    NAV = ("status", "recordings", "drives", "notes", "export", "settings", "system", "setup")
    NAV_ICONS = {"setup": "system", "notes": "edit"}
    SETTINGS_TABS = ("general", "camera", "schedule", "motion", "storage")

    def _build(self) -> None:
        from .icons import brand_pixmap, glyph

        cfg = self.ctx.cfg
        cam = (f"{cfg.camera.name} ({cfg.camera.id})" if cfg.camera.name else cfg.camera.id) if cfg else "Setup"
        self.setWindowTitle(f"{cam} — Sentinel" + ("" if self.ctx.admin else " (read-only)"))
        p = self.ctx.palette
        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        nav_panel = QWidget()
        nav_panel.setObjectName("navPanel")
        nav_panel.setFixedWidth(208)
        nv = QVBoxLayout(nav_panel)
        nv.setContentsMargins(8, 10, 8, 8)
        nv.setSpacing(6)
        brand = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(brand_pixmap(28))
        brand.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        app_name = QLabel("Sentinel")
        fnt = app_name.font()
        fnt.setPointSizeF(fnt.pointSizeF() + 2)
        fnt.setBold(True)
        app_name.setFont(fnt)
        names.addWidget(app_name)
        org = cfg.site.organization if cfg else ""
        from html import escape

        cam_label = QLabel(f"{escape(org)}<br>{escape(cam)}" if org else cam)
        cam_label.setTextFormat(Qt.TextFormat.RichText if org else Qt.TextFormat.PlainText)
        cam_label.setObjectName("muted")
        cam_label.setToolTip(f"Organisation: {org}" if org else "")
        names.addWidget(cam_label)
        brand.addLayout(names, 1)
        nv.addLayout(brand)
        self.state_label = QLabel("…")
        self.state_label.setWordWrap(True)
        self.state_label.setContentsMargins(4, 2, 4, 2)
        nv.addWidget(self.state_label)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setIconSize(QSize(18, 18))
        nv.addWidget(self.nav, 1)
        self.access_label = QLabel()
        self.access_label.setObjectName("muted")
        self.access_label.setContentsMargins(4, 0, 4, 0)
        self.access_label.setWordWrap(True)
        nv.addWidget(self.access_label)
        self.unlock_btn = QPushButton(glyph("shield", p.text, 16), " Unlock settings…")
        self.unlock_btn.setToolTip("Reopen Sentinel as administrator (Windows asks for approval)")
        self.unlock_btn.clicked.connect(self.unlock)
        nv.addWidget(self.unlock_btn)
        # Hardening 2026-12-11: the way back to read-only (administrator mode only).
        self.lock_btn = QPushButton(glyph("shield", p.text, 16), " Lock settings")
        self.lock_btn.setToolTip("End administrator mode now: the window goes back to read-only")
        self.lock_btn.clicked.connect(lambda: self.end_admin("locked by the administrator", ask=True))
        self.lock_btn.hide()
        nv.addWidget(self.lock_btn)
        h.addWidget(nav_panel)

        self.stack = QStackedWidget()
        h.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        classes = {cls.key: cls for cls in self._sections()}
        self._rows: dict[int, str] = {}
        self.settings_host: SettingsHost | None = None
        subs = [k for k in self.SETTINGS_TABS if k in classes]
        for k in self.NAV:
            if k == "settings":
                if not subs:
                    continue
                pages = []
                for sk in subs:
                    self.pages[sk] = classes[sk](self.ctx)
                    pages.append(self.pages[sk])
                widget: Page = SettingsHost(self.ctx, pages)
                self.settings_host = widget
                title = "Settings"
            elif k in classes:
                widget = classes[k](self.ctx)
                self.pages[k] = widget
                title = classes[k].title
            else:
                continue
            self.stack.addWidget(widget)
            item = QListWidgetItem(glyph(self.NAV_ICONS.get(k, k), p.text, 18), title)
            item.setData(Qt.ItemDataRole.UserRole, k)
            self.nav.addItem(item)
            self._rows[self.nav.count() - 1] = k
        self.nav.currentRowChanged.connect(self._nav_changed)
        last = load_pref("last_section", None, self.prefs_path)
        self.navigate(last if isinstance(last, str) and last in self.pages else next(iter(self.pages)))
        self._access_text()
        self._build_menu()
        self._build_statusbar()

    def section_names(self) -> list[str]:
        return [self.nav.item(r).text() for r in sorted(self._rows)]

    def _access_text(self) -> None:
        if self.admin_refused:
            self.access_label.setText(f"Read-only: {self.admin_refused}")
            self.unlock_btn.hide()
        elif self.ctx.admin:
            self.access_label.setText("Administrator mode")
            self.access_label.setToolTip("Settings can be changed. Administrator mode ends after "
                                         f"{ADMIN_IDLE_S // 60} minutes without use and when Windows is locked.")
            self.unlock_btn.hide()
        else:
            self.access_label.setText("Read-only mode")
            self.access_label.setToolTip("Viewing and operator tasks. Unlock settings to change them.")
            self.unlock_btn.show()
        self.lock_btn.setVisible(self.ctx.admin and not self.admin_refused)

    def _build_menu(self) -> None:
        mb = self.menuBar()
        mb.clear()
        m = mb.addMenu("&File")
        if self.ctx.cfg is not None:
            a = m.addAction("Save &diagnostic report…")
            a.setShortcut(QKeySequence("Ctrl+D"))
            a.triggered.connect(self.save_report)
            a = m.addAction("&Lock this computer")
            a.setShortcut(QKeySequence("Ctrl+L"))
            a.triggered.connect(self.lock_computer)
            m.addSeparator()
        if not self.ctx.admin and not self.admin_refused:
            a = m.addAction("&Unlock settings (administrator)…")
            a.triggered.connect(self.unlock)
            m.addSeparator()
        elif self.ctx.admin and not self.admin_refused:
            a = m.addAction("Loc&k settings (end administrator mode)")
            a.triggered.connect(lambda: self.end_admin("locked by the administrator", ask=True))
            m.addSeparator()
        a = m.addAction("&Close")
        a.setShortcut(QKeySequence("Ctrl+W"))
        a.triggered.connect(self.close)

        v = mb.addMenu("&View")
        a = v.addAction("&Refresh")
        a.setShortcut(QKeySequence("F5"))
        a.triggered.connect(self.refresh_all)
        v.addSeparator()
        grp = QActionGroup(self)
        for key, text in (("auto", "Follow &Windows"), ("light", "&Light"), ("dark", "&Dark")):
            act = QAction(text, self, checkable=True)
            act.setChecked(self.appearance == key)
            act.triggered.connect(lambda _c=False, k=key: self.set_appearance(k))
            grp.addAction(act)
            v.addAction(act)
        go = mb.addMenu("&Go")
        for n, row in enumerate(sorted(self._rows), 1):
            act = go.addAction(self.nav.item(row).text())
            if n <= 9:
                act.setShortcut(QKeySequence(f"Ctrl+{n}"))
            act.triggered.connect(lambda _c=False, k=self._rows[row]: self.navigate(k))
        hm = mb.addMenu("&Help")
        # Owner request 2026-11-18: the guide for the people who use the recorder, beside the program.
        a = hm.addAction("&User guide (PDF)")
        a.setShortcut(QKeySequence("F1"))
        a.triggered.connect(self.open_user_guide)
        a = hm.addAction("Open the &licences folder")
        a.triggered.connect(self.open_licences)
        hm.addSeparator()
        a = hm.addAction("&About Sentinel")
        a.triggered.connect(self.about)

    def _build_statusbar(self) -> None:
        if hasattr(self, "sb_state"):
            return
        sb = self.statusBar()
        sb.setSizeGripEnabled(True)
        self.sb_state = self._sb_button("status")
        self.sb_alerts = self._sb_button("status")
        self.sb_storage = self._sb_button("storage")
        self.sb_archive = self._sb_button("drives")
        self.sb_updated = QLabel()
        self.sb_updated.setObjectName("muted")
        for w in (self.sb_state, self.sb_alerts, self.sb_storage, self.sb_archive):
            sb.addWidget(w)
        sb.addPermanentWidget(self.sb_updated)
        self._sb_set_up = True
        # Qt hides these while it shows a message and shows them all again afterwards; put ours right then.
        sb.messageChanged.connect(lambda _m: self._sb_show_items())

    def _sb_show_items(self) -> None:
        """The alert, storage and archive items show only on a computer that is set up, and never while the
        status bar shows a message. Field report 2026-11-18 (0.3.18): they were shown again at every refresh,
        on top of "The recorder was restarted with the saved settings."."""
        on = self._sb_set_up and not self.statusBar().currentMessage()
        for b in (self.sb_alerts, self.sb_storage, self.sb_archive):
            b.setVisible(on)

    def _sb_button(self, key: str) -> QToolButton:
        b = QToolButton()
        b.setAutoRaise(True)
        b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(lambda: self.navigate(key))
        return b

    # ------------------------------------------------------------------ navigation
    def navigate(self, key: str) -> None:
        if key in self.SETTINGS_TABS and self.settings_host is not None:
            self.settings_host.select(key)
            key = "settings"
        for row, k in self._rows.items():
            if k == key:
                self.nav.setCurrentRow(row)
                return

    def _nav_changed(self, row: int) -> None:
        key = self._rows.get(row)
        if key is None:
            return
        page = self.settings_host if key == "settings" else self.pages[key]
        assert page is not None
        old = self.stack.currentWidget()
        if isinstance(old, Page) and old is not page:
            old.on_hide()
        self.stack.setCurrentWidget(page)
        save_pref("last_section", page.current().key if isinstance(page, SettingsHost) else key, self.prefs_path)
        page.on_show()
        page.on_status(self.ctx.read)

    def current_page(self) -> Page | None:
        w = self.stack.currentWidget()
        if isinstance(w, SettingsHost):
            return w.current()
        return w if isinstance(w, Page) else None

    # ------------------------------------------------------------------ window size
    def restore_geometry(self) -> bool:
        """Last size and position (per user); False if none is remembered."""
        g = load_pref("window_geometry", None, self.prefs_path)
        if isinstance(g, str):
            from PySide6.QtCore import QByteArray

            return bool(self.restoreGeometry(QByteArray.fromBase64(g.encode("ascii"))))
        return False

    def _save_geometry(self) -> None:
        save_pref("window_geometry", bytes(self.saveGeometry().toBase64()).decode("ascii"), self.prefs_path)

    def user_guide_path(self) -> Path | None:
        """The guide beside the program (an installed copy), or the one in the source tree; None if neither."""
        import sys

        for p in (Path(sys.executable).parent / USER_GUIDE,
                  Path(__file__).resolve().parents[4] / "docs" / "user-guide" / USER_GUIDE):
            if p.is_file():
                return p
        return None

    def open_user_guide(self) -> None:
        from . import settings_pages

        guide = self.user_guide_path()
        if guide is None or not settings_pages.open_with_its_program(guide):
            QMessageBox.information(self, "Sentinel", f"The user guide is the file \"{USER_GUIDE}\" in the Sentinel "
                                    "program folder. It could not be opened from here"
                                    + ("." if guide is not None else ": the file is not there."))

    def open_licences(self) -> None:
        import sys
        from pathlib import Path as _P

        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        folder = _P(sys.executable).parent / "licences"
        if not folder.is_dir():
            folder = _P(__file__).resolve().parents[4] / "packaging" / "licences"
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ------------------------------------------------------------------ status
    def refresh_all(self) -> None:
        self.refresh()
        page = self.current_page()
        if page is not None:
            page.on_show()

    def _mtime(self) -> float | None:
        try:
            return self.ctx.cfg_path.stat().st_mtime if self.ctx.cfg_path else None
        except OSError:
            return None

    def _reload_if_changed(self) -> None:
        """The configuration file was edited elsewhere (Notepad): use the new settings."""
        m = self._mtime()
        if m is None or m == self._cfg_mtime or self.ctx.cfg_path is None:
            return
        self._cfg_mtime = m
        from ...config import ConfigError, load_config

        try:
            cfg = load_config(self.ctx.cfg_path)
        except (ConfigError, OSError) as exc:
            self.statusBar().showMessage(f"The configuration file has an error and was not loaded: {exc}", 15000)
            return
        self._config_changed(cfg)
        for page in self.pages.values():
            if hasattr(page, "load"):
                page.load()
        self.statusBar().showMessage("The configuration file changed; the new settings are shown. "
                                     "Restart the recorder (System) to use them.", 15000)

    def refresh(self) -> None:
        cfg = self.ctx.cfg
        if cfg is not None:
            self._reload_if_changed()
            cfg = self.ctx.cfg
        self._sb_set_up = cfg is not None                                  # nothing to say before setup
        self._sb_show_items()
        if cfg is None:
            self.state_label.setText("Not set up")
            self.sb_state.setText("Sentinel is not set up on this computer")
            return
        now = self.clock()
        max_age = max(15.0, 5 * cfg.service.status_interval_s)
        self._heartbeat.limit_s = max(60.0, max_age)
        read = self._heartbeat.observe(read_status_robust(cfg.status_path, max_age_s=max_age))
        db = cfg.ledger_snapshot_path or (cfg.data_path / "sentinel.db")
        snap = snapshot(db, cfg.camera.id)
        self.recording_since_epoch = recording_since(snap)   # current uninterrupted stretch (Status header)

        def dashboard(r: StatusRead) -> DashboardView:
            return build_dashboard(r, tz=self.ctx.tz, now=now, last_saved_epoch=snap.last_saved_epoch,
                                   recording_since_epoch=self.recording_since_epoch,
                                   config_test_camera=bool(getattr(cfg.camera, "development_source", False)))

        try:
            self.view = dashboard(read)
        except Exception as exc:  # noqa: BLE001 - a document this window cannot show is not shown at all
            # Review 2026-12-10: the error left the previous headline (green) on screen for good.
            read = StatusRead(None, f"status document malformed: {exc}", ReadKind.UNREADABLE, None)
            self.view = dashboard(read)
        self.ctx.read = read
        self._show_summary(self.view, read)
        status_page = self.pages.get("status")
        if status_page is not None:
            status_page.on_status(read)
        page = self.current_page()
        if page is not None and page is not status_page:
            page.on_status(read)

    def _show_summary(self, v: DashboardView, read: StatusRead) -> None:
        from .icons import glyph

        p = self.ctx.palette
        color = p.tone(v.tone)
        tone_icon = {Tone.OK: "ok", Tone.WARNING: "warning", Tone.CRITICAL: "critical"}.get(v.tone, "info")
        test = (f"<br><span style='color:{p.critical}'>TEST CAMERA — not evidence</span>"
                if v.test_camera is not None else "")
        updating = self._update_in_progress()
        # Review 2026-11-12: only while the recorder is actually down. A failed or cancelled update can leave its
        # state file behind; a running recorder's real status must not be hidden behind "Updating…".
        recorder_up = read.kind is ReadKind.OK and (read.doc or {}).get("overall") not in ("STOPPED", None)
        if updating and not recorder_up:       # recording is stopped on purpose for the swap; not a "System error"
            from dataclasses import replace

            v = replace(v, headline=f"{updating}: recording restarts by itself", tone=Tone.INFO)
            color, tone_icon = p.tone(Tone.INFO), "info"
        self.state_label.setText(f"<span style='color:{color}'>●</span> <b>{v.headline}</b>{test}")
        self.sb_state.setIcon(glyph(tone_icon, color, 16))
        self.sb_state.setText(v.headline + ("  ·  TEST CAMERA — not evidence" if test else ""))
        self.sb_alerts.setIcon(glyph("info", p.text2, 16))
        self.sb_storage.setIcon(glyph("storage", p.text2, 16))
        self.sb_archive.setIcon(glyph("drives", p.text2, 16))
        doc = read.doc or {}
        alerts = [a for a in (doc.get("alerts") or []) if isinstance(a, dict)]
        if recorder_stopped(read):                   # known, and not X-001 (field report 2026-11-19)
            self.sb_alerts.setText("Recorder stopped")
        elif read.kind is not ReadKind.OK:
            self.sb_alerts.setText("Recorder status not updating (X-001)")
        elif alerts:
            codes = ", ".join(str(a.get("code")) for a in alerts[:4]) + ("…" if len(alerts) > 4 else "")
            self.sb_alerts.setText(f"{len(alerts)} alert{'s' if len(alerts) != 1 else ''}: {codes}")
        else:
            self.sb_alerts.setText("No alerts")
        st = doc.get("storage") or {}
        free = st.get("free_bytes")
        self.sb_storage.setText(f"Storage: {tf.size(free)} free" if isinstance(free, (int, float)) else "Storage: —")
        arc = doc.get("archive") or {}
        if not arc:
            self.sb_archive.setText("Archive: —")
        elif not arc.get("running"):
            self.sb_archive.setText("Archive: copying not running")
        else:
            from ...archive.status import ST_ABSENT, state_words

            words = state_words(arc.get("state"))
            label = arc.get("drive_label")
            if label and arc.get("state") != ST_ABSENT:
                self.sb_archive.setText(f"Archive: {label} · {words}" if words else f"Archive: {label}")
            else:
                self.sb_archive.setText(f"Archive: {words or 'no drive inserted'}")
        self.sb_updated.setText(v.updated)

    # ------------------------------------------------------------------ actions
    def unlock(self) -> None:
        if self.ctx.admin:
            return
        if self.ctx.cfg_path:
            extra = ["--config", str(self.ctx.cfg_path), "--no-start"]
        else:
            extra = ["--config", str(self.setup_target)] if self.setup_target else []
        child = relaunch_elevated(extra)
        if child is not False and hasattr(child, "exit_code"):
            self._wait_for_admin_window(child)
            return
        if child:
            self.close()
            return
        QMessageBox.information(
            self, "Sentinel",
            "Settings stay read-only: Windows did not give administrator rights (the request was declined, "
            "or this account is not an administrator).\n\nSign in with an administrator account, or ask "
            "an administrator to approve the request.")

    def set_appearance(self, mode: str) -> None:
        self.appearance = mode
        save_appearance(mode, self.prefs_path)
        app = QApplication.instance()
        if app is not None:
            self.ctx.palette = style.apply(app, mode)  # type: ignore[arg-type]
        for page in self.pages.values():
            if hasattr(page, "on_palette"):
                page.on_palette()
        self.refresh()

    def lock_computer(self) -> None:
        from ...power import lock_workstation

        # Hardening 2026-12-11: locking the computer also ends administrator mode (it used to stay on for whoever
        # unlocked Windows next). Changes not saved yet are asked about first.
        if self.elevated and self._relocking is None and not self._ask_unsaved():
            return
        self.showMinimized()
        locked = lock_workstation()
        if self.elevated:
            self.end_admin("Windows was locked", confirmed=True)
        elif not locked:
            self.showNormal()

    # ------------------------------------------------------------------ administrator mode ends (hardening 2026-12-11)
    def _guard_admin_mode(self) -> None:
        app = QApplication.instance()
        if app is not None and self._use_watch is None:
            self._use_watch = _UseWatch(self._used, self)
            app.installEventFilter(self._use_watch)
        self.idle_timer.start()
        self._register_session_events()
        note = load_pref("relock_note", None, self.prefs_path)
        if isinstance(note, str) and note and self.ctx.admin:
            save_pref("relock_note", None, self.prefs_path)
            QTimer.singleShot(700, lambda: self._notice(note))

    def _used(self) -> None:
        self._last_use = self.idle_clock()
        if self._idle_warned:
            self._idle_warned = False
            self.statusBar().clearMessage()

    def _idle_tick(self) -> None:
        if self._relocking is not None:
            return
        idle = self.idle_clock() - self._last_use
        if idle >= ADMIN_IDLE_S:
            self.end_admin(f"not used for {ADMIN_IDLE_S // 60} minutes")
        elif idle >= ADMIN_IDLE_S - ADMIN_IDLE_WARN_S and not self._idle_warned:
            self._idle_warned = True
            self.statusBar().showMessage(
                f"Administrator mode ends in {ADMIN_IDLE_WARN_S} seconds: this window has not been used. Press a "
                "key or click to keep it.")

    def _register_session_events(self) -> None:
        """Ask Windows to tell this window when the session is locked or switched (WM_WTSSESSION_CHANGE)."""
        import sys

        from PySide6.QtGui import QGuiApplication

        if sys.platform != "win32" or QGuiApplication.platformName() != "windows":
            return
        try:
            import ctypes

            wts = ctypes.WinDLL("wtsapi32")
            self._session_events = bool(wts.WTSRegisterSessionNotification(ctypes.c_void_p(int(self.winId())), 0))
        except (OSError, AttributeError, ValueError):
            self._session_events = False
        app = QApplication.instance()
        if self._session_events and app is not None:
            app.installNativeEventFilter(self._session_watch)

    def _unregister_session_events(self) -> None:
        if not self._session_events:
            return
        self._session_events = False
        app = QApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(self._session_watch)
        try:
            import ctypes

            ctypes.WinDLL("wtsapi32").WTSUnRegisterSessionNotification(ctypes.c_void_p(int(self.winId())))
        except (OSError, AttributeError, ValueError):
            pass

    def unsaved_changes(self) -> list[str]:
        """Pages with changes not saved yet, and programs started from here that would be closed."""
        out = []
        for page in self.pages.values():
            fn = getattr(page, "has_unsaved", None)
            try:
                changed = bool(fn()) if callable(fn) else False
            except Exception:  # noqa: BLE001 - cannot tell: say so rather than lose them silently
                changed = True
            if changed:
                out.append(page.title)
        return out + elevation.children_running()

    def _ask_unsaved(self) -> bool:
        """True to go on locking. Asked once, only when something would be lost."""
        unsaved = self.unsaved_changes()
        return not unsaved or QMessageBox.question(
            self, "Sentinel", "Not saved yet: " + ", ".join(unsaved) + ".\n\nLocking the settings discards these "
            "changes. Lock anyway?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def end_admin(self, why: str, ask: bool = False, confirmed: bool = False) -> bool:
        """End administrator mode (hardening 2026-12-11): after ADMIN_IDLE_S without use, when Windows is locked
        or the user switched, and with Lock settings. Work under way (a restart, the check after a save, a
        command) is finished first; meanwhile the window takes no input. Changes not saved yet are asked about
        when the administrator locks; when it happens by itself they are discarded and the administrator is told
        at the next Unlock. True when administrator mode is ending."""
        if not self.elevated:
            return False
        if self._relocking is not None:
            return True
        if ask and not self._ask_unsaved():
            return False
        unsaved = self.unsaved_changes()
        if unsaved and not (ask or confirmed):
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(self.clock()))
            save_pref("relock_note", f"Administrator mode ended at {stamp} ({why}). These changes had not been "
                      "saved and were discarded: " + ", ".join(unsaved) + ".", self.prefs_path)
        self._relocking = why
        self._finish_relock()
        return True

    def _finish_relock(self) -> None:
        if self._relocking is None:
            return
        work = self.busy_work()
        if work:
            # Nothing may be used meanwhile: not the pages, not the menus (file dialogs).
            self.centralWidget().setEnabled(False)
            self.menuBar().setEnabled(False)
            self.statusBar().showMessage("Administrator mode is ending. Waiting until this has finished: "
                                         + ", ".join(work) + ".")
            QTimer.singleShot(2000, self._finish_relock)
            return
        self.idle_timer.stop()
        elevation.end_children()
        if self.relock_exits:
            self._exit_relocked()
        else:
            self._demote()

    def _exit_relocked(self) -> None:
        """End this process; the read-only window that waits for it comes back (EXIT_RELOCKED)."""
        self._closing_for_relock = True
        self.watch_timer.stop()
        self.timer.stop()
        for w in QApplication.topLevelWidgets():
            if w is not self and isinstance(w, QDialog) and w.isVisible():
                w.reject()
        elevation.close_native_dialogs()
        self.close()
        self._exit_app(EXIT_RELOCKED)            # also ends the event loop of a dialog that is still open

    def _demote(self) -> None:
        """No separate read-only window: this one becomes read-only (an account that is always administrator)."""
        self.elevated = False
        self.ctx.admin = False
        self._relocking = None
        if self._use_watch is not None:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self._use_watch)
            self._use_watch = None
        self._unregister_session_events()
        self.menuBar().setEnabled(True)
        self._rebuild()
        self.statusBar().showMessage("Settings locked: the window is read-only.", 15000)

    def _wait_for_admin_window(self, child) -> None:  # noqa: ANN001
        """Unlock settings: stay hidden while the administrator window runs. When it was locked, come back as
        the read-only window; when the administrator closed it, close as well (as before)."""
        self._elevated_child = child
        self.timer.stop()
        self.hide()
        self.child_timer = QTimer(self)
        self.child_timer.setInterval(CHILD_TICK_MS)
        self.child_timer.timeout.connect(self._child_tick)
        self.child_timer.start()

    def _child_tick(self) -> None:
        child = self._elevated_child
        code = child.exit_code() if child is not None else 0
        if code is None:
            return
        self.child_timer.stop()
        if child is not None and hasattr(child, "close"):
            child.close()
        self._elevated_child = None
        if code == 0:                              # closed by the administrator
            self.close()
            self._exit_app(0)
            return
        # Locked, or it could not open or ended in error: the read-only window again.
        if self.ctx.cfg is None and self.setup_target is not None and Path(self.setup_target).is_file():
            from ...config import ConfigError, load_config

            try:            # set up meanwhile: show the computer as it is now
                cfg = load_config(self.setup_target)
            except (ConfigError, OSError):
                cfg = None
            if cfg is not None:
                self.on_configured = None        # the administrator window started the recorder after setup
                self._config_changed(cfg)
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self.ctx.cfg is not None:
            self.timer.start()
        self.refresh_all()

    def save_report(self) -> None:
        cfg = self.ctx.cfg
        if cfg is None:
            return
        start = str(Path.home() / "Desktop") if (Path.home() / "Desktop").is_dir() else str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Save diagnostic report in", start)
        if not folder:
            return
        from ..report import save_diagnostic_report

        self.statusBar().showMessage("Saving diagnostic report…", 5000)
        task = Task(lambda: save_diagnostic_report(cfg, Path(folder), "requested from the Sentinel window"), self)
        task.what = "saving the diagnostic report"
        task.done.connect(self._report_done)
        self._tasks.append(task)
        task.start()

    def _report_done(self, path: object, err: object) -> None:
        if err is not None:
            QMessageBox.warning(self, "Sentinel", f"The diagnostic report could not be saved: {err}")
        else:
            QMessageBox.information(self, "Sentinel", f"Diagnostic report saved:\n{path}\n\n"
                                                      "Send it to technical support.")

    def about(self) -> None:
        from PySide6.QtWidgets import QDialog, QDialogButtonBox, QGridLayout

        from .icons import brand_pixmap

        cfg = self.ctx.cfg
        dlg = QDialog(self)
        dlg.setWindowTitle("About Sentinel")
        grid = QGridLayout(dlg)
        grid.setHorizontalSpacing(16)
        logo = QLabel()
        logo.setPixmap(brand_pixmap(64))
        grid.addWidget(logo, 0, 0, 3, 1, Qt.AlignmentFlag.AlignTop)
        title = QLabel(f"<b style='font-size:14pt'>Sentinel</b><br>Version {__version__}")
        grid.addWidget(title, 0, 1)
        lines = ["Single-camera recorder with a hash-chained recording log.",
                 "Local only: no Internet services, no telemetry."]
        if cfg is not None and cfg.site.organization:
            lines.append(f"Used by: {cfg.site.organization}")
        if cfg is not None and self.ctx.cfg_path is not None:
            lines.append(f"Configuration: {self.ctx.cfg_path}")
            lines.append(f"Times shown in {self.ctx.tz.key} ({tf.utc_offset_text(self.ctx.tz, self.clock())})")
        info = QLabel("<br>".join(lines))
        info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(info, 1, 1)
        lic = QLabel("<a href='#'>Third-party licences and the source offer</a>")
        lic.linkActivated.connect(lambda _h: self.open_licences())
        grid.addWidget(lic, 2, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(dlg.reject)
        bb.accepted.connect(dlg.accept)
        grid.addWidget(bb, 3, 0, 1, 2)
        dlg.exec()

    def _config_changed(self, cfg: AppConfig) -> None:
        """A page saved new settings (or setup wrote the first configuration)."""
        first = self.ctx.cfg is None
        self.ctx.cfg = cfg
        if cfg.source_path:
            self.ctx.cfg_path = Path(cfg.source_path)
        self._cfg_mtime = self._mtime()
        self.ctx.tz = ZoneInfo(cfg.recording.display_timezone)
        if not first and hasattr(self, "nav"):
            cam = f"{cfg.camera.name} ({cfg.camera.id})" if cfg.camera.name else cfg.camera.id
            self.setWindowTitle(f"{cam} — Sentinel" + ("" if self.ctx.admin else " (read-only)"))
        if first:
            self._rebuild()
            self.timer.start()
            if self.on_configured is not None and self.ctx.cfg_path is not None:
                self._start_after_setup(cfg, self.ctx.cfg_path)

    def _start_after_setup(self, cfg: AppConfig, path: Path) -> None:
        """Start the recorder in the background and say what happened (review 2026-11-10: a
        refused start was silent and the window froze for up to 20 s)."""
        cb = self.on_configured
        assert cb is not None
        self.statusBar().showMessage("Starting the recorder…")
        task = Task(lambda: cb(cfg, path), self)
        task.what = "starting the recorder"

        def done(problem: object, err: object) -> None:
            text = str(err) if err is not None else (str(problem) if problem else "")
            if text:
                QMessageBox.warning(self, "Sentinel", f"The recorder was not started:\n\n{text}\n\n"
                                    "Fix this, then use System › Restart recorder.")
                self.statusBar().showMessage("The recorder was not started.", 15000)
            else:
                self.statusBar().showMessage("The recorder was started.", 10000)

        task.done.connect(done)
        self._tasks.append(task)
        task.start()

    # ------------------------------------------------------------------ recorder restart (one at a time)
    def restart_recorder(self, on_done: Callable[[str], None] | None = None) -> None:
        """Restart the recorder with the saved settings. Requests while one is running are merged
        into one more restart afterwards (review 2026-11-10: overlapping restarts failed)."""
        if on_done is not None:
            self._restart_callbacks.append(on_done)
        if self._restart_task is not None and self._restart_task.running():
            self._restart_again = True
            return
        cfg, path = self.ctx.cfg, self.ctx.cfg_path
        if cfg is None or path is None:
            return
        from . import base

        self.statusBar().showMessage("Restarting the recorder…")
        task = Task(lambda: base.restart_recorder(path, cfg), self)

        def done(msg: object, err: object) -> None:
            if self._restart_again:
                self._restart_again = False
                self._restart_task = None
                self.restart_recorder()
                return
            text = str(err) if err is not None else str(msg)
            self.statusBar().showMessage(text, 15000)
            w = self._watch
            if text.startswith(base.NOT_IN_USE) and w is not None and w.get("mode") != "update":
                # The recorder that runs does not use the saved settings: a pass would prove nothing about them,
                # and must not make them the last known good settings (review 2026-12-10).
                self.watch_timer.stop()
                self._watch = None
                self.statusBar().showMessage(text + " The saved settings are not in use yet, so they were not "
                                             "checked.", 60000)
            callbacks, self._restart_callbacks = self._restart_callbacks, []
            for c in callbacks:
                c(text)

        task.done.connect(done)
        self._restart_task = task
        task.start()

    def recorder_busy(self) -> bool:
        """A start or restart of the recorder is under way."""
        return self._restart_task is not None and self._restart_task.running()

    def start_recorder(self, on_done: Callable[[str], None] | None = None) -> None:
        """Start a recorder that is stopped (Status › Start recording). It never stops one, and it shares
        the restart's one-at-a-time slot, so closing the window waits for it and a restart asked for
        meanwhile runs afterwards."""
        cfg, path = self.ctx.cfg, self.ctx.cfg_path
        if cfg is None or path is None:
            return
        if self.recorder_busy():                       # a restart is already bringing it back
            if on_done is not None:
                self._restart_callbacks.append(on_done)
            return
        from . import base

        admin = self.ctx.admin
        self.statusBar().showMessage("Starting the recorder…")
        task = Task(lambda: base.start_recorder(path, cfg, admin), self)

        def done(msg: object, err: object) -> None:
            text = str(err) if err is not None else str(msg)
            self.statusBar().showMessage(text, 15000)
            self.refresh()
            if on_done is not None:
                on_done(text)
            if self._restart_again:                    # a restart was asked for while this ran
                self._restart_again = False
                self._restart_task = None
                self.restart_recorder()
                return
            callbacks, self._restart_callbacks = self._restart_callbacks, []
            for c in callbacks:
                c(text)

        task.done.connect(done)
        self._restart_task = task
        task.start()

    # ------------------------------------------------------------------ check after a change, rollback
    def _status_reader(self):  # noqa: ANN202
        from ...status import read_status

        cfg = self.ctx.cfg
        assert cfg is not None
        return lambda: read_status(cfg.status_path, max_age_s=max(15.0, 5 * cfg.service.status_interval_s))

    def check_now(self, require_saved_file: bool = True, ignore_alerts: frozenset[str] = frozenset(),
                  before=None):  # noqa: ANN001, ANN201
        """Run the self-check; a pass (as administrator) is remembered as the last known good settings. A pass
        that only holds because a problem was already there before the change (``before``) proves nothing and is
        not remembered."""
        from ...selfcheck import mark_known_good, run_checks

        if self.ctx.cfg is None or self.ctx.cfg_path is None:
            return None
        rep = run_checks(self.ctx.cfg_path, self._status_reader(), self.clock(), require_saved_file, ignore_alerts,
                         before=before)
        if rep.ok and not rep.preexisting and self.ctx.admin:
            try:
                mark_known_good(self.ctx.cfg_path, rep)
            except OSError:
                pass
        return rep

    def watch_after_change(self, mode: str = "settings") -> None:
        """After a save or restore: if the recorder does not work within 3 minutes, put the last
        known good settings back (owner request 2026-11-10: a change must not leave the tool broken).
        ``mode="update"``: after a version update; if the recorder does not run, go back to the
        previous version instead."""
        if self.ctx.cfg is None or not self.ctx.admin:
            return
        from ...selfcheck import before_change

        # What was already wrong before the change is not blamed on it (hardening 2026-12-11).
        before = before_change(self._status_reader()) if mode != "update" else None
        self._watch = {"started": self.clock(), "passes": 0, "last": None, "mode": mode, "before": before}
        what = "new version" if mode == "update" else "new settings"
        self.statusBar().showMessage(f"Checking the recorder with the {what} (up to 3 minutes)…")
        self.watch_timer.start()

    def watching(self) -> bool:
        return self.watch_timer.isActive()

    def _watch_tick(self) -> None:
        from ...selfcheck import good_path, same_settings

        w = self._watch
        if w is None or (self._restart_task is not None and self._restart_task.running()):
            return
        rep = self.check_now(require_saved_file=False, before=w.get("before"))
        if rep is None:
            return
        w["last"] = rep
        w["passes"] = w["passes"] + 1 if rep.ok else 0
        if w["passes"] >= WATCH_PASSES:
            self.watch_timer.stop()
            self._watch = None
            if w.get("mode") == "update":
                self._update_watch_done()
                self.statusBar().showMessage("New version checked: the recorder works.", 20000)
                return
            if rep.preexisting:
                self.statusBar().showMessage(
                    "New settings kept: no new problem since the change. Not saved as the last known good settings, "
                    "because this was already so before it: " + "; ".join(c.detail for c in rep.preexisting), 60000)
                return
            self.statusBar().showMessage("New settings checked: the recorder works. Saved as the last known "
                                         "good settings.", 20000)
            return
        if self.clock() - w["started"] < WATCH_LIMIT_S:
            return
        self.watch_timer.stop()
        self._watch = None
        if w.get("mode") == "update":
            self._update_watch_failed(rep)
            return
        path = self.ctx.cfg_path
        good = good_path(path) if path is not None else None
        if good is not None and good.is_file() and not same_settings(good, path):
            self.rollback_to_known_good(f"The recorder did not work with the new settings: {rep.summary()}")
        else:
            self._notice("The recorder does not work with the current settings:\n\n"
                         f"{rep.summary()}\n\nThere are no earlier working settings to go back to. "
                         "See System › Check and history.", warning=True)

    def rollback_to_known_good(self, why: str = "") -> bool:
        from ...config import ConfigError, load_config
        from ...selfcheck import restore_known_good

        path = self.ctx.cfg_path
        if path is None:
            return False
        try:
            backup = restore_known_good(path, self.clock)
            cfg = load_config(path)
        except (ConfigError, OSError) as exc:
            self._notice(f"The last working settings could not be put back: {exc}", warning=True)
            return False
        self._config_changed(cfg)
        for page in self.pages.values():
            if hasattr(page, "load"):
                page.load()
        self.restart_recorder()
        # Review 2026-12-10: the check of the restored settings started only after someone clicked OK on a modal
        # box; on an unattended laptop it never started. Start it first; the message does not wait for a click.
        self.watch_after_change()
        self._notice((why + "\n\n" if why else "") +
                     "The last working settings were put back and the recorder was restarted. "
                     f"The settings that did not work are kept as {backup.name} (System › Check and history).")
        return True

    def _forget_clips(self) -> None:
        for page in self.pages.values():
            fn = getattr(page, "forget_clips", None)
            if callable(fn):
                fn()

    def busy_work(self) -> list[str]:
        """What would be stopped if the window closed now."""
        from .base import OutputLog

        out = []
        if self.watching():
            out.append("checking the new settings (if they do not work, closing now means the last working "
                       "settings are not put back automatically)")
        if self._restart_task is not None and self._restart_task.running():
            out.append("restarting the recorder")
        # Each task says what it is (review 2026-12-10: saving a diagnostic report was called "starting the
        # recorder", and closing was refused for it).
        out += [str(getattr(t, "what", "") or "background work") for t in self._tasks if t.running()]
        for log_ in self.findChildren(OutputLog):
            cmd = log_.current
            if cmd is not None and cmd.running():
                out.append(str(getattr(cmd, "title", "a command")).lower())
        return out

    def closeEvent(self, e) -> None:  # noqa: ANN001, N802
        """Closing stops child commands and background work (review 2026-11-10): a restart must
        finish (the recorder would stay stopped); other work needs a confirmation."""
        if getattr(self, "_closing_for_update", False) or self._closing_for_relock:
            # the update, and ending administrator mode, checked busy_work() first
            self._forget_clips()
            self.timer.stop()
            self.idle_timer.stop()
            self._unregister_session_events()
            self._save_geometry()
            e.accept()
            return
        work = self.busy_work()
        if any(w in ("restarting the recorder", "starting the recorder") for w in work):
            QMessageBox.information(self, "Sentinel", "Wait until the recorder has been restarted, then close "
                                    "the window. Closing now would leave it stopped.")
            e.ignore()
            return
        if work and QMessageBox.question(
                self, "Sentinel", "Still running: " + ", ".join(work) + ".\n\nClosing the window stops it "
                "part-way. Close anyway?", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            e.ignore()
            return
        self._forget_clips()
        self.timer.stop()
        self.idle_timer.stop()
        self._unregister_session_events()
        if self._use_watch is not None and QApplication.instance() is not None:
            QApplication.instance().removeEventFilter(self._use_watch)
        self._save_geometry()
        e.accept()

    # ------------------------------------------------------------------ updates (owner request 2026-11-10)
    def _update_folders(self):  # noqa: ANN202
        from ...paths import app_dir
        from ...update.apply import Folders

        app = app_dir()
        return Folders(app) if app is not None else None

    def _update_in_progress(self) -> str | None:
        from ...update.apply import in_progress

        folders = self._update_folders()
        return in_progress(folders) if folders is not None else None

    def close_for_update(self) -> None:
        """The update (in its own console) replaces the program folder: close without questions."""
        self._closing_for_update = True
        self.watch_timer.stop()
        self._watch = None
        self.close()

    def show_update_result(self, folders=None) -> dict | None:  # noqa: ANN001
        """After Sentinel reopens from an update or rollback: say what happened (once), and watch the
        recorder for 3 minutes after an update."""
        from ...update.apply import mark_result, read_result

        if not self.ctx.admin:
            return None
        folders = folders or self._update_folders()
        res = read_result(folders) if folders is not None else None
        if not res or res.get("shown"):
            return res
        try:
            mark_result(folders, shown=True)
        except OSError:
            pass
        good = (res.get("outcome"), res.get("action")) in (("updated", "update"), ("rolled_back", "rollback"),
                                                           ("installed", "install"))
        # Review 2026-11-12: start the 3-minute check first; the message does not wait for a click.
        if res.get("outcome") == "updated" and res.get("watch") and self.ctx.cfg is not None:
            self._update_folders_override = folders
            self.watch_after_change(mode="update")
        self._notice(str(res.get("message", "")), warning=not good)
        return res

    def _notice(self, text: str, warning: bool = False) -> None:
        """A message that does not block anything (unattended laptop: nobody may be there to click OK)."""
        box = QMessageBox(QMessageBox.Icon.Warning if warning else QMessageBox.Icon.Information, "Sentinel", text,
                          QMessageBox.StandardButton.Ok, self)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.show()

    def _update_watch_done(self) -> None:
        from ...update.apply import mark_result

        folders = getattr(self, "_update_folders_override", None) or self._update_folders()
        if folders is not None:
            try:
                mark_result(folders, watch=False)
            except OSError:
                pass

    def _update_watch_failed(self, rep) -> None:  # noqa: ANN001
        """The recorder did not work for 3 minutes after an update. If it does not run at all (or the
        settings do not load), that is the new version's fault: go back by itself. Other problems
        (camera, disk) are not caused by an update: say so and offer going back."""
        from ...update.apply import folder_version

        self._update_watch_done()
        folders = getattr(self, "_update_folders_override", None) or self._update_folders()
        prev = folder_version(folders.previous) if folders is not None else None
        broken = {c.name for c in rep.failures} & {"Settings file", "Recorder running"}
        system = self.pages.get("system")
        tab = getattr(system, "updates", None)
        if broken and prev and tab is not None:
            self._notice(f"The recorder does not work with Sentinel {__version__}:\n\n{rep.summary()}\n\n"
                         f"Sentinel now goes back to version {prev}.", warning=True)
            tab.go_back(reason=f"the recorder did not work after the update: {rep.summary()}", ask=False)
            return
        self._notice(f"The recorder reports a problem since the update:\n\n{rep.summary()}\n\nThis is usually not "
                     "caused by the update (camera, drive). To go back to the previous version anyway: "
                     "System › Updates.", warning=True)

    def _rebuild(self) -> None:
        self.pages.clear()
        self._build()          # setCentralWidget() deletes the previous pages
        self.refresh()
