"""Colors and Qt stylesheet for the light and dark themes."""

from __future__ import annotations

DARK = {
    "bg": "#1e1f22",
    "card": "#2a2c31",
    "surface": "#26282c",
    "border": "#3b3e45",
    "input_bg": "#1b1c20",
    "code_bg": "#17181b",
    "text": "#eceef1",
    "dim": "#a0a6ae",
    "accent": "#ef6a2b",
    "accent_hover": "#ff7d3f",
    "selection": "rgba(239, 106, 43, 0.28)",
    "hover_overlay": "rgba(255, 255, 255, 0.07)",
    "track": "#3a3d44",
    "success": "#58c27a",
    "warn": "#e2a33d",
    "danger": "#e0584f",
    "pill_neutral_bg": "rgba(255, 255, 255, 0.09)",
    "pill_accent_bg": "rgba(239, 106, 43, 0.18)",
    "pill_ok_bg": "rgba(88, 194, 122, 0.16)",
    "pill_warn_bg": "rgba(226, 163, 61, 0.20)",
    "pill_err_bg": "rgba(224, 88, 79, 0.18)",
    "toast_bg": "#3a3d44",
    "toast_fg": "#ffffff",
    "btn_bg": "#33363c",
    "btn_hover": "#3d4148",
    "icon": "#eceef1",
}

LIGHT = {
    "bg": "#f4f5f7",
    "card": "#ffffff",
    "surface": "#ffffff",
    "border": "#d9dde3",
    "input_bg": "#ffffff",
    "code_bg": "#f6f7f9",
    "text": "#1f2328",
    "dim": "#667085",
    "accent": "#e8612c",
    "accent_hover": "#d4521f",
    "selection": "rgba(232, 97, 44, 0.18)",
    "hover_overlay": "rgba(0, 0, 0, 0.05)",
    "track": "#e3e6ea",
    "success": "#1f8a4c",
    "warn": "#b26a00",
    "danger": "#d0443a",
    "pill_neutral_bg": "rgba(0, 0, 0, 0.07)",
    "pill_accent_bg": "rgba(232, 97, 44, 0.12)",
    "pill_ok_bg": "rgba(31, 138, 76, 0.12)",
    "pill_warn_bg": "rgba(178, 106, 0, 0.14)",
    "pill_err_bg": "rgba(208, 68, 58, 0.12)",
    "toast_bg": "#2f3239",
    "toast_fg": "#ffffff",
    "btn_bg": "#ffffff",
    "btn_hover": "#eef0f3",
    "icon": "#1f2328",
}

_QSS = """
QWidget {{ color: {text}; }}
QMainWindow, QDialog {{ background-color: {bg}; }}
#mainRoot, #pageRoot, #scrollInner {{ background-color: {bg}; }}
#headerBar {{ background-color: {bg}; border-bottom: 1px solid {border}; }}
#headerTitle {{ font-size: 11pt; font-weight: 700; }}
#pageTitle {{ font-size: 15pt; font-weight: 700; }}
#heading {{ font-size: 11pt; font-weight: 700; }}
#cardTitle {{ font-size: 12pt; font-weight: 700; }}
#rowTitle {{ font-weight: 600; }}
#dim {{ color: {dim}; }}
#card {{ background-color: {card}; border: 1px solid {border}; border-radius: 10px; }}
#codeBox {{ background-color: {code_bg}; border: 1px solid {border}; border-radius: 8px; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QLabel[pill="neutral"] {{ background-color: {pill_neutral_bg}; color: {text}; border-radius: 10px; padding: 2px 9px; font-size: 8pt; font-weight: 700; }}
QLabel[pill="accent"] {{ background-color: {pill_accent_bg}; color: {accent}; border-radius: 10px; padding: 2px 9px; font-size: 8pt; font-weight: 700; }}
QLabel[pill="ok"] {{ background-color: {pill_ok_bg}; color: {success}; border-radius: 10px; padding: 2px 9px; font-size: 8pt; font-weight: 700; }}
QLabel[pill="warn"] {{ background-color: {pill_warn_bg}; color: {warn}; border-radius: 10px; padding: 2px 9px; font-size: 8pt; font-weight: 700; }}
QLabel[pill="err"] {{ background-color: {pill_err_bg}; color: {danger}; border-radius: 10px; padding: 2px 9px; font-size: 8pt; font-weight: 700; }}
QLabel#warnText {{ color: {warn}; }}
QLabel#errText {{ color: {danger}; }}
QLabel#okText {{ color: {success}; }}
QPushButton {{ background-color: {btn_bg}; border: 1px solid {border}; border-radius: 8px; padding: 6px 14px; }}
QPushButton:hover {{ background-color: {btn_hover}; }}
QPushButton:pressed {{ background-color: {border}; }}
QPushButton:disabled {{ color: {dim}; }}
QPushButton[kind="primary"] {{ background-color: {accent}; color: #ffffff; border: 1px solid {accent}; font-weight: 600; }}
QPushButton[kind="primary"]:hover {{ background-color: {accent_hover}; border-color: {accent_hover}; }}
QPushButton[kind="primary"]:disabled {{ background-color: {track}; color: {dim}; border-color: {track}; }}
QPushButton[kind="danger"] {{ background-color: {danger}; color: #ffffff; border: 1px solid {danger}; font-weight: 600; }}
QPushButton[kind="flat"] {{ background-color: transparent; border: none; padding: 5px 8px; }}
QPushButton[kind="flat"]:hover {{ background-color: {hover_overlay}; }}
QPushButton[kind="menu"] {{ background-color: transparent; border: none; padding: 4px 10px; font-size: 12pt; font-weight: 700; }}
QPushButton[kind="menu"]:hover {{ background-color: {hover_overlay}; }}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
  background-color: {input_bg}; border: 1px solid {border}; border-radius: 6px;
  padding: 4px 8px; min-height: 22px; selection-background-color: {accent};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border: 1px solid {accent}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background-color: {surface}; border: 1px solid {border}; selection-background-color: {accent}; }}
QPlainTextEdit {{ background-color: {code_bg}; border: 1px solid {border}; border-radius: 8px; padding: 6px; }}
QPlainTextEdit#logView {{ background-color: {code_bg}; }}
QListWidget {{ background: transparent; border: none; }}
QListWidget#sidebar {{ background: transparent; padding: 8px 6px; }}
QListWidget#sidebar::item {{ padding: 9px 14px; border-radius: 8px; margin: 1px 2px; }}
QListWidget#sidebar::item:selected {{ background-color: {selection}; color: {text}; }}
QListWidget#sidebar::item:hover {{ background-color: {hover_overlay}; }}
QListWidget#plainList {{ background: transparent; }}
QListWidget#plainList::item {{ border-radius: 8px; margin: 2px 0px; padding: 2px; }}
QListWidget#plainList::item:selected {{ background-color: {selection}; }}
QListWidget#plainList::item:hover {{ background-color: {hover_overlay}; }}
QProgressBar {{ background-color: {track}; border: none; border-radius: 4px; max-height: 8px; min-height: 8px; }}
QProgressBar::chunk {{ background-color: {accent}; border-radius: 4px; }}
QProgressBar[state="warn"]::chunk {{ background-color: {warn}; }}
QProgressBar[state="over"]::chunk {{ background-color: {danger}; }}
QProgressBar[state="ok"]::chunk {{ background-color: {success}; }}
QMenu {{ background-color: {surface}; border: 1px solid {border}; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background-color: {selection}; }}
QMenu::item:disabled {{ color: {dim}; }}
QToolTip {{ background-color: {surface}; color: {text}; border: 1px solid {border}; padding: 4px; }}
#banner {{ background-color: {card}; border-top: 1px solid {border}; }}
#toast {{ background-color: {toast_bg}; color: {toast_fg}; border-radius: 10px; padding: 8px 18px; font-weight: 600; }}
QCheckBox {{ spacing: 6px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {border}; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0px; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {border}; border-radius: 4px; min-width: 30px; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0px; }}
QFrame#hline {{ background-color: {border}; max-height: 1px; min-height: 1px; border: none; }}
QFrame#vline {{ background-color: {border}; max-width: 1px; min-width: 1px; border: none; }}
"""


