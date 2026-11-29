# -*- coding: utf-8 -*-
"""
TMS for Korea - Preview dock (미리보기).

Re-implementation of the QtWebKit based "OpenLayers Overview" of 3.0.5.
Pure Qt/QGIS API (QDockWidget + QgsMapCanvas + XYZ raster layers), so the same
code runs on QGIS 3.40/3.44 (Qt5/PyQt5) and QGIS 4.x (Qt6/PyQt6).

Behaviour kept from 3.0.5:
  * a secondary map showing a basemap type chosen in a combo box
  * "Enable map" check box (nothing is fetched while it is off)
  * the secondary map follows the main canvas centre/resolution
  * a cross (X) is drawn on the MAIN canvas at the preview's centre
    ("Hide cross" check box)
  * buttons: Refresh, Add map (adds the chosen basemap to the project),
    Save image (JPG), Copy extent as KML

Kakao Maps (official JavaScript SDK, shown only in this window): selecting a
"카카오 ..." map swaps the canvas for a web view (see kakao_map.py).  The map
follows the main canvas centre/scale; "add map" is disabled because Kakao does
not allow its map as a QGIS layer; saving the current view as JPG and copying
the extent as KML still work.

Fixes compared with 3.0.5:
  * the menu entry is the dock's own toggleViewAction(), so closing the dock
    with its X button unchecks the menu item (3.0.5 left the check mark on)
  * the preview CRS is taken from the layer type (EPSG:3857 / 5181 / 5179),
    not hard-coded to 3857
  * no OGR / JavaScript / evaluateJavaScript: nothing synchronous with a
    browser engine
"""
import json
import os
from html import escape as html_escape

from qgis.PyQt.QtCore import Qt, QSize, QTimer
from qgis.PyQt.QtGui import QColor, QIcon
from qgis.PyQt.QtWidgets import (QApplication, QCheckBox, QComboBox,
                                 QDockWidget, QFileDialog, QHBoxLayout,
                                 QLabel, QPushButton, QVBoxLayout, QWidget)
from qgis.core import (Qgis, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsMessageLog, QgsProject,
                       QgsRasterLayer, QgsRectangle)
from qgis.gui import QgsMapCanvas, QgsMapToolPan, QgsVertexMarker

from . import api_keys, kakao_map
from .weblayers.azure_maps import OlAzureMapsLayer

LOG_TAG = "TMS for Korea"

try:  # QGIS 3.40 and 4.x both expose the scoped enum
    _ICON_X = QgsVertexMarker.IconType.ICON_X
except AttributeError:  # pragma: no cover - older QGIS
    _ICON_X = QgsVertexMarker.ICON_X


def _buildXYZUri(xyzUrl, tilePixelRatio):
    """Same URI shape as OpenlayersPlugin._buildXYZUri (kept in sync)."""
    uri = "type=xyz&url=" + xyzUrl.replace('&', '%26') + "&zmin=0&zmax=18"
    if tilePixelRatio and tilePixelRatio > 0:
        uri += "&tilePixelRatio=" + str(tilePixelRatio)
    return uri


def createPreviewLayers(layerType):
    """Return the list of raster layers (bottom first) for a registry entry,
    or [] when the type cannot be shown as a plain XYZ layer."""
    if not layerType.hasXYZUrl():
        return []
    urls = layerType.xyzUrlConfig()
    if not isinstance(urls, (list, tuple)):
        urls = [urls]
    layers = []
    for url in urls:
        lyr = QgsRasterLayer(_buildXYZUri(url, layerType.tilePixelRatio),
                             layerType.displayName, "wms")
        if not lyr.isValid():
            QgsMessageLog.logMessage(
                "preview: invalid XYZ layer %s (%s)" % (layerType.displayName, url),
                LOG_TAG, Qgis.MessageLevel.Warning)
            return []
        layers.append(lyr)
    return layers


