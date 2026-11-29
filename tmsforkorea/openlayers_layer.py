# -*- coding: utf-8 -*-
"""
/***************************************************************************
OpenLayers Plugin
A QGIS plugin

                             -------------------
begin                : 2010-02-03
copyright            : (C) 2010 by Pirmin Kalberer, Sourcepole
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

import contextlib

from qgis.PyQt.QtCore import (QUrl, Qt, QMetaObject, QTimer, QEventLoop,
                              QSize, QObject, pyqtSignal, qDebug, pyqtSlot)
from qgis.PyQt.QtGui import QImage, QPainter
from qgis.core import (QgsMapLayerRenderer, Qgis, QgsMessageLog,
                       QgsPluginLayer, QgsRectangle)


debuglevel = 0  # 0 (none) - 4 (all)

# Layer type names (stored in projects as ol_layer_type) of the Kakao layers of
# the 3.x versions: "Kakao Street", "Kakao Hybrid", ...
LEGACY_KAKAO_PREFIX = "Kakao "
LEGACY_KAKAO_EPSG = "EPSG:5181"

# QGIS 3.x does not store the layer's custom properties for plugin layers, so
# a project written by 3.0.5 does not contain which map the layer showed.  The
# plugin therefore also writes it into this attribute of the <maplayer> element.
TYPE_ATTRIBUTE = "tms_layer_type"


def debug(msg, verbosity=1):
    if debuglevel >= verbosity:
        with contextlib.suppress(Exception):
            qDebug(msg)


class OpenlayersController(QObject):
    """
    Helper class that deals with QWebPage.
    The object lives in GUI thread, its request() slot is asynchronously called
    from worker thread.
    See https://github.com/wonder-sk/qgis-mtr-example-plugin for basic example
    1. Load Web Page with OpenLayers map
    2. Update OL map extend according to QGIS canvas extent
    """

    # signal that reports to the worker thread that the image is ready
    finished = pyqtSignal()

    def __init__(self, parent, context, webPage, layerType):
        QObject.__init__(self, parent)

        debug("OpenlayersController.__init__", 3)
        self.context = context
        self.layerType = layerType
        self.img = QImage()

        # webPage is None in QGIS 4.x (QtWebKit removed); skip all WebKit setup
        if webPage is None:
            self.page = None
            return

        self.page = webPage
        self.page.loadFinished.connect(self.pageLoaded)
        # initial size for map
        self.page.setViewportSize(QSize(1, 1))

        self.timerMapReady = QTimer()
        self.timerMapReady.setSingleShot(True)
        self.timerMapReady.setInterval(20)
        self.timerMapReady.timeout.connect(self.checkMapReady)

        self.timer = QTimer()
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.checkMapUpdate)

        self.timerMax = QTimer()
        self.timerMax.setSingleShot(True)
        # TODO: different timeouts for map types
        self.timerMax.setInterval(2500)
        self.timerMax.timeout.connect(self.mapTimeout)

    @pyqtSlot()
    def request(self):
        debug("[GUI THREAD] Processing request", 3)
        self.cancelled = False

        if not self.page.loaded:
            self.init_page()
        else:
            self.setup_map()

    def init_page(self):
        url = self.layerType.html_url()
        debug("page file: %s" % url)
        self.page.mainFrame().load(QUrl(url))
        # wait for page to finish loading
        debug("OpenlayersWorker waiting for page to load", 3)

    def pageLoaded(self):
        debug("[GUI THREAD] pageLoaded", 3)
        if self.cancelled:
            self.emitErrorImage()
            return

        # wait until OpenLayers map is ready
        self.checkMapReady()

    def checkMapReady(self):
        debug("[GUI THREAD] checkMapReady", 3)
        if self.page.mainFrame().evaluateJavaScript("map != undefined"):
            # map ready
            self.page.loaded = True
            self.setup_map()
        else:
            # wait for map
            self.timerMapReady.start()

    def setup_map(self):
        rendererContext = self.context

        # FIXME: self.mapSettings.outputDpi()
        self.outputDpi = rendererContext.painter().device().logicalDpiX()
        debug(" extent: %s" % rendererContext.extent().toString(), 3)
        debug(" center: %lf, %lf" % (rendererContext.extent().center().x(),
                                     rendererContext.extent().center().y()), 3)
        debug(" size: %d, %d" % (
            rendererContext.painter().viewport().size().width(),
              rendererContext.painter().viewport().size().height()), 3)
        debug(" logicalDpiX: %d" % rendererContext.painter().
              device().logicalDpiX(), 3)
        debug(" outputDpi: %lf" % self.outputDpi)
        debug(" mapUnitsPerPixel: %f" % rendererContext.mapToPixel().
              mapUnitsPerPixel(), 3)
        # debug(" rasterScaleFactor: %s" % str(rendererContext.
        #                                      rasterScaleFactor()), 3)
        # debug(" outputSize: %d, %d" % (self.iface.mapCanvas().mapRenderer().
        #                                outputSize().width(),
        #                                self.iface.mapCanvas().mapRenderer().
        #                                outputSize().height()), 3)
        # debug(" scale: %lf" % self.iface.mapCanvas().mapRenderer().scale(),
        #                                3)
        #
        # if (self.page.lastExtent == rendererContext.extent()
        #         and self.page.lastViewPortSize == rendererContext.painter().
        #         viewport().size()
        #         and self.page.lastLogicalDpi == rendererContext.painter().
        #         device().logicalDpiX()
        #         and self.page.lastOutputDpi == self.outputDpi
        #         and self.page.lastMapUnitsPerPixel == rendererContext.
        #         mapToPixel().mapUnitsPerPixel()):
        #     self.renderMap()
        #     self.finished.emit()
        #     return

        self.targetSize = rendererContext.painter().viewport().size()
        if rendererContext.painter().device().logicalDpiX() != int(self.outputDpi):
            # use screen dpi for printing
            sizeFact = self.outputDpi / 25.4 / rendererContext.mapToPixel().mapUnitsPerPixel()
            self.targetSize.setWidth(
                rendererContext.extent().width() * sizeFact)
            self.targetSize.setHeight(
                rendererContext.extent().height() * sizeFact)
        debug(" targetSize: %d, %d" % (
            self.targetSize.width(), self.targetSize.height()), 3)

        # find matching OL resolution
        qgisRes = rendererContext.extent().width() / self.targetSize.width()
        olRes = None
        for res in self.page.resolutions():
            if qgisRes >= res:
                olRes = res
                break
        if olRes is None:
            debug("No matching OL resolution found (QGIS resolution: %f)" %
                  qgisRes)
            self.emitErrorImage()
            return

        # adjust OpenLayers viewport to match QGIS extent
        olWidth = rendererContext.extent().width() / olRes
        olHeight = rendererContext.extent().height() / olRes
        debug("    adjust viewport: %f -> %f: %f x %f" % (qgisRes,
                                                          olRes, olWidth,
                                                          olHeight), 3)
        olSize = QSize(int(olWidth), int(olHeight))
        self.page.setViewportSize(olSize)
        self.page.mainFrame().evaluateJavaScript("map.updateSize();")
        self.img = QImage(olSize, QImage.Format.Format_ARGB32_Premultiplied)

        self.page.extent = rendererContext.extent()
        debug("map.zoomToExtent (%f, %f, %f, %f)" % (
            self.page.extent.xMinimum(), self.page.extent.yMinimum(),
            self.page.extent.xMaximum(), self.page.extent.yMaximum()), 3)
        self.page.mainFrame().evaluateJavaScript(
            "map.zoomToExtent(new OpenLayers.Bounds(%f, %f, %f, %f), true);" %
            (self.page.extent.xMinimum(), self.page.extent.yMinimum(),
                self.page.extent.xMaximum(), self.page.extent.yMaximum()))
        olextent = self.page.mainFrame().evaluateJavaScript("map.getExtent();")
        debug("Resulting OL extent: %s" % olextent, 3)
        if olextent is None or not hasattr(olextent, '__getitem__'):
            debug("map.zoomToExtent failed")
            # map.setCenter and other operations throw "undefined[0]:
            # TypeError: 'null' is not an object" on first page load
            # We ignore that and render the initial map with wrong extents
            # self.emitErrorImage()
            # return
        else:
            reloffset = abs((self.page.extent.yMaximum()-olextent[
                "top"])/self.page.extent.xMinimum())
            debug("relative offset yMaximum %f" % reloffset, 3)
            if reloffset > 0.1:
                debug("OL extent shift failure: %s" % reloffset)
                self.emitErrorImage()
                return
        self.mapFinished = False
        self.timer.start()
        self.timerMax.start()

    def checkMapUpdate(self):
        if self.layerType.emitsLoadEnd:
            # wait for OpenLayers to finish loading
            loadEndOL = self.page.mainFrame().evaluateJavaScript("loadEnd")
            debug("waiting for loadEnd: renderingStopped=%r loadEndOL=%r" % (
                  self.context.renderingStopped(), loadEndOL), 4)
            if loadEndOL is not None:
                self.mapFinished = loadEndOL
            else:
                debug("OpenlayersLayer Warning: Could not get loadEnd")

        if self.mapFinished:
            self.timerMax.stop()
            self.timer.stop()

            self.renderMap()

            self.finished.emit()

    def renderMap(self):
        rendererContext = self.context
        if rendererContext.painter().device().logicalDpiX() != int(self.outputDpi):
            printScale = 25.4 / self.outputDpi  # OL DPI to printer pixels
            rendererContext.painter().scale(printScale, printScale)

        # render OpenLayers to image
        painter = QPainter(self.img)
        self.page.mainFrame().render(painter)
        painter.end()

        if self.img.size() != self.targetSize:
            targetWidth = self.targetSize.width()
            targetHeight = self.targetSize.height()
            # scale using QImage for better quality
            debug("    scale image: %i x %i -> %i x %i" % (
                self.img.width(), self.img.height(),
                  targetWidth, targetHeight), 3)
            self.img = self.img.scaled(targetWidth, targetHeight,
                                       Qt.AspectRatioMode.KeepAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)

        # save current state
        self.page.lastExtent = rendererContext.extent()
        self.page.lastViewPortSize = rendererContext.painter().viewport().size()
        self.page.lastLogicalDpi = rendererContext.painter().device().logicalDpiX()
        self.page.lastOutputDpi = self.outputDpi
        self.page.lastMapUnitsPerPixel = rendererContext.mapToPixel().mapUnitsPerPixel()

    def mapTimeout(self):
        debug("mapTimeout reached")
        self.timer.stop()
        # if not self.layerType.emitsLoadEnd:
        self.renderMap()
        self.finished.emit()

    def emitErrorImage(self):
        self.img = QImage()
        self.targetSize = self.img.size
        self.finished.emit()


class OpenlayersRenderer(QgsMapLayerRenderer):
    def __init__(self, layer, context, webPage, layerType):
        """ Initialize the object. This function is still run in the GUI thread.
            Should refrain from doing any heavy work.
        """
        QgsMapLayerRenderer.__init__(self, layer.id())
        self.context = context
        self.controller = OpenlayersController(None,
                                               context, webPage, layerType)
        self.loop = None

    def render(self):
        """ do the rendering. This function is called in the worker thread """

        debug("[WORKER THREAD] Calling request() asynchronously", 3)
        QMetaObject.invokeMethod(self.controller, "request")

        # setup a timer that checks whether the rendering has not been stopped
        # in the meanwhile
        timer = QTimer()
        timer.setInterval(50)
        timer.timeout.connect(self.onTimeout)
        timer.start()

        debug("[WORKER THREAD] Waiting for the async request to complete", 3)
        self.loop = QEventLoop()
        self.controller.finished.connect(self.loop.exit)
        self.loop.exec()

        debug("[WORKER THREAD] Async request finished", 3)

        painter = self.context.painter()
        painter.drawImage(0, 0, self.controller.img)
        return True

    def onTimeout(self):
        """ periodically check whether the rendering should not be stopped """
        if self.context.renderingStopped():
            debug("[WORKER THREAD] Cancelling rendering", 3)
            self.loop.exit()


class _EmptyRenderer(QgsMapLayerRenderer):
    """Renders nothing (Kakao layers, which cannot be opened as QGIS layers)."""

    def __init__(self, layer):
        QgsMapLayerRenderer.__init__(self, layer.id())

    def render(self):
        return True


class OpenlayersLayer(QgsPluginLayer):

    LAYER_TYPE = "openlayers"
    LAYER_PROPERTY = "ol_layer_type"
    MAX_ZOOM_LEVEL = 15
    SCALE_ON_MAX_ZOOM = 13540  # QGIS scale for 72 dpi

    def __init__(self, iface, olLayerTypeRegistry):
        QgsPluginLayer.__init__(self,
                                OpenlayersLayer.LAYER_TYPE,
                                "OpenLayers plugin layer")
        self.setValid(True)

        self.olLayerTypeRegistry = olLayerTypeRegistry
        self.layerType = None

        self.iface = iface
        # QtWebKit is not available in QGIS 4.x; olWebPage remains None
        self.olWebPage = None

    def readXml(self, node, context):
        # early read of custom properties
        self.readCustomProperties(node)

        # get layer type
        ol_layer_type = None
        ol_layer_type_name = self.customProperty(
            OpenlayersLayer.LAYER_PROPERTY, "")
        if ol_layer_type_name == "":
            ol_layer_type_name = node.toElement().attribute(TYPE_ATTRIBUTE, "")
        if ol_layer_type_name != "":
            ol_layer_type = self.olLayerTypeRegistry.getByName(
                ol_layer_type_name)
        else:
            # handle ol_layer_type idx stored in layer node
            # (OL plugin <= 1.1.2)
            ol_layer_type_idx = int(node.toElement().attribute(
                "ol_layer_type", "-1"))
            if ol_layer_type_idx != -1:
                ol_layer_type = self.olLayerTypeRegistry.getById(
                    ol_layer_type_idx)
            else:
                # Projects saved by 3.0.5 carry neither: recover the type
                # from the layer name the plugin gave the layer when adding it
                # ("Naver Street", "Kakao Street", ...) and, for Kakao, from
                # its CRS.
                ol_layer_type_name = self._guessTypeName(node)
                ol_layer_type = self.olLayerTypeRegistry.getByName(
                    ol_layer_type_name)
                if ol_layer_type is None and ol_layer_type_name != "":
                    for lt in self.olLayerTypeRegistry.types():
                        if lt.displayName == ol_layer_type_name:
                            ol_layer_type = lt
                            break

        if ol_layer_type is not None:
            self.setLayerType(ol_layer_type)
            return True

        if self._isKakaoNode(node, ol_layer_type_name):
            # Kakao layers of the 3.x versions cannot be opened as QGIS layers
            # (Kakao's terms; Kakao Maps is preview-window only).  Keep
            # the layer (valid, no layer type) so projectLoaded() can tell the
            # user; the stored ol_layer_type property is written back on save.
            self.layerType = None
            if not ol_layer_type_name.startswith(LEGACY_KAKAO_PREFIX):
                ol_layer_type_name = LEGACY_KAKAO_PREFIX + "(unknown)"
            self.setCustomProperty(OpenlayersLayer.LAYER_PROPERTY,
                                   ol_layer_type_name)
            QgsMessageLog.logMessage(
                "Kakao layer '%s' (%s) cannot be opened as a QGIS layer "
                "(Kakao terms); Kakao Maps is available in the preview window"
                % (self.name(), ol_layer_type_name or "type unknown"),
                "TMS for Korea", Qgis.MessageLevel.Warning)
            return True

        fallback = self.olLayerTypeRegistry.getByName("OSM Standard")
        if fallback is not None:
            self.setLayerType(fallback)
            msg = ("알 수 없거나 더 이상 지원하지 않는 레이어 종류 '%s' 는 "
                   "OpenStreetMap 으로 대체했습니다.") % ol_layer_type_name
            self.iface.messageBar().pushMessage("TMS for Korea", msg,
                                                level=Qgis.MessageLevel.Warning)
            QgsMessageLog.logMessage(msg, "TMS for Korea",
                                     Qgis.MessageLevel.Warning)
            return True

        # No matching layer type and no OSM fallback available -- mark invalid
        # so QGIS shows the layer as broken rather than crashing in projectLoaded.
        self.setValid(False)
        msg = ("레이어 '%s' 는 더 이상 지원하지 않는 종류('%s')입니다. "
               "'웹 > TMS for Korea' 메뉴에서 다시 추가해 주세요.") % (
                   self.name(), ol_layer_type_name)
        self.iface.messageBar().pushMessage("TMS for Korea", msg,
                                            level=Qgis.MessageLevel.Warning)
        QgsMessageLog.logMessage(msg, "TMS for Korea",
                                 Qgis.MessageLevel.Warning)
        return False

    @staticmethod
    def _guessTypeName(node):
        """Best guess of the layer type name of a 3.x plugin layer node."""
        element = node.toElement()
        name = element.firstChildElement("layername").text().strip()
        if name != "":
            return name
        return ""

    @staticmethod
    def _isKakaoNode(node, typeName):
        if typeName.startswith(LEGACY_KAKAO_PREFIX):
            return True
        element = node.toElement()
        authid = element.firstChildElement("srs").firstChildElement(
            "spatialrefsys").firstChildElement("authid").text().strip()
        return authid == LEGACY_KAKAO_EPSG

    def writeXml(self, node, doc, context):
        element = node.toElement()
        if self.layerType is not None:
            element.setAttribute(TYPE_ATTRIBUTE, self.layerType.layerTypeName)
        elif self.customProperty(OpenlayersLayer.LAYER_PROPERTY, "") != "":
            element.setAttribute(TYPE_ATTRIBUTE, self.customProperty(
                OpenlayersLayer.LAYER_PROPERTY, ""))
        # write plugin layer type to project
        # (essential to be read from project)
        element.setAttribute("type", "plugin")
        element.setAttribute("name", OpenlayersLayer.LAYER_TYPE)
        return True

    def setLayerType(self, layerType):
        qDebug(" setLayerType: %s" % layerType.layerTypeName)
        self.layerType = layerType
        self.setCustomProperty(OpenlayersLayer.LAYER_PROPERTY,
                               layerType.layerTypeName)
        coordRefSys = self.layerType.coordRefSys(None)  # FIXME
        self.setCrs(coordRefSys)
        
        # set layer's full extent, 2014-06-12 minpa lee
        ext = self.layerType.fullExtent
        self.setExtent(QgsRectangle(ext[0], ext[1], ext[2], ext[3]))

    def createMapRenderer(self, context):
        # The QtWebKit renderer is gone.  Returning None here crashes QGIS
        # while it draws a project that still contains one of these layers
        # (e.g. the Kakao placeholder), so hand back a renderer that draws
        # nothing.
        return _EmptyRenderer(self)
                                  
    def setTransformContext(self, transformContext):
        exta = 1
        
