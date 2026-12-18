"""
theme_detect - Detect whether the OS and user preferences are set to
light mode or dark mode.

Supported platforms
-------------------
* Windows 10/11
    Reads the per-user "Choose your mode" settings from the registry. Windows
    keeps two separate choices: one for apps and one for Windows itself
    (taskbar, Start). The result follows the apps setting; both are reported,
    along with whether a High Contrast / Contrast theme is active.
* macOS 10.14+
    Reads the global AppleInterfaceStyle preference. It is "Dark" only while
    dark mode is actually showing, including when Appearance is set to Auto,
    so the result is the current state. Whether Auto is on is also reported.
* Linux / BSD
    Asks the XDG Desktop Portal first (the cross-desktop standard used by
    GNOME 42+, KDE Plasma and other portal-aware desktops), then falls back
    to desktop-specific settings: GNOME color-scheme and GTK theme, KDE
    kdeglobals colors, XFCE xsettings, Cinnamon, MATE, GTK settings.ini and
    the GTK_THEME environment variable.

Standard library only; Python 3.8+.

Command line
------------
    python -m theme_detect         # prints "dark" or "light" plus details

Exit status is 0 when the mode was determined and 1 when it is unknown.

As a module
-----------
    from theme_detect import detect_theme, is_dark_mode

    if is_dark_mode():
        ...

    info = detect_theme()
    print(info.mode)      # "dark", "light" or "unknown"
    print(info.source)    # which setting the answer came from
    print(info.details)   # extra per-platform information
"""

from __future__ import annotations

import configparser
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

__all__ = ["main", "DARK", "LIGHT", "UNKNOWN", "ThemeInfo", "detect_theme", "is_dark_mode"]

DARK = "dark"
LIGHT = "light"
UNKNOWN = "unknown"

# Internal marker: a setting exists but doesn't ask for either mode
# (e.g. GNOME color-scheme 'default', portal value 0). Light is the default
# on every desktop, so if nothing else asks for dark the answer is light.
_NO_PREF = "no-preference"


@dataclass
class ThemeInfo:
    """Result of a light/dark check."""

    mode: str  # DARK, LIGHT or UNKNOWN
    source: str  # human-readable description of where the answer came from
    details: Dict[str, Any] = field(default_factory=dict)

    @property
    def is_dark(self) -> Optional[bool]:
        """True for dark, False for light, None if it couldn't be determined."""
        if self.mode == UNKNOWN:
            return None
        return self.mode == DARK


# --------------------------------------------------------------------------
# Shared helpers
# --------------------------------------------------------------------------

def _run(cmd: List[str], timeout: float = 3.0) -> Optional[subprocess.CompletedProcess]:
    """Run a command quietly.

    Returns the CompletedProcess (check .returncode yourself), or None if the
    program isn't installed, couldn't start, or timed out.
    """
    if shutil.which(cmd[0]) is None:
        return None
    try:
        return subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _mode_from_theme_name(name: str) -> str:
    """Guess from a theme name.

    Names containing "dark" ('Adwaita-dark', 'Breeze Dark', 'Yaru-dark',
    'Adwaita:dark') count as dark. Anything else is treated as "no dark
    preference", because some dark themes don't say so in their name.
    """
    return DARK if "dark" in name.lower() else _NO_PREF


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def _read_ini(path: Path) -> Optional[configparser.ConfigParser]:
    """Leniently parse an INI-style file. Returns None if it can't be read."""
    if not path.is_file():
        return None
    parser = configparser.ConfigParser(
        interpolation=None, strict=False, allow_no_value=True
    )
    try:
        parser.read(path, encoding="utf-8")
    except configparser.Error:
        pass  # keep whatever was parsed before the bad line
    except (OSError, UnicodeDecodeError):
        return None
    return parser


# --------------------------------------------------------------------------
# Windows
# --------------------------------------------------------------------------

