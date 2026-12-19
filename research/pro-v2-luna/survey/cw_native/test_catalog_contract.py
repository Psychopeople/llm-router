"""Independent catalog-path checks. No server, API key, paid call or benchmark data."""
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from . import binary
from .prepare import CACHE, ENGINE, HASHES, HERE, INVENTORY, REV, ROUTER, check, source

ARCHIVE = CACHE / "Codewhale.tar.gz"
WORK = CACHE / "cw-native"
MODELS = "crates/models/src/lib.rs"
PLAN = ENGINE + "turn_route_plan.rs"
DISPATCH = "crates/tui/src/tui/ui/dispatch.rs"
CLI = "crates/app-server/src/exec_agent.rs"
LOOP = ENGINE + "core/engine/turn_loop.rs"
CHAT = ENGINE + "client/chat.rs"
RESPONSES = ENGINE + "client/responses.rs"
CATALOG = "crates/config/assets/models_dev.bundled.json"
DOCS = "docs/PROVIDERS.md"
PINS = {
    **HASHES,
    MODELS: "91ae8da1491ac0a90168828e49953c92c3d1bb12edee124676795089febe156c",
    PLAN: "b2e33a09dc4c5aa917c194a75ec75d667762b9e55ee523fb5cfd31b7e3c5374c",
    DISPATCH: "05ce026929203749723decd6f4e9290747985b06623b92bf9f159f096f87b6a0",
    CLI: "bbec5987c21c23a2e7a3d6c995103881711acf13ca52e7798f2e6b9b02c56970",
    LOOP: "4a4305bfc23116f50238a36165bf10f0bb5562a58cebd6f3cf7d23bef394d6e5",
    CHAT: "a31fbfc4cbf0075075fa512bb672ac4873f01bbbc882519e58d31f1012a33c01",
    RESPONSES: "1df6f758acafed1f906ca25f6b70472a29fc3b1b79346fdd83a812b0851edec7",
    CATALOG: "6a15335579f602c8b2c140f4fdfc317ebff65944b7d54758ba608d35785e2b40",
    DOCS: "d877fa5f33e2bd9b1a105ef4127150d8caec4d1aafc6a37d1fa4d114b956e3d4",
}


def pinned_files():
    files = {}
    with tarfile.open(ARCHIVE) as archive:
        for entry in archive:
            prefix, _, key = entry.name.partition("/")
            if prefix == "Codewhale-" + REV and key in PINS and entry.isfile():
                data = archive.extractfile(entry).read()
                check(data, PINS[key], key)
                files[key] = data
    if files.keys() != PINS.keys():
        raise ValueError("Missing CodeWhale fixture sources")
    return files


def lines(files, name, first, last):
    return b"".join(files[name].splitlines(keepends=True)[first - 1:last]).decode()


