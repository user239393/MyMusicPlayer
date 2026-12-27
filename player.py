#!/usr/bin/env python3
# MyMusicPlayer - local music player (PySide6). License: GPL-3.0-or-later
"""MyMusicPlayer, a small local music player. Run: python3 player.py"""
import base64, re, time, itertools, json, zlib, os, random, subprocess, sys, traceback
from pathlib import Path

from PySide6.QtCore import QDir, QLockFile, QMimeData, Qt, QEvent, QFileInfo, QRect, QSize, QTimer, QUrl, QPointF, QPoint
from PySide6.QtGui import QPalette, QDrag, QPainterPath, QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtWidgets import *
from PySide6.QtGui import QCursor
from PySide6.QtNetwork import QLocalServer, QLocalSocket

try:
    from mutagen import File as Tags
except ImportError:
    Tags = None

NAME = "MyMusicPlayer"
BASE = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve().parent
SETTINGS = BASE / "settings"

LANG_DIR = BASE / "lang"
TEXTS = {}

def tr(text):
    return TEXTS.get(text, text)

# Load the play history (stored compressed, not as plain text).
def read_history():
    try: return json.loads(zlib.decompress((SETTINGS / "history.dat").read_bytes()))
    except (OSError, ValueError, zlib.error): return []

# Save the play history atomically.
def save_bytes(target, content):
    """Replace a file safely. Windows may lock it for a moment (virus scanner), so retry."""
    tmp = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    try:
        tmp.write_bytes(content)
        for attempt in range(10):
            try:
                tmp.replace(target); return
            except PermissionError:
                time.sleep(0.05 * (attempt + 1))
        target.write_bytes(content); tmp.unlink()
    except OSError:
        pass  # keep running; the next save tries again

def write_history(songs):
    SETTINGS.mkdir(exist_ok=True)
    save_bytes(SETTINGS / "history.dat", zlib.compress(json.dumps(songs).encode()))

# True if the file has a rating in its tags. The file is only read.
def read_stars(path):
    try:
        tags = Tags(path).tags or {}
        for key in tags.keys():
            name = str(key).lower()
            if name.startswith("popm"):
                if tags[key].rating: return True
            elif name in ("wm/shareduserrating", "rating", "fmps_rating", "rate"):
                value = tags[key][0] if isinstance(tags[key], list) else tags[key]
                if float(str(value)) > 0: return True
    except Exception:
        pass
    return False

LIGHT = {"window": "#f0f0f0", "base": "#ffffff", "stripe": "#f7f7f9", "text": "#111111", "select": "#cce8ff",
         "accent": "#0078d7", "border": "#cccccc", "muted": "#777777"}
DARK = {"window": "#202124", "base": "#17181b", "stripe": "#26282d", "text": "#e8e8e8", "select": "#264f78",
        "accent": "#3a96ee", "border": "#45474d", "muted": "#9a9a9a"}
COLOR_NAMES = {"window": "Window", "base": "List background", "stripe": "Every second row", "text": "Text",
               "select": "Selection", "accent": "Accent", "border": "Border", "muted": "Hint text"}
THEME = dict(LIGHT)
IN_STYLE = {"#111": "text", "#111111": "text", "#f0f0f0": "window", "#fff": "base", "#ffffff": "base",
            "#e5e5e5": "stripe", "#f2f2f2": "stripe", "#cce8ff": "select", "#99d1ff": "accent", "#0078d7": "accent",
            "#ddd": "border", "#ccc": "border", "#aaa": "border", "#e6e6e6": "border"}

# Scale the logo down in halves for a smooth result on any screen scaling.
def sharp_logo(size, ratio):
    pm, target = app_pixmap(), round(size * ratio)
    while pm.width() >= target * 2:
        pm = pm.scaledToWidth(pm.width() // 2, Qt.SmoothTransformation)
    pm = pm.scaledToWidth(target, Qt.SmoothTransformation); pm.setDevicePixelRatio(ratio)
    return pm

# Return the JSON content of a file, or {} if missing or broken.
def language_files():
    """All translation files: bundled ones first, then those in lang/ next to the program."""
    bundled = Path(getattr(sys, "_MEIPASS", BASE)) / "lang"
    return [f for folder in dict.fromkeys((bundled, LANG_DIR)) for f in sorted(folder.glob("*.json"))]

def language(code):
    """Texts of one language; English is built into the code."""
    data = {}
    for f in language_files():
        if f.stem == code != "en":
            data.update({k: v for k, v in read_json(f).items() if isinstance(v, str) and v})
    return data

def language_codes():
    return ["en"] + sorted({f.stem for f in language_files()} - {"en"})

def read_json(path):
    try: return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError): return {}

