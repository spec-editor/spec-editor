use wasm_bindgen::prelude::*;
#[wasm_bindgen]
pub fn compile_host(input: &str) -> Result<String, JsValue> {
    crate::browser::compile_json(input).map_err(|e| JsValue::from_str(&e))
}
#[wasm_bindgen]
pub fn validate_prepared(snapshot: &str, value: &str) -> Result<String, JsValue> {
    crate::browser::validate_json(snapshot, value).map_err(|e| JsValue::from_str(&e))
}
#[wasm_bindgen]
pub fn trace_query(snapshot: &str, query: &str) -> Result<String, JsValue> {
    crate::browser::trace_json(snapshot, query).map_err(|e| JsValue::from_str(&e))
}
#[wasm_bindgen]
pub fn coverage_query(snapshot: &str, view: &str) -> Result<String, JsValue> {
    crate::browser::coverage_json(snapshot, view).map_err(|e| JsValue::from_str(&e))
}