def audit_program(files):
    """Extend temporary fixture types only. All pinned code slices remain byte exact."""
    core, _ = source(files)
    main = (HERE / "main.rs").read_text(encoding="utf8")
    # Remove the off-path test stubs in this transient test copy, then include the
    # live dispatcher and its surrounding fallback code directly from the archive.
    main = main[:main.index("fn runnable_active_pair(")]
    start = main.index("#[derive(Debug, Clone, PartialEq, Eq)]")
    main = main[:start] + main[main.index("#[derive(Debug, Clone, PartialEq, Eq)]\nstruct ProviderIdentity"):]
    main = main.replace("struct ModelRouteCandidate {", "struct ModelRouteCandidate { provider: ProviderKind,")
    main = main.replace("let luna = ModelRouteCandidate {",
                        "let luna = ModelRouteCandidate { provider: ProviderKind::Openai,")
    main = main.replace("struct ModelInventory {", """struct ModelInventory {
        router_kind: AutoRouterKind, router_decision_route: Option<()>,
        router_thinking: Option<String>, router_model: String,""")
    main = main.replace("active_identity: provider,", """active_identity: provider,
        router_kind: AutoRouterKind::Chat, router_decision_route: None,
        router_thinking: None, router_model: "gpt-6-luna".into(),""")
    core = core.decode().replace("mod codewhale_config {", """mod codewhale_config {
        pub use super::ProviderKind;
        pub mod route {
            pub struct Resolved { pub wire_id: String }
            pub fn resolve_model(_:super::ProviderKind,id:&str,_:Option<()>) -> Result<Resolved,()> {
                Ok(Resolved { wire_id:id.into() })
            }
        }
    """)
    def use(name, a, b):
        return lines(files, name, a, b)

    offerings = json.loads(files[CATALOG])["providers"]["openai"]["models"]["gpt-6-luna"]
    options = json.dumps(offerings["reasoning_options"])
    extra = [
        "#[derive(Clone,Copy,Debug,Eq,PartialEq)] pub enum ProviderKind { Openai, OpenaiCodex, "
        "Anthropic, XiaomiMimo, Arcee, Moonshot, Minimax, MinimaxAnthropic, OpencodeGo, Openrouter }",
        use(ROUTER, 32, 36), use(ROUTER, 51, 130),
        # Specialize to OpenAI. Preserve the actual matching family and default
        # path and skip only unrelated Zai, DeepSeek, OpenRouter and hosted arms.
        use(ROUTER, 140, 148), "assert_eq!(provider, ProviderKind::Openai); match provider {",
        use(ROUTER, 244, 249),
        use(ROUTER, 463, 486), use(ROUTER, 508, 517), use(ROUTER, 561, 577),
        use(ROUTER, 597, 621), use(ROUTER, 653, 670),
        "impl ModelInventory {", use(INVENTORY, 931, 972), "}",
        use(ROUTER, 875, 940), use(ROUTER, 1110, 1252), use(ROUTER, 1373, 1400),
        use(ROUTER, 1578, 1592), use(ROUTER, 2136, 2160),
        "mod codewhale_models {", use(MODELS, 132, 148), use(MODELS, 178, 207), "}",
        """fn available(router_configured:bool, key:bool)->bool {
           let config=&Config { key };
           let router_identity=Some(inventory().active_identity);
           let router_decision_route:Option<DecisionRoute>=None;""",
        use(INVENTORY, 883, 889), "router_available }",
        """fn classifier_input(inventory:&ModelInventory)->MessageRequest {
           let client=CodewhaleClient;
           let config=Config {key:true};
           let (latest_request,recent_context,session_mode,selected_model_mode,selected_thinking_mode)=
             ("test", "", "agent", "auto", "auto");""",
        use(ROUTER, 1446, 1482), "request }",
        """fn tui_effort(auto_selection:Option<&AutoRouteSelection>)->Option<ReasoningEffort> {
           struct Input {reasoning_effort:ReasoningEffort}
           let request=Input {reasoning_effort:ReasoningEffort::Auto};""",
        use(PLAN, 281, 291), "selected_reasoning_effort }",
        use(CHAT, 1157, 1225), use(RESPONSES, 1608, 1617),
        """mod provider_lake {
           use super::*;
           pub struct Row {pub reasoning_options:Vec<Value>}
           pub fn bundled_catalog_offering_for_model(_:ProviderKind,model:&str)->Option<Row>{
             let reasoning_options=match model {
             "gpt-6-luna" => serde_json::from_str(r#"__OPTIONS__"#).unwrap(),
             "only-low-high" => vec![json!({"type":"effort","values":["low","high"]})],
             _ => return None };
             Some(Row { reasoning_options })
           }
        }""".replace("__OPTIONS__", options),
        (HERE / "catalog_contract.rs").read_text(encoding="utf8"),
    ]
    return main.replace('include!("upstream.rs");', core) + "\n" + "\n".join(extra)


def toolchain():
    executable = "rustc.exe" if os.name == "nt" else "rustc"
    local = WORK / "toolchain" / "rustup" / "toolchains"
    return os.environ.get("CW_TEST_RUSTC") or next(
        (str(p) for p in sorted(local.glob("*/bin/" + executable))), shutil.which("rustc"))