# Write a settings file atomically.
def write_json(name, data):
    SETTINGS.mkdir(exist_ok=True)
    save_bytes(SETTINGS / name, json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8"))
EXT = {".mp3", ".mp2", ".flac", ".wav", ".aiff", ".aif", ".aac", ".m4a", ".mp4", ".ogg", ".opus", ".wma", ".wv", ".mka"}
TYPES = sorted(EXT - {".mp4"}) + [".m3u", ".m3u8"]  # .mp4 files are often videos

COLS = {"title": ("Title", 120), "artist": ("Artist", 90),
        "album": ("Album", 90), "length": ("Time", 38), "file": ("File name", 120), "play": ("▸", 24),
        "artist_title": ("Artist - Title", 150), "title_artist": ("Title - Artist", 150)}
DEFAULT_COLS = {"left": ["artist_title", "length"], "right": ["artist_title", "length", "play"]}
DEFAULT_FIXED = {"left": {"length": 50}, "right": {"length": 48, "play": 24}}
DEFAULT_ALIGN = {"left": {"length": "right"}, "right": {"length": "right"}}
ALIGN = {"left": Qt.AlignLeft, "center": Qt.AlignHCenter, "right": Qt.AlignRight}

# Resolve a Windows shortcut (.lnk) to its target.
def resolve(p):
    if p.suffix.lower() == ".lnk":
        target = QFileInfo(str(p)).symLinkTarget()
        if target: return Path(target)
    return p

# Splitter that keeps the width ratio of both panes.
class Split(QSplitter):
    ratio = 0.485
    # Adjust the layout after resizing.
    def resizeEvent(self, e):
        super().resizeEvent(e)
        left = round(self.width() * self.ratio); self.setSizes([left, self.width() - left])

MIN_SIZE = (220, 160)
FALLBACK_ICON = (
    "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"
)
STATUS = [("state", "Status"), ("time", "Playing time"), ("title", "Title"), ("artist", "Artist"), ("album", "Album"),
          ("type", "File type"), ("bitrate", "Bitrate"), ("samplerate", "Sample rate"), ("count", "Song count"),
          ("total", "Total duration"), ("volume", "Volume")]
ALL_HINT = "The library is empty. Add a music folder under Options → Settings."
GOLD_HINT = "No rated songs yet. Rate songs in Explorer (Properties → Details) and add the folder under Options → Settings as a music folder."
LAYOUT_OPTS = ("align", "lock_tabs", "tab_padding", "status", "dark", "colors", "font", "play", "scale", "ext", "show_song", "history", "single")
TOKENS = [("%artist%", "Artist"), ("%title%", "Title"), ("%album%", "Album"),
          ("%length%", "Time"), ("%file%", "File name"),
          ("%albumartist%", "Album artist"), ("%track%", "Track number"), ("%disc%", "Disc number"), ("%year%", "Year"), ("%genre%", "Genre"), ("%composer%", "Composer"), ("%bitrate%", "Bitrate"), ("%samplerate%", "Sample rate"), ("%channels%", "Channels"), ("%type%", "File type"), ("%size%", "Size"), ("%folder%", "Folder"), ("%path%", "Path"), ("%modified%", "Modified")]
# The application logo.
def app_pixmap():
    pm = QPixmap(str(Path(getattr(sys, "_MEIPASS", BASE)) / "icon.png"))
    if pm.isNull():  # file missing: use the built-in copy
        pm.loadFromData(base64.b64decode(FALLBACK_ICON))
    return pm

STYLE = """
* { font-family: "Segoe UI", "Open Sans", "Noto Sans"; font-size: 12px; color: #111; }
QTreeWidget::item { padding: 2px 6px; }
QLineEdit { padding: 2px 6px; }
QTreeWidget { alternate-background-color: #f2f2f2; }
QToolTip { background: #ffffff; color: #111111; border: 1px solid #99d1ff; padding: 2px 6px; }
#status { padding: 2px 8px 4px 8px; }
#title, QMenuBar, #bar { background: #fff; }
#title QToolButton { border: 0; font-size: 16px; min-width: 44px; min-height: 36px; }
#title QToolButton:hover { background: #e5e5e5; }
QMenuBar::item { padding: 6px 8px; background: transparent; }
QMenuBar::item:selected, QMenu::item:selected { background: #cce8ff; }
QMenu { background: #fff; border: 1px solid #ccc; }
#bar QToolButton { border: 1px solid transparent; padding: 2px; }
#bar QToolButton:checked { background: #cce8ff; border-color: #99d1ff; }
QTreeWidget, QLineEdit { background: #fff; border: 1px solid #ddd; }
QTreeWidget::item:selected { background: #cce8ff; color: #000; }
QHeaderView::section { min-width: 0; background: #fff; border: 0; border-right: 1px solid #ddd;
  border-bottom: 1px solid #ddd; padding: 4px 8px; }
QTabWidget::pane { border: 0; }
QTabBar::tab { background: #f0f0f0; border: 1px solid #ddd; padding: 4px 10px; min-width: 32px; }
QTabBar::tab:selected { background: #fff; border-bottom-color: #fff; }
#seek::groove:horizontal { height: 7px; background: #e6e6e6; border: 1px solid #ccc; }
#seek::sub-page:horizontal { background: #0078d7; }
#seek { min-height: 22px; }
#seek::handle:horizontal { width: 11px; margin: -6px 0; background: #0078d7; }
"""

# Draw a toolbar icon.
def icon(kind):
    result = QIcon()
    for size in (16, 20, 24, 32, 48, 64):  # one crisp image per screen scaling
        pm = QPixmap(size, size); pm.fill(Qt.transparent)
        p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing); p.scale(size / 16, size / 16)
        p.setPen(QPen(QColor(THEME["text"]), 1.3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if kind == "stop": p.drawRect(3, 3, 10, 10)
        elif kind == "pause": p.drawRect(3, 3, 3, 10); p.drawRect(10, 3, 3, 10)
        elif kind == "play": p.drawPolygon(QPolygonF([QPointF(4, 2.5), QPointF(13.5, 8), QPointF(4, 13.5)]))
        else:  # question mark as a path, so it stays sharp
            path = QPainterPath(QPointF(5, 5)); path.cubicTo(5, 1.5, 11, 1.5, 11, 5)
            path.cubicTo(11, 7.5, 8, 7.5, 8, 10.5); p.drawPath(path); p.drawPoint(QPointF(8, 13.5))
        p.end(); result.addPixmap(pm)
    return result

# Draw the curved back/forward arrow in several sizes.
def arrow_icon(mirror):
    icon_ = QIcon()
    for size in (16, 20, 24, 32, 48, 64):
        pm = QPixmap(size, size); pm.fill(Qt.transparent)
        p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing); p.scale(size / 16, size / 16)
        if mirror: p.translate(16, 0); p.scale(-1, 1)
        p.setPen(QPen(QColor(THEME["text"]), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        path = QPainterPath(QPointF(3, 6)); path.lineTo(9.5, 6)
        path.cubicTo(14.5, 6, 14.5, 13, 9.5, 13); path.lineTo(7, 13)
        p.drawPath(path)
        head = QPainterPath(QPointF(6, 3)); head.lineTo(3, 6); head.lineTo(6, 9)
        p.drawPath(head); p.end()
        icon_.addPixmap(pm)
    return icon_

# Draw the triangle that marks the playing song.
def play_icon(size):
    pm = QPixmap(size, size); pm.fill(Qt.transparent)
    p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen); p.setBrush(QColor(THEME["accent"]))
    p.drawPolygon(QPolygonF([QPointF(size * .15, size * .05), QPointF(size * .95, size * .5),
                             QPointF(size * .15, size * .95)]))
    p.end()
    return QIcon(pm)

# One square, or two overlapping squares when maximized.
def max_icon(maximized, color):
    pm = QPixmap(48, 48); pm.fill(Qt.transparent)
    p = QPainter(pm); p.setPen(QPen(QColor(color), 4))
    if maximized:
        p.drawRect(8, 16, 26, 26)
        p.drawPolyline(QPolygonF([QPointF(16, 16), QPointF(16, 8), QPointF(42, 8), QPointF(42, 34), QPointF(34, 34)]))
    else:
        p.drawRect(10, 10, 28, 28)
    p.end()
    return QIcon(pm)

# Format seconds as m:ss.
def fmt(sec):
    return f"{int(sec) // 60}:{int(sec) % 60:02d}"

# Volume slider drawn as a slope with a handle.
class Volume(QSlider):
    wheel_step = 5  # percent per wheel notch, configurable
    # Scroll by the configured wheel step.
    def wheelEvent(self, e):
        steps = e.angleDelta().y() / 120
        if steps: self.setValue(self.value() + round(steps * Volume.wheel_step))
        e.accept()
    # Set up the widget.
    def __init__(self):
        super().__init__(Qt.Horizontal); self.setRange(0, 100); self.setFixedSize(84, 24)
    # Custom painting.
    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor(THEME["muted"])); p.drawLine(2, 20, self.width() - 4, 6)
        p.fillRect(int(self.value() / 100 * (self.width() - 11)), 3, 11, 18, QColor(THEME["accent"]))
    # Handle a mouse click.
    def mousePressEvent(self, e): self.setValue(round((e.position().x() - 5) / (self.width() - 11) * 100))
    mouseMoveEvent = mousePressEvent

# Title bar; dragging and double-click are handled by Main.title_event.
class Title(QWidget):
    pass  # handled by Main.title_event

# Progress bar that jumps to the clicked position.
class Seek(QSlider):
    # Handle a mouse click.
    def mousePressEvent(self, e):
        v = int(e.position().x() / self.width() * self.maximum())
        self.setValue(v); self.sliderMoved.emit(v)
    mouseMoveEvent = mousePressEvent

# Register (or unregister) the audio file types for the current user.
DROP_CLSID = "{7D1B6A52-3C0E-4F2B-9A57-4E2C8B1F6D93}"  # same as in droptarget.py

def start_drop_server(callback):
    """Accept Explorer's DropTarget calls (exe on Windows only). None if not possible."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    try:
        import droptarget
        return droptarget.serve(callback)
    except Exception:
        log = SETTINGS / "mymusicplayer.log"
        SETTINGS.mkdir(exist_ok=True)
        with log.open("a", encoding="utf-8") as f: f.write(traceback.format_exc())
        return None

def register_types(remove=False, drop_target=False):
    if sys.platform != "win32":
        mimes = ["audio/mpeg", "audio/mp2", "audio/flac", "audio/x-wav", "audio/x-aiff", "audio/aac", "audio/mp4", "audio/ogg", "audio/x-vorbis+ogg", "audio/x-opus+ogg", "audio/x-ms-wma",
                 "audio/x-wavpack", "audio/x-matroska", "audio/x-mpegurl"]
        subprocess.run(["xdg-mime", "default", "mymusicplayer.desktop", *mimes], check=True)
        return
    import winreg, ctypes
    root, classes = winreg.HKEY_CURRENT_USER, "Software\\Classes\\"
    def put(key, name, value):
        with winreg.CreateKey(root, key) as k: winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
    def drop(key, name):
        try:
            with winreg.OpenKey(root, key, 0, winreg.KEY_SET_VALUE) as k: winreg.DeleteValue(k, name)
        except OSError: pass
    if getattr(sys, "frozen", False): command = f'"{sys.executable}" "%1"'
    else: command = f'"{Path(sys.executable).with_name("pythonw.exe")}" "{Path(__file__).resolve()}" "%1"'
    caps = "Software\\MyMusicPlayer\\Capabilities"
    for ext in TYPES:
        progid = "MyMusicPlayer" + ext
        if remove:
            drop(classes + ext + "\\OpenWithProgids", progid); drop(caps + "\\FileAssociations", ext)
            for sub in ("\\shell\\open\\DropTarget", "\\shell\\open\\command", "\\shell\\open", "\\shell", "\\DefaultIcon", ""):
                try: winreg.DeleteKey(root, classes + progid + sub)
                except OSError: pass
            continue
        put(classes + progid, "", ext[1:].upper() + " (MyMusicPlayer)")
        put(classes + progid + "\\DefaultIcon", "", str(BASE / "icons" / (ext[1:] + ".ico")))
        put(classes + progid + "\\shell\\open\\command", "", command)
        put(classes + progid + "\\shell\\open", "MultiSelectModel", "Player")  # allow more than 15 files
        put(classes + ext + "\\OpenWithProgids", progid, "")
        if drop_target:  # any number of files, see droptarget.py
            put(classes + progid + "\\shell\\open\\DropTarget", "Clsid", DROP_CLSID)
        put(caps + "\\FileAssociations", ext, progid)
    server = classes + "CLSID\\" + DROP_CLSID
    if remove:
        for key in (server + "\\LocalServer32", server):
            try: winreg.DeleteKey(root, key)
            except OSError: pass
    elif drop_target:
        put(server + "\\LocalServer32", "", f'"{sys.executable}"')
    if remove:
        drop("Software\\RegisteredApplications", "MyMusicPlayer")
    else:
        put(caps, "ApplicationName", "MyMusicPlayer"); put(caps, "ApplicationDescription", "Music player")
        put("Software\\RegisteredApplications", "MyMusicPlayer", caps)
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)

# Paints the play marker centered in its column.
class PlayDelegate(QStyledItemDelegate):
    # Paint one cell.
    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        view = self.parent()
        if (index.column() < len(view.cols) and view.cols[index.column()] == "play"
                and index.siblingAtColumn(0).data(Qt.UserRole + 1)):
            play_icon(view.iconSize().width()).paint(painter, option.rect, Qt.AlignCenter)

# Song list used for search results, playlists and history.
class List(QTreeWidget):
    mode = ""       # "" = own list, "gold" = rated songs, "all" = whole library
    backup = None   # own songs while an automatic mode is active
    gold = property(lambda self: bool(self.mode))  # filled automatically
    empty_text = ""
    added = None
    history = False
    kind = "right"
    # Set up the widget.
    def __init__(self, drop=None):
        super().__init__(); self.drop = drop; self.cols = []
        self.setRootIsDecorated(False); self.setAlternatingRowColors(True); self.setUniformRowHeights(True); self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setAcceptDrops(drop is not None); self.viewport().setAcceptDrops(drop is not None)
        self.setDropIndicatorShown(False); self.setDefaultDropAction(Qt.CopyAction)
        self.setItemDelegate(PlayDelegate(self))
        self.wait = QTimer(self); self.wait.setSingleShot(True)
        self.wait.timeout.connect(lambda: self.show_full(self.pos_))
        self.setMouseTracking(True)
    # Create the header columns.
    def set_columns(self, cols, scale, widths):
        self.cols = list(cols); self.busy = True
        # values are weights: columns always fill the list width
        self.weights = {c: widths.get(c) or (200 if i == 0 else COLS[c][1] * scale)
                        for i, c in enumerate(cols)}
        self.setColumnCount(0); self.setColumnCount(len(cols))  # resets moved columns
        self.setHeaderLabels([tr(COLS[c][0]) for c in cols])
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        h = self.header(); h.setStretchLastSection(False); h.setMinimumSectionSize(20)
        h.setSectionsMovable(True); h.setFirstSectionMovable(True); h.setSectionsClickable(True)
        for i, c in enumerate(cols):
            h.setSectionResizeMode(i, QHeaderView.Fixed if c in self.fixed else QHeaderView.Interactive)
        self.busy = False; self.fit()
    fixed = {}

    # Distribute the list width over the columns.
    def fit(self):
        if not self.cols: return
        self.busy = True
        fixed = dict(self.fixed)
        if "play" in self.cols and len(self.cols) > 1:  # only as wide as the symbol
            fixed.setdefault("play", self.iconSize().width() + 8)
        free = [c for c in self.cols if c not in fixed]
        width = max(0, self.viewport().width() - sum(fixed.get(c, 0) for c in self.cols))
        total, used, edge = sum(self.weights[c] for c in free) or 1, 0, 0
        for n in range(len(self.cols)):
            i = self.header().logicalIndex(n); c = self.cols[i]
            if c in fixed:
                self.setColumnWidth(i, fixed[c]); continue
            used += self.weights[c]
            right = round(width * used / total)
            self.setColumnWidth(i, max(20, right - edge)); edge = right
        self.busy = False
    # Adjust the layout after resizing.
    def resizeEvent(self, e):
        super().resizeEvent(e); self.fit()
    busy = False
    weights = {}
    sorting = None
    line = None  # y position of the insert marker

    # Handle a mouse click.
    def mousePressEvent(self, e):
        # dragging selects songs; dragging a selection moves it
        if self.scroller: return self.stop_scroll()  # any click ends scrolling
        if e.button() == Qt.MiddleButton:
            return self.start_scroll(e.position().toPoint().y())
        item = self.itemAt(e.position().toPoint())
        self.setDragEnabled(bool(item and item.isSelected()))
        super().mousePressEvent(e)

    hint = None  # overlay showing the full text

    # Show the full text of cut-off cells on hover.
    def viewportEvent(self, e):
        kind = e.type()
        if kind == QEvent.ToolTip:
            return True
        if kind == QEvent.MouseMove and not e.buttons():
            pos = e.position().toPoint()
            cell = (self.indexAt(pos).row(), self.columnAt(pos.x()))
            if cell != self.cell:  # new cell: show after a short delay
                self.hide_full(); self.cell, self.pos_ = cell, pos; self.wait.start(500)
        elif kind in (QEvent.Leave, QEvent.Wheel, QEvent.MouseButtonPress, QEvent.DragEnter, QEvent.Hide):
            self.hide_full()
        return super().viewportEvent(e)

    cell = wait = None

    # Hide the full-text overlay.
    def hide_full(self):
        if self.wait: self.wait.stop()
        self.cell = None
        if self.hint: self.hint.hide()

    # Hide the overlay while scrolling.
    def scrollContentsBy(self, dx, dy):
        self.hide_full(); super().scrollContentsBy(dx, dy)

    # Show the full text over a cut-off cell.
    def show_full(self, pos):
        item, column = self.itemAt(pos), self.columnAt(pos.x())
        text = item.text(column) if item and column >= 0 else ""
        if not text or self.fontMetrics().horizontalAdvance(text) + 14 <= self.columnWidth(column):
            return
        if not self.hint:
            self.hint = QLabel(self, Qt.ToolTip | Qt.FramelessWindowHint | Qt.WindowTransparentForInput)
            self.hint.setAttribute(Qt.WA_TransparentForMouseEvents)
            self.hint.setAttribute(Qt.WA_ShowWithoutActivating)
            self.hint.setTextFormat(Qt.PlainText)
        stripe = THEME["stripe"] if self.indexOfTopLevelItem(item) % 2 else THEME["base"]
        color = THEME["select"] if item.isSelected() else stripe
        self.hint.setStyleSheet(f"color: {THEME['text']}; background: {color}; border: 0; margin: 0; padding: 0 6px 0 8px;")
        self.hint.setFont(self.font()); self.hint.setText(text)
        rect = self.visualRect(self.indexFromItem(item, column))
        start = self.viewport().mapToGlobal(rect.topLeft())
        self.hint.setGeometry(start.x(), start.y(), self.hint.sizeHint().width(), rect.height())
        self.hint.show()

    # Drag songs with a translucent preview.
    def startDrag(self, actions):
        chosen = [self.topLevelItem(n) for n in range(self.topLevelItemCount())
                  if self.topLevelItem(n).isSelected()]
        if not chosen: return
        rows = [x.text(0) for x in chosen[:8]]
        if len(chosen) > 8: rows.append(f"+ {len(chosen) - 8} …")
        height, width = self.fontMetrics().height() + 4, min(260, max(120, self.viewport().width()))
        pm = QPixmap(width, height * len(rows)); pm.fill(Qt.transparent)
        p = QPainter(pm); p.setFont(self.font()); p.setOpacity(0.45)
        p.fillRect(pm.rect(), QColor(THEME["select"])); p.setPen(QColor(THEME["text"]))
        for n, text in enumerate(rows):
            text = self.fontMetrics().elidedText(text, Qt.ElideRight, width - 12)
            p.drawText(6, n * height, width - 12, height, Qt.AlignVCenter, text)
        p.end()
        drag = QDrag(self)
        drag.setMimeData(self.model().mimeData(self.selectedIndexes()))
        drag.setPixmap(pm); drag.setHotSpot(QPoint(12, height // 2))
        drag.exec(Qt.CopyAction)
        self.set_line(None)

    scroller = None

    # End middle-click scrolling.
    def stop_scroll(self):
        if self.scroller:
            self.scroller.stop(); self.scroller = None; self.viewport().unsetCursor()

    # Start middle-click scrolling.
    def start_scroll(self, y):
        self.viewport().setCursor(Qt.SizeVerCursor)
        self.scroller = QTimer(self)
        def step():
            d = self.viewport().mapFromGlobal(QCursor.pos()).y() - y
            if abs(d) > 8 and self.isVisible():
                bar = self.verticalScrollBar(); bar.setValue(bar.value() + d // 6)
        self.scroller.timeout.connect(step); self.scroller.start(30)

    # Let Ctrl+C and friends reach the menu actions.
    def event(self, e):
        if e.type() == QEvent.ShortcutOverride:  # Ctrl+C etc. go to the menu
            e.ignore(); return True
        return super().event(e)

    wheel_rows = 3  # rows per wheel notch, configurable

    # Scroll by the configured wheel step.
    def wheelEvent(self, e):
        steps = e.angleDelta().y() / 120
        if not steps: return super().wheelEvent(e)
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() - round(steps * List.wheel_rows * max(1, self.sizeHintForRow(0))))
        e.accept()

    # Row and line position for a drop.
    def drop_row(self, pos):
        item = self.itemAt(pos)
        if item is None:
            return self.topLevelItemCount(), None
        row, rect = self.indexOfTopLevelItem(item), self.visualItemRect(item)
        if pos.y() > rect.center().y(): return row + 1, rect.bottom()
        return row, rect.top()

    # Show or hide the insert marker.
    def set_line(self, y):
        self.line = y; self.viewport().update()

    # Accept a drag.
    def dragEnterEvent(self, e):
        super().dragEnterEvent(e); e.acceptProposedAction()

    # Update the insert marker.
    def dragMoveEvent(self, e):
        super().dragMoveEvent(e)  # auto-scrolls at the edges
        source = e.source()
        # left list only reorders itself, nothing goes into the history
        if self.history or (self.drop is None and source is not self):
            self.set_line(None); e.ignore(); return
        row, y = self.drop_row(e.position().toPoint())
        if y is None and row:
            y = self.visualItemRect(self.topLevelItem(row - 1)).bottom()
        self.set_line(y or 0); e.setDropAction(Qt.CopyAction); e.accept()

    # Remove the insert marker.
    def dragLeaveEvent(self, e):
        super().dragLeaveEvent(e); self.set_line(None)

    # Custom painting.
    def paintEvent(self, e):
        super().paintEvent(e)
        if self.empty_text and not self.topLevelItemCount():
            p = QPainter(self.viewport()); p.setPen(QColor(THEME["muted"]))
            p.drawText(self.viewport().rect().adjusted(12, 12, -12, -12), Qt.AlignHCenter | Qt.TextWordWrap, self.empty_text)
            p.end()
        if self.line is not None:
            p = QPainter(self.viewport())
            p.fillRect(0, max(0, self.line - 1), self.viewport().width(), 3, QColor(THEME["accent"]))

    # Move rows to a new position.
    def move_items(self, items, row):
        count = self.topLevelItemCount()
        if items and row >= count - len(items) and self.indexOfTopLevelItem(items[0]) == count - len(items):
            return  # just appended at the end: nothing to move (fast for thousands of songs)
        row -= sum(self.indexOfTopLevelItem(x) < row for x in items)
        for x in items: self.takeTopLevelItem(self.indexOfTopLevelItem(x))
        self.insertTopLevelItems(row, items)
        self.clearSelection()
        for x in items: x.setSelected(True)
        self.sorting = None; self.header().setSortIndicatorShown(False)

    # Insert or move the dropped songs.
    def dropEvent(self, e):
        source = e.source()
        row, _ = self.drop_row(e.position().toPoint())
        self.set_line(None)
        if self.history or (self.drop is None and source is not self): return
        e.setDropAction(Qt.CopyAction); e.accept()  # the source removes nothing
        count = self.topLevelItemCount()
        if source is self:
            chosen = [self.topLevelItem(n) for n in range(count) if self.topLevelItem(n).isSelected()]
            self.move_items(chosen, row)
        else:
            if isinstance(source, List):
                paths = [source.topLevelItem(n).data(0, Qt.UserRole)
                         for n in range(source.topLevelItemCount()) if source.topLevelItem(n).isSelected()]
            else:  # files from the file manager
                paths = [u.toLocalFile() for u in e.mimeData().urls()]
            self.drop(paths, self)
            new = [self.topLevelItem(n) for n in range(count, self.topLevelItemCount())]
            if new: self.move_items(new, row)
        self.window().save()

# The main window.
class Main(QWidget):
    # Set up the widget.
    def __init__(self):
        super().__init__(); self.setObjectName("win")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window | Qt.WindowSystemMenuHint
                            | Qt.WindowMinimizeButtonHint)
        self.setWindowTitle(NAME)
        self.resizing_cursor = False; self.resize(515, 676)
        self.current = None; self.meta = {}; self.history = []; self.tool_icons = []; self.resume = None
        self.trail, self.step, self.walking = [], -1, False  # trail through the played songs
        self.cols = {k: list(v) for k, v in DEFAULT_COLS.items()}
        self.opts = {"history": False, "font": 12, "scale": 100, "play": 16, "tab_padding": 7, "lock_tabs": False,
                     "fixed": {k: dict(v) for k, v in DEFAULT_FIXED.items()},
                     "align": {k: dict(v) for k, v in DEFAULT_ALIGN.items()}, "ext": False, "single": False, "dark": False, "status": ["state", "time"], "wheel_list": 3, "wheel_volume": 5, "colors": {}, "show_song": True, "open": "replace", "interval": 15}; self.keys = {}; self.actions_ = {}
        self.folders = []; self.library = {}; self.scan = None
        self.timer = QTimer(self); self.timer.timeout.connect(self.scan_step)
        self.audio = QAudioOutput(); self.player = QMediaPlayer(); self.player.setAudioOutput(self.audio)
        root = QVBoxLayout(self); root.setContentsMargins(1, 1, 1, 1); root.setSpacing(1)

        title = self.titlebar = Title(); title.setObjectName("title"); title.setAttribute(Qt.WA_StyledBackground)
        t = QHBoxLayout(title); t.setContentsMargins(10, 2, 0, 2); t.setSpacing(2)
        self.undo_button = self.button("", lambda: self.walk(-1)); self.redo_button = self.button("", lambda: self.walk(1))
        for b, tip in ((self.undo_button, "Previous song"), (self.redo_button, "Next song")):
            b.setToolTip(tr(tip)); b.setEnabled(False); b.setIconSize(QSize(16, 16)); b.setFixedSize(24, 24)
        self.undo_button.setIcon(arrow_icon(False)); self.redo_button.setIcon(arrow_icon(True))
        logo = QLabel(); logo.setPixmap(sharp_logo(22, self.devicePixelRatioF()))
        t.addWidget(logo); t.addSpacing(6); self.title_label = QLabel(NAME); self.title_label.setMinimumWidth(1); t.addWidget(self.title_label); t.addStretch()
        for text, fn in (("−", self.showMinimized), ("□", self.toggle_max), ("✕", self.close)):
            b = self.button(text, fn); t.addWidget(b)
            if fn == self.toggle_max:
                self.max_button = b; b.setText(""); b.setIconSize(QSize(12, 12)); b.setIcon(max_icon(False, THEME["text"]))
        root.addWidget(title)

        row = QWidget(); row.setObjectName("bar"); row.setAttribute(Qt.WA_StyledBackground)
        r = QHBoxLayout(row); r.setContentsMargins(6, 0, 6, 0)
        menu = self.menu_bar = QMenuBar(); r.addWidget(self.undo_button, 0, Qt.AlignVCenter); r.addWidget(self.redo_button, 0, Qt.AlignVCenter)
        r.addWidget(menu, 0, Qt.AlignVCenter); r.addStretch()
        for kind, tip, fn in (("stop", "Stop", self.player.stop), ("pause", "Pause", self.pause),
                              ("play", "Play", self.play),
                              ("random", "Shuffle", None)):
            b = self.button("", fn); b.setIconSize(QSize(16, 16)); b.setIcon(icon(kind)); self.tool_icons.append((b, kind)); b.setToolTip(tr(tip)); r.addWidget(b)
            if kind == "random": self.shuffle = b; b.setCheckable(True); b.toggled.connect(self.new_round)
        root.addWidget(row)

        row = QWidget(); row.setObjectName("bar"); row.setAttribute(Qt.WA_StyledBackground)
        r = QHBoxLayout(row); r.setContentsMargins(14, 2, 4, 2)
        self.seek = Seek(Qt.Horizontal); self.seek.setObjectName("seek")
        self.volume = Volume()
        r.addWidget(self.seek); r.addSpacing(20); r.addWidget(self.volume)
        root.addWidget(row)

        left = page = QWidget(); l = QVBoxLayout(page); l.setContentsMargins(0, 2, 0, 0); l.setSpacing(3)
        self.search = QLineEdit(); self.search.setClearButtonEnabled(True); self.search.setPlaceholderText(tr("Search …"))
        self.albums = List(); self.header_menu_for(self.albums, "left")
        self.albums.setAcceptDrops(True); self.albums.viewport().setAcceptDrops(True)
        self.albums.setDefaultDropAction(Qt.CopyAction)
        l.addWidget(self.search); l.addWidget(self.albums)
        self.tabs = QTabWidget()
        bar = self.tabs.tabBar(); bar.setContextMenuPolicy(Qt.CustomContextMenu)
        bar.setAcceptDrops(True); bar.installEventFilter(self)
        self.tabs.setMovable(True); self.tabs.setAttribute(Qt.WA_StyledBackground); bar.tabMoved.connect(lambda *_: QTimer.singleShot(0, self.save))
        self.tabs.currentChanged.connect(lambda _: QTimer.singleShot(0, self.update_status))
        bar.customContextMenuRequested.connect(self.tab_menu)
        self.tabs.tabBarDoubleClicked.connect(self.rename_tab)
        self.albums.setContextMenuPolicy(Qt.CustomContextMenu)
        self.albums.customContextMenuRequested.connect(lambda pos: self.song_menu(self.albums, pos))
        self.tabs.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self.empty_tab_menu)
        split = self.split = Split(); split.addWidget(left); split.addWidget(self.tabs)
        split.setHandleWidth(4); split.setChildrenCollapsible(False)
        split.splitterMoved.connect(lambda pos, _: setattr(split, "ratio", pos / max(1, split.width())))
        root.addWidget(split, 1)
        bottom = QHBoxLayout(); self.status = QLabel(); self.status.setObjectName("status")
        bottom.addWidget(self.status, 1); bottom.addWidget(QSizeGrip(self), 0, Qt.AlignBottom)
        root.addLayout(bottom)

        self.volume.valueChanged.connect(lambda v: self.audio.setVolume(v / 100))
        self.seek.sliderMoved.connect(self.player.setPosition)
        self.player.durationChanged.connect(lambda d: self.seek.setMaximum(d))
        self.player.positionChanged.connect(self.position)
        self.player.mediaStatusChanged.connect(self.ended)
        self.player.playbackStateChanged.connect(self.state)
        self.player.errorOccurred.connect(lambda _, msg: self.failed(msg))
        self.search.textChanged.connect(self.filter)
        self.albums.itemDoubleClicked.connect(lambda item, _: self.activate(item, self.hit, False))
        self.albums.itemClicked.connect(lambda item, _: self.activate(item, self.hit, True))
        root.setSizeConstraint(QLayout.SetNoConstraint)
        for w, width in ((menu, 30), (self.seek, 20), (left, 60), (self.tabs, 60), (self.status, 1)):
            w.setMinimumWidth(width)
        self.setMinimumSize(*MIN_SIZE)
        self.path = None; self.fails = 0; self.incoming = []; self.drop_server = None
        self.collect_timer = QTimer(self); self.collect_timer.setSingleShot(True)
        self.collect_timer.timeout.connect(self.open_queued); self.note_until = 0; self.changed = False; self.opened = 0
        self.status.setContextMenuPolicy(Qt.CustomContextMenu)
        self.status.customContextMenuRequested.connect(self.status_menu)
        self.load(); self.menus(menu); self.restore_window(); self.update_status(); self.set_wheel()
        self.rescan = QTimer(self); self.rescan.timeout.connect(self.auto_scan); self.set_interval()
        # record playlist changes for undo
        self.undo_stack, self.redo_stack, self.last = [], [], self.snapshot()
        self.watch = QTimer(self); self.watch.timeout.connect(self.track); self.watch.start(500)
        self.start_scan()

    # Window edges under the mouse, used for resizing.
    def edges(self, pos):
        e, m = Qt.Edge(0), 5
        if self.isMaximized(): return e
        if pos.x() < m: e |= Qt.LeftEdge
        if pos.x() > self.width() - m: e |= Qt.RightEdge
        if pos.y() < m: e |= Qt.TopEdge
        if pos.y() > self.height() - m: e |= Qt.BottomEdge
        return e

    # Custom painting.
    def paintEvent(self, _):
        p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QColor(THEME["border"])); p.setBrush(QColor(THEME["window"]))
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))

    # Install the event filter and set native window flags.
    def showEvent(self, ev):
        super().showEvent(ev); self.windowHandle().installEventFilter(self)
        if sys.platform == "win32":  # clicking the taskbar icon minimizes
            import ctypes
            user32, hwnd = ctypes.windll.user32, ctypes.c_void_p(int(self.winId()))
            user32.SetWindowLongW(hwnd, -16, user32.GetWindowLongW(hwnd, -16) | 0x00020000 | 0x00080000)
        if sys.platform == "win32":  # Windows 11 rounds the corners itself
            import ctypes
            value = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(int(self.winId())), 33, ctypes.byref(value), ctypes.sizeof(value))

    # Show the matching resize cursor.
    def set_edge_cursor(self, e):
        side, flat = bool(e & (Qt.LeftEdge | Qt.RightEdge)), bool(e & (Qt.TopEdge | Qt.BottomEdge))
        if self.resizing_cursor:
            QApplication.restoreOverrideCursor(); self.resizing_cursor = False
        if not (side or flat): return
        if side and flat:
            back = bool(e & Qt.LeftEdge) == bool(e & Qt.TopEdge)
            shape = Qt.SizeFDiagCursor if back else Qt.SizeBDiagCursor
        else:
            shape = Qt.SizeHorCursor if side else Qt.SizeVerCursor
        QApplication.setOverrideCursor(shape); self.resizing_cursor = True

    press = None

    # Title bar: drag moves (also when maximized), double-click maximizes.
    def title_event(self, ev):
        kind = ev.type()
        if kind == QEvent.MouseButtonRelease:
            self.press = None
        if kind not in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.MouseMove):
            return False
        pos = ev.position()
        if kind == QEvent.MouseMove:
            if (self.press is None or not ev.buttons() & Qt.LeftButton
                    or (pos - self.press).manhattanLength() < QApplication.startDragDistance()):
                return False
            start, self.press = self.press, None
            if self.isMaximized():  # restore first, keeping the window under the mouse
                share, mouse = start.x() / self.width(), ev.globalPosition().toPoint()
                width = self.normalGeometry().width()
                self.showNormal(); self.move(mouse.x() - round(width * share), mouse.y() - round(start.y()))
            QTimer.singleShot(0, lambda: self.windowHandle().startSystemMove())
            return True
        if (ev.button() != Qt.LeftButton or pos.y() > self.titlebar.geometry().bottom()
                or isinstance(self.childAt(pos.toPoint()), QToolButton)):
            return False
        if kind == QEvent.MouseButtonDblClick:
            self.press = None; self.toggle_max()
        else:
            self.press = pos
        return True

    # Handle resizing, the title bar and drops on tabs.
    def eventFilter(self, obj, ev):
        kind = ev.type()
        if isinstance(obj, QTabBar):
            if kind not in (QEvent.DragEnter, QEvent.DragMove, QEvent.Drop) or not isinstance(ev.source(), List):
                return False
            if kind == QEvent.DragEnter:
                ev.acceptProposedAction(); return True
            view = self.tabs.widget(obj.tabAt(ev.position().toPoint()))
            if view is None or view.history:
                ev.ignore(); return True
            ev.setDropAction(Qt.CopyAction); ev.accept()
            if kind == QEvent.Drop:
                self.add([x.data(0, Qt.UserRole) for x in ev.source().selectedItems()], view); self.save()
            return True
        if kind == QEvent.Leave:
            self.set_edge_cursor(Qt.Edge(0))
        elif kind == QEvent.MouseMove and not ev.buttons():
            self.set_edge_cursor(self.edges(ev.position()))
        elif kind == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            e = self.edges(ev.position())
            if e:
                self.set_edge_cursor(Qt.Edge(0)); obj.startSystemResize(e)
                return True
        if obj is self.windowHandle(): return self.title_event(ev)
        return False

    # All tabs.
    def views(self):
        return [self.tabs.widget(i) for i in range(self.tabs.count())]

    # All tabs except the history.
    def playlists(self):
        return [v for v in self.views() if not v.history]

    # File name, with or without extension.
    def file_name(self, path):
        return Path(path).name if self.opts["ext"] else Path(path).stem

    # Song title, extension shown only if enabled.
    def title_of(self, path):
        title = str(self.info(path)["title"])
        suffix = Path(path).suffix
        if title.lower().endswith(suffix.lower()):  # the extension is sometimes part of the title tag
            title = title[:-len(suffix)]
        return title + suffix if self.opts["ext"] else title

    # Replace %fields% in a pattern with the song's data.
    def expand(self, pattern, path):
        m = self.info(path)
        values = {"artist": m.get("artist") or tr("Unknown"), "title": self.title_of(path), "album": m["album"],
                  "length": fmt(m["sec"]) if m["sec"] else "", "file": self.file_name(path)}
        try:
            stat = os.stat(path)
            size, changed = f"{stat.st_size / 1048576:.1f} MB", time.strftime("%d.%m.%Y", time.localtime(stat.st_mtime))
        except OSError:
            size = changed = ""
        values.update({
            "albumartist": m.get("albumartist", ""), "track": m.get("tracknumber", ""),
            "disc": m.get("discnumber", ""), "year": str(m.get("date", ""))[:4], "genre": m.get("genre", ""),
            "composer": m.get("composer", ""), "type": Path(path).suffix[1:].upper(),
            "bitrate": f"{m['bitrate'] // 1000} kbps" if m.get("bitrate") else "",
            "samplerate": f"{m['samplerate'] / 1000:g} kHz" if m.get("samplerate") else "",
            "channels": m.get("channels") or "", "size": size, "folder": Path(path).parent.name,
            "path": path, "modified": changed})
        for key, value in values.items(): pattern = pattern.replace(f"%{key}%", str(value))
        return pattern

    def check_cols(self):
        """Drop unknown columns and register the self-built ones."""
        for kind, cols in self.cols.items():
            self.cols[kind] = [c for c in cols if c in COLS or c.startswith("fmt:")] or list(DEFAULT_COLS[kind])
            for key in self.cols[kind]:
                if key.startswith("fmt:"): COLS[key] = (key[4:], 150)

    # The pattern behind a column.
    def pattern_of(self, key):
        if key.startswith("fmt:"): return key[4:]
        return {"artist_title": "%artist% - %title%", "title_artist": "%title% - %artist%"}.get(key, f"%{key}%")

    # Header text of a column.
    def col_name(self, key):
        if key.startswith("fmt:"):
            name = key[4:]
            for token, word in TOKENS: name = name.replace(token, tr(word))
            return name
        parts = {"artist_title": ("Artist", "Title"), "title_artist": ("Title", "Artist")}.get(key)
        if parts: return f" - ".join(map(tr, parts))
        return tr(COLS[key][0])

    # Write the texts of one row.
    def fill(self, item):
        view = item.treeWidget()
        if view is None: return
        path = item.data(0, Qt.UserRole); m = self.info(path)
        values = {"title": self.title_of(path), "artist": m.get("artist", ""),
                  "album": m["album"], "length": fmt(m["sec"]) if m["sec"] else "",
                  "file": self.file_name(path), "play": ""}
        artist = m.get("artist") or tr("Unknown")
        values["artist_title"] = f"{artist} - {self.title_of(path)}"
        values["title_artist"] = f"{self.title_of(path)} - {artist}"
        for i, c in enumerate(view.cols):
            item.setText(i, self.expand(c[4:], path) if c.startswith("fmt:") else str(values[c]))
            side = self.opts["align"].get(view.kind, {}).get(c, "left")
            item.setTextAlignment(i, ALIGN[side] | Qt.AlignVCenter)
        view.viewport().update()

    # Add one row to a list.
    def append(self, view, path):
        item = QTreeWidgetItem(); item.setData(0, Qt.UserRole, path)
        item.setData(0, Qt.UserRole + 3, time.time_ns())
        view.addTopLevelItem(item); self.fill(item)

    # Rebuild the columns of a list.
    def refresh(self, view, kind):
        top = view.verticalScrollBar().value()
        QTimer.singleShot(0, lambda: view.verticalScrollBar().setValue(top))
        self.apply_columns(view, kind)
        for item in self.items(view): self.fill(item)

    # Rebuild all lists.
    def refresh_all(self):
        self.refresh(self.albums, "left")
        for v in self.views(): self.refresh(v, "right")

    # Connect the header signals of a list.
    def header_menu_for(self, view, kind):
        view.kind = kind; h = view.header(); h.setContextMenuPolicy(Qt.CustomContextMenu)
        h.sectionClicked.connect(lambda i: self.sort_by(view, i))
        h.sectionMoved.connect(lambda *_: self.columns_moved(view))
        h.sectionResized.connect(lambda i, _, width: self.column_resized(view, i, width))
        h.customContextMenuRequested.connect(lambda pos: self.column_menu(h.mapToGlobal(pos), kind, h.logicalIndexAt(pos)))

    # Apply the column settings to a list.
    def apply_columns(self, view, kind):
        view.setIconSize(QSize(self.opts["play"], self.opts["play"]))
        view.fixed = self.opts.get("fixed", {}).get(kind, {})
        view.set_columns(self.cols[kind], self.opts["font"] / 12, self.opts.get("widths", {}).get(kind, {}))
        for i, key in enumerate(view.cols):
            view.headerItem().setText(i, self.col_name(key))
            if key == "play": view.headerItem().setTextAlignment(i, Qt.AlignCenter)

    # Remember a new column order.
    def columns_moved(self, view):
        if view.busy: return
        h = view.header()
        self.cols[view.kind] = [view.cols[h.logicalIndex(i)] for i in range(len(view.cols))]
        QTimer.singleShot(0, lambda: (self.refresh_all(), self.save()))

    # Remember column widths set with the mouse.
    def column_resized(self, view, i, width):
        # only remember changes made with the mouse
        count = len(view.cols)
        if view.busy or not QApplication.mouseButtons() & Qt.LeftButton or i >= count or count < 2: return
        h = view.header(); pos = h.visualIndex(i)
        # the next unlocked neighbour compensates
        near = [h.logicalIndex(k) for k in list(range(pos + 1, count)) + list(range(pos - 1, -1, -1))]
        n = next((c for c in near if view.cols[c] not in view.fixed and view.cols[c] != "play"), None)
        if n is None: return
        total = view.viewport().width()
        rest = sum(view.columnWidth(c) for c in range(count) if c not in (i, n))
        width = max(20, min(width, total - rest - 20))
        view.busy = True
        view.setColumnWidth(i, width); view.setColumnWidth(n, total - rest - width)
        view.busy = False
        view.weights = {c: view.columnWidth(k) for k, c in enumerate(view.cols)}
        self.opts.setdefault("widths", {})[view.kind] = dict(view.weights)
        for other in [self.albums] + self.views():
            if other is not view and other.kind == view.kind:
                other.weights = dict(view.weights); other.fit()

    # Sort on header click: ascending, descending, order of adding.
    def sort_by(self, view, column):
        key = view.cols[column]
        if view.sorting and view.sorting == (key, True):  # third click: order of adding
            view.sorting = None; view.header().setSortIndicatorShown(False)
            if view is self.albums: return self.rebuild()
            items = view.invisibleRootItem().takeChildren()
            view.addTopLevelItems(sorted(items, key=lambda x: x.data(0, Qt.UserRole + 3) or 0))
            return self.save()
        desc = view.sorting is not None and view.sorting[0] == key and not view.sorting[1]
        view.sorting = (key, desc); self.apply_sort(view)
        if view is not self.albums: self.save()

    # Sort a list by its current sort setting.
    def apply_sort(self, view):
        if not view.sorting or view.sorting[0] not in view.cols: return
        key, desc = view.sorting; column = view.cols.index(key)
        def value(item):
            if key == "play": return item.data(0, Qt.UserRole + 1) or ""
            if key == "length": return self.info(item.data(0, Qt.UserRole))["sec"]
            return item.text(column).casefold()
        selected, current = view.selectedItems(), view.currentItem()
        items = view.invisibleRootItem().takeChildren()
        view.addTopLevelItems(sorted(items, key=value, reverse=desc))
        if current: view.setCurrentItem(current)
        for item in selected: item.setSelected(True)
        view.header().setSortIndicatorShown(True)
        view.header().setSortIndicator(column, Qt.DescendingOrder if desc else Qt.AscendingOrder)

    # Context menu of the column header.
    def column_menu(self, where, kind, clicked):
        m = QMenu(self); cols = self.cols[kind]; picked = []
        source = self.albums if kind == "left" else self.view()
        here = source.cols[clicked] if 0 <= clicked < len(source.cols) else None
        fixed = self.opts.setdefault("fixed", {}).setdefault(kind, {})
        recent = self.opts.setdefault("recent", [])
        for key in cols:  # active custom columns are always listed
            if key.startswith("fmt:") and key[4:] not in recent: recent.insert(0, key[4:])
        del recent[20:]
        def entry(text, data, checked=None):
            a = m.addAction(text.replace("&", "&&")); a.setData(data)
            if checked is not None: a.setCheckable(True); a.setChecked(checked)
        def pick(data):
            picked.append(data); m.close()
        for key in list(COLS):
            if key.startswith("fmt:") or (kind == "left" and key == "play"): continue
            entry(tr("Play marker") if key == "play" else self.col_name(key), ("toggle", key), key in cols)
        for pattern in recent:  # custom columns: checkbox left, delete button right
            key = "fmt:" + pattern; COLS.setdefault(key, (pattern, 150))
            row = QWidget(); box = QHBoxLayout(row); box.setContentsMargins(8, 1, 6, 1)
            check = QCheckBox(self.col_name(key).replace("&", "&&")); check.setChecked(key in cols)
            check.clicked.connect(lambda _, k=key: pick(("toggle", k)))
            delete = self.button("✕", lambda x=pattern: pick(("delete", x)))
            box.addWidget(check, 1); box.addWidget(delete)
            holder = QWidgetAction(m); holder.setDefaultWidget(row); m.addAction(holder)
        m.addSeparator()
        entry(tr("New column …"), ("build", ""))
        if here:
            if here != "play": entry(tr("Edit column …"), ("edit", here))
            if len(cols) > 1: entry(tr("Delete column"), ("remove", here))
            entry(tr("Lock width"), ("fix", here), here in fixed)
            if here != "play":
                sub = m.addMenu(tr("Alignment"))
                current = self.opts["align"].get(kind, {}).get(here, "left")
                for side, text in (("left", "Left"), ("center", "Center"), ("right", "Right")):
                    a = sub.addAction(tr(text)); a.setData(("align", (here, side)))
                    a.setCheckable(True); a.setChecked(side == current)
        m.addSeparator(); entry(tr("Restore defaults"), ("std", ""))
        chosen = m.exec(where)
        data = picked[0] if picked else chosen.data() if chosen else None
        if not data: return
        action, value = data
        def insert(key):  # left of the clicked column
            if key not in cols: cols.insert(cols.index(here) if here in cols else len(cols), key)
        def drop(table, key):
            if key in table and len(table) > 1: table.remove(key)
        if action == "std":
            self.cols[kind] = list(DEFAULT_COLS[kind]); fixed.clear(); fixed.update(DEFAULT_FIXED[kind])
            self.opts["align"][kind] = dict(DEFAULT_ALIGN[kind]); self.opts.get("widths", {}).pop(kind, None)
        elif action == "toggle":
            if value in cols: drop(cols, value)
            else: insert(value)
        elif action == "remove":
            drop(cols, value); fixed.pop(value, None)
        elif action == "delete":
            recent.remove(value)
            for side in self.cols.values(): drop(side, "fmt:" + value)
        elif action == "align":
            self.opts["align"].setdefault(kind, {})[value[0]] = value[1]
        elif action == "fix":
            if value in fixed: del fixed[value]
            else: fixed[value] = source.columnWidth(source.cols.index(value))
        else:
            start = self.pattern_of(value) if action == "edit" else ""
            pattern = self.build_column(start)
            if not pattern or pattern == start: return
            key = "fmt:" + pattern; COLS[key] = (pattern, 150)
            self.opts["recent"] = ([pattern] + [x for x in recent if x != pattern])[:20]
            if action == "build": insert(key)
            elif key not in cols:
                cols[cols.index(value)] = key  # same position, same width
                for table in (fixed, self.opts.get("widths", {}).get(kind, {})):
                    if value in table: table[key] = table.pop(value)
        self.refresh_all(); self.save()

    # Dialog to assemble a custom column.
    def build_column(self, start=""):
        d = QDialog(self); d.setWindowTitle(tr("Edit column …" if start else "New column …")); box = QVBoxLayout(d)
        d.setFixedWidth(520)
        line = QLineEdit(); box.addWidget(line)
        line.setPlaceholderText(tr("Click fields, type any characters in between"))
        grid = QGridLayout(); box.addLayout(grid)
        for n, (token, word) in enumerate(TOKENS):
            b = self.button(tr(word), lambda t=token: line.insert(t)); b.setFocusPolicy(Qt.NoFocus)
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed); grid.addWidget(b, n // 4, n % 4)
        preview = QLabel(); preview.setTextFormat(Qt.PlainText); preview.setFixedWidth(495); box.addWidget(preview)
        sample = next((i.data(0, Qt.UserRole) for v in self.views() for i in self.items(v)), None)
        if sample: line.textChanged.connect(lambda t: preview.setText(self.expand(t, sample)))
        line.setText(start)
        ok = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok.accepted.connect(d.accept); ok.rejected.connect(d.reject); box.addWidget(ok)
        return line.text() if d.exec() == QDialog.Accepted and line.text().strip() else ""

    # Add or remove the history tab.
    def show_history(self, on):
        self.opts["history"] = on
        old = next((v for v in self.views() if v.history), None)
        if on and not old:
            v = self.make_view(); v.history = True
            self.tabs.addTab(v, tr("History")); self.fill_history()
        elif not on and old:
            if self.current in self.items(old): self.current = None
            self.tabs.removeTab(self.tabs.indexOf(old)); old.deleteLater()

    # Show the stored history.
    def fill_history(self):
        for v in self.views():
            if v.history:
                v.clear()
                for path in self.history: self.append(v, path)
                v.scrollToBottom()  # the last played song is at the bottom

    # Play a search result.
    def hit(self, item):
        self.play_hit(item, 0)

    # React to single or double click, depending on the setting.
    def activate(self, item, play, single_click):
        # only single or only double click counts, as configured
        if single_click != self.opts["single"]: return
        if single_click and QApplication.keyboardModifiers() & (Qt.ControlModifier | Qt.ShiftModifier):
            return  # select only
        play(item)

    # Play a song.
    def double(self, item):
        self.start(item)

    # Apply theme, colors and font size.
    def apply_style(self):
        height = max(round(self.opts["font"] * 1.7), self.opts["play"] + 4)
        THEME.update(DARK if self.opts["dark"] else LIGHT)
        THEME.update(self.opts["colors"].get("dark" if self.opts["dark"] else "light", {}))
        themed = re.sub(r"#[0-9a-fA-F]{3,6}\b", lambda m: THEME.get(IN_STYLE.get(m.group(0).lower()), m.group(0)), STYLE)
        themed += ("\nQDialog, QMessageBox { background: %(window)s; } QTabWidget, QTabBar { background: %(base)s; }"
                   " QPushButton, QListWidget { background: %(base)s; border: 1px solid %(border)s; padding: 3px 8px; }" % THEME)
        palette = QPalette()
        for role, key in (("Window", "window"), ("Base", "base"), ("AlternateBase", "stripe"), ("Text", "text"),
                          ("WindowText", "text"), ("Button", "window"), ("ButtonText", "text"),
                          ("Highlight", "select"), ("HighlightedText", "text")):
            palette.setColor(getattr(QPalette, role), QColor(THEME[key]))
        QApplication.instance().setPalette(palette)
        for b, kind in self.tool_icons: b.setIcon(icon(kind))
        self.undo_button.setIcon(arrow_icon(False)); self.redo_button.setIcon(arrow_icon(True))
        self.max_button.setIcon(max_icon(self.isMaximized(), THEME["text"]))
        self.update()
        style = themed.replace("font-size: 12px", f"font-size: {self.opts['font']}px")
        style = style.replace("QTreeWidget::item { padding: 2px 6px; }",
            f"QTreeWidget::item, QTreeWidget::item:selected {{ padding: 0 6px; margin: 0; border: 0; height: {height}px; }}")
        pad = self.opts["tab_padding"]
        style = style.replace("padding: 4px 10px; min-width: 32px; }",
                              f"padding: {pad // 3}px {pad}px; min-width: 0; }}")
        QApplication.instance().setStyleSheet(style)
        self.tabs.setMovable(not self.opts["lock_tabs"])

    # Dialog for all theme colors.
    def color_dialog(self):
        mode = "dark" if self.opts["dark"] else "light"
        d = QDialog(self); d.setWindowTitle(tr("Colors …")); form = QFormLayout(d)
        buttons = {}
        def show():
            for key, b in buttons.items():
                b.setText(THEME[key]); b.setStyleSheet(f"border-left: 28px solid {THEME[key]};")
        def pick(key):
            color = QColorDialog.getColor(QColor(THEME[key]), d, tr(COLOR_NAMES[key]))
            if color.isValid():
                self.opts["colors"].setdefault(mode, {})[key] = color.name()
                self.apply_style(); self.refresh_all(); show()
        def reset():
            self.opts["colors"].pop(mode, None); self.apply_style(); self.refresh_all(); show()
        for key, name in COLOR_NAMES.items():
            buttons[key] = self.button("", lambda k=key: pick(k)); form.addRow(tr(name), buttons[key])
        form.addRow(self.button(tr("Restore defaults"), reset), self.button("OK", d.accept))
        show(); d.exec(); self.save()

    # Dialog for font size, scaling and separator.
    def display_dialog(self):
        d = QDialog(self); d.setWindowTitle(tr("Display")); form = QFormLayout(d)
        font = QSpinBox(); font.setRange(8, 28); font.setValue(self.opts["font"]); font.setSuffix(" px")
        scale = QSpinBox(); scale.setRange(75, 250); scale.setSingleStep(25); scale.setValue(self.opts["scale"]); scale.setSuffix(" %")
        play = QSpinBox(); play.setRange(8, 32); play.setValue(self.opts["play"]); play.setSuffix(" px")
        tab = QSpinBox(); tab.setRange(0, 20); tab.setValue(self.opts["tab_padding"]); tab.setSuffix(" px")
        form.addRow(tr("Tab padding"), tab)
        form.addRow(tr("Play symbol"), play)
        form.addRow(tr("Font size"), font); form.addRow(tr("Scaling (after restart)"), scale)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(d.accept); buttons.rejected.connect(d.reject); form.addRow(buttons)
        if d.exec() != QDialog.Accepted: return
        self.opts["tab_padding"] = tab.value()
        self.opts["font"], self.opts["scale"], self.opts["play"] = font.value(), scale.value(), play.value()
        self.apply_style(); self.refresh_all(); self.rebuild(); self.save()

    # Show a file in the file manager.
    def reveal(self, path):
        folder = QUrl.fromLocalFile(str(Path(path).parent))
        try:
            if sys.platform == "win32":
                subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"'); return
            r = subprocess.run(["dbus-send", "--session", "--print-reply", "--dest=org.freedesktop.FileManager1",
                "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
                "array:string:" + QUrl.fromLocalFile(path).toString(QUrl.FullyEncoded).replace(",", "%2C"),
                "string:"], capture_output=True, timeout=5)
            if r.returncode == 0: return
        except (OSError, subprocess.SubprocessError):
            pass
        QDesktopServices.openUrl(folder)

    # Create a tool button.
    def button(self, text, fn):
        b = QToolButton(); b.setText(text)
        if fn: b.clicked.connect(lambda: fn())
        return b

    # Restore window position and size.
    def restore_window(self):
        g = read_json(SETTINGS / "window.json")
        if not g: return
        rect = QRect(g["x"], g["y"], g["w"], g["h"])
        if any(sc.availableGeometry().intersects(rect) for sc in QApplication.screens()):
            self.setGeometry(rect)
        else:
            self.resize(rect.size())  # monitor no longer connected
        if g.get("max"): self.setWindowState(Qt.WindowMaximized)

    # Set or clear the play marker.
    def mark(self, symbol):
        try:
            if self.current:
                self.current.setData(0, Qt.UserRole + 1, symbol); self.fill(self.current)
        except RuntimeError:  # the entry was removed
            self.current = None

    # Artist and title of a song.
    def label(self, path):
        m = self.info(path); text = f"%artist% - %title%"
        values = {"artist": m.get("artist") or tr("Unknown"), "title": self.title_of(path),
                  "album": m["album"], "file": self.file_name(path)}
        for key, value in values.items(): text = text.replace(f"%{key}%", str(value))
        return text

    # Update the maximize button.
    def changeEvent(self, ev):
        super().changeEvent(ev)
        if ev.type() == QEvent.WindowStateChange and hasattr(self, "max_button"):
            self.max_button.setIcon(max_icon(self.isMaximized(), THEME["text"]))

    # Maximize or restore.
    def toggle_max(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    # Build the menu bar.
    def menus(self, bar):
        layout = {
            "Playlists": [("Add files …", self.open_files, "Ctrl+O"), ("Add folder to playlist …", self.open_folder, ""), None,
                     ("New playlist …", self.create_tab, "Ctrl+N"), ("Rename playlist …", self.rename_tab, "F2"),
                     ("Clear playlist", self.clear_list, ""), ("Delete playlist", self.delete_tab, "Ctrl+W"),
                     ("Save playlist …", self.export, "Ctrl+S")],
            "View": [("Maximize", self.toggle_max, ""), ("Minimize", self.showMinimized, "Ctrl+M")],
            "Shortcuts": [("Play", self.play, "Return"), ("Pause", self.pause, "Space"), ("Stop", self.player.stop, "Ctrl+."),
                          ("Previous song", lambda: self.walk(-1), "Alt+Left"), ("Next song", lambda: self.walk(1), "Alt+Right"),
                          ("Shuffle", lambda: self.shuffle.toggle(), "Ctrl+R"), None,
                          ("Cut", self.cut, "Ctrl+X"), ("Copy", self.copy, "Ctrl+C"), ("Paste", self.paste, "Ctrl+V"),
                          ("Remove selection", self.remove, "Del"), ("Undo", self.undo, "Ctrl+Z"),
                          ("Redo", self.redo, "Ctrl+Y"), ("Rescan", self.start_scan, "F5"), None],
            "Options": [("Settings …", self.settings_dialog, ""), None, ("About", self.about, ""), ("Exit", self.close, "Ctrl+Q")],
        }
        self.menu_ = {}
        for name, entries in layout.items():
            m = self.menu_[name] = bar.addMenu(tr(name))
            for entry in entries:
                if entry is None:
                    m.addSeparator(); continue
                text, fn, key = entry
                a = m.addAction(tr(text)); a.setShortcut(QKeySequence(self.keys.get(text, key)))
                a.triggered.connect(lambda _=False, f=fn: f()); self.actions_[text] = a; a.setObjectName(text)
                self.addAction(a)  # keep shortcuts active
        # list the other menus' shortcuts here too, then "Change"
        shortcuts = self.menu_["Shortcuts"]
        for name in ("Playlists", "View", "Options"):
            for a in self.menu_[name].actions():
                if not a.shortcut().isEmpty(): shortcuts.addAction(a)
        shortcuts.addSeparator()
        change = shortcuts.addAction(tr("Change …")); change.setObjectName("Change …")
        change.triggered.connect(lambda: self.edit_keys())

        self.add_layout_menu(bar)
        view_menu = self.menu_["View"]; view_menu.addSeparator()
        for key, text in (("history", "Show history tab"), 
                          ("show_song", "Show current song in title"),
                          ("ext", "Show file extensions"),
                          ("single", "Play on single click"),
                          ("dark", "Dark Mode")):
            a = view_menu.addAction(tr(text)); a.setCheckable(True); a.setChecked(self.opts[key]); a.setData(key)
            a.toggled.connect(lambda on, k=key: self.set_option(k, on))

        languages = view_menu.addMenu(tr("Language"))
        languages.aboutToShow.connect(lambda: self.fill_languages(languages))
        self.fill_languages(languages)
        languages.menuAction().setObjectName("Language")
        self.collect_menu_items()
        self.default_order = self.menu_order()
        if self.opts.get("menu"): self.apply_menu_order(self.opts["menu"])
        self.pin_exit()

    # Keep About and Exit at the bottom of the Options menu.
    def pin_exit(self):
        for name in ("About", "Exit"):
            a = self.actions_[name]
            for key, menu in self.menu_.items():
                if key != "Shortcuts": menu.removeAction(a)  # the shortcut stays listed there
            self.menu_["Options"].addAction(a)

    # Collect all movable menu entries.
    def collect_menu_items(self):
        self.movable, seen, n = {}, [], 0
        for name in ("Playlists", "View", "Options", "Shortcuts"):
            menu = self.menu_[name]; menu.menuAction().setObjectName(name)
            for a in menu.actions():
                if a.isSeparator():
                    n += 1; a.setObjectName(f"sep{n}")
                elif a in seen:
                    continue
                elif a.data(): a.setObjectName(a.data())
                seen.append(a); self.movable[a.objectName()] = a
        self.copies = [a for a in self.menu_["Shortcuts"].actions()
                       if any(a in self.menu_[m].actions() for m in ("Playlists", "View", "Options")) and not a.isSeparator()]
        for a in self.menu_["Shortcuts"].actions():
            if a in self.copies: self.movable.pop(a.objectName(), None)
        for name in ("Playlists", "View", "Options"):  # originals belong to their first menu
            for a in self.menu_[name].actions(): self.movable[a.objectName()] = a

    # Current order of menus and entries.
    def menu_order(self):
        items = {}
        for name in ("Playlists", "View", "Options", "Shortcuts"):
            items[name] = [a.objectName() for a in self.menu_[name].actions()
                           if a.objectName() in self.movable and not (name == "Shortcuts" and a in self.copies
                               and any(a in self.menu_[m].actions() for m in ("Playlists", "View", "Options")))]
        return {"bar": [a.objectName() for a in self.menu_bar.actions()], "items": items}

    # Rearrange the menus.
    def apply_menu_order(self, order):
        if "Playlists" not in order.get("items", {}):
            return  # order saved with the old menu structure
        placed = {i for name, ids in order["items"].items() if name in self.default_order["items"] for i in ids}
        for name, default in self.default_order["items"].items():
            ids = [i for i in order["items"].get(name, []) if i in self.movable]
            ids += [i for i in default if i not in placed]  # entries added by later versions
            menu = self.menu_[name]
            for a in menu.actions(): menu.removeAction(a)
            for i in ids: menu.addAction(self.movable[i])
        shortcuts = self.menu_["Shortcuts"]
        shortcuts.addSeparator()
        for a in self.copies: shortcuts.addAction(a)
        tops = {a.objectName(): a for a in self.menu_bar.actions()}
        for a in tops.values(): self.menu_bar.removeAction(a)
        for name in order["bar"] + [n for n in tops if n not in order["bar"]]:
            if name in tops: self.menu_bar.addAction(tops[name])

    # Dialog to customize the menus.
    def menu_dialog(self):
        d = QDialog(self); d.setWindowTitle(tr("Customize menus …")); d.resize(380, 520); box = QVBoxLayout(d)
        box.addWidget(QLabel(tr("Move entries with the mouse.")))
        tree = QTreeWidget(); tree.setHeaderHidden(True); tree.setDragDropMode(QAbstractItemView.InternalMove)
        box.addWidget(tree)
        # Write the texts of one row.
        def fill(order):
            tree.clear()
            for name in order["bar"]:
                top = QTreeWidgetItem(tree, [tr(name)]); top.setData(0, Qt.UserRole, name)
                for i in order["items"].get(name, []):
                    if i not in self.movable: continue
                    a = self.movable[i]
                    child = QTreeWidgetItem(top, ["――――" if a.isSeparator() else a.text()])
                    child.setData(0, Qt.UserRole, i); child.setFlags(child.flags() & ~Qt.ItemIsDropEnabled)
                top.setExpanded(True)
        fill(self.menu_order())
        box.addWidget(self.button(tr("Restore defaults"), lambda: fill(self.default_order)))
        ok = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok.accepted.connect(d.accept); ok.rejected.connect(d.reject); box.addWidget(ok)
        if d.exec() != QDialog.Accepted: return
        order = {"bar": [], "items": {n: [] for n in self.default_order["items"]}}
        # Go back or forward through the played songs.
        def walk(node, menu):
            key = node.data(0, Qt.UserRole)
            if key in self.default_order["bar"]:
                order["bar"].append(key); menu = key
            elif menu in order["items"]:
                order["items"][menu].append(key)
            for k in range(node.childCount()): walk(node.child(k), menu)
        for k in range(tree.topLevelItemCount()): walk(tree.topLevelItem(k), None)
        self.apply_menu_order(order); self.pin_exit(); self.opts["menu"] = order; self.save()

    # Choose the language (applied after restart).
    def set_language(self, code):
        self.lang = code; self.save()
        for a in self.menu_["View"].findChildren(QMenu): a.close()
        QMessageBox.information(self, NAME, tr("The language is applied at the next start."))

    # Current content of all playlists.
    def snapshot(self):
        return [(self.tab_name(self.tabs.indexOf(v)), [i.data(0, Qt.UserRole) for i in self.items(v)])
                for v in self.playlists()]

    # Record playlist changes for undo.
    def track(self):
        if not self.isEnabled() or QApplication.mouseButtons() != Qt.NoButton: return
        now = self.snapshot()
        if now != self.last:
            self.undo_stack = (self.undo_stack + [self.last])[-100:]
            self.redo_stack.clear(); self.last = now
            self.update_arrows()

    # Enable or disable back/forward.
    def update_arrows(self):
        self.undo_button.setEnabled(self.step > 0)
        self.redo_button.setEnabled(self.step < len(self.trail) - 1)

    # Go back or forward through the played songs.
    def walk(self, direction):
        target = self.step + direction
        if not 0 <= target < len(self.trail): return
        self.step = target; view, path = self.trail[target]
        views = self.views()
        order = ([view] if view in views else []) + [v for v in views if v is not view]
        found = next(((v, i) for v in order for i in self.items(v) if i.data(0, Qt.UserRole) == path), None)
        self.walking = True
        try:
            if found:
                self.tabs.setCurrentWidget(found[0]); self.start(found[1])
                found[0].scrollToItem(found[1])
            else:  # the song is in no list any more
                self.mark(""); self.current = None; self.path = path
                self.player.setSource(QUrl.fromLocalFile(path)); self.player.play(); self.show_song(path)
        finally:
            self.walking = False
        self.update_arrows()

    # Undo the last playlist change.
    def undo(self):
        self.track()
        if self.undo_stack:
            self.redo_stack.append(self.last); self.restore(self.undo_stack.pop())

    # Redo an undone change.
    def redo(self):
        self.track()
        if self.redo_stack:
            self.undo_stack.append(self.last); self.restore(self.redo_stack.pop())

    # Restore a playlist snapshot.
    def restore(self, state):
        while len(self.playlists()) < len(state): self.new_tab("Playlist")
        while len(self.playlists()) > len(state):
            view = self.playlists()[-1]
            self.tabs.removeTab(self.tabs.indexOf(view)); view.deleteLater()
        times = {i.data(0, Qt.UserRole): i.data(0, Qt.UserRole + 3) for v in self.playlists() for i in self.items(v)}
        lost = False
        for view, (name, paths) in zip(self.playlists(), state):
            self.tabs.setTabText(self.tabs.indexOf(view), name.replace("&", "&&"))
            if paths == [i.data(0, Qt.UserRole) for i in self.items(view)]: continue
            lost = lost or self.current in self.items(view)
            view.clear(); view.sorting = None; view.header().setSortIndicatorShown(False)
            for path in paths: self.append(view, path)
            for item in self.items(view):
                item.setData(0, Qt.UserRole + 3, times.get(item.data(0, Qt.UserRole)) or time.time_ns())
        if lost:  # find the playing song in the restored list
            self.current = next((i for v in self.playlists() for i in self.items(v)
                                 if i.data(0, Qt.UserRole) == self.path), None)
            if self.player.playbackState() != QMediaPlayer.StoppedState: self.mark("▶")
        self.last = self.snapshot(); self.update_arrows(); self.rebuild(); self.save()

    # Fill automatic tabs (rated songs or whole library).
    def fill_gold(self):
        auto = [v for v in self.playlists() if v.mode]
        if not auto: return
        pool = dict.fromkeys(self.library)
        for v in self.playlists():
            if not v.mode: pool.update(dict.fromkeys(i.data(0, Qt.UserRole) for i in self.items(v)))
        for v in auto:
            wanted = ([p for p in pool if self.info(p).get("stars")] if v.mode == "gold"
                      else sorted(self.library, key=lambda p: self.label(p).casefold()))
            if {i.data(0, Qt.UserRole) for i in self.items(v)} == set(wanted): continue
            playing = self.current in self.items(v)
            v.clear()
            for path in wanted: self.append(v, path)
            self.apply_sort(v)
            if playing:
                self.current = next((i for i in self.items(v) if i.data(0, Qt.UserRole) == self.path), None)
                self.mark("▶")

    # Mark a tab as automatic or normal.
    def apply_mode(self, view, mode):
        view.mode = mode
        view.empty_text = tr({"gold": GOLD_HINT, "all": ALL_HINT}[mode]) if mode else ""
        view.viewport().update()

    # Switch a tab's automatic mode, keeping its own songs.
    def set_mode(self, view, mode):
        if mode and not view.mode:  # remember the own songs
            view.backup = [i.data(0, Qt.UserRole) for i in self.items(view)]
        if self.current in self.items(view): self.current = None
        view.clear(); self.apply_mode(view, mode)
        if not mode:
            for path in view.backup or []: self.append(view, path)
            view.backup = None
        self.rebuild(); self.save()

    # The list that has the focus.
    def active_list(self):
        widget = QApplication.focusWidget()
        return widget if isinstance(widget, List) else self.view()

    # Copy the selected songs to the clipboard.
    def copy(self):
        source = self.active_list()
        paths = [i.data(0, Qt.UserRole) for i in self.items(source) if i.isSelected()]
        if paths:
            mime = QMimeData(); mime.setUrls([QUrl.fromLocalFile(x) for x in paths])
            mime.setText("\n".join(paths)); QApplication.clipboard().setMimeData(mime)
        return source

    # Copy and remove from the list; files are never deleted.
    def cut(self):
        source = self.copy()  # removes from the list only, never the file
        if source in self.playlists() and not source.gold:
            self.tabs.setCurrentWidget(source); self.remove()

    # Insert files from the clipboard.
    def paste(self):
        view = self.view()
        if view.history or view.gold:
            return self.note(tr("Nothing can be pasted here."))
        paths = [u.toLocalFile() for u in QApplication.clipboard().mimeData().urls() if u.isLocalFile()]
        current = view.currentItem()
        row = view.indexOfTopLevelItem(current) + 1 if current else view.topLevelItemCount()
        count = view.topLevelItemCount()
        self.add(paths, view)
        new = [view.topLevelItem(n) for n in range(count, view.topLevelItemCount())]
        if new: view.move_items(new, row)
        self.save()

    # Playlist that receives opened songs.
    def default_view(self):
        lists = [v for v in self.playlists() if not v.gold] or self.playlists()
        name = self.opts.get("default_list")
        return next((v for v in lists if self.tab_name(self.tabs.indexOf(v)) == name), lists[0])

    # Choose the default playlist.
    def set_default_list(self, view):
        self.opts["default_list"] = self.tab_name(self.tabs.indexOf(view)); self.save()

    def add_layout_menu(self, bar):
        menu = QMenu("Layout", self)
        self.menu_["View"].addMenu(menu); menu.menuAction().setObjectName("Layout")
        menu.aboutToShow.connect(lambda: self.fill_layout_menu(menu))
        self.fill_layout_menu(menu)

    def fill_languages(self, menu):
        """Rebuilt on every opening, so a new file in lang/ shows up at once."""
        menu.clear()
        for code in language_codes():
            a = menu.addAction("English" if code == "en" else language(code).get("_name", code))
            a.setCheckable(True); a.setChecked(code == self.lang)
            a.triggered.connect(lambda _=False, c=code: self.set_language(c))

    def set_option(self, key, on):
        if key == "history": self.show_history(on)
        else: self.opts[key] = on
        if key == "dark": self.apply_style(); self.refresh_all()
        if key == "ext": self.refresh_all(); self.rebuild()
        if key == "show_song": self.show_song(self.path)
        self.save()

    # About box with the project link.
    def about(self):
        link = "https://github.com/user239393/MyMusicPlayer/"
        QMessageBox.about(self, NAME, f'<b>{NAME}</b><br>{tr("My own music player.")}<br><br><a href="{link}">{link}</a>')

    # Dialog to change keyboard shortcuts.
    def edit_keys(self):
        dialog = QDialog(self); dialog.setWindowTitle(tr("Keyboard shortcuts")); dialog.resize(420, 480)
        # highlight the field being edited
        dialog.setStyleSheet(f"QKeySequenceEdit QLineEdit:focus {{ background: {THEME['select']}; "
                             f"border: 2px solid {THEME['accent']}; }}")
        outer = QVBoxLayout(dialog); area = QScrollArea(); area.setWidgetResizable(True); outer.addWidget(area)
        inner = QWidget(); form = QFormLayout(inner); area.setWidget(inner)
        edits = {}
        for name, action in self.actions_.items():
            edits[name] = QKeySequenceEdit(action.shortcut()); form.addRow(tr(name), edits[name])
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept); buttons.rejected.connect(dialog.reject); outer.addWidget(buttons)
        if dialog.exec() != QDialog.Accepted: return
        new = {n: e.keySequence().toString() for n, e in edits.items()}
        used = [k for k in new.values() if k]
        if len(used) != len(set(used)):
            QMessageBox.warning(self, NAME, tr("A shortcut is used twice. Nothing changed.")); return
        for name, key in new.items(): self.actions_[name].setShortcut(QKeySequence(key))
        self.keys = new; self.save()

    # Tab title without mnemonic escaping.
    def tab_name(self, i):
        return self.tabs.tabText(i).replace("&&", "\0").replace("&", "").replace("\0", "&")

    # Ask for a playlist name.
    def ask_name(self, old=""):
        name, ok = QInputDialog.getText(self, "Playlist", tr("Name:"), text=old)
        return name.strip() if ok else ""

    # New playlist.
    def create_tab(self):
        name = self.ask_name()
        if name:
            self.new_tab(name); self.tabs.setCurrentIndex(self.tabs.count() - 1); self.save()

    # Rename a playlist.
    def rename_tab(self, index=None):
        if index is None: index = self.tabs.currentIndex()
        if index < 0: return self.create_tab()
        if self.tabs.widget(index).history: return
        name = self.ask_name(self.tab_name(index))
        if not name: return
        if self.tab_name(index) == self.opts.get("default_list"): self.opts["default_list"] = name
        self.tabs.setTabText(index, name.replace("&", "&&")); self.save()

    # Delete a playlist (the last one is only cleared).
    def delete_tab(self, index=None):
        if index is None: index = self.tabs.currentIndex()
        view = self.tabs.widget(index)
        if view.history:
            self.tabs.setCurrentWidget(view); return self.clear_list()
        last = len(self.playlists()) == 1
        question = tr("Clear playlist “{}”? Your music files are kept." if last else
                      "Delete playlist “{}”? Your music files are kept.").format(self.tab_name(index))
        if QMessageBox.question(self, NAME, question) != QMessageBox.Yes: return
        if self.current in self.items(view): self.player.stop(); self.current = None
        if last: view.clear()
        else: self.tabs.removeTab(index); view.deleteLater()
        self.rebuild(); self.save()

    # Empty the current list.
    def clear_list(self):
        view = self.view()
        if view.history and QMessageBox.question(self, NAME, tr("Really delete the history?")) != QMessageBox.Yes:
            return
        if self.current in self.items(view): self.player.stop(); self.current = None
        view.clear()
        if view.history: self.history = []; write_history(self.history)
        self.rebuild(); self.save()

    # Context menu next to the tabs.
    def empty_tab_menu(self, pos):
        bar = self.tabs.tabBar()
        if pos.y() <= bar.height(): self.tab_menu(bar.mapFrom(self.tabs, pos))

    # Context menu of a tab.
    def lock_tabs(self, on):
        """Keep the tabs where they are: no moving by mouse."""
        self.opts["lock_tabs"] = on; self.tabs.setMovable(not on); self.save()

    def tab_menu(self, pos):
        i = self.tabs.tabBar().tabAt(pos); m = QMenu(self)
        m.addAction(tr("New playlist …")).triggered.connect(lambda: self.create_tab())
        lock = m.addAction(tr("Lock tabs")); lock.setCheckable(True); lock.setChecked(self.opts["lock_tabs"])
        lock.toggled.connect(lambda on: self.lock_tabs(on))
        if i >= 0:
            m.addAction(tr("Rename …")).triggered.connect(lambda: self.rename_tab(i))
            m.addAction(tr("Delete")).triggered.connect(lambda: self.delete_tab(i))
            if not self.tabs.widget(i).history:
                for mode, text in (("gold", "Only songs with Windows stars"), ("all", "All songs of the library")):
                    a = m.addAction(tr(text)); a.setCheckable(True); a.setChecked(self.tabs.widget(i).mode == mode)
                    a.toggled.connect(lambda on, md=mode: self.set_mode(self.tabs.widget(i), md if on else ""))
                m.addAction(tr("Set as default playlist")).triggered.connect(
                    lambda: self.set_default_list(self.tabs.widget(i)))
        m.exec(self.tabs.tabBar().mapToGlobal(pos))

    # Context menu of a song.
    def song_menu(self, source, pos):
        item = source.itemAt(pos)
        if not item: return
        if not item.isSelected(): source.setCurrentItem(item)
        paths = [i.data(0, Qt.UserRole) for i in source.selectedItems()]
        m = QMenu(self)
        m.addAction(tr("Show file in folder")).triggered.connect(
            lambda: self.reveal(item.data(0, Qt.UserRole)))
        sub = m.addMenu(tr("Add to playlist"))
        for v in self.playlists():
            sub.addAction(self.tabs.tabText(self.tabs.indexOf(v))).triggered.connect(
                lambda _=False, v=v: (self.add(paths, v), self.save()))
        if source is not self.albums:
            m.addAction(tr("Remove from list")).triggered.connect(lambda: self.remove())
        m.exec(source.viewport().mapToGlobal(pos))

    # Library folders, open behaviour and mouse wheel.
    def settings_dialog(self):
        d = QDialog(self); d.setWindowTitle(tr("Settings")); d.setMinimumWidth(420)
        form = QFormLayout(d); form.setVerticalSpacing(5)
        def heading(text):
            label = QLabel(tr(text)); label.setStyleSheet("font-weight: bold; padding-top: 6px;"); form.addRow(label)
        heading("Music library")
        folders = QListWidget(); folders.addItems(self.folders); folders.setFixedHeight(72); form.addRow(folders)
        def add():
            f = QFileDialog.getExistingDirectory(d, tr("Music library"))
            if f and not folders.findItems(f, Qt.MatchExactly): folders.addItem(f)
        row = QHBoxLayout(); form.addRow(row)
        row.addWidget(self.button(tr("Add folder …"), add))
        row.addWidget(self.button(tr("Remove"), lambda: folders.takeItem(folders.currentRow()))); row.addStretch()
        interval = QSpinBox(); interval.setRange(0, 1440); interval.setSuffix(" min"); interval.setValue(self.opts["interval"])
        interval.setSpecialValueText(tr("Off")); form.addRow(tr("Rescan interval:"), interval)

        heading("Opening files")
        mode = QComboBox()
        for code, text in (("replace", "Replace default playlist and play"), ("add", "Add to default playlist and play"),
                           ("play", "Play without adding")):
            mode.addItem(tr(text), code)
        mode.setCurrentIndex(mode.findData(self.opts["open"])); form.addRow(tr("On double-click:"), mode)
        target = QComboBox()
        lists = [v for v in self.playlists() if not v.gold]
        for v in lists:
            target.addItem(self.tab_name(self.tabs.indexOf(v)))
        if self.default_view() in lists: target.setCurrentIndex(lists.index(self.default_view()))
        form.addRow(tr("Default playlist:"), target)
        links = QHBoxLayout(); form.addRow(links)
        links.addWidget(self.button(tr("Set as default player"), lambda: self.associate(False)))
        if sys.platform == "win32":
            links.addWidget(self.button(tr("Remove file associations"), lambda: self.associate(True)))
        links.addStretch()

        heading("Appearance")
        look = QHBoxLayout(); form.addRow(look)
        for text, fn in (("Font and scaling …", self.display_dialog), ("Colors …", self.color_dialog),
                         ("Customize menus …", self.menu_dialog)):
            look.addWidget(self.button(tr(text), fn))
        look.addStretch()

        heading("Mouse wheel")
        rows = QSpinBox(); rows.setRange(1, 30); rows.setValue(self.opts["wheel_list"])
        percent = QSpinBox(); percent.setRange(1, 25); percent.setValue(self.opts["wheel_volume"]); percent.setSuffix(" %")
        form.addRow(tr("Playlist scroll step (rows):"), rows)
        form.addRow(tr("Volume step:"), percent)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(d.accept); buttons.rejected.connect(d.reject); form.addRow(buttons)
        if d.exec() != QDialog.Accepted: return
        self.opts["wheel_list"], self.opts["wheel_volume"] = rows.value(), percent.value(); self.set_wheel()
        self.folders = [folders.item(i).text() for i in range(folders.count())]
        self.opts["interval"], self.opts["open"] = interval.value(), mode.currentData()
        if target.currentText(): self.opts["default_list"] = target.currentText()
        self.set_interval(); self.save(); self.start_scan()

    # Set up the file associations.
    def associate(self, remove):
        try:
            register_types(remove, self.drop_server is not None)
        except (OSError, subprocess.SubprocessError) as e:
            QMessageBox.warning(self, NAME, str(e)); return
        if sys.platform == "win32" and not remove:
            QMessageBox.information(self, NAME, tr("Windows only lets you choose the default app. Please set the file types to MyMusicPlayer in the next window."))
            os.startfile("ms-settings:defaultapps?registeredAppUser=MyMusicPlayer")
        else:
            QMessageBox.information(self, NAME, tr("Done."))

    # List the saved layouts.
    def fill_layout_menu(self, m):
        layouts = read_json(SETTINGS / "layouts.json")
        m.clear()
        m.addAction(tr("Save layout …")).triggered.connect(lambda: self.save_layout())
        m.addAction(tr("Default layout")).triggered.connect(lambda: self.default_layout())
        if layouts:
            m.addSeparator()
            load = m.addMenu(tr("Load layout"))
            for name in sorted(layouts, key=str.casefold):
                load.addAction(name.replace("&", "&&")).triggered.connect(lambda _=False, n=name: self.load_layout(n))
            m.addSeparator(); sub = m.addMenu(tr("Delete layout"))
            for name in sorted(layouts, key=str.casefold):
                sub.addAction(name.replace("&", "&&")).triggered.connect(lambda _=False, n=name: self.delete_layout(n))

    # Save the current interface under a name.
    def save_layout(self):
        name, ok = QInputDialog.getText(self, "Layout", tr("Name:"))
        name = name.strip()
        if not ok or not name: return
        layouts = read_json(SETTINGS / "layouts.json")
        if name in layouts and QMessageBox.question(self, NAME, tr("Overwrite the existing layout?")) != QMessageBox.Yes:
            return
        g = self.normalGeometry() if self.isMaximized() else self.geometry()
        layouts[name] = {"window": [g.x(), g.y(), g.width(), g.height()], "max": self.isMaximized(),
            "ratio": self.split.ratio, "cols": self.cols, "widths": self.opts.get("widths", {}),
            "fixed": self.opts.get("fixed", {}), "opts": {k: self.opts[k] for k in LAYOUT_OPTS if k in self.opts},
            "menu": self.menu_order(), "keys": {n: a.shortcut().toString() for n, a in self.actions_.items()}}
        write_json("layouts.json", layouts); self.note(tr("Layout saved:") + " " + name)

    # Apply a saved layout.
    def load_layout(self, name):
        data = read_json(SETTINGS / "layouts.json").get(name)
        if not data: return
        self.cols = data["cols"]; self.check_cols()
        self.opts.update(data["opts"], widths=data["widths"], fixed=data["fixed"])
        for key in self.cols["left"] + self.cols["right"]:
            if key.startswith("fmt:"): COLS[key] = (key[4:], 150)
        if data["max"]:
            self.showMaximized()
        else:
            self.showNormal(); self.setGeometry(*data["window"])
        self.split.ratio = data["ratio"]
        left = round(self.split.width() * self.split.ratio); self.split.setSizes([left, self.split.width() - left])
        if "menu" in data:
            self.apply_menu_order(data["menu"]); self.pin_exit(); self.opts["menu"] = data["menu"]
        if "keys" in data:
            self.keys = data["keys"]
            for name, key in self.keys.items():
                if name in self.actions_: self.actions_[name].setShortcut(QKeySequence(key))
        self.apply_style(); self.show_history(self.opts["history"])
        for action in self.movable.values():  # update the check marks in the menu
            key = action.data()
            if key in LAYOUT_OPTS:
                action.blockSignals(True); action.setChecked(self.opts[key]); action.blockSignals(False)
        self.show_song(self.path if self.player.playbackState() != QMediaPlayer.StoppedState else None)
        self.refresh_all(); self.rebuild(); self.save()

    # Delete a saved layout.
    def delete_layout(self, name):
        if QMessageBox.question(self, NAME, tr("Delete layout") + f": {name}?") != QMessageBox.Yes: return
        layouts = read_json(SETTINGS / "layouts.json"); layouts.pop(name, None)
        write_json("layouts.json", layouts)

    # Apply the mouse wheel settings.
    def set_wheel(self):
        List.wheel_rows, Volume.wheel_step = self.opts["wheel_list"], self.opts["wheel_volume"]

    # Start the automatic rescan timer.
    def default_layout(self):
        """Columns, widths, window size and split as on the first start."""
        self.cols = {k: list(v) for k, v in DEFAULT_COLS.items()}
        self.opts["fixed"] = {k: dict(v) for k, v in DEFAULT_FIXED.items()}
        self.opts["align"] = {k: dict(v) for k, v in DEFAULT_ALIGN.items()}
        self.opts["widths"] = {}
        self.showNormal(); self.resize(515, 676); self.split.ratio = Split.ratio
        left = round(self.split.width() * Split.ratio); self.split.setSizes([left, self.split.width() - left])
        self.refresh_all(); self.rebuild(); self.save()

    def set_interval(self):
        self.rescan.stop()
        if self.opts["interval"]: self.rescan.start(self.opts["interval"] * 60000)

    # Rescan unless a scan is running.
    def auto_scan(self):
        if not self.timer.isActive(): self.start_scan()

    # Scan the library in small steps so the player stays usable.
    def start_scan(self):
        self.found = {}
        self.scan = itertools.chain.from_iterable(self.collect([f]) for f in list(self.folders))
        self.timer.start(5)

    # Process the next files of the library scan.
    def scan_step(self):
        batch = list(itertools.islice(self.scan, 10))
        for path in batch:
            self.changed |= path not in self.library
            try:  # re-read changed files (e.g. new rating)
                if path in self.meta and self.meta[path].get("mtime") != os.path.getmtime(path):
                    del self.meta[path]; self.changed = True
            except OSError:
                pass
            self.info(path); self.found[path] = None; self.library[path] = None
        if not batch:
            self.timer.stop()
            changed = self.library.keys() != self.found.keys() or self.changed
            self.library, self.changed = self.found, False
            if changed: self.rebuild(); self.save()

    # The current tab.
    def view(self): return self.tabs.currentWidget()

    # Create a playlist widget.
    def make_view(self):
        v = List(self.add)
        self.apply_columns(v, "right"); self.header_menu_for(v, "right")
        v.itemDoubleClicked.connect(lambda item, _: self.activate(item, self.double, False))
        v.itemClicked.connect(lambda item, _: self.activate(item, self.double, True))
        v.setContextMenuPolicy(Qt.CustomContextMenu)
        v.customContextMenuRequested.connect(lambda pos: self.song_menu(v, pos))
        return v

    # Add a playlist tab.
    def new_tab(self, name, paths=()):
        v = self.make_view()
        at = next((i for i, w in enumerate(self.views()) if w.history), self.tabs.count())
        self.tabs.insertTab(at, v, name.replace("&", "&&")); self.add(paths, v, rebuild=False)

    # Cached tags of a file.
    def info(self, path):
        if path not in self.meta or "stars" not in self.meta[path]:
            p = Path(path); m = {"title": p.stem, "artist": "", "album": p.parent.name, "sec": 0, "bitrate": 0, "stars": bool(Tags and read_stars(path))}
            try: m["mtime"] = os.path.getmtime(path)
            except OSError: m["mtime"] = 0
            try:
                f = Tags(path, easy=True) if Tags else None
                if f is not None:
                    m["sec"] = f.info.length
                    m.update(bitrate=getattr(f.info, "bitrate", 0), samplerate=getattr(f.info, "sample_rate", 0),
                             channels=getattr(f.info, "channels", 0))
                    for key in ("title", "artist", "album", "albumartist", "tracknumber", "discnumber",
                                "date", "genre", "composer"):
                        if f.get(key): m[key] = f[key][0]
            except Exception:
                pass  # broken tags: the file name is enough
            self.meta[path] = m
        return self.meta[path]

    # All audio files from files, folders and playlists.
    def collect(self, paths):
        for raw in paths:
            try:
                p = resolve(Path(raw))
                if p.is_dir():
                    for folder, dirs, files in os.walk(p):
                        dirs.sort()
                        for name in sorted(files):
                            f = resolve(Path(folder) / name)
                            if f.suffix.lower() in EXT and f.is_file(): yield str(f)
                elif p.suffix.lower() in (".m3u", ".m3u8"):
                    for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                        if not line.strip() or line.startswith("#"): continue
                        f = resolve(p.parent / line.strip())
                        if f.suffix.lower() in EXT and f.is_file(): yield str(f)
                elif p.suffix.lower() in EXT and p.is_file():
                    yield str(p)
            except OSError:
                continue  # skip locked or missing files

    # Add files to a list.
    def add(self, paths, view=None, rebuild=True):
        view = view if view is not None else self.view()
        self.setEnabled(False)  # no clicks while reading
        try:
            if view.history or view.gold: view = self.default_view()
            for n, path in enumerate(self.collect(paths), 1):
                self.append(view, path)
                if n % 50 == 0:  # keep the window responsive
                    self.status.setText(tr("Reading tracks:") + f" {n}")
                    QApplication.processEvents()
        finally:
            self.setEnabled(True); self.update_status()
        if rebuild: self.rebuild()

    # All rows of a list.
    def items(self, view):
        return [view.topLevelItem(i) for i in range(view.topLevelItemCount())]

    # Refresh automatic tabs and search results.
    def rebuild(self):
        self.fill_gold()
        self.filter(self.search.text())

    # Show the search results on the left.
    def filter(self, text):
        self.albums.clear()
        words = text.lower().split()
        if not words: return
        paths = dict.fromkeys(i.data(0, Qt.UserRole) for v in self.playlists()
                              for i in self.items(v))
        paths.update(self.library)
        for path in sorted(paths, key=lambda x: self.label(x).casefold()):
            m = self.info(path)
            haystack = f"{m.get('artist', '')} {m['title']} {m['album']} {Path(path).name}".lower()
            if all(w in haystack for w in words):
                self.append(self.albums, path)
        if self.albums.sorting: self.apply_sort(self.albums)
        else:  # alphabetically by the first column
            items = self.albums.invisibleRootItem().takeChildren()
            self.albums.addTopLevelItems(sorted(items, key=lambda x: x.text(0).casefold()))

    # Add a search result to the default playlist and play it.
    def play_hit(self, hit, _):
        path, view = hit.data(0, Qt.UserRole), self.default_view()
        item = next((i for i in self.items(view) if i.data(0, Qt.UserRole) == path), None)
        if item is None:
            self.add([path], view, False); item = view.topLevelItem(view.topLevelItemCount() - 1)
        self.tabs.setCurrentWidget(view)
        if item: self.double(item)

    # Play a list entry.
    def start(self, item):
        self.mark(""); self.current = item; self.resume = None
        path = item.data(0, Qt.UserRole); item.setData(0, Qt.UserRole + 2, True)
        if not self.walking:
            self.trail = (self.trail[:self.step + 1] + [(item.treeWidget(), path)])[-200:]
            self.step = len(self.trail) - 1; self.update_arrows()
        if self.opts["history"] and not item.treeWidget().history:
            self.history.append(path); write_history(self.history)
            for v in self.views():
                if v.history: self.append(v, path); v.scrollToBottom()
        self.player.setSource(QUrl.fromLocalFile(path)); self.player.play(); self.mark("▶"); self.path = path; self.show_song(path)
        item.treeWidget().setCurrentItem(item)

    # Play or resume.
    def play(self):
        if self.player.playbackState() == QMediaPlayer.PausedState: self.player.play()
        else:
            item = self.view().currentItem()
            if self.shuffle.isChecked() and (item is None or item is self.current):
                item = self.shuffle_next(self.view())
                if item is None:  # all played: new round
                    self.current = None; self.new_round(); item = self.shuffle_next(self.view())
            item = item or self.view().topLevelItem(0)
            if item: self.start(item)

    # Pause or resume.
    def pause(self):
        playing = self.player.playbackState() == QMediaPlayer.PlayingState
        self.player.pause() if playing else self.player.play()

    # Start a new shuffle round.
    def new_round(self, *_):
        for view in self.views():
            for item in self.items(view): item.setData(0, Qt.UserRole + 2, item is self.current)

    # Random song not yet played.
    def shuffle_next(self, view):
        rest = [i for i in self.items(view) if not i.data(0, Qt.UserRole + 2)]
        return random.choice(rest) if rest else None

    # Remove the selection from the list; the current song keeps playing.
    def remove(self):
        view = self.view()
        if self.current and self.current in self.items(view) and self.current.isSelected():
            above = self.items(view)[:view.indexOfTopLevelItem(self.current)]
            self.resume = (view, sum(not i.isSelected() for i in above))  # continue here afterwards
        for item in self.view().selectedItems():
            if item is self.current: self.current = None  # keeps playing
            self.view().takeTopLevelItem(self.view().indexOfTopLevelItem(item))
            path = item.data(0, Qt.UserRole)
            if self.view().history and path in self.history:
                self.history.remove(path); write_history(self.history)
        self.rebuild(); self.save()

    # Continue when a song ends.
    def ended(self, status):
        if status == QMediaPlayer.EndOfMedia: self.advance()

    # Play the next song.
    def advance(self):
        if not self.current:
            if self.resume:  # the removed song has finished
                view, row = self.resume; self.resume = None
                if view in self.views():
                    nxt = self.shuffle_next(view) if self.shuffle.isChecked() else view.topLevelItem(row)
                    if nxt: self.start(nxt)
            return
        try:
            view = self.current.treeWidget()
            nxt = (self.shuffle_next(view) if self.shuffle.isChecked()
                   else view.topLevelItem(view.indexOfTopLevelItem(self.current) + 1))
        except (RuntimeError, AttributeError):  # the entry was removed meanwhile
            return
        if nxt: self.start(nxt)

    # Show a message in the status bar without interrupting.
    def note(self, text):
        self.note_until = time.monotonic() + 6; self.status.setText(text); self.status.setToolTip(text)

    # Skip a file that cannot be played.
    def failed(self, msg):
        self.note(tr("Skipped:") + f" {Path(self.path or '').name} ({msg})")
        self.fails += 1
        view = self.current.treeWidget() if self.current else None
        if view and self.fails < view.topLevelItemCount(): QTimer.singleShot(300, self.advance)

    # Show the current song in the title.
    def show_song(self, path):
        text = self.label(path) if path and self.opts["show_song"] else NAME
        self.title_label.setText(text); self.setWindowTitle(text)

    # Handle files opened from the file manager.
    def queue_open(self, paths):
        """Collect files arriving one by one and add them in one go."""
        self.incoming += paths
        self.collect_timer.start(600)

    def open_queued(self):
        if not self.isEnabled():  # still adding the previous batch
            return self.collect_timer.start(600)
        paths, self.incoming = self.incoming, []
        self.open_external(paths)

    def open_external(self, paths):
        self.showMaximized() if self.isMaximized() else self.showNormal()
        self.raise_(); self.activateWindow()
        files = list(self.collect(paths))
        if not files:
            if paths: self.note(tr("Skipped:") + " " + ", ".join(Path(x).name for x in paths))
            return
        burst, self.opened = time.monotonic() - self.opened < 3, time.monotonic()
        if self.opts["open"] == "play":
            if burst: return
            self.mark(""); self.current = None; self.path = files[0]
            self.player.setSource(QUrl.fromLocalFile(files[0])); self.player.play(); self.show_song(files[0])
            return
        view = self.default_view()
        replace = self.opts["open"] == "replace"
        if replace:
            if not burst:
                if self.current in self.items(view): self.current = None
                view.clear()
        have = {i.data(0, Qt.UserRole) for i in self.items(view)}
        self.add([f for f in files if f not in have], view); self.save()
        self.opened = time.monotonic()
        if not burst:  # the clicked song always plays at once
            item = next((i for i in self.items(view) if i.data(0, Qt.UserRole) == files[0]), None)
            if item: self.tabs.setCurrentWidget(view); self.start(item)

    # Playback position changed.
    def position(self, ms):
        self.seek.setValue(ms)
        if ms > 500: self.fails = 0
        self.update_status()

    # Playback state changed.
    def state(self, s):
        if s == QMediaPlayer.PlayingState: self.mark("▶")
        if s == QMediaPlayer.StoppedState:
            self.mark(""); self.show_song(None); self.seek.setValue(0)
        self.update_status()

    # Compose the status bar text.
    def update_status(self):
        if time.monotonic() < self.note_until: return
        state = self.player.playbackState()
        m = self.info(self.path) if self.path and state != QMediaPlayer.StoppedState else None
        view = self.view()
        values = {}
        if state != QMediaPlayer.StoppedState:
            values["state"] = tr("Playing" if state == QMediaPlayer.PlayingState else "Playback paused.")
        if m:
            values["time"] = f"{fmt(self.player.position() / 1000)} / {fmt(self.player.duration() / 1000)}"
            values.update({k: self.expand(f"%{k}%", self.path)
                           for k in ("title", "artist", "album", "type", "bitrate", "samplerate")})
        if view and "count" in self.opts["status"]: values["count"] = f"{view.topLevelItemCount()} Songs"
        if view and "total" in self.opts["status"]:
            sec = sum(self.info(i.data(0, Qt.UserRole))["sec"] for i in self.items(view))
            values["total"] = fmt(sec)
        values["volume"] = f"{self.volume.value()} %"
        self.status.setText("   |   ".join(str(values[k]) for k, _ in STATUS if k in self.opts["status"] and values.get(k)))

    # Choose what the status bar shows.
    def status_menu(self, pos):
        m = QMenu(self)
        for key, name in STATUS:
            a = m.addAction(tr(name)); a.setCheckable(True); a.setChecked(key in self.opts["status"]); a.setData(key)
        chosen = m.exec(self.status.mapToGlobal(pos))
        if chosen:
            key = chosen.data()
            self.opts["status"] = [k for k, _ in STATUS if (k in self.opts["status"]) != (k == key)]
            self.note_until = 0; self.update_status(); self.save()

    # Add files via dialog.
    def open_files(self):
        self.add(QFileDialog.getOpenFileNames(self, tr("Add files"))[0])

    # Add a folder via dialog.
    def open_folder(self):
        d = QFileDialog.getExistingDirectory(self, tr("Add folder"))
        if d: self.add([d])

    # Save the playlist as .m3u8.
    def export(self):
        name = QFileDialog.getSaveFileName(self, tr("Save"), "playlist.m3u8", "Playlist (*.m3u8)")[0]
        if name and Path(name).suffix.lower() not in (".m3u", ".m3u8"):
            name += ".m3u8"  # never overwrite a music file
            if Path(name).exists(): return
        if name: Path(name).write_text("\n".join(i.data(0, Qt.UserRole) for i in self.items(self.view())), encoding="utf-8")

    # Load settings, playlists and history.
    def load(self):
        def get(name): return read_json(SETTINGS / name)
        cfg, pl, lib = get("settings.json"), get("playlists.json"), get("library.json")
        self.meta = lib.get("meta", {}); self.folders = lib.get("folders", [])
        self.library = dict.fromkeys(lib.get("library", []))
        self.keys = cfg.get("keys", {})
        self.lang = cfg.get("lang", "en")
        self.shuffle.setChecked(cfg.get("shuffle", False))
        self.opts.update(cfg.get("opts", {}))
        self.history = read_history()
        self.cols.update(cfg.get("cols", {})); self.apply_style()
        for key in self.cols["left"] + self.cols["right"]:
            if key.startswith("fmt:"): COLS[key] = (key[4:], 150)
        self.check_cols()
        if not self.opts.get("layout_v2"):  # switch a saved old default to the new one, once
            if self.cols["right"] == ["title", "length", "play"]: self.cols["right"][0] = "artist_title"
            for kind, widths in DEFAULT_FIXED.items():
                for column, width in widths.items(): self.opts["fixed"].setdefault(kind, {}).setdefault(column, width)
            self.opts["layout_v2"] = True
        self.apply_columns(self.albums, "left")
        self.split.ratio = read_json(SETTINGS / "window.json").get("ratio", Split.ratio)
        modes = pl.get("modes", []); self.added_times = pl.get("added", [])
        lists = pl.get("lists") or [[n, []] for n in ("Playlist", "All")]
        if isinstance(lists, dict): lists = list(lists.items())
        for name, paths in lists: self.new_tab(name, paths)
        for n, view in enumerate(self.views()):
            times = self.added_times[n] if n < len(self.added_times) else {}
            for item in self.items(view):
                path = item.data(0, Qt.UserRole)
                if path in times: item.setData(0, Qt.UserRole + 3, times[path])
            mode, view.backup = modes[n] if n < len(modes) else ("", None)
            if mode: self.apply_mode(view, mode)
        if not pl:  # first start: the tab "All" shows the whole library
            self.apply_mode(self.tabs.widget(1), "all")
        self.rebuild()
        self.show_history(self.opts["history"]); self.tabs.setCurrentIndex(cfg.get("tab", 0))
        self.volume.setValue(cfg.get("volume", 100)); self.audio.setVolume(self.volume.value() / 100)

    # Save settings and playlists.
    def save(self):
        lists = [[self.tab_name(i), [x.data(0, Qt.UserRole) for x in self.items(self.tabs.widget(i))]]
                 for i in range(self.tabs.count()) if not self.tabs.widget(i).history]
        views = self.playlists()
        write_json("playlists.json", {"lists": lists, "modes": [[v.mode, v.backup] for v in views],
            "added": [{i.data(0, Qt.UserRole): i.data(0, Qt.UserRole + 3) for i in self.items(v)} for v in views]})
        write_json("library.json", {"folders": self.folders, "library": list(self.library), "meta": self.meta})
        write_json("settings.json", {"keys": self.keys, "volume": self.volume.value(),
                                     "lang": self.lang, "shuffle": self.shuffle.isChecked(), "opts": self.opts, "cols": self.cols, "tab": self.tabs.currentIndex()})

    # Save window geometry.
    def save_window(self):
        g = self.normalGeometry() if self.isMaximized() else self.geometry()
        write_json("window.json", {"x": g.x(), "y": g.y(), "w": g.width(),
                                   "h": g.height(), "max": self.isMaximized(), "ratio": self.split.ratio})

    # Save everything on exit.
    def closeEvent(self, e):
        self.timer.stop(); self.save(); self.save_window(); e.accept()

# Append uncaught errors to the log and show them.
def log_error(kind, value, tb):
    text = "".join(traceback.format_exception(kind, value, tb))
    try:
        SETTINGS.mkdir(exist_ok=True)
        with (SETTINGS / "mymusicplayer.log").open("a", encoding="utf-8") as f: f.write(text)
    except OSError:
        pass
    QMessageBox.warning(None, NAME, text[-1500:])

if __name__ == "__main__":
    sys.excepthook = log_error
    scale = read_json(SETTINGS / "settings.json").get("opts", {}).get("scale", 100)
    os.environ["QT_SCALE_FACTOR"] = str(scale / 100)
    lang = read_json(SETTINGS / "settings.json").get("lang", "en")
    TEXTS.update(language(lang))
    # only for "python player.py": an exe keeps the identity of its pinned shortcut
    if sys.platform == "win32" and not getattr(sys, "frozen", False):
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MyMusicPlayer")
    app = QApplication(sys.argv); app.setDesktopFileName("mymusicplayer"); app.setStyle("Fusion")
    pal = app.style().standardPalette(); app.setPalette(pal); app.setWindowIcon(QIcon(app_pixmap()))
    embedding = any(a.lower() in ("-embedding", "/embedding") for a in sys.argv[1:])  # started by Explorer via COM
    files = [os.path.abspath(a) for a in sys.argv[1:] if a.lower() not in ("-embedding", "/embedding")]
    key = "mymusicplayer-" + str(abs(zlib.crc32(str(Path.home()).encode())))
    # Explorer starts one process per selected file: exactly one of them becomes the player
    lock = QLockFile(os.path.join(QDir.tempPath(), key + ".lock"))
    def hand_over(paths):
        for _ in range(100):
            other = QLocalSocket(); other.connectToServer(key)
            if other.waitForConnected(200):
                other.write(json.dumps(paths).encode()); other.waitForBytesWritten(5000)
                other.disconnectFromServer(); return
            time.sleep(0.1)
    if not lock.tryLock(100):  # already running or starting: hand over the files and exit
        if embedding:  # wait for Explorer's call, then pass it on
            relay = start_drop_server(lambda paths: (hand_over(paths), app.quit()))
            if relay:
                QTimer.singleShot(20000, app.quit); app.exec()
        else:
            hand_over(files)
        sys.exit(0)
    QLocalServer.removeServer(key); server = QLocalServer(); server.listen(key)
    w = Main(); w.show()
    w.drop_server = start_drop_server(lambda paths: w.queue_open(paths))
    def receive():
        while server.hasPendingConnections():
            c = server.nextPendingConnection()
            data = b""
            while c.bytesAvailable() or c.waitForReadyRead(1000):  # large lists arrive in pieces
                data += bytes(c.readAll())
            try: w.queue_open(json.loads(data))
            except ValueError: pass
    server.newConnection.connect(receive)
    QTimer.singleShot(0, receive)  # files that arrived while the window was being built
    if files: QTimer.singleShot(300, lambda: w.open_external(files))  # once the window is running
    sys.exit(app.exec())
