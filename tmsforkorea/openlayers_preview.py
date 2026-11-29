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

Fixes compared with 3.0.5:
  * the menu entry is the dock's own toggleViewAction(), so closing the dock
    with its X button unchecks the menu item (3.0.5 left the check mark on)
  * the preview CRS is taken from the layer type (EPSG:3857 / 5181 / 5179),
    not hard-coded to 3857
  * no OGR / JavaScript / evaluateJavaScript: nothing synchronous with a
    browser engine
"""
import os

from qgis.PyQt.QtCore import Qt, QSize, QTimer
from qgis.PyQt.QtGui import QColor, QIcon
from qgis.PyQt.QtWidgets import (QApplication, QCheckBox, QComboBox,
                                 QDockWidget, QFileDialog, QHBoxLayout,
                                 QLabel, QPushButton, QVBoxLayout, QWidget)
from qgis.core import (Qgis, QgsCoordinateReferenceSystem,
                       QgsCoordinateTransform, QgsMessageLog, QgsProject,
                       QgsRasterLayer, QgsRectangle)
from qgis.gui import QgsMapCanvas, QgsMapToolPan, QgsVertexMarker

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
    def __init__(self, iface, registry, dock, parent=None):
        QWidget.__init__(self, parent)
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
        self._setControlsEnabled(False)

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
        self.lbStatus.setVisible(False)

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
        lay.addWidget(self.canvas, 1)
        lay.addLayout(bottom)

        self.cbEnable.toggled.connect(self.setPreviewEnabled)
        self.cbType.currentIndexChanged.connect(self._typeChanged)
        self.cbHideCross.toggled.connect(self._hideCrossToggled)
        self.pbRefresh.clicked.connect(self.refreshMap)
        self.pbAdd.clicked.connect(self.addCurrentMap)
        self.pbSave.clicked.connect(self._saveImageDialog)
        self.pbKml.clicked.connect(self.copyExtentKml)

    def _populateTypes(self):
        """(Re)fill the combo box from the registry.

        Only layer types that can be shown as plain XYZ tiles are listed
        (Kakao is not registered at all, so it never appears).  Azure Maps
        entries stay visible but disabled while no subscription key is set;
        the list is rebuilt each time the preview is switched on so a key
        entered in the meantime is picked up.
        """
        prev = self.cbType.currentData() if self.cbType.count() else None
        self.cbType.blockSignals(True)
        self.cbType.clear()
        self._types = []
        model = self.cbType.model()
        firstEnabled = -1
        select = -1
        for lt in self._registry.types():
            usable = lt.hasXYZUrl()
            if not usable and not isinstance(lt, OlAzureMapsLayer):
                continue
            row = len(self._types)
            self._types.append(lt)
            if usable:
                self.cbType.addItem(lt.displayName, lt.layerTypeId)
                if firstEnabled < 0:
                    firstEnabled = row
                if prev is not None and lt.layerTypeId == prev:
                    select = row
            else:   # Azure without key
                self.cbType.addItem(lt.displayName + " (구독 키 필요)", lt.layerTypeId)
                item = model.item(row)
                if item is not None:
                    item.setEnabled(False)
                    item.setToolTip("먼저 '웹 > TMS for Korea > Azure 지도 > "
                                    "Azure 구독 키 설정…' 에서 키를 입력해 주세요.")
        if select < 0:
            select = firstEnabled
        if select >= 0:
            self.cbType.setCurrentIndex(select)
        self.cbType.blockSignals(False)

    def _setControlsEnabled(self, on):
        for w in (self.cbType, self.pbAdd, self.pbRefresh, self.pbSave,
                  self.pbKml, self.cbHideCross):
            w.setEnabled(on)
        self.canvas.setVisible(on)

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
            if cur is None or not cur.hasXYZUrl():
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
            self._setControlsEnabled(False)
            self.canvas.setLayers([])
            self._layers = []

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
        if self._enabled:
            self._loadType(index)

    def currentLayerType(self):
        i = self.cbType.currentIndex()
        return self._types[i] if 0 <= i < len(self._types) else None

    def _loadType(self, index):
        lt = self._types[index] if 0 <= index < len(self._types) else None
        self._layers = []
        self.canvas.setLayers([])
        if lt is None:
            return
        layers = createPreviewLayers(lt) if lt.hasXYZUrl() else []
        if not layers:
            self.lbStatus.setText("'%s' 지도를 미리볼 수 없습니다. "
                                  "('로그 메시지 > TMS for Korea' 참고)" % lt.displayName)
            self.lbStatus.setVisible(True)
            self.canvas.setVisible(False)
            self._marker.setVisible(False)
            return
        self.lbStatus.setVisible(False)
        self.canvas.setVisible(True)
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
            self._loadType(self.cbType.currentIndex())

    def addCurrentMap(self):
        lt = self.currentLayerType()
        if lt is not None and lt.hasXYZUrl():
            lt.addLayer()          # same callback as the menu entry

    # ------------------------------------------------------------ sync
    def _scheduleSync(self, *args):
        if self._enabled:
            self._syncTimer.start()

    def _xform(self, src, dst):
        return QgsCoordinateTransform(src, dst, QgsProject.instance())

    def _syncFromMain(self):
        if not self._enabled or not self._layers:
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
        if (not self._enabled or not self._layers
                or self.cbHideCross.isChecked()):
            self._marker.setVisible(False)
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
        """Save what the preview shows (JPG/PNG by extension). Returns bool."""
        if not self._enabled or not self._layers:
            return False
        self.canvas.waitWhileRendering()
        fmt = "JPG" if path.lower().endswith((".jpg", ".jpeg")) else "PNG"
        return self.canvas.grab().save(path, fmt)

    def _saveImageDialog(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "이미지 저장", self._lastSaveDir, "Image (*.jpg)")
        if path:
            self._lastSaveDir = path
            if not self.saveImage(path):
                self._warn("이미지를 저장하지 못했습니다: " + path)

    def extentKml(self):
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
        if self._enabled and self._layers:
            QApplication.clipboard().setText(self.extentKml())

    # --------------------------------------------------------- teardown
    def shutdown(self):
        self._syncTimer.stop()
        self._disconnect()
        self._enabled = False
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

    def __init__(self, iface, registry):
        self._iface = iface
        self._dock = QDockWidget("미리보기", iface.mainWindow())
        self._dock.setObjectName(self.OBJECT_NAME)
        self._widget = PreviewWidget(iface, registry, self._dock)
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
