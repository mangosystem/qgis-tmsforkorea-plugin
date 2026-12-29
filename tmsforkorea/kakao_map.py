# -*- coding: utf-8 -*-
"""
Kakao Maps in the preview window (official JavaScript SDK only).

Kakao allows its map only through its own JavaScript SDK
(https://devtalk.kakao.com/t/api-daumcdn-net/152465): tiles must not be
requested directly and the map must not be turned into a QGIS layer.  So this
module never touches a tile URL.  It

  * serves one small static HTML page from 127.0.0.1 (the SDK checks the page
    origin against the web domains registered for the user's JavaScript key,
    so the page has to come from a stable http://localhost:<port>),
  * shows that page in a web view (QtWebEngine on Qt6, QtWebEngine or QtWebKit
    on Qt5 - whichever exists), where the SDK draws its map with the Kakao
    logo and copyright untouched,
  * moves the SDK map to the centre/scale of the main QGIS canvas.

The JavaScript key is handed to the page by a script call after it loaded; it
is never written into the served HTML, a URL of ours, or a log.
"""
import contextlib
import http.server
import json
import math
import os
import socketserver
import threading

from qgis.PyQt.QtCore import QObject, QSettings, QUrl, pyqtSignal
from qgis.PyQt.QtWidgets import QVBoxLayout, QWidget
from qgis.core import (Qgis, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsDistanceArea, QgsMessageLog,
                       QgsPointXY, QgsProject)

from . import api_keys, key_check

LOG_TAG = "TMS for Korea"
DEFAULT_PORT = 18765
PORT_SETTING = "Plugin-OpenLayers/kakao_port"

# Kakao level 1 is the finest: 0.25 m/px, every level doubles it (14 levels).
BASE_RESOLUTION = 0.25
MIN_LEVEL, MAX_LEVEL = 1, 14


# --------------------------------------------------------------- map types
class KakaoMapType:
    """One entry of the preview combo box (not a QGIS layer type)."""
    isKakao = True

    def __init__(self, kind, displayName):
        self.kind = kind
        self.displayName = displayName
        self.layerTypeName = "Kakao " + kind
        self.layerTypeId = "kakao:" + kind

    def hasXYZUrl(self):
        return False


# kind -> what the SDK offers (MapTypeId.ROADMAP/SKYVIEW/HYBRID, overlays
# TERRAIN and USE_DISTRICT); the five types of the 3.0.5 menu.
KAKAO_KINDS = (
    ("roadmap", "카카오 일반지도"),
    ("skyview", "카카오 스카이뷰(위성)"),
    ("hybrid", "카카오 하이브리드"),
    ("terrain", "카카오 지형도"),
    ("district", "카카오 지적편집도"),
)


def kakaoTypes():
    return [KakaoMapType(k, n) for k, n in KAKAO_KINDS]


# ----------------------------------------------------- user notices (Korean)
# Kakao Maps is a domestic service and may only be shown in the preview window.
PREVIEW_ONLY_TIP = "약관상 QGIS 레이어로는 추가할 수 없고 미리보기 창에서만 볼 수 있습니다"
PREVIEW_ONLY_NOTICE = "카카오 지도: 미리보기 전용(레이어 추가 불가)"
OUT_OF_RANGE_NOTICE = "카카오 지도는 국내 지역만 제공됩니다"
DISTRICT_NOTICE = "지적편집도는 국내 용도지역만 표시됩니다"

# "Domestic" test for the notice: one plain WGS84 bounding box, no polygons.
# Extreme points of the national territory (all must be inside, with margin):
#   west  : 격렬비열도 (124.6 E) / 백령도 (124.6 E)        -> west  124.0
#   east  : 독도 (131.87 E, 37.24 N)                          -> east  132.0
#   south : 마라도 (33.11 N)                                  -> south  33.0
#   north : 군사분계선 동단 (고성, 38.6 N)                    -> north  38.7
# (이어도 32.1 N is a research station outside the territory and is left out.)
# The box is generous on purpose -- it also covers the sea around Korea and,
# in the corners, a little of Japan (쓰시마) and the north; it is only used to
# decide whether to *show a hint*, so a false "domestic" is harmless while a
# false "not domestic" over a real Korean place would be wrong.
KOREA_BBOX = (124.0, 33.0, 132.0, 38.7)         # west, south, east, north (WGS84)


def inKorea(lat, lng):
    w, s, e, n = KOREA_BBOX
    return s <= lat <= n and w <= lng <= e


