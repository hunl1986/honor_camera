"""华为 CAS 登录：按 iOS App 内 H5 的真实请求序列复刻。

为什么这么做（实测依据，来自 iOS 抓包）：
    真实客户端在一次密码登录里会依次发出
        authorize → getLoginWay → loginAuth.html → hwidConfig.js
        → getBaseSwitchInfo → getPageInfo → getCountryCallingCode
        → analysisHealth(operType=1000, 页面加载耗时上报)
        → dev(fp)  → chkRisk → analysisHealth(operType=20, event=PWDLOGIN_CLICK_SUBMIT)
        → remoteLogin(hwmeta)
    并且 reqClientType=90 / loginChannel=90000300、UA 是 iPhone、Cookie 里带一整套
    HW_id_*/HW_idts_*/HW_idn_*/HW_idvc_*/HW_viewts_* 设备身份。

    此前脚本只打了 dev/chkRisk/remoteLogin 三个包，跳过了事件上报，风控直接判成机器行为
    （chkRisk 返回 isNeedImageCode=1）。这里把整条链补齐，并用「随机生成一次、之后固定」
    的设备档案（fp / hwid / sid / UA）模拟一台真实设备。

注意：fp 由华为 jsAnalysis.js 生成，无法完全等价复刻；服务端对 fp 只做弱校验
（实测随机 base64 也能过 dev），所以这里生成结构相似（sNyz 前缀 + 标准 base64）的随机值。
"""

from __future__ import annotations

import base64
import json
import os
import random
import secrets
import time
import urllib.parse

import requests

from .const import (
    CAS,
    CLIENT_ID,
    CVERSION,
    LOGIN_CHANNEL,
    REDIRECT_URI,
    REQ_CLIENT_TYPE,
    SCOPE_WITH_OPENID,
)

CAS_HOST = "https://id1.cloud.huawei.com"
OAUTH_HOST = "https://oauth-login.cloud.huawei.com"
OAUTH1_HOST = "https://oauth-login1.cloud.huawei.com"
LOGIN_URL = f"{CAS_HOST}:443/CAS/portal/loginAuth.html"

# 与抓包一致的 iPhone Safari UA
IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148"
)


# ------------------------------------------------------------------ 设备档案
def new_device_profile() -> dict:
    """随机生成一台"iPhone"的身份档案，之后固定使用（换设备才重新生成）。"""
    model = random.choice(["iPhone15,2", "iPhone15,3", "iPhone16,1", "iPhone14,3"])
    screen = random.choice(["390x844", "393x852", "430x932", "428x926"])
    body = base64.b64encode(os.urandom(690)).decode()  # ≈920 字符，与真实 fp 同量级
    return {
        "fp": "sNyz" + body,
        "hwid": secrets.token_hex(16),          # 32 hex, HW_id_*
        "hwidn": secrets.token_hex(16),         # 32 hex, HW_idn_*
        "sid": secrets.token_hex(48),           # 96 hex, hwid_cas_sid / sid
        "idvc": str(random.randint(8, 14)),     # HW_idvc_*
        "ua": IPHONE_UA,
        "model": model,
        "screen": screen,
        "created": int(time.time()),
        "hwmeta": "",                           # 无法伪造，留空（实测仍可触发短信）
    }


# --------------------------------------------------------------- 编码工具
def _rand() -> str:
    return f"{random.random():.16f}"


def _q(v: str) -> str:
    return urllib.parse.quote(str(v), safe="")