class PreviewWidget(QWidget):
    def __init__(self, iface, registry, dock, kakao=None, parent=None):
        QWidget.__init__(self, parent)
        self._kakao = kakao                # KakaoService or None
        self._kakaoView = None             # KakaoWebView while a Kakao map is shown
        self._kakaoActive = False          # a Kakao map is the current content
        self._kakaoState = {}              # last state() answer of the page
        self._kakaoToken = 0               # invalidates stale async answers
        self._kakaoStarted = False
        self._kakaoKind = "roadmap"
        self._iface = iface
        self._main = iface.mapCanvas()
        self._registry = registry
        self._dock = dock
        self._types = []          # registry entries in combo order
        self._layers = []         # layers currently in the preview canvas
        self._enabled = False
        self._connected = False
        self._lastSaveDir = ""
        self._pluginDir = os.path.dirname(__file__)

        self._buildUi()
        self._populateTypes()
        self._marker = QgsVertexMarker(self._main)
        self._marker.setIconType(_ICON_X)
        self._marker.setPenWidth(4)
        self._marker.setVisible(False)
        self._syncTimer = QTimer(self)          # coalesce rapid extent changes
        self._syncTimer.setSingleShot(True)
        self._syncTimer.setInterval(30)
        self._syncTimer.timeout.connect(self._syncFromMain)
        self._pollTimer = QTimer(self)          # Kakao page state (marker, errors)
        self._pollTimer.setInterval(700)
        self._pollTimer.timeout.connect(self._pollKakao)
        self._setControlsEnabled(False)
        api_keys.notifier().statusChanged.connect(self._keyStatusChanged)

    # ---------------------------------------------------------------- ui
    def _icon(self, name):
        return QIcon(os.path.join(self._pluginDir, name))

    def _buildUi(self):
        self.cbEnable = QCheckBox("지도 사용")
        self.cbType = QComboBox()
        self.pbAdd = QPushButton()
        self.pbAdd.setIcon(self._icon("mActionAddRasterLayer.png"))
        self.pbAdd.setToolTip("이 지도를 프로젝트에 레이어로 추가")
        top = QHBoxLayout()
        top.addWidget(self.cbEnable)
        top.addWidget(self.cbType, 1)
        top.addWidget(self.pbAdd)

        self.lbStatus = QLabel("")
        self.lbStatus.setWordWrap(True)      # key / network messages are long
        self.lbStatus.setVisible(False)

        # Standing hints for Kakao (preview only / outside the service area).
        # A label of its own above the map, never drawn over it, so it does
        # not disturb the transient messages of lbStatus.
        self.lbNotice = QLabel("")
        self.lbNotice.setWordWrap(True)
        self.lbNotice.setTextFormat(Qt.TextFormat.RichText)
        f = self.lbNotice.font()
        if f.pointSizeF() > 8:
            f.setPointSizeF(f.pointSizeF() - 1)
        self.lbNotice.setFont(f)
        self.lbNotice.setVisible(False)

        self.canvas = QgsMapCanvas(self)
        self.canvas.setCanvasColor(QColor(255, 255, 255))
        self.canvas.setMinimumSize(QSize(200, 200))
        self._pan = QgsMapToolPan(self.canvas)
        self.canvas.setMapTool(self._pan)

        self.cbHideCross = QCheckBox("십자(✕) 숨기기")
        self.pbRefresh = QPushButton()
        self.pbRefresh.setIcon(self._icon("mActionDraw.png"))
        self.pbRefresh.setToolTip("새로 고침")
        self.pbSave = QPushButton()
        self.pbSave.setIcon(self._icon("mActionSaveMapAsImage.png"))
        self.pbSave.setToolTip("이미지(JPG)로 저장")
        self.pbKml = QPushButton()
        self.pbKml.setIcon(self._icon("kml.png"))
        self.pbKml.setToolTip("지도 범위를 KML 로 클립보드에 복사")
        bottom = QHBoxLayout()
        bottom.addWidget(self.cbHideCross)
        bottom.addWidget(self.pbRefresh)
        bottom.addWidget(self.pbSave)
        bottom.addWidget(self.pbKml)
        bottom.addStretch(1)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.lbStatus)
        lay.addWidget(self.lbNotice)
        lay.addWidget(self.canvas, 1)
        self.kakaoHost = QWidget(self)         # holds the web view while Kakao is shown
        self.kakaoHost.setMinimumSize(QSize(200, 200))
        QVBoxLayout(self.kakaoHost).setContentsMargins(0, 0, 0, 0)
        self.kakaoHost.setVisible(False)
        lay.addWidget(self.kakaoHost, 1)
        lay.addLayout(bottom)

        self.cbEnable.toggled.connect(self.setPreviewEnabled)
        self.cbType.currentIndexChanged.connect(self._typeChanged)
        self.cbHideCross.toggled.connect(self._hideCrossToggled)
        self.pbRefresh.clicked.connect(self.refreshMap)
        self.pbAdd.clicked.connect(self.addCurrentMap)
        self.pbSave.clicked.connect(self._saveImageDialog)
        self.pbKml.clicked.connect(self.copyExtentKml)

    def _populateTypes(self):
        """(Re)fill the combo box from the registry (+ the Kakao types).

        Only layer types that can be shown as plain XYZ tiles are listed.
        Entries that need a user key (Azure Maps, Kakao) stay visible: greyed
        out while no key is stored, usable with a "(키 확인 필요)" mark when
        the key failed its last check.  The list is rebuilt each time the
        preview is switched on or a key state changes.
        """
        prev = self.cbType.currentData() if self.cbType.count() else None
        self.cbType.blockSignals(True)
        self.cbType.clear()
        self._types = []
        model = self.cbType.model()
        firstEnabled = -1
        select = -1
        candidates = list(self._registry.types())
        if self._kakao is not None:
            candidates += kakao_map.kakaoTypes()
        for lt in candidates:
            isKakao = getattr(lt, "isKakao", False)
            isAzure = isinstance(lt, OlAzureMapsLayer)
            if not isKakao and not isAzure and not lt.hasXYZUrl():
                continue
            row = len(self._types)
            self._types.append(lt)
            if isKakao or isAzure:
                prov = api_keys.KAKAO if isKakao else api_keys.AZURE
                st = api_keys.state(prov)
                keyWord = "JavaScript 키" if isKakao else "구독 키"
                if st == api_keys.UNSET:
                    text, usable = "%s (%s 필요)" % (lt.displayName, keyWord), False
                    tip = ("먼저 '웹 > TMS for Korea > %s' 에서 %s를 입력해 주세요."
                           % ("카카오 지도 > 카카오 JavaScript 키 설정…" if isKakao
                              else "Azure 지도 > Azure 구독 키 설정…", keyWord))
                elif st == api_keys.CHECK:
                    text, usable = lt.displayName + " (키 확인 필요)", True
                    tip = "저장된 키가 거부되었습니다. 키 설정을 다시 확인해 주세요."
                else:
                    text, usable, tip = lt.displayName, True, ""
                if isKakao:
                    tip = (tip + "\n" if tip else "") + "카카오 지도는 " + kakao_map.PREVIEW_ONLY_TIP + "."
            else:
                text, usable, tip = lt.displayName, True, ""
            self.cbType.addItem(text, lt.layerTypeId)
            item = model.item(row)
            if item is not None:
                item.setEnabled(usable)
                item.setToolTip(tip)
            if usable:
                if firstEnabled < 0:
                    firstEnabled = row
                if prev is not None and lt.layerTypeId == prev:
                    select = row
        if select < 0:
            select = firstEnabled
        if select >= 0:
            self.cbType.setCurrentIndex(select)
        self.cbType.blockSignals(False)

    def refreshTypes(self):
        """Re-read key states into the combo (after a key was set/cleared)."""
        before = getattr(self.currentLayerType(), "layerTypeId", None)
        self._populateTypes()
        after = getattr(self.currentLayerType(), "layerTypeId", None)
        if self._enabled:
            if before != after:
                self._loadType(self.cbType.currentIndex())     # selection moved on
            elif not self._isUsable(self.currentLayerType()):
                self.cbEnable.setChecked(False)                 # key removed under us
        self._updateAddButton()

    def _keyStatusChanged(self, provider):
        if provider == api_keys.KAKAO and self._kakao is not None:
            self._kakao.forgetVerification()
        if self._kakao is not None or provider == api_keys.AZURE:
            self.refreshTypes()

    def _isUsable(self, lt):
        if lt is None:
            return False
        if getattr(lt, "isKakao", False):
            return self._kakao is not None and api_keys.state(api_keys.KAKAO) != api_keys.UNSET
        return lt.hasXYZUrl()

    def _setControlsEnabled(self, on):
        for w in (self.cbType, self.pbRefresh, self.pbSave,
                  self.pbKml, self.cbHideCross):
            w.setEnabled(on)
        self._controlsOn = on
        self._updateAddButton()
        if not on:
            self._showMode("none")

    def _updateAddButton(self):
        on = getattr(self, "_controlsOn", False)
        kakao = getattr(self.currentLayerType(), "isKakao", False)
        self.pbAdd.setEnabled(on and not kakao)
        self.pbAdd.setToolTip("카카오 지도는 " + kakao_map.PREVIEW_ONLY_TIP + "."
                              if kakao else "이 지도를 프로젝트에 레이어로 추가")

    def _showMode(self, mode):
        """mode: 'canvas', 'kakao' or 'none' -- which content widget is visible."""
        self.canvas.setVisible(mode == "canvas")
        self.kakaoHost.setVisible(mode == "kakao")

    def _warn(self, text):
        bar = self._iface.messageBar() if hasattr(self._iface, "messageBar") else None
        if bar is not None:
            bar.pushMessage("TMS for Korea", text, level=Qgis.MessageLevel.Warning,
                            duration=5)
        QgsMessageLog.logMessage(text, LOG_TAG, Qgis.MessageLevel.Warning)

    # ----------------------------------------------------------- enable
    def setPreviewEnabled(self, on):
        if on:
            if self._main.layerCount() == 0:
                self._warn("미리보기를 켜려면 메인 지도에 레이어가 하나 이상 있어야 합니다.")
                self.cbEnable.blockSignals(True)
                self.cbEnable.setChecked(False)
                self.cbEnable.blockSignals(False)
                return
            self._populateTypes()
            cur = self.currentLayerType()
            if not self._isUsable(cur):
                self._warn("미리볼 수 있는 지도가 없습니다.")
                self.cbEnable.blockSignals(True)
                self.cbEnable.setChecked(False)
                self.cbEnable.blockSignals(False)
                return
            self._enabled = True
            self._connect()
            self._setControlsEnabled(True)
            self._loadType(self.cbType.currentIndex())
        else:
            self._enabled = False
            self._disconnect()
            self._marker.setVisible(False)
            self._stopKakao()
            self._setControlsEnabled(False)
            self.canvas.setLayers([])
            self._layers = []
            self._setStatus("")
            self._updateNotice()

    def isPreviewEnabled(self):
        return self._enabled

    def _connect(self):
        if self._connected:
            return
        self._main.extentsChanged.connect(self._scheduleSync)
        self._main.destinationCrsChanged.connect(self._scheduleSync)
        self.canvas.extentsChanged.connect(self._updateMarker)
        self._connected = True

    def _disconnect(self):
        if not self._connected:
            return
        for sig, slot in ((self._main.extentsChanged, self._scheduleSync),
                          (self._main.destinationCrsChanged, self._scheduleSync),
                          (self.canvas.extentsChanged, self._updateMarker)):
            try:
                sig.disconnect(slot)
            except (TypeError, RuntimeError):
                pass
        self._connected = False

    # ------------------------------------------------------- map type
    def _typeChanged(self, index):
        self._updateAddButton()
        if self._enabled:
            self._loadType(index)

    def currentLayerType(self):
        i = self.cbType.currentIndex()
        return self._types[i] if 0 <= i < len(self._types) else None

    def _loadType(self, index):
        lt = self._types[index] if 0 <= index < len(self._types) else None
        self._layers = []
        self.canvas.setLayers([])
        self._updateNotice(lt)
        if getattr(lt, "isKakao", False):
            self._loadKakao(lt)
            return
        self._stopKakao()
        if lt is None:
            return
        layers = createPreviewLayers(lt) if lt.hasXYZUrl() else []
        if not layers:
            self._setStatus("'%s' 지도를 미리볼 수 없습니다. "
                            "('로그 메시지 > TMS for Korea' 참고)" % lt.displayName)
            self._showMode("none")
            self._marker.setVisible(False)
            return
        self._setStatus("")
        self._showMode("canvas")
        crs = lt.coordRefSys(self._main.mapSettings().destinationCrs())
        if crs is None or not crs.isValid():
            crs = QgsCoordinateReferenceSystem("EPSG:3857")
        self.canvas.setDestinationCrs(crs)
        self._layers = layers
        # canvas wants top-most first
        self.canvas.setLayers(list(reversed(layers)))
        self._syncFromMain()

    def refreshMap(self):
        if self._enabled:
            self._stopKakao()          # a Kakao page is rebuilt from scratch
            self._loadType(self.cbType.currentIndex())

    def addCurrentMap(self):
        lt = self.currentLayerType()
        if lt is not None and not getattr(lt, "isKakao", False) and lt.hasXYZUrl():
            lt.addLayer()          # same callback as the menu entry

    # ---------------------------------------------------------- Kakao
    def _setStatus(self, text):
        self.lbStatus.setText(text)
        self.lbStatus.setVisible(bool(text))

    def noticeLines(self):
        """The hints currently shown above the map (list of plain strings)."""
        return list(getattr(self, "_noticeLines", []))

    def _updateNotice(self, lt=None):
        """Kakao hints.  Line 1 (always while a Kakao map is selected): preview
        only.  Line 2 (only while the MAIN map's centre is outside the
        domestic bounding box): Kakao covers Korea only -- plus, for the
        cadastral/zoning overlay, that it draws domestic zoning only."""
        lt = lt if lt is not None else self.currentLayerType()
        lines = []
        if self._enabled and getattr(lt, "isKakao", False):
            lines.append(kakao_map.PREVIEW_ONLY_NOTICE)
            lat, lng, _level = self._canvasView()
            if not kakao_map.inKorea(lat, lng):
                far = kakao_map.OUT_OF_RANGE_NOTICE
                if getattr(lt, "kind", "") == "district":
                    far += " · " + kakao_map.DISTRICT_NOTICE
                lines.append(far)
        self._noticeLines = lines
        if not lines:
            self.lbNotice.clear()
            self.lbNotice.setVisible(False)
            return
        # line 1 keeps the theme's text colour (readable on light and dark);
        # line 2 is an amber that reads on both too
        html = [html_escape(lines[0])]
        if len(lines) > 1:
            html.append('<span style="color:#d4810f">%s</span>' % html_escape(lines[1]))
        self.lbNotice.setText("<br>".join(html))
        self.lbNotice.setVisible(True)

    def _hasContent(self):
        return bool(self._layers) or self._kakaoActive

    def _loadKakao(self, lt):
        """Show the SDK map for *lt* (a KakaoMapType)."""
        self._marker.setVisible(False)
        if self._kakaoView is not None and self._kakaoStarted:
            # same page, other map type: no reload needed
            self._kakaoKind = lt.kind
            self._kakaoView.runJs("TMSK.setKind(%s)" % json.dumps(lt.kind))
            return
        self._stopKakao()
        token = self._kakaoToken
        ok, msg = self._kakao.prepare()
        if not ok:
            self._setStatus(msg)
            self._warn(msg)
            self._showMode("none")
            return
        self._setStatus("카카오 키를 확인하는 중…")
        self._showMode("none")

        def verified(res):
            if token != self._kakaoToken or not self._enabled:
                return
            if res.kind == "ok":
                self._startKakaoPage(lt)
            elif res.kind == "auth":
                # state and the message bar were handled by the service
                self._setStatus(res.message or "카카오 키를 확인해 주세요.")
            elif res.kind == "network":
                self._setStatus(res.message or "카카오 서버에 연결하지 못했습니다.")
            else:
                self._setStatus(res.message or "카카오 서버 응답을 해석하지 못했습니다.")
        self._kakao.verify(verified)

    def _startKakaoPage(self, lt):
        try:
            view = kakao_map.KakaoWebView(self.kakaoHost)
        except Exception as exc:
            QgsMessageLog.logMessage("kakao web view: %s" % exc, LOG_TAG, Qgis.MessageLevel.Warning)
            self._setStatus("이 환경에서는 카카오 지도를 쓸 수 없습니다(웹 보기를 만들지 못했습니다).")
            return
        self.kakaoHost.layout().addWidget(view)
        self._kakaoView = view
        self._kakaoState = {}
        self._kakaoStarted = False
        self._kakaoKind = lt.kind
        self._setStatus("카카오 지도를 불러오는 중…")
        self._showMode("kakao")
        view.loaded.connect(self._kakaoPageLoaded)
        view.load(self._kakao.pageUrl())

    def _kakaoPageLoaded(self, ok):
        if self._kakaoView is None:
            return
        if not ok:
            self._setStatus("카카오 지도 페이지를 열지 못했습니다. 새로 고침으로 다시 시도해 주세요.")
            return
        if self._kakaoStarted:
            return
        self._kakaoStarted = True
        lat, lng, level = self._canvasView()
        self._kakaoView.runJs("TMSK.start(%s,%.8f,%.8f,%d,%s)" % (
            json.dumps(self._kakao.key()), lat, lng, level, json.dumps(self._kakaoKind)))
        self._kakaoActive = True
        self._pollTimer.start()

    def _canvasView(self):
        try:
            lat, lng, level, _res = kakao_map.viewFromCanvas(self._main)
            return lat, lng, level
        except Exception as exc:        # outside the projection domain etc.
            QgsMessageLog.logMessage("kakao view: %s" % exc, LOG_TAG, Qgis.MessageLevel.Info)
            return 37.5665, 126.9780, 4

    def _pollKakao(self):
        if self._kakaoView is None:
            return
        token = self._kakaoToken

        def got(raw):
            if token != self._kakaoToken or self._kakaoView is None:
                return
            try:
                st = json.loads(raw) if raw else {}
            except (TypeError, ValueError):
                return
            self._kakaoState = st
            phase = st.get("phase")
            if phase == "ready":
                self._setStatus("")
            elif phase == "sdk-error":
                self._pollTimer.stop()
                self._kakaoSdkFailed()
            elif phase == "error":
                self._pollTimer.stop()
                self._setStatus("카카오 지도를 만들지 못했습니다: %s" % st.get("err", ""))
            self._updateMarker()
        self._kakaoView.runJs("TMSK.state()", got)

    def _kakaoSdkFailed(self):
        """The SDK script did not load: ask the server why (key, domain,
        service switch, network) so the message names the cause."""
        self._setStatus("카카오 SDK 를 불러오지 못했습니다. 원인을 확인하는 중…")
        token = self._kakaoToken

        def why(res):
            if token != self._kakaoToken or not self._enabled:
                return
            if res.kind == "ok":
                self._setStatus("카카오 SDK 를 불러오지 못했습니다(키·도메인은 정상). "
                                "새로 고침으로 다시 시도해 주세요.")
            elif res.kind == "auth":
                self._setStatus(res.message)
            else:
                self._setStatus("카카오 서버에 연결하지 못했습니다. 새로 고침으로 다시 시도해 주세요.")
        self._kakao.verify(why, force=True)

    def _stopKakao(self):
        self._kakaoToken += 1
        self._pollTimer.stop()
        self._kakaoActive = False
        self._kakaoStarted = False
        self._kakaoState = {}
        view, self._kakaoView = self._kakaoView, None
        if view is not None:
            self.kakaoHost.layout().removeWidget(view)
            view.shutdown()
        if self._kakao is not None:
            self._kakao.stopServer()       # the port is only held while a Kakao map is open

    # ------------------------------------------------------------ sync
    def _scheduleSync(self, *args):
        if self._enabled:
            self._syncTimer.start()

    def _xform(self, src, dst):
        return QgsCoordinateTransform(src, dst, QgsProject.instance())

    def _syncFromMain(self):
        if not self._enabled:
            return
        self._updateNotice()
        if self._kakaoActive:
            if self._kakaoStarted and self._kakaoView is not None:
                lat, lng, level = self._canvasView()
                self._kakaoView.runJs("TMSK.setView(%.8f,%.8f,%d)" % (lat, lng, level))
            return
        if not self._layers:
            return
        srcCrs = self._main.mapSettings().destinationCrs()
        dstCrs = self.canvas.mapSettings().destinationCrs()
        ext = self._main.extent()
        try:
            if srcCrs != dstCrs:
                ext = self._xform(srcCrs, dstCrs).transformBoundingBox(ext)
        except Exception as e:      # QgsCsException, outside projection domain
            QgsMessageLog.logMessage("preview sync skipped: %s" % e, LOG_TAG,
                                     Qgis.MessageLevel.Info)
            return
        mainW = max(1, self._main.mapSettings().outputSize().width())
        res = ext.width() / mainW           # same ground resolution as main
        rect = QgsRectangle.fromCenterAndSize(
            ext.center(), res * max(1, self.canvas.width()),
            res * max(1, self.canvas.height()))
        self.canvas.setExtent(rect)
        self.canvas.refresh()
        self._updateMarker()

    # ---------------------------------------------------------- marker
    def _hideCrossToggled(self, hidden):
        self._updateMarker()

    def _updateMarker(self, *args):
        if self._marker is None:
            return
        if (not self._enabled or not self._hasContent()
                or self.cbHideCross.isChecked()):
            self._marker.setVisible(False)
            return
        if self._kakaoActive:
            st = self._kakaoState
            if "lat" not in st:
                self._marker.setVisible(False)
                return
            try:
                center = kakao_map.toCanvasPoint(self._main, st["lat"], st["lng"])
            except Exception:
                self._marker.setVisible(False)
                return
            self._marker.setCenter(center)
            self._marker.setVisible(True)
            return
        center = self.canvas.extent().center()
        srcCrs = self.canvas.mapSettings().destinationCrs()
        dstCrs = self._main.mapSettings().destinationCrs()
        try:
            if srcCrs != dstCrs:
                center = self._xform(srcCrs, dstCrs).transform(center)
        except Exception:
            self._marker.setVisible(False)
            return
        self._marker.setCenter(center)
        self._marker.setVisible(True)

    # --------------------------------------------------- image / kml
    def saveImage(self, path):
        """Save what the preview shows (JPG/PNG by extension). Returns bool.

        For Kakao this is the one screen the user is looking at, with the
        Kakao logo and copyright exactly as the SDK draws them."""
        if not self._enabled or not self._hasContent():
            return False
        fmt = "JPG" if path.lower().endswith((".jpg", ".jpeg")) else "PNG"
        if self._kakaoActive:
            if self._kakaoView is None:
                return False
            return self._kakaoView.grabImage().save(path, fmt)
        self.canvas.waitWhileRendering()
        return self.canvas.grab().save(path, fmt)

    def _saveImageDialog(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "이미지 저장", self._lastSaveDir, "Image (*.jpg)")
        if path:
            self._lastSaveDir = path
            if not self.saveImage(path):
                self._warn("이미지를 저장하지 못했습니다: " + path)

    def extentKml(self):
        if self._kakaoActive:
            st = self._kakaoState
            if "sw" not in st:
                return ""
            y0, x0 = st["sw"]
            y1, x1 = st["ne"]
        else:
            crs4326 = QgsCoordinateReferenceSystem("EPSG:4326")
            ext = self.canvas.extent()
            ext = self._xform(self.canvas.mapSettings().destinationCrs(),
                              crs4326).transformBoundingBox(ext)
            x0, y0, x1, y1 = ext.xMinimum(), ext.yMinimum(), ext.xMaximum(), ext.yMaximum()
        ring = " ".join("%.8f,%.8f,0" % p for p in
                        ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)))
        return ('<?xml version="1.0" encoding="UTF-8"?>'
                '<kml xmlns="http://www.opengis.net/kml/2.2"><Placemark>'
                '<name>TMS for Korea preview extent</name>'
                '<Polygon><outerBoundaryIs><LinearRing><coordinates>%s'
                '</coordinates></LinearRing></outerBoundaryIs></Polygon>'
                '</Placemark></kml>' % ring)

    def copyExtentKml(self):
        if self._enabled and self._hasContent():
            kml = self.extentKml()
            if kml:
                QApplication.clipboard().setText(kml)

    # ------------------------------------------------------ show Kakao
    def selectKakao(self, kind="roadmap"):
        """Select a Kakao entry in the combo (does not switch the preview on)."""
        self._populateTypes()
        for i, lt in enumerate(self._types):
            if getattr(lt, "isKakao", False) and lt.kind == kind \
                    and self.cbType.model().item(i).isEnabled():
                self.cbType.setCurrentIndex(i)
                return True
        return False

    # --------------------------------------------------------- teardown
    def shutdown(self):
        self._syncTimer.stop()
        self._pollTimer.stop()
        try:
            api_keys.notifier().statusChanged.disconnect(self._keyStatusChanged)
        except (TypeError, RuntimeError):
            pass
        self._disconnect()
        self._enabled = False
        self._stopKakao()
        if self._marker is not None:
            try:
                self._main.scene().removeItem(self._marker)
            except RuntimeError:
                pass
            self._marker = None
        self.canvas.setLayers([])
        self._layers = []


