"""Account renewal worker with explicit result signals."""

import logging
from PySide6.QtCore import QThread, Signal
from bilibili_api import sync
from bilibili_api.exceptions import CredentialNoBiliJctException
from app.core.bili_credential import build_credential, normalize_credential_data, credential_to_dict


class CredentialRefreshWorker(QThread):
    refreshed = Signal(dict)
    failed = Signal(str)
    skipped = Signal(str)

    def __init__(self, credential_data, sessionData):
        super().__init__()
        self.credential_data = normalize_credential_data(credential_data, sessdata=sessionData)
        self.sessionData = sessionData

    def run(self):
        credential = build_credential(self.credential_data, sessdata=self.sessionData)
        if credential is None:
            self.failed.emit("凭据无效，无法刷新")
            return
        try:
            if sync(credential.check_refresh()):
                sync(credential.refresh())
                self.refreshed.emit(credential_to_dict(credential))
        except CredentialNoBiliJctException:
            # 旧凭据缺 bili_jct 无法续期：不是登录失效，观看/关注列表等读操作不受影响，
            # 重新扫码登录可补齐 bili_jct（login.py 已从 Set-Cookie 捕获完整凭据）。
            self.skipped.emit("凭据缺少 bili_jct，本次跳过续期（不影响观看与关注列表等读操作）")
        except Exception as e:
            logging.exception("[LOGIN] 验证登录异常")
            self.failed.emit(str(e))
