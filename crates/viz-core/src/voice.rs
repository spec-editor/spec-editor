//! Speech and producer-request ports; interpretation never mutates source data.
use crate::prepared::PreparedRequestContext;
use serde::{Deserialize, Serialize};
use ts_rs::TS;

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedNarration {
    pub summary: String,
    pub follow_ups: Vec<PreparedFollowUp>,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedFollowUp {
    pub id: String,
    pub question: String,
    pub utterance: String,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct VoicePreparedRequest {
    pub schema_version: u32,
    pub request_id: String,
    pub utterance: String,
    pub language: String,
    pub context: PreparedRequestContext,
    pub previous_turn_id: Option<String>,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct SpeechStatus {
    pub engine: String,
    pub ready: bool,
    pub model: Option<String>,
    pub max_seconds: u32,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct SpeechTranscript {
    pub transcript: String,
    pub language: String,
    pub engine: String,
    pub processing_ms: f64,
}
