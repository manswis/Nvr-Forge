"""Safe CLI harness to verify TrueCloud login_v2 + list_v3 camera discovery live.

Usage:
    TC_USER=<email_or_phone> TC_PASS=<account_pw> python3 -m spike.truecloud_discover
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys

from app.domain.errors import NvrError
from app.services.truecloud_auth import TrueCloudImporter


async def _run() -> int:  # pragma: no cover
    account = os.environ.get("TC_USER", "")
    password = os.environ.get("TC_PASS", "")
    if not account or not password:
        sys.stderr.write("Set TC_USER and TC_PASS environment variables first.\n")
        return 2

    importer = TrueCloudImporter()
    try:
        cameras = await importer.discover_cameras(account=account, password=password)
    except NvrError as exc:
        sys.stderr.write(f"[truecloud] discovery failed: {exc}\n")
        return 1

    redacted = [
        {
            "esee_id": cam.esee_id,
            "numeric_id": cam.numeric_id,
            "nickname": cam.nickname,
            "device_user": cam.device_user,
            "pw_len": len(cam.device_password),
            "pw_sha256_8": hashlib.sha256(cam.device_password.encode("utf-8")).hexdigest()[:8],
            "channel_count": cam.channel_count,
            "device_type": cam.device_type,
            "status": cam.status,
            "monopoly": cam.monopoly,
        }
        for cam in cameras
    ]
    sys.stdout.write(json.dumps({"count": len(redacted), "cameras": redacted}, indent=2) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(asyncio.run(_run()))
