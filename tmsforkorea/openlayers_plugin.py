# -*- coding: utf-8 -*-
"""
/***************************************************************************
OpenLayers Plugin
A QGIS plugin

                             -------------------
begin                : 2009-11-30
copyright            : (C) 2009 by Pirmin Kalberer, Sourcepole
email                : pka at sourcepole.ch
modified             : 2018-11-23 by Minpa Lee, mapplus at gmail.com
 ***************************************************************************/

/***************************************************************************
 *                                                                         *
 *   This program is free software; you can redistribute it and/or modify  *
 *   it under the terms of the GNU General Public License as published by  *
 *   the Free Software Foundation; either version 2 of the License, or     *
 *   (at your option) any later version.                                   *
 *                                                                         *
 ***************************************************************************/
"""
# Import the PyQt and QGIS libraries
import contextlib

from qgis.PyQt.QtCore import (QSettings, QTranslator, QCoreApplication, Qt, qVersion)
from qgis.PyQt.QtWidgets import (QApplication, QLineEdit, QInputDialog,
                                 QAction, QMenu, QPushButton)
from qgis.PyQt.QtGui import QIcon
from qgis.core import (QgsApplication, QgsCoordinateTransform, Qgis,
                       QgsDataProvider, QgsProject, QgsLayerTree,
                       QgsLayerTreeLayer, QgsRasterLayer, QgsMessageLog)

from . import resources_rc
from .about_dialog import AboutDialog
from .openlayers_layer import OpenlayersLayer
from .openlayers_plugin_layer_type import OpenlayersPluginLayerType
from .weblayers.weblayer_registry import WebLayerTypeRegistry

from .weblayers.vworld_maps import (OlVWorldStreetLayer,
                                    OlVWorldSatelliteLayer,
                                    OlVWorldGrayLayer,
                                    OlVWorldHybridLayer,
                                    VWORLD_GRAY_DEAD_PATH,
                                    VWORLD_WHITE_PATH,
                                    VWORLD_GRAY_OLD_NAMES)

from .weblayers.naver_maps import (OlNaverStreetLayer,
                                   OlNaverHybridLayer,
                                   OlNaverSatelliteLayer,
                                   OlNaverPhysicalLayer,
                                   OlNaverCadastralLayer)

from .weblayers.osm_maps import OlOSMStandardLayer

from .weblayers.azure_maps import (OlAzureRoadLayer,
                                   OlAzureSatelliteLayer,
                                   OlAzureHybridLayer,
                                   OlAzureMapsLayer,
                                   getAzureMapsKey,
                                   setAzureMapsKey,
                                   AZURE_MAPS_SIGNUP_URL)

from . import api_keys, key_check, key_dialogs, kakao_map, network_hooks
from .openlayers_preview import TmsPreview

import os.path
import time
import collections
import requests


