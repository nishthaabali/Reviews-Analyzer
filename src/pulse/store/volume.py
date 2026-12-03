"""The volume guard (deployment-plan §3.4, R5).

On Railway the only persistent disk is the volume mounted at ``/data``; anything written
elsewhere is wiped on the next deploy. With ``storage.require_mount`` set
(``PULSE_STORAGE__REQUIRE_MOUNT=/data``), ``pulse serve`` refuses to start and ``pulse
doctor`` reports an error unless that path is a mount point and every storage path lies
under it, so a missing or misconfigured volume fails the deploy instead of quietly writing
``pulse.db`` to a throw-away disk.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from pulse.config import StorageConfig

STORAGE_PATHS = ("db_path", "data_dir", "out_dir")


def _under(path: Path, root: Path) -> bool:
    return Path(os.path.abspath(path)).is_relative_to(Path(os.path.abspath(root)))


def mount_problems(
    storage: StorageConfig, *, ismount: Callable[[str], bool] = os.path.ismount
) -> list[str]:
    """What is wrong with the storage setup for the required mount (empty: all good, or no
    mount is required)."""
    mount = storage.require_mount
    if mount is None:
        return []
    problems = []
    if not ismount(str(mount)):
        problems.append(
            f"storage.require_mount: {mount} is not a mount point; attach the volume there"
        )
    for name in STORAGE_PATHS:
        path = getattr(storage, name)
        if not _under(path, mount):
            problems.append(
                f"storage.{name} ({path}) is not under {mount}; set PULSE_STORAGE__"
                f"{name.upper()} to a path on the volume"
            )
    return problems
