"""Run a pinned subset of genuine CodeWhale Rust tests without network access.

The existing experiment core is compiled byte for byte. No test source is
committed here. The runner only includes whole test functions from the archive.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

if __package__:
    from . import prepare
else:
    import prepare

WORK = prepare.CACHE / "cw-native"
ARCHIVE_SHA = "00dd94130d30a9b70d5eb57b30adf964489c0035ffe8a125e47a7a03c4776c6e"
CORE_SHA = "4eb60ada15fa434cb114a6518f1ab349a6bb0218134b4f4ef30fe33305571f87"
ROUTER, INV, EFFORT = prepare.ROUTER, prepare.INVENTORY, prepare.EFFORT
AUTO = prepare.ENGINE + "auto_reasoning.rs"
SYSTEM = prepare.ENGINE + "client/system_one.rs"
CONFIG = "crates/runtime/src/config.rs"
LOCK = "crates/util/src/test_env_lock.rs"
READY = prepare.ENGINE + "provider_readiness.rs"
CATALOG = "crates/config/assets/catalog_corrections.json"
DESCRIPTORS = "crates/config/assets/provider_descriptors.json"

# Test source line intervals are inclusive. Helpers are separate from #[test] functions.
# The group label records whether the real test uses our replacement inventory.
CASES = {
    "auto_default": (AUTO, False, [(37, 40)]),
    "effort": (EFFORT, False, [(629, 657), (659, 670)]),
    "routing": (ROUTER, False, [(2557, 2571), (4458, 4468)]),
    "system_one": (SYSTEM, False, [(578, 589), (591, 624), (626, 641), (767, 793)]),
    "decision": (ROUTER, True, [(4276, 4295), (4297, 4340), (4342, 4349), (4351, 4395)]),
    "catalog": (ROUTER, True, [(2603, 2630), (2758, 2809), (2811, 2841), (2843, 2873),
                               (3017, 3063), (3065, 3087)]),
    "inventory": (INV, True, [(2154, 2196), (2198, 2238), (2240, 2264), (2690, 2711)]),
}
HELPERS = {
    "auto_default": "use crate::auto_reasoning::select;",
    "effort": [(617, 627)],
    "routing": [(4257, 4259)],
    "system_one": [(562, 576)],
    "decision": [(3658, 3717), (3721, 3742), (4257, 4274)],
    "catalog": "use crate::fixture_catalog as codewhale_config;",
    "inventory": [(2501, 2548)],
}


def read(archive):
    prepare.check(archive.read_bytes(), ARCHIVE_SHA, "CodeWhale archive")
    names = set(prepare.HASHES) | {READY, LOCK, CATALOG, DESCRIPTORS}
    files = {}
    with tarfile.open(archive) as tf:
        for item in tf:
            root, _, name = item.name.partition("/")
            if root == "Codewhale-" + prepare.REV and name in names and item.isfile():
                files[name] = tf.extractfile(item).read()
    if files.keys() != names:
        raise ValueError("Missing source files")
    for name, digest in prepare.HASHES.items():
        prepare.check(files[name], digest, name)
    return files


def lines(files, name, first, last):
    return b"".join(files[name].splitlines(keepends=True)[first - 1:last]).decode("utf8")


def cases(files):
    modules, manifest = [], {}
    for group, (name, fixture, intervals) in CASES.items():
        helper = HELPERS[group]
        modules.append(f"mod {group} {{ use super::*;")
        if isinstance(helper, str):
            modules.append(helper)
        else:
            modules.extend(lines(files, name, a, b) for a, b in helper)
        for first, last in intervals:
            raw = lines(files, name, first, last)
            match = re.fullmatch(r"    #\[test\]\n    fn (\w+)\(\) \{\n.*\n    }\n", raw, re.S)
            if not match or raw.count("#[test]") != 1:
                raise ValueError(f"Incomplete test function {name}:{first}")
            modules.append(raw)
            key = group + "::" + match[1]
            manifest[key] = dict(path=name, first=first, last=last, inventory=fixture,
                                 sha256=sha256(raw.encode()).hexdigest())
        modules.append("}")
    return "\n".join(modules), manifest


def catalog(files):
    """Read canonical inventory ids and constants from CodeWhale's own build inputs."""
    reviewed = json.loads(files[CATALOG])["reviewed"]
    data = json.loads(files[DESCRIPTORS])
    providers = {p["id"]: p for p in data["providers"]}

    def default(key):
        if key in data["compatibility_constants"]:
            return data["compatibility_constants"][key]
        ref = data["constant_refs"][key]
        return providers[ref["provider"]][ref["field"]]

    def constants(keys, value):
        return "\n".join(f'pub const {k}: &str = {json.dumps(value(k))};' for k in sorted(keys))

    def roster(key):
        for ref in reviewed["completion_rosters"][key]:
            if ref.startswith("@"):
                yield from reviewed["groups"][ref[1:]]
            elif ref.startswith("$"):
                yield reviewed["constants"].get(ref[1:]) or default(ref[1:])
            else:
                yield ref

    ids = []
    for key in ("deepseek", "zai", "wanjie-ark", "openai"):
        provider = providers[key]
        models = list(roster(key)) if key != "openai" else []
        ids.append('Fixture { provider: ProviderKind::' + provider["kind"] +
                   ', key: ' + json.dumps(key) + ', default: ' + json.dumps(provider["default_model"]) +
                   ', models: &' + json.dumps(models) + ' }')
    variants = ", ".join(p["kind"] for p in providers.values())
    refs = set(re.findall(rb"reviewed::constants::(\w+)", files[ROUTER]))
    used = {key.decode() for key in refs if key.decode() in reviewed["constants"]}
    return "\n".join([
        "#[derive(Clone,Copy,Debug,PartialEq,Eq)] pub enum ProviderKind {" + variants + "}",
        "const FIXTURES: &[Fixture] = &[" + ",\n".join(ids) + "];",
        "mod fixture_catalog { pub use super::ProviderKind; pub(crate) use super::canonical as route;",
        "pub mod catalog { pub mod reviewed { pub mod constants {",
        constants(used, reviewed["constants"].__getitem__), "}}}",
        "pub mod descriptors { pub mod defaults {",
        constants(["DEFAULT_TEXT_MODEL", "DEFAULT_VOLCENGINE_MODEL", "DEFAULT_VOLCENGINE_FLASH_MODEL"],
                  default), "}}}",
    ])