class TmsPreview:
    """Owns the dock widget; one instance per plugin."""

    OBJECT_NAME = "dwTmsForKoreaPreview"

    def __init__(self, iface, registry, kakao=None):
        self._iface = iface
        self._dock = QDockWidget("미리보기", iface.mainWindow())
        self._dock.setObjectName(self.OBJECT_NAME)
        self._widget = PreviewWidget(iface, registry, self._dock, kakao=kakao)
        self._dock.setWidget(self._widget)
        iface.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self._dock)
        self._dock.hide()
        # Hiding the dock (also with its X button) switches the preview off,
        # exactly like 3.0.5 did, but the menu check state is driven by Qt.
        self._dock.visibilityChanged.connect(self._visibilityChanged)

    def toggleAction(self):
        """Checkable QAction kept in sync with the dock by Qt itself."""
        a = self._dock.toggleViewAction()
        a.setText("미리보기")
        return a

    def dock(self):
        return self._dock

    def widget(self):
        return self._widget

    def showKakao(self, kind="roadmap"):
        """Open the dock with a Kakao map ("카카오 지도 미리보기 열기")."""
        self._dock.show()
        self._dock.raise_()
        w = self._widget
        w.selectKakao(kind)
        if w.isPreviewEnabled():
            w._loadType(w.cbType.currentIndex())
        else:
            w.cbEnable.setChecked(True)

    def _visibilityChanged(self, visible):
        if not visible and self._widget.isPreviewEnabled():
            self._widget.cbEnable.setChecked(False)

    def unload(self):
        try:
            self._dock.visibilityChanged.disconnect(self._visibilityChanged)
        except (TypeError, RuntimeError):
            pass
        self._widget.shutdown()
        self._iface.removeDockWidget(self._dock)
        self._dock.deleteLater()
        self._dock = None
        self._widget = None