def build_qss(colors: dict) -> str:
    return _QSS.format(**colors)


def apply_font(app, platform_key: str) -> None:
    """Use an explicit CJK-capable UI font with point sizes.

    Pixel font sizes in Qt stylesheets combined with a fallback CJK font can make label
    heights smaller than the glyphs on Windows high-DPI displays (text clipped at the bottom).
    Point sizes scale with the display DPI and explicit families keep metrics consistent.
    """
    from PySide6.QtGui import QFont, QFontDatabase

    candidates = {
        "windows": ["Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"],
        "darwin": ["PingFang SC", "Hiragino Sans GB", "Helvetica Neue"],
        "linux": [
            "Noto Sans CJK SC",
            "Source Han Sans SC",
            "WenQuanYi Micro Hei",
            "Noto Sans",
            "DejaVu Sans",
        ],
    }.get(platform_key, [])
    available = set(QFontDatabase.families())
    family = next((name for name in candidates if name in available), "")
    font = QFont(app.font())
    if family:
        font.setFamily(family)
    font.setPointSizeF(10.0)
    app.setFont(font)


def apply_palette(app, colors: dict) -> None:
    """Match the Qt palette to the stylesheet so native-drawn parts (check marks, arrows) fit."""
    from PySide6.QtGui import QColor, QPalette

    palette = QPalette()
    role = QPalette.ColorRole
    palette.setColor(role.Window, QColor(colors["bg"]))
    palette.setColor(role.WindowText, QColor(colors["text"]))
    palette.setColor(role.Base, QColor(colors["input_bg"]))
    palette.setColor(role.AlternateBase, QColor(colors["card"]))
    palette.setColor(role.Text, QColor(colors["text"]))
    palette.setColor(role.Button, QColor(colors["btn_bg"]))
    palette.setColor(role.ButtonText, QColor(colors["text"]))
    palette.setColor(role.Highlight, QColor(colors["accent"]))
    palette.setColor(role.HighlightedText, QColor("#ffffff"))
    palette.setColor(role.ToolTipBase, QColor(colors["surface"]))
    palette.setColor(role.ToolTipText, QColor(colors["text"]))
    palette.setColor(role.PlaceholderText, QColor(colors["dim"]))
    palette.setColor(role.Mid, QColor(colors["border"]))
    palette.setColor(role.Dark, QColor(colors["border"]))
    palette.setColor(role.Light, QColor(colors["card"]))
    app.setPalette(palette)


def pick_dark(app, setting: str = "system") -> bool:
    if setting == "dark":
        return True
    if setting == "light":
        return False
    try:
        from PySide6.QtCore import Qt

        if app.styleHints().colorScheme() == Qt.ColorScheme.Dark:
            return True
    except Exception:  # noqa: BLE001 - older Qt without colorScheme()
        pass
    return False