def support(files):
    """Keep validators, configuration accessors and pair selection in upstream Rust."""
    def src(name, first, last):
        return lines(files, name, first, last)
    return "\n".join([
        catalog(files),
        "mod test_support {", src(LOCK, 1, 325), "}",
        "mod provider_readiness { use crate::codewhale_error_taxonomy::ErrorCategory;",
        src(READY, 580, 598), "impl ResolvedProviderReadiness {", src(READY, 631, 641), "}}",
        "mod codewhale_runtime { pub mod config { use super::super::*;",
        "pub use crate::{ProviderConfig, ProvidersConfig};", src(CONFIG, 1363, 1431), "}}",
        "impl Config {", src(CONFIG, 3700, 3706), src(CONFIG, 3725, 3734), src(CONFIG, 4362, 4371), "}",
        "fn inventory_settings(config: &Config) -> (bool, u16) {",
        src(INV, 898, 898), src(INV, 900, 900), "(cross_provider_auto, router_min_confidence_bp) }",
        src(INV, 392, 434), "impl ModelInventory {", src(INV, 931, 972), "}",
        "impl ReasoningEffort {", src(EFFORT, 143, 146), "}",
        src(ROUTER, 463, 486), src(ROUTER, 561, 577),
        "mod model_routing { use super::ProviderKind; use crate::fixture_catalog as codewhale_config;",
        "pub use super::validated_choice;", src(ROUTER, 32, 249), "}",
        "use model_routing::provider_router_candidates;", src(ROUTER, 1578, 1592),
        src(SYSTEM, 413, 522),
    ])


