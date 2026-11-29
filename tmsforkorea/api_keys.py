# -*- coding: utf-8 -*-
"""
API key storage and status shared by the providers that need a user key
(Azure Maps subscription key, Kakao JavaScript key).

Per provider three things are kept in QgsSettings:
    <key setting>                  the key itself (Azure keeps its original
                                   name so keys saved by earlier versions stay)
    Plugin-OpenLayers/<id>_key_status      "ok" | "check"   (absent = ok)
    Plugin-OpenLayers/<id>_key_checked_at  ISO time of the last verdict
    Plugin-OpenLayers/<id>_key_reason      machine readable reason of "check"

The state shown to the user is derived:
    no key stored            -> UNSET   (menu entries greyed out)
    key + status "check"     -> CHECK   ("키 확인 필요": entries stay usable)
    otherwise                -> OK

The key is never validated at QGIS start; a verdict is recorded the first
time the key is used or when it is saved.
"""
import time

from qgis.PyQt.QtCore import QObject, QSettings, pyqtSignal

UNSET = "unset"
OK = "ok"
CHECK = "check"

AZURE = "azure"
KAKAO = "kakao"

_KEY_SETTING = {
    AZURE: "Plugin-OpenLayers/azure_maps_key",       # unchanged since 4.1.x
    KAKAO: "Plugin-OpenLayers/kakao_js_key",
}
LABEL = {AZURE: "Azure 구독 키", KAKAO: "카카오 JavaScript 키"}
# name of the map service as used in the "clear key" confirmation
SERVICE_NAME = {AZURE: "Azure 지도", KAKAO: "카카오 지도"}


class _Notifier(QObject):
    statusChanged = pyqtSignal(str)       # provider id


_notifier = None


def notifier():
    """Process wide signal hub (created lazily, after QApplication exists)."""
    global _notifier
    if _notifier is None:
        _notifier = _Notifier()
    return _notifier


def _base(provider):
    return "Plugin-OpenLayers/%s_key_" % provider


def getKey(provider):
    return QSettings().value(_KEY_SETTING[provider], "", type=str)


def _emit(provider):
    notifier().statusChanged.emit(provider)


def setKey(provider, key):
    """Store *key*; an empty key removes it (state becomes UNSET).

    A newly stored key starts as OK-but-unverified: the caller runs the
    connection test and records the verdict with setStatus().
    """
    key = (key or "").strip()
    s = QSettings()
    if key:
        s.setValue(_KEY_SETTING[provider], key)
    else:
        s.remove(_KEY_SETTING[provider])         # nothing stored at all
    for suffix in ("status", "checked_at", "reason"):
        s.remove(_base(provider) + suffix)
    _emit(provider)


def clearKey(provider):
    """Remove the key and its status/checked_at/reason (state becomes UNSET)."""
    setKey(provider, "")


def hasKey(provider):
    return bool(getKey(provider))


def getStatus(provider):
    """Return (state, checkedAt, reason); state is UNSET / OK / CHECK."""
    if not getKey(provider):
        return UNSET, "", ""
    s = QSettings()
    st = s.value(_base(provider) + "status", OK, type=str)
    checked = s.value(_base(provider) + "checked_at", "", type=str)
    reason = s.value(_base(provider) + "reason", "", type=str)
    return (CHECK if st == CHECK else OK), checked, reason


def state(provider):
    return getStatus(provider)[0]


def setStatus(provider, status, reason=""):
    """Record a verdict for the stored key.  Returns True if the visible
    state changed.  Ignored when no key is stored."""
    if not getKey(provider):
        return False
    before = getStatus(provider)
    s = QSettings()
    status = CHECK if status == CHECK else OK
    s.setValue(_base(provider) + "status", status)
    s.setValue(_base(provider) + "checked_at",
               time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    s.setValue(_base(provider) + "reason", reason if status == CHECK else "")
    after = getStatus(provider)
    changed = (before[0], before[2]) != (after[0], after[2])
    if changed:
        _emit(provider)
    return changed


def suffixFor(provider):
    """' (키 확인 필요)' when the key needs attention, else ''."""
    return " (키 확인 필요)" if state(provider) == CHECK else ""