_WIN_PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def _windows_high_contrast() -> Optional[bool]:
    """True if a High Contrast / Contrast theme is on (it overrides light/dark)."""
    try:
        import ctypes
        from ctypes import wintypes

        class HIGHCONTRASTW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("dwFlags", wintypes.DWORD),
                ("lpszDefaultScheme", wintypes.LPWSTR),
            ]

        SPI_GETHIGHCONTRAST = 0x0042
        HCF_HIGHCONTRASTON = 0x00000001

        hc = HIGHCONTRASTW()
        hc.cbSize = ctypes.sizeof(HIGHCONTRASTW)
        ok = ctypes.windll.user32.SystemParametersInfoW(  # type: ignore[attr-defined]
            SPI_GETHIGHCONTRAST, hc.cbSize, ctypes.byref(hc), 0
        )
        if not ok:
            return None
        return bool(hc.dwFlags & HCF_HIGHCONTRASTON)
    except Exception:
        return None


def _detect_windows() -> ThemeInfo:
    import winreg  # Windows-only module

    def read_flag(key: Any, name: str) -> Optional[int]:
        try:
            value, _value_type = winreg.QueryValueEx(key, name)
            return int(value)
        except (OSError, TypeError, ValueError):
            return None

    apps_flag: Optional[int] = None
    system_flag: Optional[int] = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WIN_PERSONALIZE_KEY) as key:
            # 1 = light, 0 = dark.
            apps_flag = read_flag(key, "AppsUseLightTheme")  # Windows 10 1607+
            system_flag = read_flag(key, "SystemUsesLightTheme")  # Windows 10 1903+
    except OSError:
        pass

    def label(flag: Optional[int]) -> str:
        if flag is None:
            return "not set"
        return LIGHT if flag else DARK

    details: Dict[str, Any] = {
        # Settings > Personalization > Colors > "Choose your default app mode"
        "apps_mode": label(apps_flag),
        # Settings > Personalization > Colors > "Choose your default Windows mode"
        "windows_mode": label(system_flag),
        "high_contrast": _windows_high_contrast(),
    }

    if apps_flag is None:
        # Windows versions without a dark-mode setting are light.
        return ThemeInfo(
            LIGHT, "default (no AppsUseLightTheme value in the registry)", details
        )
    return ThemeInfo(
        LIGHT if apps_flag else DARK,
        rf"registry HKCU\{_WIN_PERSONALIZE_KEY}\AppsUseLightTheme = {apps_flag}",
        details,
    )


# --------------------------------------------------------------------------
# macOS
# --------------------------------------------------------------------------

def _detect_macos() -> ThemeInfo:
    style = _run(["defaults", "read", "-g", "AppleInterfaceStyle"])
    if style is None:
        return ThemeInfo(UNKNOWN, "the macOS 'defaults' command could not be run")

    # The key holds "Dark" while dark mode is showing and doesn't exist
    # (non-zero exit) in light mode. In Auto mode it follows the current state.
    dark = style.returncode == 0 and style.stdout.strip().lower() == "dark"
    mode = DARK if dark else LIGHT

    auto = _run(["defaults", "read", "-g", "AppleInterfaceStyleSwitchesAutomatically"])
    auto_on = auto is not None and auto.returncode == 0 and auto.stdout.strip() == "1"

    details: Dict[str, Any] = {
        # What the user picked in System Settings > Appearance.
        "appearance_setting": "Auto" if auto_on else mode.capitalize(),
    }
    return ThemeInfo(
        mode,
        "macOS global preference AppleInterfaceStyle"
        + (" = Dark" if dark else " (not set, meaning Light)"),
        details,
    )


# --------------------------------------------------------------------------
# Linux / BSD
# --------------------------------------------------------------------------