class CasLogin:
    """一台"设备"上的 CAS 登录会话。"""

    def __init__(self, profile: dict | None = None) -> None:
        self.p = profile if profile else new_device_profile()
        self.s = requests.Session()
        self.s.headers.update(
            {
                "User-Agent": self.p["ua"],
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,"
                    "image/webp,image/apng,*/*;q=0.8"
                ),
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Accept-Encoding": "gzip, deflate, br",
                "interfaceVersion": "v2",
            }
        )
        self._seed_cookies()

        self.service = ""
        self.page_url = ""
        self.common: dict = {}
        self.masked = ""
        self.password = ""
        self.username = ""

    # ------------------------------------------------------------- cookies
    def _seed_cookies(self) -> None:
        p = self.p
        ms = str(int(time.time() * 1000))
        pairs = {
            "HW_id": p["hwid"],
            "HW_idts": ms,
            "HW_idn": p["hwidn"],
            "HW_idvc": p["idvc"],
            "HW_viewts": ms,
            "hwid_cas_sid": p["sid"],
            "sid": p["sid"],
            "cookieBannerOnOff": "true",
        }
        for domain, tag in (
            ("id1.cloud.huawei.com", "id1_cloud_huawei_com_id1_cloud_huawei_com"),
            ("oauth-login.cloud.huawei.com", "id1_cloud_huawei_com_oauth-login_cloud_huawei_com"),
        ):
            for name, value in pairs.items():
                self.s.cookies.set(f"{name}_{tag}", value, domain=domain, path="/")

    # ---------------------------------------------------------------- 基础
    def _cas_post(self, path: str, body: str, referer: str | None = None) -> dict:
        url = f"{CAS}/{path}"
        r = self.s.post(
            url,
            params={"reflushCode": _rand(), "cVersion": CVERSION},
            data=body,
            headers={
                "Origin": CAS_HOST,
                "Referer": referer or self.page_url,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            timeout=25,
        )
        try:
            return r.json()
        except ValueError:
            return {"_text": r.text[:300]}

    @staticmethod
    def _form(params: dict, double: tuple[str, ...] = ()) -> str:
        """拼表单体：所有值编码一次（与抓包一致；jsRemoteLogin 对 service 做白名单校验，多编一次会 10000001）。"""
        parts = []
        for k, v in params.items():
            if v is None:
                continue
            parts.append(f"{k}={_q(v)}")
        return "&".join(parts)

    # ------------------------------------------------------------ 第 1 步
    def start(self, username: str, password: str) -> str:
        """跑完整前置链并提交密码。返回脱敏手机号；无需验证码时直接返回空串。"""
        self.username, self.password = username, password
        s = self.s

        base = {
            "response_type": "token",
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "scope": SCOPE_WITH_OPENID,
        }
        auth_url = f"{OAUTH_HOST}/oauth2/v2/authorize?" + urllib.parse.urlencode(base)
        s.get(f"{OAUTH_HOST}/oauth2/v2/authorize", params=base, timeout=25)

        way = s.post(
            f"{OAUTH_HOST}/oauth2/ajax/getLoginWay",
            params={"reflushCode": _rand()},
            data=self._form(base),
            headers={
                "Origin": OAUTH_HOST,
                "Referer": auth_url,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            timeout=25,
        ).json()
        cas = (way.get("loginInteractInfo") or {}).get("cas") or {}
        sdk = cas.get("casJsSdkInfo")
        if sdk:
            cfg = json.loads(urllib.parse.unquote(sdk["hwidConfig"]).replace("&amp;", "&"))
            self.service = cfg["service"]
            login_url = cfg["loginUrl"]
            url_query = cfg.get("urlQurey") or cfg.get("urlQuery") or ""
            self.page_url = login_url + url_query
            s.get(self.page_url, timeout=25)
        else:
            # 已知设备走的是 CAS 直跳：GET casLoginRedirectUrl → 落到 loginAuth.html
            redirect = cas.get("casLoginRedirectUrl") or ""
            if not redirect:
                raise CasError(f"getLoginWay 返回异常：{str(way)[:200]}")
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(redirect).query)
            self.service = (qs.get("service") or [""])[0]
            login_url = (qs.get("loginUrl") or [LOGIN_URL])[0]
            r = s.get(redirect, timeout=25)
            self.page_url = r.url
        if not self.service:
            raise CasError("未能解析 service")

        # H5 首页 + 配置脚本 + 基础开关
        s.get(self.page_url, timeout=25)
        s.get(
            f"{CAS_HOST}/CAS/jsconfig/hwidConfig.js",
            params={"cVersion": "UP_CAS_6.26.4.100", "cas10292026": ""},
            timeout=25,
        )
        self._cas_post(
            "common/getBaseSwitchInfo",
            self._form({"themeName": "huawei", "lang": "zh-cn", "supportHarmonyTheme": "false"}),
        )

        info = self._cas_post(
            "login/getPageInfo",
            self._form(
                {
                    "reqClientType": REQ_CLIENT_TYPE,
                    "loginChannel": LOGIN_CHANNEL,
                    "clientID": CLIENT_ID,
                    "lang": "zh-cn",
                    "languageCode": "zh-cn",
                    "state": "null",
                    "regionCode": "cn",
                    "loginUrl": login_url,
                    "themeName": "huawei",
                    "service": self.service,
                    "validated": "true",
                    "pageName": "login",
                    "interfaceName": "login/getPageInfo",
                    "supportHarmonyTheme": "false",
                    "urlParam": urllib.parse.urlencode(
                        {
                            "reqClientType": REQ_CLIENT_TYPE,
                            "loginChannel": LOGIN_CHANNEL,
                            "regionCode": "cn",
                            "loginUrl": login_url,
                            "lang": "zh-cn",
                            "themeName": "huawei",
                            "clientID": CLIENT_ID,
                            "state": "null",
                            "service": self.service,
                            "validated": "true",
                        }
                    ),
                },
                double=("loginUrl", "service"),
            ),
        )
        if not info.get("pageToken"):
            raise CasError(f"getPageInfo 失败：{str(info)[:200]}")

        self.common = {
            "pageToken": info["pageToken"],
            "pageTokenKey": info["pageTokenKey"],
            "reqClientType": REQ_CLIENT_TYPE,
            "loginChannel": LOGIN_CHANNEL,
            "clientID": CLIENT_ID,
            "lang": "zh-cn",
            "languageCode": "zh-cn",
            "state": "null",
        }

        # 国家码 + 页面加载埋点
        self._cas_post(
            "getCountryCallingCode",
            self._form({**self.common, "singleSite": "false", "sceneType": "1"}),
        )
        self._cas_post(
            "analysisHealth",
            self._form(
                {
                    **self.common,
                    "operType": "1000",
                    "message": json.dumps(
                        {
                            "currentUri": "/CAS/portal/loginAuth.html",
                            "isOpenCookie": "true",
                            "isOpenPerformance": True,
                            "isSupportES6": True,
                            "dNSTake": "0",
                            "tCPTake": "0",
                            "reqRespTake": str(random.randint(40, 120)),
                            "totalTake": str(random.randint(380, 700)),
                            "whiteScreenTake": str(random.randint(300, 600)),
                            "resourceDataSize": random.randint(15000, 26000),
                            "domDisplayTake": str(random.randint(300, 420)),
                            "reqReadyTake": str(random.randint(400, 520)),
                            "currentLocaleTime": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "resources": [],
                            "isOpenStorage": "true",
                            "diskType": "available",
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    "illnessType": "0",
                }
            ),
        )

        # 设备上报
        self._cas_post(
            "dev",
            self._form({**self.common, "fp": self.p["fp"], "hwid_cas_sid": self.p["sid"]}),
        )

        risk = self._cas_post(
            "chkRisk",
            self._form(
                {
                    **self.common,
                    "userAccount": username,
                    "operType": "0",
                    "lowLogin": "",
                    "service": self.service,
                    "ext_clientInfo": "",
                },
                double=("service",),
            ),
        )
        if risk.get("isNeedImageCode"):
            raise CaptchaRequired("华为风控要求图形验证码")
        if risk.get("isSuccess") != 1:
            raise RuntimeError(f"chkRisk 异常：{str(risk)[:200]}")

        # 点击提交埋点
        self._cas_post(
            "analysisHealth",
            self._form(
                {**self.common, "operType": "20", "event": "PWDLOGIN_CLICK_SUBMIT"}
            ),
        )

        res = self._cas_post(
            "remoteLogin",
            self._form(
                {
                    **self.common,
                    "loginUrl": login_url,
                    "service": self.service,
                    "quickAuth": "false",
                    "isThirdBind": "0",
                    "hwmeta": self.p.get("hwmeta", ""),
                    "lowLogin": "false",
                    "userAccount": username,
                    "password": password,
                },
                double=("loginUrl", "service"),
            ),
        )

        if res.get("isSuccess") == 1:
            self._login_res = res
            return ""

        if str(res.get("errorCode")) != "10002080":
            raise AuthFailed(f"密码校验失败（errorCode={res.get('errorCode')}）")

        self.masked = f"{username[:3]}******{username[-2:]}"
        try:
            self.masked = json.loads(res["errorDesc"])["authCodeSentList"][0]["name"]
        except Exception:  # noqa: BLE001
            pass

        sms = self._cas_post(
            "getSMSCodeV3",
            self._form(
                {
                    **self.common,
                    "userAccount": username,
                    "accountType": "2",
                    "mobilePhone": self.masked,
                    "operType": "8",
                    "smsReqType": "6",
                    "siteID": "1",
                }
            ),
        )
        if sms.get("isSuccess") != 1:
            raise CasError(f"短信下发失败：{str(sms)[:200]}")
        return self.masked

    # ------------------------------------------------------------ 第 2 步
    def verify(self, code: str) -> str:
        """提交短信验证码 → 信任浏览器 → 返回华为 access_token。"""
        res = self._cas_post(
            "remoteLogin",
            self._form(
                {
                    **self.common,
                    "loginUrl": LOGIN_URL,
                    "service": self.service,
                    "quickAuth": "false",
                    "isThirdBind": "0",
                    "hwmeta": self.p.get("hwmeta", ""),
                    "lowLogin": "false",
                    "userAccount": self.username,
                    "password": self.password,
                    "twoStepVerifyCode": code,
                    "verifyAccountType": "2",
                    "verifyUserAccount": self.masked,
                    "opType": "1",
                },
                double=("loginUrl", "service"),
            ),
        )
        if res.get("isSuccess") != 1:
            raise AuthFailed(f"验证码校验失败（errorCode={res.get('errorCode')}）")

        self._cas_post(
            "updateTrustBrowser",
            self._form(
                {
                    **self.common,
                    "userAccount": self.username,
                    "operType": "1",
                    "trustBrowser": "1",
                }
            ),
        )
        return self._exchange_token(res)

    # -------------------------------------------------- 受信任设备的静默登录
    def silent_login(self) -> str:
        """会话已认证（CASTGC 已下发）时，重新申请一个属于本 App 的 ticket 并换 token。

        受信任设备走 remoteLogin 会直接成功，但 CAS 的 callbackURL 指向账号中心，
        那张 ticket 不属于本 App。这里用同一会话重新取 flowID → getPageInfo
        → jsRemoteLogin，拿到绑定本 App service 的 ticket。
        """
        s = self.s
        base = {
            "response_type": "token",
            "client_id": CLIENT_ID,
            "redirect_uri": REDIRECT_URI,
            "scope": SCOPE_WITH_OPENID,
        }
        auth_url = f"{OAUTH_HOST}/oauth2/v2/authorize?" + urllib.parse.urlencode(base)
        s.get(f"{OAUTH_HOST}/oauth2/v2/authorize", params=base, timeout=25)
        way = s.post(
            f"{OAUTH_HOST}/oauth2/ajax/getLoginWay",
            params={"reflushCode": _rand()},
            data=self._form(base),
            headers={
                "Origin": OAUTH_HOST,
                "Referer": auth_url,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            timeout=25,
        ).json()
        cas = (way.get("loginInteractInfo") or {}).get("cas") or {}
        sdk = cas.get("casJsSdkInfo")
        if sdk:
            cfg = json.loads(urllib.parse.unquote(sdk["hwidConfig"]).replace("&amp;", "&"))
            service = cfg["service"]
            login_url = cfg["loginUrl"]
            page_url = login_url + (cfg.get("urlQurey") or cfg.get("urlQuery") or "")
        else:
            redirect = cas.get("casLoginRedirectUrl") or ""
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(redirect).query)
            service = (qs.get("service") or [""])[0]
            login_url = (qs.get("loginUrl") or [LOGIN_URL])[0]
            page_url = redirect
        if not service:
            raise CasError("静默登录：未能解析 service")

        s.get(page_url, timeout=25)
        info = self._cas_post(
            "login/getPageInfo",
            self._form(
                {
                    "reqClientType": REQ_CLIENT_TYPE,
                    "loginChannel": LOGIN_CHANNEL,
                    "clientID": CLIENT_ID,
                    "lang": "zh-cn",
                    "languageCode": "zh-cn",
                    "state": "null",
                    "regionCode": "cn",
                    "loginUrl": login_url,
                    "themeName": "huawei",
                    "service": service,
                    "validated": "true",
                    "pageName": "login",
                    "interfaceName": "login/getPageInfo",
                    "supportHarmonyTheme": "false",
                    "urlParam": urllib.parse.urlencode(
                        {
                            "reqClientType": REQ_CLIENT_TYPE,
                            "loginChannel": LOGIN_CHANNEL,
                            "regionCode": "cn",
                            "loginUrl": login_url,
                            "lang": "zh-cn",
                            "themeName": "huawei",
                            "clientID": CLIENT_ID,
                            "state": "null",
                            "service": service,
                            "validated": "true",
                        }
                    ),
                },
                double=("loginUrl", "service"),
            ),
        )
        if not info.get("pageToken"):
            raise CasError(f"静默登录 getPageInfo 失败：{str(info)[:160]}")

        common = {
            "pageToken": info["pageToken"],
            "pageTokenKey": info["pageTokenKey"],
            "reqClientType": REQ_CLIENT_TYPE,
            "loginChannel": LOGIN_CHANNEL,
            "clientID": CLIENT_ID,
            "lang": "zh-cn",
            "languageCode": "zh-cn",
            "state": "null",
            "localStorageID": self.p.get("lsid", ""),
        }
        self.common = common
        self.service = service
        jr = self._cas_post(
            "jsRemoteLogin",
            self._form(
                {
                    **common,
                    "service": service,
                    "loginUrl": login_url,
                    "themeName": "huawei",
                    "regionCode": "cn",
                    "jsSiteID": "1",
                    "notAuthTypeRemoteLogin": "true",
                },
                double=("loginUrl", "service"),
            ),
        )
        if jr.get("isSuccess") != 1:
            raise CasError(f"静默登录 jsRemoteLogin 失败：{str(jr)[:200]}")
        return self._exchange_token(jr)

    # ------------------------------------------------ ticket → access_token
    def _exchange_token(self, login_res: dict) -> str:
        callback = login_res.get("callbackURL") or ""
        ticket = urllib.parse.parse_qs(urllib.parse.urlparse(callback).query).get("ticket", [""])[0]
        if not ticket:
            raise CasError("登录回调中没有 ticket")

        s = self.s
        # 先访问 loginCallback：CAS 会把新 ticket 拼在重定向 URL 上，
        # 必须用这个新 ticket（旧的会被 CAS 作废，报 sub_error=20132 invalid ticket）
        page = s.get(
            self.service,
            timeout=25,
            headers={
                "Origin": OAUTH1_HOST,
                "Referer": f"{CAS_HOST}/CAS/portal/loginAuth.html",
                "Accept": "text/html,*/*",
            },
        )
        raw_q = urllib.parse.urlparse(page.url).query
        if "ticket=" not in raw_q:
            raw_q = urllib.parse.urlparse(self.service).query
            raw_q += f"&ticket={_q(ticket)}"
        body = f"{raw_q}&siteID=1&countryCode=CN"
        js = s.post(
            f"{OAUTH1_HOST}/oauth2/ajax/login",
            params={"reflushCode": _rand(), "display": "page"},
            headers={
                "Origin": OAUTH1_HOST,
                "Referer": f"{OAUTH1_HOST}/oauth2/v2/loginCallback",
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            },
            data=body,
            timeout=25,
        ).json()

        frag = urllib.parse.parse_qs((js.get("code") or "").split("#", 1)[-1])
        token = frag.get("access_token", [""])[0]
        expires = int(frag.get("expires_in", ["3600"])[0] or 3600)
        if not token:
            raise CasError(f"未取得华为 access_token：{str(js)[:200]}")
        self.expires_in = expires
        return token


class CasError(Exception):
    """CAS 流程异常。"""


class AuthFailed(CasError):
    """账号密码 / 验证码错误。"""


class CaptchaRequired(CasError):
    """风控要求图形验证码。"""

