//! Fixture types only. The policy, test helpers and test functions come from the archive.
#![allow(dead_code)]
use serde::{Deserialize, Serialize};
use serde_json::{Value, json, value::RawValue};
use std::collections::BTreeMap;

// Contains exactly the 21 fragments used by the experiment.
include!("upstream.rs");
include!("support.rs");
include!("cases.rs");

type RuntimeUsageRecord = ();
type RuntimeUsageDropRecord = ();

struct CodewhaleClient;
impl CodewhaleClient {
    fn redact_model_bound_text(&self, _: &str) -> String {
        panic!("live redaction requires the full client")
    }
}
mod superfast {
    pub fn gate_questions() -> serde_json::Map<String, serde_json::Value> {
        panic!("shadow gate not available in isolated tests")
    }
}

// Replace only tempfile's creation of a private home directory. The test binary
// always runs in an empty scratch directory owned by the Python launcher.
mod tempfile {
    use std::path::{Path, PathBuf};
    use std::sync::atomic::{AtomicUsize, Ordering};
    pub struct TempDir(PathBuf);
    impl TempDir {
        pub fn path(&self) -> &Path { &self.0 }
    }
    pub fn tempdir() -> std::io::Result<TempDir> {
        static COUNT: AtomicUsize = AtomicUsize::new(0);
        let home = std::env::current_dir()?.join(format!("home-{}", COUNT.fetch_add(1, Ordering::Relaxed)));
        std::fs::create_dir(&home)?;
        Ok(TempDir(home))
    }
}

mod codewhale_error_taxonomy {
    #[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
    pub enum ErrorCategory { Authentication }
}

#[derive(Default, Clone)]
struct Config {
    provider: Option<String>,
    default_text_model: Option<String>,
    providers: Option<codewhale_runtime::config::ProvidersConfig>,
    auto: Option<codewhale_runtime::config::AutoConfig>,
}

#[derive(Default, Clone)]
pub struct ProviderConfig {
    api_key: Option<String>,
    base_url: Option<String>,
}

#[derive(Default, Clone)]
pub struct ProvidersConfig {
    deepseek: ProviderConfig,
    openrouter: ProviderConfig,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProviderIdentity { provider: ProviderKind, key: String }
struct Aliases {
    tui_wire_tag: &'static str,
    selector_aliases: &'static [&'static str],
}
impl ProviderIdentity {
    fn compatibility(&self) -> Option<Aliases> { None }
}

struct Fixture {
    provider: ProviderKind,
    key: &'static str,
    default: &'static str,
    models: &'static [&'static str],
}

impl Config {
    fn active_provider_identity(&self) -> Result<ProviderIdentity, &'static str> {
        let key = self.provider.as_deref().unwrap_or("deepseek");
        let row = FIXTURES.iter().find(|p| p.key == key).ok_or("unknown fixture provider")?;
        self.builtin_provider_identity(row.provider)
    }

    fn builtin_provider_identity(&self, kind: ProviderKind) -> Result<ProviderIdentity, &'static str> {
        let row = FIXTURES.iter().find(|p| p.provider == kind).ok_or("no fixture provider")?;
        Ok(ProviderIdentity { provider: kind, key: row.key.into() })
    }
}

struct ModelInventory {
    active_identity: ProviderIdentity,
    candidates: Vec<ModelRouteCandidate>,
    cross_provider_auto: bool,
    router_min_confidence_bp: u16,
}

impl ModelInventory {
    // Inventory fixtures are deliberately unconditional. Supply all three
    // rosters simultaneously so only the upstream scope check can filter them.
    // These tests cannot establish that a real credential will be admitted.
    fn from_config(config: &Config) -> Result<Self, &'static str> {
        let mut candidates = Vec::new();
        for row in FIXTURES {
            for model in row.models {
                candidates.push(ModelRouteCandidate {
                    identity: config.builtin_provider_identity(row.provider)?,
                    provider: row.provider,
                    provider_name: row.key.into(),
                    provider_tag: row.key.into(),
                    provider_display_name: row.key.into(),
                    model: (*model).into(),
                    default_for_provider: *model == row.default,
                    user_declared: false,
                    context_window: 0,
                    context_window_unverified: true,
                    max_output: None,
                    thinking_supported: true,
                    cache_telemetry_supported: false,
                    tags: Vec::new(),
                    readiness: provider_readiness::ResolvedProviderReadiness::SavedUnchecked,
                    auth_source: ModelAuthSource::Env,
                });
            }
        }
        let (cross_provider_auto, router_min_confidence_bp) = inventory_settings(config);
        Ok(Self { active_identity: config.active_provider_identity()?, candidates,
                  cross_provider_auto, router_min_confidence_bp })
    }
}

// Tests only supply already-canonical catalogue ids on the Z.ai fast-pair path.
// Refuse to invent provider aliases or give the runner a general resolver.
mod canonical {
    use super::*;
    pub struct Resolved { pub wire_id: String }
    pub fn resolve_model(provider: ProviderKind, model: &str, _: Option<()>) -> Result<Resolved, ()> {
        assert!(FIXTURES.iter().any(|p| p.provider == provider && p.models.contains(&model)));
        Ok(Resolved { wire_id: model.to_string() })
    }
}
