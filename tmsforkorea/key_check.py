# -*- coding: utf-8 -*-
"""
Connection tests ("연결 시험") for the user supplied API keys.

Kakao: the JavaScript SDK loader URL is requested once with the Referer the
       embedded preview page will use (the registered web domain, e.g.
       http://localhost:18765).  Kakao answers 200 for a usable key, otherwise
       a JSON body whose message tells what is wrong.
Azure: one tile (zoom 0) is requested.

A result is classified into
    ok       key and registration are fine
    auth     the provider refused the key  -> the key state becomes "확인 필요"
    network  no answer / timeout / 429 / 5xx -> state unchanged (shown only)
    other    anything unexpected (HTTP 400 ...) -> state unchanged

Requests go through QgsBlockingNetworkRequest, so the QGIS proxy and SSL
settings apply.  Nothing here ever writes a key to a log.
"""
import json
import threading

from qgis.PyQt.QtCore import QEventLoop, QObject, QTimer, pyqtSignal
from qgis.PyQt.QtNetwork import QNetworkRequest
from qgis.core import QgsBlockingNetworkRequest

KAKAO_SDK_URL = "https://dapi.kakao.com/v2/maps/sdk.js"
AZURE_TILE_URL = ("https://atlas.microsoft.com/map/tile?api-version=2024-04-01"
                  "&tilesetId=microsoft.base.road&zoom=0&x=0&y=0")
TIMEOUT_MS = 10000

OK = "ok"
AUTH = "auth"
NETWORK = "network"
OTHER = "other"

# reason codes (stored in settings, shown through MESSAGES)
R_INVALID_KEY = "invalid_key"
R_DOMAIN = "domain"
R_SERVICE_OFF = "service_off"
R_AUTH = "auth"
R_NETWORK = "network"
R_OTHER = "other"


class Result:
    def __init__(self, kind, reason="", http=None, detail=""):
        self.kind = kind
        self.reason = reason
        self.http = http
        self.detail = detail            # provider message, key already removed
        self.message = ""               # Korean text for the user (not ok)

    @property
    def ok(self):
        return self.kind == OK

    def __repr__(self):
        return "Result(%s, %s, http=%s)" % (self.kind, self.reason, self.http)


def kakaoMessage(reason, domain):
    return {
        R_INVALID_KEY:
            "JavaScript 키가 올바르지 않습니다(카카오가 이 키를 찾지 못했습니다). "
            "카카오 개발자 콘솔 > 내 애플리케이션 > 플랫폼 키 > JavaScript 키를 "
            "다시 확인해 주세요.",
        R_DOMAIN:
            "이 키에 웹 도메인이 등록되어 있지 않습니다. 카카오 개발자 콘솔 > "
            "플랫폼 키 > JavaScript 키 > JavaScript SDK 도메인에 %s 를 추가해 "
            "주세요(포트 번호까지 같아야 합니다)." % domain,
        R_SERVICE_OFF:
            "이 앱의 카카오맵 서비스가 꺼져 있습니다. 카카오 개발자 콘솔 > "
            "제품 설정 > 카카오맵 > 「사용 설정」 을 ON 으로 바꿔 주세요.",
        R_AUTH:
            "카카오가 이 키의 사용을 거부했습니다. 키와 앱 설정을 확인해 주세요.",
        R_NETWORK:
            "카카오 서버에 연결하지 못했습니다(인터넷 연결·프록시·시간 초과 등). "
            "키 상태는 바꾸지 않았습니다. 잠시 후 다시 시도해 주세요.",
        R_OTHER:
            "카카오 서버의 응답을 해석하지 못했습니다. 키 상태는 바꾸지 않았습니다.",
    }.get(reason, "")


def azureMessage(reason):
    return {
        R_AUTH:
            "Azure Maps 가 이 구독 키를 거부했습니다(HTTP 401/403). Azure 포털에서 "
            "키와 계정 상태를 확인해 주세요.",
        R_NETWORK:
            "Azure Maps 서버에 연결하지 못했습니다(인터넷 연결·프록시·시간 초과·"
            "요청 한도 등). 키 상태는 바꾸지 않았습니다.",
        R_OTHER:
            "Azure Maps 서버의 응답을 해석하지 못했습니다. 키 상태는 바꾸지 않았습니다.",
    }.get(reason, "")


