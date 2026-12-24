"""Tell Frigate that a camera noticed motion, before its clip is available."""

import json
import logging
import urllib.request

logger = logging.getLogger(__name__)


def send_motion_alert(frigate_url: str, camera: str) -> None:
    request = urllib.request.Request(
        f"{frigate_url}/api/events/{camera}/motion/create",
        data=json.dumps({"duration": 30}).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=10):
            pass
    except OSError as error:
        logger.warning("%s: could not send the motion alert: %s", camera, error)