class OpenlayersPlugin:

    def __init__(self, iface):
        # Save reference to the QGIS interface
        self.iface = iface
        # initialize plugin directory
        self.plugin_dir = os.path.dirname(__file__)
        # Keep a reference to all OL layers to avoid GC
        self._ol_layers = []
        # initialize locale
        locale = QSettings().value("locale/userLocale")[0:2]
        localePath = os.path.join(self.plugin_dir, "i18n", "openlayers_{}.qm".format(locale))

        if os.path.exists(localePath):
            self.translator = QTranslator()
            self.translator.load(localePath)

            if qVersion() > "4.3.3":
                QCoreApplication.installTranslator(self.translator)

        self._olLayerTypeRegistry = WebLayerTypeRegistry(self)
        # Lazy-construct the About dialog on first use so any Qt6 enum quirks
        # in the generated ui_about_dialog.py do not block plugin load.
        self.dlgAbout = None
        # Must be the application-wide registry: QgsProject looks plugin
        # layers up there when a project is opened.  (A private
        # QgsPluginLayerRegistry() instance is never consulted by QGIS, so
        # projects saved with plugin layers could not be re-opened.)
        self.pluginLayerRegistry = QgsApplication.pluginLayerRegistry()
        # Naver UA workaround: registered in initGui, removed in unload.
        self._naverUaPreprocessorId = None
        # Azure Maps layer types tracked separately so we can toggle their
        # menu actions enabled/disabled when the subscription key changes.
        self._azureLayerTypes = []
        # Preview (미리보기) dock; built in initGui once layer types exist.
        self._preview = None
        # Kakao (official JavaScript SDK, shown in the preview window only)
        self._kakao = None
        self._kakaoMenu = None
        self._kakaoOpenAction = None
        # Azure Maps: watches the 401/403 answers of atlas.microsoft.com
        self._azureWatch = None
        # (provider, reason) pairs already announced in the message bar this session
        self._authAnnounced = set()

    def _getAboutDialog(self):
        if self.dlgAbout is None:
            self.dlgAbout = AboutDialog()
            self.dlgAbout.finished.connect(self._publicationInfoClosed)
        return self.dlgAbout

    def _showAbout(self):
        self._getAboutDialog().show()

    def _attachAzureConfigureAction(self):
        """Place 'Configure Azure Maps Key…' inside the Azure Maps submenu.

        Called once after the per-group submenus have been assembled in
        initGui. A leading separator distinguishes the action from the
        layer entries above it.
        """
        if not self._azureLayerTypes:
            return
        azureGroup = self._azureLayerTypes[0].group
        if azureGroup is None:
            return
        azureMenu = azureGroup.menu()
        azureMenu.addSeparator()
        azureMenu.addAction(self._actionAzureKey)

    def _refreshAzureMenuState(self):
        """Azure layer entries follow the key state (name kept for old callers).

        no key        -> greyed out, only 'Azure 구독 키 설정…' stays usable
        key rejected  -> still usable (never blocked), marked '(키 확인 필요)'
        key ok        -> normal
        """
        st = api_keys.state(api_keys.AZURE)
        tooltipWhenDisabled = (
            "먼저 Azure 구독 키를 설정해 주세요 "
            "(이 그룹의 'Azure 구독 키 설정…' 항목)."
        )
        for layer in self._azureLayerTypes:
            action = getattr(layer, "_actionAddLayer", None)
            if action is None:
                # initGui's per-group loop has not run yet; nothing to do.
                continue
            action.setEnabled(st != api_keys.UNSET)
            action.setText(layer.displayName + api_keys.suffixFor(api_keys.AZURE))
            if st == api_keys.UNSET:
                action.setToolTip(tooltipWhenDisabled)
            elif st == api_keys.CHECK:
                action.setToolTip("저장된 Azure 구독 키가 거부되었습니다. "
                                  "'Azure 구독 키 설정…'에서 키를 확인해 주세요.")
            else:
                action.setToolTip("")

    def _refreshKakaoMenuState(self):
        if self._kakaoOpenAction is None:
            return
        st = api_keys.state(api_keys.KAKAO)
        self._kakaoOpenAction.setEnabled(st != api_keys.UNSET)
        self._kakaoOpenAction.setText("카카오 지도 미리보기 열기" + api_keys.suffixFor(api_keys.KAKAO))
        only = "카카오 지도는 " + kakao_map.PREVIEW_ONLY_TIP + "."
        if st == api_keys.UNSET:
            tip = "먼저 「카카오 JavaScript 키 설정…」에서 키를 입력해 주세요.\n" + only
        elif st == api_keys.CHECK:
            tip = ("저장된 JavaScript 키가 거부되었습니다. 열 수는 있지만 지도가 나오지 않으면 "
                   "「카카오 JavaScript 키 설정…」에서 키·도메인을 확인해 주세요.\n" + only)
        else:
            tip = only
        self._kakaoOpenAction.setToolTip(tip)
        self._kakaoOpenAction.setStatusTip(only)

    def _refreshKeyMenuState(self):
        self._refreshAzureMenuState()
        self._refreshKakaoMenuState()

    def _onKeyStatusChanged(self, provider):
        self._refreshKeyMenuState()

    # ------------------------------------------------ message bar / dialogs
    def _announceAuthFailure(self, provider, reason, text):
        """Message bar entry with a '키 설정 열기' button, once per reason and
        session (a rejected key makes every tile fail; one notice is enough)."""
        token = (provider, reason)
        if token in self._authAnnounced:
            return
        self._authAnnounced.add(token)
        opener = (self._configureKakaoKey if provider == api_keys.KAKAO
                  else self._configureAzureMapsKey)
        bar = self.iface.messageBar()
        full = "%s 확인 필요: %s" % (api_keys.LABEL[provider], text)
        QgsMessageLog.logMessage("%s: %s" % (api_keys.LABEL[provider], reason),
                                 "TMS for Korea", Qgis.MessageLevel.Warning)
        try:
            from qgis.gui import QgsMessageBarItem
            btn = QPushButton("키 설정 열기")
            btn.clicked.connect(lambda *_: opener())
            bar.pushItem(QgsMessageBarItem("TMS for Korea", full, btn,
                                           Qgis.MessageLevel.Warning, 0))
        except Exception:                  # test stand-ins without pushItem
            bar.pushMessage("TMS for Korea", full,
                            level=Qgis.MessageLevel.Warning, duration=0)

    def _azureAuthFailed(self, status):
        api_keys.setStatus(api_keys.AZURE, api_keys.CHECK, "http_%d" % status)
        self._announceAuthFailure(api_keys.AZURE, "http_%d" % status,
                                  key_check.azureMessage(key_check.R_AUTH))

    def _kakaoAuthFailed(self, reason, message):
        self._announceAuthFailure(api_keys.KAKAO, reason, message)

    def _runBox(self, box):
        """Seam for tests: show a result box modally."""
        return box.exec()

    def _runDialog(self, dlg):
        """Seam for tests: show a dialog modally; True when accepted."""
        return bool(dlg.exec())

    def _afterKeyRemoved(self, provider):
        """Common tail of "key cleared" and "saved with an empty field"."""
        self._authAnnounced = {t for t in self._authAnnounced if t[0] != provider}
        if provider == api_keys.KAKAO and self._kakao is not None:
            self._kakao.stopServer()          # frees the port; an open Kakao map was
                                              # already switched away by the preview
        self.iface.messageBar().pushMessage(
            "TMS for Korea", "%s가 삭제되었습니다." % api_keys.LABEL[provider],
            level=Qgis.MessageLevel.Info, duration=4)

    def _clearKey(self, provider):
        """"키 지우기": remove the key and its status values; menus and the
        preview follow through the key-state signal."""
        if provider == api_keys.KAKAO and self._kakao is not None:
            self._kakao.forgetVerification()
        api_keys.clearKey(provider)
        self._afterKeyRemoved(provider)

    def _configureAzureMapsKey(self):
        dlg = key_dialogs.AzureKeyDialog(self.iface.mainWindow(), getAzureMapsKey())
        self._lastAzureDialog = dlg
        if not self._runDialog(dlg):
            return
        if dlg.clearRequested:
            self._clearKey(api_keys.AZURE)
            return
        key = dlg.keyText()
        setAzureMapsKey(key)             # emits the status change -> menus refresh
        self._authAnnounced = {t for t in self._authAnnounced if t[0] != api_keys.AZURE}
        if not key:
            self._afterKeyRemoved(api_keys.AZURE)
            return
        # connection test: one tile.  A failed test still keeps the key.
        if self._azureWatch is not None:
            self._azureWatch.paused = True
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            res = key_check.runBlockingUi(lambda: key_check.checkAzure(key))
        finally:
            QApplication.restoreOverrideCursor()
            if self._azureWatch is not None:
                self._azureWatch.paused = False
        if res.kind == key_check.OK:
            api_keys.setStatus(api_keys.AZURE, api_keys.OK)
        elif res.kind == key_check.AUTH:
            api_keys.setStatus(api_keys.AZURE, api_keys.CHECK, "http_%s" % res.http)
        box = key_dialogs.resultBox(self.iface.mainWindow(), "Azure 지도 — 연결 시험",
                                    key_dialogs.azureResultText(res))
        self._lastResultBox = box
        self._runBox(box)

    # ------------------------------------------------------------- Kakao
    def _configureKakaoKey(self):
        dlg = key_dialogs.KakaoKeyDialog(self.iface.mainWindow(),
                                         api_keys.getKey(api_keys.KAKAO),
                                         self._kakao.port())
        self._lastKakaoDialog = dlg
        if not self._runDialog(dlg):
            return
        if dlg.clearRequested:
            self._clearKey(api_keys.KAKAO)
            return
        key, port = dlg.keyText(), dlg.port()
        if port != self._kakao.port():
            self._kakao.setPort(port)
            self._kakao.stopServer()          # restarted on the new port when needed
        self._kakao.forgetVerification()
        api_keys.setKey(api_keys.KAKAO, key)
        self._authAnnounced = {t for t in self._authAnnounced if t[0] != api_keys.KAKAO}
        if not key:
            self._afterKeyRemoved(api_keys.KAKAO)
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            res = self._kakao.testKey(key)
        finally:
            QApplication.restoreOverrideCursor()
        box = key_dialogs.resultBox(
            self.iface.mainWindow(), "카카오 지도 — 연결 시험",
            key_dialogs.kakaoResultText(res, port), copyValue=self._kakao.origin())
        self._lastResultBox = box
        self._runBox(box)

    def _openKakaoPreview(self):
        if api_keys.state(api_keys.KAKAO) == api_keys.UNSET:
            self._configureKakaoKey()
            return
        self._preview.showKakao()

    def initGui(self):
        # Install Naver UA workaround as early as possible so it is active
        # by the time any layer issues its first tile request.
        self._naverUaPreprocessorId = network_hooks.install()

        self._olMenu = QMenu("TMS for Korea")
        self._olMenu.setIcon(QIcon(":/plugins/tmsforkorea/openlayers.png"))

        self._actionAbout = QAction("TMS for Korea 정보", self.iface.mainWindow())
        self._actionAbout.triggered.connect(self._showAbout)
        self._olMenu.addAction(self._actionAbout)

        # The Azure key action is created here but attached to the Azure
        # Maps submenu later (not to the top-level TMS menu) so the key
        # entry sits alongside the layers it gates.
        self._actionAzureKey = QAction("Azure 구독 키 설정…", self.iface.mainWindow())
        self._actionAzureKey.triggered.connect(self._configureAzureMapsKey)

        # Kakao Maps - direct tile calls are not allowed (official notice:
        # https://devtalk.kakao.com/t/api-daumcdn-net/152465): Kakao permits
        # only its own JavaScript SDK, and daumcdn.net tile delivery ends on
        # 2026-11-30.  So Kakao is NOT a layer type here: it lives in the
        # preview window (kakao_map.py) and in its own submenu below.
        # self._olLayerTypeRegistry.register(OlDaumStreetLayer())
        # self._olLayerTypeRegistry.register(OlDaumHybridLayer())
        # self._olLayerTypeRegistry.register(OlDaumSatelliteLayer())
        # self._olLayerTypeRegistry.register(OlDaumPhysicalLayer())
        # self._olLayerTypeRegistry.register(OlDaumCadstralLayer())

        # Naver Maps - 3857(New)
        self._olLayerTypeRegistry.register(OlNaverStreetLayer())
        self._olLayerTypeRegistry.register(OlNaverHybridLayer())
        self._olLayerTypeRegistry.register(OlNaverSatelliteLayer())
        self._olLayerTypeRegistry.register(OlNaverPhysicalLayer())
        self._olLayerTypeRegistry.register(OlNaverCadastralLayer())

        # Naver Maps - 5179(Old)
        #self._olLayerTypeRegistry.register(OlNaverStreet5179Layer())
        #self._olLayerTypeRegistry.register(OlNaverHybrid5179Layer())
        #self._olLayerTypeRegistry.register(OlNaverSatellite5179Layer())
        #self._olLayerTypeRegistry.register(OlNaverPhysical5179Layer())
        #self._olLayerTypeRegistry.register(OlNaverCadastral5179Layer())

        # VWorld - 3857
        self._olLayerTypeRegistry.register(OlVWorldStreetLayer())
        self._olLayerTypeRegistry.register(OlVWorldSatelliteLayer())
        self._olLayerTypeRegistry.register(OlVWorldGrayLayer())
        self._olLayerTypeRegistry.register(OlVWorldHybridLayer())

        # OpenStreetMap - 3857
        self._olLayerTypeRegistry.register(OlOSMStandardLayer())

        # Azure Maps - 3857 (requires user-supplied subscription key).
        # Kept in a separate list so the menu actions for these can be
        # toggled enabled/disabled based on whether the key is configured.
        self._azureLayerTypes = [
            OlAzureRoadLayer(),
            OlAzureSatelliteLayer(),
            OlAzureHybridLayer(),
        ]
        for layer in self._azureLayerTypes:
            self._olLayerTypeRegistry.register(layer)

        # NGII - 5179
        #self._olLayerTypeRegistry.register(OlNgiiStreetLayer())
        #self._olLayerTypeRegistry.register(OlNgiiBlankLayer())
        #self._olLayerTypeRegistry.register(OlNgiiEnglishLayer())
        #self._olLayerTypeRegistry.register(OlNgiiHighDensityLayer())
        #self._olLayerTypeRegistry.register(OlNgiiColorBlindLayer())

        # Mango - 3857
        #self._olLayerTypeRegistry.register(OlMangoBaseMapLayer())
        #self._olLayerTypeRegistry.register(OlMangoBaseMapGrayLayer())
        #self._olLayerTypeRegistry.register(OlMangoHiDPIMapLayer())
        #self._olLayerTypeRegistry.register(OlMangoHiDPIMapGrayLayer())

        # Preview dock (3.0.5 "OpenLayers Overview" re-implemented without
        # QtWebKit).  Its menu action is the dock's own toggleViewAction(), so
        # closing the dock with its X button also clears the menu check mark.
        # The dock starts closed, like 3.0.5.
        self._kakao = kakao_map.KakaoService()
        self._kakao.authFailed.connect(self._kakaoAuthFailed)
        self._preview = TmsPreview(self.iface, self._olLayerTypeRegistry, kakao=self._kakao)
        self._olMenu.insertAction(self._actionAbout, self._preview.toggleAction())

        for group in self._olLayerTypeRegistry.groups():
            groupMenu = group.menu()
            for layer in self._olLayerTypeRegistry.groupLayerTypes(group):
                layer.addMenuEntry(groupMenu, self.iface.mainWindow())
            self._olMenu.addMenu(groupMenu)

        # Attach the Azure key action inside the Azure Maps submenu (now
        # that its QMenu exists from the loop above) and reflect the
        # current key state on the layer actions.
        self._attachAzureConfigureAction()
        self._refreshAzureMenuState()

        # key state changes (saved, cleared, rejected) refresh every menu at once
        api_keys.notifier().statusChanged.connect(self._onKeyStatusChanged)
        self._azureWatch = network_hooks.AzureAuthWatch(getAzureMapsKey, self._azureAuthFailed)

        # Kakao Maps: official JavaScript SDK in the preview window only.
        # (Direct tile calls are not allowed, see kakao_map.py.)
        self._kakaoMenu = QMenu("카카오 지도")
        self._kakaoMenu.setIcon(QIcon(":/plugins/tmsforkorea/openlayers.png"))
        self._kakaoKeyAction = QAction("카카오 JavaScript 키 설정…", self.iface.mainWindow())
        self._kakaoKeyAction.triggered.connect(self._configureKakaoKey)
        self._kakaoOpenAction = QAction("카카오 지도 미리보기 열기", self.iface.mainWindow())
        self._kakaoOpenAction.triggered.connect(self._openKakaoPreview)
        self._kakaoMenu.addAction(self._kakaoOpenAction)
        self._kakaoMenu.addSeparator()
        self._kakaoMenu.addAction(self._kakaoKeyAction)
        self._olMenu.addMenu(self._kakaoMenu)
        self._refreshKakaoMenuState()

        # Create Web menu, if it doesn't exist yet
        self.iface.addPluginToWebMenu("_tmp", self._actionAbout)
        self._menu = self.iface.webMenu()
        self._menu.addMenu(self._olMenu)
        self.iface.removePluginWebMenu("_tmp", self._actionAbout)

        # Register plugin layer type
        self.pluginLayerType = OpenlayersPluginLayerType(
            self.iface, self.setReferenceLayer, self._olLayerTypeRegistry)

        self.pluginLayerRegistry.addPluginLayerType(
            self.pluginLayerType)

        QgsProject.instance().readProject.connect(self.projectLoaded)
        QgsProject.instance().projectSaved.connect(self.projectSaved)

    def unload(self):
        self.iface.webMenu().removeAction(self._olMenu.menuAction())

        with contextlib.suppress(TypeError, RuntimeError):
            api_keys.notifier().statusChanged.disconnect(self._onKeyStatusChanged)
        if self._azureWatch is not None:
            self._azureWatch.close()
            self._azureWatch = None

        # Remove the preview dock and the cross marker on the main canvas.
        if self._preview is not None:
            self._preview.unload()
            self._preview = None

        # Kakao: stop the local page server (frees the port) after the web
        # view that used it is gone.
        if self._kakao is not None:
            with contextlib.suppress(TypeError, RuntimeError):
                self._kakao.authFailed.disconnect(self._kakaoAuthFailed)
            self._kakao.shutdown()
            self._kakao.deleteLater()
            self._kakao = None
        self._kakaoOpenAction = None

        # Unregister plugin layer type from the application registry
        self.pluginLayerRegistry.removePluginLayerType(
            OpenlayersLayer.LAYER_TYPE)
        self.pluginLayerType = None

        # Tear down the Naver UA preprocessor so the rewrite is no longer
        # active after the plugin is unloaded.
        network_hooks.uninstall(self._naverUaPreprocessorId)
        self._naverUaPreprocessorId = None

        QgsProject.instance().readProject.disconnect(self.projectLoaded)
        QgsProject.instance().projectSaved.disconnect(self.projectSaved)

    def addLayer(self, layerType):
        # Azure Maps requires a user-supplied subscription key; bail with a
        # friendly message bar entry instead of creating an invalid layer
        # when the key is missing.
        if isinstance(layerType, OlAzureMapsLayer) and not getAzureMapsKey():
            self.iface.messageBar().pushMessage(
                "TMS for Korea",
                "Azure 구독 키가 설정되지 않았습니다. "
                "먼저 '웹 > TMS for Korea > Azure 지도 > Azure 구독 키 설정…'을 실행해 주세요 "
                "(무료 S0 등급: " + AZURE_MAPS_SIGNUP_URL + ").",
                level=Qgis.MessageLevel.Warning,
                duration=10,
            )
            return

        if layerType.hasXYZUrl():
            # create XYZ layer
            layer, url = self.createXYZLayer(layerType,
                                             layerType.displayName)
        else:
            # create OpenlayersLayer
            layer = OpenlayersLayer(self.iface, self._olLayerTypeRegistry)
            layer.setName(layerType.displayName)
            layer.setLayerType(layerType)

            if layer.isValid():
                coordRefSys = layerType.coordRefSys(self.canvasCrs())
                self.setMapCrs(coordRefSys)
                QgsProject.instance().addMapLayer(layer)

                self._ol_layers += [layer]

                # last added layer is new reference
                self.setReferenceLayer(layer)

    def setReferenceLayer(self, layer):
        self.layer = layer

    def removeLayer(self, layerId):
        if self.layer is not None:
            if self.layer.id() == layerId:
                self.layer = None
            # TODO: switch to next available OpenLayers layer?

    def canvasCrs(self):
        mapCanvas = self.iface.mapCanvas()
        crs = mapCanvas.mapSettings().destinationCrs()
        return crs

    def setMapCrs(self, targetCRS):
        mapCanvas = self.iface.mapCanvas()
        mapExtent = mapCanvas.extent()

        sourceCRS = self.canvasCrs()
        QgsProject.instance().setCrs(targetCRS)
        mapCanvas.freeze(False)
        with contextlib.suppress(Exception):
            coordTrans = QgsCoordinateTransform(sourceCRS, targetCRS, QgsProject.instance())
            mapExtent = coordTrans.transform(mapExtent, Qgis.TransformDirection.Forward)
            mapCanvas.setExtent(mapExtent)

    def projectLoaded(self):
        # replace old OpenlayersLayer with XYZ layer (projects saved by the
        # QtWebKit based 3.x versions: Naver, ...).  Iterate over a copy:
        # replaceLayer() adds/removes layers while we loop.
        rootGroup = self.iface.layerTreeView().layerTreeModel().rootGroup()
        unavailable = []
        for layer in list(QgsProject.instance().mapLayers().values()):
            if layer.type() == Qgis.LayerType.PluginLayer and layer.pluginLayerType() == OpenlayersLayer.LAYER_TYPE:
                # readXml sets layerType=None for layer types that cannot be
                # shown any more (Kakao) -- tell the user instead of leaving
                # a silently empty layer behind.
                if layer.layerType is None:
                    unavailable.append(layer.name())
                    continue
                if layer.layerType.hasXYZUrl():
                    # replace layer
                    xyzLayer, url = self.createXYZLayer(layer.layerType,
                                                        layer.name())
                    # createXYZLayer returns a layer-tree group for multi-URL
                    # types; only a plain raster layer can replace the old one
                    if isinstance(xyzLayer, QgsRasterLayer) and xyzLayer.isValid():
                        self.replaceLayer(rootGroup, layer, xyzLayer)
        if unavailable:
            self._notifyUnavailableLayers(unavailable)
        self._migrateVWorldGray()

    def _migrateVWorldGray(self):
        """Point saved VWorld Gray raster layers at the live 'white' style.

        The old 2d/gray/service URL answers 404, so a project saved with the
        gray layer would only show a blank map.
        """
        def enc(path):
            return path.replace("/", "%2F")

        migrated = []
        newName = OlVWorldGrayLayer().displayName
        for layer in list(QgsProject.instance().mapLayers().values()):
            if layer.type() != Qgis.LayerType.Raster:
                continue
            if layer.providerType() != "wms":
                continue
            src = layer.source()
            # QGIS 4 percent-encodes the url inside the source, QGIS 3 does not
            if VWORLD_GRAY_DEAD_PATH not in src and enc(VWORLD_GRAY_DEAD_PATH) not in src:
                continue
            oldName = layer.name()
            src = src.replace(VWORLD_GRAY_DEAD_PATH, VWORLD_WHITE_PATH)
            src = src.replace(enc(VWORLD_GRAY_DEAD_PATH), enc(VWORLD_WHITE_PATH))
            layer.setDataSource(src,
                                newName if oldName in VWORLD_GRAY_OLD_NAMES else oldName,
                                "wms", QgsDataProvider.ProviderOptions())
            migrated.append(oldName)
        if migrated:
            msg = ("브이월드 회색(흑백) 지도 서비스가 종료되어 백지도 서비스로 바꿨습니다: %s"
                   % ", ".join("'%s'" % n for n in migrated))
            self.iface.messageBar().pushMessage(
                "TMS for Korea", msg, level=Qgis.MessageLevel.Info, duration=8)
            QgsMessageLog.logMessage(msg, "TMS for Korea", Qgis.MessageLevel.Info)

    def _notifyUnavailableLayers(self, names):
        msg = ("카카오 지도는 약관상 QGIS 레이어로 열 수 없습니다: %s. "
               "카카오 지도는 「웹 > TMS for Korea > 카카오 지도 > 카카오 지도 미리보기 열기」에서 "
               "볼 수 있습니다(본인 JavaScript 키 필요). "
               "레이어는 프로젝트에 남아 있지만 지도는 표시되지 않습니다."
               % ", ".join("'%s'" % n for n in names))
        self.iface.messageBar().pushMessage(
            "TMS for Korea", msg, level=Qgis.MessageLevel.Warning, duration=0)
        QgsMessageLog.logMessage(msg, "TMS for Korea", Qgis.MessageLevel.Warning)

    def _hasOlLayer(self):
        for layer in QgsProject.instance().mapLayers().values():
            if layer.customProperty("ol_layer_type"):
                return True
        return False

    def _publicationInfo(self):
        cloud_info_off = QSettings().value("Plugin-OpenLayers/cloud_info_off",
                                           defaultValue=False, type=bool)
        day = 3600*24
        now = time.time()
        lastInfo = QSettings().value("Plugin-OpenLayers/cloud_info_ts",
                                     defaultValue=0.0, type=float)
        if lastInfo == 0.0:
            lastInfo = now-20*day  # Show first time after 10 days
            QSettings().setValue("Plugin-OpenLayers/cloud_info_ts", lastInfo)
        days = (now-lastInfo)/day
        if days >= 30 and not cloud_info_off:
            dlg = self._getAboutDialog()
            dlg.tabWidget.setCurrentWidget(dlg.tab_publishing)
            dlg.show()
            QSettings().setValue("Plugin-OpenLayers/cloud_info_ts", now)

    def _publicationInfoClosed(self):
        QSettings().setValue("Plugin-OpenLayers/cloud_info_off",
                             self.dlgAbout.cb_publishing.isChecked())

    def projectSaved(self):
        if self._hasOlLayer():
            self._publicationInfo()

    @staticmethod
    def _buildXYZUri(xyzUrl, tilePixelRatio):
        # Mirror the URI shape that QGIS's native XYZ connection dialog
        # produces: type=xyz first, raw URL template, then zoom bounds.
        # The URL template MUST stay literal so the wms/xyz provider can
        # substitute {z}/{x}/{y} per-tile.  If the template contains '&'
        # (multi-param query), encode only that character to keep the
        # outer URI parseable.
        safeUrl = xyzUrl.replace('&', '%26')
        uri = "type=xyz&url=" + safeUrl + "&zmin=0&zmax=18"
        if tilePixelRatio and tilePixelRatio > 0:
            uri = uri + "&tilePixelRatio=" + str(tilePixelRatio)
        return uri

    def _logXYZAttempt(self, layerName, xyzUrl, uri, layer):
        # Surface enough information for the user (and for bug reports)
        # to understand exactly what the plugin asked QGIS to fetch and
        # whether QGIS accepted the layer as valid.
        valid = layer.isValid() if layer is not None else False
        msg = (
            "Adding XYZ layer '%s'\n  url template: %s\n  uri: %s\n  valid: %s"
            % (layerName, xyzUrl, uri, valid)
        )
        QgsMessageLog.logMessage(msg, "TMS for Korea", Qgis.MessageLevel.Info)
        if not valid:
            self.iface.messageBar().pushMessage(
                "TMS for Korea",
                "레이어 '%s'를 추가할 수 없습니다. '로그 메시지 > TMS for Korea'에서 상세 내용을 확인하세요." % layerName,
                level=Qgis.MessageLevel.Warning,
            )

    def createXYZLayer(self, layerType, name):
        # create XYZ layer with tms url as uri
        provider = "wms"

        # isinstance(P, (list, tuple, np.ndarray))
        xyzUrls = layerType.xyzUrlConfig()
        layerName = name
        tilePixelRatio = layerType.tilePixelRatio

        coordRefSys = layerType.coordRefSys(self.canvasCrs())
        self.setMapCrs(coordRefSys)

        if isinstance(xyzUrls, (list)):
            # create group layer
            root = QgsProject.instance().layerTreeRoot()
            layer = root.addGroup(layerType.groupName)

            i = 0
            for xyzUrl in xyzUrls:
                tmsLayerName = layerName;

                # URI format matches QGIS's own qgsxyzconnectiondialog.cpp:
                # type=xyz comes first; url= holds the RAW template (the
                # XYZ provider tolerates ?query strings; aggressive
                # percent-encoding hides the URL from the substitutor and
                # breaks providers like Naver that embed ?mt=... params).
                uri = self._buildXYZUri(xyzUrl, tilePixelRatio)

                if i > 0:
                    tmsLayerName = layerName + " Label"

                tmsLayer = QgsRasterLayer(uri, tmsLayerName, provider, QgsRasterLayer.LayerOptions())
                tmsLayer.setCustomProperty("ol_layer_type", tmsLayerName)

                self._logXYZAttempt(tmsLayerName, xyzUrl, uri, tmsLayer)

                layer.insertChildNode(0, QgsLayerTreeLayer(tmsLayer))
                i = i + 1

                if tmsLayer.isValid():
                    QgsProject.instance().addMapLayer(tmsLayer, False)
                    self._ol_layers += [tmsLayer]

                    # last added layer is new reference
                    self.setReferenceLayer(tmsLayer)
                    # add to XYT Tiles
                    self.addToXYZTiles(tmsLayerName, xyzUrl, tilePixelRatio)
        else:
            uri = self._buildXYZUri(xyzUrls, tilePixelRatio)

            layer = QgsRasterLayer(uri, layerName, provider, QgsRasterLayer.LayerOptions())
            layer.setCustomProperty("ol_layer_type", layerName)

            self._logXYZAttempt(layerName, xyzUrls, uri, layer)

            if layer.isValid():
                QgsProject.instance().addMapLayer(layer)
                self._ol_layers += [layer]

                # last added layer is new reference
                self.setReferenceLayer(layer)
                # add to XYT Tiles
                self.addToXYZTiles(layerName, xyzUrls, tilePixelRatio)

        # reload connections to update Browser Panel content
        self.iface.reloadConnections()

        return layer, xyzUrls

    def addToXYZTiles(self, name, url, tilePixelRatio):
        # store xyz config into qgis settings
        settings = QSettings()
        settings.beginGroup("qgis/connections-xyz")
        settings.setValue("%s/authcfg" % (name), "")
        settings.setValue("%s/password" % (name), "")
        settings.setValue("%s/referer" % (name), "")
        settings.setValue("%s/url" % (name), url)
        settings.setValue("%s/username" % (name), "")
        # specify max/min or else only a picture of the map is saved in settings
        settings.setValue("%s/zmax" % (name), "18")
        settings.setValue("%s/zmin" % (name), "0")
        if tilePixelRatio >= 0 and tilePixelRatio <= 2:
            settings.setValue("%s/tilePixelRatio" % (name), str(tilePixelRatio))
        settings.endGroup()

    def replaceLayer(self, group, oldLayer, newLayer):
        index = 0
        for child in group.children():
            if QgsLayerTree.isLayer(child):
                if child.layerId() == oldLayer.id():
                    # insert new layer
                    QgsProject.instance().addMapLayer(newLayer, False)
                    newLayerNode = group.insertLayer(index, newLayer)
                    newLayerNode.setItemVisibilityChecked(child.itemVisibilityChecked())

                    # remove old layer
                    QgsProject.instance().removeMapLayer(
                        oldLayer.id())

                    msg = "이전 OpenLayers 플러그인 버전의 레이어 '%s'를 새 형식으로 변환했습니다." % newLayer.name()
                    self.iface.messageBar().pushMessage(
                        "OpenLayers Plugin", msg, level=Qgis.MessageLevel.Info)
                    QgsMessageLog.logMessage(
                        msg, "OpenLayers Plugin", Qgis.MessageLevel.Info)

                    # layer replaced
                    return True
            else:
                if self.replaceLayer(child, oldLayer, newLayer):
                    # layer replaced in child group
                    return True

            index += 1

        # layer not in this group
        return False
