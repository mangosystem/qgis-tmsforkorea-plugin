# -*- coding: utf-8 -*-
"""
Dialogs of the key settings: the Kakao key + port dialog and the result box of
the connection test (shared with Azure).
"""
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (QApplication, QDialog, QDialogButtonBox,
                                 QFormLayout, QLabel, QLineEdit, QMessageBox,
                                 QPushButton, QSpinBox, QVBoxLayout)

from . import api_keys, kakao_map, key_check

KAKAO_CONSOLE_URL = "https://developers.kakao.com/console/app"
AZURE_SIGNUP_URL = "https://azure.microsoft.com/products/azure-maps"


def origin(port):
    return "http://localhost:%d" % port


def clearConfirmText(provider):
    return "저장된 키를 지울까요? 지우면 %s를 쓸 수 없습니다." % api_keys.SERVICE_NAME[provider]


class _KeyDialog(QDialog):
    """Common part of the key dialogs: a "키 지우기" button.

    The button is enabled only while a key is stored.  Pressing it asks for
    confirmation; on "yes" the dialog closes as accepted with
    ``clearRequested`` set and the caller removes the key.  On "no" nothing
    changes and the dialog stays open.
    """
    provider = None

    def _initClear(self, storedKey, buttons):
        self.clearRequested = False
        self.btnClear = QPushButton("키 지우기")
        self.btnClear.setEnabled(bool((storedKey or "").strip()))
        self.btnClear.setToolTip("저장된 키를 삭제합니다." if self.btnClear.isEnabled()
                                 else "저장된 키가 없습니다.")
        buttons.addButton(self.btnClear, QDialogButtonBox.ButtonRole.ActionRole)
        self.btnClear.clicked.connect(self._clearClicked)

    def clearConfirmBox(self):
        box = QMessageBox(QMessageBox.Icon.Question, "키 지우기",
                          clearConfirmText(self.provider),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.button(QMessageBox.StandardButton.Yes).setText("키 지우기")
        box.button(QMessageBox.StandardButton.No).setText("취소")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box

    def _execBox(self, box):
        """Seam for tests: run the confirmation; True when confirmed."""
        return box.exec() == QMessageBox.StandardButton.Yes

    def _clearClicked(self, *args):
        if self._execBox(self.clearConfirmBox()):
            self.clearRequested = True
            self.accept()


class KakaoKeyDialog(_KeyDialog):
    """JavaScript key + local port.  Empty key and OK = delete the key."""
    provider = api_keys.KAKAO

    def __init__(self, parent, key, port):
        QDialog.__init__(self, parent)
        self.setWindowTitle("카카오 지도 — JavaScript 키 설정")
        info = QLabel(
            "<b>카카오 지도는 미리보기 전용입니다.</b> " + kakao_map.PREVIEW_ONLY_TIP + ".<br><br>"
            "사용자 본인의 <b>JavaScript 키</b>가 필요합니다.<br><br>"
            "1. <a href=\"%s\">카카오 개발자 콘솔</a>에서 앱을 만들고 "
            "<b>플랫폼 키 &gt; JavaScript 키</b>를 복사합니다.<br>"
            "2. <b>제품 설정 &gt; 카카오맵 &gt; 사용 설정</b>을 ON 으로 바꿉니다.<br>"
            "3. JavaScript 키의 <b>JavaScript SDK 도메인</b>에 아래 「등록할 도메인」 값을 "
            "추가합니다(포트까지 같아야 합니다).<br><br>"
            "키를 비우고 확인을 누르면 저장된 키가 삭제됩니다." % KAKAO_CONSOLE_URL)
        info.setWordWrap(True)
        info.setOpenExternalLinks(True)
        self.edKey = QLineEdit(key)
        self.edKey.setPlaceholderText("JavaScript 키 (32자)")
        self.spPort = QSpinBox()
        self.spPort.setRange(1024, 65535)
        self.spPort.setValue(port)
        self.lbDomain = QLabel()
        self.lbDomain.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.btnCopy = QPushButton("등록할 도메인 값 복사")
        self.btnCopy.clicked.connect(self.copyDomain)
        self.spPort.valueChanged.connect(self._updateDomain)
        self._updateDomain()
        form = QFormLayout()
        form.addRow("JavaScript 키", self.edKey)
        form.addRow("임시 서버 포트", self.spPort)
        form.addRow("등록할 도메인", self.lbDomain)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        self._initClear(key, buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(info)
        lay.addLayout(form)
        lay.addWidget(self.btnCopy)
        lay.addWidget(buttons)
        self.setMinimumWidth(480)

    def _updateDomain(self, *args):
        self.lbDomain.setText(origin(self.spPort.value()))

    def copyDomain(self):
        QApplication.clipboard().setText(origin(self.spPort.value()))

    def keyText(self):
        return self.edKey.text().strip()

    def port(self):
        return self.spPort.value()


class AzureKeyDialog(_KeyDialog):
    """Azure Maps subscription key.  Empty key and OK = delete the key."""
    provider = api_keys.AZURE

    def __init__(self, parent, key):
        QDialog.__init__(self, parent)
        self.setWindowTitle("Azure 지도 — 구독 키 설정")
        info = QLabel(
            "Azure Maps 구독 키(subscription key)를 입력하세요.<br>"
            "무료 S0 등급 가입: <a href=\"%s\">%s</a><br><br>"
            "비워두고 확인을 누르면 저장된 키가 삭제됩니다." % (AZURE_SIGNUP_URL, AZURE_SIGNUP_URL))
        info.setWordWrap(True)
        info.setOpenExternalLinks(True)
        self.edKey = QLineEdit(key)
        self.edKey.setPlaceholderText("구독 키")
        form = QFormLayout()
        form.addRow("구독 키", self.edKey)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        self._initClear(key, buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(info)
        lay.addLayout(form)
        lay.addWidget(buttons)
        self.setMinimumWidth(440)

    def keyText(self):
        return self.edKey.text().strip()


def resultBox(parent, title, text, copyValue=None):
    """Message box of a connection test; with *copyValue* a button copies it."""
    icon = QMessageBox.Icon.Information
    box = QMessageBox(icon, title, text, QMessageBox.StandardButton.Ok, parent)
    box.copyButton = None
    if copyValue:
        btn = box.addButton("등록할 도메인 값(%s) 복사" % copyValue,
                            QMessageBox.ButtonRole.ActionRole)
        btn.clicked.connect(lambda: QApplication.clipboard().setText(copyValue))
        box.copyButton = btn
    return box


def kakaoResultText(res, port, hadKey=True):
    dom = origin(port)
    if res.kind == key_check.OK:
        head = "연결 시험에 성공했습니다. 키 상태: 정상."
        tail = ("카카오 지도는 「카카오 지도 미리보기 열기」 또는 미리보기 창의 지도 목록에서 "
                "선택해 보세요. 미리보기 창에서만 표시됩니다.")
        return head + "\n\n" + tail + "\n\n등록된 도메인: " + dom
    if res.kind == key_check.AUTH:
        head = "키는 저장했지만 연결 시험에 실패했습니다. 키 상태: 확인 필요."
    else:
        head = "키는 저장했지만 연결 시험을 마치지 못했습니다(키 상태는 바꾸지 않았습니다)."
    guide = ("\n\n카카오 개발자 콘솔에서 확인할 것\n"
             "  1. 제품 설정 > 카카오맵 > 사용 설정 ON\n"
             "  2. JavaScript 키 > JavaScript SDK 도메인에 %s 등록\n"
             "(키·도메인을 고친 뒤 이 설정을 다시 열어 확인을 누르면 다시 시험합니다.)" % dom)
    return head + "\n\n" + res.message + guide


def azureResultText(res):
    if res.kind == key_check.OK:
        return "연결 시험에 성공했습니다(타일 1장 요청). 키 상태: 정상."
    if res.kind == key_check.AUTH:
        return ("키는 저장했지만 연결 시험에 실패했습니다. 키 상태: 확인 필요.\n\n" + res.message)
    return ("키는 저장했지만 연결 시험을 마치지 못했습니다(키 상태는 바꾸지 않았습니다).\n\n"
            + res.message)