def _linux_portal() -> Optional[ThemeInfo]:
    """XDG Desktop Portal setting org.freedesktop.appearance color-scheme.

    0 = no preference, 1 = prefer dark, 2 = prefer light.
    """
    gdbus_cmd = [
        "gdbus", "call", "--session", "--timeout", "2",
        "--dest", "org.freedesktop.portal.Desktop",
        "--object-path", "/org/freedesktop/portal/desktop",
        "--method", "org.freedesktop.portal.Settings.Read",
        "org.freedesktop.appearance", "color-scheme",
    ]
    dbus_send_cmd = [
        "dbus-send", "--session", "--print-reply=literal", "--reply-timeout=2000",
        "--dest=org.freedesktop.portal.Desktop",
        "/org/freedesktop/portal/desktop",
        "org.freedesktop.portal.Settings.Read",
        "string:org.freedesktop.appearance", "string:color-scheme",
    ]

    res = _run(gdbus_cmd)
    if res is None:  # gdbus not installed; try dbus-send instead
        res = _run(dbus_send_cmd)
    if res is None or res.returncode != 0:
        return None

    # gdbus prints "(<<uint32 1>>,)"; dbus-send prints "variant variant uint32 1".
    match = re.search(r"uint32\s+(\d+)", res.stdout)
    if not match:
        return None
    value = int(match.group(1))
    mode = {1: DARK, 2: LIGHT}.get(value, _NO_PREF)
    return ThemeInfo(
        mode, f"XDG Desktop Portal org.freedesktop.appearance color-scheme = {value}"
    )


def _gsettings_get(schema: str, key: str) -> Optional[str]:
    res = _run(["gsettings", "get", schema, key])
    if res is None or res.returncode != 0:
        return None  # gsettings missing, or schema/key doesn't exist
    return res.stdout.strip().strip("'\"")


def _linux_gnome_color_scheme() -> Optional[ThemeInfo]:
    """GNOME 42+ 'Style' setting: 'default', 'prefer-dark' or 'prefer-light'."""
    value = _gsettings_get("org.gnome.desktop.interface", "color-scheme")
    if value is None:
        return None
    mode = {"prefer-dark": DARK, "prefer-light": LIGHT}.get(value, _NO_PREF)
    return ThemeInfo(mode, f"GNOME org.gnome.desktop.interface color-scheme = '{value}'")


def _linux_gsettings_gtk_theme(schema: str, desktop_name: str) -> Optional[ThemeInfo]:
    """GTK theme name stored in gsettings (GNOME, Cinnamon, MATE)."""
    value = _gsettings_get(schema, "gtk-theme")
    if not value:
        return None
    return ThemeInfo(
        _mode_from_theme_name(value), f"{desktop_name} {schema} gtk-theme = '{value}'"
    )


def _linux_kde() -> Optional[ThemeInfo]:
    """KDE Plasma: judge the window background color in kdeglobals."""
    path = _config_home() / "kdeglobals"
    parser = _read_ini(path)
    if parser is None:
        return None

    # Most reliable: how bright the window background actually is.
    rgb_text = None
    if parser.has_option("Colors:Window", "BackgroundNormal"):
        rgb_text = parser.get("Colors:Window", "BackgroundNormal")
    if rgb_text:
        try:
            r, g, b = (int(part) for part in rgb_text.split(",")[:3])
            luminance = 0.299 * r + 0.587 * g + 0.114 * b  # 0 (black) .. 255 (white)
            return ThemeInfo(
                DARK if luminance < 128 else LIGHT,
                f"KDE {path} [Colors:Window] BackgroundNormal = {rgb_text} "
                f"(brightness {luminance:.0f}/255)",
            )
        except ValueError:
            pass

    # Otherwise go by the color scheme or global theme name.
    for section, key in (("General", "ColorScheme"), ("KDE", "LookAndFeelPackage")):
        if parser.has_option(section, key):
            name = parser.get(section, key) or ""
            if name:
                return ThemeInfo(
                    _mode_from_theme_name(name), f"KDE {path} [{section}] {key} = '{name}'"
                )

    return ThemeInfo(_NO_PREF, f"KDE {path} (no color scheme set; Breeze Light is the default)")


def _linux_xfce() -> Optional[ThemeInfo]:
    res = _run(["xfconf-query", "-c", "xsettings", "-p", "/Net/ThemeName"])
    if res is None or res.returncode != 0:
        return None
    name = res.stdout.strip()
    if not name:
        return None
    return ThemeInfo(_mode_from_theme_name(name), f"XFCE xsettings /Net/ThemeName = '{name}'")