# ------------------------------------------------------------ page + JS
PAGE = u"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>TMS for Korea - Kakao</title>
<style>html,body,#map{margin:0;padding:0;width:100%;height:100%;overflow:hidden}</style>
</head><body><div id="map"></div>
<script>
var TMSK = (function () {
  var st = {phase: 'init', err: '', tiles: false};
  var map = null, kind = 'roadmap', ov = [], want = null;
  function applyKind() {
    var T = kakao.maps.MapTypeId, i;
    for (i = 0; i < ov.length; i++) { map.removeOverlayMapTypeId(ov[i]); }
    ov = [];
    var base = T.ROADMAP;
    if (kind === 'skyview') { base = T.SKYVIEW; }
    else if (kind === 'hybrid') { base = T.HYBRID; }
    map.setMapTypeId(base);
    if (kind === 'terrain') { map.addOverlayMapTypeId(T.TERRAIN); ov.push(T.TERRAIN); }
    if (kind === 'district') { map.addOverlayMapTypeId(T.USE_DISTRICT); ov.push(T.USE_DISTRICT); }
  }
  function create() {
    try {
      var c = want || {lat: 37.5665, lng: 126.978, level: 4};
      map = new kakao.maps.Map(document.getElementById('map'),
        {center: new kakao.maps.LatLng(c.lat, c.lng), level: c.level});
      applyKind();
      kakao.maps.event.addListener(map, 'tilesloaded', function () { st.tiles = true; });
      st.phase = 'ready';
    } catch (e) { st.phase = 'error'; st.err = String(e); }
  }
  window.onresize = function () { if (map) { map.relayout(); } };
  return {
    start: function (key, lat, lng, level, k) {
      want = {lat: lat, lng: lng, level: level};
      if (k) { kind = k; }
      if (st.phase !== 'init') { return; }
      st.phase = 'sdk-loading';
      var s = document.createElement('script');
      s.src = 'https://dapi.kakao.com/v2/maps/sdk.js?appkey=' + encodeURIComponent(key) + '&autoload=false';
      s.onload = function () {
        try { kakao.maps.load(create); } catch (e) { st.phase = 'error'; st.err = String(e); }
      };
      s.onerror = function () { st.phase = 'sdk-error'; };
      document.head.appendChild(s);
    },
    setKind: function (k) { kind = k; if (map) { applyKind(); } },
    setView: function (lat, lng, level) {
      want = {lat: lat, lng: lng, level: level};
      if (!map) { return; }
      map.setLevel(level, {animate: false});
      map.setCenter(new kakao.maps.LatLng(lat, lng));
    },
    state: function () {
      var o = {phase: st.phase, err: st.err, tiles: st.tiles};
      if (map) {
        var c = map.getCenter(), b = map.getBounds(), sw = b.getSouthWest(), ne = b.getNorthEast();
        o.lat = c.getLat(); o.lng = c.getLng(); o.level = map.getLevel();
        o.sw = [sw.getLat(), sw.getLng()]; o.ne = [ne.getLat(), ne.getLng()];
      }
      return JSON.stringify(o);
    }
  };
})();
</script></body></html>
"""


class _Handler(http.server.BaseHTTPRequestHandler):
    server_version = "TMSLocal"
    protocol_version = "HTTP/1.0"

    def _hostOk(self):
        host = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        return host in ("localhost:%d" % port, "127.0.0.1:%d" % port)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        # only our own page, only for our own host name (no DNS rebinding)
        if not self._hostOk() or path not in ("/", "/index.html"):
            code, body, ctype = (404 if self._hostOk() else 403), b"", "text/plain"
        else:
            code, body, ctype = 200, PAGE.encode("utf-8"), "text/html; charset=utf-8"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, *args):
        pass


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second process bind the same port, which
    # would hide "port in use"; use exclusive binding there.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            import socket
            self.socket.setsockopt(socket.SOL_SOCKET,
                                   getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "localhost", self.server_address[1]


class LocalPageServer:
    """127.0.0.1-only HTTP server for the one page above."""

    def __init__(self):
        self._srv = None
        self._thread = None
        self.port = None

    @property
    def running(self):
        return self._srv is not None

    def start(self, port):
        """Raises OSError when the port cannot be bound."""
        if self._srv is not None and self.port == port:
            return
        self.stop()
        srv = _Server(("127.0.0.1", port), _Handler)
        th = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1},
                              name="tmsforkorea-local-page", daemon=True)
        th.start()
        self._srv, self._thread, self.port = srv, th, port

    def stop(self):
        srv, th = self._srv, self._thread
        self._srv = self._thread = self.port = None
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        if th is not None:
            th.join(2)


# ------------------------------------------------------------ web engine
_ENGINE = None          # cached (name, module dict) or (None, reason)


def detectEngine():
    """(name, classes) with name 'webengine' / 'webkit', or (None, reason)."""
    global _ENGINE
    if _ENGINE is not None:
        return _ENGINE
    reasons = []
    try:
        from qgis.PyQt.QtWebEngineWidgets import QWebEngineView
        try:                           # QWebEnginePage: Qt6 = QtWebEngineCore, Qt5 = Widgets
            from qgis.PyQt.QtWebEngineCore import QWebEnginePage
        except ImportError:
            from qgis.PyQt.QtWebEngineWidgets import QWebEnginePage
        _ENGINE = ("webengine", {"view": QWebEngineView, "page": QWebEnginePage})
        return _ENGINE
    except Exception as exc:                     # ImportError or Qt's own refusal
        reasons.append("QtWebEngine: %s" % str(exc)[:120])
    try:
        from qgis.PyQt.QtWebKitWidgets import QWebPage, QWebView
        _ENGINE = ("webkit", {"view": QWebView, "page": QWebPage})
        return _ENGINE
    except Exception as exc:
        reasons.append("QtWebKit: %s" % str(exc)[:120])
    _ENGINE = (None, "; ".join(reasons))
    return _ENGINE


def _consolePageClass(base, webengine):
    """*base* with the page's JavaScript console routed to the QGIS log (the
    JavaScript key is masked), so a failing SDK can be diagnosed."""
    def note(owner, text, line, source):
        text = owner._mask(str(text))
        owner.console.append("%s [%s:%s]" % (text, os.path.basename(str(source)), line))
        del owner.console[:-30]
        QgsMessageLog.logMessage("kakao page: %s" % text[:300], LOG_TAG,
                                 Qgis.MessageLevel.Info)

    if webengine:
        class Page(base):
            def javaScriptConsoleMessage(self, level, message, line, source):
                note(self, message, line, source)
    else:
        class Page(base):
            def javaScriptConsoleMessage(self, message, line, source):
                note(self, message, line, source)

    def mask(self, text):
        key = api_keys.getKey(api_keys.KAKAO)
        return text.replace(key, "****") if key else text
    Page._mask = mask
    Page.console = None
    return Page


class KakaoWebView(QWidget):
    """The web view of either engine behind one small interface."""
    loaded = pyqtSignal(bool)

    def __init__(self, parent=None):
        QWidget.__init__(self, parent)
        name, info = detectEngine()
        if name is None:
            raise RuntimeError(info)
        self.engine = name
        self._view = info["view"](self)
        self.console = []                  # last JavaScript console messages (key masked)
        try:
            page = _consolePageClass(info["page"], name == "webengine")(self._view)
            page.console = self.console
            self._view.setPage(page)
        except Exception as exc:           # diagnostics only, never fatal
            QgsMessageLog.logMessage("console hook: %s" % exc, LOG_TAG, Qgis.MessageLevel.Info)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._view)
        self._view.loadFinished.connect(self.loaded)
        if name == "webkit":
            try:                       # QGIS proxy / SSL settings for the page too
                from qgis.core import QgsNetworkAccessManager
                self._view.page().setNetworkAccessManager(QgsNetworkAccessManager.instance())
            except Exception as exc:
                QgsMessageLog.logMessage("webkit NAM: %s" % exc, LOG_TAG, Qgis.MessageLevel.Info)

    def load(self, url):
        self._view.load(QUrl(url))

    def runJs(self, code, callback=None):
        """Run *code*; callback(result) gets the value (async on WebEngine)."""
        if self.engine == "webengine":
            if callback is None:
                self._view.page().runJavaScript(code)
            else:
                self._view.page().runJavaScript(code, callback)
        else:
            res = self._view.page().mainFrame().evaluateJavaScript(code)
            if callback is not None:
                callback(res)

    def grabImage(self):
        return self._view.grab().toImage() if hasattr(self._view.grab(), "toImage") \
            else self._view.grab()

    def shutdown(self):
        try:
            self._view.loadFinished.disconnect(self.loaded)
        except (TypeError, RuntimeError):
            pass
        with contextlib.suppress(Exception):
            self._view.stop()
            self._view.load(QUrl("about:blank"))
        self.hide()
        self._view.deleteLater()
        self.deleteLater()


# --------------------------------------------------------- level / coords
def levelForResolution(res):
    if res <= 0:
        return MAX_LEVEL
    lv = int(round(math.log(res / BASE_RESOLUTION, 2))) + 1
    return max(MIN_LEVEL, min(MAX_LEVEL, lv))


def viewFromCanvas(canvas):
    """(lat, lng, level, groundResolution m/px) of the main canvas centre."""
    ms = canvas.mapSettings()
    crs = ms.destinationCrs()
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    ctx = QgsProject.instance().transformContext()
    tr = QgsCoordinateTransform(crs, wgs, ctx)
    ext = canvas.extent()
    c = ext.center()
    half = ext.width() / 2.0
    p0 = tr.transform(QgsPointXY(c.x() - half, c.y()))
    p1 = tr.transform(QgsPointXY(c.x() + half, c.y()))
    pc = tr.transform(c)
    da = QgsDistanceArea()
    da.setSourceCrs(wgs, ctx)
    da.setEllipsoid("WGS84")
    dist = abs(da.measureLine(p0, p1))
    res = dist / max(1, ms.outputSize().width())
    return pc.y(), pc.x(), levelForResolution(res), res


def toCanvasPoint(canvas, lat, lng):
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    tr = QgsCoordinateTransform(wgs, canvas.mapSettings().destinationCrs(),
                                QgsProject.instance().transformContext())
    return tr.transform(QgsPointXY(lng, lat))


# ----------------------------------------------------------------- service
class KakaoService(QObject):
    """Everything Kakao related that outlives the preview widget: the port,
    the local page server, the web engine choice and the key verdict."""

    # reason code, Korean message -> the plugin shows the message bar once
    authFailed = pyqtSignal(str, str)

    def __init__(self, parent=None):
        QObject.__init__(self, parent)
        self._server = LocalPageServer()
        self._verifiedFor = None        # (key, port) verified OK this session
        self._jobs = []
        self._closed = False

    # ---- settings
    @staticmethod
    def port():
        p = QSettings().value(PORT_SETTING, DEFAULT_PORT, type=int)
        return p if 1024 <= p <= 65535 else DEFAULT_PORT

    @staticmethod
    def setPort(port):
        QSettings().setValue(PORT_SETTING, int(port))

    def origin(self):
        return "http://localhost:%d" % self.port()

    def pageUrl(self):
        return self.origin() + "/"

    def key(self):
        return api_keys.getKey(api_keys.KAKAO)

    # ---- environment
    def prepare(self):
        """Make the preview possible: web engine present, page server up.
        Returns (ok, Korean message)."""
        name, info = detectEngine()
        if name is None:
            QgsMessageLog.logMessage("no web engine: %s" % info, LOG_TAG,
                                     Qgis.MessageLevel.Warning)
            return False, "이 환경에서는 카카오 지도를 쓸 수 없습니다(웹 엔진 QtWebEngine·QtWebKit 이 없습니다)."
        port = self.port()
        try:
            self._server.start(port)
        except OSError as exc:
            QgsMessageLog.logMessage("local page server on %d: %s" % (port, exc),
                                     LOG_TAG, Qgis.MessageLevel.Warning)
            return False, ("카카오 지도용 임시 서버를 열 수 없습니다: 포트 %d 가 이미 사용 중입니다. "
                           "「카카오 JavaScript 키 설정…」에서 다른 포트를 고른 뒤 그 도메인을 "
                           "카카오 콘솔에 등록해 주세요." % port)
        return True, ""

    def serverRunning(self):
        return self._server.running

    def stopServer(self):
        self._server.stop()

    # ---- key verdict
    def forgetVerification(self):
        self._verifiedFor = None

    def testKey(self, key=None, origin=None):
        """Blocking (UI stays alive) connection test; records the verdict."""
        key = key if key is not None else self.key()
        origin = origin or self.origin()
        res = key_check.runBlockingUi(lambda: key_check.checkKakao(key, origin))
        self._record(key, origin, res, notify=False)   # the caller shows the result itself
        return res

    def verify(self, callback, force=False):
        """Check the stored key once per session (and port); callback(result).
        Network trouble leaves the stored state alone."""
        key, origin = self.key(), self.origin()
        if not key:
            res = key_check.Result(key_check.AUTH, "unset")
            callback(res)
            return
        if not force and self._verifiedFor == (key, self.port()):
            callback(key_check.Result(key_check.OK, http=200))
            return

        def done(res):
            self._jobs = [j for j in self._jobs if not j.finished]
            if self._closed:
                return
            self._record(key, origin, res)
            callback(res)
        self._jobs.append(key_check.runAsync(
            lambda: key_check.checkKakao(key, origin), done))

    def _record(self, key, origin, res, notify=True):
        if key != self.key():
            return                       # key changed while the test was running
        if res.kind == key_check.OK:
            api_keys.setStatus(api_keys.KAKAO, api_keys.OK)    # may emit -> forgetVerification()
            self._verifiedFor = (key, self.port())
        elif res.kind == key_check.AUTH:
            self._verifiedFor = None
            api_keys.setStatus(api_keys.KAKAO, api_keys.CHECK, res.reason)
            if notify:
                self.authFailed.emit(res.reason, res.message)

    def shutdown(self):
        self._closed = True
        self.stopServer()
        self._jobs = []