def compiler():
    exe = "rustc.exe" if os.name == "nt" else "rustc"
    local = WORK / "toolchain/rustup/toolchains"
    return os.environ.get("CW_TEST_RUSTC") or next(
        (str(p) for p in sorted(local.glob("*/bin/" + exe))), shutil.which(exe))


def run(archive, deps, rustc, scratch=None, show_manifest=False):
    files = read(archive)
    core, excerpts = prepare.source(files)
    prepare.check(core, CORE_SHA, "frozen experiment core")
    if len(excerpts) != 21:
        raise ValueError("Unexpected experiment source manifest")
    code, manifest = cases(files)
    if not rustc or not deps.is_dir():
        raise RuntimeError("Prepare the isolated native release dependencies first (upstream_tests.md)")
    args = [rustc, "--edition=2024", "--test", "-L", f"dependency={deps.resolve()}"]
    for name in ("serde", "serde_json"):
        libs = list(deps.resolve().glob(f"lib{name}-*.rlib"))
        if len(libs) != 1:
            raise RuntimeError(f"Need one release library for {name}, found {len(libs)}")
        args.extend(["--extern", f"{name}={libs[0]}"])
    log = sys.stderr if show_manifest else sys.stdout
    with TemporaryDirectory(dir=scratch.resolve() if scratch else None, prefix="cw-policy-") as temp:
        cwd = Path(temp)
        for name, body in [("upstream.rs", core), ("cases.rs", code.encode()),
                           ("support.rs", support(files).encode()), ("LICENSE", files["LICENSE"]),
                           ("runner.rs", (prepare.HERE / "upstream_fixture.rs").read_bytes())]:
            (cwd / name).write_bytes(body)
        # No inherited service credentials or test filters. Use a fresh home per executable.
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "RUSTUP_HOME", "CARGO_HOME")
               if k in os.environ}
        env.update(HOME=temp, TMP=temp, TEMP=temp, TMPDIR=temp, CARGO_NET_OFFLINE="true")
        env["PATH"] = str(Path(rustc).parent) + os.pathsep + os.environ["PATH"]
        exe = cwd / ("policy.exe" if os.name == "nt" else "policy")
        opts = dict(cwd=cwd, env=env, check=True, text=True, timeout=150)
        subprocess.run([*args, "runner.rs", "-o", str(exe)], **opts)
        listing = subprocess.run([str(exe), "--list"], stdout=subprocess.PIPE, **opts).stdout
        found = re.findall(r"^([\w:]+): test$", listing, re.M)
        if sorted(found) != sorted(manifest):
            raise ValueError("Unexpected Rust test inventory: " + listing)
        test = subprocess.run([str(exe), "--test-threads=1"], stdout=subprocess.PIPE, **dict(opts, check=False))
        print(test.stdout, end="", file=log)
        if test.returncode or sorted(re.findall(r"^test ([\w:]+) \.\.\. ok$", test.stdout, re.M)) != sorted(manifest):
            raise RuntimeError("CodeWhale test failed, ignored or filtered")
    n = sum(record["inventory"] for record in manifest.values())
    print(f"{prepare.REV}: 21 fragments compiled, {len(manifest)-n} direct + {n} fixed-inventory tests", file=log)
    if show_manifest:
        print(json.dumps(dict(revision=prepare.REV, archive=ARCHIVE_SHA, core=CORE_SHA,
                              fragments=excerpts, tests=manifest), indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=prepare.CACHE / "Codewhale.tar.gz")
    parser.add_argument("--deps", type=Path, default=os.environ.get("CW_TEST_DEPS", WORK / "crate/target/release/deps"))
    parser.add_argument("--rustc", default=compiler())
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--manifest", action="store_true")
    options = parser.parse_args()
    run(options.archive, options.deps, options.rustc, options.scratch, options.manifest)