def _linux_gtk_settings_ini() -> Optional[ThemeInfo]:
    """~/.config/gtk-4.0/settings.ini and gtk-3.0/settings.ini."""
    inconclusive: Optional[ThemeInfo] = None
    for folder in ("gtk-4.0", "gtk-3.0"):
        path = _config_home() / folder / "settings.ini"
        parser = _read_ini(path)
        if parser is None or not parser.has_section("Settings"):
            continue

        prefer = (parser.get("Settings", "gtk-application-prefer-dark-theme", fallback="") or "")
        prefer = prefer.strip().lower()
        if prefer in ("1", "true", "yes"):
            return ThemeInfo(DARK, f"{path} gtk-application-prefer-dark-theme = {prefer}")

        theme = (parser.get("Settings", "gtk-theme-name", fallback="") or "").strip()
        if theme:
            result = ThemeInfo(_mode_from_theme_name(theme), f"{path} gtk-theme-name = '{theme}'")
            if result.mode == DARK:
                return result
            inconclusive = inconclusive or result
    return inconclusive


def _linux_gtk_theme_env() -> Optional[ThemeInfo]:
    value = os.environ.get("GTK_THEME", "").strip()
    if not value:
        return None
    return ThemeInfo(_mode_from_theme_name(value), f"GTK_THEME environment variable = '{value}'")


def _current_desktop() -> str:
    """Lower-cased desktop identifiers, e.g. 'ubuntu:gnome' or 'kde'."""
    names = (os.environ.get(var, "") for var in
             ("XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION"))
    return ":".join(name for name in names if name).lower()


def _detect_linux() -> ThemeInfo:
    desktop = _current_desktop()

    # The portal is the cross-desktop standard, so it always goes first.
    checks: List[Callable[[], Optional[ThemeInfo]]] = [_linux_portal]

    if "kde" in desktop or "plasma" in desktop:
        checks.append(_linux_kde)
    elif "xfce" in desktop:
        checks.append(_linux_xfce)
    elif "cinnamon" in desktop:
        checks.append(lambda: _linux_gsettings_gtk_theme("org.cinnamon.desktop.interface", "Cinnamon"))
    elif "mate" in desktop:
        checks.append(lambda: _linux_gsettings_gtk_theme("org.mate.interface", "MATE"))
    else:
        # GNOME, Ubuntu, Budgie, Unity, Pantheon, or an unrecognized desktop.
        checks.append(_linux_gnome_color_scheme)
        checks.append(lambda: _linux_gsettings_gtk_theme("org.gnome.desktop.interface", "GNOME"))

    checks += [_linux_gtk_settings_ini, _linux_gtk_theme_env]

    desktop_label = os.environ.get("XDG_CURRENT_DESKTOP") or desktop or "unknown"
    checked: List[str] = []
    for check in checks:
        try:
            result = check()
        except Exception:
            result = None
        if result is None:
            continue
        if result.mode in (DARK, LIGHT):
            result.details["desktop"] = desktop_label
            return result
        checked.append(result.source)  # a setting exists but expresses no preference

    details: Dict[str, Any] = {"desktop": desktop_label}
    if checked:
        details["checked"] = checked
        return ThemeInfo(LIGHT, "no dark preference set (light is the default)", details)
    return ThemeInfo(UNKNOWN, "no supported theme setting found", details)


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------

def detect_theme() -> ThemeInfo:
    """Return the current light/dark preference for this OS and user."""
    try:
        if sys.platform == "win32":
            return _detect_windows()
        if sys.platform == "darwin":
            return _detect_macos()
        if sys.platform.startswith(("linux", "freebsd", "openbsd", "netbsd", "dragonfly")):
            return _detect_linux()
    except Exception as exc:  # never crash the caller over a theme check
        return ThemeInfo(UNKNOWN, f"error while detecting theme: {exc!r}")
    return ThemeInfo(UNKNOWN, f"unsupported platform: {sys.platform}")


def is_dark_mode() -> Optional[bool]:
    """True if dark mode is on, False if light, None if it can't be told."""
    return detect_theme().is_dark


def main() -> int:
    info = detect_theme()
    print(info.mode)
    print(f"  source: {info.source}")
    for key, value in info.details.items():
        if isinstance(value, list):
            print(f"  {key}:")
            for item in value:
                print(f"    - {item}")
        else:
            print(f"  {key}: {value}")
    return 0 if info.mode != UNKNOWN else 1
