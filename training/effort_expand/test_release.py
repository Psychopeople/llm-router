import zipfile

import pytest

from . import release
from .release import exposed_issues, verify_archive
from training.effort_pilot.prepare import sha


def test_exclusion_ids_include_interruptions_and_deduplicate_previous_pilot():
    pilot = [{"task": "old"}, {"task": "pilot"}]
    generations = [
        {"case": {"iid": "train"}, "interruptions": [{"case": {"iid": "interrupted"}}]},
        {"case": {"iid": "validation"}},
    ]
    assert exposed_issues(["old", "previous"], pilot, generations) == [
        "interrupted", "old", "pilot", "previous", "train", "validation",
    ]


def test_external_checksum_uses_unix_line_endings_even_on_windows(tmp_path, monkeypatch):
    artifact = tmp_path/"train.csv"
    artifact.write_bytes(b"ok")
    monkeypatch.setattr(release, "members", lambda root: {"train.csv": artifact})
    target = tmp_path/"export.zip"
    release.release(tmp_path, target)
    expected = sha(target.read_bytes())+"  export.zip\n"
    assert target.with_suffix(".sha256").read_bytes() == expected.encode("utf-8")


def test_detect_wrong_or_unlisted_release_content(tmp_path):
    package = tmp_path/"good.zip"
    digest = sha(b"ok")
    with zipfile.ZipFile(package,"x") as z:
        z.writestr("train.csv",b"ok")
        z.writestr("SHA256SUMS",digest+"  train.csv\n")
    assert verify_archive(package) == 1
    with zipfile.ZipFile(package,"a") as z:
        z.writestr("extra.txt",b"no")
    with pytest.raises(ValueError,match="Unknown members"):
        verify_archive(package)
    bad = tmp_path/"bad.zip"
    with zipfile.ZipFile(bad,"x") as z:
        z.writestr("train.csv",b"changed")
        z.writestr("SHA256SUMS",digest+"  train.csv\n")
    with pytest.raises(ValueError,match="Archive content"):
        verify_archive(bad)
