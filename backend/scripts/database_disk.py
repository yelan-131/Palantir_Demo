"""Measure the mounted PostgreSQL data filesystem in a networkless sidecar."""
from datetime import datetime, timezone
import os
from pathlib import Path
import time

from pydantic import AwareDatetime, BaseModel, ConfigDict, NonNegativeInt

from app.services.operations_channel import ChannelError, channel


class Disk(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sampled_at: AwareDatetime
    total_bytes: NonNegativeInt
    used_bytes: NonNegativeInt
    available_bytes: NonNegativeInt


def read_disk(root):
    if not root:
        return None
    try:
        with channel(Path(root), 1) as link:
            sample = Disk.model_validate(link.read("report.json"))
        if (sample.used_bytes + sample.available_bytes <= sample.total_bytes
                and sample.total_bytes > 0
                and -30 <= (datetime.now(timezone.utc) - sample.sampled_at).total_seconds() <= 120):
            return sample
    except (ChannelError, ValueError):
        pass
    return None


def sample(mount, exchange):
    if not os.path.ismount(mount):
        raise RuntimeError("PGDATA volume not mounted")
    fs = os.statvfs(mount)
    disk = Disk(sampled_at=datetime.now(timezone.utc), total_bytes=fs.f_blocks * fs.f_frsize,
                used_bytes=(fs.f_blocks - fs.f_bfree) * fs.f_frsize,
                available_bytes=fs.f_bavail * fs.f_frsize)
    with channel(exchange, 1) as link:
        link.write("report.json", disk.model_dump(mode="json"))


if __name__ == "__main__":
    while True:
        try:
            sample(Path("/pgdata"), Path("/metrics"))
        except (OSError, RuntimeError):
            print("PGDATA measurement unavailable", flush=True)
        time.sleep(30)
