"""Bootstrap dedicated control and cold volumes. Never overwrite an existing policy."""
import argparse
import os
from pathlib import Path
import stat

from app.services.operations_channel import channel
from scripts.retention_policy import Policy


def initialise(root, tenant, *, has_cold_data=False):
    default = Policy(1, tenant, False, 3, 36, 2, ())
    directory = root / f"tenant-{tenant}"
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        pass
    else:
        directory.chmod(0o2770)
    with channel(root, tenant) as link:
        data = link.read("policy.json")
        if data is None:
            if has_cold_data or any(directory.iterdir()):
                raise ValueError("Restore the previous policy first")
            # A stopped bootstrap may have created only the directory.
            if directory.stat().st_uid == os.geteuid():
                directory.chmod(0o2770)
            link.write("policy.json", vars(default))
        elif Policy(**data).tenant_id != tenant:
            raise ValueError("Tenant mismatch")


def initialise_volumes(root, cold, tenant, worker_uid):
    if root.samefile(cold) or worker_uid <= 0 or os.getegid() == 0:
        raise ValueError("Separate volumes and a non-root worker are required")
    # This deployment dedicates the whole control volume to exactly one tenant.
    if any(item.name != f"tenant-{tenant}" for item in root.iterdir()):
        raise ValueError("Unexpected contents in the control volume")
    private = cold / "private"
    private.mkdir(mode=0o700, exist_ok=True)
    info = private.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("Invalid cold directory")
    if info.st_uid != worker_uid:
        if info.st_uid != 0 or any(private.iterdir()):
            raise ValueError("Cannot change ownership of existing cold data")
        os.chown(private, worker_uid, os.getegid(), follow_symlinks=False)
    has_cold_data = any(private.iterdir()) or any(item != private for item in cold.iterdir())
    initialise(root, tenant, has_cold_data=has_cold_data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tenant", type=int)
    parser.add_argument("worker_uid", type=int)
    args = parser.parse_args()
    try:
        initialise_volumes(Path("/operations"), Path("/cold"), args.tenant, args.worker_uid)
    except Exception:
        raise SystemExit("Check the two private volumes, worker identity and existing policy") from None