def _scrub(text, key):
    return text.replace(key, key[:4] + "****") if key else text


# ----------------------------------------------------------- fetching
def fetch(url, referer=None, timeout_ms=TIMEOUT_MS):
    """Blocking GET (thread safe).  Returns (http_status or None, body bytes).

    http_status None means no HTTP answer at all (connection error/timeout).
    """
    req = QNetworkRequest(_qurl(url))
    if referer:
        req.setRawHeader(b"Referer", referer.encode("utf-8"))
    if hasattr(req, "setTransferTimeout"):
        req.setTransferTimeout(timeout_ms)
    blocking = QgsBlockingNetworkRequest()
    blocking.get(req, True)
    reply = blocking.reply()
    status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
    body = bytes(reply.content())
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    return status, body


def _qurl(url):
    from qgis.PyQt.QtCore import QUrl
    return QUrl(url)


# ------------------------------------------------------ classification
def classifyKakao(status, body):
    if status == 200:
        return Result(OK, http=200)
    text = ""
    if body:
        try:
            msg = json.loads(body.decode("utf-8", "replace")).get("message", "")
            text = msg if isinstance(msg, str) else ""
        except (ValueError, AttributeError):
            text = body.decode("utf-8", "replace")[:200]
    low = text.lower()
    if status == 401:
        if "domain mismatched" in low:
            return Result(AUTH, R_DOMAIN, status, text)
        if "does not exist" in low:
            return Result(AUTH, R_INVALID_KEY, status, text)
        return Result(AUTH, R_AUTH, status, text)
    if status == 403:
        if "disabled" in low:
            return Result(AUTH, R_SERVICE_OFF, status, text)
        return Result(AUTH, R_AUTH, status, text)
    if status is None or status == 429 or status >= 500 or status == 408:
        return Result(NETWORK, R_NETWORK, status, text)
    return Result(OTHER, R_OTHER, status, text)


def classifyAzure(status, body):
    if status is not None and 200 <= status < 300:
        return Result(OK, http=status)
    if status in (401, 403):
        return Result(AUTH, R_AUTH, status)
    if status is None or status == 429 or status >= 500 or status == 408:
        return Result(NETWORK, R_NETWORK, status)
    return Result(OTHER, R_OTHER, status)


def kakaoCheckUrl(key):
    return "%s?appkey=%s&autoload=false" % (KAKAO_SDK_URL, key)


def checkKakao(key, origin):
    """origin like http://localhost:18765 (no trailing slash)."""
    status, body = fetch(kakaoCheckUrl(key), referer=origin + "/")
    res = classifyKakao(status, body)
    res.detail = _scrub(res.detail, key)
    res.message = "" if res.ok else kakaoMessage(res.reason, origin)
    return res


def checkAzure(key):
    status, body = fetch(AZURE_TILE_URL + "&subscription-key=" + key)
    res = classifyAzure(status, body)
    res.message = "" if res.ok else azureMessage(res.reason)
    return res


# ------------------------------------------------------------- async
class AsyncCheck(QObject):
    """Runs *func* in a worker thread; ``done`` is delivered in the thread
    this object lives in (the GUI thread)."""
    done = pyqtSignal(object)

    def __init__(self, func, parent=None):
        QObject.__init__(self, parent)
        self._func = func
        self.result = None
        self.finished = False

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self):
        try:
            res = self._func()
        except Exception as exc:          # never lose the verdict
            res = Result(NETWORK, R_NETWORK, None, str(exc))
        self.done.emit(res)


def runAsync(func, callback):
    """Start *func* in a thread, call callback(result) in the GUI thread.
    Returns the handle (keep a reference until the callback ran)."""
    job = AsyncCheck(func)

    def _done(res):
        job.result = res
        job.finished = True
        callback(res)
    job.done.connect(_done)
    return job.start()


def runBlockingUi(func, timeout_ms=TIMEOUT_MS + 5000):
    """Run *func* in a thread and wait for it with a local event loop (the UI
    stays responsive).  Returns the result, or a network Result on timeout."""
    loop = QEventLoop()
    box = []
    job = runAsync(func, lambda r: (box.append(r), loop.quit()))
    QTimer.singleShot(timeout_ms, loop.quit)
    loop.exec()
    if box:
        return box[0]
    return Result(NETWORK, R_NETWORK, None, "timeout")
