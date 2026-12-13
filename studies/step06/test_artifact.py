import csv
import gzip
from io import StringIO
from hashlib import sha256

import pytest

from . import artifact as a


def test_reference_accounting_and_non_additive_subsets():
    rows = list(csv.DictReader(StringIO(a.SUMMARY.read_text(encoding="utf-8-sig"))))
    lookup = {row["group"]: row for row in rows}
    assert len(rows) == len(lookup) == 21
    primary = lookup["main"]
    for field in ("calls", "nano", "prefetch_nano", "rg_fallback_estimate_nano"):
        assert int(lookup["full"][field]) == int(primary[field]) + int(lookup["supplement"][field])
        assert int(primary[field]) == sum(int(v[field]) for k, v in lookup.items()
                                          if v["section"] == "arms" and k.startswith(("v1-", "v2-", "c-"))
                                          and k not in ("c-confirm", "c-guard"))
    assert int(primary["nano"]) == 380922845
    assert int(primary["strict_preview_nano"]) < int(primary["prefetch_nano"]) == 10203725
    assert int(primary["rg_same_pattern_estimate_nano"]) < int(primary["rg_fallback_estimate_nano"]) == 2632945
    assert (primary["broad_avoided_calls"], primary["broad_estimate_nano"]) == ("102", "12836670")
    assert (primary["subset_avoided_calls"], primary["subset_estimate_nano"]) == ("76", "9092125")
    assert lookup["branches"]["rg_missing_calls"] == lookup["branches"]["broad_estimate_nano"] == ""
    assert lookup["supplement"]["unknown"] == "2"


def test_archive_identity_checked_before_use(tmp_path):
    (tmp_path/a.CONTENT).write_bytes(gzip.compress(b'{"version":1,"runs":[]}'))
    with pytest.raises(ValueError, match="Unrecognized archive"):
        a.load(tmp_path)


def test_roundtrip_and_changed_report_detection(tmp_path, monkeypatch):
    data = dict(version=1, runs=[], drafts=a.validate(a.read(a.REVIEW)))
    seal = sha256(a.serialize(data)).hexdigest()
    monkeypatch.setattr(a, "ARCHIVE_ID", seal)
    monkeypatch.setattr(a, "check_collection", lambda runs: None)
    monkeypatch.setattr(a, "render", lambda data: {"groups.csv": a.SUMMARY.read_bytes(), "calls.csv": b"sample"})
    dest = tmp_path/"output"
    a.export(data, dest)
    assert a.verify(dest) == seal
    with pytest.raises(FileExistsError):
        a.export(data, dest)
    (dest/"calls.csv").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Out of date"):
        a.verify(dest)
