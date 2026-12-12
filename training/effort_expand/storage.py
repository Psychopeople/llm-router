"""Measured disk limits for one serialized, large Matplotlib task. Units are binary MiB."""
import shutil

from training.effort_pilot.prepare import check


def large(case):
    return case.get("pool") == 6 and case.get("repository") == "matplotlib__matplotlib"


def minimum(root, normal, *, launch=False):
    # Keep >1 GiB available to ordinary processes, in addition to the filesystem reserve.
    # On filesystems without this reserve, preserve the larger default.
    info = shutil.disk_usage(root)
    protected = info.total - info.used - info.free
    if protected < 1792*2**20:
        return normal
    return 1280 if launch else 1152


def exclusive(root, case):
    if not large(case):
        return
    other = [p.parent.name for p in (root/"checks").glob("G*/pull.json")
             if p.parent.name != case["job"] and not (p.parent/"retired.json").exists()]
    check(not other, "Finish and retire the previous image before starting a large task")
