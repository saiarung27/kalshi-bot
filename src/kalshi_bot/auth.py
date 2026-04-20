from __future__ import annotations

import base64
import time
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from kalshi_bot.config import settings


@dataclass(slots=True)
class SignedHeaders:
    key_id: str
    signature: str
    timestamp_ms: str

    def as_dict(self) -> dict[str, str]:
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-SIGNATURE": self.signature,
            "KALSHI-ACCESS-TIMESTAMP": self.timestamp_ms,
        }


class KalshiRequestSigner:
    def __init__(self, api_key_id: str | None = None, private_key_path: str | None = None):
        self.api_key_id = api_key_id or settings.kalshi_api_key_id
        self.private_key_path = private_key_path or settings.kalshi_private_key_path
        self._private_key = self._load_private_key() if self.api_key_id and self.private_key_path else None

    def configured(self) -> bool:
        return bool(self.api_key_id and self._private_key is not None)

    def _load_private_key(self):
        with open(self.private_key_path, "rb") as fh:
            return serialization.load_pem_private_key(fh.read(), password=None)

    def sign(self, method: str, path: str, timestamp_ms: str | None = None) -> SignedHeaders:
        if not self.configured():
            raise RuntimeError("Kalshi signer is not configured")

        clean_path = path.split("?", 1)[0]
        timestamp_ms = timestamp_ms or str(int(time.time() * 1000))
        message = f"{timestamp_ms}{method.upper()}{clean_path}".encode("utf-8")
        signature = self._private_key.sign(
            message,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )
        encoded = base64.b64encode(signature).decode("ascii")
        return SignedHeaders(
            key_id=self.api_key_id,
            signature=encoded,
            timestamp_ms=timestamp_ms,
        )

