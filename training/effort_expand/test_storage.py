from types import SimpleNamespace

import pytest

from .storage import exclusive, large, minimum
from .ledger import guard
from training.effort_pilot.restore import snapshot


def test_large_images_have_exclusive_campaign_slots(tmp_path):
    case = {"job":"G601","repository":"matplotlib__matplotlib","pool":6}
    assert large(case)
    assert not large(dict(case,pool=4))
    folder = tmp_path/"checks/G506"
    folder.mkdir(parents=True)
    (folder/"pull.json").touch()
    with pytest.raises(ValueError,match="previous image"):
        exclusive(tmp_path,case)
    (folder/"retired.json").touch()
    exclusive(tmp_path,case)


def test_serial_mode_requires_an_extra_filesystem_reserve(tmp_path,monkeypatch):
    usage = SimpleNamespace(total=40000*2**20,free=1300*2**20,used=38700*2**20)
    monkeypatch.setattr("shutil.disk_usage",lambda _:usage)
    assert minimum(tmp_path,1600,launch=True) == 1600
    with pytest.raises(ValueError,match="disk space"):
        guard(tmp_path,dict(calls=10,usd=.1),serial_large=True)
    usage.used -= 1800*2**20
    assert minimum(tmp_path,1600,launch=True) == 1280
    guard(tmp_path,dict(calls=10,usd=.1),serial_large=True)
    with pytest.raises(ValueError,match="disk space"):
        guard(tmp_path,dict(calls=10,usd=.1))
    usage.free = 1151*2**20
    with pytest.raises(ValueError,match="disk space"):
        guard(tmp_path,dict(calls=10,usd=.1),serial_large=True)
    with pytest.raises(ValueError,match="free disk"):
        with snapshot(None,None,min_free_mib=1):
            pass
