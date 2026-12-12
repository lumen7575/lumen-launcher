"""Официальный вход Microsoft → Xbox Live → XSTS → Minecraft Services.

Используется OAuth 2.0 Device Authorization Grant: пользователь вводит короткий код на странице
microsoft.com/link в своём браузере. Лаунчер никогда не видит пароль.

Нужен Client ID приложения Azure (Microsoft Entra), у которого разрешены «public client flows»,
и которое одобрено Mojang для доступа к Minecraft API (https://aka.ms/mce-reviewappid).
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from ..core.errors import AuthError, HttpStatusError, NetworkError, OperationCancelled
from ..core.http import HttpClient
from ..i18n import t

log = logging.getLogger(__name__)

AUTHORITY = "https://login.microsoftonline.com/consumers/oauth2/v2.0"
DEVICE_CODE_URL = AUTHORITY + "/devicecode"
TOKEN_URL = AUTHORITY + "/token"
SCOPE = "XboxLive.signin offline_access"
XBL_URL = "https://user.auth.xboxlive.com/user/authenticate"
XSTS_URL = "https://xsts.auth.xboxlive.com/xsts/authorize"
MC_LOGIN_URL = "https://api.minecraftservices.com/authentication/login_with_xbox"
MC_PROFILE_URL = "https://api.minecraftservices.com/minecraft/profile"
MC_ENTITLEMENTS_URL = "https://api.minecraftservices.com/entitlements/mcstore"


def xsts_error_message(code: int) -> str:
    messages = {
        2148916227: t("Этот аккаунт заблокирован в Xbox."),
        2148916233: t("У аккаунта Microsoft нет профиля Xbox. Войдите один раз на xbox.com, чтобы создать "
                      "его, и повторите вход."),
        2148916235: t("Xbox Live недоступен в вашей стране или регионе."),
        2148916236: t("Аккаунту нужно подтверждение возраста. Войдите на xbox.com и подтвердите данные."),
        2148916237: t("Аккаунту нужно подтверждение возраста. Войдите на xbox.com и подтвердите данные."),
        2148916238: t("Это детский аккаунт: взрослый должен добавить его в семейную группу Microsoft "
                      "(account.microsoft.com/family)."),
        2148916262: t("Аккаунт должен пройти дополнительную проверку на xbox.com."),
    }
    return messages.get(code, t("Xbox Live отказал во входе (код {code}).", code=code))


@dataclass
class DeviceCode:
    user_code: str
    device_code: str
    verification_uri: str
    expires_at: float
    interval: int
    message: str


@dataclass
class MsaTokens:
    access_token: str
    refresh_token: str
    expires_at: float


@dataclass
class MinecraftSession:
    access_token: str
    expires_at: float
    uuid: str
    username: str
    skin_url: str | None
    owns_game: bool
    xuid: str
    refresh_token: str


class MicrosoftAuth:
    def __init__(self, http: HttpClient, client_id: str) -> None:
        if not client_id:
            raise AuthError(t("Не задан Client ID приложения Microsoft. Укажите его в «Настройки → Аккаунты»."))
        self.http = http
        self.client_id = client_id.strip()

    # ------------------------------------------------------------------ OAuth
    def start_device_flow(self) -> DeviceCode:
        resp = self.http.request("POST", DEVICE_CODE_URL, data={"client_id": self.client_id, "scope": SCOPE},
                                 ok_status=(200, 400, 401))
        data = resp.json()
        if resp.status_code != 200:
            raise AuthError(self._oauth_error(data))
        return DeviceCode(
            user_code=data["user_code"], device_code=data["device_code"],
            verification_uri=data.get("verification_uri", "https://www.microsoft.com/link"),
            expires_at=time.time() + int(data.get("expires_in", 900)), interval=int(data.get("interval", 5)),
            message=data.get("message", ""),
        )

    def poll_device_flow(self, code: DeviceCode, cancel: threading.Event | None = None) -> MsaTokens:
        interval = max(1, code.interval)
        while time.time() < code.expires_at:
            if cancel is not None and cancel.wait(interval):
                raise OperationCancelled(t("Вход отменён"))
            if cancel is None:
                time.sleep(interval)
            resp = self.http.request("POST", TOKEN_URL, data={
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                "client_id": self.client_id, "device_code": code.device_code,
            }, ok_status=(200, 400, 401), retries=2)
            data = resp.json()
            if resp.status_code == 200:
                return self._tokens(data)
            error = data.get("error", "")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            if error in ("authorization_declined", "access_denied"):
                raise AuthError(t("Вход отклонён на странице Microsoft"))
            if error == "expired_token":
                break
            raise AuthError(self._oauth_error(data))
        raise AuthError(t("Срок действия кода истёк — начните вход заново"))

    def refresh(self, refresh_token: str) -> MsaTokens:
        resp = self.http.request("POST", TOKEN_URL, data={
            "grant_type": "refresh_token", "client_id": self.client_id, "refresh_token": refresh_token,
            "scope": SCOPE,
        }, ok_status=(200, 400, 401), retries=2)
        data = resp.json()
        if resp.status_code != 200:
            raise AuthError(t("Сессия Microsoft истекла — войдите в аккаунт заново"), details=str(data))
        return self._tokens(data, fallback_refresh=refresh_token)

    @staticmethod
    def _tokens(data: dict[str, Any], fallback_refresh: str = "") -> MsaTokens:
        return MsaTokens(data["access_token"], data.get("refresh_token") or fallback_refresh,
                         time.time() + int(data.get("expires_in", 3600)))

    @staticmethod
    def _oauth_error(data: dict[str, Any]) -> str:
        error = data.get("error", "")
        desc = data.get("error_description", "")
        if error in ("unauthorized_client", "invalid_client") or "AADSTS700016" in desc or "AADSTS7000218" in desc:
            return t("Client ID не принят Microsoft. Проверьте, что приложение Azure существует, поддерживает "
                     "личные аккаунты Microsoft и в нём включены «public client flows».")
        return t("Ошибка входа Microsoft: {error}", error=(desc.splitlines()[0] if desc else error) or "?")

    # ------------------------------------------------------------------ Xbox / Minecraft
    def login_minecraft(self, tokens: MsaTokens) -> MinecraftSession:
        try:
            xbl = self.http.post_json(XBL_URL, {
                "Properties": {"AuthMethod": "RPS", "SiteName": "user.auth.xboxlive.com",
                               "RpsTicket": f"d={tokens.access_token}"},
                "RelyingParty": "http://auth.xboxlive.com", "TokenType": "JWT",
            }, headers={"Accept": "application/json"}, retries=2)
        except HttpStatusError as exc:
            raise AuthError(t("Xbox Live не принял вход (код {code})", code=exc.status), details=exc.body) from exc
        xbl_token = xbl["Token"]
        uhs = xbl["DisplayClaims"]["xui"][0]["uhs"]

        resp = self.http.request("POST", XSTS_URL, json={
            "Properties": {"SandboxId": "RETAIL", "UserTokens": [xbl_token]},
            "RelyingParty": "rp://api.minecraftservices.com/", "TokenType": "JWT",
        }, headers={"Accept": "application/json"}, ok_status=(200, 401), retries=2)
        xsts = resp.json() if resp.content else {}
        if resp.status_code == 401:
            raise AuthError(xsts_error_message(int(xsts.get("XErr", 0))))
        xsts_token = xsts["Token"]
        xui = xsts.get("DisplayClaims", {}).get("xui", [{}])[0]

        try:
            mc = self.http.post_json(MC_LOGIN_URL, {"identityToken": f"XBL3.0 x={uhs};{xsts_token}"}, retries=2)
        except HttpStatusError as exc:
            if exc.status == 403:
                raise AuthError(t("Mojang не разрешил этому Client ID доступ к Minecraft. Новые приложения Azure "
                                  "нужно один раз зарегистрировать по форме https://aka.ms/mce-reviewappid."),
                                details=exc.body) from exc
            if exc.status == 429:
                raise AuthError(t("Слишком много попыток входа. Подождите несколько минут.")) from exc
            raise AuthError(t("Сервис Minecraft отказал во входе (код {code})", code=exc.status),
                            details=exc.body) from exc
        access = mc["access_token"]
        expires_at = time.time() + int(mc.get("expires_in", 86400))
        session = MinecraftSession(access, expires_at, "", "", None, False, str(xui.get("xid", "")),
                                   tokens.refresh_token)
        self.fill_profile(session)
        return session

    def fill_profile(self, session: MinecraftSession) -> None:
        headers = {"Authorization": f"Bearer {session.access_token}"}
        resp = self.http.request("GET", MC_PROFILE_URL, headers=headers, ok_status=(200, 404), retries=2)
        if resp.status_code == 404:
            # Игра не куплена (или не создан профиль) — доступен только демо-режим
            session.owns_game = False
            session.username = session.username or "Player"
            return
        profile = resp.json()
        session.owns_game = True
        session.uuid = profile.get("id", "")
        session.username = profile.get("name", "")
        skins = profile.get("skins") or []
        active = next((s for s in skins if s.get("state") == "ACTIVE"), skins[0] if skins else None)
        session.skin_url = active.get("url") if active else None

    def check_profile(self, access_token: str) -> bool:
        """True — токен действителен (используется перед запуском)."""
        try:
            resp = self.http.request("GET", MC_PROFILE_URL, headers={"Authorization": f"Bearer {access_token}"},
                                     ok_status=(200, 401, 403, 404), retries=1)
        except NetworkError:
            raise
        return resp.status_code in (200, 404)
