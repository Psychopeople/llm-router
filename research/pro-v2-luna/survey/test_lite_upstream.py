"""Test the download / isolation boundary without a live service or a wheel cache."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from . import lite_upstream as source


class NativeSuite(TestCase):
    def test_only_fixed_sources_and_expected_bytes(self):
        with TemporaryDirectory() as tmp,patch.object(source.urllib.request,"urlopen") as network:
            item=Path(tmp)/"unit.py"
            expected=sha256(b"official").hexdigest()
            for url in ("http://files.pythonhosted.org/foo","https://example.invalid/x",
                        "https://raw.githubusercontent.com/BerriAI/litellm/latest/foo"):
                with self.assertRaisesRegex(ValueError,"upstream"):
                    source.get(item,expected,url,True)
            url="https://raw.githubusercontent.com/BerriAI/litellm/"+source.COMMIT+"/unit.py"
            with self.assertRaisesRegex(ValueError,"missing input"):
                source.get(item,expected,url,False)
            network.assert_not_called()
            network.return_value=BytesIO(b"different")
            with self.assertRaisesRegex(ValueError,"source digest"):
                source.get(item,expected,url,True)
            self.assertFalse(item.exists())
            network.return_value=BytesIO(b"official")
            self.assertEqual(source.get(item,expected,url,True),b"official")
            item.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError,"wrong local digest"):
                source.get(item,expected,url,True)
            self.assertEqual(network.call_count,2)

    def test_no_path_escape_or_dependency_overwrite(self):
        def wheel(name):
            data=BytesIO()
            with ZipFile(data,"w") as z:z.writestr(name,b"content")
            return data.getvalue()
        with TemporaryDirectory() as tmp:
            root=Path(tmp)/"site"
            source.inject(wheel("pkg/main.py"),root)
            for name in ("../escaped","pkg/main.py","site.pth"):
                with self.subTest(name=name),self.assertRaisesRegex(ValueError,"member"):
                    source.inject(wheel(name),root)
            self.assertEqual((root/"pkg/main.py").read_bytes(),b"content")
            self.assertFalse((root.parent/"escaped").exists())

    def test_lock_is_verified_before_parsing_and_ambiguous_wheels_are_refused(self):
        header=b'[[package]]\nname="pytest"\n'
        wheel=b'[[package.wheels]]\nurl="https://files.pythonhosted.org/test-none-any.whl"\nhash="sha256:123"\n'
        with self.assertRaisesRegex(ValueError,"uv.lock"):
            source.wheels(header+wheel,False)
        with patch.object(source,"BASELIBS",["pytest"]):
            for n,reason in [(1,"coverage"),(2,"ambiguous")]:
                lock=header+wheel*n
                with patch.object(source,"LOCK",sha256(lock).hexdigest()):
                    with self.assertRaisesRegex(ValueError,reason):
                        source.wheels(lock,True)
                    if n==1:self.assertEqual(set(source.wheels(lock,False)),{"pytest"})

    def test_all_upstream_cases_required(self):
        counts={(k,"passed"):n for k,n in source.PASS_COUNTS.items()}
        self.assertEqual(sum(counts.values()),1842)
        source.confirm_coverage(counts)
        k=next(iter(counts))
        fewer={**counts,k:counts[k]-1}
        for bad in (fewer,{**fewer,(k[0],"skipped"):1},{**counts,(k[0],"failed"):1}):
            with self.assertRaisesRegex(ValueError,"counts"):source.confirm_coverage(bad)