@unittest.skipUnless(ARCHIVE.exists(), "Requires the pinned CodeWhale archive")
class CatalogContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = pinned_files()

    def test_outer_turn_scope(self):
        # The inspected paths start at a TUI dispatch or a CLI prompt. A preview
        # is also a caller of the planner, but is not a solver inference step.
        self.assertIn("let should_auto_resolve = auto_model_enabled;", lines(self.files, DISPATCH, 949, 954))
        self.assertIn("should_auto_resolve: prepare.should_auto_resolve", lines(self.files, DISPATCH, 1257, 1272))
        self.assertIn("if request.should_auto_resolve", lines(self.files, PLAN, 142, 175))
        entry = "resolve_auto_route_with_inventory_for_session_and_cache_policy("
        self.assertEqual(lines(self.files, PLAN, 142, 175).count(entry), 1)
        self.assertEqual(lines(self.files, CLI, 3075, 3115).count(entry), 1)
        self.assertNotIn(entry.encode(), self.files[LOOP])
        self.assertIn("None => None", lines(self.files, LOOP, 8980, 9002))
        self.assertIn("if !inventory.router_available", lines(self.files, ROUTER, 788, 821))
        self.assertIn("gpt-6-luna", lines(self.files, DOCS, 1063, 1063))
        self.assertIn("not offered on this Chat Completions route", lines(self.files, DOCS, 1063, 1063))

    @unittest.skipUnless(toolchain() and binary().is_file(), "Build the offline native crate first")
    def test_original_rust_catalog_call_chain(self):
        deps = Path(os.environ.get("CW_TEST_DEPS", str(binary().parent / "deps")))
        args = [toolchain(), "--edition=2024", "--test", "-A", "warnings", "-L", f"dependency={deps}"]
        for name in ("serde", "serde_json"):
            libs = list(deps.glob(f"lib{name}-*.rlib"))
            self.assertEqual(len(libs), 1, f"Use the pinned release dependency directory for {name}")
            args.extend(["--extern", f"{name}={libs[0]}"])
        with TemporaryDirectory(dir=WORK, prefix="catalog-contract-") as scratch:
            src = Path(scratch) / "contract.rs"
            exe = Path(scratch) / ("contract.exe" if os.name == "nt" else "contract")
            src.write_bytes(audit_program(self.files).encode())
            env = dict(os.environ, PATH=str(Path(args[0]).parent) + os.pathsep + os.environ["PATH"])
            sp.run([*args, str(src), "-o", str(exe)], check=True, env=env, timeout=180)
            checked = sp.run([str(exe)], capture_output=True, text=True, timeout=20, env=env)
            self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
            self.assertIn("6 passed", checked.stdout)


@unittest.skipUnless(binary().is_file(), "Build cw-native first")
class SurveyBoundary(unittest.TestCase):
    def test_offline_survey_adapter(self):
        from survey import routing
        fixtures = [
            ("not-json", "stop", "medium", "invalid_catalog"),
            ('{"provider":"openai","model":"another-model"}', "stop", "medium", "invalid_catalog"),
            ('{"provider":"openai","model":"gpt-6-luna"}', "stop", "medium", "cw_catalog"),
            ('{"provider":"openai","model":"gpt-6-luna","thinking":"unknown"}', "stop", "medium", "cw_catalog"),
            ('{"provider":"openai","model":"gpt-6-luna","thinking":"max"}', "length", "high", "cw_catalog"),
        ]
        for content, finish, level, reason in fixtures:
            answer = dict(choices=[dict(message=dict(content=content), finish_reason=finish)],
                          usage=dict(total_tokens=93))
            with patch.object(routing, "post", return_value=answer) as post:
                result = routing.catalog("offline", "unit")
            self.assertEqual((result["effort"], result["reason"]), (level, reason))
            self.assertEqual(result["catalog_receipt"]["finish"], finish)
            self.assertEqual(result["catalog_receipt"]["usage"], answer["usage"])
            if reason == "cw_catalog":
                self.assertIn("thinking", result)
                self.assertEqual(result["thinking"], "max" if finish == "length" else None)
            post.assert_called_once()
            body = post.call_args.args[2]
            self.assertEqual(body["model"], "none")
            self.assertEqual(body["max_completion_tokens"], 512)
            self.assertFalse(body["stream"])
            self.assertNotIn("tools", body)

    def test_offline_trigger_and_retry(self):
        from survey import routing
        messages = [{"role": "system", "content": ""}, {"role": "user", "content": "Synthetic task"}]
        decision = routing.Survey("catalog")
        fake = dict(effort="medium", reason="cw_catalog")
        with patch.object(routing, "catalog", return_value=fake) as classifier:
            decision.decide(messages, {}, "opening")
            for i in range(2):
                messages.extend([
                    {"role": "assistant", "content": "", "tool_calls": [
                        {"id": str(i), "function": {"name": "bash", "arguments": '{"command":"ls"}'}}]},
                    {"role": "tool", "tool_call_id": str(i), "content": '{"returncode":0,"output":"ok"}',
                     "extra": {"returncode": 0}},
                ])
                decision.decide(messages, {}, f"tool-{i}")
            messages.append({"role": "user", "content": "format", "extra": {"interrupt_type": "FormatError"}})
            final = decision.decide(messages, {}, "retry")
            self.assertEqual(classifier.call_count, 3)
            self.assertEqual((final["effort"], final["reason"]), ("medium", "format_retry"))


if __name__ == "__main__":
    unittest.main()
