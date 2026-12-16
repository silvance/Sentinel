"""System > Diagnostics > "Recordings removed by hand…": who, why and which dates, for ``removed-by-hand``.

The list comes from the command (``--json``); the statement is written by the command too, so the window and the
command line cannot differ. See :mod:`sentinel.removed`."""

from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (QCheckBox, QDateEdit, QDialog, QDialogButtonBox, QFormLayout, QLabel, QLineEdit,
                               QPlainTextEdit, QVBoxLayout)

from ...removed import fingerprint_of
from .. import textfmt as tf
from .base import muted


def read_list(lines: list[str]) -> dict[str, Any] | None:
    """The command's list, or None when it did not print one (its words are then shown instead)."""
    for ln in reversed(lines):
        if ln.lstrip().startswith("{"):
            try:
                d = json.loads(ln)
            except ValueError:
                return None
            return d if isinstance(d, dict) and isinstance(d.get("days"), list) else None
    return None


class RemovedDialog(QDialog):
    CHECK_TEXT = "All of these were removed on purpose; none is missing for another reason"

    def __init__(self, found: dict[str, Any], parent=None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self.found = found
        self.setWindowTitle("Recordings removed by hand")
        self.setMinimumWidth(600)
        lay = QVBoxLayout(self)
        top = QLabel("<b>These recordings are in the recording log but not on this computer.</b> If somebody deleted "
                     "them on purpose, say so here. Nothing is deleted by this, and the log keeps its entries about "
                     "them. Their alerts end, and review drives can be made again.")
        top.setWordWrap(True)
        lay.addWidget(top)
        periods = QPlainTextEdit()
        periods.setObjectName("log")
        periods.setReadOnly(True)
        periods.setMaximumHeight(130)
        periods.setPlainText("\n".join(f"{p['start_local']}  to  {p['end_local']}   {p['files']} file(s), "
                                       f"{tf.size(p['bytes'])}" for p in found["periods"]))
        lay.addWidget(periods)
        f = QFormLayout()
        days = [d["day"] for d in found["days"] if d["day"]]
        self.first, self.last = QDateEdit(), QDateEdit()
        for w, day in ((self.first, days[0] if days else ""), (self.last, days[-1] if days else "")):
            w.setCalendarPopup(True)
            w.setDisplayFormat("yyyy-MM-dd")
            w.setDate(QDate.fromString(day, "yyyy-MM-dd") if day else QDate.currentDate())
            w.setEnabled(bool(days))
            w.dateChanged.connect(self._changed)
        self._whole = (self.first.date(), self.last.date())
        f.addRow("From", self.first)
        f.addRow("Until", self.last)
        self.count = QLabel()
        self.count.setWordWrap(True)
        f.addRow("", self.count)
        self.who = QLineEdit()
        self.who.setMaxLength(100)
        f.addRow("Your name (recorded)", self.who)
        self.why = QLineEdit()
        self.why.setMaxLength(300)
        self.why.setPlaceholderText("e.g. recorded by mistake while the office was closed")
        f.addRow("Why they were removed (recorded)", self.why)
        lay.addLayout(f)
        self.checked = QCheckBox(self.CHECK_TEXT)
        lay.addWidget(self.checked)
        lay.addWidget(muted("This cannot be taken back. A recording that goes missing later is reported as before."))
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.ok = bb.addButton("Record the removal", QDialogButtonBox.ButtonRole.AcceptRole)
        self.ok.clicked.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        for e in (self.who, self.why):
            e.textChanged.connect(self._changed)
        self.checked.toggled.connect(self._changed)
        self._changed()

    def _all(self) -> bool:
        return (self.first.date(), self.last.date()) == self._whole

    def chosen(self) -> list[dict[str, Any]]:
        if self._all():
            return list(self.found["days"])          # also the few whose start is not known
        lo, hi = (w.date().toString("yyyy-MM-dd") for w in (self.first, self.last))
        return [d for d in self.found["days"] if d["day"] and lo <= d["day"] <= hi]

    def _changed(self, *_a: Any) -> None:
        days = self.chosen()
        n = sum(d["files"] for d in days)
        none = n - sum(d["with_archive_copy"] for d in days)
        self.count.setText(f"{n} of {self.found['files']} recording(s), {tf.size(sum(d['bytes'] for d in days))}. "
                           + (f"{none} of them have no checked copy on any archive drive." if none else
                              "All of them have a checked copy on an archive drive."))
        self.ok.setEnabled(bool(n and self.who.text().strip() and self.why.text().strip() and self.checked.isChecked()))

    def arguments(self) -> list[str]:
        lo, hi = (w.date().toString("yyyy-MM-dd") for w in (self.first, self.last))
        return [*([] if self._all() else ["--from", lo, "--until", hi]), "--expect", fingerprint_of(self.chosen()),
                f"--who={self.who.text().strip()}", f"--reason={self.why.text().strip()}"]
